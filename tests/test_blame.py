"""Rejection account, op attribution, bounded retry and the attempt budget. No Docker: recorded-style reports, a fake physical run."""
import json
import pathlib
import shutil

import pytest

from sta_loop import blame as B, eco, netlist as N, phys, run as R, view, ws as W
from sta_loop.opensta import OpenSTAError

P = "sky130_fd_sc_hd__"
# f1 -> g1 -> f2 is the path under test; g2 hangs on f1's output (a side load); u0..u3 are unrelated flops.
NETLIST = f"""module t (clk, a, b, y);
 input clk; input a; input b; output y;
 wire q1; wire n1; wire n2; wire q3; wire m0; wire m1; wire m2; wire m3; wire r0; wire r1; wire r2; wire r3;
 {P}dfxtp_1 f1 (.CLK(clk), .D(a), .Q(q1));
 {P}nand2_1 g1 (.A(q1), .B(b), .Y(n1));
 {P}dfxtp_1 f2 (.CLK(clk), .D(n1), .Q(y));
 {P}inv_1 g2 (.A(q1), .Y(n2));
 {P}dfxtp_1 f3 (.CLK(clk), .D(n2), .Q(q3));
 {P}inv_1 i0 (.A(b), .Y(m0));
 {P}dfxtp_1 u0 (.CLK(clk), .D(m0), .Q(r0));
 {P}inv_1 i1 (.A(b), .Y(m1));
 {P}dfxtp_1 u1 (.CLK(clk), .D(m1), .Q(r1));
 {P}inv_1 i2 (.A(b), .Y(m2));
 {P}dfxtp_1 u2 (.CLK(clk), .D(m2), .Q(r2));
 {P}inv_1 i3 (.A(b), .Y(m3));
 {P}dfxtp_1 u3 (.CLK(clk), .D(m3), .Q(r3));
endmodule
"""
F2 = {"endpoint": "f2/D", "startpoint": "f1/Q", "stages": [{"pin": "f1/Q", "net": "q1"}, {"pin": "g1/A", "net": "q1"},
                                                          {"pin": "g1/Y", "net": "n1"}, {"pin": "f2/D", "net": "n1"}]}
SIDE = {"op": "resize", "instance": "g2", "cell": P + "inv_4"}          # loads q1, not on the f2 path
ON = {"op": "resize", "instance": "g1", "cell": P + "nand2_4"}          # on the f2 path
FAR = [{"op": "hold_delay", "pin": f"u{i}/D"} for i in range(4)]        # no structural link to the f2 path
RZ = {"op": "resize", "instance": "i3", "cell": P + "inv_2"}            # a resize with no structural link to the f2 path


def _report(d, rid, setup=(), hold=(), slew=(), cap=()):
    """A report in the shape run.run() writes, with the violators given as (path dict, slack)."""
    drv = d / f"{rid}-drv.json"
    row = lambda pin, slack: {"pin": pin, "limit": 1.5, "value": round(1.5 - slack, 4), "slack": slack}
    drv.write_text(json.dumps({"max_slew": [row(*x) for x in slew], "max_capacitance": [row(*x) for x in cap], "max_fanout": []}))
    def corner(viol, key):
        s = [x for _, x in viol]
        head = {"wns_ns": min([0.0] + s), "tns_ns": sum(s), "worst_slack_ns": min(s, default=0.0), "failing_endpoints": len(s), "failing_by_group": {}}
        return {key: head, "violators": {"setup": [], "hold": []} | {key: [p | {"slack_ns": x} for p, x in viol]},
                "drv": {k: {"violating_pins": 0} for k in ("max_slew", "max_capacitance", "max_fanout")} | {"detail": str(drv)},
                "check_setup": [], "warnings": []}
    rep = {"run_id": rid, "corners": {"ss": corner(list(setup), "setup") | {"hold": {}}, "ff": corner(list(hold), "hold")}}
    f = d / f"{rid}.json"
    f.write_text(json.dumps(rep))
    return rep | {"report": str(f)}


def _guard(d, rep, slew):
    """Give a report made by _report() a guard-band design-rule detail (pins as (pin, slack))."""
    f = d / f"{rep['run_id']}-drv-guard.json"
    f.write_text(json.dumps({"max_slew": [{"pin": p, "limit": 1.5, "value": round(1.5 - s, 4), "slack": s} for p, s in slew],
                             "max_capacitance": [], "max_fanout": []}))
    rep["corners"]["ss"]["drv_guard"] = {"max_slew": {"violating_pins": len(slew)}, "max_capacitance": {"violating_pins": 0},
                                         "max_fanout": {"violating_pins": 0}, "detail": str(f), "view": "guard band"}
    pathlib.Path(rep["report"]).write_text(json.dumps({k: v for k, v in rep.items() if k != "report"}))
    return rep


