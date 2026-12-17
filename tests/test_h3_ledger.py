"""H3: one rule for eco_fixed, read from the last signoff of the design in force."""
import json

import pytest

from sta_loop import ledger


def _ws(tmp_path, *, seq=3, signoff=None):
    """A workspace with: run r0 (two setup endpoints fail), run r1 (current: a_reg/D passes, b_reg/D fails), an accepted ECO,
    and optionally a signoff (nets: list of violator rows; fail: endpoints failing setup after extraction; drc; revision)."""
    def run(rid, ends):
        setup = [{"endpoint": e, "slack_ns": s, "stages": []} for e, s in ends.items()]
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
