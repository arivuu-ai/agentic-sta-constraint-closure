import argparse
import json
import sys
from pathlib import Path

from . import cluster, eco, evidence, formal, ledger, netlist, run as run_mod, sdc, synth as synth_mod, ws as W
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
    if a.design == "aes":
        from bench import seed_aes
        seed_aes.main_generate(a.scenarios, a.seed, a.prefix or "a")
    else:
        from bench import seed
        seed.main_generate(a.scenarios, a.seed, a.prefix or "s")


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
    out({"workspace": st["workspace"], "design_revision": st["current"]["seq"], "sdc": st["sdc"], "timing": W.headline(st),
         "eco": [{"id": e["id"], "accepted": e["accepted"]} for e in st["eco"]],
         "proofs": [{"id": p["id"], "kind": p["kind"], "verdict": p["verdict"]} for p in st["proofs"]],
         "proposals": [{"id": p["id"], "status": p["status"]} for p in st["proposals"]],
         "findings": [{"id": f["id"], "class": f["class"], "title": f["title"]} for f in st["findings"]]})


def _clusters(st):
    rep = W.report_of(st)
    nl = netlist.read(ROOT / st["current"]["netlist"])
    return rep, nl, cluster.timing_clusters(rep, nl)


def cmd_clusters(a):
    st = W.load(a.ws)
    rep, nl, cl = _clusters(st)
    out({"run_id": rep["run_id"], "clusters": [cluster.public(c) for c in cl[:a.top]], "clusters_total": len(cl),
         "hotspots": cluster.hotspots(rep, nl, 15),
         "note": "one cluster = violating endpoints of one register/port group in one clock relation. ids are valid for this run only."})


def cmd_path(a):
    st = W.load(a.ws)
    rep, nl, cl = _clusters(st)
    c = next((c for c in cl if c["id"] == a.cluster), None)
    if c is None:
        raise W.WsError(f"no cluster {a.cluster} in run {rep['run_id']}")
    p = c["_paths"][a.index]
    for s in p["stages"]:
        s["fanout"] = nl.fanout(s["net"]) if s["net"] and s["load_pf"] is not None else None
    out({"run_id": rep["run_id"], "cluster": a.cluster, "path": p, "instances_on_every_path_of_cluster": c["_shared"]})


def cmd_drv(a):
    st = W.load(a.ws)
    rep = W.report_of(st)
    # The guard-band view is the one gate 5 enforces; the plain estimate is kept beside it for reference.
    guard = cluster.has_guard(rep)
    d = cluster.drv_clusters(rep, netlist.read(ROOT / st["current"]["netlist"]), guard)
    d["nets"] = d["nets"][:a.top]
    est = {"violating_pins_in_plain_estimate": {k: v["violating_pins"] for k, v in rep["corners"]["ss"]["drv"].items() if k != "detail"}} if guard else {}
    out({"run_id": rep["run_id"]} | est | d)


def cmd_sdc(a):
    out(sdc.listing(W.load(a.ws)))


def cmd_whatif(a):
    if (a.replace_line is None) != (a.with_text is None):
        raise sdc.SdcError("--replace-line and --with-text go together")
    out(sdc.whatif(a.ws, W.load(a.ws), drop=a.drop_line or [],
                   replace=None if a.replace_line is None else (a.replace_line, a.with_text), add=a.add_line or []))


def cmd_net(a):
    st = W.load(a.ws)
    nl = netlist.read(ROOT / st["current"]["netlist"])
    res = []
    for n in a.name:
        if n not in nl.driver and n not in nl.loads:
            res.append({"net": n, "error": "no such net in the current netlist"})
            continue
        d = nl.driver.get(n)
        row = {"net": n, "fanout": nl.fanout(n), "loads": [{"instance": i, "pin": p, "cell": nl.cell(i)} for i, p in nl.loads.get(n, [])][:a.loads]}
        if d is None or d[0] == "<port>":
            row["driver"] = {"port": d[1]} if d else None
        else:
            pins = netlist.libinfo()[nl.cell(d[0])]["pins"]
            row["driver"] = {"instance": d[0], "pin": d[1], "cell": nl.cell(d[0]),
                             "input_nets": {p: {"net": x, "fanout": nl.fanout(x)} for p, x in nl.insts[d[0]][1].items()
                                            if pins.get(p, {}).get("dir") == "input"}}
        res.append(row)
    out({"netlist": st["current"]["netlist"], "note": "structure only; no timing numbers", "nets": res})


def _register(ws, st, kind, result):
    pid = f"V{len(st['proofs']) + 1:02d}"
    d = W.path(ws) / "proofs" / pid
    d.mkdir(parents=True, exist_ok=True)
    result["netlist_sha256"] = run_mod.sha256(ROOT / st["current"]["netlist"])
    (d / "result.json").write_text(json.dumps(result, indent=1))
    st["proofs"].append({"id": pid, "kind": kind, "verdict": result["verdict"], "result": rel(d / "result.json")})
    W.save(ws, st)
    return {"proof_id": pid} | result


def cmd_check_reset_sync(a):
    st = W.load(a.ws)
    out(_register(a.ws, st, "reset_synchronizer", evidence.reset_synchronizer(netlist.read(ROOT / st["current"]["netlist"]), a.port)))