@pytest.fixture
def design(tmp_path):
    f = tmp_path / "n.v"
    f.write_text(NETLIST)
    return tmp_path, N.read(f)


def _gates(pre, post, nl):
    """Gate verdicts; `something_improves` is set to pass so that only the side-effect gates are under test."""
    return eco.gate(pre, post, True, [], nl, nl, 0.010)["gates"] | {"something_improves": {"pass": True}}


def test_rejection_names_endpoints_and_the_ops_linked_to_them(design):
    d, nl = design
    pre = _report(d, "pre", setup=[(F2, -1.0)], slew=[("i0/A", -0.2)])
    post = _report(d, "post", setup=[(F2, -1.2)], hold=[(F2, -0.004)], slew=[("i0/A", -0.2)])
    g = _gates(pre, post, nl)
    assert not g["setup_not_worse"]["pass"] and not g["hold_not_worse"]["pass"]
    ops = [SIDE, ON, FAR[0]]
    offs = B.offenders(pre, post, g, nl, nl)
    blame = B.attribute(offs, ops, nl)
    s, h = offs["setup_not_worse"][0], offs["hold_not_worse"][0]
    assert (s["kind"], s["slack_before_ns"], s["slack_after_ns"]) == ("slipped", -1.0, -1.2)
    assert (h["kind"], h["slack_before_ns"], h["slack_after_ns"]) == ("started_failing", None, -0.004)
    assert s["_on"] == [1] and s["_loading"] == [0]
    assert set(blame) == {0}                                     # the side load goes first; the on-path op is kept
    out = B.explain(offs, ops)
    assert out[0]["worst"][0]["ops_loading_it"] == ["resize g2 -> inv_4"] and out[0]["worst"][0]["ops_on_it"] == ["resize g1 -> nand2_4"]
    assert B.plan(g, offs, ops, nl) == (blame, False)
    assert B.plan(g, offs, [SIDE], nl) == ({}, False)            # nothing would be left of the patch


def test_slip_inside_the_tolerance_is_not_reported_as_the_cause(design):
    d, nl = design
    other = F2 | {"endpoint": "f3/D", "stages": [{"pin": "g2/Y", "net": "n2"}]}
    pre = _report(d, "pre", setup=[(F2, -1.0), (other, -0.5)])
    post = _report(d, "post", setup=[(F2, -1.004), (other, -0.56)])
    offs = B.offenders(pre, post, _gates(pre, post, nl), nl, nl)
    assert [r["endpoint"] for r in offs["setup_not_worse"]] == ["f3/D"]


def test_design_rule_offenders_and_unlinked_failures(design):
    d, nl = design
    pre = _report(d, "pre", slew=[("i0/A", -0.2), ("i1/A", -0.2)])
    post = _report(d, "post", slew=[("i0/A", -0.2), ("g1/A", -0.05), ("g2/A", -0.03)])   # q1 started violating
    g = _gates(pre, post, nl)
    offs = B.offenders(pre, post, g, nl, nl)
    (row,) = offs["no_new_design_rule_violations"]
    assert row["net"] == "q1" and row["kind"] == "net_started_violating" and row["violating_pins"] == [0, 2]
    assert row["worst_pin"]["pin"] == "g1/A" and row["driver"].startswith("f1/Q")
    blame, split = B.plan(g, offs, [SIDE, FAR[0]], nl)
    assert list(blame) == [0] and not split and blame[0][0]["link"] == "loads"
    blame, split = B.plan(g, offs, FAR, nl)                       # nothing touches q1: no op can be named
    assert blame == {} and split and B.unexplained(offs) == 1
    assert B.explain(offs, FAR)[0]["unlinked"] == 1 and "link" in B.explain(offs, FAR)[0]["worst"][0]
    # a gate that is not a side effect (nothing improves) is never retried
    assert B.plan(g | {"something_improves": {"pass": False}}, offs, [SIDE, FAR[0]], nl) == ({}, False)


