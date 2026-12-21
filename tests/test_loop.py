"""Loop tools: structure reader, clustering keys, constraint listing, formal proof, ECO gate, proposals, ledger."""
import json
import shutil

import pytest

from sta_loop import cluster, eco, evidence, formal, ledger, netlist as N, sdc, ws as W
from sta_loop.paths import BUILD, ROOT

S03 = ROOT / "bench" / "scenarios" / "s03"
RTL = [ROOT / "designs/picorv32/rtl/picorv32.v", ROOT / "designs/picorv32/rtl/soc_top.v"]
needs_bench = pytest.mark.skipif(not S03.exists(), reason="run `sta-loop bench` first")

BASE = """module t (a, b, y);
 input a; input b; output y;
 wire n1;
 sky130_fd_sc_hd__nand2_1 g1 (.A(a), .B(b), .Y(n1));
 sky130_fd_sc_hd__inv_1 g2 (.A(n1), .Y(y));
endmodule
"""


def _nl(tmp_path, text):
    f = tmp_path / "n.v"
    f.write_text(text)
    return N.read(f)


def test_buffer_and_resize_keep_the_canonical_view(tmp_path):
    base = _nl(tmp_path, BASE).canonical()
    buffered = BASE.replace(".A(n1), .Y(y)", ".A(n2), .Y(y)").replace(
        "endmodule", " wire n2;\n sky130_fd_sc_hd__buf_4 b1 (.A(n1), .X(n2));\nendmodule")
    assert _nl(tmp_path, buffered).canonical() == base
    assert _nl(tmp_path, BASE.replace("nand2_1", "nand2_4")).canonical() == base


def test_function_or_wiring_change_is_detected(tmp_path):
    base = _nl(tmp_path, BASE).canonical()
    assert _nl(tmp_path, BASE.replace("nand2_1", "nor2_1")).canonical() != base
    assert _nl(tmp_path, BASE.replace(".A(a), .B(b)", ".A(b), .B(b)")).canonical() != base
    inverted = BASE.replace(".A(n1), .Y(y)", ".A(n2), .Y(y)").replace(
        "endmodule", " wire n2;\n sky130_fd_sc_hd__inv_2 b1 (.A(n1), .Y(n2));\nendmodule")
    assert _nl(tmp_path, inverted).canonical() != base


def test_stem_and_sdc_kinds():
    assert cluster.stem("u_cpu.pcpi_rs1[31]_reg/D") == "u_cpu.pcpi_rs1"
    assert cluster.stem("u_cpu.cpuregs[7][10]_reg/DE") == "u_cpu.cpuregs"
    assert cluster.stem("mem_rdata[3]") == "mem_rdata"
    kinds = {e["command"]: e["kind"] for e in sdc.entries(
        "set P 5\ncreate_clock -period $P [get_ports clk]\n# c\nset_false_path -from \\\n  [get_ports r]\nset_clock_uncertainty 0.1 [get_clocks clk]\n")}
    assert kinds == {"set": "variable", "create_clock": "protected", "set_false_path": "exception", "set_clock_uncertainty": "protected"}


def test_multicycle_proof_passes_gated_path_and_refutes_ungated_path():
    work = BUILD / "test_formal"
    cal = formal.prove_multicycle(RTL, {"TRIM_MODE": 1}, ["u_cfg.cal_a", "u_cfg.cal_b", "u_cfg.cal_result"], ["u_cfg.cal_result"], 4, work / "cal")
    assert cal["verdict"] == "PROVEN" and cal["checks"]["sanity_enable_can_fire"] and cal["checks"]["sanity_launch_can_change"]
    trim = formal.prove_multicycle(RTL, {"TRIM_MODE": 1}, ["u_cfg.trim_a", "u_cfg.trim_b"], ["u_cfg.trim_result"], 4, work / "trim")
    assert trim["verdict"] == "REFUTED"
    too_many = formal.prove_multicycle(RTL, {"TRIM_MODE": 1}, ["u_cfg.cal_a", "u_cfg.cal_b", "u_cfg.cal_result"], ["u_cfg.cal_result"], 5, work / "cal5")
    assert too_many["verdict"] == "REFUTED"


@pytest.fixture(scope="module")
def ws03():
    shutil.rmtree(W.WORK / "pytest-s03", ignore_errors=True)
    W.init(S03, "pytest-s03")
    return "pytest-s03"


@needs_bench
@pytest.mark.tools
def test_reset_synchronizer_is_recognised_and_data_port_is_not(ws03):
    nl = N.read(ROOT / W.load(ws03)["current"]["netlist"])
    assert evidence.reset_synchronizer(nl, "rst_n_async")["verdict"] == "CONFIRMED"
    assert evidence.reset_synchronizer(nl, "mem_ready")["verdict"] == "NOT_CONFIRMED"


@needs_bench
@pytest.mark.tools
def test_eco_refuses_function_changes_and_clock_edits(ws03):
    st = W.load(ws03)
    nl = N.read(ROOT / st["current"]["netlist"])
    inst = next(i for i, (c, _) in nl.insts.items() if c == "sky130_fd_sc_hd__nor2_1")
    with pytest.raises(eco.EcoError):
        eco.validate(st, nl, [{"op": "resize", "instance": inst, "cell": "sky130_fd_sc_hd__nand2_4"}])
    with pytest.raises(eco.EcoError):
        eco.validate(st, nl, [{"op": "buffer_net", "net": "clknet_0_clk"}])
    with pytest.raises(eco.EcoError):
        eco.validate(st, nl, [{"op": "delete", "instance": inst}])


@needs_bench
@pytest.mark.tools
def test_gate_accepts_a_buffer_tree_and_state_advances(ws03):
    st = W.load(ws03)
    rec = eco.apply(ws03, st, [{"op": "buffer_net", "net": "rst_n", "cell": "sky130_fd_sc_hd__buf_4", "max_fanout": 10}], "test")
    g = rec["gates"]
    assert rec["accepted"], g
    assert g["function_preserved"]["pass"] and g["setup_not_worse"]["tns_ns"][1] > g["setup_not_worse"]["tns_ns"][0]
    assert W.load(ws03)["current"]["seq"] == 1


