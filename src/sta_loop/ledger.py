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
    return _failing_in(rep, check)


def _failing_in(rep: dict, check: str) -> dict:
    low = R.below_hold_margin(rep) if check == "hold" else None
    return {p["endpoint"]: p for p in (rep["corners"][CORNER[check]]["violators"][check] if low is None else low)}


# A violation cited from a run under other constraints than those in force (a `whatif` run, e.g. one that drops an
# exception): the path may not be timed at all under the constraints in force (the exception hides it), so "does it
# still fail" and "is it fixed" would always read "no" there. Such a violation is therefore also checked on the design
# in force under the constraints of the cited run (one OpenSTA run, reused while design and constraints are unchanged),
# and for eco_fixed on the extracted design of the last signoff under them as well.
def _view_sdc(st: dict, run_id: str):
    """The constraints file of a cited run if it differs from the constraints in force, else None."""
    sdc = W.report_of(st, run_id).get("sdc") or {}
    if not sdc.get("sha256") or not st.get("sdc") or sdc["sha256"] in {R.sha256(ROOT / st["sdc"]), R.sha256(ROOT / st.get("sdc_original", st["sdc"]))}:
        return None
    f = ROOT / sdc["path"]
    if not f.exists() or R.sha256(f) != sdc["sha256"]:
        raise LedgerError(f"{sdc['path']}, the constraints of run {run_id}, is missing or has changed; make that `whatif` run again and cite the new one")
    if exception_only(st, run_id) is False:
        raise LedgerError(f"run {run_id} is a `whatif` run that changes more than timing exceptions in force (it replaces a non-exception line or adds "
                          "a line): a path that fails only there is not a violation of this design. A violation is cited from a run under the "
                          "constraints in force, or from a `whatif` run that only drops or replaces exception lines (a path an exception hides)")
    return f


def exception_only(st: dict, run_id: str) -> bool | None:
    """True if `run_id` is a `whatif` run that only drops or replaces timing exceptions in force; False if it changes
    anything else; None if it is not a `whatif --drop-line/--replace-line/--add-line` run of this workspace."""
    ch = view._change(st, run_id)
    if ch is None:
        return None
    return not ch["added"] and all(e["kind"] == "exception" for e in ch["dropped"] + [e for e, _ in ch["replaced"]])


def _netlist_sha(st: dict, run_id: str) -> str | None:
    return (W.report_of(st, run_id).get("netlist") or {}).get("sha256")


def was_in_force(st: dict, run_id: str) -> bool | None:
    """Whether the design a run measured was the design in force at some time: the design the workspace started from or
    the result of an accepted ECO (not a rejected patch, not a repair trial). None: the run records no netlist."""
    sha = _netlist_sha(st, run_id)
    if sha is None:
        return None
    ok = {_netlist_sha(st, st["baseline"]["run_id"])} if st.get("baseline") else set()
    ok |= {_netlist_sha(st, e["post_run_id"]) for e in st["eco"] if e["accepted"] and e.get("post_run_id")}
    return sha in ok


def _now(ws, st: dict, run_id: str, check: str) -> tuple[dict, dict | None]:
    """(endpoint -> failing path now, the extra view used or None). Now = the current run under the constraints in force,
    and, for a violation cited from a run under other constraints, also the design in force under those."""
    now = dict(_failing(st, st["current"]["run_id"], check))
    f = _view_sdc(st, run_id)
    if f is None:
        return now, None
    rep = view._pre(ws, st, st["current"], f, "ledger-view")
    for e, p in _failing_in(rep, check).items():
        if e not in now or p["slack_ns"] < now[e]["slack_ns"]:
            now[e] = p
    return now, {"constraints_of_run": run_id, "sdc": W.report_of(st, run_id)["sdc"]["path"], "design_in_force_run": rep["run_id"],
                 "note": "this violation was cited from a run under other constraints than those in force (a path an exception in force hides is "
                         "not timed under them); it is checked on the design in force under the constraints of that run as well"}


def _touches(e: dict, paths: list[dict]) -> int:
    """number of operations of ECO attempt `e` that act on the given failing paths"""
    ends = {p["endpoint"] for p in paths}
    stages = [s for p in paths for s in p.get("stages", [])]
    cells = {s["pin"].rpartition("/")[0] for s in stages if s.get("cell")} - {""}
    nets = {s["net"] for s in stages if s.get("net")}
    return sum((o["op"] == "hold_delay" and o.get("pin") in ends) or (o["op"] == "resize" and o.get("instance") in cells)
               or (o["op"] in ("buffer_net", "repeater") and o.get("net") in nets) for o in json.loads((ROOT / e["ops"]).read_text()))


