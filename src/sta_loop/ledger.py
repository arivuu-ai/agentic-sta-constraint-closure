"""Findings ledger and the final report. A finding is a classification with cited evidence."""
import json
import time

from . import cbpath, cluster, netlist as N, routed, run as R, trial, view, ws as W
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
    if "corners" not in rep:
        raise LedgerError(f"run {run_id} is a path query (one endpoint), not a timing run of the whole design: cite a full run here")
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


# One rule for "fixed" (eco_fixed), read from the last signoff of the design in force (detailed route, extracted
# parasitics), so that the same state gets the same disposition in every workspace:
# - design_rule: eco_fixed only if that signoff leaves no fixable design-rule pin and no route violation; the pins left
#   are then all a floor (pins on a net driven by an input port whose edge a constraint sets: that edge is protected and
#   no ECO changes it at those pins), and the ledger states them (`after_extraction`). Otherwise eco_partial. Fixable:
#   pins on a net driven by a cell, or by an input port through its driving cell.
# - real_violation: eco_fixed names the endpoints it fixed (`violation`); none may fail in the current run (for hold:
#   none below the routing margin) nor in that signoff (extracted parasitics, constraints in force). Otherwise eco_partial.
# Without a signoff of the design in force, eco_fixed is refused (eco_partial is accepted).
FIXED_RULE = ("eco_fixed needs a `signoff` of the design in force. design_rule: eco_fixed only if that signoff leaves no fixable "
              "design-rule pin and no route violation (pins left are then all on nets driven by an input port whose edge a constraint "
              "sets; the ledger records them); otherwise eco_partial. real_violation: eco_fixed names the fixed endpoints in `violation` "
              "and none of them fails now or after extraction in that signoff; otherwise eco_partial")


def last_signoff(st: dict) -> dict | None:
    """The last signoff if it is of the design in force, else None."""
    so = st.get("signoffs") or []
    return so[-1] if so and so[-1]["design_revision"] == st["current"]["seq"] else None


def drc_remainder(rec: dict) -> dict:
    """Design-rule pins and route violations a signoff record leaves, split into fixable by ECO and floor."""
    fix, floor, nets = 0, 0, []
    for n in rec["extracted_violators"]["nets"]:
        pins = n["max_slew_pins"] + n["max_capacitance_pins"]
        f = 0 if n["driver_kind"] == "input_port" and n.get("port_edge_set_by_constraint") else pins if n["driver_kind"] in ("cell", "input_port") else 0
        fix, floor = fix + f, floor + pins - f
        if pins - f:
            nets.append({"net": n["net"], "pins": pins, "floor_pins": pins - f, "driver": n.get("driver"),
                         "why": "input port whose edge is set by a constraint (protected): no ECO changes that edge at these pins"
                                if n["driver_kind"] == "input_port" else f"driver: {n['driver_kind']}"})
    return {"signoff": rec["id"], "run_id": rec["constraints_in_force"]["run_id"], "design_revision": rec["design_revision"],
            "fixable_pins": fix, "floor_pins": floor, "floor_nets": nets, "route_drc_violations": rec.get("route_drc_violations")}


def _signoff_record(st: dict, s: dict) -> dict:
    return json.loads((ROOT / s["record"]).read_text())


def _design_rule_fixed(st: dict, disp: str) -> dict:
    s = last_signoff(st)
    if s is None:
        if disp == "eco_fixed":
            raise LedgerError("design_rule eco_fixed: no signoff of the design in force (design revision "
                              f"{st['current']['seq']}); run `signoff`, or record eco_partial. " + FIXED_RULE)
        return {"after_extraction": None}
    r = drc_remainder(_signoff_record(st, s))
    drc = r["route_drc_violations"] or 0
    if disp == "eco_fixed" and (r["fixable_pins"] or drc):
        raise LedgerError(f"design_rule eco_fixed: signoff {s['id']} of the design in force leaves {r['fixable_pins']} design-rule pin(s) an ECO "
                          f"can fix and {drc} route violation(s); record eco_partial (or fix them). " + FIXED_RULE)
    if disp == "eco_partial" and not r["fixable_pins"] and not drc:
        raise LedgerError(f"design_rule eco_partial: signoff {s['id']} of the design in force leaves no fixable design-rule pin and no route "
                          f"violation ({r['floor_pins']} pin(s) at the floor, recorded by the ledger); record eco_fixed. " + FIXED_RULE)
    return {"after_extraction": r}


