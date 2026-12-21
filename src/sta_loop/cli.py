import argparse
import contextlib
import json
import subprocess
import sys
from pathlib import Path

from . import blame, cbpath, routed, cluster, eco, evidence, formal, ledger, netlist, run as run_mod, sdc, synth as synth_mod, view, ws as W
from .opensta import OpenSTAError
from .paths import ROOT, rel


def out(obj):
    json.dump(obj, sys.stdout, indent=1)
    print()


def cmd_synth(a):
    for mode in a.trim_mode:
        print(synth_mod.synth(mode, force=a.force))


def cmd_run(a):
    rep = run_mod.run(Path(a.netlist), Path(a.sdc), top_paths=a.top_paths, label=a.label, spef=Path(a.spef) if a.spef else None)
    out(rep if a.full else run_mod.headline(rep) | {"report": rep["report"]})


def cmd_bench(a):
    sys.path.insert(0, str(ROOT))
    from bench import seed
    from . import phys
    seed.NEW_ONLY, seed.HARDENED, phys.UTIL = a.new_only, a.hardened, a.util or phys.UTIL
    if a.design == "aes":
        from bench import seed_aes
        seed_aes.main_generate(a.scenarios, a.seed, a.prefix or "a")
    elif a.design == "chanfilt":
        from bench import seed_chanfilt
        seed_chanfilt.main_generate(a.scenarios, a.seed, a.prefix or seed_chanfilt.PREFIX)
    else:
        seed.main_generate(a.scenarios, a.seed, a.prefix or "s")
    prefix = a.prefix or {"aes": "a", "chanfilt": "c"}.get(a.design, "s")
    dup = seed.copies(prefix) if a.new_only else {}
    if dup:
        raise SystemExit(f"COPIES of scenarios of other families (not a held-out set): {dup}")


def cmd_score(a):
    sys.path.insert(0, str(ROOT))
    from bench import score
    out(score.score(a.ws))


def cmd_init(a):
    st = W.init(Path(a.scenario), a.ws)
    out({"workspace": st["workspace"], "scenario": st["scenario"], "rtl": st["rtl"], "parameters": st["parameters"],
         "intent": st["intent"], "sdc": st["sdc"], "timing": W.headline(st)})


def cmd_status(a):
    st = W.load(a.ws)
    out({"workspace": st["workspace"], "design_revision": st["current"]["seq"], "current_netlist": st["current"]["netlist"],
         "current_netlist_note": "the design in force; an ECO directory's own netlist.v can be a rejected attempt (the kept retry is under trimN/)",
         "design_in_force": routed.describe(st),
         "sdc": st["sdc"], "timing": W.headline(st),
         "eco": [{"id": e["id"], "accepted": e["accepted"]} for e in st["eco"]], "eco_budget": blame.budget(st["eco"], st.get("eco_interrupted", ())),
         "proofs": [{"id": p["id"], "kind": p["kind"], "verdict": p["verdict"]} for p in st["proofs"]],
         "repair_trials": [{k: t[k] for k in ("id", "design_revision", "closed", "still_failing", "worst_slack_ns", "post_run_id")} for t in st.get("trials", [])],
         "proposals": [{"id": p["id"], "status": p["status"]} for p in st["proposals"]],
         "findings": [{"id": f["id"], "class": f["class"], "disposition": f["disposition"], "title": f["title"], "clusters": f.get("clusters", []),
                       "cited_runs": f["evidence"]["runs"], "revision": ledger.revision(f)}
                      | ({"amended": f["amended"], "amended_fields": f["amended_fields"]} if f.get("amended") else {}) for f in st["findings"]],
         "gate_views": view.plan(st) | {"follows": "the findings as recorded now (amendments included)",
                                        "eco_gated_before_an_amendment": view.amended_since(st)},
         "constraint_bug_evidence": {k: v for k, v in cbpath.changes(st).items() if k in ("from_findings", "not_used")}
                                    | {"pending_proposals": [p["id"] for p in st["proposals"] if p["status"] == "pending_human_approval"],
                                       "rule": cbpath.RULE},
         "signoffs": st.get("signoffs", []), "guard_band_calibration": st.get("guard_calibration")})


def _clusters(st):
    rep = W.report_of(st)
    nl = netlist.read(ROOT / st["current"]["netlist"])
    return rep, nl, cluster.timing_clusters(rep, nl)


