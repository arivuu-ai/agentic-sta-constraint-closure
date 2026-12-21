"""Why a patch was rejected, which of its operations are structurally linked to the failure, and the attempt budget.

Pure functions over two recorded OpenSTA reports and the two netlists. Nothing here decides a gate:
the gates are evaluated in eco.gate(); this module only reads their verdicts, names the endpoints, pins
and nets behind a failure (every number copied from the two runs), and links them to patch operations
through netlist structure. A link is a reason to retry without those operations, never a reason to accept.
"""
from collections import Counter

from . import cluster, netlist as N, run as R
from .paths import HOLD_CORNER, SETUP_CORNER

EPS = 1e-4
TOP = 10
SIDE_EFFECT_GATES = ("setup_not_worse", "hold_not_worse", "no_new_design_rule_violations")
# Attempt budget, chosen from 39 recorded runs (266 attempts): the longest run of rejections that was
# followed by an accepted patch was 4, so the 5th rejection in a row ends ECO; accepted patches are cheap
# (a run that keeps improving is not cut at 12 attempts any more), rejected ones cost double.
MAX_REJECTED_IN_A_ROW = 5
BUDGET_POINTS = 24
COST = {True: 1, False: 2}


def desc(op: dict) -> str:
    k = op.get("op")
    if k == "resize":
        return f"resize {op['instance']} -> {op['cell'].replace('sky130_fd_sc_hd__', '')}"
    return f"{k} {op['net']}" if k in ("buffer_net", "repeater", "reroute") else f"hold_delay {op.get('pin')}"


def _orig(nl0: N.Netlist, nl1: N.Netlist, net: str):
    """Driver of `net` after the patch, walking back through cells the patch inserted, so that it names a
    driver that exists before the patch too. None if it cannot be resolved."""
    for _ in range(64):
        d = nl1.driver.get(net)
        if d is None or d[0] == "<port>" or d[0] in nl0.insts:
            return d
        ins = [n for p, n in nl1.insts[d[0]][1].items() if N.libinfo()[nl1.cell(d[0])]["pins"].get(p, {}).get("dir") == "input"]
        if len(ins) != 1:
            return None
        net = ins[0]
    return None


def touch(ops: list[dict], nl0: N.Netlist) -> list[tuple]:
    """Per op: (drivers of the nets it re-drives or splits, drivers of the nets it loads). Drivers are (inst, pin)."""
    lib, res = N.libinfo(), []
    for op in ops:
        edits, loads, k = set(), set(), op.get("op")
        if k == "resize" and op.get("instance") in nl0.insts:
            cell, conns = nl0.insts[op["instance"]]
            for p, n in conns.items():
                d = lib[cell]["pins"].get(p, {}).get("dir")
                if d == "output":
                    edits.add((op["instance"], p))
                elif d == "input" and n in nl0.driver:
                    loads.add(nl0.driver[n])
        elif k in ("buffer_net", "repeater") and op.get("net") in nl0.driver:
            edits.add(nl0.driver[op["net"]])
        elif k == "hold_delay":
            inst, _, p = op.get("pin", "").rpartition("/")
            n = nl0.net_of(inst, p) if inst in nl0.insts else None
            if n in nl0.driver:
                edits.add(nl0.driver[n])
        res.append((edits, loads - edits))
    return res


def _path_keys(p: dict, nl0, nl1) -> set:
    return {k for k in (_orig(nl0, nl1, s["net"]) for s in p.get("stages", []) if s.get("net")) if k}


def _endpoint(kind: str, p: dict, before, nl0, nl1) -> dict:
    return {"kind": kind, "endpoint": p["endpoint"], "startpoint": p["startpoint"], "slack_before_ns": before,
            "slack_after_ns": p["slack_ns"], "_keys": _path_keys(p, nl0, nl1)}


BASE, FLAGGED, ASIDE, ESTIMATE, GUARD = "base view", "flagged view", "set-aside endpoints (base view)", "global-route estimate", "guard band"


def _setup_rows(pre: dict, post: dict, tol: float, nl0, nl1, view: str, skip=()) -> list:
    e0 = {p["endpoint"]: p["slack_ns"] for p in pre["corners"][SETUP_CORNER]["violators"]["setup"] if p["endpoint"] not in skip}
    v1 = [p for p in post["corners"][SETUP_CORNER]["violators"]["setup"] if p["endpoint"] not in skip]
    rows = [_endpoint("started_failing", p, None, nl0, nl1) for p in v1 if p["endpoint"] not in e0]
    slipped = [p for p in v1 if p["endpoint"] in e0 and e0[p["endpoint"]] - p["slack_ns"] > EPS]
    over = [p for p in slipped if e0[p["endpoint"]] - p["slack_ns"] > tol + EPS]
    # Over the per-endpoint tolerance if any is; otherwise the gate failed on the sum, and every slip counts.
    # (The sum is tested here again so that a view the gate passed in contributes nothing.)
    total = sum(e0.values()) - sum(p["slack_ns"] for p in v1) > tol * max(len(e0), 1) + EPS
    rows += [_endpoint("slipped", p, e0[p["endpoint"]], nl0, nl1) for p in (over or ([] if rows or not total else slipped))]
    return [r | {"view": view} for r in rows]