def _signoff_failing(st: dict, s: dict, check: str) -> dict:
    rec = _signoff_record(st, s)
    rid = rec["constraints_in_force"]["run_id"]
    rep = json.loads((ROOT / rec["files"] / "runs" / rid / "report.json").read_text())
    return rid, {p["endpoint"]: p for p in rep["corners"][CORNER[check]]["violators"][check]}


def _fixed_violation(st: dict, f: dict, ev: dict) -> dict:
    v = f.get("violation") or {}
    if v.get("run") not in ev["runs"] or v.get("check") not in CORNER:
        raise LedgerError('real_violation eco_fixed needs "violation": {"run": <a run id in evidence.runs where they failed>, "check": "setup" | "hold", '
                          '"endpoints": [..]} naming the endpoints the accepted ECOs fixed (leave endpoints out for every failing endpoint of that check '
                          "in that run). " + FIXED_RULE)
    was = _failing(st, v["run"], v["check"])
    names = list(v.get("endpoints") or was)
    bad = [n for n in names if n not in was]
    if bad or not names:
        raise LedgerError(f"violation.endpoints: {bad[:5] or 'no endpoint'} failing {v['check']} at {CORNER[v['check']]} in run {v['run']}"
                          + (" (these do not fail there)" if bad else ""))
    now = _failing(st, st["current"]["run_id"], v["check"])
    still = [n for n in names if n in now]
    if still:
        raise LedgerError(f"real_violation eco_fixed: {len(still)} of these endpoints still fail {v['check']} in the current run "
                          f"{st['current']['run_id']} (e.g. {still[0]}{', hold counts the routing margin' if v['check'] == 'hold' else ''}); "
                          "record eco_partial. " + FIXED_RULE)
    s = last_signoff(st)
    if s is None:
        raise LedgerError("real_violation eco_fixed: no signoff of the design in force; run `signoff`, or record eco_partial. " + FIXED_RULE)
    rid, ext = _signoff_failing(st, s, v["check"])
    late = [n for n in names if n in ext]
    if late:
        raise LedgerError(f"real_violation eco_fixed: {len(late)} of these endpoints fail {v['check']} after extraction in signoff {s['id']} "
                          f"(run {rid}; e.g. {late[0]}, slack {ext[late[0]]['slack_ns']} ns); record eco_partial. " + FIXED_RULE)
    return {"violation": {"run": v["run"], "check": v["check"], "corner": CORNER[v["check"]], "endpoints": names,
                          "worst_slack_ns": min(was[n]["slack_ns"] for n in names), "current_run": st["current"]["run_id"], "still_failing": 0,
                          "after_extraction": {"signoff": s["id"], "run_id": rid, "failing": 0}}}


def _needs_rtl_change(st: dict, f: dict, ev: dict) -> dict:
    """The claim that no cell change closes these setup paths, checked against repair trials (trial.py) of the design in
    force: only endpoints that every trial under the same constraints left failing may be named."""
    cited = [t for t in st.get("trials", []) if t["id"] in ev["trials"]]
    if not cited:
        raise LedgerError("needs_rtl_change must cite a repair trial of the design in force under evidence.trials: run `repair-trial` on these "
                          "endpoints (OpenROAD's own timing repair on a copy of the design). Only endpoints it leaves failing can be recorded as needing "
                          "an RTL change. Setup only: a hold violation is closed by delay cells, never recorded as needs_rtl_change")
    old = [t["id"] for t in cited if t["design_revision"] != st["current"]["seq"]]
    if old:
        raise LedgerError(f"trial(s) {old} are of an earlier design revision than the design in force ({st['current']['seq']}); run `repair-trial` again")
    left, closed = {}, {}
    for t in cited:
        for e in t["endpoints"]:
            if not e["closed"]:
                left[e["endpoint"]] = min(left.get(e["endpoint"], e["slack_before_ns"]), e["slack_before_ns"])
        for x in trial.same_view(st, t):   # cited or not: a trial that closed the endpoint counts
            closed |= {e["endpoint"]: x["id"] for e in x["endpoints"] if e["closed"]}
    v = f.get("violation") or {}
    if v.get("check", "setup") != "setup":
        raise LedgerError("needs_rtl_change is about setup paths; a hold violation is closed by delay cells")
    names = list(v.get("endpoints") or [e for e in left if e not in closed])
    hit = {e: closed[e] for e in names if e in closed}
    if hit or not names:
        e, t = next(iter((hit or closed).items()))
        raise LedgerError(f"{len(hit or closed)} of these endpoints were closed by a repair trial without any RTL change (e.g. {e} in {t}): they do not need "
                          "one. Submit the trial's resizes (or your own patch) with `eco`, and record these endpoints as eco_fixed, eco_partial, eco_rejected or "
                          "eco_not_attempted. Name only the endpoints the trial leaves failing in violation.endpoints")
    miss = [e for e in names if e not in left]
    if miss:
        raise LedgerError(f"violation.endpoints names {miss[:5]}, which the cited trial(s) {[t['id'] for t in cited]} did not try; run `repair-trial` on them")
    after = [e["slack_after_ns"] for t in cited for e in t["endpoints"] if e["endpoint"] in names and not e["closed"]]
    return {"violation": {"run": cited[-1]["pre_run_id"], "check": "setup", "corner": CORNER["setup"], "endpoints": names,
                          "worst_slack_ns": min(left[e] for e in names),
                          "repair_trials": {"ids": [t["id"] for t in cited], "design_revision": st["current"]["seq"],
                                            "worst_slack_after_ns": min(after), "post_run_ids": [t["post_run_id"] for t in cited],
                                            "note": "what OpenROAD's timing repair reached on these endpoints: evidence that cell changes do not "
                                                    "close them, not a proof"}}}


