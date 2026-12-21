"""Repair trial and the ledger rule for needs_rtl_change. No Docker: the OpenROAD and OpenSTA runs are replaced."""
import json

import pytest

from sta_loop import ledger, netlist as N, opensta, phys, trial, ws as W

P = "sky130_fd_sc_hd__"


def _trial(tid, ends, seq=3, sdc="aaa", whatif=None):
    return {"id": tid, "design_revision": seq, "constraints": {"sdc": "c.sdc", "sha256": sdc, "whatif_run": whatif}, "pre_run_id": "r1", "post_run_id": "t-" + tid,
            "endpoints": [{"endpoint": e, "slack_before_ns": a, "slack_after_ns": b, "closed": b is None} for e, (a, b) in ends.items()]}


def _ws(tmp_path, trials):
    def run(rid, ends):
        v = [{"endpoint": e, "slack_ns": s, "stages": []} for e, s in ends.items()]
        (tmp_path / f"{rid}.json").write_text(json.dumps({"run_id": rid, "corners": {"ss": {"violators": {"setup": v, "hold": []}}, "ff": {"violators": {"setup": [], "hold": []}}}}))
        return {"run_id": rid, "report": str(tmp_path / f"{rid}.json"), "label": rid}
    return {"workspace": "w", "runs": [run("r1", {"a_reg/D": -5.0, "b_reg/D": -1.0})], "proofs": [], "proposals": [], "findings": [], "eco": [],
            "current": {"run_id": "r1", "seq": 3}, "trials": trials}


F = {"class": "real_violation", "disposition": "needs_rtl_change", "title": "t", "subject": "s", "explanation": "e", "evidence": {"runs": ["r1"], "trials": ["T01"]}}
ONE = _trial("T01", {"a_reg/D": (-5.0, -2.0), "b_reg/D": (-1.0, None)})


def test_needs_rtl_change_only_for_endpoints_a_trial_leaves_failing(tmp_path):
    st = _ws(tmp_path, [ONE])
    rec = ledger._check(st, F)                                                # no list given: the endpoints the trial left failing
    assert rec["violation"]["endpoints"] == ["a_reg/D"] and rec["violation"]["worst_slack_ns"] == -5.0
    assert rec["violation"]["repair_trials"]["ids"] == ["T01"] and rec["violation"]["repair_trials"]["worst_slack_after_ns"] == -2.0

    def no(f, match, s=st):
        with pytest.raises(ledger.LedgerError, match=match):
            ledger._check(s, f)
    no(F | {"evidence": {"runs": ["r1"]}}, "must cite a repair trial")
    no(F | {"evidence": {"runs": ["r1"], "trials": ["T09"]}}, "unknown ids")
    no(F | {"violation": {"endpoints": ["a_reg/D", "b_reg/D"]}}, "b_reg/D in T01")                 # the trial closed it
    no(F | {"violation": {"endpoints": ["c_reg/D"]}}, "did not try")
    no(F | {"violation": {"check": "hold", "endpoints": ["a_reg/D"]}}, "setup paths")
    no(F, "earlier design revision", _ws(tmp_path, [_trial("T01", {"a_reg/D": (-5.0, -2.0)}, seq=2)]))
    no(F, "do not need", _ws(tmp_path, [_trial("T01", {"b_reg/D": (-1.0, None)})]))                # everything was closed


def test_a_trial_that_closed_the_endpoint_counts_also_when_it_is_not_cited(tmp_path):
    closed = {"a_reg/D": (-5.0, None)}
    with pytest.raises(ledger.LedgerError, match="closed by a repair trial"):
        ledger._check(_ws(tmp_path, [ONE, _trial("T02", closed)]), F)
    with pytest.raises(ledger.LedgerError, match="closed by a repair trial"):      # the constraints in force with another set of pending proposals: counts
        ledger._check(_ws(tmp_path, [ONE, _trial("T02", closed, sdc="bbb")]), F)
    ledger._check(_ws(tmp_path, [ONE, _trial("T02", closed, sdc="bbb", whatif="w9")]), F)      # under a what-if run: says nothing about this one