def _cluster(rep, cl, cid):
    c = next((c for c in cl if c["id"] == cid), None)
    if c is None:
        ids = [c["id"] for c in cl]
        raise W.WsError(f"no cluster {cid} in run {rep['run_id']}; " + (f"valid ids: {' '.join(ids)}" if ids else "this run has no violating clusters")
                        + " (ids belong to one run: list them with `sta-loop clusters`)")
    return c


def _nonneg(s):
    if int(s) < 0:
        raise argparse.ArgumentTypeError(f"must be 0 or more, got {s}")
    return int(s)


def _port_drive(st):
    text = (ROOT / st["sdc"]).read_text()
    return lambda port: sdc.port_drive(text, port)


def cmd_clusters(a):
    st = W.load(a.ws)
    rep, nl, cl = _clusters(st)
    out({"run_id": rep["run_id"], "clusters": [cluster.public(c) for c in cl[:a.top]], "clusters_total": len(cl),
         "hotspots": cluster.hotspots(rep, nl, 15),
         "hold_routing_margin": run_mod.headline(rep).get("hold_margin"),
         "note": "one cluster = violating endpoints of one register/port group in one clock relation. ids are valid for this run only. "
                 "Hold clusters (H..) also hold the endpoints that pass with less slack than the routing margin (required_slack_ns): "
                 "failing_endpoints / passing_below_routing_margin split them, and every slack is the one OpenSTA reports against zero."})


def cmd_path(a):
    from . import pathview
    st = W.load(a.ws)
    if (a.cluster is None) == (a.endpoint is None):
        raise W.WsError("give --cluster ID (a cluster of the run) or --endpoint PIN (any endpoint, failing or not), not both")
    rep = pathview.full_report(st, a.whatif)   # the current run, or a recorded run of this workspace (e.g. a what-if)
    nl = netlist.read(ROOT / rep["netlist"]["path"]) if a.whatif else netlist.read(ROOT / st["current"]["netlist"])
    view_ = ({"view": "the constraints of run " + rep["run_id"] + " (analysis only; nothing applied or proposed)"} | pathview.design_of(st, rep)) if a.whatif else {}
    if a.endpoint:
        res = pathview.endpoint_path(a.ws, st, rep, a.endpoint, a.check)
        p, extra = res.pop("path"), {"endpoint": a.endpoint, "check": a.check} | res
    else:
        cl = cluster.timing_clusters(rep, nl)
        c = _cluster(rep, cl, a.cluster)
        if a.index >= len(c["_paths"]):
            raise W.WsError(f"cluster {a.cluster} has {len(c['_paths'])} paths; --index must be 0..{len(c['_paths']) - 1} (0 = worst)")
        p, extra = c["_paths"][a.index], {"run_id": rep["run_id"], "cluster": a.cluster, "instances_on_every_path_of_cluster": c["_shared"]}
    for s in (p or {}).get("stages", []):
        s["fanout"] = nl.fanout(s["net"]) if s["net"] and s["load_pf"] is not None else None
    extra = {"run_id": extra.pop("run_id")} | view_ | extra
    inst = extra.pop("instances_on_every_path_of_cluster", None)
    out(extra | {"path": p} | ({"instances_on_every_path_of_cluster": inst} if inst is not None else {}))


def cmd_drv(a):
    st = W.load(a.ws)
    rep = W.report_of(st)
    # The guard-band view is the one gate 5 enforces; the plain estimate is kept beside it for reference.
    guard = cluster.has_guard(rep)
    d = cluster.drv_clusters(rep, netlist.read(ROOT / st["current"]["netlist"]), _port_drive(st), guard)
    d["nets"] = d["nets"][:a.top]
    est = {"violating_pins_in_plain_estimate": {k: v["violating_pins"] for k, v in rep["corners"]["ss"]["drv"].items() if k != "detail"}} if guard else {}
    out({"run_id": rep["run_id"]} | est | d)


def cmd_sdc(a):
    out(sdc.listing(W.load(a.ws)))


def cmd_whatif(a):
    flat = lambda v: [x for grp in v or [] for x in grp]
    lines, texts = flat(a.replace_line), flat(a.with_text)
    if len(lines) != len(texts):
        raise sdc.SdcError(f"--replace-line and --with-text go together, one text per line: got {len(lines)} line(s) and {len(texts)} text(s)")
    out(sdc.whatif(a.ws, W.load(a.ws), drop=flat(a.drop_line), replace=list(zip(lines, texts)), add=flat(a.add_line)))