@needs_bench
@pytest.mark.tools
def test_gate_rejects_a_patch_that_makes_timing_worse_and_state_is_unchanged(ws03):
    st = W.load(ws03)
    before = dict(st["current"])
    nl = N.read(ROOT / st["current"]["netlist"])
    # downsizing strong cells on the worst path can only hurt
    rep = W.report_of(st)
    worst = rep["corners"]["ss"]["violators"]["setup"][0]
    ops = []
    for s in worst["stages"]:
        if s["cell"] and s["cell"].endswith("maj3_2") and s["load_pf"] is not None:
            ops.append({"op": "resize", "instance": s["pin"].split("/")[0], "cell": "sky130_fd_sc_hd__maj3_1"})
    assert ops
    rec = eco.apply(ws03, st, ops, "test: should be rejected")
    assert not rec["accepted"] and not rec["gates"]["setup_not_worse"]["pass"]
    assert W.load(ws03)["current"] == before


@needs_bench
@pytest.mark.tools
def test_proposals_need_a_passing_proof_and_findings_need_real_evidence(ws03):
    st = W.load(ws03)
    res = formal.prove_multicycle(RTL, st["parameters"], ["u_cfg.trim_a", "u_cfg.trim_b"], ["u_cfg.trim_result"], 4, W.path(ws03) / "proofs" / "t" / "work")
    (W.path(ws03) / "proofs" / "t" / "result.json").write_text(json.dumps(res))
    st["proofs"].append({"id": "V99", "kind": "multicycle", "verdict": res["verdict"], "result": str((W.path(ws03) / "proofs" / "t" / "result.json").relative_to(ROOT))})
    W.save(ws03, st)
    with pytest.raises(sdc.SdcError):
        sdc.propose(ws03, st, "multicycle", "V99", "should be refused")
    with pytest.raises(sdc.SdcError):
        sdc.propose(ws03, st, "clock_groups", "V99", "protected")
    assert not W.load(ws03)["proposals"]
    f = {"class": "constraint_bug", "disposition": "proposed_sdc", "title": "t", "subject": "s", "explanation": "e", "evidence": {"runs": [st["current"]["run_id"]]}}
    with pytest.raises(ledger.LedgerError):
        ledger.add(ws03, st, f)                       # no proposal cited
    with pytest.raises(ledger.LedgerError):
        ledger.add(ws03, st, f | {"class": "real_violation", "disposition": "eco_fixed", "evidence": {"runs": ["made-up-run"]}})


S06 = ROOT / "bench" / "scenarios" / "s06"


@pytest.mark.tools
@pytest.mark.skipif(not S06.exists(), reason="run `sta-loop bench` first")
def test_gate_is_measured_with_pending_proven_proposals_and_never_applies_them():
    shutil.rmtree(W.WORK / "pytest-s06", ignore_errors=True)
    st = W.init(S06, "pytest-s06")
    res = formal.prove_multicycle(RTL, st["parameters"], ["u_cfg.cal_a", "u_cfg.cal_b", "u_cfg.cal_result"], ["u_cfg.cal_result"], 4,
                                  W.path("pytest-s06") / "proofs" / "V01" / "work")
    f = W.path("pytest-s06") / "proofs" / "V01" / "result.json"
    f.write_text(json.dumps(res))
    st["proofs"].append({"id": "V01", "kind": "multicycle", "verdict": res["verdict"], "result": str(f.relative_to(ROOT))})
    W.save("pytest-s06", st)
    sdc.propose("pytest-s06", st, "multicycle", "V01", "test")
    st = W.load("pytest-s06")
    in_force = st["sdc"]
    rec = eco.apply("pytest-s06", st, [{"op": "buffer_net", "net": "rst_n", "cell": "sky130_fd_sc_hd__buf_4", "max_fanout": 10}], "test")
    assert rec["gate_measured_under"]["pending_proposals_included"] == ["P01"]
    assert rec["accepted"], rec["gates"]
    st = W.load("pytest-s06")
    assert st["sdc"] == in_force and st["proposals"][0]["status"] == "pending_human_approval"
    # the workspace's current run is still under the constraints in force: the unproposed-away path is still failing there
    assert W.headline(st)["setup"]["failing_endpoints"] > rec["gates"]["setup_not_worse"]["failing_endpoints"][1]
    # what-if on a protected line is analysis only
    line = next(e["line"] for e in sdc.entries((ROOT / in_force).read_text()) if e["text"].startswith("set_clock_uncertainty -setup 1.5"))
    w = sdc.whatif_replace("pytest-s06", st, line, "set_clock_uncertainty -setup 0.25 [get_clocks clk]")
    assert w["headline"]["setup"]["failing_endpoints"] < W.headline(st)["setup"]["failing_endpoints"]
    assert W.load("pytest-s06")["sdc"] == in_force
    with pytest.raises(sdc.SdcError):
        sdc.whatif_replace("pytest-s06", st, line, "set_false_path -from [get_ports clk]")


@pytest.mark.tools
@pytest.mark.skipif(not S06.exists(), reason="run `sta-loop bench` first")
def test_findings_change_the_gate_view_but_never_the_constraints_in_force():
    ws = "pytest-s06-view"
    shutil.rmtree(W.WORK / ws, ignore_errors=True)
    st = W.init(S06, ws)
    in_force, before = st["sdc"], (ROOT / st["sdc"]).read_text()
    ents = sdc.entries(before)
    line = next(e["line"] for e in ents if e["text"].startswith("set_clock_uncertainty -setup 1.5"))
    w = sdc.whatif_replace(ws, st, line, "set_clock_uncertainty -setup 0.25 [get_clocks clk]")
    d = sdc.whatif(ws, st, drop=[e["line"] for e in ents if e["command"] == "set_multicycle_path"])
    res = formal.prove_multicycle(RTL, st["parameters"], ["u_cfg.cal_a", "u_cfg.cal_b", "u_cfg.cal_result"], ["u_cfg.cal_result"], 4,
                                  W.path(ws) / "proofs" / "V02" / "work")
    f = W.path(ws) / "proofs" / "V02" / "result.json"
    f.write_text(json.dumps(res))
    st["proofs"] += [{"id": "V01", "kind": "multicycle", "verdict": "REFUTED", "result": "none"},
                     {"id": "V02", "kind": "multicycle", "verdict": res["verdict"], "result": str(f.relative_to(ROOT))}]
    W.save(ws, st)
    sdc.propose(ws, st, "multicycle", "V02", "test")           # as in the test above: the proven path must not block the patch
    base = {"title": "t", "subject": "s", "explanation": "e"}
    ledger.add(ws, st, base | {"class": "constraint_bug_protected", "disposition": "reported_protected", "evidence": {"runs": [w["run_id"]]}})
    ledger.add(ws, st, base | {"class": "unjustified_exception", "disposition": "reported", "evidence": {"runs": [d["run_id"]], "proofs": ["V01"]}})
    rec = eco.apply(ws, W.load(ws), [{"op": "buffer_net", "net": "rst_n", "cell": "sky130_fd_sc_hd__buf_4", "max_fanout": 10}], "test")
    gv, gs = rec["gate_views"], rec["gates"]["setup_not_worse"]
    assert rec["accepted"], rec["gates"]
    assert gv["set_aside"]["conditional_on_findings"] == ["F01"] and gv["set_aside"]["setup_endpoints"] == gs["set_aside"]["endpoints"] > 0
    assert len(gv["suspect_exception_lines"]) == 2 and gv["flagged_view"]["pre_run_id"] != gv["flagged_view"]["post_run_id"]
    # endpoints the line does not account for are still failing in the base view and were compared there
    # the endpoints hidden by the suspect exception are gated in the second view; none of them is set aside
    assert gs["failing_endpoints"] == [0, 0] and gs["in_flagged_view"]["failing_endpoints"][0] > 0
    assert gs["set_aside"]["still_failing_in_base_view"][0] == gs["set_aside"]["endpoints"]
    st = W.load(ws)
    assert st["sdc"] == in_force and (ROOT / in_force).read_text() == before
    rep = ledger.report(ws, st)
    assert [c["eco"] for c in rep["conditional_on_human_confirmation"]["eco"]] == [rec["id"]]


