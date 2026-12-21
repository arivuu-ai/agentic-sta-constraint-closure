"""ECO patches (cell resize, buffer trees) and the acceptance gate.

A patch is applied in OpenROAD, re-timed in OpenSTA, and kept only if every
gate passes. A rejected patch leaves the workspace exactly as it was.
"""
import json
import re
import shutil
import time
from pathlib import Path

from . import blame as B, cbpath as C, routability as RB, routed as RT, cluster, netlist as N, phys, run as R, sdc as S, view as V, ws as W
from .opensta import OpenSTAError
from .paths import HOLD_CORNER, ROOT, SETUP_CORNER, rel

EPS = 1e-4
# Re-routing after an ECO moves unrelated paths by a few picoseconds. A setup endpoint that was ALREADY failing may
# get worse by at most SETUP_TOL_NS per patch and SETUP_TOL_BUDGET_NS in total per workspace. A passing endpoint may
# never start failing. Hold has no tolerance at all: unlike setup, a hold failure cannot be recovered by lowering the
# clock frequency.
SETUP_TOL_NS = 0.010
SETUP_TOL_BUDGET_NS = 0.030
MAX_OPS = 400
MAX_RETRIES = 3
# Legalization of the first attempt. A patch that only inserts cells (buffers, repeaters, delay cells) is first placed
# with every other cell held in place; a patch with a resize is first placed with its neighbours free to shift, and is
# retried with the others held only when a failure has no structural link to it. Basis: the 212 accepted patches of 29
# recorded runs, replayed as first submitted from their recorded pre-patch designs (rebuilt, netlist and SPEF hashes
# equal to the recorded ones). Holding the others on the first attempt: of the 73 insert-only patches all 73 passed
# first time (25 had failed first time with neighbours shifting) and setup was not worse in total; of the 139 patches
# with a resize, the ones that had passed first time lost setup slack (worst -0.23 ns, sum -0.71 ns over 65), because
# an upsized cell that cannot push its neighbours is moved away. Re-measure when the design family or utilization changes.
HOLD_FIRST, HOLD_FIRST_INSERT_ONLY, HOLD_ESCALATE = "none", "all", True
# Design-rule check inside the place-and-route run (phys.eco): at most this many placements of one attempt stop on it
# and are placed again without the resizes it names; the next one is placed without the check and goes to the gates.
IN_RUN_CHECK, IN_RUN_ROUNDS = True, 4
HOLD_CELLS = ("__buf_", "__dlygate4sd", "__dlymetal6s", "__clkdlybuf4s")


class EcoError(RuntimeError):
    pass


def _tcl_name(name: str) -> str:
    return "{" + re.sub(r"([\[\]])", r"\\\1", name) + "}"


def _clock_ports(st: dict) -> set:
    ports = set()
    for e in S.entries((ROOT / st["sdc_original"]).read_text()):
        if e["command"] == "create_clock":
            ports |= set(re.findall(r"get_ports\s+\{?([\w\[\]. ]+?)\}?\]", e["text"]))
    return {p for grp in ports for p in grp.split()}