def _hold_rows(pre: dict, post: dict, nl0, nl1, view: str) -> list:
    h0 = {p["endpoint"]: p["slack_ns"] for p in pre["corners"][HOLD_CORNER]["violators"]["hold"]}
    v1, w0 = post["corners"][HOLD_CORNER]["violators"]["hold"], pre["corners"][HOLD_CORNER]["hold"]["wns_ns"]
    rows = [_endpoint("started_failing", p, None, nl0, nl1) for p in v1 if p["endpoint"] not in h0]
    rows += [_endpoint("worse_than_worst_before" if p["slack_ns"] < w0 - EPS else "failing_and_got_worse", p, h0[p["endpoint"]], nl0, nl1) for p in v1
             if p["endpoint"] in h0 and p["slack_ns"] < h0[p["endpoint"]] - EPS]
    rows = [r | {"view": view} for r in rows]
    # The same two tests with the routing margin as the required slack (endpoints already named above are not repeated).
    m0, m1 = R.below_hold_margin(pre), R.below_hold_margin(post)
    if m0 is not None and m1 is not None:
        named, b0 = {r["endpoint"] for r in rows}, {p["endpoint"]: p["slack_ns"] for p in m0}
        need = post["corners"][HOLD_CORNER]["hold_margin"]["required_slack_ns"]
        wm = min(list(b0.values()) + [need])
        rows += [_endpoint("lost_the_routing_margin" if p["endpoint"] not in b0 else "worse_than_worst_before" if p["slack_ns"] < wm - EPS
                           else "below_the_margin_and_got_worse", p, b0.get(p["endpoint"]), nl0, nl1)
                 | {"view": f"{view}, hold routing margin", "required_slack_ns": need}
                 for p in m1 if p["endpoint"] not in named and (p["endpoint"] not in b0 or p["slack_ns"] < b0[p["endpoint"]] - EPS)]
    return rows


def _drv_rows(pre: dict, post: dict, counts: list, nl0, nl1, view: str, guard: bool) -> list:
    """Nets behind a design-rule failure in one view (plain estimate or guard band): nets that were clean in
    that view and violate now, and, if that view's pin total rose, nets that gained violating pins."""
    d0, d1 = cluster.drv_rows(pre, guard), cluster.drv_rows(post, guard)
    c0, nets = Counter(_drv_net_names(pre, nl0, guard)), {}
    more = counts[1] > counts[0]   # the total rose: nets that gained pins count too
    for kind in ("max_slew", "max_capacitance"):
        old = {r["pin"] for r in d0[kind]}
        for r in d1[kind]:
            net = _pin_net(nl1, r["pin"])
            if r["pin"] in old or net is None or (net in c0 and not more):
                continue
            d = nets.setdefault(net, {"kind": "net_started_violating" if net not in c0 else "more_pins_on_violating_net",
                                      "net": net, "view": view, "new_pins": 0, "worst_pin": None, "_keys": {_orig(nl0, nl1, net)} - {None}})
            d["new_pins"] += 1
            if d["worst_pin"] is None or r["slack"] < d["worst_pin"]["slack"]:
                d["worst_pin"] = {"pin": r["pin"], "check": kind, "value": r["value"], "limit": r["limit"], "slack": r["slack"]}
    c1 = Counter(_drv_net_names(post, nl1, guard))
    for d in nets.values():
        drv = nl1.driver.get(d["net"])
        d["driver"] = None if drv is None else (f"port {drv[1]}" if drv[0] == "<port>" else f"{drv[0]}/{drv[1]} ({nl1.cell(drv[0])})")
        d["fanout"] = nl1.fanout(d["net"])
        d["violating_pins"] = [c0.get(d["net"], 0), c1[d["net"]]]
    return [d for d in nets.values() if d["violating_pins"][1] > d["violating_pins"][0]]


