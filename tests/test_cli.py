"""CLI argument handling: repeatable what-if options, port-driven nets in `drv`, one-line errors that name the valid choices.
No EDA tool is launched here: OpenSTA runs are replaced by a stub that records the constraint file it was given."""
import json

import pytest

from sta_loop import cli, cluster, netlist as N, sdc, ws as W

SDC = """create_clock -name clk -period 10 [get_ports clk]
set_clock_uncertainty -setup 0.25 [get_clocks clk]
set_clock_uncertainty -hold 0.10 [get_clocks clk]
set_driving_cell -lib_cell sky130_fd_sc_hd__buf_2 -pin X [get_ports {a d*}]
set_input_transition 3.0 [get_ports b]
set_false_path -from [get_ports a]
set_multicycle_path 2 -setup -from [get_ports b]
"""
NETLIST = """module t (a, b, clk, y);
 input a;
 input b;
 input clk;
 output y;
 wire n1;
 sky130_fd_sc_hd__nand2_1 g1 (.A(a), .B(b), .Y(n1));
 sky130_fd_sc_hd__inv_1 g2 (.A(n1), .Y(y));
endmodule
"""
PATH = {"group": "clk", "launch_clock": "clk", "capture_clock": "clk", "startpoint": "a", "endpoint": "r[0]_reg/D", "slack_ns": -1.0,
        "arrival_ns": 2.0, "required_ns": 1.0, "depth": 1, "stages": []}


class Ran(Exception):
    pass


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """A workspace with constraints, a netlist and one recorded run (two violating setup paths in one cluster, one DRV pin on port b)."""
    (tmp_path / "c.sdc").write_text(SDC)
    (tmp_path / "n.v").write_text(NETLIST)
    (tmp_path / "drv.json").write_text(json.dumps({"max_slew": [{"pin": "g1/B", "limit": 1.5, "value": 3.0, "slack": -1.5},
                                                                 {"pin": "g2/A", "limit": 1.5, "value": 1.6, "slack": -0.1}],
                                                    "max_capacitance": [], "max_fanout": []}))
    rep = {"run_id": "r1", "corners": {"ss": {"violators": {"setup": [PATH, PATH | {"endpoint": "r[1]_reg/D", "slack_ns": -0.5}]},
                                              "drv": {"detail": str(tmp_path / "drv.json")}},
                                       "ff": {"violators": {"hold": []}}}}
    (tmp_path / "rep.json").write_text(json.dumps(rep))
    st = {"workspace": str(tmp_path), "sdc": str(tmp_path / "c.sdc"), "proofs": [],
          "current": {"netlist": str(tmp_path / "n.v"), "spef": "x", "run_id": "r1"}, "runs": [{"run_id": "r1", "report": str(tmp_path / "rep.json")}]}
    (tmp_path / "state.json").write_text(json.dumps(st))
    seen = {}

    def fake_sta(ws_, st_, files, sdc_file, label):
        seen["text"], seen["label"] = sdc_file.read_text(), label
        raise Ran()
    monkeypatch.setattr(W, "sta", fake_sta)
    return str(tmp_path), seen


def run(capsys, *argv):
    """-> (exit code, stdout) of one CLI call."""
    code = 0
    try:
        cli.main(list(argv))
    except SystemExit as e:
        code = e.code
    return code, capsys.readouterr().out


def err(capsys, *argv):
    code, text = run(capsys, *argv)
    assert code == 2
    return json.loads(text)["message"]


def test_whatif_options_take_several_values_and_repeat(ws, capsys):
    w, seen = ws
    for argv in (["--drop-line", "6", "7"], ["--drop-line", "6", "--drop-line", "7"]):
        with pytest.raises(Ran):
            cli.main(["whatif", "--ws", w] + argv)
        assert "set_false_path" not in seen["text"] and "set_multicycle_path" not in seen["text"] and seen["label"] == "whatif-drop"
    a, b = "set_false_path -from [get_ports b]", "set_clock_uncertainty -setup 0.5 [get_clocks clk]"
    for argv in (["--add-line", a, b], ["--add-line", a, "--add-line", b]):
        with pytest.raises(Ran):
            cli.main(["whatif", "--ws", w] + argv)
        assert seen["text"] == SDC + a + "\n" + b + "\n"
    r2, r3 = "set_clock_uncertainty -setup 0.1 [get_clocks clk]", "set_clock_uncertainty -hold 0.2 [get_clocks clk]"
    for argv in (["--replace-line", "2", "3", "--with-text", r2, r3], ["--replace-line", "2", "--with-text", r2, "--replace-line", "3", "--with-text", r3]):
        with pytest.raises(Ran):
            cli.main(["whatif", "--ws", w, "--drop-line", "7", "--add-line", a] + argv)
        lines = seen["text"].splitlines()
        assert lines[1:3] == [r2, r3] and lines[-1] == a and len(lines) == 7 and seen["label"] == "whatif-drop-replace-add"
    assert (tmp := json.loads((W.path(w) / "state.json").read_text()))["sdc"].endswith("c.sdc") and "runs" in tmp   # nothing applied