def cmd_net(a):
    st = W.load(a.ws)
    nl = netlist.read(ROOT / st["current"]["netlist"])
    res, drive = [], _port_drive(st)
    for n in a.name:
        if n not in nl.driver and n not in nl.loads:
            bits = sorted(x for x in set(nl.driver) | set(nl.loads) if x.startswith(n + "["))
            res.append({"net": n, "error": "no such net in the current netlist"
                        + (f"; it is a bus, name one bit: {' '.join(bits[:4])}{' ..' if len(bits) > 4 else ''}" if bits else "")})
            continue
        d = nl.driver.get(n)
        row = {"net": n, "fanout": nl.fanout(n), "loads": [{"instance": i, "pin": p, "cell": nl.cell(i)} for i, p in nl.loads.get(n, [])][:a.loads],
               "output_ports": nl.out_ports(n)}
        if d is None or d[0] == "<port>":
            row["driver"] = {"port": d[1], "port_drive_constraints": drive(d[1])} if d else None
        else:
            pins = netlist.libinfo()[nl.cell(d[0])]["pins"]
            row["driver"] = {"instance": d[0], "pin": d[1], "cell": nl.cell(d[0]),
                             "input_nets": {p: {"net": x, "fanout": nl.fanout(x)} for p, x in nl.insts[d[0]][1].items()
                                            if pins.get(p, {}).get("dir") == "input"}}
        res.append(row)
    out({"netlist": st["current"]["netlist"], "design_revision": st["current"].get("seq"),
         "note": "structure only; no timing numbers. This is the design in force: accepted ECOs are in it, rejected patches and operations "
                 "a retry left out are not. fanout counts cell inputs; output_ports are loads too", "nets": res})


def _register(ws, st, kind, result):
    pid = f"V{len(st['proofs']) + 1:02d}"
    d = W.path(ws) / "proofs" / pid
    d.mkdir(parents=True, exist_ok=True)
    result["netlist_sha256"] = run_mod.sha256(ROOT / st["current"]["netlist"])
    (d / "result.json").write_text(json.dumps(result, indent=1))
    st["proofs"].append({"id": pid, "kind": kind, "verdict": result["verdict"], "result": rel(d / "result.json")})
    W.save(ws, st)
    return {"proof_id": pid} | result


def _brief(res, keys, n=20):
    """Long lists are printed cut to `n` items with their total; the proof file keeps them whole."""
    for k in keys:
        if len(res.get(k) or []) > n:
            res = res | {k: res[k][:n], f"{k}_total": len(res[k]), "truncated": f"lists cut to {n} items; full result in work/<ws>/proofs/{res['proof_id']}/result.json"}
    return res


def cmd_check_reset_sync(a):
    st = W.load(a.ws)
    nl = netlist.read(ROOT / st["current"]["netlist"])
    if a.port not in nl.ports:   # a typo is not evidence: no proof is recorded
        ins = sorted(p for p, d in nl.ports.items() if d == "input")
        bits = [p for p in ins if p.startswith(a.port + "[")]
        raise W.WsError(f"no port {a.port} in the current netlist; " + (f"it is a bus, name one bit: {' '.join(bits[:4])} .." if bits else
                        f"input ports: {' '.join(dict.fromkeys(p.split('[')[0] + ('[*]' if '[' in p else '') for p in ins))}"))
    out(_brief(_register(a.ws, st, "reset_synchronizer", evidence.reset_synchronizer(nl, a.port)), ("reasons", "through_buffers_or_inverters")))


def cmd_check_crossing(a):
    st = W.load(a.ws)
    rep, nl, cl = _clusters(st)
    c = _cluster(rep, cl, a.cluster)
    res = evidence.crossing_synchronizers(nl, [p["endpoint"] for p in c["_paths"]])
    out(_register(a.ws, st, "crossing_synchronizers", res | {"cluster": a.cluster, "run_id": rep["run_id"]}))


def cmd_prove_mcp(a):
    st = W.load(a.ws)
    pid = f"V{len(st['proofs']) + 1:02d}"
    res = formal.prove_multicycle([ROOT / f for f in st["rtl"]], st["parameters"], a.launch, a.capture, a.cycles,
                                  W.path(a.ws) / "proofs" / pid / "work", top=st.get("top", "soc_top"))
    out(_register(a.ws, st, "multicycle", res))


def cmd_propose(a):
    out(sdc.propose(a.ws, W.load(a.ws), a.kind, a.proof, a.reason))


