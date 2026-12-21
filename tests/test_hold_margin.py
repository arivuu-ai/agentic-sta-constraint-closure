"""Hold routing margin: the stricter hold view (run.HOLD_ROUTE_MARGIN_NS). No Docker: recorded-style reports."""
import json

import pytest

from sta_loop import blame as B, cluster, eco, ledger, netlist as N, run as R, ws as W
from sta_loop.paths import CORNERS, ROOT

M = R.HOLD_ROUTE_MARGIN_NS
VIEW = R.HOLD_MARGIN_VIEW


def _path(end, slack):
    return {"endpoint": end, "startpoint": "l_reg/Q", "slack_ns": slack, "group": "clk", "launch_clock": "clk", "capture_clock": "clk",
            "depth": 1, "arrival_ns": 0.3, "required_ns": 0.3 - slack, "stages": [{"pin": q, "net": "n_" + end[0], "cell": None, "delay_ns": None, "load_pf": None} for q in ("l_reg/Q", end)]}


def _rep(hold: dict, margin=True, rid="r"):
    """A report with the given hold slacks (endpoint -> ns); only those below the margin are listed, as OpenSTA does."""
    fail = sorted((_path(e, s) for e, s in hold.items() if s < 0), key=lambda p: p["slack_ns"])
    band = sorted((_path(e, s) for e, s in hold.items() if 0 <= s < M), key=lambda p: p["slack_ns"])
    wns = min([p["slack_ns"] for p in fail] + [0.0])
    ff = {"hold": {"wns_ns": wns, "tns_ns": sum(p["slack_ns"] for p in fail), "worst_slack_ns": min(hold.values(), default=1.0),
                   "failing_endpoints": len(fail), "failing_by_group": {}}, "violators": {"setup": [], "hold": fail}}
    if margin:
        ff["hold_margin"] = {"required_slack_ns": M, "view": VIEW, "endpoints_below_margin": len(fail) + len(band), "of_which_failing": len(fail),
                             "worst_slack_ns": min([p["slack_ns"] for p in fail + band], default=None), "passing_below_margin": band}
    ss = {"setup": {"wns_ns": 0.0, "tns_ns": 0.0, "worst_slack_ns": 1.0, "failing_endpoints": 0, "failing_by_group": {}},
          "violators": {"setup": [], "hold": []}, "drv": {k: {"violating_pins": 0} for k in R.DRV_SECTIONS.values()}, "check_setup": [], "warnings": []}
    return {"run_id": rid, "corners": {"ss": ss, "ff": ff}}


@pytest.fixture
def gate(monkeypatch):
    monkeypatch.setattr(eco, "_drv_pins", lambda r: set())
    monkeypatch.setattr(eco, "_drv_nets", lambda r, n: {})
    nl = N.Netlist()
    return lambda pre, post: eco.gate(pre, post, True, [], nl, nl, 0.0)


def test_the_margin_report_is_asked_for_only_at_the_hold_corner_of_a_guarded_run():
    args = (ROOT / "n.v", ROOT / "c.sdc", CORNERS["ff"], ROOT / "o", 3, ROOT / "p.spef")
    plain, guarded = R.build_tcl(*args), R.build_tcl(*args, hold_margin=M)
    assert "margin_min.json" not in plain
    line = [ln for ln in guarded.splitlines() if "margin_min.json" in ln]
    assert line == [f"report_checks -path_delay min -slack_max {M} -group_path_count 1000000 -format json -digits 6 > o/margin_min.json"]
    assert [ln for ln in guarded.splitlines() if ln not in line] == plain.splitlines()   # nothing else changes: constraints and timing are untouched
    assert 0.0 < M < 0.1 and str(M) in VIEW


def test_headline_and_below_margin_list():
    rep = _rep({"a_reg/D": -0.010, "b_reg/D": 0.005, "c_reg/D": M + 0.001})
    assert [p["endpoint"] for p in R.below_hold_margin(rep)] == ["a_reg/D", "b_reg/D"]
    h = R.headline(rep)
    assert h["hold"]["failing_endpoints"] == 1                                  # the hold numbers against zero are unchanged
    assert h["hold_margin"] == {"required_slack_ns": M, "endpoints_below_margin": 2, "of_which_failing": 1, "worst_slack_ns": -0.010, "view": VIEW, "corner": "ff"}
    old = _rep({"a_reg/D": -0.010}, margin=False)
    assert R.below_hold_margin(old) is None and "hold_margin" not in R.headline(old)