def validate(st: dict, nl: N.Netlist, ops: list[dict], routed: bool = False) -> list[str]:
    """Static checks before anything is run. Returns Tcl lines. `reroute` is for a routed ECO only."""
    if not isinstance(ops, list) or not ops or len(ops) > MAX_OPS:
        raise EcoError(f"a patch is a JSON list of 1..{MAX_OPS} operations")
    need = {"resize": ("instance", "cell"), "buffer_net": ("net",), "repeater": ("net",), "hold_delay": ("pin",), "reroute": ("net",)}
    for i, op in enumerate(ops):   # the shape of every operation, before any field is read
        if not isinstance(op, dict) or op.get("op") not in need:
            raise EcoError(f"operation {i}: an operation is an object with \"op\": one of {sorted(need)}")
        miss = [k for k in need[op["op"]] if not isinstance(op.get(k), str) or not op[k]]
        num = [k for k in ("max_fanout", "count", "position") if k in op and (isinstance(op[k], bool) or not isinstance(op[k], (int, float)))]
        if miss or num:
            raise EcoError(f"operation {i} ({op['op']}): " + "; ".join(([f"missing or not a string: {miss}"] if miss else []) + ([f"not a number: {num}"] if num else [])))
    clocks, lib, tcl, noop = _clock_ports(st), N.libinfo(), [], []
    for op in ops:
        kind = op.get("op")
        if kind == "resize":
            inst, cell = op["instance"], op["cell"]
            if inst not in nl.insts:
                raise EcoError(f"resize: no instance {inst}")
            if cell not in lib:
                raise EcoError(f"resize: no library cell {cell}")
            if not N.usable(cell):
                raise EcoError(f"resize: {cell} is a special-purpose cell excluded from this flow")
            old = nl.cell(inst)
            if N.function_signature(old) != N.function_signature(cell):
                raise EcoError(f"resize {inst}: {cell} is not functionally identical to {old} (pins or logic differ)")
            outs = [n for p, n in nl.insts[inst][1].items() if lib[old]["pins"][p]["dir"] == "output"]
            if N.is_buffer(old) and nl.root_driver(outs[0])[1] in clocks:
                raise EcoError(f"resize {inst}: clock-tree cell; the clock network is out of scope for ECO")
            tcl.append(f"eco_resize {_tcl_name(inst)} {cell}")
        elif kind == "buffer_net":
            net, cell, mf = op["net"], op.get("cell", "sky130_fd_sc_hd__buf_4"), int(op.get("max_fanout", 12))
            if net not in nl.driver or net not in nl.loads:
                raise EcoError(f"buffer_net: no driven net {net}")
            if not N.is_buffer(cell) or not N.usable(cell):
                raise EcoError(f"buffer_net: {cell} is not a buffer")
            if not 2 <= mf <= 64:
                raise EcoError("buffer_net: max_fanout must be 2..64")
            root = nl.root_driver(net)
            if root[0] == "<port>" and root[1] in clocks or any(lib[nl.cell(i)]["pins"][p]["clock"] for i, p in nl.loads[net]):
                raise EcoError(f"buffer_net {net}: clock net; the clock network is out of scope for ECO")
            if nl.fanout(net) <= mf:
                noop.append((net, nl.fanout(net), mf))
            tcl.append(f"eco_buffer_net {_tcl_name(net)} {cell} {mf}")
        elif kind == "repeater":
            net, cell, pos = op["net"], op.get("cell", "sky130_fd_sc_hd__buf_4"), float(op.get("position", 0.0))
            if net not in nl.driver or not (nl.loads.get(net) or nl.out_ports(net)):
                raise EcoError(f"repeater: no driven net {net} with a load on it")
            if not N.is_buffer(cell) or not N.usable(cell):
                raise EcoError(f"repeater: {cell} is not a buffer")
            if not 0.0 <= pos <= 1.0:
                raise EcoError("repeater: position must be 0..1 (0 = at the driver, 1 = at the centre of the loads)")
            root = nl.root_driver(net)
            if root[0] == "<port>" and root[1] in clocks or any(lib[nl.cell(i)]["pins"][p]["clock"] for i, p in nl.loads.get(net, [])):
                raise EcoError(f"repeater {net}: clock net; the clock network is out of scope for ECO")
            tcl.append(f"eco_repeater {_tcl_name(net)} {cell} {pos}")
        elif kind == "hold_delay":
            pin, cell, count = op["pin"], op.get("cell", "sky130_fd_sc_hd__dlygate4sd1_1"), int(op.get("count", 1))
            inst, _, pname = pin.rpartition("/")
            if inst not in nl.insts or pname not in nl.insts[inst][1]:
                raise EcoError(f"hold_delay: no pin {pin}")
            pinfo = lib[nl.cell(inst)]["pins"].get(pname, {})
            if not N.is_flop(nl.cell(inst)) or pinfo.get("dir") != "input" or pinfo.get("clock"):
                raise EcoError(f"hold_delay {pin}: must be a data input pin of a flip-flop (the failing hold endpoint)")
            if not N.is_buffer(cell) or not any(k in cell for k in HOLD_CELLS):
                raise EcoError(f"hold_delay: {cell} is not a delay cell; allowed families: {', '.join(HOLD_CELLS)}")
            if not 1 <= count <= 4:
                raise EcoError("hold_delay: count must be 1..4")
            tcl.append(f"eco_hold_delay {_tcl_name(pin)} {cell} {count}")
        elif kind == "reroute":
            net = op.get("net")
            if not routed:
                raise EcoError("reroute is for a routed ECO only (`eco --routed`): it removes the wires of a net of the kept detailed route and routes it again")
            if net not in nl.driver:
                raise EcoError(f"reroute: no driven net {net}")
            root = nl.root_driver(net)
            if root[0] == "<port>" and root[1] in clocks or any(lib[nl.cell(i)]["pins"][p]["clock"] for i, p in nl.loads.get(net, [])):
                raise EcoError(f"reroute {net}: clock net; the clock network is out of scope for ECO")
            tcl.append(f"eco_reroute {_tcl_name(net)}")
        else:
            raise EcoError(f"unknown op {kind!r}; allowed: resize, buffer_net, repeater, hold_delay, reroute (routed ECO only)")
    if noop:
        raise EcoError("buffer_net would insert nothing on these nets (fanout already <= max_fanout); lower max_fanout or drop them: "
                       + ", ".join(f"{n} (fanout {f}, max_fanout {m})" for n, f, m in noop[:30]))
    return tcl


def _drv_pins(report: dict) -> set:
    d = cluster.drv_rows(report)
    return {(k, r["pin"]) for k in ("max_slew", "max_capacitance") for r in d[k]}


def _drv_nets(report: dict, nl: N.Netlist) -> dict:
    return {d["net"]: d["max_slew_pins"] + d["max_capacitance_pins"] for d in cluster.drv_clusters(report, nl)["nets"]}