def test_endpoints_a_trial_closed_stay_listed_until_they_are_fixed(tmp_path):
    st = _ws(tmp_path, [ONE])
    assert trial.closable_open(st) == [{"endpoint": "b_reg/D", "slack_now_ns": -1.0, "closed_by_trials": ["T01"], "named_in_findings": []}]
    st["findings"] = [{"id": "F01", "violation": {"endpoints": ["b_reg/D"]}}]
    assert trial.closable_open(st)[0]["named_in_findings"] == ["F01"]
    assert trial.closable_open(_ws(tmp_path, [])) == []


def test_an_amended_finding_keeps_its_trial_check(tmp_path):
    st = _ws(tmp_path, [ONE])
    ledger.add(tmp_path, st, F)
    assert ledger.amend(tmp_path, st, "F01", {"title": "better"}, "r")["violation"]["endpoints"] == ["a_reg/D"]
    with pytest.raises(ledger.LedgerError, match="must cite a repair trial"):
        ledger.amend(tmp_path, st, "F01", {"evidence": {"trials": []}}, "r")


NL = f"""module t (clk, a, y);
 input clk; input a; output y;
 wire n1;
 {P}inv_1 g1 (.A(a), .Y(n1));
 {P}dfxtp_1 f1 (.CLK(clk), .D(n1), .Q(y));
endmodule
"""


def test_a_trial_changes_nothing_but_its_own_record(tmp_path, monkeypatch):
    from sta_loop import eco
    for m in (trial, W, eco):
        monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(trial, "rel", lambda p: str(p))
    monkeypatch.setattr(phys, "rel", lambda p: str(p))
    (tmp_path / "n.v").write_text(NL)
    (tmp_path / "c.sdc").write_text("create_clock -period 1 [get_ports clk]\n")
    st = _ws(tmp_path, []) | {"sdc": "c.sdc", "signoffs": []}
    st["current"] |= {"netlist": "n.v", "spef": "p.spef", "db": "d.odb"}
    before = json.dumps(st["current"])
    head = lambda rep: {"setup": {"failing_endpoints": 1}, "hold": {"failing_endpoints": 0}, "drv_violating_pins": {}}
    monkeypatch.setattr(trial.R, "headline", head)

    def openroad(tcl, log, env, timeout):
        out = tmp_path / "trials" / "T01"
        assert (out / "endpoints.txt").read_text() == "a_reg/D\nb_reg/D\n" and env["PNR_DB"].endswith("d.odb")
        (out / "netlist.v").write_text(NL.replace("inv_1", "inv_4"))
        (out / "design.odb").write_text("x")
        return "@@PNR DONE"
    monkeypatch.setattr(opensta, "run_openroad", openroad)

    def sta(ws, s, files, sdc, label):
        s["runs"].append({"run_id": label, "report": "x", "label": label})
        return {"run_id": label, "corners": {"ss": {"violators": {"setup": [{"endpoint": "a_reg/D", "slack_ns": -2.0}]}}}}
    monkeypatch.setattr(W, "sta", sta)
    r = trial.run(tmp_path, st, [], ["a_reg/D", "b_reg/D", "z_reg/D"])
    assert (r["closed"], r["still_failing"], r["worst_slack_ns"], r["not_failing_setup_here"]) == (1, 1, [-5.0, -2.0], ["z_reg/D"])
    assert json.loads((tmp_path / "trials" / "T01" / "resizes.json").read_text()) == [{"op": "resize", "instance": "g1", "cell": P + "inv_4"}]
    assert json.dumps(st["current"]) == before and st["eco"] == [] and not (tmp_path / "trials" / "T01" / "design.odb").exists()
    with pytest.raises(W.WsError, match="nothing to repair"):
        trial.run(tmp_path, st, [], ["z_reg/D"])
