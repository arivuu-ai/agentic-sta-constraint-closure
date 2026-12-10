"""ECO patches (cell resize, buffer trees) and the acceptance gate.

A patch is applied in OpenROAD, re-timed in OpenSTA, and kept only if every
gate passes. A rejected patch leaves the workspace exactly as it was.
"""
import json
import re
import time
from pathlib import Path

from . import cluster, netlist as N, phys, run as R, sdc as S, view as V, ws as W
from .paths import HOLD_CORNER, ROOT, SETUP_CORNER, rel

EPS = 1e-4
# Re-routing after an ECO moves unrelated paths by a few picoseconds. A setup endpoint that was ALREADY failing may
# get worse by at most SETUP_TOL_NS per patch and SETUP_TOL_BUDGET_NS in total per workspace. A passing endpoint may
# never start failing. Hold has no tolerance at all: unlike setup, a hold failure cannot be recovered by lowering the
# clock frequency, and this loop has no hold-fixing ECO.
SETUP_TOL_NS = 0.010
SETUP_TOL_BUDGET_NS = 0.030
MAX_OPS = 400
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


def validate(st: dict, nl: N.Netlist, ops: list[dict]) -> list[str]:
    """Static checks before anything is run. Returns Tcl lines."""
    if not ops or len(ops) > MAX_OPS:
        raise EcoError(f"a patch needs 1..{MAX_OPS} operations")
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
        else:
            raise EcoError(f"unknown op {kind!r}; allowed: resize, buffer_net, hold_delay")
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


def gate(pre: dict, post: dict, equivalent: bool, ops_log: list[str], nl0: N.Netlist, nl1: N.Netlist, tol: float = 0.0) -> dict:
    a, b = pre["corners"], post["corners"]
    s0, s1 = a[SETUP_CORNER]["setup"], b[SETUP_CORNER]["setup"]
    h0, h1 = a[HOLD_CORNER]["hold"], b[HOLD_CORNER]["hold"]
    hold0 = {p["endpoint"] for p in a[HOLD_CORNER]["violators"]["hold"]}
    hold1 = {p["endpoint"] for p in b[HOLD_CORNER]["violators"]["hold"]}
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
                               or h1["wns_ns"] > h0["wns_ns"] + EPS or h1["tns_ns"] > h0["tns_ns"] + EPS,
                               "note": "setup WNS, setup TNS, hold WNS, hold TNS or the number of design-rule pins must improve",
                               "design_rule_pins_counted_in": gb["view"] if gb else "global-route estimate"},
        "hold_not_worse": {"pass": not (hold1 - hold0) and h1["wns_ns"] >= h0["wns_ns"] - EPS,
                           "wns_ns": [h0["wns_ns"], h1["wns_ns"]], "tns_ns": [h0["tns_ns"], h1["tns_ns"]],
                           "failing_endpoints": [h0["failing_endpoints"], h1["failing_endpoints"]], "new_violating_endpoints": sorted(hold1 - hold0)[:20], "corner": HOLD_CORNER},
        "no_new_design_rule_violations": {
            "pass": not new_nets and len(d1) <= len(d0) and (gb is None or gb["pass"]),
            "violating_pins": [len(d0), len(d1)], "violating_nets": [len(n0), len(n1)],
            "newly_violating_nets": all_new[:20], "newly_violating_net_count": len(all_new),
            "view": "global-route estimate" + (" AND " + gb["view"] if gb else ""), "guard_band": gb,
            "note": "no net that was clean may violate max slew / max capacitance, and the total number of violating pins may not rise; "
                    "new buffer inputs on a net that already violated are counted in the total, not as a new violation. "
                    "violating_pins / violating_nets are the plain estimate; guard_band holds the same test with wire "
                    "capacitance scaled up (margin for detailed route), and both must pass"},
        "function_preserved": {"pass": equivalent, "method": "netlists compared with buffers removed: every non-buffer cell must keep "
                               "its logic function and the same source on every input, and every output port the same source"},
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


def _blamed(ops: list[dict], nl0: N.Netlist, new_nets: list[str]) -> dict:
    """Resize ops whose cell loads a net that became a violator (more input capacitance): op index -> those nets."""
    bad, lib, res = set(new_nets), N.libinfo(), {}
    for i, op in enumerate(ops):
        if op.get("op") != "resize" or op["instance"] not in nl0.insts:
            continue
        cell, conns = nl0.insts[op["instance"]]
        hit = sorted({n for p, n in conns.items() if lib[cell]["pins"].get(p, {}).get("dir") == "input"} & bad)
        if hit:
            res[i] = hit
    return res


