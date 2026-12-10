"""End-to-end: Yosys netlist -> OpenSTA -> parsed JSON, and benchmark validity. Needs Docker + the OpenSTA image."""
import json
import shutil

import pytest

from bench import seed
from sta_loop import run as R
from sta_loop.paths import BUILD, ROOT

pytestmark = [pytest.mark.tools, pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")]


@pytest.fixture(scope="module")
def golden():
    return seed.timed(seed.place(seed.golden_netlist(0)), seed.golden_sdc(), "smoke", 5)


def test_golden_is_clean_and_fully_constrained(golden):
    h = R.headline(golden)
    assert h["setup"]["failing_endpoints"] == 0 and h["setup"]["worst_slack_ns"] > 0
    assert h["hold"]["failing_endpoints"] == 0 and h["hold"]["worst_slack_ns"] > 0
    assert h["check_setup"] == []


def test_report_carries_provenance(golden):
    assert golden["tool"]["version"]
    for c in golden["corners"].values():
        assert (ROOT / c["commands"]).exists() and (ROOT / c["log"]).exists()
        assert len(c["lib"]["sha256"]) == 64
    assert len(golden["parasitics"]["sha256"]) == 64


def test_clocks_are_propagated_through_a_real_tree(golden):
    p = golden["corners"]["ss"]["top_paths"]["setup"][0]
    # the launching flop's clock-to-Q arrival includes real clock-tree latency (about 1.5 ns at ss)
    assert p["stages"][0]["arrival_ns"] > 1.0


def test_top_paths_are_internally_consistent(golden):
    for p in golden["corners"]["ss"]["top_paths"]["setup"]:
        assert abs(p["required_ns"] - p["arrival_ns"] - p["slack_ns"]) < 1e-4
        assert abs(p["stages"][-1]["arrival_ns"] - p["arrival_ns"]) < 1e-4


def test_removing_the_multicycle_makes_the_cal_path_fail():
    sdc = BUILD / "golden" / "no_mcp.sdc"
    sdc.write_text(seed.render_sdc(drop={"cal_multicycle"}))
    rep = seed.timed(seed.place(seed.golden_netlist(0)), sdc, "nomcp", 1)
    v = rep["corners"]["ss"]["violators"]["setup"]
    assert v and all(p["endpoint"].startswith("u_cfg.cal_result") for p in v)
    assert abs(sum(p["slack_ns"] for p in v) - rep["corners"]["ss"]["setup"]["tns_ns"]) < 1e-3


def test_scenarios_do_not_leak_answers():
    scen = sorted(seed.SCEN.glob("s*/constraints.sdc"))
    if not scen:
        pytest.skip("run `sta-loop bench` first")
    for f in scen:
        assert "#@" not in f.read_text()
    for k in sorted(seed.KEYS.glob("s*.json")):
        for fault in json.loads(k.read_text())["faults"]:
            assert fault["observed"]["observable"], (k.name, fault["id"])


def test_baseline_has_as_given_and_tool_repair_numbers():
    files = sorted(f for f in seed.BASE.glob("s[0-9]*.json") if ".signoff" not in f.name)
    if not files:
        pytest.skip("run `sta-loop bench` first")
    for f in files:
        b = json.loads(f.read_text())
        assert b["tool_repair"]["area_after_um2"] > b["tool_repair"]["area_before_um2"]
        assert b["tool_repair"]["drv_violating_pins"]["max_slew"] < b["as_given"]["drv_violating_pins"]["max_slew"]