def test_ops_are_named_also_when_no_retry_follows(design):
    """A patch that fails a gate which is never retried, or that has one operation, still gets its operations named."""
    d, nl = design
    pre, post = _report(d, "pre"), _report(d, "post", slew=[("g1/A", -0.05)])
    g = _gates(pre, post, nl)
    for gates, ops in ((g | {"something_improves": {"pass": False}}, [SIDE, FAR[0]]), (g, [SIDE])):
        offs = B.offenders(pre, post, gates, nl, nl)
        assert B.plan(gates, offs, ops, nl) == ({}, False)
        (why,) = B.explain(offs, ops)
        assert why["unlinked"] == 0 and why["worst"][0]["ops_loading_it"] == ["resize g2 -> inv_4"] and "link" not in why["worst"][0]


def test_inserted_cells_are_traced_back_to_the_net_they_split(design, tmp_path):
    d, nl0 = design
    f = tmp_path / "n1.v"
    f.write_text(NETLIST.replace(".D(n1), .Q(y));", f".D(h1), .Q(y));\n wire h1;\n {P}dlygate4sd1_1 hold1 (.A(n1), .X(h1));"))
    nl1 = N.read(f)
    assert B._orig(nl0, nl1, "h1") == ("g1", "Y")
    path = F2 | {"endpoint": "f3/D", "stages": [{"pin": "hold1/X", "net": "h1"}]}
    pre, post = _report(d, "pre"), _report(d, "post", hold=[(path, -0.001)])
    offs = B.offenders(pre, post, _gates(pre, post, nl1), nl0, nl1)
    assert list(B.attribute(offs, [{"op": "hold_delay", "pin": "f2/D"}, FAR[0]], nl0)) == [0]


def test_budget_rule_on_recorded_sequences():
    seq = lambda s: [{"accepted": c == "A"} for c in s]
    longest = B.budget(seq("rrrrAArArAAA"))                       # the longest recorded run of rejections that later made progress
    assert not longest["exhausted"] and longest["points_used"] == 18
    assert all(not B.budget(seq("rrrrAArArAAA"[:i]))["exhausted"] for i in range(13))
    assert not B.budget(seq("ArArrAAAArAA"))["exhausted"]         # 12 attempts, still improving: no longer cut off
    stalled = B.budget(seq("Arrrrr"))
    assert stalled["exhausted"] and stalled["rejected_in_a_row"] == 5 and "in a row" in stalled["exhausted_because"]
    assert not B.budget(seq("Arrrr"))["exhausted"]
    assert B.budget(seq("A" * 24))["exhausted"] and not B.budget(seq("A" * 23))["exhausted"]
    assert B.budget(seq("ArA" * 6))["exhausted"]                  # 24 points


def stub_routability(monkeypatch, usage=lambda db: 30.0):
    """Stand-in for the global-route measurement (routability.py): usage by layout database path."""
    from sta_loop import routability as RB
    m = lambda ws_dir, db, sdc: {"usage_pct": usage(str(db)), "overflow": 0, "log": "x", "seconds": 0.0, "wirelength_um": 1}
    monkeypatch.setattr(RB, "of", m)
    monkeypatch.setattr(RB, "start", lambda ws_dir, st: m(ws_dir, "start", None))


