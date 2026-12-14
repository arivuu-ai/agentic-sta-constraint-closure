"""Constraint-bug paths: ECO operations may not land on a path the workspace's own evidence explains as a constraint bug.

A failing path is a CONSTRAINT-BUG PATH when its endpoint fails under the constraints in force and passes in the
EXPLAINED VIEW of the current design: the constraints in force plus
- every pending proof-backed proposal, and
- what the `whatif` runs cited by recorded `constraint_bug` / `constraint_bug_protected` findings changed: a
  non-exception line they replaced carries the replacement, a line they added is added. Lines such a run dropped
  and exception lines it replaced are not used. Only the runs are used, never a finding's text.
Both sides are OpenSTA runs of the design in force (setup at ss, hold at ff); the path is the one OpenSTA reports to
that endpoint under the constraints in force.

An operation is ON such a path when its target is: `resize` a cell with a pin on the path (launching and capturing
flop included); `buffer_net` / `repeater` a net of the path; `hold_delay` a pin of the path (its endpoint included).

Rule, applied before anything is run:
- the net the operation acts on (the net itself; for a resize the net the cell drives) violates max slew / max
  capacitance in the current `drv` view: allowed, and marked MARK_DRV in the ECO record;
- otherwise, the target is also on a path that still fails in the explained view (for `hold_delay`: the pin is itself
  a hold endpoint that still fails there): allowed, and marked MARK_OPEN;
- otherwise the operation is LEFT OUT with the reason. Left-out operations cost no budget. If nothing is left of the
  patch it is refused: no record, no budget cost.
This only removes operations; every gate then applies to what remains, unchanged. The explained view is never used
by a gate.
"""
import json

from . import cluster, netlist as N, sdc as S, view as V, ws as W
from .paths import HOLD_CORNER, ROOT, SETUP_CORNER, rel

CLASSES = ("constraint_bug", "constraint_bug_protected")
CHECKS = (("setup", SETUP_CORNER), ("hold", HOLD_CORNER))
MARK_DRV = "design-rule fix on a constraint-bug path"
MARK_OPEN = "on a constraint-bug path that shares this cell or net with a path still failing in the explained view"
RULE = ("a path is a constraint-bug path when its endpoint fails under the constraints in force and passes in the explained view "
        "(constraints in force + pending proposals + the changes of the what-if runs cited by constraint_bug / constraint_bug_protected "
        "findings). An operation on such a path is left out before the run unless the net it acts on (for a resize: the net the cell "
        "drives) violates max slew / max capacitance in the current drv view, or its target is also on a path that still fails in the "
        "explained view; an operation allowed for either reason is marked. No gate is changed.")
LIST_CAP = 40


def changes(st: dict) -> dict:
    """What the cited what-if runs of the constraint-bug findings change in the constraints in force."""
    cur = {e["text"] for e in S.entries((ROOT / st["sdc"]).read_text())}
    repl, add, used, skipped = {}, [], [], []
    for f in st["findings"]:
        if f["class"] not in CLASSES:
            continue
        for rid in f["evidence"]["runs"]:
            ch = V._change(st, rid)
            if ch is None:
                continue
            got = []
            for e, now in ch["replaced"]:
                if e["kind"] == "exception" or e["text"] not in cur:
                    skipped.append({"finding": f["id"], "what_if_run": rid, "line": e["text"], "reason": "replaces a timing exception, or a line that is not in force"})
                elif repl.setdefault(e["text"], now) != now:
                    skipped.append({"finding": f["id"], "what_if_run": rid, "line": e["text"],
                                    "reason": f"another cited run replaces this line differently; the first cited is used: {repl[e['text']]}"})
                else:
                    got.append({"replaced": e["text"], "by": now})
            for t in ch["added"]:
                add += [t] if t not in add else []
                got.append({"added": t})
            skipped += [{"finding": f["id"], "what_if_run": rid, "line": e["text"], "reason": "the run drops this line; dropped lines are not used"} for e in ch["dropped"]]
            used += [{"finding": f["id"], "what_if_run": rid, "changes": got}] if got else []
    return {"replace": repl, "add": add, "from_findings": used, "not_used": skipped}