def cmd_check_crossing(a):
    st = W.load(a.ws)
    rep, nl, cl = _clusters(st)
    c = next((c for c in cl if c["id"] == a.cluster), None)
    if c is None:
        raise W.WsError(f"no cluster {a.cluster} in run {rep['run_id']}")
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
    out(eco.apply(a.ws, W.load(a.ws), ops, a.reason, auto_trim=not a.no_trim))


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
    """Benchmark-side check, not part of the triage loop: detailed-route the current design, extract
    parasitics from the routed wires, and re-time it under the constraints in force and with pending proposals."""
    from . import phys
    st = W.load(a.ws)
    cur, o = st["current"], W.path(a.ws) / "signoff"
    ph = phys.signoff(ROOT / cur["db"], ROOT / st["sdc"], o, a.threads)
    text = (ROOT / st["sdc"]).read_text().rstrip("\n") + "\n"
    pend = [p for p in st["proposals"] if p["status"] == "pending_human_approval"]
    (o / "with_proposals.sdc").write_text(text + "".join("\n".join(p["lines"]) + "\n" for p in pend))
    res = {"workspace": st["workspace"], "netlist_unchanged": netlist.read(ROOT / cur["netlist"]).canonical() == netlist.read(ROOT / ph["netlist"]).canonical(),
           "route_drc_violations": ph["route_drc_violations"], "parasitics": "extracted from detailed route (OpenRCX)",
           "estimate_run_id": cur["run_id"], "estimate": run_mod.headline(W.report_of(st))}
    for name, f in (("constraints_in_force", ROOT / st["sdc"]), ("with_pending_proposals", o / "with_proposals.sdc")):
        rep = run_mod.run(ROOT / ph["netlist"], f, spef=ROOT / ph["spef"], out_root=o / "runs", label=f"signoff-{name}", top_paths=3,
                          top=st.get("top", "soc_top"))
        res[name] = run_mod.headline(rep)
    (o / "signoff.json").write_text(json.dumps(res, indent=1))
    out(res)


def cmd_finding(a):
    out(ledger.add(a.ws, W.load(a.ws), json.loads(Path(a.json).read_text())))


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
    b.add_argument("--design", choices=["picorv32", "aes"], default="picorv32")
    b.add_argument("--prefix", help="scenario name prefix (default s for picorv32, a for aes); one family per prefix")
    add("score", cmd_score, "grade a finished workspace against the answer key (not for the agent under test)")

    i = add("init", cmd_init, "create a workspace for a scenario and run baseline STA", ws=False)
    i.add_argument("--scenario", required=True)
    i.add_argument("--ws")
    add("status", cmd_status, "current timing and what has been done")
    c = add("clusters", cmd_clusters, "violating paths grouped into clusters, plus hotspot cells")
    c.add_argument("--top", type=int, default=40)
    p = add("path", cmd_path, "stage-by-stage detail of a path in a cluster")
    p.add_argument("--cluster", required=True)
    p.add_argument("--index", type=int, default=0, help="0 = worst path of the cluster")
    d = add("drv", cmd_drv, "max-slew / max-capacitance violations grouped by net")
    d.add_argument("--top", type=int, default=30, help="number of nets to list (use a large number for all)")
    add("sdc", cmd_sdc, "list the constraints in force, marking protected ones and exceptions")
    w = add("whatif", cmd_whatif, "timing with existing timing exceptions removed (analysis only)")
    w.add_argument("--drop-line", type=int, nargs="+", help="remove these timing exceptions")
    w.add_argument("--replace-line", type=int, help="replace one constraint line (any kind) with --with-text")
    w.add_argument("--with-text")
    w.add_argument("--add-line", action="append", help="add one constraint line (repeatable); the options can be combined")
    n = add("net", cmd_net, "driver, driver input nets and loads of nets in the current netlist (structure only)")
    n.add_argument("--name", nargs="+", required=True)
    n.add_argument("--loads", type=int, default=20, help="number of loads to list per net")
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
    e.add_argument("--ops", required=True, help="JSON file: list of {op: resize, instance, cell} / {op: buffer_net, net, cell, max_fanout} / {op: hold_delay, pin, cell, count}")
    e.add_argument("--reason", required=True)
    e.add_argument("--no-trim", action="store_true", help="do not retry with offending resize ops dropped")
    v = add("variants", cmd_variants, "drive-strength variants of a library cell (valid resize targets)", ws=False)
    v.add_argument("--cell", required=True)
    v.add_argument("--buffers", action="store_true", help="also list plain buffer cells")
    f = add("finding", cmd_finding, "record a classified finding with cited evidence")
    f.add_argument("--json", required=True, help="JSON file with class, disposition, title, subject, clusters, explanation, evidence")
    g = add("signoff", cmd_signoff, "BENCHMARK SIDE: detailed route + extracted parasitics of the current design, re-timed (minutes)")
    g.add_argument("--threads", type=int, default=8)
    add("report", cmd_report, "final report: timing at start and now, findings, proposals, ECOs")
    add("trace", cmd_trace, "write work/<ws>/trace.html: the steps, proofs, gate verdicts and findings in order")

    a = ap.parse_args(argv)
    try:
        a.fn(a)
    except (W.WsError, eco.EcoError, sdc.SdcError, ledger.LedgerError, formal.FormalError, OpenSTAError, run_mod.ParseError) as e:
        out({"error": type(e).__name__, "message": str(e)})
        sys.exit(2)
    except BrokenPipeError:   # output piped into `head`: not an error
        sys.stderr.close()
        sys.exit(0)


if __name__ == "__main__":
    main()