def test_setup_gate_tolerance():
    """Already-failing endpoints may slip by the tolerance; a new failing endpoint, a larger slip, or any hold slip is refused."""
    import copy
    nl = N.Netlist()
    def rep(setup, hold_wns=0.0):
        return {"corners": {"ss": {"setup": {"wns_ns": min([0.0] + list(setup.values())), "tns_ns": sum(setup.values()),
                                              "failing_endpoints": len(setup)},
                                   "violators": {"setup": [{"endpoint": k, "slack_ns": v} for k, v in setup.items()], "hold": []}},
                            "ff": {"hold": {"wns_ns": hold_wns, "tns_ns": hold_wns, "failing_endpoints": 0},
                                   "violators": {"setup": [], "hold": []}}}}
    orig = (eco._drv_pins, eco._drv_nets)
    eco._drv_pins = lambda r: {("max_slew", i) for i in range(r.get("drv", 5))}
    eco._drv_nets = lambda r, n: {"n": 1}
    try:
        pre = rep({"a": -1.000, "b": -0.500}) | {"drv": 5}
        ok = lambda post, tol: eco.gate(pre, post | {"drv": 3}, True, [], nl, nl, tol)
        assert ok(rep({"a": -1.004, "b": -0.503}), 0.010)["accepted"]
        assert not ok(rep({"a": -1.004, "b": -0.503}), 0.0)["accepted"]                 # strict when the budget is spent
        assert not ok(rep({"a": -1.020, "b": -0.500}), 0.010)["accepted"]               # slip above tolerance
        assert not ok(rep({"a": -1.000, "b": -0.500, "c": -0.001}), 0.010)["accepted"]  # new failing endpoint
        g = ok(rep({"a": -1.000, "b": -0.500}, hold_wns=-0.002), 0.010)
        assert not g["accepted"] and not g["gates"]["hold_not_worse"]["pass"]           # hold has no tolerance
    finally:
        eco._drv_pins, eco._drv_nets = orig


def test_trace_page_renders_recorded_state(tmp_path, monkeypatch):
    """The trace page is a renderer: with no runs it still writes a page and reports counts."""
    from sta_loop import trace
    ws = tmp_path / "w"
    ws.mkdir()
    monkeypatch.setattr(trace, "ROOT", tmp_path)
    st = {"workspace": "w", "scenario": "x", "top": "t", "sdc": "c.sdc", "created": "now", "runs": [], "eco": [],
          "proofs": [], "proposals": [],
          "findings": [{"id": "F01", "class": "real_violation", "disposition": "needs_rtl_change", "title": "<deep>",
                        "explanation": "e", "evidence": {"runs": ["r1"]}, "time": "2026-01-01T00:00:00"}]}
    res = trace.build("w", st)
    page = (tmp_path / "w" / "trace.html").read_text()
    assert res["findings"] == 1 and "&lt;deep&gt;" in page and "needs an RTL change" in page


def _open_ws(tmp_path):
    """A recorded workspace with two hold-failing endpoints, two rejected ECOs and one accepted (no tools)."""
    def run(rid, ends):
        hold = [{"endpoint": e, "slack_ns": s, "stages": [{"pin": "l_reg/Q", "cell": "dfxtp_1", "net": "n_" + e[0]}, {"pin": e, "cell": "dfxtp_1", "net": "n_" + e[0]}]}
                for e, s in ends.items()]
        (tmp_path / f"{rid}.json").write_text(json.dumps({"run_id": rid, "corners": {"ss": {"violators": {"setup": [], "hold": []}}, "ff": {"violators": {"setup": [], "hold": hold}}}}))
        return {"run_id": rid, "report": str(tmp_path / f"{rid}.json")}

    def attempt(eid, ops, accepted):
        (tmp_path / f"{eid}.json").write_text(json.dumps(ops))
        return {"id": eid, "ops": str(tmp_path / f"{eid}.json"), "accepted": accepted, "post_run_id": "post-" + eid,
                "gates": {"setup_not_worse": {"pass": True}, "hold_not_worse": {"pass": accepted}}}
    return {"workspace": "w", "runs": [run("r0", {"a_reg/D": -0.08, "b_reg/D": -0.02}), run("r1", {})], "proofs": [], "proposals": [], "findings": [],
            "current": {"run_id": "r0"},
            "eco": [attempt("E01", [{"op": "hold_delay", "pin": "a_reg/D"}], False), attempt("E02", [{"op": "buffer_net", "net": "other"}], False),
                    attempt("E03", [{"op": "resize", "instance": "u9"}], True)]}


