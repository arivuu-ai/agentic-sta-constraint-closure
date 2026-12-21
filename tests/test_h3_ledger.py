"""H3: one rule for eco_fixed, read from the last signoff of the design in force."""
import json

import pytest

from sta_loop import ledger


def _ws(tmp_path, *, seq=3, signoff=None):
    """A workspace with: run r0 (two setup endpoints fail), run r1 (current: a_reg/D passes, b_reg/D fails), an accepted ECO,
    and optionally a signoff (nets: list of violator rows; fail: endpoints failing setup after extraction; drc; revision)."""
    def run(rid, ends):
        setup = [{"endpoint": e, "slack_ns": s, "stages": [{"pin": "u1/X", "cell": "buf_1", "net": "n1"}]} for e, s in ends.items()]
        f = tmp_path / f"{rid}.json"
        f.write_text(json.dumps({"run_id": rid, "corners": {"ss": {"violators": {"setup": setup, "hold": []}}, "ff": {"violators": {"setup": [], "hold": []}}}}))
        return {"run_id": rid, "report": str(f), "label": rid}
    (tmp_path / "E01.json").write_text(json.dumps([{"op": "resize", "instance": "u1"}]))
    st = {"workspace": "w", "runs": [run("r0", {"a_reg/D": -0.2, "b_reg/D": -0.1}), run("r1", {"b_reg/D": -0.05})], "proofs": [], "proposals": [],
          "findings": [], "current": {"run_id": "r1", "seq": seq},
          "eco": [{"id": "E01", "ops": str(tmp_path / "E01.json"), "accepted": True, "gates": {}}]}
    if signoff is not None:
        d = tmp_path / "signoff" / "S01"
        rid = "signoff-constraints_in_force-20260101T000000-aaaaaabbbbbb"
        (d / "runs" / rid).mkdir(parents=True, exist_ok=True)
        (d / "runs" / rid / "report.json").write_text(json.dumps({"run_id": rid, "corners": {
            "ss": {"violators": {"setup": [{"endpoint": e, "slack_ns": -0.01} for e in signoff.get("fail", [])], "hold": []}},
            "ff": {"violators": {"setup": [], "hold": []}}}}))
        rec = {"id": "S01", "design_revision": signoff.get("revision", seq), "route_drc_violations": signoff.get("drc", 0),
               "constraints_in_force": {"run_id": rid}, "files": str(d), "extracted_violators": {"nets": signoff.get("nets", [])}}
        (tmp_path / "signoff" / "S01.json").write_text(json.dumps(rec))
        st["signoffs"] = [{"id": "S01", "design_revision": rec["design_revision"], "record": str(tmp_path / "signoff" / "S01.json"),
                           "route_drc_violations": rec["route_drc_violations"]}]
    return st


PORT = {"net": "rst", "driver_kind": "input_port", "port_edge_set_by_constraint": True, "max_slew_pins": 2, "max_capacitance_pins": 0, "driver": "port rst"}
CELL = {"net": "n1", "driver_kind": "cell", "max_slew_pins": 1, "max_capacitance_pins": 1, "driver": "u1/X (buf_1)"}
DR = {"class": "design_rule", "title": "t", "subject": "s", "explanation": "e", "clusters": [], "evidence": {"runs": ["r1"], "eco": ["E01"]}}


def _ok(st, f):
    return ledger._check(st, f)


def _no(st, f, match):
    with pytest.raises(ledger.LedgerError, match=match):
        ledger._check(st, f)


def test_design_rule_fixed_needs_a_signoff_of_the_design_in_force(tmp_path):
    st = _ws(tmp_path)
    _no(st, DR | {"disposition": "eco_fixed"}, "no signoff of the design in force")
    assert _ok(st, DR | {"disposition": "eco_partial"})["after_extraction"] is None
    st = _ws(tmp_path, signoff={"nets": [PORT], "revision": 2})          # a signoff of an earlier revision does not count
    _no(st, DR | {"disposition": "eco_fixed"}, "no signoff of the design in force")


def test_design_rule_fixed_only_when_nothing_fixable_and_no_route_violation(tmp_path):
    st = _ws(tmp_path, signoff={"nets": [PORT, CELL]})
    _no(st, DR | {"disposition": "eco_fixed"}, "leaves 2 design-rule pin")
    r = _ok(st, DR | {"disposition": "eco_partial"})["after_extraction"]
    assert (r["fixable_pins"], r["floor_pins"]) == (2, 2)
    st = _ws(tmp_path, signoff={"nets": [PORT]})                         # only the protected port edge is left: fixed, remainder stated
    r = _ok(st, DR | {"disposition": "eco_fixed"})["after_extraction"]
    assert (r["fixable_pins"], r["floor_pins"], r["floor_nets"][0]["net"], r["route_drc_violations"]) == (0, 2, "rst", 0)
    _no(st, DR | {"disposition": "eco_partial"}, "record eco_fixed")
    st = _ws(tmp_path, signoff={"nets": [PORT], "drc": 3})               # route violations are open work
    _no(st, DR | {"disposition": "eco_fixed"}, "3 route violation")
    assert _ok(st, DR | {"disposition": "eco_partial"})["after_extraction"]["route_drc_violations"] == 3
    port_load = PORT | {"port_edge_set_by_constraint": False}           # a port through its driving cell: a repeater fixes it
    _no(_ws(tmp_path, signoff={"nets": [port_load]}), DR | {"disposition": "eco_fixed"}, "leaves 2 design-rule pin")


