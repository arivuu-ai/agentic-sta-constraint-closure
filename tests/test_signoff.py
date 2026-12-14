"""Signoff as a loop step: extracted violators, per-net guard-band factors, both records kept. No Docker: the route and the STA runs are stand-ins."""
import json
import shutil

import pytest

from sta_loop import cluster, netlist as N, phys, run as R, signoff, ws as W
from tests.test_blame import NETLIST as _NL, _guard, _report

NETLIST = _NL.replace(" input clk; input a; input b; output y;", " input clk;\n input a;\n input b;\n output y;")   # one port per line, as the flow writes them

SPEF = "*C_UNIT 1 PF\n*NAME_MAP\n*1 q1\n*2 u.x\\[3\\]\n*D_NET *1 {q1}\n*CAP\n1 *1:1 {q1}\n*END\n*D_NET n1 {n1}\n*CAP\n1 n1:1 0.1\n2 n1:2 g9:A {n1c}\n*END\n" \
       "*D_NET *2 {x}\n*CAP\n1 *2:1 {x}\n*END\n*D_NET b {b}\n*CAP\n1 b:1 {b}\n*END\n"


def _spef(path, q1, n1, x=0.1, b=0.1):
    path.write_text(SPEF.format(q1=q1, n1=n1, n1c=round(n1 - 0.1, 4), x=x, b=b))
    return path


def test_per_net_factor_is_applied_to_that_net_only_and_never_below_the_floor(tmp_path):
    src, dst = _spef(tmp_path / "a.spef", 0.2, 0.3), tmp_path / "b.spef"
    R.scale_spef(src, dst, 1.5, {"q1": 2.0, "n1": 1.2, "u.x[3]": 3.0})
    got = signoff.net_caps(dst)
    assert got == pytest.approx({"q1": 0.4, "n1": 0.45, "u.x[3]": 0.3, "b": 0.15})   # n1: a factor under the floor is ignored
    R.scale_spef(src, dst, 1.5)
    assert signoff.net_caps(dst) == pytest.approx({"q1": 0.3, "n1": 0.45, "u.x[3]": 0.15, "b": 0.15})


def test_ratios_keep_only_nets_above_the_guard_band_factor(tmp_path):
    est, ext = signoff.net_caps(_spef(tmp_path / "a.spef", 0.2, 0.3)), signoff.net_caps(_spef(tmp_path / "b.spef", 0.4, 0.33, x=0.13))
    assert est["n1"] == pytest.approx(0.3)                      # ground and coupling entries are both counted
    # kept when ratio x route-variation margin is above the floor: n1 (1.1 x 1.25) is, b (1.0 x 1.25) is not
    assert signoff.ratios(est, ext) == {"q1": 2.0, "n1": 1.1, "u.x[3]": 1.3}
    cal = {"nets": {"q1": 2.0, "n1": 1.1}, "route_variation": signoff.ROUTE_VARIATION}
    assert signoff.factors(cal) == {"q1": 2.0 * signoff.ROUTE_VARIATION, "n1": round(1.1 * signoff.ROUTE_VARIATION, 4)}
    assert signoff.ROUTE_VARIATION >= 1.0                       # a margin: it can only raise a factor
    assert R.guard_view(None) == R.GUARD_VIEW and "signoff S01" in R.guard_view({"nets": {"q1": 2.0}, "signoffs": ["S01"]})
    assert "x 1.25 (route-to-route variation)" in R.guard_view({"nets": {"q1": 2.5}, "signoffs": ["S01"], "route_variation": 1.25})