def test_open_real_violation_is_recorded_as_not_fixed_and_checked(tmp_path, monkeypatch):
    from bench import score
    from sta_loop import trace
    st = _open_ws(tmp_path)
    f = {"class": "real_violation", "disposition": "eco_rejected", "title": "hold", "subject": "a_reg, b_reg", "explanation": "e",
         "violation": {"run": "r0", "check": "hold"}, "evidence": {"runs": ["r0"], "eco": ["E01", "E02"]}}
    part = {"run": "r0", "check": "hold", "endpoints": ["b_reg/D"]}

    def refused(g):
        with pytest.raises(ledger.LedgerError):
            ledger.add(tmp_path, st, g)
    refused(f | {"disposition": "eco_fixed"})                                        # fixed needs an accepted ECO
    refused(f | {"disposition": "eco_partial"})
    refused(f | {"class": "constraint_bug"})                                         # a constraint bug still needs its proof
    refused(f | {"class": "constraint_bug", "disposition": "proposed_sdc"})
    refused(f | {"violation": None})                                                 # no checkable endpoints
    refused(f | {"violation": {"run": "r1", "check": "hold"}})                       # run not cited
    refused(f | {"violation": {"run": "r0", "check": "hold", "endpoints": ["c_reg/D"]}})   # does not fail in that run
    refused(f | {"violation": {"run": "r0", "check": "setup"}})                      # nothing fails setup there
    refused(f | {"evidence": {"runs": ["r0"], "eco": ["E02"]}})                      # the rejected ECO did not act on these paths
    refused(f | {"evidence": {"runs": ["r0"], "eco": ["E01", "E03"]}})               # cites an accepted ECO
    refused(f | {"evidence": {"runs": ["r0"], "eco": []}})
    refused(f | {"disposition": "eco_not_attempted", "evidence": {"runs": ["r0"]}, "no_eco_reason": "x"})   # E01 did try
    refused(f | {"disposition": "eco_not_attempted", "evidence": {"runs": ["r0"]}, "violation": part})      # no reason given
    assert not st["findings"]
    rec = ledger.add(tmp_path, st, f)
    assert rec["violation"] == {"run": "r0", "check": "hold", "corner": "ff", "endpoints": ["a_reg/D", "b_reg/D"], "worst_slack_ns": -0.08,
                                "current_run": "r0", "still_failing": 2, "worst_slack_now_ns": -0.08}
    assert rec["rejected_eco"] == [{"id": "E01", "failed_gates": ["hold_not_worse"], "gate_run_id": "post-E01", "ops_on_these_paths": 1},
                                   {"id": "E02", "failed_gates": ["hold_not_worse"], "gate_run_id": "post-E02", "ops_on_these_paths": 0}]
    na = ledger.add(tmp_path, st, f | {"disposition": "eco_not_attempted", "evidence": {"runs": ["r0"]}, "no_eco_reason": "why", "violation": part})
    assert na["no_eco_reason"] == "why" and "rejected_eco" not in na and na["violation"]["still_failing"] == 1
    assert [x["disposition"] for x in json.loads((tmp_path / "state.json").read_text())["findings"]] == ["eco_rejected", "eco_not_attempted"]

    # the scorer accepts only the recorded rejected attempt on the seeded endpoints, never a claim alone
    assert score._rejected_hold_attempt([rec], st, {"a_reg/D"})
    assert not score._rejected_hold_attempt([rec], st, {"z_reg/D"})
    assert not score._rejected_hold_attempt([na], st, {"a_reg/D", "b_reg/D"})
    assert not score._rejected_hold_attempt([rec | {"disposition": "needs_rtl_change"}], st, {"a_reg/D"})
    assert not score._rejected_hold_attempt([rec | {"evidence": {"eco": ["E03"]}}], st, {"u9"})

    monkeypatch.setattr(trace, "ROOT", tmp_path)
    (tmp_path / "w").mkdir()
    trace.build("w", st | {"scenario": "x", "top": "t", "sdc": "c.sdc", "created": "now", "runs": [], "eco": []})
    page = (tmp_path / "w" / "trace.html").read_text()
    assert "still open" in page and "not fixed: every ECO tried was rejected" in page and "ECO E01 rejected by: Hold not worse" in page

    st["current"]["run_id"] = "r1"                                                   # nothing fails any more: not an open violation
    refused(f)


def _view_ws(tmp_path, monkeypatch, whatifs):
    """A workspace on disk with what-if constraint files and their run records (no tools are run)."""
    from sta_loop import run as R, view
    monkeypatch.setattr(view, "ROOT", tmp_path)
    base = ["set P 10", "create_clock -name clk -period $P [get_ports clk]", "set_clock_uncertainty -setup 1.5 [get_clocks clk]",
            "set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks aux]",
            "set_input_delay [expr {0.90 * $P}] -clock clk [get_ports {a b[3]}]", "set_false_path -from [get_ports rst]",
            "set_multicycle_path 4 -setup -from [get_cells x*] -to [get_cells y*]"]
    (tmp_path / "w" / "whatif").mkdir(parents=True)
    (tmp_path / "c.sdc").write_text("\n".join(base) + "\n")
    (tmp_path / "intent.md").write_text("# Intent\n- clk: period 12.5 ns. Uncertainty budget 0.25 ns setup (0.10 ns once the tree is rebuilt).\n"
                                        "- I/O: 30% of the clock period is reserved outside the block.\n")
    st = {"workspace": "w", "sdc": "c.sdc", "sdc_original": "c.sdc", "intent": "intent.md", "runs": [], "findings": [], "proposals": []}
    for name, edit in whatifs.items():
        f = tmp_path / "w" / "whatif" / f"{name}.sdc"
        f.write_text("\n".join(edit(list(base))) + "\n")
        (tmp_path / "w" / f"{name}.json").write_text(json.dumps({"sdc": {"path": f"w/whatif/{name}.sdc", "sha256": R.sha256(f)}}))
        st["runs"].append({"run_id": name, "label": "whatif-x", "report": f"w/{name}.json"})
    return st, view


def _finding(i, cls, runs):
    return {"id": f"F{i:02d}", "class": cls, "evidence": {"runs": runs}}