def _open_violation(st: dict, f: dict, ev: dict, disp: str, ws=None) -> dict:
    """Check a real violation recorded as not fixed. Every number stored here is read from a run report."""
    v = f.get("violation") or {}
    if v.get("run") not in ev["runs"] or v.get("check") not in CORNER:
        raise LedgerError(f'{disp} needs "violation": {{"run": <a run id cited in evidence.runs>, "check": "setup" | "hold", '
                          '"endpoints": [..]}} (leave endpoints out for every failing endpoint of that check in that run)')
    was = _failing(st, v["run"], v["check"])
    now, extra = _now(ws, st, v["run"], v["check"])
    names = list(v.get("endpoints") or was)
    bad = [n for n in names if n not in was]
    if bad or not names:
        raise LedgerError(f"violation.endpoints: {bad[:5] or 'no endpoint'} failing {v['check']} at {CORNER[v['check']]} in run {v['run']}"
                          + (" (these do not fail there)" if bad else ""))
    still = [n for n in names if n in now]
    if not still:
        raise LedgerError(f"none of these endpoints fails {v['check']} in the current run {st['current']['run_id']}"
                          + (f" nor on the design in force under the constraints of {v['run']} (run {extra['design_in_force_run']})" if extra else "")
                          + ": the violation is not open; use eco_fixed and cite the accepted ECO")
    paths = [was[n] for n in names]
    touched = {e["id"]: n for e in st["eco"] if (n := _touches(e, paths))}
    out = {"violation": {"run": v["run"], "check": v["check"], "corner": CORNER[v["check"]], "endpoints": names,
                         "worst_slack_ns": min(p["slack_ns"] for p in paths), "current_run": st["current"]["run_id"],
                         "still_failing": len(still), "worst_slack_now_ns": min(now[n]["slack_ns"] for n in still)}
                         | ({"view": extra} if extra else {})}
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
        if n["driver_kind"] == "input_port" and n.get("port_edge_set_by_constraint"):
            # The edge at the port is protected, but only the pins directly on the port's net see it: one buffer behind the
            # port (`repeater`) leaves a single pin there. With more than one load, all but one pin are fixable.
            f = pins - 1 if (n.get("fanout") or 1) > 1 and pins > 1 else 0
        else:
            f = pins if n["driver_kind"] == "cell" or n["driver_kind"] == "input_port" else 0
        fix, floor = fix + f, floor + pins - f
        if pins - f:
            nets.append({"net": n["net"], "pins": pins, "floor_pins": pins - f, "driver": n.get("driver"),
                         "why": "input port whose edge is set by a constraint (protected): no ECO changes that edge at the pin directly behind the port"
                                + (f"; {f} more pin(s) on this net can be moved behind a repeater" if f else "")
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
    if r["route_drc_violations"] is None:
        raise LedgerError(f"signoff {s['id']} records no route-violation count (the router's log line is missing); run `signoff` again")
    drc = r["route_drc_violations"]
    if disp == "eco_fixed" and (r["fixable_pins"] or drc):
        raise LedgerError(f"design_rule eco_fixed: signoff {s['id']} of the design in force leaves {r['fixable_pins']} design-rule pin(s) an ECO "
                          f"can fix and {drc} route violation(s); record eco_partial (or fix them). " + FIXED_RULE)
    if disp == "eco_partial" and not r["fixable_pins"] and not drc:
        raise LedgerError(f"design_rule eco_partial: signoff {s['id']} of the design in force leaves no fixable design-rule pin and no route "
                          f"violation ({r['floor_pins']} pin(s) at the floor, recorded by the ledger); record eco_fixed. " + FIXED_RULE)
    return {"after_extraction": r}


def _explained(st: dict, before: str, after: str) -> dict:
    """Endpoints that fail in run `before` and not in run `after` (same design, other constraints), per check."""
    out = {}
    for c in CORNER:
        a, b = _failing(st, before, c), _failing(st, after, c)
        out[c] = sorted(e for e in a if e not in b)
    return out


def _base_run(st: dict, run_id: str) -> str | None:
    """The latest earlier run of the same design under the constraints in force (run ids end in netlist and constraints hashes)."""
    ids = [r["run_id"] for r in st["runs"]]
    try:
        tail = run_id.rsplit("-", 1)[-1][:6] + R.sha256(ROOT / st["sdc"])[:6]
    except OSError:
        return None
    return next((i for i in reversed(ids[:ids.index(run_id)]) if i.rsplit("-", 1)[-1][:12] == tail and "corners" in W.report_of(st, i)), None)


def _constraint_evidence(st: dict, cls: str, ev: dict) -> dict:
    """What the cited evidence of a constraint finding actually shows, read from the cited runs (never from the text)."""
    if cls == "constraint_bug":
        props = [p for p in st["proposals"] if p["id"] in ev["proposals"]]
        ex = {p["id"]: _explained(st, p["what_if"]["before_run_id"], p["what_if"]["run_id"]) for p in props if p.get("what_if", {}).get("before_run_id")}
        if ex and not any(v for x in ex.values() for v in x.values()):
            raise LedgerError(f"the cited proposal(s) {sorted(ex)} remove no failing endpoint (in their what-if run every endpoint that failed before still "
                              "fails): they explain no violation. Cite the proposal that covers the failing paths this finding is about")
        return {"explained_by_proposals": {i: {c: {"endpoints": len(v), "names": v} for c, v in x.items()} for i, x in ex.items()}}
    if cls == "unjustified_exception":
        proofs = {p["id"]: p for p in st["proofs"]}
        if all(proofs[i]["verdict"] in ("PROVEN", "CONFIRMED") for i in ev["proofs"]):
            raise LedgerError(f"an unjustified_exception finding must cite the proof or structural check that FAILED for the exception; {ev['proofs']} "
                              "all succeeded (PROVEN / CONFIRMED)")
        hit = [r for r in ev["runs"] if (ch := view._change(st, r)) and any(e["kind"] == "exception" for e in ch["dropped"] + [e for e, _ in ch["replaced"]])]
        if not hit:
            raise LedgerError("an unjustified_exception finding must cite a `whatif` run that drops or replaces the exception (`whatif --drop-line` / "
                              "`--replace-line`): it measures what the exception hides")
        return {}
    wi = [r for r in ev["runs"] if (ch := view._change(st, r)) and (ch["replaced"] or ch["added"])]
    if not wi:
        raise LedgerError("a constraint_bug_protected finding must cite a `whatif` run that replaces the suspected line or adds the missing one "
                          "(`whatif --replace-line` / `--add-line`): it measures what the suspected error costs")
    ex = {r: _explained(st, b, r) for r in wi if (b := _base_run(st, r))}
    return {"explained_by_what_if": {r: {c: {"endpoints": len(v), "names": v} for c, v in x.items()} for r, x in ex.items()}}


def _signoff_failing(st: dict, s: dict, check: str) -> dict:
    rec = _signoff_record(st, s)
    rid = rec["constraints_in_force"]["run_id"]
    rep = json.loads((ROOT / rec["files"] / "runs" / rid / "report.json").read_text())
    return rid, {p["endpoint"]: p for p in rep["corners"][CORNER[check]]["violators"][check]}


def _signoff_view(st: dict, s: dict, sdc, check: str) -> tuple[str, dict]:
    """The extracted design of signoff `s` timed under another constraints file (one OpenSTA run, kept with the signoff)."""
    d = ROOT / s["files"]
    ph = json.loads((d / "phys.json").read_text()) if (d / "phys.json").exists() else {}
    if not ph or not all((ROOT / ph[k]).exists() for k in ("netlist", "spef")):
        raise LedgerError(f"the extracted design of signoff {s['id']} is no longer on disk; run `signoff` again, or record eco_partial")
    rep = R.run(ROOT / ph["netlist"], sdc, spef=ROOT / ph["spef"], out_root=d / "runs", label="signoff-cited-view", top_paths=3,
                top=st.get("top", "soc_top"), extracted=True)
    return rep["run_id"], {p["endpoint"]: p for p in rep["corners"][CORNER[check]]["violators"][check]}


def _fixed_violation(st: dict, f: dict, ev: dict, ws=None) -> dict:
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
    if was_in_force(st, v["run"]) is False:
        raise LedgerError(f"real_violation eco_fixed: run {v['run']} did not measure a design that was in force (it is the run of a rejected patch or "
                          "of a repair trial): what failed only there was never a violation of this design. Cite a run of the design in force")
    paths = [was[n] for n in names]
    acting = {e["id"]: k for e in st["eco"] if e["accepted"] and e["id"] in ev["eco"] and (k := _touches(e, paths))}
    if not acting:
        raise LedgerError("real_violation eco_fixed must cite an accepted ECO with an operation on these failing paths (a resize of a cell, a buffer or "
                          "repeater on a net, or a delay cell on an endpoint pin of a listed path); the cited accepted ECO(s) have none")
    now, extra = _now(ws, st, v["run"], v["check"])
    still = [n for n in names if n in now]
    if still:
        raise LedgerError(f"real_violation eco_fixed: {len(still)} of these endpoints still fail {v['check']} in the current run "
                          f"{st['current']['run_id']}" + (f" or on the design in force under the constraints of {v['run']} (run {extra['design_in_force_run']})" if extra else "")
                          + f" (e.g. {still[0]}, slack {now[still[0]]['slack_ns']} ns{', hold counts the routing margin' if v['check'] == 'hold' else ''}); "
                          "record eco_partial. " + FIXED_RULE)
    s = last_signoff(st)
    if s is None:
        raise LedgerError("real_violation eco_fixed: no signoff of the design in force; run `signoff`, or record eco_partial. " + FIXED_RULE)
    rid, ext = _signoff_failing(st, s, v["check"])
    late = [n for n in names if n in ext]
    if late:
        raise LedgerError(f"real_violation eco_fixed: {len(late)} of these endpoints fail {v['check']} after extraction in signoff {s['id']} "
                          f"(run {rid}; e.g. {late[0]}, slack {ext[late[0]]['slack_ns']} ns); record eco_partial. " + FIXED_RULE)
    after = {"signoff": s["id"], "run_id": rid, "failing": 0}
    if extra:
        vrid, vext = _signoff_view(st, s, ROOT / extra["sdc"], v["check"])
        late = [n for n in names if n in vext]
        if late:
            raise LedgerError(f"real_violation eco_fixed: {len(late)} of these endpoints fail {v['check']} after extraction in signoff {s['id']} under the "
                              f"constraints of {v['run']} (run {vrid}; e.g. {late[0]}, slack {vext[late[0]]['slack_ns']} ns); record eco_partial. " + FIXED_RULE)
        after |= {"under_the_constraints_of_the_cited_run": {"run_id": vrid, "failing": 0}}
    return {"violation": {"run": v["run"], "check": v["check"], "corner": CORNER[v["check"]], "endpoints": names,
                          "worst_slack_ns": min(was[n]["slack_ns"] for n in names), "current_run": st["current"]["run_id"], "still_failing": 0,
                          "accepted_eco_ops_on_these_paths": acting, "after_extraction": after} | ({"view": extra} if extra else {})}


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
    odd = [t["id"] for t in cited if t["constraints"].get("whatif_run") and exception_only(st, t["constraints"]["whatif_run"]) is False]
    if odd:
        raise LedgerError(f"trial(s) {odd} were made under a `whatif` run that changes more than timing exceptions in force: what fails only under "
                          "tightened constraints is not a violation of this design. Use a trial under the constraints in force, or under a `whatif` "
                          "run that only drops or replaces exception lines")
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


def _check(st: dict, f: dict, ws=None) -> dict:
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
           "clusters": list(clusters), "explanation": f["explanation"], "evidence": ev,
           "checked_at_design_revision": (st.get("current") or {}).get("seq")}
    if cls in ("constraint_bug", "constraint_bug_protected", "unjustified_exception"):
        rec |= _constraint_evidence(st, cls, ev)
    if disp in OPEN:
        rec |= _open_violation(st, f, ev, disp, ws)
    if cls == "design_rule" and disp in ("eco_fixed", "eco_partial"):
        rec |= _design_rule_fixed(st, disp)
    if cls == "real_violation" and disp == "eco_fixed":
        rec |= _fixed_violation(st, f, ev, ws)
    if disp == "needs_rtl_change":
        rec |= _needs_rtl_change(st, f, ev)
    return rec


def add(ws, st: dict, f: dict) -> dict:
    rec = {"id": f"F{len(st['findings']) + 1:02d}"} | _check(st, f, ws) | {"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "revision": 1}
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
    new = _check(st, f, ws)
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


def _still(ws, st: dict, v: dict) -> int:
    """How many endpoints of a recorded violation fail now (in the view the entry was checked in, see _now)."""
    try:
        now = _now(ws, st, v["run"], v["check"])[0] if v.get("view") else _failing(st, st["current"]["run_id"], v["check"])
    except LedgerError:
        now = _failing(st, st["current"]["run_id"], v["check"])
    return len(set(v["endpoints"]) & set(now))


def _still_rtl(ws, st: dict, v: dict) -> int:
    """The same for a needs_rtl_change entry: under the constraints of its repair trials (those of a `whatif` run for a hidden path)."""
    now = dict(_failing(st, st["current"]["run_id"], "setup"))
    for t in st.get("trials", []):
        if t["id"] in v.get("repair_trials", {}).get("ids", []):
            now |= trial.failing_under(ws, st, t)
    return len(set(v["endpoints"]) & set(now))


def _stale_fixed(st: dict) -> list[dict]:
    """eco_fixed findings whose checks were made on an earlier design than the one in force."""
    seq = st["current"].get("seq")
    return [{"finding": f["id"], "class": f["class"], "checked_at_design_revision": f["checked_at_design_revision"], "design_in_force": seq}
            for f in st["findings"] if f["disposition"] == "eco_fixed" and f.get("checked_at_design_revision") not in (None, seq)]


def _eco_before_explanation(st: dict) -> list[dict]:
    """Accepted ECOs with operations on paths that a constraint finding recorded LATER explains (the endpoints its cited
    proposal or what-if run makes pass). The constraint-bug-path rule is applied when a patch is submitted, with the
    evidence the workspace has then, so such a patch was not screened. Here it is screened after the fact, by the same
    rule (cbpath.classify), on the ECO's own pre run: an operation is a design-rule fix (its net violated then), shared
    (its target is also on a path that failed then and that no constraint finding explains), or one the rule would have
    left out. Nothing is undone; the operations of the last kind are named for a reviewer."""
    said = lambda f: {e for x in list(f.get("explained_by_proposals", {}).values()) + list(f.get("explained_by_what_if", {}).values())
                      for c in ("setup", "hold") for e in x[c]["names"]}
    told = {f["id"]: (f, s) for f in st["findings"] if (s := said(f))}
    every = set().union(*(s for _, s in told.values())) if told else set()
    out, netlist = [], st["baseline"].get("netlist")
    for e in st["eco"]:
        if not e["accepted"]:
            continue
        mine, netlist = netlist, e.get("current_netlist") or netlist
        late = {i: s for i, (f, s) in told.items() if e.get("time", "") < f.get("time", "")}
        ex = set().union(*late.values()) if late else set()
        try:
            pre = W.report_of(st, e["pre_run_id"])
        except W.WsError:
            continue
        fail = [p for c, k in (("ss", "setup"), ("ff", "hold")) for p in pre["corners"][c]["violators"][k]]
        paths = [p for p in fail if p["endpoint"] in ex]
        n = _touches(e, paths) if paths else 0
        if not n:
            continue
        row = {"eco": e["id"], "operations_on_these_paths": n,
               "explained_later_by_findings": sorted(i for i, s in late.items() if any(p["endpoint"] in s for p in paths))}
        try:
            if not mine:
                raise ValueError("the workspace does not record the design it started from")
            nl = N.read(ROOT / mine)
            rest = [p for p in fail if p["endpoint"] not in every]
            bug, opn, viol = cbpath._targets(paths), cbpath._targets(rest), cbpath.drv_nets(pre, nl)
            hold = {p["endpoint"] for p in pre["corners"]["ff"]["violators"]["hold"]} - every
            got = [(o, v) for o in json.loads((ROOT / e["ops"]).read_text()) if (v := cbpath.classify(o, nl, bug, opn, hold, viol))]
            left = [{k: o[k] for k in ("op", "instance", "net", "pin", "cell") if k in o} | {"constraint_bug_endpoints": v["constraint_bug_endpoints"]}
                    for o, v in got if "left_out_because" in v]
            row |= {"operations_on_these_paths": len(got), "screened_after_the_fact": {
                "design_rule_fix": sum(v.get("marked") == cbpath.MARK_DRV for _, v in got),
                "shared_with_a_path_no_constraint_finding_explains": sum(v.get("marked") == cbpath.MARK_OPEN for _, v in got),
                "would_have_been_left_out": len(left), "would_have_been_left_out_ops": left[:cbpath.LIST_CAP],
                "pre_run_id": pre["run_id"]}}
        except (OSError, KeyError, ValueError) as err:   # the design this ECO started from is not readable any more
            row |= {"screened_after_the_fact": None, "not_screened_because": f"{type(err).__name__}: {err}"[:200]}
        out.append(row)
    return out


def _unnamed(st: dict) -> dict:
    """Endpoints failing now (current run, constraints in force) that no finding accounts for by name: not in a
    `violation` list, and not among the endpoints a cited proposal or what-if run of a constraint finding explains."""
    named = set()
    for f in st["findings"]:
        named |= set((f.get("violation") or {}).get("endpoints", []))
        for x in list(f.get("explained_by_proposals", {}).values()) + list(f.get("explained_by_what_if", {}).values()):
            named |= {e for c in x.values() for e in c["names"]}
    out = {}
    for c in CORNER:
        left = sorted(e for e in _failing(st, st["current"]["run_id"], c) if e not in named)
        out[c] = {"endpoints": len(left), "names": left[:40]}
    return out | {"note": "endpoints that fail now and that no finding names (violation.endpoints) or explains (the endpoints a cited proposal or what-if "
                          "run of a constraint finding makes pass; the tool reads them from those runs). Every failing endpoint should be covered by a "
                          "finding. Hold counts endpoints below the routing margin. A finding recorded by an earlier version of the tool carries no such list"}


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
                      "still_failing": _still(ws, st, v),
                      "rejected_eco": {r["id"]: r["failed_gates"] for r in f.get("rejected_eco", [])}}
                     for f in st["findings"] if f["disposition"] in OPEN] + [
                     # Open until the RTL changes. A finding recorded before repair trials existed has no endpoint list.
                     {"finding": f["id"], "disposition": f["disposition"], "check": (v := f.get("violation") or {}).get("check"),
                      "endpoints": len(v["endpoints"]) if v else None,
                      "still_failing": _still_rtl(ws, st, v) if v else None, "rejected_eco": {},
                      "subject": f["subject"], "clusters": f["clusters"], "cited_runs": f["evidence"]["runs"]}
                     | ({"repair_trials": v["repair_trials"] | {"of_the_design_in_force": v["repair_trials"]["design_revision"] == st["current"]["seq"]}} if v else {})
                     for f in st["findings"] if f["class"] == "real_violation" and f["disposition"] == "needs_rtl_change"],
                 "closed_by_a_repair_trial_but_still_failing": {
                     "endpoints": trial.closable_open(st, ws),
                     "note": "setup endpoints that fail now although a repair trial closed them by cell changes alone (that repair passed no gate): "
                             "open ECO work, not a need for an RTL change"},
                 "failing_endpoints_no_finding_accounts_for": _unnamed(st),
                 "fixed_claims_checked_on_an_earlier_design": {
                     "findings": _stale_fixed(st),
                     "note": "eco_fixed findings recorded before the design in force changed again: the claim was checked on an earlier design "
                             "revision (and its signoff). Run `signoff` and amend the finding, which re-checks it on the design in force"},
                 "interrupted_eco_attempts": st.get("eco_interrupted", []),
                 "eco_before_the_constraint_finding": {
                     "eco": _eco_before_explanation(st),
                     "note": "accepted ECOs with operations on paths that a constraint finding recorded afterwards explains. The constraint-bug-path "
                             "rule did not screen them when they ran, because the evidence did not exist yet. `screened_after_the_fact` applies the "
                             "same rule to the ECO's own pre run and to the endpoints the later findings explain (the explained view of that earlier "
                             "design is not timed again: its parasitics are not kept). Operations under `would_have_been_left_out` are in the "
                             "design and speed up a path that fails only because of a constraint error: a reviewer should read them. To avoid "
                             "them, record the constraint finding before the ECO"},
                 "route_violations": route_open(st),
                 "proposals_awaiting_human": [p["id"] for p in st["proposals"] if p["status"] == "pending_human_approval"]},
    }
    W.save(ws, st)   # a violation cited from a `whatif` run is re-timed under that run's constraints: those runs are recorded
    (W.path(ws) / "report.json").write_text(json.dumps(rep, indent=1))
    rep["report"] = rel(W.path(ws) / "report.json")
    return rep
