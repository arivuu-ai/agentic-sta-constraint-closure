"""Rules added after the audit of 21 December: evidence a finding must really carry, what-if text, budget, input shape."""
import json

import pytest

from sta_loop import blame, eco, ledger, sdc, view, ws as W
from sta_loop import run as R


def _ws(tmp_path, monkeypatch):
    """in force: a clock, an uncertainty and a multicycle. What-if runs: `drop` (the exception dropped), `tight` (the
    clock period replaced), `add` (clock groups added). r0: a_reg/D and x_reg/D fail; under `add` x_reg/D passes."""
    monkeypatch.setattr(view, "ROOT", tmp_path)
    monkeypatch.setattr(ledger, "ROOT", tmp_path)
    monkeypatch.setattr(W, "ROOT", tmp_path)
    base = ["create_clock -name clk -period 10 [get_ports clk]", "set_clock_uncertainty -setup 0.2 [get_clocks clk]",
            "set_multicycle_path 4 -setup -from [get_cells x*] -to [get_cells y*]"]
    (tmp_path / "w" / "whatif").mkdir(parents=True)
    (tmp_path / "c.sdc").write_text("\n".join(base) + "\n")
    sha = R.sha256(tmp_path / "c.sdc")

    def run(rid, label, sdc_path, ends, nl="n0"):
        v = [{"endpoint": e, "slack_ns": s, "stages": [{"pin": "u1/X", "cell": "buf_1", "net": "n1"}]} for e, s in ends.items()]
        (tmp_path / "w" / f"{rid}.json").write_text(json.dumps({
            "run_id": rid, "sdc": {"path": sdc_path, "sha256": R.sha256(tmp_path / sdc_path)}, "netlist": {"sha256": nl},
            "corners": {"ss": {"violators": {"setup": v, "hold": []}}, "ff": {"violators": {"setup": [], "hold": []}}}}))
        return {"run_id": rid, "label": label, "report": f"w/{rid}.json"}
    st = {"workspace": "w", "sdc": "c.sdc", "sdc_original": "c.sdc", "findings": [], "proposals": [], "eco": [], "current": {"run_id": "r1", "seq": 1},
          "proofs": [{"id": "V01", "verdict": "REFUTED"}, {"id": "V02", "verdict": "PROVEN"}], "runs": []}
    st["runs"].append(run(f"r0-n0n0n0{sha[:6]}", "init", "c.sdc", {"a_reg/D": -0.2, "x_reg/D": -0.5}))
    for name, lines in {"drop": base[:2], "tight": ["create_clock -name clk -period 5 [get_ports clk]"] + base[1:],
                        "add": base + ["set_clock_groups -asynchronous -group clk -group clk2"]}.items():
        (tmp_path / "w" / "whatif" / f"{name}.sdc").write_text("\n".join(lines) + "\n")
        st["runs"].append(run(f"{name}-n0n0n0zzzzzz", "whatif-x", f"w/whatif/{name}.sdc", {"a_reg/D": -0.2} if name == "add" else {"a_reg/D": -0.2, "x_reg/D": -0.5, "h_reg/D": -1.0}))
    st["runs"].append(run("r1", "eco-E01-inforce", "c.sdc", {"x_reg/D": -0.5}, nl="n1"))
    st["runs"].append(run("rej", "eco-E02", "c.sdc", {"z_reg/D": -0.5}, nl="n9"))
    st["baseline"] = {"run_id": st["runs"][0]["run_id"]}
    (tmp_path / "E01.json").write_text(json.dumps([{"op": "resize", "instance": "u1", "cell": "buf_2"}]))
    st["eco"] = [{"id": "E01", "ops": "E01.json", "accepted": True, "gates": {}, "post_run_id": "r1"},
                 {"id": "E02", "ops": "E01.json", "accepted": False, "gates": {}, "post_run_id": "rej"}]
    return st


C = {"title": "t", "subject": "s", "explanation": "e"}


def _no(st, f, match):
    with pytest.raises(ledger.LedgerError, match=match):
        ledger._check(st, C | f)


def test_constraint_findings_must_cite_evidence_about_the_claim(tmp_path, monkeypatch):
    st = _ws(tmp_path, monkeypatch)
    r0 = st["runs"][0]["run_id"]
    P = {"class": "constraint_bug_protected", "disposition": "reported_protected"}
    _no(st, P | {"evidence": {"runs": [r0]}}, "must cite a `whatif` run that replaces the suspected line or adds the missing one")
    _no(st, P | {"evidence": {"runs": ["drop-n0n0n0zzzzzz"]}}, "must cite a `whatif` run that replaces")          # dropping an exception is not it
    rec = ledger._check(st, C | P | {"evidence": {"runs": ["add-n0n0n0zzzzzz"]}})
    assert rec["explained_by_what_if"]["add-n0n0n0zzzzzz"]["setup"] == {"endpoints": 1, "names": ["x_reg/D"]}    # read from the runs, not from the text
    U = {"class": "unjustified_exception", "disposition": "reported"}
    _no(st, U | {"evidence": {"runs": ["drop-n0n0n0zzzzzz"], "proofs": ["V02"]}}, "all succeeded")
    _no(st, U | {"evidence": {"runs": ["add-n0n0n0zzzzzz"], "proofs": ["V01"]}}, "drops or replaces the exception")
    ledger._check(st, C | U | {"evidence": {"runs": ["drop-n0n0n0zzzzzz"], "proofs": ["V01"]}})


