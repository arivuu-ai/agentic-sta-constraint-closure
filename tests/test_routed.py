"""Routed ECO mode: a patch made inside a kept detailed route, gated on extracted parasitics. No Docker: the routed
place-and-route run, the extraction and OpenSTA are stand-ins."""
import json
import shutil

import pytest

from sta_loop import eco, ledger, phys, routed, run as R, signoff, ws as W
from tests.test_blame import FAR, NETLIST, _report


def test_route_violation_nets_are_read_from_the_route_report(tmp_path):
    f = tmp_path / "route_drc.rpt"
    f.write_text("violation type: Short\n\tsrcs: net:_15408_ net:_15470_\n\tbbox = (1, 2) - (3, 4) on Layer met1\n"
                 "violation type: Metal Spacing\n\tsrcs: net:u.w\\[0\\] inst:x\n\tbbox = (1, 2) - (3, 4) on Layer met2\n")
    assert phys.route_violation_nets(f) == ["_15408_", "_15470_", "u.w\\[0\\]"]   # database names, as findNet takes them
    assert phys.route_violation_nets(tmp_path / "none.rpt") == []


def test_gate_5_counts_route_violations_and_names_the_extracted_view(tmp_path):
    from sta_loop import netlist as N
    f = tmp_path / "n.v"
    f.write_text(NETLIST)
    nl = N.read(f)
    pre, post = _report(tmp_path, "pre", slew=[("i0/A", -0.2)]), _report(tmp_path, "post")
    post["parasitics"] = {"kind": R.EXTRACTED}
    ok = eco.gate(pre, post, True, [], nl, nl, 0.0, [1, 1])["gates"]["no_new_design_rule_violations"]
    assert ok["pass"] and ok["route_drc_violations"] == [1, 1] and ok["view"] == R.plain_view(post) and "extracted" in ok["view"]
    worse = eco.gate(pre, post, True, [], nl, nl, 0.0, [0, 1])
    assert not worse["gates"]["no_new_design_rule_violations"]["pass"] and not worse["accepted"]
    # without a route (global-routed flow) the gate is the one it was
    plain = eco.gate(pre, _report(tmp_path, "post2"), True, [], nl, nl, 0.0)["gates"]["no_new_design_rule_violations"]
    assert plain["pass"] and plain["route_drc_violations"] is None and plain["view"] == "global-route estimate"