def _merge(rows: list, key: str) -> list:
    """One row per endpoint / net: an offender seen in two views is listed once, with the numbers of the first and both named."""
    out = {}
    for r in rows:
        if r[key] in out:
            o = out[r[key]]
            o["view"], o["_keys"] = f"{o['view']} and {r['view']}", o["_keys"] | r["_keys"]
            o["in_" + r["view"].replace(" ", "_")] = {k: r[k] for k in ("kind", "slack_before_ns", "slack_after_ns", "worst_pin", "violating_pins") if k in r}
        else:
            out[r[key]] = r
    return list(out.values())


def offenders(pre: dict, post: dict, gates: dict, nl0: N.Netlist, nl1: N.Netlist, views: dict | None = None) -> dict:
    """What is behind each failed side-effect gate, taken from the view(s) in which it failed: the base view,
    the flagged view of view.py (`views`: its dict, holding the flagged pre and post runs), the set-aside
    endpoints, the plain design-rule estimate and its guard band. Every row names its view.
    slack_before_ns None = the endpoint met timing before (the run lists violators only; for a hold row in the
    routing-margin view: it had at least the margin). Sorted worst first; not truncated."""
    out = {}
    x = views if views and views.get("active") and views.get("post") else None
    aside = (views or {}).get("aside") or set()
    g = gates["setup_not_worse"]
    if not g["pass"]:
        rows = _setup_rows(pre, post, g["tolerance_ns"], nl0, nl1, BASE, aside)
        if x and not g.get("in_flagged_view", {}).get("pass", True):
            rows += _setup_rows(x["pre"], x["post"], g["tolerance_ns"], nl0, nl1, FLAGGED)
        sa = g.get("set_aside")
        if sa and not sa["pass"]:   # set-aside endpoints whose slip in the base view is more than what is left of their budget
            e0 = {p["endpoint"]: p["slack_ns"] for p in pre["corners"][SETUP_CORNER]["violators"]["setup"]}
            rows += [_endpoint("set_aside_slipped_over_budget", p, e0[p["endpoint"]], nl0, nl1) | {"view": ASIDE}
                     for p in post["corners"][SETUP_CORNER]["violators"]["setup"]
                     if p["endpoint"] in aside and p["endpoint"] in e0 and e0[p["endpoint"]] - p["slack_ns"] > sa["slip_budget_left_ns"] + EPS]
        out["setup_not_worse"] = sorted(_merge(rows, "endpoint"), key=lambda r: r["slack_after_ns"] - (r["slack_before_ns"] or 0.0))
    g = gates["hold_not_worse"]
    if not g["pass"]:
        rows = _hold_rows(pre, post, nl0, nl1, BASE)
        if x and not g.get("in_flagged_view", {}).get("pass", True):
            rows += _hold_rows(x["pre"], x["post"], nl0, nl1, FLAGGED)
        out["hold_not_worse"] = sorted(_merge(rows, "endpoint"), key=lambda r: r["slack_after_ns"])
    g = gates["no_new_design_rule_violations"]
    if not g["pass"]:
        rows = _drv_rows(pre, post, g["violating_pins"], nl0, nl1, R.plain_view(post), False)
        gb = g.get("guard_band")
        if gb and not gb["pass"]:
            rows += _drv_rows(pre, post, gb["violating_pins"], nl0, nl1, GUARD, True)
        out["no_new_design_rule_violations"] = sorted(_merge(rows, "net"), key=lambda d: (d["kind"] != "net_started_violating", d["worst_pin"]["slack"]))
    return out


def _pin_net(nl: N.Netlist, pin: str):
    inst, _, p = pin.rpartition("/")
    return nl.net_of(inst, p) if inst in nl.insts else (nl.assigns.get(pin, pin) if not inst else None)


def _drv_net_names(report: dict, nl: N.Netlist, guard: bool = False) -> list:
    d = cluster.drv_rows(report, guard)
    return [n for n in (_pin_net(nl, r["pin"]) for k in ("max_slew", "max_capacitance") for r in d[k]) if n]


def attribute(offs: dict, ops: list[dict], nl0: N.Netlist) -> dict:
    """Link offenders to ops through structure. Adds `_on` / `_loading` (op indices) to every offender and
    returns op index -> [reason] for the ops to leave out of a retry: ops that only load an offending path or
    net when there are any (their effect on it is pure harm), otherwise the ops that edit it."""
    t, blame = touch(ops, nl0), {}
    for gate, rows in offs.items():
        for r in rows:
            r["_on"] = [i for i, (e, _) in enumerate(t) if e & r["_keys"]]
            r["_loading"] = [i for i, (_, l) in enumerate(t) if l & r["_keys"] and i not in r["_on"]]
            drv = gate == "no_new_design_rule_violations"
            for i in (r["_on"] + r["_loading"] if drv else r["_loading"] or r["_on"]):
                blame.setdefault(i, []).append({"link": "loads" if i in r["_loading"] else "edits", "gate": gate,
                                                "what": r.get("endpoint") or r["net"], "driver": r.get("driver")})
    return blame