def test_a_violation_cannot_be_invented_or_fixed_on_paper(tmp_path, monkeypatch):
    st = _ws(tmp_path, monkeypatch)
    r0 = st["runs"][0]["run_id"]
    RV = {"class": "real_violation", "clusters": []}
    # a path that fails only with the clock tightened is not a violation of this design
    _no(st, RV | {"disposition": "eco_not_attempted", "no_eco_reason": "x", "evidence": {"runs": ["tight-n0n0n0zzzzzz"]}, "violation": {"run": "tight-n0n0n0zzzzzz", "check": "setup", "endpoints": ["h_reg/D"]}},
        "changes more than timing exceptions in force")
    # an endpoint that failed only in the run of a rejected patch was never a violation of a design in force
    _no(st, RV | {"disposition": "eco_fixed", "evidence": {"runs": ["rej"], "eco": ["E01"]}, "violation": {"run": "rej", "check": "setup"}},
        "did not measure a design that was in force")
    # fixed needs an accepted ECO that acts on the paths
    (tmp_path / "E01.json").write_text(json.dumps([{"op": "resize", "instance": "far", "cell": "buf_2"}]))
    _no(st, RV | {"disposition": "eco_fixed", "evidence": {"runs": [r0], "eco": ["E01"]}, "violation": {"run": r0, "check": "setup", "endpoints": ["a_reg/D"]}},
        "must cite an accepted ECO with an operation on these failing paths")


def test_whatif_text_cannot_run_commands():
    for bad in ('set_false_path -from [get_ports [exec sh -c x]]', 'set_input_delay [expr {[exec ls]}] [get_ports a]', 'set_max_delay 1 -to [open f]', "set_false_path -to `x`"):
        with pytest.raises(sdc.SdcError, match="bracket may only hold"):
            sdc._safe_text(bad, "--add-line")
    for ok in ('set_clock_uncertainty -setup [expr {0.1 * $P}] [get_clocks clk]', 'set_false_path -from [get_cells {a[3]_reg b[*]}] -to [all_outputs]'):
        sdc._safe_text(ok, "--add-line")


def test_an_attempt_stopped_while_it_ran_costs_what_a_rejected_one_costs():
    b = blame.budget([{"accepted": True}], [{"would_be": "E02"}])
    assert b["points_used"] == blame.COST[True] + blame.COST[False] and b["interrupted_attempts"] == 1


def test_a_malformed_patch_is_refused_with_a_message(tmp_path):
    from sta_loop import netlist as N
    for ops in ({"op": "resize"}, [], ["x"], [{"op": "resize", "instance": "u1"}], [{"op": "buffer_net", "net": "n", "max_fanout": "many"}], [{"op": "paint"}]):
        with pytest.raises(eco.EcoError):
            eco.validate({}, None, ops)


def test_multicycle_proof_is_inconclusive_when_the_enable_depends_on_the_launch_register(tmp_path):
    """The claim itself holds in both modules (a only changes on tick, q only loads on tick), but in `dep` the load
    enable of q is computed from a: a multicycle from a to q would relax that path too."""
    from sta_loop import formal
    from sta_loop.paths import ROOT
    work = ROOT / "build" / "test-mcp-enable"
    body = """
    reg [1:0] cnt = 0; wire tick = cnt == 2'd3;
    always @(posedge clk) cnt <= cnt + 1'b1;
    reg [3:0] a = 0, q = 0;
    always @(posedge clk) if (tick) a <= d;
    always @(posedge clk) if (%s) q <= a + 4'd1;
endmodule
"""
    for name, en, verdict in (("ind", "tick", "PROVEN"), ("dep", "tick && a[0]", "INCONCLUSIVE")):
        f = work / f"{name}.v"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(f"module {name} (input clk, input [3:0] d, output [3:0] o);\n    assign o = q;" + body % en)
        r = formal.prove_multicycle([f], {}, ["a"], ["q"], 4, work / name, top=name)
        assert r["verdict"] == verdict, r
        assert r["checks"]["enable_independent_of_launch_and_one_clock"] == (verdict == "PROVEN")
    assert "depends combinationally on a launch register" in r["why"]


def test_whatif_text_cannot_chain_a_second_command():
    import pytest
    from sta_loop import sdc
    sdc._safe_text("set_false_path -from [get_clocks clk] -to [get_pins u_a/q[3]_reg/D]", "--add-line")
    sdc._safe_text("set_input_delay [expr 0.4 * 10] -clock clk [all_inputs]", "--add-line")
    sdc._safe_text("set clk_period 8.0", "--with-text")   # a replaced variable line: the command is compared with the line it replaces
    for bad in ("set_false_path -from [get_clocks clk]; exec touch x", "set_false_path -from [exec ls]",
                "puts [open /etc/passwd]", "set_false_path -from [get_clocks clk]\nexec ls"):
        with pytest.raises(sdc.SdcError):
            sdc._safe_text(bad, "--add-line")