def cmd_approve(a):
    out(sdc.approve(a.ws, W.load(a.ws), a.proposal, a.approved_by))


def cmd_eco(a):
    ops = json.loads(Path(a.ops).read_text())
    out(eco.apply(a.ws, W.load(a.ws), ops, a.reason, auto_trim=not a.no_trim, routed=a.routed))


def cmd_variants(a):
    lib = netlist.libinfo()
    if a.cell not in lib:
        raise W.WsError(f"no library cell {a.cell}")
    sig = netlist.function_signature(a.cell)
    out({"cell": a.cell, "is_buffer": netlist.is_buffer(a.cell),
         "functionally_identical": sorted(({"cell": c, "area_um2": v["area"]} for c, v in lib.items() if netlist.usable(c) and netlist.function_signature(c) == sig),
                                          key=lambda r: r["area_um2"]),
         "buffers": sorted(c for c in lib if netlist.is_buffer(c) and "__buf_" in c) if a.buffers else None})


def cmd_signoff(a):
    """Detailed-route the design in force, extract parasitics, re-time it under the constraints in force and with
    pending proposals, list the extracted design-rule violators and calibrate the guard band per net (signoff.py)."""
    from . import signoff
    out(signoff.public(signoff.run(a.ws, W.load(a.ws), a.threads, a.from_existing), a.top))


def cmd_repair_trial(a):
    """What OpenROAD's timing repair can close on the named setup endpoints, on a copy of the design in force (trial.py)."""
    from . import trial
    out(trial.run(a.ws, W.load(a.ws), a.cluster, a.endpoint, a.whatif))


def cmd_finding(a):
    f = json.loads(Path(a.json).read_text())
    if not isinstance(f, dict):
        raise ledger.LedgerError("the finding file is one JSON object (see the skill for its fields)")
    if a.amend:
        out(ledger.amend(a.ws, W.load(a.ws), a.amend, f, a.reason))
    else:
        if a.reason:
            raise ledger.LedgerError("--reason goes with --amend; a new finding states its reasons in `explanation`")
        out(ledger.add(a.ws, W.load(a.ws), f))


def cmd_report(a):
    out(ledger.report(a.ws, W.load(a.ws)))


def cmd_trace(a):
    from . import trace
    out(trace.build(a.ws, W.load(a.ws)))