@pytest.fixture
def routed_ws(tmp_path, monkeypatch):
    """A workspace whose `signoff` route is a stand-in: after extraction net q1 (pins g1/A, g2/A) violates, and so does the
    net of input port b. The stand-in for OpenSTA flags q1 in the guard band only when q1 carries a factor above the floor."""
    ws = W.WORK / "pytest-signoff"
    shutil.rmtree(ws, ignore_errors=True)
    (ws / "runs").mkdir(parents=True)
    (ws / "n.v").write_text(NETLIST)
    sdc = ws / "c.sdc"
    sdc.write_text("create_clock -name clk -period 10 [get_ports clk]\nset_input_transition 3.0 [get_ports b]\n")
    _spef(ws / "est.spef", 0.2, 0.3)
    port = [(f"i{i}/A", -1.5) for i in range(4)] + [("g1/B", -1.5)]
    pre = _guard(ws / "runs", _report(ws / "runs", "pre", slew=port), port)
    st = {"workspace": str(ws), "sdc": str(sdc), "sdc_original": str(sdc), "top": "t", "eco": [], "proposals": [], "findings": [], "proofs": [],
          "runs": [{"run_id": "pre", "report": pre["report"], "label": "init"}],
          "current": {"netlist": str(ws / "n.v"), "spef": str(ws / "est.spef"), "db": str(ws / "design.odb"), "seq": 3, "run_id": "pre"}}
    W.save(ws, st)
    ext = {"q1": 0.4, "extracted": [("g1/A", -0.1), ("g2/A", -0.1)], "n": 0}

    def route(db, sdc_, out, threads=8):
        out.mkdir(parents=True, exist_ok=True)
        (out / "netlist.v").write_text(NETLIST)
        (out / "design.odb").write_text("db")
        _spef(out / "parasitics.spef", ext["q1"], 0.33)
        return {"netlist": str(out / "netlist.v"), "spef": str(out / "parasitics.spef"), "db": str(out / "design.odb"), "route_drc_violations": 0}

    def sta(netlist, sdc_, out_root=None, label="run", spef=None, guard=False, guard_nets=None, **kw):
        ext["n"] += 1
        out_root.mkdir(parents=True, exist_ok=True)
        rid = f"{label}-{ext['n']}"
        if not guard:
            return _report(out_root, rid, slew=port + ext["extracted"])
        seen = port + ([("g1/A", -0.1), ("g2/A", -0.1)] if (guard_nets or {}).get("nets", {}).get("q1", 0) > R.DRV_GUARD_CAP_SCALE else [])
        rep = _guard(out_root, _report(out_root, rid, slew=port), seen)
        rep["corners"]["ss"]["drv_guard"]["view"] = R.guard_view(guard_nets)
        (out_root / f"{rid}.json").write_text(json.dumps({k: v for k, v in rep.items() if k != "report"}))
        return rep

    monkeypatch.setattr(phys, "signoff", route)
    monkeypatch.setattr(R, "run", sta)
    yield ws, ext
    shutil.rmtree(ws, ignore_errors=True)


def test_signoff_lists_extracted_violators_and_makes_the_guard_band_show_them(routed_ws):
    ws, _ = routed_ws
    rec = signoff.run(ws, W.load(ws), threads=1)
    st = W.load(ws)
    v = rec["extracted_violators"]
    assert rec["id"] == "S01" and v["violating_pins_by_driver"] == {"cell": 2, "input_port": 5, "undriven": 0, "of_input_port_with_the_edge_set_by_constraint": 5}
    q1 = next(n for n in v["nets"] if n["net"] == "q1")
    assert q1["extracted_over_estimated_wire_cap"] == 2.0 and q1["in_guard_band_now"] and q1["driver"] == "f1/Q"
    b = next(n for n in v["nets"] if n["net"] == "b")
    assert b["driver_kind"] == "input_port" and "no ECO" in b["note"] and b["port_edge_set_by_constraint"]
    # the stored ratios are the measured ones; the workspace's current run is the re-measured one
    cal = json.loads((ws / "signoff" / "guard_nets.json").read_text())
    assert cal["nets"] == {"q1": 2.0, "n1": 1.1} and cal["signoffs"] == ["S01"] and cal["floor"] == R.DRV_GUARD_CAP_SCALE
    assert cal["route_variation"] == signoff.ROUTE_VARIATION
    assert st["current"]["run_id"] == rec["guard_calibration"]["calibrated_run_id"] != "pre" and st["current"]["seq"] == 3
    g = rec["guard_calibration"]
    assert g["extracted_violating_nets"] == 2 and g["of_which_the_guard_band_now_shows"] == 2 and not g["extracted_violating_nets_not_shown"]
    assert g["guard_band_pins"]["before_this_signoff"]["max_slew"] == 5 and g["guard_band_pins"]["now"]["max_slew"] == 7
    assert "signoff S01" in g["view"]
    # `drv` reads the current run: it now lists q1, in a view that names the signoff
    d = cluster.drv_clusters(W.report_of(st), N.read(ws / "n.v"), guard=True)
    assert "q1" in {n["net"] for n in d["nets"]} and "signoff S01" in d["view"]
    assert W.guard_nets(st)["nets"] == {"q1": 2.0 * signoff.ROUTE_VARIATION, "n1": round(1.1 * signoff.ROUTE_VARIATION, 4)}   # applied: ratio x margin


def test_second_signoff_keeps_both_records_and_factors_never_fall(routed_ws):
    ws, ext = routed_ws
    signoff.run(ws, W.load(ws), threads=1)
    assert (ws / "signoff" / "S01" / "parasitics.spef").exists()
    ext.update(q1=0.22, extracted=[])                 # fixed: the second route extracts q1 at 1.1 x the estimate
    st = W.load(ws)
    st["current"]["seq"] = 4
    rec = signoff.run(ws, st, threads=1)
    st = W.load(ws)
    assert rec["id"] == "S02" and [s["id"] for s in st["signoffs"]] == ["S01", "S02"]
    assert json.loads((ws / "signoff" / "S01.json").read_text())["extracted_violators"]["violating_pins_by_driver"]["cell"] == 2
    assert json.loads((ws / "signoff" / "S02.json").read_text())["extracted_violators"]["violating_pins_by_driver"]["cell"] == 0
    latest = json.loads((ws / "signoff" / "signoff.json").read_text())
    assert latest["id"] == "S02" and [h["id"] for h in latest["history"]] == ["S01", "S02"]
    since = rec["since_previous_signoff"]
    assert since["previous"] == "S01" and since["drv_violating_pins"] == [7, 5] and since["design_revision"] == [3, 4]
    assert since["drv_violating_pins_by_driver"][1]["cell"] == 0 and since["drv_violating_pins_by_driver"][1]["input_port"] == 5
    # the guard band is never weakened: q1 keeps the largest ratio any signoff measured
    assert json.loads((ws / "signoff" / "guard_nets.json").read_text())["nets"] == {"q1": 2.0, "n1": 1.1}
    # large files of the earlier signoff are dropped, its record and logs stay
    assert not (ws / "signoff" / "S01" / "parasitics.spef").exists() and not (ws / "signoff" / "S01" / "design.odb").exists()
    assert (ws / "signoff" / "S02" / "parasitics.spef").exists()