@pytest.fixture
def rws(tmp_path, monkeypatch):
    """A global-routed workspace with one signoff S01 whose routed files exist, and stand-ins for the routed ECO run,
    the re-extraction and OpenSTA. The patch FAR[:1] clears the design-rule pin i0/A after extraction."""
    ws = W.WORK / "pytest-routed"
    shutil.rmtree(ws, ignore_errors=True)
    (ws / "runs").mkdir(parents=True)
    (ws / "n.v").write_text(NETLIST)
    sdc = ws / "c.sdc"
    sdc.write_text("create_clock -name clk -period 10 [get_ports clk]\n")
    pre = _report(ws / "runs", "pre", slew=[("i0/A", -0.2)])
    so = ws / "signoff" / "S01"
    so.mkdir(parents=True)
    for f in ("netlist.v", "parasitics.spef", "design.odb"):
        (so / f).write_text(NETLIST if f == "netlist.v" else "*D_NET m0 0.1\n*CAP\n1 m0:1 0.1\n*END\n" if f.endswith("spef") else "db")
    (so / "route_drc.rpt").write_text("violation type: Short\n\tsrcs: net:m1 net:m2\n")
    (so / "phys.json").write_text(json.dumps({"netlist": str(so / "netlist.v"), "spef": str(so / "parasitics.spef"), "db": str(so / "design.odb"),
                                              "extraction": phys.EXTRACTION}))
    (ws / "signoff" / "S01.json").write_text(json.dumps({"netlist_unchanged": True}))
    st = {"workspace": str(ws), "sdc": str(sdc), "sdc_original": str(sdc), "top": "t", "eco": [], "proposals": [], "findings": [], "proofs": [],
          "runs": [{"run_id": "pre", "report": pre["report"], "label": "init"}],
          "current": {"netlist": str(ws / "n.v"), "spef": "x", "db": str(ws / "design.odb"), "seq": 2, "run_id": "pre"},
          "baseline": {"run_id": "pre"}, "scenario": "s",
          "signoffs": [{"id": "S01", "design_revision": 2, "record": str(ws / "signoff" / "S01.json"), "route_drc_violations": 1,
                        "drv_violating_pins": 1, "drv_violating_pins_by_driver": {}, "setup_failing_endpoints": 0, "hold_failing_endpoints": 0,
                        "files": str(so), "time": "t"}]}
    W.save(ws, st)
    calls = {"eco": [], "sta": [], "reextract": 0}

    def eco_routed(db, sdc_, ops_tcl, out, tag, reroute, threads=4):
        calls["eco"].append({"db": str(db), "reroute": reroute, "ops": ops_tcl.read_text()})
        out.mkdir(parents=True, exist_ok=True)
        for f in ("netlist.v", "parasitics.spef", "design.odb"):
            (out / f).write_text(NETLIST if f == "netlist.v" else "*D_NET m0 0.1\n*CAP\n1 m0:1 0.1\n*END\n" if f.endswith("spef") else "db")
        (out / "route_drc.rpt").write_text("")
        return {"netlist": str(out / "netlist.v"), "spef": str(out / "parasitics.spef"), "db": str(out / "design.odb"), "log": "x",
                "parasitics": "extracted", "ops_log": [], "area_before": {"area_um2": 1.0}, "area_after": {"area_um2": 1.0},
                "route": {"route_drc_violations": 0, "drc_report": str(out / "route_drc.rpt"), "rerouted_nets": {"all": 3}, "seconds": {"total": 1.0}}}

    def sta(netlist, sdc_, out_root=None, label="run", spef=None, extracted=False, **kw):
        calls["sta"].append((label, str(spef), extracted, kw.get("guard", False)))
        out_root.mkdir(parents=True, exist_ok=True)
        # the pin i0/A violates in the signoff route; every patched or re-extracted route is clean
        rep = _report(out_root, f"{label}-{len(calls['sta'])}", slew=[("i0/A", -0.2)] if "S01" in str(spef) else [])
        rep["parasitics"] = {"kind": R.EXTRACTED if extracted else "global-route estimate (SPEF)"}
        rep["netlist"] = {"path": str(netlist)}
        (out_root / f"{rep['run_id']}.json").write_text(json.dumps({k: v for k, v in rep.items() if k != "report"}))
        return rep

    def reextract(db, out):
        calls["reextract"] += 1
        out.mkdir(parents=True, exist_ok=True)
        (out / "netlist.v").write_text(NETLIST)
        (out / "parasitics.spef").write_text("*D_NET m0 0.1\n*CAP\n1 m0:1 0.1\n*END\n")
        return {"netlist": str(out / "netlist.v"), "spef": str(out / "parasitics.spef"), "db": str(db), "parasitics": "extracted"}

    monkeypatch.setattr(phys, "eco_routed", eco_routed)
    monkeypatch.setattr(phys, "reextract", reextract)
    monkeypatch.setattr(R, "run", sta)
    monkeypatch.setattr(eco, "rel", str)
    monkeypatch.setattr(routed, "rel", str)
    yield ws, calls
    shutil.rmtree(ws, ignore_errors=True)