def test_gate_views_are_derived_only_from_the_what_if_runs_a_finding_cites(tmp_path, monkeypatch):
    sub = lambda i, t: (lambda b: b[:i] + [t] + b[i + 1:])
    st, view = _view_ws(tmp_path, monkeypatch, {
        "unc": sub(2, "set_clock_uncertainty -setup 0.25 [get_clocks clk]"),
        "unc2": sub(2, "set_clock_uncertainty -setup 0.10 [get_clocks clk]"),
        "per": sub(0, "set P 12.5"),
        "idly": sub(4, "set_input_delay [expr {0.30 * $P}] -clock clk [get_ports {a b[3]}]"),
        "unc0": sub(2, "set_clock_uncertainty -setup 0.0 [get_clocks clk]"), "per99": sub(0, "set P 99"),
        "idly5": sub(4, "set_input_delay [expr {0.05 * $P}] -clock clk [get_ports {a b[3]}]"),
        "idlyN": sub(4, "set_input_delay 3.75 -clock clk [get_ports {a b[3]}]"), "idlyQ": sub(4, "set_input_delay $P -clock clk [get_ports {a b[3]}]"),
        "ports": sub(4, "set_input_delay [expr {0.90 * $P}] -clock clk [get_ports {a}]"),
        "bus": sub(4, "set_input_delay [expr {0.90 * $P}] -clock clk [get_ports {a b[4]}]"),
        "groups": sub(3, "set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks aux] -group [get_clocks z]"),
        "mixed": lambda b: b[:2] + ["set_clock_uncertainty -setup 0.25 [get_clocks clk]"] + b[3:6],
        "drop": lambda b: b[:6],
        "mcp2": sub(6, "set_multicycle_path 2 -setup -from [get_cells x*] -to [get_cells y*]")})
    plan = lambda fs: view.plan(st | {"findings": fs})
    P, X = "constraint_bug_protected", "unjustified_exception"
    p = plan([_finding(1, P, ["unc"]), _finding(2, P, ["per", "idly"])])
    assert [(a["line"], a["finding"]) for a in p["set_aside_lines"]] == [(1, ["F02"]), (3, ["F01"]), (5, ["F02"])] and not p["findings_not_used"]
    assert p["set_aside_lines"][1]["now"] == "set_clock_uncertainty -setup 0.25 [get_clocks clk]" and not p["suspect_exception_lines"]
    # the value is tied to the intent document: line and text where it is stated are kept with the set-aside
    assert [a["value_stated_in_intent"]["values"][0]["intent_line"] for a in p["set_aside_lines"]] == [2, 2, 3]
    # a value the intent document does not state sets nothing aside: not a zero uncertainty, a huge period or a small I/O share
    for runs, word in ((["unc0"], "not stated in the intent"), (["per99"], "not stated in the intent"), (["idly5"], "not stated in the intent"),
                       (["idlyQ"], "plain number")):
        p = plan([_finding(1, P, runs)])
        assert not p["set_aside_lines"] and word in p["findings_not_used"][0]["reason"], runs
    # a stated percentage of a stated number counts (30% of 12.5), and says how it was read
    p = plan([_finding(1, P, ["idlyN"])])
    assert p["set_aside_lines"][0]["value_stated_in_intent"]["values"][0]["as"] == "30% of 12.5 (intent line 2)"
    # without an intent document nothing is set aside
    assert not view.plan(st | {"findings": [_finding(1, P, ["unc"])], "intent": "missing.md"})["set_aside_lines"]
    # nothing but a value may change, on one line, and never on a line that removes paths; no what-if run, no set-aside
    for runs in (["ports"], ["bus"], ["groups"], ["mixed"], ["drop"], ["mcp2"], [], ["not-a-run"]):
        p = plan([_finding(1, P, runs)])
        assert not p["set_aside_lines"] and not p["suspect_exception_lines"] and p["findings_not_used"][0]["finding"] == "F01", runs
    p = plan([_finding(1, P, ["unc"]), _finding(2, P, ["unc2"])])                     # two values for one line: neither is used
    assert not p["set_aside_lines"] and {i["finding"] for i in p["findings_not_used"]} == {"F01", "F02"}
    assert not plan([_finding(1, "real_violation", ["unc", "drop"])])["set_aside_lines"]   # other classes flag nothing
    # an exception finding flags the exception lines its what-if runs removed or replaced; it can never set anything aside
    for runs in (["drop"], ["mcp2"], ["mixed"]):
        p = plan([_finding(1, X, runs)])
        assert [h["line"] for h in p["suspect_exception_lines"]] == [7] and not p["set_aside_lines"], runs
    p = plan([_finding(1, X, ["unc"])])
    assert not p["suspect_exception_lines"] and not p["set_aside_lines"] and p["findings_not_used"]
    # a what-if file edited after its run is not evidence
    (tmp_path / "w" / "whatif" / "unc.sdc").write_text("set P 99\n")
    assert not plan([_finding(1, P, ["unc"])])["set_aside_lines"]
    # the view text: value replaced in place, suspect exception gone, pending proposals appended, in-force file untouched
    st["proposals"] = [{"status": "pending_human_approval", "lines": ["set_false_path -from [get_ports q]"]}]
    monkeypatch.setattr(view.W, "path", lambda ws: tmp_path / "w")
    text = view._write("w", st, "t", {"set P 10": "set P 12.5"}, {"set_false_path -from [get_ports rst]"}).read_text()
    assert text.startswith("set P 12.5\ncreate_clock") and "get_ports rst" not in text and text.rstrip().endswith("[get_ports q]")
    assert (tmp_path / "c.sdc").read_text().startswith("set P 10\n")