def _guard_drv(pre: dict, post: dict, nl0: N.Netlist, nl1: N.Netlist) -> dict | None:
    """Gate 5 again in the guard-band view (run.DRV_GUARD_CAP_SCALE), when both runs carry it."""
    if not all(isinstance(r.get("corners"), dict) and cluster.has_guard(r) for r in (pre, post)):
        return None
    d = [{(k, r["pin"]) for k in ("max_slew", "max_capacitance") for r in cluster.drv_rows(rep, True)[k]} for rep in (pre, post)]
    n = [{x["net"] for x in cluster.drv_clusters(rep, nl, guard=True)["nets"]} for rep, nl in ((pre, nl0), (post, nl1))]
    new = sorted(n[1] - n[0])
    return {"view": post["corners"][SETUP_CORNER]["drv_guard"]["view"], "pass": not new and len(d[1]) <= len(d[0]),
            "violating_pins": [len(d[0]), len(d[1])], "violating_nets": [len(n[0]), len(n[1])],
            "newly_violating_nets": new[:20], "newly_violating_net_count": len(new), "_new": new}


def _hold_margin(pre: dict, post: dict) -> dict | None:
    """Gate 4 again with the routing margin (run.HOLD_ROUTE_MARGIN_NS) as the required hold slack, when both runs
    carry it: no endpoint that had the margin may lose it, and the worst endpoint below it may not get worse."""
    low = [R.below_hold_margin(r) if isinstance(r.get("corners"), dict) else None for r in (pre, post)]
    if None in low:
        return None
    hm = post["corners"][HOLD_CORNER]["hold_margin"]
    m = hm["required_slack_ns"]
    s0, s1 = ({p["endpoint"]: p["slack_ns"] for p in rows} for rows in low)
    new = sorted(set(s1) - set(s0), key=lambda e: s1[e])
    worst = [min(list(s.values()) + [m]) for s in (s0, s1)]
    short = [round(sum(m - v for v in s.values()), 6) for s in (s0, s1)]
    worse = sorted((e for e in s1 if e in s0 and s1[e] < s0[e] - EPS), key=lambda e: s1[e] - s0[e])
    return {"view": hm["view"], "required_slack_ns": m, "pass": not new and not worse and worst[1] >= worst[0] - EPS,
            "endpoints_below_margin_that_got_worse": [{"endpoint": e, "slack_ns": [s0[e], s1[e]]} for e in worse[:20]], "got_worse_count": len(worse),
            "endpoints_below_margin": [len(s0), len(s1)], "worst_slack_ns": worst, "total_shortfall_ns": short,
            "newly_below_margin": new[:20], "newly_below_margin_count": len(new),
            "_better": worst[1] > worst[0] + EPS or short[1] < short[0] - EPS}