FIELDS = ("class", "disposition", "title", "subject", "clusters", "explanation", "evidence", "violation", "no_eco_reason")
EVIDENCE = ("runs", "proofs", "eco", "proposals", "signoffs", "trials")


def _check(st: dict, f: dict) -> dict:
    """Every ledger check on a finding as written by the agent; returns the entry to store (no id, no time).
    Used for a new finding and, unchanged, for an amended one."""
    cls, disp = f.get("class"), f.get("disposition")
    if cls not in CLASSES:
        raise LedgerError(f"class must be one of {sorted(CLASSES)}")
    if disp not in CLASSES[cls]:
        raise LedgerError(f"disposition for {cls} must be one of {sorted(CLASSES[cls])}")
    for k in ("title", "subject", "explanation"):
        if not f.get(k):
            raise LedgerError(f"missing field: {k}")
    clusters = f.get("clusters", [])
    if not isinstance(clusters, list) or not all(isinstance(c, str) and c.strip() for c in clusters):
        raise LedgerError('clusters must be a list of cluster ids, e.g. ["S01", "H02"] (an empty list if the finding is about no timing cluster)')
    evidence = f.get("evidence", {})
    if not isinstance(evidence, dict) or not all(isinstance(evidence.get(k, []), list) for k in EVIDENCE):
        raise LedgerError(f"evidence must be an object with lists of ids under {list(EVIDENCE)}")
    ev = {k: list(evidence.get(k, [])) for k in EVIDENCE}
    known = {"runs": {r["run_id"] for r in st["runs"]}, "proofs": {p["id"] for p in st["proofs"]},
             "eco": {e["id"] for e in st["eco"]}, "proposals": {p["id"] for p in st["proposals"]},
             "signoffs": {s["id"] for s in st.get("signoffs", [])}, "trials": {t["id"] for t in st.get("trials", [])}}
    for k, ids in ev.items():
        bad = [i for i in ids if i not in known[k]]
        if bad and k == "runs" and any(str(i).startswith("signoff-") and "-calibrated-" not in str(i) for i in bad):
            raise LedgerError(f"evidence.runs cites {bad}: the runs of a signoff are kept in its own record, not among the workspace runs. "
                              f"Cite the signoff by its id under evidence.signoffs (known: {sorted(known['signoffs'])}) and give the run id in the text")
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
    rec = {"class": cls, "disposition": disp, "title": f["title"], "subject": f["subject"],
           "clusters": list(clusters), "explanation": f["explanation"], "evidence": ev}
    if disp in OPEN:
        rec |= _open_violation(st, f, ev, disp)
    if cls == "design_rule" and disp in ("eco_fixed", "eco_partial"):
        rec |= _design_rule_fixed(st, disp)
    if cls == "real_violation" and disp == "eco_fixed":
        rec |= _fixed_violation(st, f, ev)
    if disp == "needs_rtl_change":
        rec |= _needs_rtl_change(st, f, ev)
    return rec


def add(ws, st: dict, f: dict) -> dict:
    rec = {"id": f"F{len(st['findings']) + 1:02d}"} | _check(st, f) | {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "revision": 1}
    st["findings"].append(rec)
    W.save(ws, st)
    return rec