def test_routed_eco_starts_from_the_signoff_route_and_becomes_the_design_in_force(rws):
    ws, calls = rws
    rec = eco.apply(ws, W.load(ws), FAR[:1], "t", routed=True)
    st = W.load(ws)
    (call,) = calls["eco"]
    assert call["db"].endswith("signoff/S01/design.odb") and call["reroute"] == ["m1", "m2"]   # the route kept, its violations re-routed
    assert rec["accepted"] and rec["routed"]["started_from"] == "signoff S01" and rec["routed"]["route_drc_violations"] == [1, 0]
    g5 = rec["gates"]["no_new_design_rule_violations"]
    assert g5["route_drc_violations"] == [1, 0] and "extracted" in g5["view"] and g5["guard_band"] is None
    # every run of the routed mode is on extracted parasitics, and the guard band is not applied to them
    assert all(e for _, spef, e, _ in calls["sta"] if "S01" in spef or "E01" in spef)
    pre = next(x for x in calls["sta"] if x[0].startswith("eco-E01-routed-pre"))
    assert "signoff/S01/parasitics.spef" in pre[1] and pre[2]
    cur = st["current"]
    assert W.routed(cur) and cur["seq"] == 3 and cur["route"]["made_by"] == "routed eco E01" and cur["route"]["route_drc_violations"] == 0
    assert routed.describe(st)["routed_since"] == "E01" and rec["budget"]["points_used"] == 1
    # a later `eco` is routed without the flag, and starts from the routed design in force
    eco.apply(ws, st, FAR[1:2], "t")
    assert calls["eco"][-1]["db"] == cur["db"] and calls["eco"][-1]["reroute"] == []


def test_a_rejected_routed_eco_leaves_the_global_routed_design_in_force(rws, monkeypatch):
    ws, calls = rws
    real = eco.gate
    monkeypatch.setattr(eco, "gate", lambda *a, **k: real(*a[:6], 0.0, [0, 1]))   # one more route violation than before: gate 5 fails
    rec = eco.apply(ws, W.load(ws), FAR[:1], "t", routed=True, auto_trim=False)
    st = W.load(ws)
    assert not rec["accepted"] and "no_new_design_rule_violations" in [k for k, v in rec["gates"].items() if not v["pass"]]
    assert not W.routed(st["current"]) and st["current"]["seq"] == 2 and rec["budget"]["points_used"] == 2


def test_routed_eco_needs_a_signoff_of_the_design_in_force(rws):
    ws, calls = rws
    st = W.load(ws)
    st["current"]["seq"] = 3
    with pytest.raises(W.WsError, match="design revision 2"):
        eco.apply(ws, st, FAR[:1], "t", routed=True)
    st["signoffs"] = []
    with pytest.raises(W.WsError, match="run `signoff` first"):
        eco.apply(ws, st, FAR[:1], "t", routed=True)
    assert not calls["eco"]


def test_signoff_of_a_routed_design_extracts_the_kept_route_again(rws):
    ws, calls = rws
    eco.apply(ws, W.load(ws), FAR[:1], "t", routed=True)
    st = W.load(ws)
    n_runs = len(st["runs"])
    rec = signoff.run(ws, st, threads=1)
    st = W.load(ws)
    assert calls["reextract"] == 1 and rec["id"] == "S02" and "not re-routed" in rec["route"]
    assert rec["route_drc_violations"] == 0 and "skipped" in rec["guard_calibration"]
    assert rec["same_as_the_design_in_force"]["setup_hold_design_rules_equal"]
    assert rec["since_previous_signoff"]["drv_violating_pins"] == [1, 0]
    assert len(st["runs"]) == n_runs and "guard_calibration" not in st   # nothing re-measured, nothing calibrated
    with pytest.raises(W.WsError, match="--from-existing"):
        signoff.run(ws, st, from_existing=True)
    # the report names the kind of design in force and the view of its design-rule numbers
    rep = ledger.report(ws, st)
    assert rep["design_in_force"]["routing"] == "detailed route, kept"
    assert "extracted" in rep["open"]["design_rule_pins_by_view"]["plain_estimate"]["view"]
    assert rep["eco"][0]["routed"]["route_drc_violations"] == [1, 0]


def test_a_signoff_extracted_inside_the_routing_run_is_extracted_again_once(rws):
    """The route of an older signoff is measured the way every routed ECO measures it: the stored database extracted in a fresh process."""
    ws, calls = rws
    so = ws / "signoff" / "S01"
    ph = json.loads((so / "phys.json").read_text())
    (so / "phys.json").write_text(json.dumps({k: v for k, v in ph.items() if k != "extraction"}))
    st = W.load(ws)
    src = routed.source(st)
    assert calls["reextract"] == 1 and "extracted_again" in src["spef"] and src["db"] == ph["db"]
    assert routed.source(st)["spef"] == src["spef"] and calls["reextract"] == 1      # kept, not made again