def main(argv=None):
    ap = argparse.ArgumentParser(prog="sta-loop")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add(name, fn, help_, ws=True):
        p = sub.add_parser(name, help=help_)
        if ws:
            p.add_argument("--ws", required=True, help="workspace name or path (work/<name>)")
        p.set_defaults(fn=fn)
        return p

    s = add("synth", cmd_synth, "synthesize soc_top with Yosys", ws=False)
    s.add_argument("--trim-mode", type=int, nargs="+", default=[0, 1])
    s.add_argument("--force", action="store_true")
    r = add("run", cmd_run, "run OpenSTA (ss setup, ff hold) and print parsed timing JSON", ws=False)
    r.add_argument("--netlist", required=True)
    r.add_argument("--sdc", required=True)
    r.add_argument("--spef", help="parasitics from place and route; omit for pre-layout timing")
    r.add_argument("--top-paths", type=int, default=10)
    r.add_argument("--label", default="run")
    r.add_argument("--full", action="store_true", help="print the full report, not just the headline")
    b = add("bench", cmd_bench, "generate seeded scenarios and their baselines", ws=False)
    b.add_argument("--scenarios", type=int, default=8)
    b.add_argument("--seed", type=int, default=1)
    b.add_argument("--design", choices=["picorv32", "aes", "chanfilt"], default="picorv32")
    b.add_argument("--prefix", help="scenario name prefix (default s for picorv32, a for aes, c for chanfilt); one family per prefix")
    b.add_argument("--new-only", action="store_true", help="held-out set: skip fault sets other families of the design use, and fail if a "
                   "scenario is an exact copy of another family's")
    b.add_argument("--hardened", action="store_true", help="weak cells of the seeded type also off the critical paths in every scenario, and "
                   "the fault-free scenario at a drawn position")
    b.add_argument("--util", type=int, help="core utilization of the placement in percent (default 40): another value gives a new layout")
    add("score", cmd_score, "grade a finished workspace against the answer key (not for the agent under test)")

    i = add("init", cmd_init, "create a workspace for a scenario and run baseline STA", ws=False)
    i.add_argument("--scenario", required=True)
    i.add_argument("--ws")
    add("status", cmd_status, "current timing and what has been done")
    c = add("clusters", cmd_clusters, "violating paths grouped into clusters, plus hotspot cells")
    c.add_argument("--top", type=_nonneg, default=40)
    p = add("path", cmd_path, "stage-by-stage detail of a path in a cluster")
    p.description = ("Stage-by-stage path. Without --whatif: of the current run. With --whatif RUN: under the constraints of that recorded "
                     "run, which shows a path that an exception in force hides (make the run with `whatif --drop-line/--replace-line/--add-line` "
                     "first; cluster ids are the ones that run printed). Analysis only.")
    p.add_argument("--cluster", help="cluster id of the run (S01.., H01..)")
    p.add_argument("--index", type=_nonneg, default=0, help="0 = worst path of the cluster")
    p.add_argument("--endpoint", metavar="PIN", help="instead of --cluster: the worst path to this endpoint (some_reg/D or an output port), "
                   "also when it meets timing; costs one OpenSTA query, with a run id of its own, unless the endpoint fails in the run")
    p.add_argument("--check", choices=["setup", "hold"], default="setup", help="with --endpoint: setup (slow corner) or hold (fast corner)")
    p.add_argument("--whatif", metavar="RUN", help="run id of a recorded run of this workspace, normally a `whatif` run: report the path "
                   "under that run's constraints and design")
    d = add("drv", cmd_drv, "max-slew / max-capacitance violations grouped by net")
    d.add_argument("--top", type=_nonneg, default=30, help="number of nets to list (use a large number for all)")
    add("sdc", cmd_sdc, "list the constraints in force, marking protected ones and exceptions")
    w = add("whatif", cmd_whatif, "timing with constraints dropped / replaced / added (analysis only)")
    w.description = ("Timing under changed constraints, for analysis only; nothing is applied or proposed. Line numbers are those of "
                     "`sta-loop sdc`. Every option takes one or more values and may be given more than once; all of them combine into ONE run.")
    w.formatter_class = argparse.RawDescriptionHelpFormatter
    w.epilog = """examples (quote every constraint text as ONE shell word):
  whatif --ws W --drop-line 28 29                      same as  --drop-line 28 --drop-line 29
  whatif --ws W --replace-line 8 --with-text 'set_clock_uncertainty -setup 0.25 [get_clocks clk]'
  whatif --ws W --replace-line 8 9 --with-text '<new line 8>' '<new line 9>'
  whatif --ws W --add-line '<constraint 1>' '<constraint 2>'     same as  --add-line '<constraint 1>' --add-line '<constraint 2>'
  whatif --ws W --drop-line 28 --replace-line 8 --with-text '<new line 8>' --add-line '<constraint>'     all in one run"""
    w.add_argument("--drop-line", type=int, nargs="+", action="append", metavar="N",
                   help="remove these timing exceptions (set_false_path / set_multicycle_path / set_max_delay / set_min_delay lines only)")
    w.add_argument("--replace-line", type=int, nargs="+", action="append", metavar="N",
                   help="replace constraint lines of any kind, protected included; the k-th line gets the k-th --with-text")
    w.add_argument("--with-text", nargs="+", action="append", metavar="'TEXT'",
                   help="replacement text, one quoted value per --replace-line; it must be the same command with new arguments")
    w.add_argument("--add-line", nargs="+", action="append", metavar="'TEXT'",
                   help="add constraint lines, each value one whole quoted command")
    n = add("net", cmd_net, "driver, driver input nets and loads of nets in the current netlist (structure only)")
    n.add_argument("--name", nargs="+", required=True)
    n.add_argument("--loads", type=_nonneg, default=20, help="number of loads to list per net")
    x = add("check-reset-sync", cmd_check_reset_sync, "structural check: does this port only feed a reset synchronizer?")
    x.add_argument("--port", required=True)
    x = add("check-crossing", cmd_check_crossing, "structural check: are the endpoints of a cross-clock cluster two-flop synchronizers?")
    x.add_argument("--cluster", required=True)
    m = add("prove-mcp", cmd_prove_mcp, "formal check of a multicycle claim on the RTL")
    m.add_argument("--launch", nargs="+", required=True, help="RTL register names, e.g. u_blk.reg_a")
    m.add_argument("--capture", nargs="+", required=True)
    m.add_argument("--cycles", type=int, required=True, help="N of set_multicycle_path N -setup")
    q = add("propose-sdc", cmd_propose, "write a proof-backed constraint proposal (never applied by the loop)")
    q.add_argument("--kind", required=True, choices=["multicycle", "reset_false_path"])
    q.add_argument("--proof", required=True)
    q.add_argument("--reason", required=True)
    h = add("approve", cmd_approve, "HUMAN ONLY: apply an approved proposal")
    h.add_argument("--proposal", required=True)
    h.add_argument("--approved-by", required=True)
    e = add("eco", cmd_eco, "apply a resize / buffer patch; kept only if every gate passes")
    e.add_argument("--ops", required=True, help="JSON file: list of {op: resize, instance, cell} / {op: buffer_net, net, cell, max_fanout} / "
                   "{op: repeater, net, cell, position} / {op: hold_delay, pin, cell, count}")
    e.add_argument("--reason", required=True)
    e.add_argument("--no-trim", action="store_true", help="do not retry with the operations linked to a failed gate left out")
    e.add_argument("--routed", action="store_true", help="routed ECO: make the patch in the detailed route of the latest signoff (which must be "
                   "of the design in force) and keep that route; gated on extracted parasitics. Once one is accepted, every later ECO is routed")
    v = add("variants", cmd_variants, "drive-strength variants of a library cell (valid resize targets)", ws=False)
    v.add_argument("--cell", required=True)
    v.add_argument("--buffers", action="store_true", help="also list plain buffer cells")
    t = add("repair-trial", cmd_repair_trial, "run OpenROAD's timing repair on named setup endpoints, on a copy of the design in force, and show "
            "which it closes (analysis only; needed before needs_rtl_change)")
    t.add_argument("--cluster", nargs="+", default=[], metavar="ID", help="setup clusters (S01 ..) of the current run, or of the --whatif run")
    t.add_argument("--endpoint", nargs="+", default=[], metavar="PIN", help="endpoints by name, e.g. some_reg/D")
    t.add_argument("--whatif", metavar="RUN", help="run id of a `whatif` run on the design in force: use its constraints (for paths an exception in force hides)")
    f = add("finding", cmd_finding, "record a classified finding with cited evidence")
    f.add_argument("--json", required=True, help="JSON file with class, disposition, title, subject, clusters, explanation, evidence; "
                   "with --amend: only the fields to change")
    f.add_argument("--amend", metavar="Fnn", help="amend this recorded finding instead of adding one: the fields in --json replace the recorded "
                   "ones (inside evidence, each list given replaces that list); every check of a new finding is run again; history is kept")
    f.add_argument("--reason", help="with --amend: what is corrected and why")
    g = add("signoff", cmd_signoff, "detailed route + extracted parasitics of the design in force, re-timed (10 to 30 minutes); lists the "
            "extracted design-rule violators and makes `drv` and the design-rule gate show them. Of a routed design in force (after a "
            "routed ECO): extraction of the kept route again, no re-route (a few minutes)")
    g.add_argument("--threads", type=int, default=8)
    g.add_argument("--top", type=_nonneg, default=30, help="number of violating nets to print (the record file keeps all)")
    g.add_argument("--from-existing", action="store_true", help="do not route: take the signoff an older version of the tool left in the "
                   "workspace (it must be of the design in force) as signoff S01")
    add("report", cmd_report, "final report: timing at start and now, findings, proposals, ECOs")
    add("trace", cmd_trace, "write work/<ws>/trace.html: the steps, proofs, gate verdicts and findings in order")

    a = ap.parse_args(argv)
    try:
        # One command at a time per workspace (ws.lock); `score` only reads a finished workspace.
        with (W.lock(a.ws, a.cmd) if getattr(a, "ws", None) and a.cmd not in ("score", "init") else contextlib.nullcontext()):
            a.fn(a)
    except (W.WsError, eco.EcoError, sdc.SdcError, ledger.LedgerError, formal.FormalError, OpenSTAError, run_mod.ParseError) as e:
        out({"error": type(e).__name__, "message": str(e)})
        sys.exit(2)
    except BrokenPipeError:   # output piped into `head`: not an error
        sys.stderr.close()
        sys.exit(0)
    except (OSError, json.JSONDecodeError, subprocess.TimeoutExpired) as e:   # missing or malformed --ops / --json file; stalled Docker
        out({"error": type(e).__name__, "message": str(e)})
        sys.exit(2)


if __name__ == "__main__":
    main()
