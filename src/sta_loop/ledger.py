"""Findings ledger and the final report. A finding is a classification with cited evidence."""
import json
import time

from . import cluster, netlist as N, run as R, view, ws as W
from .paths import ROOT, rel

CLASSES = {
    "constraint_bug": {"proposed_sdc"},
    "constraint_bug_protected": {"reported_protected"},
    "unjustified_exception": {"reported"},
    "real_violation": {"eco_fixed", "eco_partial", "needs_rtl_change"},
    "design_rule": {"eco_fixed", "eco_partial", "reported"},
}


class LedgerError(RuntimeError):
    pass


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
                 "design_rule_pins": cur["drv_violating_pins"],
                 "proposals_awaiting_human": [p["id"] for p in st["proposals"] if p["status"] == "pending_human_approval"]},
    }
    (W.path(ws) / "report.json").write_text(json.dumps(rep, indent=1))
    rep["report"] = rel(W.path(ws) / "report.json")
    return rep