def _as_written(rec: dict) -> dict:
    """A stored entry back in the form the agent writes (what `amend` merges the changes into)."""
    f = {k: rec[k] for k in FIELDS if k in rec}
    f["evidence"] = {k: list(v) for k, v in rec["evidence"].items()}
    if "violation" in rec:
        f["violation"] = {k: rec["violation"][k] for k in ("run", "check", "endpoints")}
    return f


def amend(ws, st: dict, fid: str, changes: dict, reason: str) -> dict:
    """Change a recorded finding and keep its history. `changes` holds only the fields to change: a field given replaces
    the recorded one; inside `evidence`, each list given replaces that list. The merged entry passes through every check
    of a new finding (`_check`), against the workspace as it is now: a class or disposition can only be changed into one
    whose requirements are met. The entry keeps its id and place; every earlier version stays under `history` with its time."""
    i = next((i for i, f in enumerate(st["findings"]) if f["id"] == fid), None)
    if i is None:
        raise LedgerError(f"no finding {fid}; recorded findings: {' '.join(f['id'] for f in st['findings']) or 'none'}")
    if not isinstance(changes, dict) or not changes:
        raise LedgerError(f"the amendment file is a JSON object with the fields to change, any of: {', '.join(FIELDS)}")
    bad = [k for k in changes if k not in FIELDS]
    if bad:
        raise LedgerError(f"unknown field(s) {bad}; an amendment can change: {', '.join(FIELDS)}")
    if not str(reason or "").strip():
        raise LedgerError("an amendment needs --reason (what is corrected and why)")
    old = st["findings"][i]
    f = _as_written(old)
    for k, v in changes.items():
        if k == "evidence":
            if not isinstance(v, dict) or [x for x in v if x not in EVIDENCE]:
                raise LedgerError(f"evidence must be an object with lists of ids under {list(EVIDENCE)}")
            f["evidence"] = f["evidence"] | v
        else:
            f[k] = v
    new = _check(st, f)
    prev = {k: v for k, v in old.items() if k not in ("id", "history")}
    prev.setdefault("revision", 1)
    was, will = _as_written(prev), _as_written(new)
    changed = [k for k in FIELDS if was.get(k) != will.get(k)]
    if not changed:
        raise LedgerError(f"the amendment changes nothing in {fid}")
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    rec = {"id": fid} | new | {"time": old.get("time"), "revision": prev["revision"] + 1, "amended": now, "amend_reason": str(reason).strip(),
                               "amended_fields": changed, "history": old.get("history", []) + [prev]}
    st["findings"][i] = rec
    W.save(ws, st)
    return rec


def revision(f: dict) -> int:
    return f.get("revision", 1)


def route_open(st: dict) -> dict:
    """Route (DRC) violations of the detailed route: open work while above zero."""
    cur, so = st["current"], st.get("signoffs") or []
    if W.routed(cur):
        n, src = cur["route"]["route_drc_violations"], cur["route"]["made_by"] + " (the kept route of the design in force)"
    elif so:
        n, src = so[-1]["route_drc_violations"], f"signoff {so[-1]['id']}" + ("" if last_signoff(st) else " (of an earlier design revision)")
    else:
        return {"count": None, "note": "no detailed route yet: `signoff` routes the design in force and counts them"}
    return {"count": n, "from": src, "open": bool(n),
            "note": "violations the detailed router left (shorts, spacing); a design with any is not clean. Inserted cells crowd the routing: "
                    "see gate routability_not_worse of the ECO records. 0 is the target"}


