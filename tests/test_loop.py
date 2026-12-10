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
