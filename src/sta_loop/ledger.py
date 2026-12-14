"""Findings ledger and the final report. A finding is a classification with cited evidence."""
import json
import time

from . import cluster, netlist as N, run as R, view, ws as W
from .paths import ROOT, rel

CLASSES = {
    "constraint_bug": {"proposed_sdc"},
    "constraint_bug_protected": {"reported_protected"},
    "unjustified_exception": {"reported"},
    "real_violation": {"eco_fixed", "eco_partial", "needs_rtl_change", "eco_rejected", "eco_not_attempted"},
    "design_rule": {"eco_fixed", "eco_partial", "reported"},
}
# A real violation left open: recorded as not fixed, with evidence the tool checks against the workspace itself.
OPEN = {"eco_rejected", "eco_not_attempted"}
CORNER = {"setup": "ss", "hold": "ff"}


class LedgerError(RuntimeError):
    pass


def _failing(st: dict, run_id: str, check: str) -> dict:
    """endpoint -> a failing path of `check` at its signoff corner, read from a run's report. For hold, an endpoint
    with less slack than the routing margin counts as open too (run.HOLD_ROUTE_MARGIN_NS), when the run measured it."""
    rep = W.report_of(st, run_id)
    low = R.below_hold_margin(rep) if check == "hold" else None
    return {p["endpoint"]: p for p in (rep["corners"][CORNER[check]]["violators"][check] if low is None else low)}


def _touches(e: dict, paths: list[dict]) -> int:
    """number of operations of ECO attempt `e` that act on the given failing paths"""
    ends = {p["endpoint"] for p in paths}
    stages = [s for p in paths for s in p.get("stages", [])]
    cells = {s["pin"].rpartition("/")[0] for s in stages if s.get("cell")} - {""}
    nets = {s["net"] for s in stages if s.get("net")}
    return sum((o["op"] == "hold_delay" and o.get("pin") in ends) or (o["op"] == "resize" and o.get("instance") in cells)
               or (o["op"] in ("buffer_net", "repeater") and o.get("net") in nets) for o in json.loads((ROOT / e["ops"]).read_text()))


def _open_violation(st: dict, f: dict, ev: dict, disp: str) -> dict:
    """Check a real violation recorded as not fixed. Every number stored here is read from a run report."""
    v = f.get("violation") or {}
    if v.get("run") not in ev["runs"] or v.get("check") not in CORNER:
        raise LedgerError(f'{disp} needs "violation": {{"run": <a run id cited in evidence.runs>, "check": "setup" | "hold", '
                          '"endpoints": [..]}} (leave endpoints out for every failing endpoint of that check in that run)')
    was, now = _failing(st, v["run"], v["check"]), _failing(st, st["current"]["run_id"], v["check"])
    names = list(v.get("endpoints") or was)
    bad = [n for n in names if n not in was]
    if bad or not names:
        raise LedgerError(f"violation.endpoints: {bad[:5] or 'no endpoint'} failing {v['check']} at {CORNER[v['check']]} in run {v['run']}"
                          + (" (these do not fail there)" if bad else ""))
    still = [n for n in names if n in now]
    if not still:
        raise LedgerError(f"none of these endpoints fails {v['check']} in the current run {st['current']['run_id']}: "
                          "the violation is not open; use eco_fixed and cite the accepted ECO")
    paths = [was[n] for n in names]
    touched = {e["id"]: n for e in st["eco"] if (n := _touches(e, paths))}
    out = {"violation": {"run": v["run"], "check": v["check"], "corner": CORNER[v["check"]], "endpoints": names,
                         "worst_slack_ns": min(p["slack_ns"] for p in paths), "current_run": st["current"]["run_id"],
                         "still_failing": len(still), "worst_slack_now_ns": min(now[n]["slack_ns"] for n in still)}}
    if disp == "eco_rejected":
        eco = {e["id"]: e for e in st["eco"]}
        acc = [i for i in ev["eco"] if eco[i]["accepted"]]
        if acc:
            raise LedgerError(f"eco_rejected cites accepted ECO {acc}: with an accepted patch the disposition is eco_partial or eco_fixed")
        if not set(ev["eco"]) & set(touched):
            raise LedgerError("eco_rejected must cite at least one rejected ECO id that has an operation on these failing paths "
                              "(hold_delay on a listed endpoint pin, resize of a cell or buffer_net of a net on a listed path); "
                              "if nothing was tried on them, use eco_not_attempted")
        out["rejected_eco"] = [{"id": i, "failed_gates": [g for g, r in eco[i]["gates"].items() if not r["pass"]],
                                "gate_run_id": (eco[i].get("gate_measured_under") or {}).get("post_run_id") or eco[i]["post_run_id"], "ops_on_these_paths": touched.get(i, 0)} for i in ev["eco"]]
    else:
        if touched:
            raise LedgerError(f"eco_not_attempted, but ECO attempt(s) {sorted(touched)} have operations on these failing paths: "
                              "cite them with eco_rejected (eco_partial / eco_fixed if one was accepted)")
        if ev["eco"] or not str(f.get("no_eco_reason") or "").strip():
            raise LedgerError('eco_not_attempted needs "no_eco_reason" (why no ECO was tried) and an empty evidence.eco')
        out["no_eco_reason"] = str(f["no_eco_reason"])
    return out


