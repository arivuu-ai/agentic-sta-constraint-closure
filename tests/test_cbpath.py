"""ECO operations on constraint-bug paths: which are left out, which are allowed with a mark, and how the scorer sees them.
No Docker: the toy netlist, recorded-style reports and the stand-in physical run of test_blame."""
import json

import pytest

from sta_loop import blame as B, cbpath as C, eco, ledger, ws as W
from test_blame import F2, FAR, NETLIST, ON, P, SIDE, _guard, _report, design, fake_ws  # noqa: F401  (fixtures)
from test_loop import _finding, _view_ws

# b -> g1 -> f2: a path from an input port; f1 -> g1 -> f2 (F2) shares g1 and net n1 with it
PORT = {"endpoint": "f2/D", "startpoint": "b", "check": "setup", "launch_clock": "clk", "capture_clock": "clk",
        "stages": [{"pin": "b", "net": None}, {"pin": "g1/B", "net": "b"}, {"pin": "g1/Y", "net": "n1"}, {"pin": "f2/D", "net": "n1"}]}
OTHER = F2 | {"endpoint": "f3/D", "check": "setup", "stages": [{"pin": "f1/Q", "net": "q1"}, {"pin": "g2/A", "net": "q1"}, {"pin": "g2/Y", "net": "n2"}, {"pin": "f3/D", "net": "n2"}]}
REP_N1 = {"op": "repeater", "net": "n1"}
BUF_Q1 = {"op": "buffer_net", "net": "q1", "max_fanout": 2}
HOLD_F2 = {"op": "hold_delay", "pin": "f2/D"}
SETUP_F2 = F2 | {"check": "setup"}


def _x(pre, explained):
    return {"active": True, "run_id": explained["run_id"], "in_force_run_id": pre["run_id"], "sdc": "x.sdc", "pending_proposals": ["P01"],
            "from_findings": [], "not_used": []} | C.split(pre, explained)


def test_only_endpoints_that_pass_in_the_explained_view_make_a_constraint_bug_path(design):
    d, _ = design
    pre = _report(d, "pre", setup=[(PORT, -1.0), (OTHER, -0.5)], hold=[(F2 | {"endpoint": "f3/D"}, -0.1)])
    s = C.split(pre, _report(d, "exp", setup=[(OTHER, -0.5)]))
    assert s["endpoints"] == {"setup": 1, "hold": 1}
    assert set(s["bug"]["cells"]) == {"g1", "f2", "f1"} and "b" in s["bug"]["nets"] and "f2/D" in s["bug"]["pins"]
    assert set(s["open"]["cells"]) == {"f1", "g2", "f3"} and not s["open_hold_endpoints"]
    # an endpoint that still fails in the explained view is not explained, however much its slack moved
    assert C.split(pre, _report(d, "exp2", setup=[(PORT, -0.1), (OTHER, -0.5)]))["endpoints"]["setup"] == 0


def test_op_on_a_constraint_bug_path_is_left_out_unless_its_net_violates_or_it_shares_an_open_path(design):
    d, nl = design
    pre = _guard(d, _report(d, "pre", setup=[(SETUP_F2, -1.0), (OTHER, -0.5)]), [("i0/A", -0.2)])    # the violating net is not on the path
    exp = _report(d, "exp", setup=[(OTHER, -0.5)])
    ops = [ON, SIDE, BUF_Q1, HOLD_F2, FAR[0], {"op": "resize", "instance": "f1", "cell": P + "dfxtp_2"}, REP_N1]
    keep, left, marked = C.screen(_x(pre, exp), ops, nl, pre)
    # g1 drives n1 (clean) and is on no open path; a delay cell at the constraint-bug endpoint fixes no design rule
    assert [(o["op"], o.get("instance") or o.get("pin") or o.get("net")) for o in left] == [("resize", "g1"), ("hold_delay", "f2/D"), ("repeater", "n1")]
    assert "no max-slew / max-capacitance violation" in left[0]["left_out_because"] and left[0]["constraint_bug_endpoints"] == ["f2/D"]
    assert keep == [1, 2, 4, 5]
    # q1 and f1 are also on the open path to f3/D; g2 and u0 are on no constraint-bug path and carry no mark
    assert [(m.get("net") or m.get("instance"), m["marked"]) for m in marked] == [("q1", C.MARK_OPEN), ("f1", C.MARK_OPEN)]
    assert marked[0]["still_failing_endpoints"] == ["f3/D"]
    # the same operations are design-rule fixes once the net they act on violates in the current drv view
    pre2 = _guard(d, _report(d, "pre2", setup=[(SETUP_F2, -1.0)]), [("f2/D", -0.1)])
    keep, left, marked = C.screen(_x(pre2, _report(d, "exp2")), [ON, HOLD_F2, REP_N1], nl, pre2)
    assert keep == [0, 2] and [m["marked"] for m in marked] == [C.MARK_DRV] * 2 and len(left) == 1
    assert marked[0]["violating_net"] == "n1" and marked[0]["max_slew_pins"] == 1
    # a delay cell is allowed on a pin that is itself a hold endpoint still failing in the explained view
    exp3 = _report(d, "exp3", hold=[(F2, -0.05)])
    keep, left, marked = C.screen(_x(pre2, exp3), [HOLD_F2], nl, pre2)
    assert keep == [0] and not left and marked[0]["marked"] == C.MARK_OPEN
    # no evidence, nothing screened
    assert C.screen({"active": False}, ops, nl, pre) == (list(range(len(ops))), [], [])