def _attempt(ws, st: dict, ops: list[dict], out: Path, tag: str, nl0: N.Netlist, pre_gate: dict, gate_sdc: Path, label: str, views: dict | None = None):
    tcl = validate(st, nl0, ops)
    out.mkdir(parents=True, exist_ok=True)
    (out / "ops.json").write_text(json.dumps(ops, indent=1))
    (out / "ops.tcl").write_text("\n".join(tcl) + "\n")
    ph = phys.eco(ROOT / st["current"]["db"], ROOT / st["sdc"], out / "ops.tcl", out, tag)
    nl1 = N.read(ROOT / ph["netlist"])
    post_gate = W.sta(ws, st, ph, gate_sdc, label)
    tol = max(0.0, min(SETUP_TOL_NS, SETUP_TOL_BUDGET_NS - st.get("setup_tolerance_used_ns", 0.0)))
    same = nl0.canonical() == nl1.canonical()
    run_gate = lambda a, b: gate(a, b, same, ph["ops_log"], nl0, nl1, tol)
    g = V.judge(run_gate, run_gate(pre_gate, post_gate), views, ws, st, ph, pre_gate, post_gate, label)   # views flagged by findings
    return ph, post_gate, g


def apply(ws, st: dict, ops: list[dict], reason: str, auto_trim: bool = True) -> dict:
    cur = st["current"]
    nl0 = N.read(ROOT / cur["netlist"])
    validate(st, nl0, ops)
    eid = f"E{len(st['eco']) + 1:02d}"
    base = W.path(ws) / "eco" / eid
    gate_sdc, pending = _gate_view(ws, st)
    pre = W.report_of(st)
    pre_gate = W.sta(ws, st, cur, gate_sdc, f"eco-{eid}-pre") if pending else pre
    views = V.prepare(ws, st, cur, pre_gate, eid)

    dropped, tries = [], 0
    while True:
        out = base if tries == 0 else base / f"trim{tries}"
        ph, post_gate, g = _attempt(ws, st, ops, out, f"{eid.lower()}t{tries}", nl0, pre_gate, gate_sdc, f"eco-{eid}" + (f"-trim{tries}" if tries else ""), views)
        only_drv = not g["accepted"] and all(v["pass"] for k, v in g["gates"].items() if k != "no_new_design_rule_violations")
        blame = _blamed(ops, nl0, g["gates"]["no_new_design_rule_violations"]["newly_violating_nets"]) if only_drv else []
        if not (auto_trim and blame and tries < 3 and len(blame) < len(ops)
                and g["gates"]["no_new_design_rule_violations"]["newly_violating_net_count"] <= 20):
            break
        dropped += [ops[i] | {"dropped_because": "its larger input load made an upstream net violate", "upstream_nets": nets,
                              "upstream_drivers": [nl0.driver[n][0] for n in nets if n in nl0.driver]} for i, nets in blame.items()]
        ops = [op for i, op in enumerate(ops) if i not in blame]
        tries += 1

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
           "under_constraints_in_force": {"setup_wns_ns": [hp["setup"]["wns_ns"], hq["setup"]["wns_ns"]],
                                          "setup_tns_ns": [hp["setup"]["tns_ns"], hq["setup"]["tns_ns"]],
                                          "setup_failing_endpoints": [hp["setup"]["failing_endpoints"], hq["setup"]["failing_endpoints"]]},
           "auto_trim": {"retries": tries, "dropped_count": len(dropped), "dropped_ops": dropped[:40],
                         "all_dropped_ops": rel(base / "dropped_ops.json") if dropped else None},
           "pre_run_id": pre["run_id"], "post_run_id": post["run_id"],
           "setup_tolerance": {"used_before_ns": st.get("setup_tolerance_used_ns", 0.0), "budget_ns": SETUP_TOL_BUDGET_NS},
           "area_um2": [ph["area_before"]["area_um2"], ph["area_after"]["area_um2"]], "pnr_log": ph["log"],
           "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    st["eco"].append(rec)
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
    W.save(ws, st)
    return rec | {"state": "ADVANCED to the patched design" if g["accepted"] else "UNCHANGED (patch rejected and discarded)"}