RV = {"class": "real_violation", "title": "t", "subject": "s", "explanation": "e", "clusters": ["S01"], "evidence": {"runs": ["r0", "r1"], "eco": ["E01"]}}


def test_real_violation_fixed_names_endpoints_that_pass_now_and_after_extraction(tmp_path):
    st = _ws(tmp_path, signoff={"nets": []})
    _no(st, RV | {"disposition": "eco_fixed"}, "needs \"violation\"")
    _no(st, RV | {"disposition": "eco_fixed", "violation": {"run": "r0", "check": "setup"}}, "still fail setup in the current run")   # b_reg/D
    rec = _ok(st, RV | {"disposition": "eco_fixed", "violation": {"run": "r0", "check": "setup", "endpoints": ["a_reg/D"]}})
    assert rec["violation"]["after_extraction"]["failing"] == 0 and rec["violation"]["endpoints"] == ["a_reg/D"]
    st = _ws(tmp_path, signoff={"nets": [], "fail": ["a_reg/D"]})
    _no(st, RV | {"disposition": "eco_fixed", "violation": {"run": "r0", "check": "setup", "endpoints": ["a_reg/D"]}}, "after extraction in signoff S01")
    assert _ok(st, RV | {"disposition": "eco_partial"})["disposition"] == "eco_partial"   # partial needs no endpoint list
    _no(_ws(tmp_path), RV | {"disposition": "eco_fixed", "violation": {"run": "r0", "check": "setup", "endpoints": ["a_reg/D"]}}, "no signoff")


def test_violation_cited_from_a_whatif_run_is_checked_under_that_runs_constraints(tmp_path, monkeypatch):
    """A path an exception in force hides never fails under the constraints in force: `fixed` / `still open` must be
    read on the design in force under the constraints of the cited what-if run, and after extraction under them too."""
    from sta_loop import run as R, view
    st = _ws(tmp_path, signoff={})
    inforce, drop = tmp_path / "in.sdc", tmp_path / "drop.sdc"
    inforce.write_text("set_false_path -to h_reg/D\n")
    drop.write_text("\n")
    st["sdc"] = st["sdc_original"] = str(inforce)

    def rep(rid, ends, sdc):
        return {"run_id": rid, "sdc": {"path": str(sdc), "sha256": R.sha256(sdc)}, "corners": {
            "ss": {"violators": {"setup": [{"endpoint": e, "slack_ns": s, "stages": []} for e, s in ends.items()], "hold": []}},
            "ff": {"violators": {"setup": [], "hold": []}}}}
    f = tmp_path / "w0.json"
    f.write_text(json.dumps(rep("w0", {"h_reg/D": -0.5}, drop)))            # the what-if run: the hidden endpoint fails
    st["runs"].append({"run_id": "w0", "report": str(f), "label": "whatif-drop"})
    now = {"h_reg/D": -0.3}                                                   # the design in force under the what-if constraints
    monkeypatch.setattr(view, "_pre", lambda ws, s, files, sdc, label: rep("v1", now, sdc))
    ext = {}
    monkeypatch.setattr(ledger, "_signoff_view", lambda s, so, sdc, check: ("x1", ext))
    RV = {"class": "real_violation", "title": "t", "subject": "s", "explanation": "e", "clusters": [],
          "evidence": {"runs": ["w0"], "eco": ["E01"]}, "violation": {"run": "w0", "check": "setup"}}
    _no(st, RV | {"disposition": "eco_fixed"}, "must cite an accepted ECO with an operation on these failing paths")
    (tmp_path / "E01.json").write_text(json.dumps([{"op": "hold_delay", "pin": "h_reg/D"}]))
    _no(st, RV | {"disposition": "eco_fixed"}, "under the constraints of w0")            # still fails there: not fixed
    st["eco"][0]["accepted"] = False
    st["eco"][0]["post_run_id"] = "r1"
    v = _ok(st, RV | {"disposition": "eco_rejected"})["violation"]                        # and it can be recorded as open
    assert v["still_failing"] == 1 and v["worst_slack_now_ns"] == -0.3 and v["view"]["design_in_force_run"] == "v1"
    st["eco"][0]["accepted"] = True
    now.clear()
    ext["h_reg/D"] = {"slack_ns": -0.02}
    _no(st, RV | {"disposition": "eco_fixed"}, "after extraction in signoff S01 under the")   # passes on the estimate, fails extracted
    ext.clear()
    v = _ok(st, RV | {"disposition": "eco_fixed"})["violation"]
    assert v["after_extraction"]["under_the_constraints_of_the_cited_run"] == {"run_id": "x1", "failing": 0}
    _no(st, RV | {"disposition": "eco_rejected"}, "nor on the design in force under the constraints of w0")


def test_pins_behind_a_constrained_port_are_a_floor_of_one_pin_per_net(tmp_path):
    """Only the pin directly behind the port sees the protected edge: a repeater leaves one. More than one load = fixable."""
    wide = PORT | {"fanout": 3, "max_slew_pins": 3}
    st = _ws(tmp_path, signoff={"nets": [wide]})
    _no(st, DR | {"disposition": "eco_fixed"}, "leaves 2 design-rule pin")
    assert _ok(st, DR | {"disposition": "eco_partial"})["after_extraction"]["floor_pins"] == 1
    st = _ws(tmp_path, signoff={"nets": [PORT | {"fanout": 1, "max_slew_pins": 1}]})
    assert _ok(st, DR | {"disposition": "eco_fixed"})["after_extraction"]["floor_pins"] == 1