def report(ws, st: dict) -> dict:
    base, cur = W.headline(st, st["baseline"]["run_id"]), W.headline(st)
    rep = {
        "workspace": st["workspace"], "scenario": st["scenario"],
        "timing": {"at_start": base, "now": cur},
        "design_in_force": routed.describe(st),
        "constraints_in_force": st["sdc"],
        "conditional_on_human_confirmation": {
            "note": "these accepted ECOs were gated with endpoints set aside on the strength of a protected-constraint finding; if a human "
                    "does not confirm the finding, the set-aside endpoints are real violations and the ECO must be reviewed again. "
                    "Constraints in force were not changed.", "eco": view.conditions(st)},
        "findings": st["findings"],
        "amended_findings": [{"finding": f["id"], "revision": revision(f), "amended": f["amended"], "reason": f["amend_reason"],
                              "fields_changed_last": f["amended_fields"], "earlier_versions": len(f["history"])}
                             for f in st["findings"] if revision(f) > 1],
        "proposals": [{k: p[k] for k in ("id", "kind", "status", "lines", "proof", "file")} | {"what_if_run": p["what_if"]["run_id"],
                       "what_if_setup": p["what_if"]["headline"]["setup"], "what_if_hold": p["what_if"]["headline"]["hold"]} for p in st["proposals"]],
        "eco_gated_on_findings_amended_later": {
            "note": "these ECOs were gated with a view derived from a finding whose class or cited evidence was amended afterwards; the ECO record keeps the view it was "
                    "gated under (gate_views in state.json). Later ECOs are gated under the amended citations.", "eco": view.amended_since(st)},
        "eco": [{k: e[k] for k in ("id", "reason", "operations", "accepted", "pre_run_id", "post_run_id", "area_um2")} |
                {"failed_gates": [g for g, v in e["gates"].items() if not v["pass"]]} |
                ({"routed": {k: e["routed"][k] for k in ("started_from", "route_drc_violations")}} if e.get("routed") else {}) for e in st["eco"]],
        "proofs": [{k: p[k] for k in ("id", "kind", "verdict", "result")} for p in st["proofs"]],
        "eco_ops_on_constraint_bug_paths": cbpath.summary(st),
        "open": {"setup_failing_endpoints": cur["setup"]["failing_endpoints"], "hold_failing_endpoints": cur["hold"]["failing_endpoints"],
                 "hold_below_routing_margin": (cur.get("hold_margin") or {}) | {
                     "note": "endpoints_below_margin counts every endpoint with less hold slack than required_slack_ns in the global-route "
                             "estimate, the failing ones included; one that passes with less is expected to fail after detailed route, so "
                             "a hold fix is complete only when none is left. Empty for a run without this view."},
                 "design_rule_pins": cur["drv_violating_pins"],
                 "design_rule_pins_by_view": {
                     "plain_estimate": cur["drv_violating_pins"] | {"view": R.plain_view(W.report_of(st))},
                     "guard_band": cur.get("drv_guard_violating_pins"),
                     "after_extraction": ({k: v for k, v in st["signoffs"][-1].items() if k != "files"}
                                          | {"of_the_design_in_force": st["signoffs"][-1]["design_revision"] == st["current"]["seq"],
                                             "signoffs": [x["id"] for x in st["signoffs"]]}) if st.get("signoffs") else None,
                     "note": "the ECO gates enforce both views; the guard band (wire capacitance scaled up, margin for detailed route) is the "
                             "stricter one and the one `drv` lists. design_rule_pins is the plain estimate. guard_band is null for a run without it. "
                             "after_extraction is the last `signoff` (detailed route, extracted parasitics); null if none was run. "
                             "After a routed ECO the design in force is detail-routed: plain_estimate then holds the extracted numbers of the "
                             "kept route (its view says so), guard_band is null, and the gates measure that view."},
                 "real_violations_not_fixed": [
                     {"finding": f["id"], "disposition": f["disposition"], "check": (v := f["violation"])["check"], "endpoints": len(v["endpoints"]),
                      "still_failing": len(set(v["endpoints"]) & set(_failing(st, st["current"]["run_id"], v["check"]))),
                      "rejected_eco": {r["id"]: r["failed_gates"] for r in f.get("rejected_eco", [])}}
                     for f in st["findings"] if f["disposition"] in OPEN] + [
                     # Open until the RTL changes. A finding recorded before repair trials existed has no endpoint list.
                     {"finding": f["id"], "disposition": f["disposition"], "check": (v := f.get("violation") or {}).get("check"),
                      "endpoints": len(v["endpoints"]) if v else None,
                      "still_failing": len(set(v["endpoints"]) & set(_failing(st, st["current"]["run_id"], "setup"))) if v else None, "rejected_eco": {},
                      "subject": f["subject"], "clusters": f["clusters"], "cited_runs": f["evidence"]["runs"]}
                     | ({"repair_trials": v["repair_trials"] | {"of_the_design_in_force": v["repair_trials"]["design_revision"] == st["current"]["seq"]}} if v else {})
                     for f in st["findings"] if f["class"] == "real_violation" and f["disposition"] == "needs_rtl_change"],
                 "closed_by_a_repair_trial_but_still_failing": {
                     "endpoints": trial.closable_open(st),
                     "note": "setup endpoints that fail now although a repair trial closed them by cell changes alone (that repair passed no gate): "
                             "open ECO work, not a need for an RTL change"},
                 "route_violations": route_open(st),
                 "proposals_awaiting_human": [p["id"] for p in st["proposals"] if p["status"] == "pending_human_approval"]},
    }
    (W.path(ws) / "report.json").write_text(json.dumps(rep, indent=1))
    rep["report"] = rel(W.path(ws) / "report.json")
    return rep
