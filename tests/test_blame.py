"""Rejection account, op attribution, bounded retry and the attempt budget. No Docker: recorded-style reports, a fake physical run."""
import json
import shutil

import pytest

from sta_loop import blame as B, eco, netlist as N, ws as W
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
    state = {"culprits": set(), "calls": [], "hold": [], "quiet_cures": False, "tool_fails_on_call": ()}

    def attempt(ws_, st_, ops, out, tag, nl0, pre_gate, gate_sdc, label, hold="none", views=None):
        out.mkdir(parents=True, exist_ok=True)
        (out / "ops.json").write_text(json.dumps(ops))
        bad = [o for o in ops if B.desc(o) in state["culprits"]]
        state["calls"].append([B.desc(o) for o in ops])
        state["hold"].append(hold)
        bad = bad and not (hold == "all" and state["quiet_cures"])
        if len(state["calls"]) in state["tool_fails_on_call"]:
            raise OpenSTAError("OpenROAD failed (exit 1)\n[ERROR GRT-0232] Routing congestion too high.")
        post = _report(ws / "runs", label, hold=[(F2, -0.0001)] if bad else [], slew=[("i0/A", -0.2)])
        st_["runs"].append({"run_id": label, "report": post["report"], "label": label})
        ph = {"netlist": str(d / "n.v"), "spef": "x", "db": str(out / "design.odb"), "ops_log": [], "log": "x",
              "area_before": {"area_um2": 1.0}, "area_after": {"area_um2": 1.0}}
        return ph, post, eco.gate(pre_gate, post, True, [], nl0, nl0, 0.010), nl0

    monkeypatch.setattr(eco, "_attempt", attempt)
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
    # the whole patch again with the other cells held in place, then one half, then the other
    assert rec["accepted"] and [len(c) for c in state["calls"]] == [4, 4, 2, 2] and state["hold"] == ["none", "all", "all", "all"]
    assert state["calls"][-1] == [B.desc(o) for o in FAR[2:]]
    assert [o["pin"] for o in rec["auto_trim"]["dropped_ops"]] == ["u0/D", "u1/D"]
    assert all("not known to be at fault" in o["dropped_because"] for o in rec["auto_trim"]["dropped_ops"])
    assert rec["why_rejected_as_submitted"][0]["unlinked"] == 1


def test_unlinked_failure_is_first_retried_whole_with_other_cells_held_in_place(fake_ws):
    ws, state = fake_ws
    state["culprits"], state["quiet_cures"] = {B.desc(FAR[0])}, True
    rec = eco.apply(ws, W.load(ws), FAR, "t")
    assert rec["accepted"] and rec["operations"] == 4 and rec["auto_trim"]["dropped_count"] == 0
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
    state["culprits"], state["tool_fails_on_call"] = {B.desc(FAR[3])}, (3,)      # the first half cannot be placed and routed
    before = W.load(ws)["current"]
    rec = eco.apply(ws, W.load(ws), FAR, "t")
    assert [len(c) for c in state["calls"]] == [4, 4, 2, 2] and not rec["accepted"]          # second half holds the culprit
    assert "GRT-0232" in rec["auto_trim"]["attempts"][2]["tool_error"] and W.load(ws)["current"] == before
    state["calls"].clear()
    state["culprits"], state["tool_fails_on_call"] = {B.desc(FAR[0])}, (2,)      # the hold-in-place retry itself fails
    rec = eco.apply(ws, W.load(ws), FAR, "t")
    assert not rec["accepted"] and rec["operations"] == 4 and rec["gates"]["hold_not_worse"]["pass"] is False
    with pytest.raises(OpenSTAError):                                            # the patch as submitted: a tool error is an error
        state["calls"].clear()
        state["tool_fails_on_call"] = (1,)
        eco.apply(ws, W.load(ws), FAR, "t")