def test_set_aside_endpoints_stay_bounded_and_all_other_endpoints_are_gated_as_before(monkeypatch):
    from sta_loop import view
    nl = N.Netlist()
    def rep(setup, hold=()):
        return {"run_id": "r", "drv": 3, "corners": {
            "ss": {"setup": {"wns_ns": min([0.0] + list(setup.values())), "tns_ns": sum(setup.values()), "failing_endpoints": len(setup)},
                   "violators": {"setup": [{"endpoint": k, "slack_ns": v} for k, v in setup.items()], "hold": []}},
            "ff": {"hold": {"wns_ns": -0.1 if hold else 0.0, "tns_ns": -0.1 * len(hold), "failing_endpoints": len(hold)},
                   "violators": {"setup": [], "hold": [{"endpoint": k, "slack_ns": -0.1} for k in hold]}}}}
    monkeypatch.setattr(eco, "_drv_pins", lambda r: {("max_slew", i) for i in range(r["drv"])})
    monkeypatch.setattr(eco, "_drv_nets", lambda r, n: {"n": 1})
    pre0, pre1 = rep({"a": -1.0, "b": -0.3, "real": -0.5}) | {"drv": 5}, rep({"real": -0.5}) | {"drv": 5}   # a, b pass with the finding's value
    def verdict(post0, post1, aside=("a", "b"), used=0.0, pre=(pre0, pre1)):
        monkeypatch.setattr(view.W, "sta", lambda *a, **k: post1)
        run_gate = lambda p, q: eco.gate(p, q, True, [], nl, nl, 0.010)
        x = {"active": True, "aside": set(aside), "pre": pre[1], "sdc": "v.sdc"}
        return view.judge(run_gate, run_gate(pre[0], post0), x, "w", {"set_aside_slip_used_ns": used}, {}, pre[0], post0, "t")
    ok = rep({"real": -0.5})
    slipped = rep({"a": -1.2, "b": -0.3, "real": -0.5})
    assert not eco.gate(pre0, slipped, True, [], nl, nl, 0.010)["accepted"]            # without a set-aside: refused
    g = verdict(slipped, ok)
    sa = g["gates"]["setup_not_worse"]["set_aside"]
    assert g["accepted"] and sa["largest_slip_ns"] == 0.2 and sa["worst_slack_ns"] == [-1.0, -1.2] and sa["endpoints"] == 2
    assert g["gates"]["setup_not_worse"]["failing_endpoints"] == [1, 1]                # the gate's own numbers are the other endpoints
    st = {}
    view.accepted(st, g)
    assert st["set_aside_slip_used_ns"] == 0.2
    assert not verdict(slipped, ok, used=0.4)["accepted"]                              # budget spent: 0.1 ns left, 0.2 ns needed
    assert not verdict(rep({"a": -1.6, "b": -0.3, "real": -0.5}), ok)["accepted"]      # more than the whole budget
    assert not verdict(rep({"a": -1.0, "b": -0.3, "real": -0.52}), rep({"real": -0.52}))["accepted"]   # an endpoint not set aside: 10 ps rule
    assert verdict(rep({"a": -1.0, "b": -0.3, "real": -0.505}), rep({"real": -0.505}))["accepted"]
    assert not verdict(rep({"a": -1.0, "b": -0.3, "real": -0.5, "new": -0.01}), ok)["accepted"]        # a passing endpoint starts failing
    assert not verdict(slipped, rep({"real": -0.5, "a": -0.01}))["accepted"]           # a set-aside endpoint fails even with the finding's value
    assert not verdict(slipped | {"corners": slipped["corners"] | {"ff": rep({}, hold=["h"])["corners"]["ff"]}}, ok)["accepted"]   # hold is never set aside
    # suspect exception only: nothing set aside, the hidden endpoints are gated in the second view
    clean, hid = rep({}) | {"drv": 5}, rep({"h": -2.0}) | {"drv": 5}
    assert eco.gate(clean, rep({}), True, [], nl, nl, 0.010)["accepted"]
    g = verdict(rep({}), rep({"h": -2.5}), aside=(), pre=(clean, hid))
    assert not g["accepted"] and g["gates"]["setup_not_worse"]["in_flagged_view"]["largest_slips_ns"] == [{"endpoint": "h", "slip_ns": 0.5}]
    assert verdict(rep({}), rep({"h": -2.004}), aside=(), pre=(clean, hid))["accepted"]
    # no finding flags a line: the verdict is the ordinary gate's, untouched
    g0 = eco.gate(pre0, slipped, True, [], nl, nl, 0.010)
    assert view.judge(None, g0, {"active": False}, "w", {}, {}, pre0, slipped, "t") is g0


def test_design_rule_gate_is_enforced_in_the_guard_band_view_too(tmp_path):
    """Gate 5 must pass in the plain estimate AND in the guard band; gate 3 counts design-rule pins in the guard band."""
    nl = _nl(tmp_path, BASE)
    def rep(est, guard=None):
        def detail(name, pins):
            f = tmp_path / f"{name}-{len(list(tmp_path.iterdir()))}.json"
            f.write_text(json.dumps({"max_slew": [{"pin": p, "limit": 1.5, "value": 1.6, "slack": -0.1} for p in pins],
                                     "max_capacitance": [], "max_fanout": []}))
            return {"detail": str(f)}
        ss = {"setup": {"wns_ns": 0.0, "tns_ns": 0.0, "failing_endpoints": 0}, "violators": {"setup": [], "hold": []}, "drv": detail("e", est)}
        if guard is not None:
            ss["drv_guard"] = detail("g", guard) | {"view": "guard band"}
        return {"corners": {"ss": ss, "ff": {"hold": {"wns_ns": 0.0, "tns_ns": 0.0, "failing_endpoints": 0}, "violators": {"setup": [], "hold": []}}}}
    g5 = lambda pre, post: eco.gate(pre, post, True, [], nl, nl)["gates"]
    # Clean in the estimate before and after, but the guard band shows a net that newly violates: refused.
    g = g5(rep([], ["g1/Y"]), rep([], ["g1/Y", "g2/Y"]))
    assert not g["no_new_design_rule_violations"]["pass"] and g["no_new_design_rule_violations"]["guard_band"]["newly_violating_nets"] == ["y"]
    assert g["no_new_design_rule_violations"]["violating_pins"] == [0, 0]            # the estimate numbers stay in the record
    # A fix visible only in the guard band counts as an improvement and passes.
    g = g5(rep([], ["g1/Y", "g2/Y"]), rep([], ["g1/Y"]))
    assert g["no_new_design_rule_violations"]["pass"] and g["something_improves"]["pass"]
    assert g["no_new_design_rule_violations"]["guard_band"]["violating_pins"] == [2, 1]
    # Better in the estimate only is no longer enough for gate 3 once the guard band is measured.
    assert not g5(rep(["g1/Y"], ["g1/Y"]), rep([], ["g1/Y"]))["something_improves"]["pass"]
    # Runs without the guard band (older workspaces): the estimate decides, as before.
    g = g5(rep(["g1/Y"]), rep([]))
    assert g["something_improves"]["pass"] and g["no_new_design_rule_violations"]["guard_band"] is None