@pytest.fixture
def fake_ws(design, monkeypatch):
    """A workspace on disk plus a stand-in for the physical run: f2/D starts failing hold while a culprit op is in the patch."""
    d, nl = design
    ws = W.WORK / "pytest-blame"
    shutil.rmtree(ws, ignore_errors=True)
    (ws / "runs").mkdir(parents=True)
    sdc = ws / "c.sdc"
    sdc.write_text("create_clock -name clk -period 10 [get_ports clk]\n")
    pre = _report(ws / "runs", "pre", slew=[("i0/A", -0.2), ("i1/A", -0.2)])
    st = {"workspace": str(ws), "sdc": str(sdc), "sdc_original": str(sdc), "top": "t", "eco": [], "proposals": [], "findings": [], "proofs": [],
          "runs": [{"run_id": "pre", "report": pre["report"], "label": "init"}],
          "current": {"netlist": str(d / "n.v"), "spef": "x", "db": str(d / "design.odb"), "seq": 0, "run_id": "pre"}}
    W.save(ws, st)
    state = {"culprits": set(), "calls": [], "hold": [], "quiet_cures": False, "tool_fails_on_call": (), "guard_only": False}

    def attempt(ws_, st_, ops, out, tag, nl0, pre_gate, gate_sdc, label, hold="none", views=None, in_run=False, route0=None):
        out.mkdir(parents=True, exist_ok=True)
        (out / "ops.json").write_text(json.dumps(ops))
        bad = [o for o in ops if B.desc(o) in state["culprits"]]
        state["calls"].append([B.desc(o) for o in ops])
        state["hold"].append(hold)
        bad = bad and not (hold == "all" and state["quiet_cures"])
        if len(state["calls"]) in state["tool_fails_on_call"]:
            raise OpenSTAError("OpenROAD failed (exit 1)\n[ERROR GRT-0232] Routing congestion too high.")
        post = _report(ws / "runs", label, hold=[(F2, -0.0001)] if bad and not state["guard_only"] else [], slew=[("i0/A", -0.2)])
        if state["guard_only"]:   # the culprit makes net q1 violate with the guard band only; the plain estimate stays clean
            _guard(ws / "runs", post, [("i0/A", -0.2)] + ([("g1/A", -0.05), ("g2/A", -0.03)] if bad else []))
        st_["runs"].append({"run_id": label, "report": post["report"], "label": label})
        ph = {"netlist": str(d / "n.v"), "spef": "x", "db": str(out / "design.odb"), "ops_log": [], "log": "x",
              "area_before": {"area_um2": 1.0}, "area_after": {"area_um2": 1.0}}
        return ph, post, eco.gate(pre_gate, post, True, [], nl0, nl0, 0.010), nl0

    monkeypatch.setattr(eco, "_attempt", attempt)
    stub_routability(monkeypatch)
    yield ws, state
    shutil.rmtree(ws, ignore_errors=True)


def test_retry_drops_the_linked_op_and_keeps_the_rest(fake_ws):
    ws, state = fake_ws
    state["culprits"] = {B.desc(SIDE)}
    rec = eco.apply(ws, W.load(ws), FAR[:2] + [SIDE], "t")
    assert rec["accepted"] and rec["operations"] == 2 and rec["auto_trim"]["retries"] == 1
    (dropped,) = rec["auto_trim"]["dropped_ops"]
    assert dropped["instance"] == "g2" and "loads the path to f2/D" in dropped["dropped_because"]
    assert rec["why_rejected_as_submitted"][0]["worst"][0]["endpoint"] == "f2/D"
    assert [a["failed_gates"] for a in rec["auto_trim"]["attempts"]] == [["hold_not_worse"], []]
    assert W.load(ws)["current"]["seq"] == 1 and rec["budget"]["points_used"] == 1


def test_unlinked_failure_is_tried_in_halves_and_the_good_half_is_kept(fake_ws):
    ws, state = fake_ws
    state["culprits"] = {B.desc(FAR[0])}                          # in the first half: first half fails, second half passes
    rec = eco.apply(ws, W.load(ws), FAR, "t")
    # a patch that only inserts cells is placed with the other cells held in place from the start; then one half, then the other
    assert rec["accepted"] and [len(c) for c in state["calls"]] == [4, 2, 2] and state["hold"] == ["all", "all", "all"]
    assert state["calls"][-1] == [B.desc(o) for o in FAR[2:]]
    assert [o["pin"] for o in rec["auto_trim"]["dropped_ops"]] == ["u0/D", "u1/D"]
    assert all("not known to be at fault" in o["dropped_because"] for o in rec["auto_trim"]["dropped_ops"])
    assert rec["why_rejected_as_submitted"][0]["unlinked"] == 1


def test_unlinked_failure_is_first_retried_whole_with_other_cells_held_in_place(fake_ws):
    ws, state = fake_ws
    state["culprits"], state["quiet_cures"] = {B.desc(FAR[0])}, True
    rec = eco.apply(ws, W.load(ws), FAR + [RZ], "t")             # with a resize in it, the neighbours may shift on the first attempt
    assert rec["accepted"] and rec["operations"] == 5 and rec["auto_trim"]["dropped_count"] == 0
    assert state["hold"] == ["none", "all"] and "held in place" in rec["auto_trim"]["attempts"][0]["then"]
    assert rec["auto_trim"]["attempts"][1]["other_cells"] == "held in place"