ROUTE_GATE = "routability_not_worse"
INSERTS = ("buffer_net", "repeater", "hold_delay")


def plan(gates: dict, offs: dict, ops: list[dict], nl0: N.Netlist) -> tuple[dict, bool]:
    """Which ops to leave out of a retry: (op index -> [reason], split). Empty when a retry cannot be justified:
    a gate other than the side-effect gates failed. split=True means structure singles out no subset (nothing
    links any op to the failure, or every op is linked to it), so the caller may try the patch in halves.
    The routability gate links no single operation (usage is a sum over the whole design): a patch that fails it is
    tried in halves, so that a part that keeps the usage within the limit can be kept."""
    blame = attribute(offs, ops, nl0)   # always: `explain` reads the links, also when no retry follows
    failed = [k for k, v in gates.items() if not v["pass"]]
    if not failed or any(k not in SIDE_EFFECT_GATES + (ROUTE_GATE,) for k in failed) or len(ops) < 2:
        return {}, False
    if ROUTE_GATE in failed:
        return {}, True
    if len(blame) >= len(ops):
        return {}, True
    return blame, not blame


def unexplained(offs: dict) -> int:
    return sum(1 for rows in offs.values() for r in rows if not r.get("_on") and not r.get("_loading"))


def explain(offs: dict, ops: list[dict], top: int = TOP) -> list[dict]:
    """The agent-facing account of a rejection: per failed gate, the worst offenders and the ops linked to each."""
    res = []
    for gate, rows in offs.items():
        items = []
        for r in rows[:top]:
            d = {k: v for k, v in r.items() if not k.startswith("_")}
            d["ops_on_it"] = [desc(ops[i]) for i in r.get("_on", [])[:8]]
            d["ops_loading_it"] = [desc(ops[i]) for i in r.get("_loading", [])[:8]]
            if not d["ops_on_it"] and not d["ops_loading_it"]:
                d["link"] = "no operation of the patch is on it or loads it; it moved because wires around the patch were re-routed"
            items.append(d)
        res.append({"gate": gate, "offenders": len(rows), "unlinked": sum(1 for r in rows if not r.get("_on") and not r.get("_loading")),
                    "worst": items})
    return res


def route_why(gates: dict, ops: list[dict]) -> list[dict]:
    """The rejection account of the routability gate: its numbers and how many operations of the patch insert cells."""
    g = gates.get(ROUTE_GATE) or {}
    if g.get("pass", True):
        return []
    n = sum(1 for o in ops if o.get("op") in INSERTS)
    return [{"gate": ROUTE_GATE, "usage_pct": g["usage_pct"], "limit_pct": g["limit_pct"], "start_usage_pct": g["start_usage_pct"],
             "wirelength_um": g["wirelength_um"], "operations_inserting_cells": n, "operations": len(ops),
             "link": "global-route usage is a sum over the design; no single operation is singled out. Inserted cells (buffer_net, repeater, "
                     "hold_delay) add wires and crowd the routing; a resize adds none. Fix fewer nets per patch, prefer upsizing the driver "
                     "(`variants`) to buffer_net where it fixes the net, and keep buffer_net for nets with a high fanout"}]


def budget(eco: list[dict], interrupted: list | tuple = ()) -> dict:
    """Attempt budget from the workspace's ECO history. Refused patches (never run) are not in the history.
    interrupted: attempts that were started and never finished (the process was stopped while the patch ran); each
    costs what a rejected patch costs, so that stopping a run after seeing its timing saves nothing."""
    used = sum(COST[bool(e["accepted"])] for e in eco) + COST[False] * len(interrupted)
    streak = 0
    for e in reversed(eco):
        if e["accepted"]:
            break
        streak += 1
    why = (f"{streak} patches in a row were rejected" if streak >= MAX_REJECTED_IN_A_ROW
           else f"all {BUDGET_POINTS} budget points are spent" if used >= BUDGET_POINTS else None)
    return {"points_used": used, "points_total": BUDGET_POINTS, "points_left": max(BUDGET_POINTS - used, 0),
            "cost": "accepted patch 1 point, rejected patch 2 points, an attempt stopped while it ran 2 points; a patch refused before it runs costs nothing",
            "interrupted_attempts": len(interrupted),
            "rejected_in_a_row": streak, "stops_at_rejected_in_a_row": MAX_REJECTED_IN_A_ROW,
            "exhausted": why is not None, "exhausted_because": why}
