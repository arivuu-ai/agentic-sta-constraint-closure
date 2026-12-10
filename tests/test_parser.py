import json

import pytest

from sta_loop import run as R


def test_summary_parses_all_six_lines():
    lines = ["tns max -11.8747", "wns max -2.5293", "worst slack max -2.5293", "tns min 0.0000", "wns min 0.0000", "worst slack min 0.5420"]
    s = R.parse_summary(lines)
    assert s["setup"] == {"wns_ns": -2.5293, "tns_ns": -11.8747, "worst_slack_ns": -2.5293}
    assert s["hold"]["worst_slack_ns"] == 0.5420


def test_summary_missing_line_is_an_error():
    with pytest.raises(R.ParseError):
        R.parse_summary(["tns max -1.0000", "wns max -1.0000"])


def test_section_missing_is_an_error():
    with pytest.raises(R.ParseError):
        R.section("@@BEGIN summary\ntns max 0.0000\n", "summary")


def test_drv_rows_and_sections():
    text = "max slew\n\nPin   Limit Slew Slack\n-----\n_07213_/Y   1.4862   5.0946   -3.6084 (VIOLATED)\n\nmax capacitance\n\nrst_n_reg/Q  0.1117  0.3816  -0.2699 (VIOLATED)\n"
    d = R.parse_drv(text)
    assert d["max_slew"] == [{"pin": "_07213_/Y", "limit": 1.4862, "value": 5.0946, "slack": -3.6084}]
    assert d["max_capacitance"][0]["pin"] == "rst_n_reg/Q" and d["max_fanout"] == []


def test_drv_unparsed_violation_is_an_error():
    with pytest.raises(R.ParseError):
        R.parse_drv("max slew\nweird row (VIOLATED) trailing\n")


CHECK = {
    "type": "check", "path_group": "clk", "path_type": "max",
    "startpoint": "a_reg/Q", "endpoint": "b_reg/D", "source_clock": "clk", "target_clock": "clk",
    "source_path": [
        {"instance": "a_reg", "cell": "sky130_fd_sc_hd__dfxtp_1", "pin": "a_reg/Q", "net": "a", "arrival": 7.0e-10, "capacitance": 2.0e-15, "slew": 1.2e-10},
        {"instance": "_1_", "cell": "sky130_fd_sc_hd__maj3_2", "pin": "_1_/C", "net": "a", "arrival": 7.0e-10, "slew": 1.2e-10},
        {"instance": "_1_", "cell": "sky130_fd_sc_hd__maj3_2", "pin": "_1_/X", "net": "b", "arrival": 1.4e-09, "capacitance": 8.0e-15, "slew": 1.4e-10},
    ],
    "data_arrival_time": 1.4e-09, "margin": 3.0e-10, "required_time": 1.0e-09, "slack": -4.0e-10,
}


def test_path_units_and_stage_delay():
    p = R.parse_path(CHECK, with_stages=True)
    assert (p["check"], p["slack_ns"], p["arrival_ns"], p["required_ns"], p["depth"]) == ("setup", -0.4, 1.4, 1.0, 2)
    assert p["stages"][2] == {"pin": "_1_/X", "cell": "sky130_fd_sc_hd__maj3_2", "net": "b", "arrival_ns": 1.4, "delay_ns": 0.7, "slew_ns": 0.14, "load_pf": 0.008}
    assert "stages" not in R.parse_path(CHECK, with_stages=False)


def test_warning_before_json_is_kept_not_dropped(tmp_path):
    f = tmp_path / "v.json"
    f.write_text("Warning 1010: No common period was found between clocks clk and clk_slow.\n" + json.dumps({"checks": [CHECK]}))
    warnings = []
    assert len(R.load_checks(f, warnings)) == 1
    assert warnings == ["Warning 1010: No common period was found between clocks clk and clk_slow."]


def test_garbage_before_json_is_an_error(tmp_path):
    f = tmp_path / "v.json"
    f.write_text('Error: something\n{"checks": []}')
    with pytest.raises(R.ParseError):
        R.load_checks(f, [])


def test_guard_band_spef_scales_capacitance_only(tmp_path):
    src, dst = tmp_path / "a.spef", tmp_path / "b.spef"
    src.write_text("*C_UNIT 1 PF\n*D_NET n1 0.5\n*CONN\n*I g1:A I *D cell\n*CAP\n1 n1:1 0.2\n2 n1:2 g2:A 0.3\n*RES\n1 n1:1 n1:2 0.7\n*END\n")
    R.scale_spef(src, dst, 1.5)
    assert dst.read_text().splitlines() == ["*C_UNIT 1 PF", "*D_NET n1 0.75", "*CONN", "*I g1:A I *D cell", "*CAP", "1 n1:1 0.3",
                                            "2 n1:2 g2:A 0.45", "*RES", "1 n1:1 n1:2 0.7", "*END"]


def test_guard_band_is_measured_in_a_session_of_its_own():
    """OpenSTA adds a second read_spef to the parasitics already loaded, so the guard band never shares a session."""
    from sta_loop.paths import CORNERS, ROOT
    tcl = R.guard_tcl(ROOT / "n.v", ROOT / "c.sdc", CORNERS["ss"], ROOT / "o", ROOT / "o/guard.spef").splitlines()
    assert [ln for ln in tcl if ln.startswith("read_spef")] == ["read_spef o/guard.spef"]
    assert tcl[-2].endswith("> o/drv_guard.txt") and tcl[-1] == 'puts "@@DONE"'
    assert "guard" not in R.build_tcl(ROOT / "n.v", ROOT / "c.sdc", CORNERS["ss"], ROOT / "o", 3, ROOT / "p.spef")
    assert R.DRV_GUARD_CAP_SCALE >= 1.0
