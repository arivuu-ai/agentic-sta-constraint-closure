"""Repair trial: evidence for (or against) the claim that a setup violation needs an RTL change.

OpenROAD's own timing repair (upsizing, buffering, cloning, pin swaps; designs/picorv32/trial.tcl) is run on a COPY of
the design in force, on the named endpoints only, and the result is timed in OpenSTA under the same constraints. An
endpoint it closes can be closed without changing the RTL, so it cannot be recorded as `needs_rtl_change` (ledger.py).
An endpoint it leaves failing is evidence, not a proof: another tool or more effort might still close it, so the trial
also records the slack it reached.

A trial never changes the design in force, passes no gate and costs no ECO budget. The repaired design may break hold
or design rules; those counts are recorded. The cells it resized are written as an `eco` operations file, so that the
agent can submit them as an ordinary patch, through every gate.
"""
import json
import re
import time
from pathlib import Path

from . import cluster, netlist as N, opensta, pathview, phys, run as R, view as V, ws as W
from .paths import CORNERS, DESIGN, ROOT, SETUP_CORNER, rel

TRIAL_TCL = DESIGN / "trial.tcl"
SETUP_MARGIN_NS = 0.3   # extra slack the repair aims for, so that an endpoint does not miss by what the final route adds (measured: docs/results/repair-trial.md)
TIMEOUT_S = 1800


def _setup(rep: dict) -> dict:
    return {p["endpoint"]: p["slack_ns"] for p in rep["corners"][SETUP_CORNER]["violators"]["setup"]}


def _constraints(ws, st: dict, whatif: str | None) -> tuple[Path, dict, dict]:
    """(constraints of the trial, run of the design in force under them, run whose cluster ids the caller uses)"""
    from . import eco
    if whatif:
        rep = pathview.full_report(st, whatif)
        if not pathview.design_of(st, rep)["is_design_in_force"]:
            raise W.WsError(f"run {whatif} was made on an earlier design revision; run the `whatif` again on the design in force")
        return pathview._inputs(rep)["sdc"], rep, rep
    sdc, pending = eco._gate_view(ws, st)   # in force plus pending proof-backed proposals, as the ECO gates see it
    cur = W.report_of(st)
    return sdc, (V._pre(ws, st, st["current"], sdc, "trial-pre") if pending else cur), cur


def pick(rep: dict, pre: dict, nl: N.Netlist, clusters: list[str], endpoints: list[str]) -> tuple[list, list]:
    """(endpoints that fail setup in `pre`, the others): from cluster ids of run `rep` and endpoint names."""
    names = list(endpoints)
    if clusters:
        cl = {c["id"]: c for c in cluster.timing_clusters(rep, nl)}
        for cid in clusters:
            if cid not in cl or not cid.startswith("S"):
                raise W.WsError(f"{cid} is not a setup cluster of run {rep['run_id']}; valid ids: {' '.join(i for i in cl if i.startswith('S')) or 'none'}")
            names += [p["endpoint"] for p in cl[cid]["_paths"]]
    fail, names = _setup(pre), list(dict.fromkeys(names))
    return [e for e in names if e in fail], [e for e in names if e not in fail]


def changed_cells(nl0: N.Netlist, nl1: N.Netlist) -> tuple[list[dict], dict]:
    """Resizes as `eco` operations (same function and pins only), and counts of every structural change."""
    diff = [i for i in nl0.insts if i in nl1.insts and nl0.cell(i) != nl1.cell(i)]
    ops = [{"op": "resize", "instance": i, "cell": nl1.cell(i)} for i in diff
           if N.function_signature(nl0.cell(i)) == N.function_signature(nl1.cell(i))]
    return ops, {"resized": len(diff), "inserted": sum(i not in nl0.insts for i in nl1.insts), "removed": sum(i not in nl1.insts for i in nl0.insts)}