def test_retry_is_bounded_and_a_rejected_patch_changes_nothing(fake_ws):
    ws, state = fake_ws
    state["culprits"] = {B.desc(o) for o in FAR}
    before = W.load(ws)["current"]
    rec = eco.apply(ws, W.load(ws), FAR, "t")
    assert not rec["accepted"] and len(state["calls"]) == 1 + eco.MAX_RETRIES and rec["auto_trim"]["dropped_count"] == 0
    assert W.load(ws)["current"] == before and rec["budget"]["rejected_in_a_row"] == 1 and rec["budget"]["points_used"] == 2
    state["calls"].clear()
    assert not eco.apply(ws, W.load(ws), FAR, "t", auto_trim=False)["accepted"] and len(state["calls"]) == 1


def test_eco_is_refused_once_the_budget_is_spent(fake_ws):
    ws, state = fake_ws
    st = W.load(ws)
    st["eco"] = [{"accepted": False}] * B.MAX_REJECTED_IN_A_ROW
    with pytest.raises(eco.EcoError, match="budget exhausted: 5 patches in a row were rejected"):
        eco.apply(ws, st, FAR, "t")
    assert state["calls"] == []


def test_a_retry_the_tools_cannot_complete_decides_nothing(fake_ws):
    ws, state = fake_ws
    state["culprits"], state["tool_fails_on_call"] = {B.desc(FAR[3])}, (2,)      # the first half cannot be placed and routed
    rec = eco.apply(ws, W.load(ws), FAR, "t")
    # the other half holds the culprit and is rejected; one of its two operations then passes on the last retry
    assert [len(c) for c in state["calls"]] == [4, 2, 2, 1] and rec["accepted"] and rec["operations"] == 1
    assert "GRT-0232" in rec["auto_trim"]["attempts"][1]["tool_error"] and rec["auto_trim"]["attempts"][1]["then"] == "retried with the other half"
    state["calls"].clear()
    state["culprits"], state["tool_fails_on_call"] = {B.desc(FAR[0])}, (2,)      # the hold-in-place retry itself fails
    rec = eco.apply(ws, W.load(ws), FAR + [RZ], "t")
    assert not rec["accepted"] and rec["operations"] == 5 and rec["gates"]["hold_not_worse"]["pass"] is False
    with pytest.raises(OpenSTAError):                                            # the patch as submitted: a tool error is an error
        state["calls"].clear()
        state["tool_fails_on_call"] = (1,)
        eco.apply(ws, W.load(ws), FAR, "t")


def test_first_attempt_holds_other_cells_only_for_a_patch_that_inserts_cells_and_nothing_else(fake_ws):
    ws, state = fake_ws
    assert eco.apply(ws, W.load(ws), FAR[:2], "t")["auto_trim"]["attempts"][0]["other_cells"] == "held in place"
    assert eco.apply(ws, W.load(ws), FAR[2:] + [RZ], "t")["auto_trim"]["attempts"][0]["other_cells"] == "may be shifted"
    assert state["hold"] == ["all", "none"]