def gate(pre: dict, post: dict, equivalent: bool, ops_log: list[str], nl0: N.Netlist, nl1: N.Netlist, tol: float = 0.0,
         route_drc: list | None = None, routable: dict | None = None) -> dict:
    """route_drc [before, after]: violations of the detailed route (routed ECO mode only). Gate 5 then also requires
    that the patched route has no more of them than the route it was made in (a stricter gate 5, never a looser one),
    and fewer of them counts as an improvement for gate 3.
    routable: the routability gate (routability.gate) of a global-route ECO; None in routed mode, where the route itself
    is measured (gate 5)."""
    a, b = pre["corners"], post["corners"]
    s0, s1 = a[SETUP_CORNER]["setup"], b[SETUP_CORNER]["setup"]
    h0, h1 = a[HOLD_CORNER]["hold"], b[HOLD_CORNER]["hold"]
    hs0 = {p["endpoint"]: p["slack_ns"] for p in a[HOLD_CORNER]["violators"]["hold"]}
    hs1 = {p["endpoint"]: p["slack_ns"] for p in b[HOLD_CORNER]["violators"]["hold"]}
    hold0, hold1 = set(hs0), set(hs1)
    hold_worse = sorted((e for e in hs1 if e in hs0 and hs1[e] < hs0[e] - EPS), key=lambda e: hs1[e] - hs0[e])
    e0 = {p["endpoint"]: p["slack_ns"] for p in a[SETUP_CORNER]["violators"]["setup"]}
    e1 = {p["endpoint"]: p["slack_ns"] for p in b[SETUP_CORNER]["violators"]["setup"]}
    new_setup = sorted(set(e1) - set(e0))
    slip = max([e0[k] - e1[k] for k in e1 if k in e0] + [s0["wns_ns"] - s1["wns_ns"], 0.0])
    tns_slip = max(s0["tns_ns"] - s1["tns_ns"], 0.0)
    setup_ok = not new_setup and slip <= tol + EPS and tns_slip <= tol * max(len(e0), 1) + EPS
    d0, d1 = _drv_pins(pre), _drv_pins(post)
    n0, n1 = _drv_nets(pre, nl0), _drv_nets(post, nl1)
    new_nets = sorted(set(n1) - set(n0))
    # Design rules are enforced in both views: the plain estimate (as before) and the guard band, which is what
    # holds after detailed route. The improvement test of gate 3 counts pins in the guard band when it is measured.
    gb = _guard_drv(pre, post, nl0, nl1)
    drv_better = len(d1) < len(d0) if gb is None else gb["violating_pins"][1] < gb["violating_pins"][0]
    all_new = sorted(set(new_nets) | set(gb.pop("_new") if gb else []))
    # Hold is enforced twice as well: against zero (as before) and against the routing margin.
    hm = _hold_margin(pre, post)
    hold_better = bool(hm and hm.pop("_better"))
    failed_ops = [ln for ln in ops_log if ln.startswith("FAIL")]
    gates = {
        "ops_all_applied": {"pass": not failed_ops, "failed": failed_ops},
        "setup_not_worse": {"pass": setup_ok, "new_failing_endpoints": new_setup[:20],
                            "worst_slip_of_a_failing_endpoint_ns": round(slip, 6), "tolerance_ns": round(tol, 6),
                            "tolerance_used_ns": round(slip, 6) if setup_ok and slip > EPS else 0.0,
                            "note": "no passing endpoint may fail; an already-failing endpoint may slip by at most the tolerance "
                                    "(re-route noise); the tolerance is drawn from a fixed budget per workspace",
                            "wns_ns": [s0["wns_ns"], s1["wns_ns"]], "tns_ns": [s0["tns_ns"], s1["tns_ns"]],
                            "failing_endpoints": [s0["failing_endpoints"], s1["failing_endpoints"]], "corner": SETUP_CORNER},
        "something_improves": {"pass": s1["wns_ns"] > s0["wns_ns"] + EPS or s1["tns_ns"] > s0["tns_ns"] + EPS or drv_better
                               or h1["wns_ns"] > h0["wns_ns"] + EPS or h1["tns_ns"] > h0["tns_ns"] + EPS or hold_better
                               or (route_drc is not None and route_drc[1] < route_drc[0]),
                               "note": "setup WNS, setup TNS, hold WNS, hold TNS, hold below the routing margin (worst slack or total "
                                       "shortfall), the number of design-rule pins, or (routed ECO) the number of route violations must improve",
                               "design_rule_pins_counted_in": gb["view"] if gb else R.plain_view(post)},
        "hold_not_worse": {"pass": not (hold1 - hold0) and not hold_worse and h1["wns_ns"] >= h0["wns_ns"] - EPS and (hm is None or hm["pass"]),
                           "failing_endpoints_that_got_worse": [{"endpoint": e, "slack_ns": [hs0[e], hs1[e]]} for e in hold_worse[:20]],
                           "got_worse_count": len(hold_worse),
                           "wns_ns": [h0["wns_ns"], h1["wns_ns"]], "tns_ns": [h0["tns_ns"], h1["tns_ns"]],
                           "failing_endpoints": [h0["failing_endpoints"], h1["failing_endpoints"]], "new_violating_endpoints": sorted(hold1 - hold0)[:20], "corner": HOLD_CORNER,
                           "routing_margin": hm,
                           "note": "no new failing endpoint, no failing endpoint with less slack than before, and the worst slack not worse, tested twice: with zero as the required hold slack "
                                   "(wns_ns, tns_ns, failing_endpoints) and with the routing margin as the required slack (routing_margin: "
                                   "margin for detailed route); both must pass. No tolerance in either"},
        "no_new_design_rule_violations": {
            "pass": not new_nets and len(d1) <= len(d0) and (gb is None or gb["pass"]) and (route_drc is None or route_drc[1] <= route_drc[0]),
            "violating_pins": [len(d0), len(d1)], "violating_nets": [len(n0), len(n1)],
            "newly_violating_nets": all_new[:20], "newly_violating_net_count": len(all_new),
            "view": R.plain_view(post) + (" AND " + gb["view"] if gb else ""), "guard_band": gb,
            "route_drc_violations": route_drc,
            "note": "no net that was clean may violate max slew / max capacitance, and the total number of violating pins may not rise; "
                    "new buffer inputs on a net that already violated are counted in the total, not as a new violation. "
                    "violating_pins / violating_nets are the plain estimate; guard_band holds the same test with wire "
                    "capacitance scaled up (margin for detailed route), and both must pass. In a routed ECO the parasitics are extracted "
                    "from the kept detailed route, the guard band (a stand-in for extraction) is not applied, and route_drc_violations "
                    "[before, after] (violations of the detailed route) may not rise"},
        "function_preserved": {"pass": equivalent, "method": "netlists compared with buffers removed: every non-buffer cell must keep "
                               "its logic function and the same source on every input, and every output port the same source"},
        "routability_not_worse": routable if routable is not None else RB.routed_note(),
    }
    return {"accepted": all(g["pass"] for g in gates.values()), "gates": gates}


def _gate_view(ws, st: dict) -> tuple[Path, list[str]]:
    """Constraints the gate is measured under: those in force plus pending proposals.

    A pending proposal is backed by a tool-made proof, so the paths it covers are not
    real violations; without this, a patch can be rejected because such a path moved.
    Nothing is applied: the workspace's constraints in force stay as they are."""
    pend = [p for p in st["proposals"] if p["status"] == "pending_human_approval"]
    if not pend:
        return ROOT / st["sdc"], []
    f = W.path(ws) / "gate_view.sdc"
    text = (ROOT / st["sdc"]).read_text().rstrip("\n") + "\n# gate view only: pending proof-backed proposals\n"
    for p in pend:
        text += "\n".join(ln for ln in p["lines"] if ln not in text) + "\n"
    f.write_text(text)
    return f, [p["id"] for p in pend]