def _fail(rep: dict, check: str, corner: str) -> dict:
    return {p["endpoint"]: p for p in rep["corners"][corner]["violators"][check]}


def _targets(paths: list[dict]) -> dict:
    """cells / nets / pins of the given paths, each mapped to the endpoints of the paths it is on"""
    t = {"cells": {}, "nets": {}, "pins": {}}
    for p in paths:
        for s in p.get("stages", []):
            if "/" in s["pin"]:
                t["cells"].setdefault(s["pin"].rpartition("/")[0], []).append(p["endpoint"])
            if s.get("net"):
                t["nets"].setdefault(s["net"], []).append(p["endpoint"])
            t["pins"].setdefault(s["pin"], []).append(p["endpoint"])
        t["pins"].setdefault(p["endpoint"], []).append(p["endpoint"])
    return t


def split(pre: dict, explained: dict) -> dict:
    """Constraint-bug paths and still-failing paths of the current design, from two runs of it."""
    bug, n = [], {}
    for check, corner in CHECKS:
        still = _fail(explained, check, corner)
        mine = [p for e, p in _fail(pre, check, corner).items() if e not in still]
        bug += mine
        n[check] = len(mine)
    return {"bug": _targets(bug), "open": _targets([p for check, corner in CHECKS for p in _fail(explained, check, corner).values()]),
            "open_hold_endpoints": set(_fail(explained, "hold", HOLD_CORNER)), "endpoints": n}


def prepare(ws, st: dict, files: dict, pre: dict, pre_gate: dict, gate_sdc, pending: list, eid: str) -> dict:
    """The explained view for one ECO. `pre` is the current design under the constraints in force, `pre_gate` under the base gate view."""
    ch = changes(st)
    x = {"pending_proposals": pending, "from_findings": ch["from_findings"], "not_used": ch["not_used"], "in_force_run_id": pre["run_id"]}
    if not ch["replace"] and not ch["add"]:
        exp, x["sdc"] = pre_gate, rel(gate_sdc)   # nothing but the pending proposals: the base gate view is the explained view
    else:
        f = V._write(ws, st, "explained", ch["replace"], set(), ch["add"])
        exp, x["sdc"] = V._pre(ws, st, files, f, f"eco-{eid}-pre-explained"), rel(f)
    x["run_id"] = exp["run_id"]
    x["active"] = exp["run_id"] != pre["run_id"]
    x |= split(pre, exp) if x["active"] else {"endpoints": {"setup": 0, "hold": 0}}
    return x


def drv_nets(report: dict, nl: N.Netlist) -> dict:
    """net -> its row in the current `drv` view (the guard band when the run carries it)"""
    return {d["net"]: d for d in cluster.drv_clusters(report, nl, guard=cluster.has_guard(report))["nets"]}


def op_target(op: dict, nl: N.Netlist) -> tuple[str, str, list]:
    """(kind of target, name, nets the operation acts on)"""
    if op["op"] == "resize":
        lib = N.libinfo()
        i = op["instance"]
        return "cells", i, [n for p, n in nl.insts[i][1].items() if lib[nl.cell(i)]["pins"].get(p, {}).get("dir") == "output"]
    if op["op"] == "hold_delay":
        return "pins", op["pin"], []
    return "nets", op["net"], [op["net"]]