def test_explained_view_changes_come_only_from_cited_what_if_runs_of_constraint_bug_findings(tmp_path, monkeypatch):
    sub = lambda i, t: (lambda b: b[:i] + [t] + b[i + 1:])
    idly = "set_input_delay [expr {0.30 * $P}] -clock clk [get_ports {a b[3]}]"
    grp = "set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks slow]"
    st, _ = _view_ws(tmp_path, monkeypatch, {
        "idly": sub(4, idly), "idly2": sub(4, idly.replace("0.30", "0.50")), "add": lambda b: b + [grp], "drop": lambda b: b[:6],
        "mcp2": sub(6, "set_multicycle_path 2 -setup -from [get_cells x*] -to [get_cells y*]")})
    monkeypatch.setattr(C, "ROOT", tmp_path)
    ch = lambda fs: C.changes(st | {"findings": fs})
    c = ch([_finding(1, "constraint_bug_protected", ["idly", "add"]), _finding(2, "constraint_bug", ["idly2", "drop", "mcp2", "nope"])])
    assert list(c["replace"].values()) == [idly] and c["add"] == [grp]                    # the first cited value is kept
    assert [u["finding"] for u in c["from_findings"]] == ["F01", "F01"]
    assert sorted(n["what_if_run"] for n in c["not_used"]) == ["drop", "idly2", "mcp2"]   # dropped lines and exception edits are never used
    for cls in ("real_violation", "unjustified_exception", "design_rule"):
        assert not ch([_finding(1, cls, ["idly", "add"])])["from_findings"]
    # the view text: the replaced value in place, the added line once, the in-force file untouched
    monkeypatch.setattr(C.V.W, "path", lambda ws: tmp_path / "w")
    text = C.V._write("w", st, "explained", c["replace"], set(), c["add"] + c["add"]).read_text()
    assert idly in text and text.count(grp) == 1 and "0.90" not in text and "0.90" in (tmp_path / "c.sdc").read_text()
    assert C.V._write("w", st, "explained", c["replace"], set(), []).read_text() == C.V._write("w", st, "set_aside", c["replace"], set()).read_text()


SLEW = [("i0/A", -0.2), ("i1/A", -0.2), ("f2/D", -0.1)]              # net n1 (driven by g1) violates max slew


def _evidence(monkeypatch, ws, setup):
    """Stand-in for cbpath.prepare: the current run with `setup` failing in force and nothing failing in the explained view."""
    def prepare(ws_, st, files, pre, pre_gate, gate_sdc, pending, eid):
        mine = _guard(ws / "runs", _report(ws / "runs", f"inforce-{eid}", setup=setup, slew=SLEW), SLEW)
        _report(ws / "runs", f"clean-{eid}", setup=setup, slew=SLEW[:2])
        return _x(mine, _report(ws / "runs", f"explained-{eid}"))
    monkeypatch.setattr(C, "prepare", prepare)