def test_from_existing_refuses_a_signoff_of_another_design(routed_ws):
    ws, _ = routed_ws
    with pytest.raises(W.WsError):
        signoff.run(ws, W.load(ws), from_existing=True)          # nothing there
    (ws / "signoff").mkdir()
    (ws / "signoff" / "signoff.json").write_text(json.dumps({"estimate_run_id": "some-older-run", "route_drc_violations": 0}))
    (ws / "signoff" / "phys.json").write_text(json.dumps({"spef": str(ws / "est.spef"), "netlist": str(ws / "n.v")}))
    with pytest.raises(W.WsError, match="not of the design in force"):
        signoff.run(ws, W.load(ws), from_existing=True)


@pytest.mark.tools
@pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")
def test_opensta_sees_a_per_net_factor_on_that_net_only():
    """Real OpenSTA: a large factor on one clean net makes that net violate in the guard band; the plain estimate and timing do not move."""
    from sta_loop.paths import BUILD, ROOT
    s03 = ROOT / "bench" / "scenarios" / "s03"
    nl = N.read(s03 / "netlist.v")
    kw = dict(spef=s03 / "parasitics.spef", out_root=BUILD / "runs" / "pytest-guard-nets", corners=("ss",), top_paths=1, guard=True)
    plain = R.run(s03 / "netlist.v", s03 / "constraints.sdc", label="plain", **kw)
    flagged = {d["net"] for d in cluster.drv_clusters(plain, nl, guard=True)["nets"]}
    caps = signoff.net_caps(s03 / "parasitics.spef")
    net = next(n for n, c in sorted(caps.items()) if n not in flagged and c > 0.01 and n in nl.driver and nl.driver[n][0] != "<port>" and 1 <= nl.fanout(n) <= 3)
    cal = R.run(s03 / "netlist.v", s03 / "constraints.sdc", label="cal", guard_nets={"nets": {net: 60.0}, "signoffs": ["S01"]}, **kw)
    now = {d["net"] for d in cluster.drv_clusters(cal, nl, guard=True)["nets"]}
    assert net in now and net not in flagged and flagged <= now      # (cells it feeds may get a slower edge too)
    a, b = plain["corners"]["ss"], cal["corners"]["ss"]
    assert a["drv"] == b["drv"] | {"detail": a["drv"]["detail"]} and a["setup"] == b["setup"]       # plain estimate and timing untouched
    assert b["drv_guard"]["per_net_scale"]["nets"] == 1 and "signoff S01" in b["drv_guard"]["view"] and "per_net_scale" not in a["drv_guard"]


def test_a_finding_cites_a_signoff_by_id_and_not_by_its_run_ids():
    from sta_loop import ledger
    st = {"runs": [{"run_id": "r1"}], "proofs": [], "eco": [], "proposals": [], "signoffs": [{"id": "S01"}], "findings": []}
    f = {"class": "design_rule", "disposition": "reported", "title": "t", "subject": "s", "clusters": [], "explanation": "e",
         "evidence": {"runs": ["signoff-constraints_in_force-20260101T000000-aaaaaabbbbbb"]}}
    with pytest.raises(ledger.LedgerError, match="evidence.signoffs"):
        ledger._check(st, f)
    f["evidence"] = {"runs": ["r1"], "signoffs": ["S02"]}
    with pytest.raises(ledger.LedgerError, match="unknown ids"):
        ledger._check(st, f)


def test_audit_does_not_count_an_agents_own_saved_output(tmp_path):
    from bench import audit
    p = ".claude/projects/x/sess/tool-results/abc123.txt"
    lines = [{"type": "user", "message": {"content": [{"type": "tool_result", "content": f"output saved to /home/u/{p}"}]}},
             {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": f"cat /home/u/{p}"}}]}},
             {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "cat /home/u/.claude/projects/x/sess/tool-results/other.txt"}}]}}]
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(json.dumps(x) for x in lines))
    r = audit.audit(t, "a00", "w")
    assert r["own_saved_output_reads"] == 1 and r["violations"] == 1