def test_gate_4_also_holds_with_the_margin_as_the_required_slack(gate):
    pre = _rep({"a_reg/D": -0.050, "b_reg/D": 0.005})
    # an endpoint that had the margin loses it without failing: rejected, although hold against zero is not worse
    g = gate(pre, _rep({"a_reg/D": -0.050, "b_reg/D": 0.005, "c_reg/D": M - 0.001}))
    hold = g["gates"]["hold_not_worse"]
    assert not g["accepted"] and not hold["pass"] and hold["new_violating_endpoints"] == [] and hold["wns_ns"] == [-0.05, -0.05]
    assert hold["routing_margin"]["newly_below_margin"] == ["c_reg/D"] and hold["routing_margin"]["endpoints_below_margin"] == [2, 3]
    # the worst endpoint below the margin gets worse while still passing against zero: rejected
    pre2 = _rep({"b_reg/D": 0.020})
    g = gate(pre2, _rep({"b_reg/D": 0.015}))
    assert not g["gates"]["hold_not_worse"]["pass"] and g["gates"]["hold_not_worse"]["routing_margin"]["worst_slack_ns"] == [0.020, 0.015]
    # an endpoint already below the margin may not get worse either, even when it is not the worst one: no tolerance
    g = gate(pre, _rep({"a_reg/D": -0.050, "b_reg/D": 0.003}))
    assert not g["gates"]["hold_not_worse"]["pass"] and g["gates"]["hold_not_worse"]["routing_margin"]["got_worse_count"] == 1
    # nor a failing endpoint that is not the worst (hold against zero)
    g = gate(_rep({"a_reg/D": -0.050, "b_reg/D": -0.005}), _rep({"a_reg/D": -0.050, "b_reg/D": -0.020}))
    assert not g["gates"]["hold_not_worse"]["pass"] and g["gates"]["hold_not_worse"]["failing_endpoints_that_got_worse"][0]["endpoint"] == "b_reg/D"
    assert gate(pre, _rep({"a_reg/D": -0.050, "b_reg/D": 0.006}))["gates"]["hold_not_worse"]["pass"]
    # lifting endpoints that pass against zero over the margin is an improvement (gate 3), with hold WNS and TNS unchanged
    g = gate(pre2, _rep({"b_reg/D": M + 0.010}))
    assert g["accepted"] and g["gates"]["hold_not_worse"]["wns_ns"] == [0.0, 0.0]
    assert g["gates"]["hold_not_worse"]["routing_margin"]["endpoints_below_margin"] == [1, 0]
    # nothing moved: nothing improves
    assert not gate(pre2, _rep({"b_reg/D": 0.020}))["gates"]["something_improves"]["pass"]
    # a fix that removes the failure but leaves the endpoint under the margin is an improvement; the margin view shows what is left
    g = gate(pre, _rep({"a_reg/D": 0.010, "b_reg/D": 0.005}))
    assert g["accepted"] and g["gates"]["hold_not_worse"]["routing_margin"]["endpoints_below_margin"] == [2, 2]


def test_the_margin_never_relaxes_the_gate_and_old_runs_are_judged_as_before(gate):
    # a new failing endpoint is rejected with or without the margin view
    for margin in (True, False):
        g = gate(_rep({"a_reg/D": 0.5}, margin), _rep({"a_reg/D": -0.001}, margin))
        assert not g["gates"]["hold_not_worse"]["pass"] and g["gates"]["hold_not_worse"]["new_violating_endpoints"] == ["a_reg/D"]
    g = gate(_rep({"b_reg/D": 0.020}, False), _rep({"b_reg/D": 0.015}, False))
    assert g["gates"]["hold_not_worse"]["pass"] and g["gates"]["hold_not_worse"]["routing_margin"] is None
    # one run without the view: the margin test is not made (it needs both), the test against zero is
    assert gate(_rep({"b_reg/D": 0.020}, False), _rep({"b_reg/D": 0.015}))["gates"]["hold_not_worse"]["routing_margin"] is None


def test_hold_clusters_include_endpoints_below_the_margin():
    rep = _rep({"a_reg/D": -0.050, "b[0]_reg/D": 0.005, "b[1]_reg/D": 0.030, "c_reg/D": M + 0.01})
    cl = [c for c in cluster.timing_clusters(rep) if c["check"] == "hold"]
    assert [(c["id"], c["endpoint_stem"], c["endpoints"], c["failing_endpoints"], c["passing_below_routing_margin"]) for c in cl] == [("H01", "a", 1, 1, 0), ("H02", "b", 2, 0, 2)]
    assert cl[0]["tns_ns"] == -0.05 and cl[1]["tns_ns"] == 0.0 and cl[1]["worst_slack_ns"] == 0.005 and cl[1]["required_slack_ns"] == M
    assert cl[1]["endpoint_slacks_ns"] == {"b[0]_reg/D": 0.005, "b[1]_reg/D": 0.030}
    old = [c for c in cluster.timing_clusters(_rep({"a_reg/D": -0.050, "b[0]_reg/D": 0.005}, margin=False)) if c["check"] == "hold"]
    assert len(old) == 1 and "required_slack_ns" not in old[0]


def test_a_rejection_names_the_endpoint_that_lost_the_margin_and_its_view():
    nl = N.Netlist()
    pre, post = _rep({"a_reg/D": -0.050}), _rep({"a_reg/D": -0.050, "c_reg/D": 0.012, "d_reg/D": -0.002})
    rows = B._hold_rows(pre, post, nl, nl, B.BASE)
    got = {r["endpoint"]: (r["kind"], r["view"], r["slack_before_ns"], r["slack_after_ns"]) for r in rows}
    assert got == {"d_reg/D": ("started_failing", B.BASE, None, -0.002),
                   "c_reg/D": ("lost_the_routing_margin", f"{B.BASE}, hold routing margin", None, 0.012)}
    assert next(r for r in rows if r["endpoint"] == "c_reg/D")["required_slack_ns"] == M


def test_ledger_counts_an_endpoint_below_the_margin_as_open(tmp_path, monkeypatch):
    monkeypatch.setattr(ledger, "ROOT", tmp_path)
    monkeypatch.setattr(W, "ROOT", tmp_path)
    for rid, hold in (("r0", {"a_reg/D": -0.050, "b_reg/D": 0.005}), ("r1", {"b_reg/D": 0.006})):
        (tmp_path / f"{rid}.json").write_text(json.dumps(_rep(hold, rid=rid)))
    st = {"runs": [{"run_id": r, "report": f"{r}.json", "label": r} for r in ("r0", "r1")], "current": {"run_id": "r1"}, "eco": []}
    assert set(ledger._failing(st, "r0", "hold")) == {"a_reg/D", "b_reg/D"}
    v = ledger._open_violation(st, {"violation": {"run": "r0", "check": "hold"}, "no_eco_reason": "x"}, {"runs": ["r0"], "eco": []}, "eco_not_attempted")
    assert v["violation"]["still_failing"] == 1 and v["violation"]["worst_slack_now_ns"] == 0.006