def test_eco_leaves_out_the_unjustified_op_marks_the_design_rule_fix_and_reports_both(fake_ws, monkeypatch):
    ws, state = fake_ws
    _evidence(monkeypatch, ws, [(PORT, -1.0)])
    row = lambda pin, slack: {"pin": pin, "limit": 1.5, "value": round(1.5 - slack, 4), "slack": slack}
    (ws / "runs" / "pre-drv.json").write_text(json.dumps({"max_slew": [row(*x) for x in SLEW], "max_capacitance": [], "max_fanout": []}))
    st = W.load(ws)
    st["baseline"] = dict(st["current"])
    rec = eco.apply(ws, st, [HOLD_F2, ON, FAR[0]], "t")
    c = rec["constraint_bug_paths"]
    assert rec["accepted"] and rec["operations"] == 2 and state["calls"] == [[B.desc(ON), B.desc(FAR[0])]]   # the delay cell was never run
    assert c["left_out_count"] == 1 and c["left_out"][0]["pin"] == "f2/D" and rec["budget"]["points_used"] == 1
    assert c["allowed_marked_count"] == {C.MARK_DRV: 1, C.MARK_OPEN: 0} and c["allowed_marked"][0]["instance"] == "g1" and c["allowed_marked_applied"]
    both = json.loads((ws / "eco" / "E01" / "constraint_bug_path_ops.json").read_text())
    assert len(both["left_out"]) == 1 and len(both["allowed_marked"]) == 1
    (r,) = C.summary(W.load(ws))["eco"]
    assert (r["eco"], r["left_out"], r["allowed_marked"][C.MARK_DRV]) == ("E01", 1, 1) and r["left_out_ops"][0]["pin"] == "f2/D"
    # a patch with nothing left is refused: no record, no budget cost
    with pytest.raises(eco.EcoError, match="no budget cost"):
        eco.apply(ws, W.load(ws), [HOLD_F2], "t")
    st = W.load(ws)
    assert len(st["eco"]) == 1 and B.budget(st["eco"])["points_used"] == 1 and len(state["calls"]) == 1

    # The scorer: all four op kinds, on the paths the key says fail because of a seeded constraint fault, by category.
    from bench import score
    seeded = ["aes_wrong_input_delay"]                               # its paths start at an input port
    bug, rest = score._key_paths({"corners": {"ss": {"violators": {"setup": [PORT, OTHER]}}, "ff": {"violators": {"hold": []}}}}, seeded)
    assert [p["endpoint"] for p in bug] == ["f2/D"] and [p["endpoint"] for p in rest] == ["f3/D"]
    st["runs"] += [{"run_id": f"{k}-E01", "report": str(ws / "runs" / f"{k}-E01.json"), "label": "x"} for k in ("inforce", "clean")]
    st["eco"][0]["pre_run_id"] = "inforce-E01"
    (r,) = score._ops_on_constraint_paths(st, seeded)
    assert (r["op"], r["target"], r["category"]) == ("resize", "g1", "marked_design_rule_fix")
    # the same design from a tool that marked nothing: the scorer's own check of the net separates the kinds
    st["eco"][0].pop("constraint_bug_paths")
    (ws / "eco" / "E01" / "ops.json").write_text(json.dumps([ON, REP_N1, HOLD_F2, {"op": "buffer_net", "net": "n1"}, SIDE]))
    cats = lambda: {(r["op"], r["target"]): r["category"] for r in score._ops_on_constraint_paths(st, seeded)}
    assert cats() == {("resize", "g1"): "unmarked_design_rule_fix", ("repeater", "n1"): "unmarked_design_rule_fix",
                      ("hold_delay", "f2/D"): "unjustified", ("buffer_net", "n1"): "unmarked_design_rule_fix"}
    st["eco"][0]["pre_run_id"] = "clean-E01"                         # n1 did not violate: nothing justifies any of them
    assert set(cats().values()) == {"unjustified"} and len(cats()) == 4
    assert not score._ops_on_constraint_paths(st, [])                # no seeded constraint fault: no guarded path


def test_an_eco_accepted_before_its_constraint_finding_is_screened_after_the_fact(design):
    d, nl = design
    # before E01: the port path to f2/D and the path to f3/D fail; net m0 violates a design rule
    pre = _guard(d, _report(d, "pre", setup=[(PORT, -1.0), (OTHER, -0.5)]), [("u0/D", -0.2)])
    ops = d / "ops.json"
    # g1, n1 and b are on the port path only; q1 is on the f3 path only; m0 is on neither
    ops.write_text(json.dumps([ON, REP_N1, {"op": "buffer_net", "net": "b", "max_fanout": 2}, BUF_Q1, {"op": "repeater", "net": "m0"}]))
    said = {"P01": {"setup": {"endpoints": 1, "names": ["f2/D"]}, "hold": {"endpoints": 0, "names": []}}}
    st = {"baseline": {"netlist": str(d / "n.v")}, "runs": [{"run_id": "pre", "report": pre["report"], "label": "init"}],
          "eco": [{"id": "E01", "accepted": True, "time": "2026-01-01T10:00:00", "pre_run_id": "pre", "ops": str(ops)},
                  {"id": "E02", "accepted": False, "time": "2026-01-01T10:10:00", "pre_run_id": "pre", "ops": str(ops)}],
          "findings": [{"id": "F01", "class": "constraint_bug", "time": "2026-01-01T11:00:00", "explained_by_proposals": said}]}
    (row,) = ledger._eco_before_explanation(st)
    s = row["screened_after_the_fact"]
    assert row["eco"] == "E01" and row["explained_later_by_findings"] == ["F01"] and row["operations_on_these_paths"] == 3
    # g1 and the repeater on n1 speed up nothing but the constraint-bug path; net b has loads i0..i3 whose nets are not
    # on it, but b itself is on that path only and is clean: left out as well
    assert [(o["op"], o.get("instance") or o.get("net")) for o in s["would_have_been_left_out_ops"]] == [("resize", "g1"), ("repeater", "n1"), ("buffer_net", "b")]
    assert s["would_have_been_left_out"] == 3 and s["design_rule_fix"] == 0 and s["shared_with_a_path_no_constraint_finding_explains"] == 0
    # a finding recorded BEFORE the ECO was the evidence the rule used when the patch ran: nothing to screen afterwards
    st["findings"][0]["time"] = "2026-01-01T09:00:00"
    assert ledger._eco_before_explanation(st) == []
    # the same operation is a design-rule fix when its net violated before the ECO
    st["findings"][0]["time"] = "2026-01-01T11:00:00"
    pre2 = _guard(d, _report(d, "pre", setup=[(PORT, -1.0), (OTHER, -0.5)]), [("f2/D", -0.1)])
    (row,) = ledger._eco_before_explanation(st)
    assert row["screened_after_the_fact"]["design_rule_fix"] == 2 and row["screened_after_the_fact"]["would_have_been_left_out"] == 1