def _attempt(ws, st: dict, ops: list[dict], out: Path, tag: str, nl0: N.Netlist, pre_gate: dict, gate_sdc: Path, label: str, hold: str = "none", views: dict | None = None,
             in_run: bool = False, cur: dict | None = None, route0: tuple | None = None):
    """One attempt: place and route `ops`, then every gate. With `in_run`, a placement whose resizes push a clean net
    over a design rule stops before anything is timed (phys.eco) and the patch is placed again without those resizes;
    they are returned in ph["taken_out"] and the caller takes them out of the patch. What is gated is always a
    complete placement of exactly the operations that remain."""
    out.mkdir(parents=True, exist_ok=True)
    pre_drv, taken = None, []
    if in_run and cluster.has_guard(pre_gate):
        pre_drv = {"plain": set(B._drv_net_names(pre_gate, nl0)), "guard": set(B._drv_net_names(pre_gate, nl0, True))}
    cur = cur or st["current"]
    if W.routed(cur):   # routed ECO: the patch goes into the kept detailed route (no in-run check, cells outside the patch held)
        tcl = validate(st, nl0, ops, True)
        (out / "ops.json").write_text(json.dumps(ops, indent=1))
        (out / "ops.tcl").write_text("\n".join(tcl) + "\n")
        ph = phys.eco_routed(ROOT / cur["db"], ROOT / st["sdc"], out / "ops.tcl", out, tag, phys.route_violation_nets(ROOT / cur["route"]["drc_report"]))
    for rnd in range(0 if W.routed(cur) else IN_RUN_ROUNDS + 1):
        tcl = validate(st, nl0, ops)
        (out / "ops.json").write_text(json.dumps(ops, indent=1))
        (out / "ops.tcl").write_text("\n".join(tcl) + "\n")
        check = pre_drv is not None and rnd < IN_RUN_ROUNDS and len(ops) > 1 and any(o.get("op") == "resize" for o in ops)
        ph = phys.eco(ROOT / cur["db"], ROOT / st["sdc"], out / "ops.tcl", out, tag, hold, pre_drv if check else None, R.DRV_GUARD_CAP_SCALE)
        if not ph.get("stopped"):
            break
        over = {r["instance"]: r for r in ph["over_limit"]}
        if len(over) >= len(ops):   # nothing would be left: place the patch as it is and let the gates give the verdict
            pre_drv = None
            continue
        shutil.copy(out / "pnr.log", out / f"pnr.in_run{rnd}.log")
        taken += [r | {"placement": rnd, "log": rel(out / f"pnr.in_run{rnd}.log")} for r in over.values()]
        ops = [o for o in ops if not (o.get("op") == "resize" and o["instance"] in over)]
    ph["taken_out"] = taken
    nl1 = N.read(ROOT / ph["netlist"])
    post_gate = W.sta(ws, st, ph, gate_sdc, label)
    tol = max(0.0, min(SETUP_TOL_NS, SETUP_TOL_BUDGET_NS - st.get("setup_tolerance_used_ns", 0.0)))
    same = nl0.canonical() == nl1.canonical()
    rd = [cur["route"]["route_drc_violations"], ph["route"]["route_drc_violations"]] if W.routed(cur) else None
    rg = None
    if route0 is not None:   # global-route ECO: routability of the patched design against the design before it and the start
        ph["routability"] = RB.of(W.path(ws), ROOT / ph["db"], ROOT / st["sdc"])
        rg = RB.gate(route0[0], route0[1], ph["routability"])
    run_gate = lambda a, b: gate(a, b, same, ph["ops_log"], nl0, nl1, tol, rd, rg)
    g = V.judge(run_gate, run_gate(pre_gate, post_gate), views, ws, st, ph, pre_gate, post_gate, label)   # views flagged by findings
    return ph, post_gate, g, nl1


def _left_out(op: dict, why: list[dict]) -> dict:
    """A dropped op with the reason, for the result and dropped_ops.json."""
    if not why:
        return op | {"dropped_because": "structure singles out no operation (nothing links one to the failure, or every one is linked to it), so the "
                                        "patch was tried in halves and this half was left out; it is not known to be at fault: submit it again as its own patch"}
    if why[0].get("in_run"):
        w = why[0]
        return op | {"dropped_because": f"left out inside the attempt, before the gates: with the patch placed and routed, net {w['what']} (driver {w['driver']}), "
                                        f"which this cell loads or drives, was clean and violated max slew / max capacitance in the {w['in_run']} "
                                        f"(design-rule check of the place-and-route run, {w['log']}); the patch was placed again without this resize. "
                                        "Strengthen that driver in the same patch (resize it, or `repeater` / `buffer_net` on the net), then resize this cell",
                     "upstream_nets": [w["what"]], "upstream_drivers": [w["driver"]] if w["driver"] else []}
    text = "; ".join(dict.fromkeys(f"{w['link']} {'net' if w['gate'].startswith('no_new') else 'the path to'} {w['what']} ({w['gate']})"
                                   for w in why[:4]))
    up = [w for w in why if w["link"] == "loads" and w["gate"] == "no_new_design_rule_violations"]
    return op | {"dropped_because": text} | ({"upstream_nets": sorted({w["what"] for w in up}),
                                              "upstream_drivers": sorted({w["driver"] for w in up if w["driver"]})} if up else {})