def run(ws, st: dict, clusters: list[str], endpoints: list[str], whatif: str | None = None) -> dict:
    if not clusters and not endpoints:
        raise W.WsError("give --cluster ID [ID ..] and/or --endpoint PIN [PIN ..]")
    sdc, pre, ids_of = _constraints(ws, st, whatif)
    cur = st["current"]
    nl0 = N.read(ROOT / cur["netlist"])
    ends, passing = pick(ids_of, pre, nl0, clusters, endpoints)
    if not ends:
        raise W.WsError(f"none of these endpoints fails setup in run {pre['run_id']}: nothing to repair (for a path an exception in force hides, "
                        "make a `whatif` run and give its id with --whatif)")
    tid = f"T{len(st.get('trials', [])) + 1:02d}"
    out = W.path(ws) / "trials" / tid
    out.mkdir(parents=True, exist_ok=True)
    (out / "endpoints.txt").write_text("\n".join(ends) + "\n")
    t0 = time.time()
    log = opensta.run_openroad(TRIAL_TCL, out / "pnr.log", {
        "PNR_DB": rel(ROOT / cur["db"]), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(out),
        "TRIAL_ENDPOINTS": rel(out / "endpoints.txt"), "TRIAL_MARGIN": str(SETUP_MARGIN_NS)}, timeout=TIMEOUT_S)
    lost = re.findall(r"^@@PNR UNRESOLVED (\S+)$", log, re.M)
    if lost:
        raise opensta.OpenSTAError(f"the trial could not find endpoint(s) {lost[:5]} in the layout database, see {out / 'pnr.log'}")
    ph = phys._finish(out, {"kind": "repair trial", "source_db": cur["db"]})
    post = W.sta(ws, st, ph, sdc, f"trial-{tid}")
    seconds = round(time.time() - t0, 1)
    a, b = _setup(pre), _setup(post)
    ops, cells = changed_cells(nl0, N.read(out / "netlist.v"))
    (out / "resizes.json").write_text(json.dumps(ops, indent=1))
    h0, h1 = R.headline(pre), R.headline(post)
    rec = {"id": tid, "design_revision": cur["seq"], "constraints": {"sdc": rel(sdc), "sha256": R.sha256(sdc), "whatif_run": whatif},
           "pre_run_id": pre["run_id"], "post_run_id": post["run_id"], "margin_ns": SETUP_MARGIN_NS,
           "endpoints": [{"endpoint": e, "slack_before_ns": a[e], "slack_after_ns": b.get(e), "closed": e not in b} for e in ends],
           "closed": sum(e not in b for e in ends), "still_failing": sum(e in b for e in ends),
           "worst_slack_ns": [min(a[e] for e in ends), min((b[e] for e in ends if e in b), default=None)],
           "cells": cells, "resizes": rel(out / "resizes.json"), "resize_operations": len(ops),
           "whole_design": {"setup_failing_endpoints": [h0["setup"]["failing_endpoints"], h1["setup"]["failing_endpoints"]],
                            "hold_failing_endpoints": [h0["hold"]["failing_endpoints"], h1["hold"]["failing_endpoints"]],
                            "design_rule_pins": [h0["drv_violating_pins"], h1["drv_violating_pins"]]},
           "log": ph["log"], "seconds": seconds, "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    for f in ("design.odb", "parasitics.spef"):   # large, and the repaired design is never used
        (out / f).unlink(missing_ok=True)
    (out / "trial.json").write_text(json.dumps(rec, indent=1))
    st.setdefault("trials", []).append(rec)
    W.save(ws, st)
    return rec | {"not_failing_setup_here": passing} | {
        "note": "analysis only: the design in force is unchanged and no ECO budget was spent. slack_after_ns null = the endpoint meets setup after the "
                "repair. Before and after are OpenSTA runs under the same constraints" + (" (before: extracted parasitics of the kept route; after: a "
                "global-route estimate)" if W.routed(cur) else "") + ". An endpoint the repair closes can be closed without an RTL change and cannot be "
                "recorded as needs_rtl_change. `resizes` is an operations file for `eco` with the cells the repair resized (its buffers are not in it); "
                "every gate applies to it. whole_design shows what the repair did elsewhere; nothing gated it"}


def same_view(st: dict, t: dict) -> list[dict]:
    """Every trial of the workspace on the same design revision that says something about the endpoints of `t` (itself
    included): one under the same constraints, and, when `t` is not under a `whatif` run, every other such trial too
    (the constraints in force with or without pending proposals: a proposal made between two trials changes the file
    but relaxes only paths it proves)."""
    plain = not t["constraints"].get("whatif_run")
    return [x for x in st.get("trials", []) if x["design_revision"] == t["design_revision"]
            and (x["constraints"]["sha256"] == t["constraints"]["sha256"] or plain and not x["constraints"].get("whatif_run"))]


def failing_under(ws, st: dict, t: dict) -> dict:
    """endpoint -> setup slack on the design in force under the constraints of trial `t`, when that trial was made under
    a `whatif` run (a path an exception in force hides fails only there). Empty otherwise, or if that file is gone."""
    c = t["constraints"]
    f = ROOT / c["sdc"]
    if ws is None or not c.get("whatif_run") or not f.exists() or R.sha256(f) != c["sha256"]:
        return {}
    return _setup(V._pre(ws, st, st["current"], f, "trial-view"))


def closable_open(st: dict, ws=None) -> list[dict]:
    """Endpoints a trial closed that still fail setup now: in the current run, or, for a trial made under a `whatif` run,
    on the design in force under that run's constraints."""
    cur, out, now = _setup(W.report_of(st)) if st.get("trials") else {}, {}, {}
    for t in st.get("trials", []):
        here = cur | failing_under(ws, st, t)
        for e in t["endpoints"]:
            if e["closed"] and e["endpoint"] in here:
                out.setdefault(e["endpoint"], []).append(t["id"])
                now[e["endpoint"]] = min(here[e["endpoint"]], now.get(e["endpoint"], 0.0))
    named = {}
    for f in st["findings"]:
        for e in (f.get("violation") or {}).get("endpoints", []):
            named.setdefault(e, []).append(f["id"])
    return [{"endpoint": e, "slack_now_ns": now[e], "closed_by_trials": t, "named_in_findings": named.get(e, [])} for e, t in out.items()]