def classify(op: dict, nl: N.Netlist, bug: dict, opn: dict, open_hold: set, viol: dict) -> dict | None:
    """None: not on a constraint-bug path. Otherwise the verdict for this operation."""
    kind, name, nets = op_target(op, nl)
    ends = bug[kind].get(name)
    if not ends:
        return None
    ends = list(dict.fromkeys(ends))
    out = {"constraint_bug_endpoints": ends[:3], "constraint_bug_endpoint_count": len(ends)}
    bad = [viol[n] for n in nets if n in viol]
    if bad:
        return out | {"marked": MARK_DRV, "violating_net": bad[0]["net"], "max_slew_pins": bad[0]["max_slew_pins"],
                      "max_capacitance_pins": bad[0]["max_capacitance_pins"]}
    still = sorted(open_hold & {name}) if kind == "pins" else list(dict.fromkeys(opn[kind].get(name, [])))
    if still:
        return out | {"marked": MARK_OPEN, "still_failing_endpoints": still[:3], "still_failing_endpoint_count": len(still)}
    why = ("a delay cell fixes no design rule, and this pin is not a hold endpoint that still fails in the explained view" if kind == "pins" else
           ("the net it drives" if kind == "cells" else "this net") + " has no max-slew / max-capacitance violation in the current drv view, "
           "and it is on no path that still fails in the explained view")
    return out | {"left_out_because": f"on a path that fails only because of a constraint bug by this workspace's evidence (to {ends[0]}"
                                      + (f" and {len(ends) - 1} more" if len(ends) > 1 else "") + f"); {why}"}


def screen(x: dict, ops: list[dict], nl: N.Netlist, pre: dict) -> tuple[list[int], list[dict], list[dict]]:
    """(indices of the operations to run, left-out operations, allowed operations with their mark)"""
    if not x["active"] or not x["endpoints"]["setup"] + x["endpoints"]["hold"]:
        return list(range(len(ops))), [], []
    viol = drv_nets(pre, nl)
    keep, left, marked = [], [], []
    for i, op in enumerate(ops):
        v = classify(op, nl, x["bug"], x["open"], x["open_hold_endpoints"], viol)
        if v and "left_out_because" in v:
            left.append(op | v)
        else:
            keep.append(i)
            marked += [op | v] if v else []
    return keep, left, marked


def record(ws, x: dict, eid: str, left: list[dict], marked: list[dict], final_ops: list[dict], accepted: bool) -> dict:
    """What the ECO record says. `marked` is cut to the operations that were actually in the judged patch."""
    key = lambda o: json.dumps({k: o[k] for k in ("op", "instance", "net", "pin", "cell") if k in o}, sort_keys=True)
    live = {key(o) for o in final_ops}
    marked = [m for m in marked if key(m) in live]
    out = {"rule": RULE,
           "explained_view": {k: x[k] for k in ("sdc", "run_id", "in_force_run_id", "pending_proposals", "from_findings", "not_used")},
           "constraint_bug_endpoints": x["endpoints"], "drv_view_run_id": x["in_force_run_id"],
           "left_out_count": len(left), "left_out": left[:LIST_CAP],
           "allowed_marked_count": {m: sum(o["marked"] == m for o in marked) for m in (MARK_DRV, MARK_OPEN)},
           "allowed_marked": marked[:LIST_CAP], "allowed_marked_applied": accepted}
    if left or marked:
        f = W.path(ws) / "eco" / eid / "constraint_bug_path_ops.json"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"left_out": left, "allowed_marked": marked}, indent=1))
        out["all"] = rel(f)
    return out


def summary(st: dict) -> dict:
    """For the report: per ECO, the operations on constraint-bug paths that were left out or allowed with a mark."""
    rows = []
    for e in st["eco"]:
        c = e.get("constraint_bug_paths")
        if c and (c["left_out_count"] or sum(c["allowed_marked_count"].values())):
            rows.append({"eco": e["id"], "accepted": e["accepted"], "left_out": c["left_out_count"], "allowed_marked": c["allowed_marked_count"],
                         "operations": c.get("all"), "explained_view_run_id": c["explained_view"]["run_id"],
                         "left_out_ops": [{k: o[k] for k in ("op", "instance", "net", "pin") if k in o} for o in c["left_out"]],
                         "allowed_marked_ops": [{k: o[k] for k in ("op", "instance", "net", "pin", "marked", "violating_net") if k in o} for o in c["allowed_marked"]]})
    return {"note": "operations whose target lies on a path this workspace's own evidence explains as a constraint bug. Left-out operations "
                    "were never run. Allowed ones are in the design only if their ECO was accepted; a reviewer should check each mark: "
                    f"'{MARK_DRV}' (the net violated max slew / max capacitance) or '{MARK_OPEN}'.", "rule": RULE, "eco": rows}