def apply(ws, st: dict, ops: list[dict], reason: str, auto_trim: bool = True, routed: bool = False) -> dict:
    """One ECO patch through every gate (see _apply). An attempt is marked in state.json before anything runs and the
    mark is removed when it ends, accepted, rejected, refused or with a tool error. A mark that is still there at the
    next `eco` is an attempt whose process was stopped while it ran (its timing is on disk before the verdict is
    recorded): it is booked as an interrupted attempt and costs what a rejected patch costs."""
    if st.get("eco_in_progress"):
        st.setdefault("eco_interrupted", []).append(st.pop("eco_in_progress"))
    st["eco_in_progress"] = {"would_be": f"E{len(st['eco']) + 1:02d}", "operations": len(ops) if isinstance(ops, list) else None,
                             "reason": str(reason)[:200], "started": time.strftime("%Y-%m-%dT%H:%M:%S")}
    W.save(ws, st)
    try:
        return _apply(ws, st, ops, reason, auto_trim, routed)
    except Exception:
        st = W.load(ws)   # what the attempt itself saved (runs it made) stays; only the mark goes
        st.pop("eco_in_progress", None)
        W.save(ws, st)
        raise


def _apply(ws, st: dict, ops: list[dict], reason: str, auto_trim: bool = True, routed: bool = False) -> dict:
    """routed: a routed ECO (routed.py): the patch is made in the detailed route of the latest signoff (or of the routed
    design in force) and keeps that route. Once a routed ECO is accepted, every later ECO of the workspace is routed."""
    bud = B.budget(st["eco"], st.get("eco_interrupted", ()))
    if bud["exhausted"]:
        raise EcoError(f"ECO budget exhausted: {bud['exhausted_because']} ({bud['points_used']} of {bud['points_total']} points used). "
                       "No further patch is run in this workspace. Record what remains as findings and run `report`.")
    routed = routed or W.routed(st["current"])
    cur = RT.source(st) if routed else st["current"]
    nl0 = N.read(ROOT / cur["netlist"])
    validate(st, nl0, ops, routed)
    eid = f"E{len(st['eco']) + 1:02d}"
    base = W.path(ws) / "eco" / eid
    gate_sdc, pending = _gate_view(ws, st)
    pre = V._pre(ws, st, cur, ROOT / st["sdc"], f"eco-{eid}-routed-pre") if cur is not st["current"] else W.report_of(st)
    pre_gate = W.sta(ws, st, cur, gate_sdc, f"eco-{eid}-pre") if pending else pre
    views = V.prepare(ws, st, cur, pre_gate, eid)
    # Operations on paths the workspace's own evidence explains as a constraint bug are left out before anything is run,
    # unless a design-rule violation on that net or a still-failing path through the target justifies them (see cbpath).
    cb = C.prepare(ws, st, cur, pre, pre_gate, gate_sdc, pending, eid)
    cb_keep, cb_left, cb_marked = C.screen(cb, ops, nl0, pre)
    if cb_left:
        if not cb_keep:
            W.save(ws, st)   # keeps the runs just made; no ECO is recorded
            raise EcoError(f"patch refused before it was applied (nothing was changed, no budget cost): all {len(ops)} operation(s) are on paths that "
                           f"fail only because of a constraint bug by this workspace's evidence (explained-view run {cb['run_id']}), and none acts "
                           f"on a net with a design-rule violation or on a path that still fails in that view. First: {cb_left[0]['left_out_because']}")
        ops = [ops[i] for i in cb_keep]
        validate(st, nl0, ops, routed)

    # Retry with operations left out. Every attempt is a full run through every gate, unchanged; an attempt is
    # only ever made with fewer of the submitted operations, never with a relaxed check.
    # Legalisation escalates once, from shifting the patch's neighbours to holding every other cell in place,
    # when a failure has no structural link to the patch (it then comes from cells and wires that were moved).
    # Routability (global-route ECO): usage of the design the workspace started from and of the design before this patch.
    route0 = None if routed else (RB.start(W.path(ws), st), RB.of(W.path(ws), ROOT / cur["db"], ROOT / st["sdc"]))
    submitted, live, why_out, alts, steps, first, first_why, tries, hold, reverted = ops, list(range(len(ops))), {}, [], [], None, None, 0, HOLD_FIRST, 0
    if not any(o.get("op") == "resize" for o in ops) or routed:
        hold = HOLD_FIRST_INSERT_ONLY
    while True:
        ops = [submitted[i] for i in live]
        out = base if tries == 0 else base / f"trim{tries}"
        try:
            res = _attempt(ws, st, ops, out, f"{eid.lower()}t{tries}", nl0, pre_gate, gate_sdc, f"eco-{eid}" + (f"-trim{tries}" if tries else ""), hold, views,
                           auto_trim and IN_RUN_CHECK and len(ops) > 1, **({"cur": cur} if routed else {"route0": route0}))
        except OpenSTAError as x:
            if not tries:
                if isinstance(x, phys.Unresolved):   # found by the tool before it changed anything: refused, not judged, no budget cost
                    shutil.rmtree(base, ignore_errors=True)
                    raise EcoError(f"patch refused before it was applied (nothing was changed, no budget cost): {x}. "
                                   "Take names from `sta-loop net` / `drv` / `path` on the current design.") from None
                raise
            # A retry the tools could not complete (e.g. no legal placement or route for it) decides nothing:
            # try the other half if there is one, otherwise the verdict of the last completed attempt stands.
            steps.append({"attempt": tries, "operations": len(ops), "accepted": False, "other_cells": "held in place" if hold == "all" else "may be shifted",
                          "tool_error": str(x).strip().splitlines()[-1][:200], "then": "retried with the other half" if alts and tries < MAX_RETRIES else None})
            if alts and tries < MAX_RETRIES:
                live, tries = alts.pop(0), tries + 1
                continue
            live, out, ops = done
            break
        ph, post_gate, g, nl1 = res
        back, nback = {r["instance"]: r for r in ph.get("taken_out", [])}, 0
        if back:   # resizes the in-run check took out are not in the design that was gated: they leave the patch, with the reason
            gone = {i for i, o in zip(live, ops) if o.get("op") == "resize" and o["instance"] in back}
            for i in gone:
                r, drv = back[submitted[i]["instance"]], nl0.driver.get(back[submitted[i]["instance"]]["net"])
                why_out[i] = [{"link": "loads", "gate": "no_new_design_rule_violations", "what": r["net"], "in_run": B.GUARD if r["view"] == "guard" else B.ESTIMATE, "log": r["log"],
                               "driver": None if drv is None else f"port {drv[1]}" if drv[0] == "<port>" else f"{drv[0]}/{drv[1]} ({nl0.cell(drv[0])})"}]
            reverted, nback = reverted + len(gone), len(gone)
            live = [i for i in live if i not in gone]
            ops = [submitted[i] for i in live]
        done = (live, out, ops)
        first = first or (out, ops, ph, post_gate, g)
        drop, split, nxt, quiet = {}, False, None, hold
        if not g["accepted"]:
            offs = B.offenders(pre_gate, post_gate, g["gates"], nl0, nl1, views)
            drop, split = B.plan(g["gates"], offs, ops, nl0)
            why = B.explain(offs, ops) + B.route_why(g["gates"], ops)
            first_why = first_why or why
            if auto_trim and tries < MAX_RETRIES:
                if hold != "all" and HOLD_ESCALATE and B.unexplained(offs) and all(k in B.SIDE_EFFECT_GATES for k, v in g["gates"].items() if not v["pass"]):
                    quiet = "all"
                if drop or quiet != hold:
                    nxt = [i for j, i in enumerate(live) if j not in drop]
                    why_out.update({live[j]: w for j, w in drop.items()})
                elif alts:
                    nxt = alts.pop(0)
                elif split:
                    nxt, alts = live[:len(live) // 2], [live[len(live) // 2:]]
        then = ([f"without {len(drop)} operation(s) linked to the failure"] if drop else []) + \
               (["with every cell outside the patch held in place"] if quiet != hold else []) + \
               ([f"with {len(nxt)} of these operations (halves)"] if nxt is not None and not drop and quiet == hold else [])
        steps.append({"attempt": tries, "operations": len(ops), "left_out_in_run": nback, "accepted": g["accepted"], "post_run_id": post_gate["run_id"],
                      "other_cells": "held in place" if hold == "all" else "may be shifted",
                      "failed_gates": [k for k, v in g["gates"].items() if not v["pass"]],
                      "then": None if g["accepted"] or nxt is None else "retried " + " and ".join(then)})
        if nxt is None:
            break
        live, tries, hold = nxt, tries + 1, quiet
    dropped = [_left_out(submitted[i], why_out.get(i, [])) for i in range(len(submitted)) if i not in set(live)]
    if not g["accepted"]:   # nothing is kept: the record is the first attempt, the retries are listed under auto_trim
        out, ops, ph, post_gate, g = first

    if dropped:
        (base / "dropped_ops.json").write_text(json.dumps(dropped, indent=1))
    # Timing under the constraints in force, for the record and for the next clustering step.
    post = W.sta(ws, st, ph, ROOT / st["sdc"], f"eco-{eid}-inforce") if pending else post_gate
    hp, hq = R.headline(pre), R.headline(post)
    rec = {"id": eid, "reason": reason, "operations": len(ops), "ops": rel(out / "ops.json"), "ops_log": ph["ops_log"][:40],
           "accepted": g["accepted"], "gates": g["gates"], "design_rule_view": g["gates"]["no_new_design_rule_violations"]["view"],
           "gate_measured_under": {"sdc": rel(gate_sdc), "pending_proposals_included": pending,
                                   "pre_run_id": pre_gate["run_id"], "post_run_id": post_gate["run_id"]},
           "gate_views": V.record(ws, views, eid),
           "constraint_bug_paths": C.record(ws, cb, eid, cb_left, cb_marked, ops, g["accepted"]),
           "under_constraints_in_force": {"setup_wns_ns": [hp["setup"]["wns_ns"], hq["setup"]["wns_ns"]],
                                          "setup_tns_ns": [hp["setup"]["tns_ns"], hq["setup"]["tns_ns"]],
                                          "setup_failing_endpoints": [hp["setup"]["failing_endpoints"], hq["setup"]["failing_endpoints"]]},
           "why_rejected_as_submitted": first_why,
           "auto_trim": {"retries": tries, "attempts": steps, "dropped_count": len(dropped) if g["accepted"] else 0,
                         "dropped_ops": dropped[:40] if g["accepted"] else [],
                         "all_dropped_ops": rel(base / "dropped_ops.json") if dropped and g["accepted"] else None,
                         "tried_without": None if g["accepted"] or not dropped else rel(base / "dropped_ops.json"),
                         "left_out_in_run": reverted,
                         "note": "every attempt passes through all gates unchanged; operations are only ever left out. left_out_in_run: resizes left out "
                                 "inside an attempt, before the gates, because the place-and-route run measured a clean net they load or drive over a "
                                 "design rule once routed; the attempt was then placed again without them"},
           "pre_run_id": pre["run_id"], "post_run_id": post["run_id"],
           "setup_tolerance": {"used_before_ns": st.get("setup_tolerance_used_ns", 0.0), "budget_ns": SETUP_TOL_BUDGET_NS},
           "area_um2": [ph["area_before"]["area_um2"], ph["area_after"]["area_um2"]], "pnr_log": ph["log"],
           "routed": RT.record(cur, ph, steps) if routed else None,
           "routability": None if routed or not ph.get("routability") else {
               "start_usage_pct": route0[0]["usage_pct"], "usage_pct": [route0[1]["usage_pct"], ph["routability"]["usage_pct"]],
               "limit_pct": RB.limit(route0[0]["usage_pct"]), "gate": g["gates"]["routability_not_worse"]["pass"],
               "seconds_this_patch": sum(0 if x.get("cached") else x["seconds"] for x in (route0[1], ph["routability"]))},
           "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    low = R.below_hold_margin(post_gate) if g["accepted"] else None
    if low is not None:   # what an accepted patch leaves below the routing margin: a hold fix is finished only when this is empty
        pins = {o["pin"] for o in ops if o.get("op") == "hold_delay"}
        rec["hold_below_routing_margin_after"] = {
            "required_slack_ns": R.HOLD_ROUTE_MARGIN_NS, "run_id": post_gate["run_id"], "endpoints": len(low),
            "of_which_failing": sum(1 for p in low if p["slack_ns"] < 0),
            "delayed_by_this_patch_and_still_below": [{"endpoint": p["endpoint"], "slack_ns": p["slack_ns"]} for p in low if p["endpoint"] in pins][:40],
            "note": "endpoints with less hold slack than the routing margin in the gate view after this patch; they are expected to "
                    "fail hold after detailed route. `clusters` lists them"}
    st["eco"].append(rec)
    st.pop("eco_in_progress", None)
    rec["budget"] = B.budget(st["eco"], st.get("eco_interrupted", ()))
    # Layout databases and parasitics are large; keep them only for the design the workspace now points at.
    keep = out if g["accepted"] else None
    stale = [base] + sorted(base.glob("trim*")) + ([(ROOT / cur["db"]).parent] if g["accepted"] and (W.path(ws) / "eco") in (ROOT / cur["db"]).parents else [])
    for d in stale:
        if d != keep:
            for f in ("design.odb", "parasitics.spef"):
                (d / f).unlink(missing_ok=True)
    if g["accepted"]:
        V.accepted(st, g)
        st["setup_tolerance_used_ns"] = round(st.get("setup_tolerance_used_ns", 0.0) + g["gates"]["setup_not_worse"]["tolerance_used_ns"], 6)
        st["current"] = {"netlist": ph["netlist"], "spef": ph["spef"], "db": ph["db"], "seq": cur["seq"] + 1, "run_id": post["run_id"]}
        if routed:
            st["current"] |= RT.in_force(eid, ph)
    rec["current_netlist"] = st["current"]["netlist"]
    W.save(ws, st)
    return rec | {"state": "ADVANCED to the patched design" if g["accepted"] else "UNCHANGED (patch rejected and discarded)",
                  "current_netlist_note": "current_netlist is the design in force after this patch (what `net`, `drv`, `clusters` and the next ECO read)"
                  + (f". It is the retry that passed; {rel(base / 'netlist.v')} is the patch as submitted, which was rejected: do not read that one"
                     if g["accepted"] and tries else "" if g["accepted"] else ". It is unchanged; the files under this ECO's directory are a discarded attempt")}