def test_resizes_the_place_and_route_run_measures_over_a_design_rule_are_left_out_before_the_gates(fake_ws, monkeypatch):
    """The in-run check stops a placement and names resizes; the attempt is placed again without them and gated once."""
    ws, state = fake_ws
    d = ws.parent / "pytest-blame-design"
    st = W.load(ws)
    _guard(ws / "runs", W.report_of(st) | {"report": st["runs"][0]["report"]}, [("i0/A", -0.2), ("i1/A", -0.2)])
    monkeypatch.undo()                                             # the real _attempt, with stand-ins for OpenROAD and OpenSTA
    stub_routability(monkeypatch)
    placed = []

    def fake_eco(db, sdc, ops_tcl, out, tag, hold="none", pre_drv=None, guard_scale=1.0):
        text = pathlib.Path(ops_tcl).read_text()
        placed.append((text.count("eco_"), pre_drv is not None, guard_scale))
        (out / "pnr.log").write_text("log")
        if pre_drv is not None and "eco_resize {g2}" in text:      # g2 loads q1, clean before, over the limit once routed
            assert "i0" not in pre_drv["plain"] and pre_drv["plain"] == pre_drv["guard"] == {"b"}
            return {"stopped": True, "over_limit": [{"instance": "g2", "net": "q1", "view": "guard"}], "log": str(out / "pnr.log")}
        return {"netlist": st["current"]["netlist"], "spef": "x", "db": str(out / "design.odb"), "ops_log": [], "log": str(out / "pnr.log"),
                "area_before": {"area_um2": 1.0}, "area_after": {"area_um2": 1.0}}

    def fake_sta(ws_, st_, files, sdc, label):
        post = _guard(ws / "runs", _report(ws / "runs", label, slew=[("i0/A", -0.2)]), [("i0/A", -0.2)])
        st_["runs"].append({"run_id": label, "report": post["report"], "label": label})
        return post

    monkeypatch.setattr(phys, "eco", fake_eco)
    monkeypatch.setattr(eco, "rel", str)
    monkeypatch.setattr(W, "sta", fake_sta)
    rec = eco.apply(ws, st, FAR[:2] + [SIDE, RZ], "t")
    assert placed == [(4, True, R.DRV_GUARD_CAP_SCALE), (3, True, R.DRV_GUARD_CAP_SCALE)]      # placed twice, timed and gated once
    assert rec["accepted"] and rec["operations"] == 3 and rec["auto_trim"]["retries"] == 0 and rec["why_rejected_as_submitted"] is None
    assert rec["auto_trim"]["left_out_in_run"] == 1 and rec["auto_trim"]["attempts"][0]["left_out_in_run"] == 1
    (dropped,) = rec["auto_trim"]["dropped_ops"]
    assert dropped["instance"] == "g2" and "left out inside the attempt, before the gates" in dropped["dropped_because"]
    assert dropped["upstream_nets"] == ["q1"] and "f1/Q" in dropped["upstream_drivers"][0] and "guard band" in dropped["dropped_because"]
    assert json.loads(pathlib.Path(rec["ops"]).read_text()) == FAR[:2] + [RZ] and rec["budget"]["points_used"] == 1
    # with --no-trim nothing is checked in the run and nothing is left out
    placed.clear()
    eco.apply(ws, W.load(ws), FAR[2:] + [SIDE], "t", auto_trim=False)
    assert placed == [(3, False, R.DRV_GUARD_CAP_SCALE)]


def test_a_failure_seen_only_in_the_guard_band_names_the_net_and_links_the_op(design):
    d, nl = design
    pre = _guard(d, _report(d, "pre", slew=[("i0/A", -0.2)]), [("i0/A", -0.2), ("i1/A", -0.1)])
    post = _guard(d, _report(d, "post", slew=[("i0/A", -0.2)]), [("i0/A", -0.2), ("g1/A", -0.05), ("g2/A", -0.03)])
    g = _gates(pre, post, nl)
    drv = g["no_new_design_rule_violations"]
    assert not drv["pass"] and drv["violating_pins"] == [1, 1] and drv["guard_band"]["newly_violating_nets"] == ["q1"]
    (row,) = B.offenders(pre, post, g, nl, nl)["no_new_design_rule_violations"]
    assert row["net"] == "q1" and row["view"] == B.GUARD and row["violating_pins"] == [0, 2] and row["fanout"] == 2
    assert row["worst_pin"] == {"pin": "g1/A", "check": "max_slew", "value": 1.55, "limit": 1.5, "slack": -0.05} and row["driver"].startswith("f1/Q")
    offs = B.offenders(pre, post, g, nl, nl)
    blame, split = B.plan(g, offs, [SIDE] + FAR, nl)
    assert list(blame) == [0] and not split and blame[0][0] == {"link": "loads", "gate": "no_new_design_rule_violations", "what": "q1", "driver": row["driver"]}
    assert B.explain(offs, [SIDE] + FAR)[0]["worst"][0]["ops_loading_it"] == [B.desc(SIDE)]
    assert B.plan(g, offs, [SIDE, ON], nl) == ({}, True)          # every op linked: no subset to single out, the caller may try halves
    # a net that newly violates in both views is one offender, naming both
    post2 = _guard(d, _report(d, "post2", slew=[("i0/A", -0.2), ("g1/A", -0.01)]), [("i0/A", -0.2), ("g1/A", -0.05), ("g2/A", -0.03)])
    (row,) = B.offenders(pre, post2, _gates(pre, post2, nl), nl, nl)["no_new_design_rule_violations"]
    assert row["view"] == f"{B.ESTIMATE} and {B.GUARD}" and row["violating_pins"] == [0, 1] and row["in_guard_band"]["violating_pins"] == [0, 2]