def test_whatif_bad_arguments_are_refused_before_any_run(ws, capsys):
    w, seen = ws
    assert "one text per line: got 2 line(s) and 1 text(s)" in err(capsys, "whatif", "--ws", w, "--replace-line", "2", "3", "--with-text", "x")
    assert "Exception lines in this SDC" in (m := err(capsys, "whatif", "--ws", w, "--drop-line", "2")) and "[6, 7]" in m
    assert "constraint lines" in err(capsys, "whatif", "--ws", w, "--replace-line", "99", "--with-text", "x")
    assert "replaced twice" in err(capsys, "whatif", "--ws", w, "--replace-line", "2", "2", "--with-text",
                                   "set_clock_uncertainty 1 [get_clocks clk]", "set_clock_uncertainty 2 [get_clocks clk]")
    assert "same command" in err(capsys, "whatif", "--ws", w, "--replace-line", "2", "--with-text", "set_false_path -from [get_ports a]")
    # one value = one command: no second command smuggled in behind a separator
    assert "one constraint command per value" in err(capsys, "whatif", "--ws", w, "--add-line", "set_false_path -from a; set_load 1 [all_outputs]")
    assert "same command" in err(capsys, "whatif", "--ws", w, "--replace-line", "2", "--with-text", "set_clock_uncertainty 1 [all_clocks]\nset_false_path -to x")
    assert not seen


def test_whatif_library_call_keeps_the_single_replace_form(ws):
    w, seen = ws
    with pytest.raises(Ran):
        sdc.whatif(w, W.load(w), replace=(2, "set_clock_uncertainty -setup 0.1 [get_clocks clk]"))
    assert seen["text"].splitlines()[1] == "set_clock_uncertainty -setup 0.1 [get_clocks clk]"


def test_drv_marks_port_driven_nets_and_cites_their_drive_constraints(ws, capsys):
    w, _ = ws
    code, text = run(capsys, "drv", "--ws", w)
    nets = {d["net"]: d for d in json.loads(text)["nets"]}
    b, n1 = nets["b"], nets["n1"]
    assert code == 0 and b["driver"] == "port b" and b["driver_cell"] is None   # existing keys unchanged
    assert b["driver_kind"] == "input_port" and b["driver_port"] == "b"
    assert b["port_drive_constraints"] == [{"line": 5, "text": "set_input_transition 3.0 [get_ports b]"}]
    assert n1["driver_kind"] == "cell" and n1["driver_cell"] == "sky130_fd_sc_hd__nand2_1" and "driver_port" not in n1
    assert [e["line"] for e in sdc.port_drive(SDC, "a")] == [4] and [e["line"] for e in sdc.port_drive(SDC, "din[3]")] == [4]
    assert sdc.port_drive(SDC, "clk") == [] and sdc.port_drive("set_input_transition 1 [all_inputs]\n", "clk")
    # without the constraints (other callers) the marker is still there
    st = W.load(w)
    d = cluster.drv_clusters(W.report_of(st), N.read(st["current"]["netlist"]))["nets"]
    assert next(x for x in d if x["net"] == "b")["driver_kind"] == "input_port"
    code, text = run(capsys, "net", "--ws", w, "--name", "b", "nosuch")
    rows = json.loads(text)["nets"]
    assert rows[0]["driver"]["port"] == "b" and rows[0]["driver"]["port_drive_constraints"][0]["line"] == 5 and "no such net" in rows[1]["error"]


def test_bad_cluster_index_port_and_file_give_one_line_errors(ws, capsys):
    w, _ = ws
    assert "valid ids: S01" in err(capsys, "path", "--ws", w, "--cluster", "S09")
    assert "valid ids: S01" in err(capsys, "check-crossing", "--ws", w, "--cluster", "s01")
    assert "has 2 paths; --index must be 0..1" in err(capsys, "path", "--ws", w, "--cluster", "S01", "--index", "2")
    code, text = run(capsys, "path", "--ws", w, "--cluster", "S01", "--index", "1")
    assert code == 0 and json.loads(text)["path"]["endpoint"] == "r[1]_reg/D"
    for argv in (["path", "--ws", w, "--cluster", "S01", "--index", "-1"], ["clusters", "--ws", w, "--top", "-1"],
                 ["drv", "--ws", w, "--top", "-2"], ["net", "--ws", w, "--name", "b", "--loads", "-1"]):
        code, text = run(capsys, *argv)   # a negative count used to slice from the wrong end without a word
        assert code == 2 and text == ""
    assert "input ports: a b clk" in err(capsys, "check-reset-sync", "--ws", w, "--port", "rstn")
    assert W.load(w)["proofs"] == []   # a mistyped port is not recorded as a proof
    assert "No such file" in err(capsys, "eco", "--ws", w, "--ops", "/nonexistent.json", "--reason", "x")
    assert "no workspace at" in err(capsys, "sdc", "--ws", w + "/nosuch")


def test_long_proof_lists_are_cut_in_the_printout_only():
    res = {"proof_id": "V01", "reasons": [str(i) for i in range(50)], "chain": ["a"]}
    cut = cli._brief(res, ("reasons", "chain"))
    assert len(cut["reasons"]) == 20 and cut["reasons_total"] == 50 and "V01/result.json" in cut["truncated"] and cut["chain"] == ["a"]
    assert len(res["reasons"]) == 50