def test_flagged_view_uses_the_text_the_cited_what_if_run_used(tmp_path, monkeypatch):
    """A suspect exception is removed in the flagged view only if the cited run dropped it; a run that replaced it gives its text.
    Runs that disagree: the alternative that is stricter on the unpatched design, and the record says so."""
    mcp = lambda n: f"set_multicycle_path {n} -setup -from [get_cells x*] -to [get_cells y*]"
    sub = lambda i, t: (lambda b: b[:i] + [t] + b[i + 1:])
    st, view = _view_ws(tmp_path, monkeypatch, {"drop": lambda b: b[:6], "mcp2": sub(6, mcp(2)), "mcp3": sub(6, mcp(3))})
    monkeypatch.setattr(view.W, "path", lambda ws: tmp_path / "w")

    def pre(ws, st_, files, sdc, label):       # stand-in for OpenSTA: one path that needs 2.5 cycles of 10 ns
        n = next((int(ln.split()[1]) for ln in sdc.read_text().splitlines() if ln.startswith("set_multicycle_path")), 1)
        slack = round(10.0 * n - 25.0, 3)
        head = {"wns_ns": min(slack, 0.0), "tns_ns": min(slack, 0.0), "worst_slack_ns": slack, "failing_endpoints": int(slack < 0), "failing_by_group": {}}
        ok = {"wns_ns": 0.0, "tns_ns": 0.0, "worst_slack_ns": 0.1, "failing_endpoints": 0, "failing_by_group": {}}
        return {"run_id": f"pre-mcp{n}", "corners": {"ss": {"setup": head, "check_setup": [], "warnings": [],
                                                           "drv": {k: {"violating_pins": 0} for k in ("max_slew", "max_capacitance", "max_fanout")}},
                                                    "ff": {"hold": ok}}}
    monkeypatch.setattr(view, "_pre", pre)
    monkeypatch.setattr(view, "rel", str)
    X = "unjustified_exception"

    def flagged(*runs):
        x = view.prepare("w", st | {"findings": [_finding(i, X, [r]) for i, r in enumerate(runs, 1)]}, {}, {}, "E01")
        return x, x["sdc"].read_text(), x["suspect_exception_lines"][0]
    x, text, line = flagged("mcp2")                                # replaced by a (proven) smaller multicycle: gate against that, not single-cycle
    assert mcp(2) in text and mcp(4) not in text and x["pre"]["run_id"] == "pre-mcp2"
    assert line["in_flagged_view"] == "replaced" and line["replaced_by"] == mcp(2) and "flagged_choice" not in x
    assert text.index(mcp(2)) < text.index("# gate view only") and "set_false_path -from [get_ports rst]" in text   # in place; other lines kept
    x, text, line = flagged("drop")                                # dropped: removed, as before
    assert "set_multicycle_path" not in text and line["in_flagged_view"] == "removed" and x["pre"]["run_id"] == "pre-mcp1"
    assert view.plan(st | {"findings": [_finding(1, X, ["drop"]), _finding(2, X, ["mcp2"])]})["suspect_exception_lines"][0]["in_flagged_view"] == view.UNDECIDED
    x, text, line = flagged("mcp2", "drop")                        # both cited: the stricter one (here removal), whatever the order
    assert "set_multicycle_path" not in text and line["in_flagged_view"] == "removed" and "stricter" in line["chosen"]
    assert [(a["pre_run_id"], a["chosen"], a["setup_worst_slack_ns"]) for a in x["flagged_choice"]["alternatives"]] == [("pre-mcp2", False, -5.0), ("pre-mcp1", True, -15.0)]
    assert view.record("w", x, "E01")["flagged_view"]["choice"]["alternatives"][1]["chosen"]
    x, text, line = flagged("mcp3", "mcp2")                        # two replacements: the stricter of the two, never the looser
    assert mcp(2) in text and mcp(3) not in text and line["replaced_by"] == mcp(2)
    assert x["flagged_choice"]["alternatives"][0]["setup_worst_slack_ns"] == 5.0   # a passing alternative is still compared by its slack
    assert (tmp_path / "c.sdc").read_text().splitlines()[6] == mcp(4)             # constraints in force untouched


ASSIGN = """module t (a, b, clk, d, y, z);
 input a;
 input b;
 input clk;
 input [1:0] d;
 output y;
 output [1:0] z;
 wire n1;
 wire \\u.q[0] ;
 sky130_fd_sc_hd__nand2_1 g1 (.A(a), .B(d[1]), .Y(n1));
 sky130_fd_sc_hd__inv_1 g2 (.A(n1), .Y(y));
 sky130_fd_sc_hd__dfxtp_1 \\u.q[0]_reg  (.CLK(clk), .D(b), .Q(\\u.q[0] ));
 assign z[0] = \\u.q[0] ;
endmodule
"""


def test_output_ports_connected_by_assign_and_the_repeater_op(tmp_path):
    nl = _nl(tmp_path, ASSIGN)
    assert nl.assigns == {"z[0]": "u.q[0]"} and nl.out_ports("u.q[0]") == ["z[0]"] and nl.out_ports("y") == ["y"] and nl.fanout("u.q[0]") == 0
    assert nl.root_driver("z[0]") == ("u.q[0]_reg", "Q") and nl.canonical()["<port>z[0]"] == ("u.q[0]_reg", "Q")
    # the function gate sees an output port that is assigned from a net: rewiring it is a change, a buffer in front of it is not
    assert _nl(tmp_path, ASSIGN.replace("assign z[0] = \\u.q[0] ;", "assign z[0] = n1;")).canonical() != nl.canonical()
    buffered = ASSIGN.replace("assign z[0] = \\u.q[0] ;", "wire r1;\n sky130_fd_sc_hd__buf_4 rep1 (.A(\\u.q[0] ), .X(r1));\n assign z[0] = r1;")
    assert _nl(tmp_path, buffered).canonical() == nl.canonical()
    nl = _nl(tmp_path, ASSIGN)
    st = {"sdc_original": str(tmp_path / "c.sdc")}
    (tmp_path / "c.sdc").write_text("create_clock -name clk -period 10 [get_ports clk]\n")
    buf = "sky130_fd_sc_hd__buf_4"
    # a repeater needs no minimum fanout: a net with one cell load, with only an output port, or driven by a port-bus bit
    assert eco.validate(st, nl, [{"op": "repeater", "net": "n1"}, {"op": "repeater", "net": "u.q[0]", "cell": buf, "position": 0.5},
                                 {"op": "repeater", "net": "d[1]"}]) == [
        f"eco_repeater {{n1}} {buf} 0.0", f"eco_repeater {{u.q\\[0\\]}} {buf} 0.5", f"eco_repeater {{d\\[1\\]}} {buf} 0.0"]
    for bad in ({"net": "nope"}, {"net": "clk"}, {"net": "n1", "cell": "sky130_fd_sc_hd__inv_1"}, {"net": "n1", "position": 1.5}, {"net": "d[0]"}):
        with pytest.raises(eco.EcoError):
            eco.validate(st, nl, [{"op": "repeater"} | bad])
    with pytest.raises(eco.EcoError, match="fanout already"):      # buffer_net still needs something to split
        eco.validate(st, nl, [{"op": "buffer_net", "net": "n1", "max_fanout": 2}])