def test_a_failure_seen_only_in_the_flagged_view_names_its_endpoints(design):
    d, nl = design
    pre, post = _report(d, "pre"), _report(d, "post")                      # base view: nothing fails before or after
    fpre, fpost = _report(d, "fpre", setup=[(F2, -1.0)]), _report(d, "fpost", setup=[(F2, -1.5)], hold=[(F2 | {"endpoint": "f3/D"}, -0.01)])
    run_gate = lambda a, b: eco.gate(a, b, True, [], nl, nl, 0.010)
    x = {"active": True, "aside": set(), "pre": fpre}
    g = view.combine(run_gate, run_gate(pre, post), x, {}, pre, post, fpost)["gates"] | {"something_improves": {"pass": True}}
    assert not g["setup_not_worse"]["pass"] and not g["hold_not_worse"]["pass"] and g["setup_not_worse"]["failing_endpoints"] == [0, 0]
    assert B.offenders(pre, post, g, nl, nl) == {"setup_not_worse": [], "hold_not_worse": [], }   # the base view alone explains nothing
    offs = B.offenders(pre, post, g, nl, nl, x)
    (s,), (h,) = offs["setup_not_worse"], offs["hold_not_worse"]
    assert (s["endpoint"], s["view"], s["kind"], s["slack_before_ns"], s["slack_after_ns"]) == ("f2/D", B.FLAGGED, "slipped", -1.0, -1.5)
    assert (h["endpoint"], h["view"], h["kind"], h["slack_before_ns"]) == ("f3/D", B.FLAGGED, "started_failing", None)
    blame, split = B.plan(g, offs, [ON] + FAR, nl)
    assert list(blame) == [0] and not split and {b["gate"] for b in blame[0]} == {"setup_not_worse", "hold_not_worse"}
    # a view the gate passed in contributes nothing: a base-view slip inside the tolerance is not an offender of a flagged-view failure
    pre2, post2 = _report(d, "pre2", setup=[(F2 | {"endpoint": "u0/D"}, -0.500)]), _report(d, "post2", setup=[(F2 | {"endpoint": "u0/D"}, -0.505)])
    g = view.combine(run_gate, run_gate(pre2, post2), x, {}, pre2, post2, fpost)["gates"]
    assert [r["endpoint"] for r in B.offenders(pre2, post2, g, nl, nl, x)["setup_not_worse"]] == ["f2/D"]


def test_set_aside_endpoints_over_their_budget_are_named(design):
    d, nl = design
    A = F2 | {"endpoint": "u0/D"}
    pre, post = _report(d, "pre", setup=[(A, -1.0)]), _report(d, "post", setup=[(A, -1.9)])
    fpre, fpost = _report(d, "fpre"), _report(d, "fpost")
    run_gate = lambda a, b: eco.gate(a, b, True, [], nl, nl, 0.010)
    x = {"active": True, "aside": {"u0/D"}, "pre": fpre}
    g = view.combine(run_gate, run_gate(pre, post), x, {}, pre, post, fpost)["gates"]
    assert not g["setup_not_worse"]["pass"] and not g["setup_not_worse"]["set_aside"]["pass"]
    (row,) = B.offenders(pre, post, g, nl, nl, x)["setup_not_worse"]
    assert (row["endpoint"], row["view"], row["kind"]) == ("u0/D", B.ASIDE, "set_aside_slipped_over_budget")


def test_retry_after_a_guard_band_failure_drops_only_the_linked_op(fake_ws):
    ws, state = fake_ws
    st = W.load(ws)
    _guard(ws / "runs", W.report_of(st) | {"report": st["runs"][0]["report"]}, [(f"i{i}/A", -0.2) for i in range(4)])
    state["culprits"], state["guard_only"] = {B.desc(SIDE)}, True
    rec = eco.apply(ws, st, FAR + [SIDE], "t")
    assert rec["accepted"] and rec["operations"] == 4 and [len(c) for c in state["calls"]] == [5, 4]      # not halved: 4 of 5 kept
    (dropped,) = rec["auto_trim"]["dropped_ops"]
    assert dropped["instance"] == "g2" and "loads net q1" in dropped["dropped_because"] and dropped["upstream_nets"] == ["q1"]
    (why,) = rec["why_rejected_as_submitted"]
    assert why["offenders"] == 1 and why["unlinked"] == 0 and why["worst"][0]["net"] == "q1" and why["worst"][0]["view"] == B.GUARD
    assert rec["auto_trim"]["attempts"][0]["then"] == "retried without 1 operation(s) linked to the failure"
    # the record and the result say where the design in force is: the retry, not the patch as submitted
    assert rec["current_netlist"] == W.load(ws)["current"]["netlist"] and "is the retry that passed" in rec["current_netlist_note"]