def add(ws, st: dict, f: dict) -> dict:
    cls, disp = f.get("class"), f.get("disposition")
    if cls not in CLASSES:
        raise LedgerError(f"class must be one of {sorted(CLASSES)}")
    if disp not in CLASSES[cls]:
        raise LedgerError(f"disposition for {cls} must be one of {sorted(CLASSES[cls])}")
    for k in ("title", "subject", "explanation"):
        if not f.get(k):
            raise LedgerError(f"missing field: {k}")
    ev = {k: list(f.get("evidence", {}).get(k, [])) for k in ("runs", "proofs", "eco", "proposals")}
    known = {"runs": {r["run_id"] for r in st["runs"]}, "proofs": {p["id"] for p in st["proofs"]},
             "eco": {e["id"] for e in st["eco"]}, "proposals": {p["id"] for p in st["proposals"]}}
    for k, ids in ev.items():
        bad = [i for i in ids if i not in known[k]]
        if bad:
            raise LedgerError(f"evidence.{k} cites unknown ids {bad}; evidence must come from this workspace")
    if not ev["runs"]:
        raise LedgerError("evidence.runs is empty: every finding must cite at least one OpenSTA run id")
    if cls == "constraint_bug" and not ev["proposals"]:
        raise LedgerError("a constraint_bug finding must cite its proposal (made with `propose-sdc`, which needs a proof)")
    if cls == "constraint_bug_protected" and ev["proposals"]:
        raise LedgerError("protected constraints cannot be proposed; remove evidence.proposals")
    if cls == "unjustified_exception" and not ev["proofs"]:
        raise LedgerError("an unjustified_exception finding must cite the failed proof or structural check")
    if disp in ("eco_fixed", "eco_partial"):
        acc = {e["id"] for e in st["eco"] if e["accepted"]}
        if not set(ev["eco"]) & acc:
            raise LedgerError("eco_fixed / eco_partial must cite at least one accepted ECO id (rejected attempts may be cited too)")
    rec = {"id": f"F{len(st['findings']) + 1:02d}", "class": cls, "disposition": disp, "title": f["title"], "subject": f["subject"],
           "clusters": f.get("clusters", []), "explanation": f["explanation"], "evidence": ev, "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if disp in OPEN:
        rec |= _open_violation(st, f, ev, disp)
    st["findings"].append(rec)
    W.save(ws, st)
    return rec


def report(ws, st: dict) -> dict:
    base, cur = W.headline(st, st["baseline"]["run_id"]), W.headline(st)
    rep = {
        "workspace": st["workspace"], "scenario": st["scenario"],
        "timing": {"at_start": base, "now": cur},
        "constraints_in_force": st["sdc"],
        "conditional_on_human_confirmation": {
            "note": "these accepted ECOs were gated with endpoints set aside on the strength of a protected-constraint finding; if a human "
                    "does not confirm the finding, the set-aside endpoints are real violations and the ECO must be reviewed again. "
                    "Constraints in force were not changed.", "eco": view.conditions(st)},
        "findings": st["findings"],
        "proposals": [{k: p[k] for k in ("id", "kind", "status", "lines", "proof", "file")} | {"what_if_run": p["what_if"]["run_id"],
                       "what_if_setup": p["what_if"]["headline"]["setup"], "what_if_hold": p["what_if"]["headline"]["hold"]} for p in st["proposals"]],
        "eco": [{k: e[k] for k in ("id", "reason", "operations", "accepted", "pre_run_id", "post_run_id", "area_um2")} |
                {"failed_gates": [g for g, v in e["gates"].items() if not v["pass"]]} for e in st["eco"]],
        "proofs": [{k: p[k] for k in ("id", "kind", "verdict", "result")} for p in st["proofs"]],
        "open": {"setup_failing_endpoints": cur["setup"]["failing_endpoints"], "hold_failing_endpoints": cur["hold"]["failing_endpoints"],
                 "hold_below_routing_margin": (cur.get("hold_margin") or {}) | {
                     "note": "endpoints_below_margin counts every endpoint with less hold slack than required_slack_ns in the global-route "
                             "estimate, the failing ones included; one that passes with less is expected to fail after detailed route, so "
                             "a hold fix is complete only when none is left. Empty for a run without this view."},
                 "design_rule_pins": cur["drv_violating_pins"],
                 "design_rule_pins_by_view": {
                     "plain_estimate": cur["drv_violating_pins"] | {"view": "global-route estimate"},
                     "guard_band": cur.get("drv_guard_violating_pins"),
                     "note": "the ECO gates enforce both views; the guard band (wire capacitance scaled up, margin for detailed route) is the "
                             "stricter one and the one `drv` lists. design_rule_pins is the plain estimate. guard_band is null for a run without it."},
                 "real_violations_not_fixed": [
                     {"finding": f["id"], "disposition": f["disposition"], "check": (v := f["violation"])["check"], "endpoints": len(v["endpoints"]),
                      "still_failing": len(set(v["endpoints"]) & set(_failing(st, st["current"]["run_id"], v["check"]))),
                      "rejected_eco": {r["id"]: r["failed_gates"] for r in f.get("rejected_eco", [])}}
                     for f in st["findings"] if f["disposition"] in OPEN] + [
                     # Not fixable by ECO by the finding's own account: open until the RTL changes. No endpoint list is recorded for it.
                     {"finding": f["id"], "disposition": f["disposition"], "check": None, "endpoints": None, "still_failing": None, "rejected_eco": {},
                      "subject": f["subject"], "clusters": f["clusters"], "cited_runs": f["evidence"]["runs"]}
                     for f in st["findings"] if f["class"] == "real_violation" and f["disposition"] == "needs_rtl_change"],
                 "proposals_awaiting_human": [p["id"] for p in st["proposals"] if p["status"] == "pending_human_approval"]},
    }
    (W.path(ws) / "report.json").write_text(json.dumps(rep, indent=1))
    rep["report"] = rel(W.path(ws) / "report.json")
    return rep