def test_report_lists_rtl_only_violations_as_open_and_both_design_rule_views(tmp_path, monkeypatch):
    from sta_loop import trace
    monkeypatch.setattr(trace, "ROOT", tmp_path)
    (tmp_path / "w").mkdir()
    monkeypatch.setattr(ledger, "rel", str)

    def run(rid, plain, guard):
        pins = lambda n: {"max_slew": {"violating_pins": n}, "max_capacitance": {"violating_pins": 0}, "max_fanout": {"violating_pins": 0}}
        head = {"wns_ns": 0.0, "tns_ns": 0.0, "worst_slack_ns": 0.1, "failing_endpoints": 0, "failing_by_group": {}}
        ss = {"setup": head, "check_setup": [], "warnings": [], "violators": {"setup": [], "hold": []}, "drv": pins(plain)}
        if guard is not None:
            ss["drv_guard"] = pins(guard) | {"view": "guard band: test"}
        (tmp_path / f"{rid}.json").write_text(json.dumps({"run_id": rid, "corners": {"ss": ss, "ff": {"hold": head, "violators": {"setup": [], "hold": []}}}}))
        return {"run_id": rid, "report": str(tmp_path / f"{rid}.json"), "label": rid}
    drv = lambda a, b: {"pass": True, "violating_pins": a} | ({"guard_band": {"violating_pins": b}} if b else {})
    st = {"workspace": "w", "scenario": "x", "top": "t", "sdc": "c.sdc", "created": "now", "proofs": [], "proposals": [],
          "runs": [run("r0", 100, 160), run("r1", 2, 19)], "baseline": {"run_id": "r0"}, "current": {"run_id": "r1"},
          "eco": [{"id": "E01", "reason": "r", "operations": 1, "accepted": True, "pre_run_id": "r0", "post_run_id": "r1", "area_um2": [1, 1],
                   "gates": {"no_new_design_rule_violations": drv([100, 2], [160, 19])}}],
          "findings": [{"id": "F01", "class": "real_violation", "disposition": "needs_rtl_change", "title": "deep", "subject": "a -> b",
                        "clusters": ["S01"], "explanation": "e", "evidence": {"runs": ["r0"], "proofs": [], "eco": [], "proposals": []}, "time": "2026-01-01T00:00:00"},
                       {"id": "F02", "class": "design_rule", "disposition": "reported", "title": "t", "subject": "s", "clusters": [],
                        "explanation": "e", "evidence": {"runs": ["r0"], "proofs": [], "eco": [], "proposals": []}, "time": "2026-01-01T00:00:01"}]}
    rep = ledger.report(tmp_path / "w", st)["open"]
    assert rep["real_violations_not_fixed"] == [{"finding": "F01", "disposition": "needs_rtl_change", "check": None, "endpoints": None, "still_failing": None,
                                                 "rejected_eco": {}, "subject": "a -> b", "clusters": ["S01"], "cited_runs": ["r0"]}]
    assert rep["design_rule_pins"]["max_slew"] == 2                                  # the key that was there keeps its meaning (plain estimate)
    by = rep["design_rule_pins_by_view"]
    assert (by["plain_estimate"]["max_slew"], by["plain_estimate"]["view"], by["guard_band"]["max_slew"], by["guard_band"]["view"]) == (2, "global-route estimate", 19, "guard band: test")
    trace.build("w", st)
    page = (tmp_path / "w" / "trace.html").read_text()
    assert "Design-rule pins violating (guard band, enforced)</span><b>160 → 19</b>" in page and "(plain estimate)</span><b>100 → 2</b>" in page
    assert "E01: 19 pins" in page and "the view the gate enforces" in page and "100 → 2 (plain estimate), 160 → 19 with guard band" in page
    # a workspace recorded without the guard band renders as before
    st["runs"], st["eco"][0]["gates"] = [run("r0", 100, None), run("r1", 2, None)], {"no_new_design_rule_violations": drv([100, 2], None)}
    assert ledger.report(tmp_path / "w", st)["open"]["design_rule_pins_by_view"]["guard_band"] is None
    trace.build("w", st)
    page = (tmp_path / "w" / "trace.html").read_text()
    assert "Design-rule pins violating</span><b>100 → 2</b>" in page and "guard band" not in page and "E01: 2 pins" in page


@needs_bench
@pytest.mark.tools
def test_port_bus_nets_resolve_and_a_repeater_passes_the_gates(ws03, monkeypatch):
    """In the tool: a net that is a bit of a top-level port bus is found (it was not, with its brackets escaped), a repeater
    goes in on a net too small to split, and a name the tool cannot find is refused before anything is changed."""
    st = W.load(ws03)
    nl = N.read(ROOT / st["current"]["netlist"])
    bus = sorted((n for n, d in nl.driver.items() if d[0] == "<port>" and "[" in n and nl.fanout(n) >= 3), key=nl.fanout)[-1]
    low = sorted((n for n, d in nl.driver.items() if d[0] == "<port>" and "[" in n and nl.fanout(n) and n != bus), key=nl.fanout)[0]
    before, n_eco = dict(st["current"]), len(st["eco"])
    rec = eco.apply(ws03, st, [{"op": "buffer_net", "net": bus, "max_fanout": 2}, {"op": "repeater", "net": low}], "test", auto_trim=False)
    assert [ln.split()[0] for ln in rec["ops_log"]] == ["OK", "OK"], rec["ops_log"]
    assert rec["gates"]["ops_all_applied"]["pass"] and rec["gates"]["function_preserved"]["pass"]
    nl1 = N.read(W.path(ws03) / "eco" / rec["id"] / "netlist.v")
    assert nl1.fanout(low) == 1 and N.is_buffer(nl1.cell(nl1.loads[low][0][0])) and nl1.net_of(*nl.loads[low][0]) != low
    assert nl1.root_driver(nl1.net_of(*nl.loads[low][0])) == ("<port>", low) and nl1.fanout(bus) <= 2
    st = W.load(ws03)
    n_eco, before = len(st["eco"]), dict(st["current"])
    monkeypatch.setattr(eco, "_tcl_name", lambda name: "{no_such_" + name.replace("[", "_").replace("]", "_") + "}")
    with pytest.raises(eco.EcoError, match="refused before it was applied"):
        eco.apply(ws03, st, [{"op": "repeater", "net": low}], "test")
    st = W.load(ws03)
    assert len(st["eco"]) == n_eco and st["current"] == before