def test_a_name_the_tool_cannot_resolve_is_refused_before_anything_runs(fake_ws, monkeypatch):
    ws, state = fake_ws
    monkeypatch.undo()                                             # the real _attempt, with a stand-in for the OpenROAD run
    stub_routability(monkeypatch)
    def unresolved(db, sdc, ops_tcl, out, tag, hold="none", pre_drv=None, guard_scale=1.0):
        raise phys.Unresolved("buffer_net d[3]: net not found")
    monkeypatch.setattr(phys, "eco", unresolved)
    before = W.load(ws)
    with pytest.raises(eco.EcoError, match=r"refused before it was applied .*no budget cost.*d\[3\]: net not found"):
        eco.apply(ws, W.load(ws), FAR[:1], "t")
    assert W.load(ws) == before and not (ws / "eco" / "E01").exists()            # no record, no budget point, nothing left behind


# ---- H3: routability gate (global-route usage) ----

def test_routability_gate_numbers():
    from sta_loop import routability as RB
    s, b = {"usage_pct": 30.0}, {"usage_pct": 31.0, "overflow": 0, "log": "a"}
    a = lambda u: {"usage_pct": u, "overflow": 0, "log": "b"}
    lim = 30.0 + RB.ROUTE_USAGE_RISE_PCT
    assert RB.gate(s, b, a(lim))["pass"] and not RB.gate(s, b, a(lim + 0.01))["pass"]
    over = {"usage_pct": lim + 1, "overflow": 0, "log": "a"}                      # a design already above the limit
    assert RB.gate(s, over, a(lim + 0.5))["pass"] and not RB.gate(s, over, a(lim + 1.01))["pass"]
    log = ("Total           177005         56404           31.87%             0 /  0 /  0\n"
           "met1             55199         22065           39.97%             0 /  0 /  0\n[INFO GRT-0018] Total wirelength: 541215 um\n")
    p = RB.parse(log)
    assert (p["usage_pct"], p["overflow"], p["usage_pct_by_layer"]["met1"], p["wirelength_um"]) == (31.87, 0, 39.97, 541215)


def test_a_patch_over_the_routability_limit_is_tried_in_halves(fake_ws, monkeypatch):
    """Usage grows with the number of operations placed (stand-in): the whole patch is over the limit and is rejected by
    the routability gate alone; a half within the limit is kept, the other half is left out (to submit again)."""
    from sta_loop import routability as RB
    ws, state = fake_ws
    monkeypatch.undo()
    st = W.load(ws)

    def fake_eco(db, sdc, ops_tcl, out, tag, hold="none", pre_drv=None, guard_scale=1.0):
        (out / "pnr.log").write_text("log")
        return {"netlist": st["current"]["netlist"], "spef": "x", "db": str(out / "design.odb"), "ops_log": [], "log": str(out / "pnr.log"),
                "area_before": {"area_um2": 1.0}, "area_after": {"area_um2": 1.0}}

    def fake_sta(ws_, st_, files, sdc, label):
        post = _report(ws / "runs", label, slew=[("i0/A", -0.2)])
        st_["runs"].append({"run_id": label, "report": post["report"], "label": label})
        return post
    n_ops = lambda db: 0 if not db.endswith("design.odb") or "eco" not in db else len(json.loads((pathlib.Path(db).parent / "ops.json").read_text()))
    stub_routability(monkeypatch, usage=lambda db: 30.0 + 1.0 * n_ops(db))
    monkeypatch.setattr(phys, "eco", fake_eco)
    monkeypatch.setattr(eco, "rel", str)
    monkeypatch.setattr(W, "sta", fake_sta)
    rec = eco.apply(ws, st, FAR, "t")                                            # 4 inserted cells: usage 34 > limit 33
    att = rec["auto_trim"]["attempts"]
    assert att[0]["failed_gates"] == ["routability_not_worse"] and att[0]["then"].endswith("(halves)")
    assert rec["accepted"] and rec["operations"] == 2 and rec["routability"]["usage_pct"] == [30.0, 32.0] and rec["routability"]["limit_pct"] == 33.0
    assert len(rec["auto_trim"]["dropped_ops"]) == 2 and "halves" in rec["auto_trim"]["dropped_ops"][0]["dropped_because"]
    why = next(w for w in rec["why_rejected_as_submitted"] if w["gate"] == "routability_not_worse")
    assert why["usage_pct"] == [30.0, 34.0] and why["operations_inserting_cells"] == 4
