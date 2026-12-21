"""Structural checks through ECO buffers, path under a what-if run, and amending a recorded finding (no tools unless marked)."""
import json
import shutil

import pytest

from sta_loop import cli, evidence, ledger, netlist as N, opensta, pathview, run as R, sdc, view, ws as W
from sta_loop.paths import ROOT

S03 = ROOT / "bench" / "scenarios" / "s03"
DLY, BUF = "sky130_fd_sc_hd__dlygate4sd1_1", "sky130_fd_sc_hd__buf_4"

SYNC = """module t (clk, clk_b, rst_n_async, d, q, x, tap);
 input clk;
 input clk_b;
 input rst_n_async;
 input d;
 output q;
 output x;
 output tap;
 wire one; wire f0; wire rst_n; wire l; wire s1;
 sky130_fd_sc_hd__conb_1 tie (.HI(one));
 sky130_fd_sc_hd__dfrtp_1 ff0 (.D(one), .Q(f0), .RESET_B(rst_n_async), .CLK(clk));
 sky130_fd_sc_hd__dfrtp_1 ff1 (.D(f0), .Q(rst_n), .RESET_B(rst_n_async), .CLK(clk));
 sky130_fd_sc_hd__dfrtp_1 r (.D(d), .Q(l), .RESET_B(rst_n), .CLK(clk));
 sky130_fd_sc_hd__dfxtp_1 c1 (.D(l), .Q(s1), .CLK(clk_b));
 sky130_fd_sc_hd__dfxtp_1 c2 (.D(s1), .Q(x), .CLK(clk_b));
 sky130_fd_sc_hd__buf_1 o (.A(l), .X(q));
endmodule
"""


def _nl(tmp_path, text):
    f = tmp_path / "n.v"
    f.write_text(text)
    return N.read(f)


def _cut(text, load, net, cells):
    """Put `cells` (library cell names, in series) between `net` and the pin of `load` that reads it."""
    body, prev = "", net
    for i, c in enumerate(cells):
        pins = N.libinfo()[c]["pins"]
        a = next(p for p, v in pins.items() if v["dir"] == "input")
        y = next(p for p, v in pins.items() if v["dir"] == "output")
        more = "".join(f", .{p}({prev})" for p, v in pins.items() if v["dir"] == "input" and p != a)
        body += f" wire {net}_e{i};\n {c} eco_{net}_{i} (.{a}({prev}){more}, .{y}({net}_e{i}));\n"
        prev = f"{net}_e{i}"
    head, line, tail = text.partition(next(ln for ln in text.splitlines() if f" {load} (" in ln))
    return head + line.replace(f"({net})", f"({prev})") + tail.replace("endmodule", body + "endmodule")


def test_reset_synchronizer_is_seen_through_eco_buffers_but_not_through_logic(tmp_path):
    rs = lambda text: evidence.reset_synchronizer(_nl(tmp_path, text), "rst_n_async")
    plain = rs(SYNC)
    assert plain["verdict"] == "CONFIRMED" and plain["chain"] == ["ff0", "ff1"] and plain["cells_between_stages"] == [] and "note_cells_between_stages" not in plain
    # a hold delay cell, two in series, a buffer: the structure is intact and the result says what sits between the stages
    for cells in ([DLY], [DLY, DLY], [BUF], [BUF, DLY]):
        r = rs(_cut(SYNC, "ff1", "f0", cells))
        assert r["verdict"] == "CONFIRMED" and r["chain"] == ["ff0", "ff1"] and r["synchronized_output_net"] == "rst_n", cells
        assert [(b["from"], b["to"], [c["cell"] for c in b["cells"]]) for b in r["cells_between_stages"]] == [("ff0", "ff1", cells)]
        assert "settle" in r["note_cells_between_stages"]
    # a buffer on the reset port itself, in front of both flops (a repeater) was and stays accepted
    assert rs(SYNC.replace("endmodule", f" wire rb;\n {BUF} rep (.A(rst_n_async), .X(rb));\nendmodule").replace(".RESET_B(rst_n_async)", ".RESET_B(rb)"))["verdict"] == "CONFIRMED"
    # anything that is not a buffer between the stages: not a synchronizer
    for cells in (["sky130_fd_sc_hd__inv_2"], ["sky130_fd_sc_hd__and2_1"], [DLY, "sky130_fd_sc_hd__nand2_1"], ["sky130_fd_sc_hd__inv_2", "sky130_fd_sc_hd__inv_2"]):
        r = rs(_cut(SYNC, "ff1", "f0", cells))
        assert r["verdict"] == "NOT_CONFIRMED" and r["chain"] == ["ff0"] and r["cells_between_stages"] == [], cells
    # the first stage observed elsewhere, directly or behind the delay cell, or at an output port
    two = _cut(SYNC, "ff1", "f0", [DLY])
    assert rs(two.replace(".D(d), .Q(l)", ".D(f0_e0), .Q(l)"))["verdict"] == "NOT_CONFIRMED"
    assert rs(SYNC.replace(".D(d), .Q(l)", ".D(f0), .Q(l)"))["verdict"] == "NOT_CONFIRMED"
    assert rs(SYNC.replace("endmodule", " assign tap = f0;\nendmodule"))["verdict"] == "NOT_CONFIRMED"
    assert rs(two.replace("endmodule", f" {BUF} t1 (.A(f0_e0), .X(tap));\nendmodule"))["verdict"] == "NOT_CONFIRMED"


def test_crossing_check_is_seen_through_eco_buffers_but_not_through_logic(tmp_path):
    cs = lambda text: evidence.crossing_synchronizers(_nl(tmp_path, text), ["c1/D"])
    r = cs(SYNC)
    assert r["verdict"] == "CONFIRMED" and (r["endpoints"][0]["stage1"], r["endpoints"][0]["stage2"]) == ("c1", "c2") and "cells_between_stages" not in r["endpoints"][0]
    for cells in ([DLY], [BUF, DLY]):
        row = cs(_cut(SYNC, "c2", "s1", cells))["endpoints"][0]
        assert row["verdict"] == "CONFIRMED" and row["stage2"] == "c2" and [c["cell"] for c in row["cells_between_stages"][0]["cells"]] == cells
    assert cs(_cut(SYNC, "c1", "l", [DLY]))["verdict"] == "CONFIRMED"                 # buffer in front of the first stage: as before
    for cells in (["sky130_fd_sc_hd__inv_2"], ["sky130_fd_sc_hd__and2_1"]):
        assert cs(_cut(SYNC, "c2", "s1", cells))["verdict"] == "NOT_CONFIRMED", cells   # logic between the stages
        assert cs(_cut(SYNC, "c1", "l", cells))["verdict"] == "NOT_CONFIRMED", cells    # logic in the crossing
    assert cs(_cut(SYNC, "c2", "s1", [DLY]).replace("endmodule", f" {BUF} t1 (.A(s1_e0), .X(tap));\nendmodule"))["verdict"] == "NOT_CONFIRMED"
    assert cs(SYNC.replace("endmodule", " assign tap = s1;\nendmodule"))["verdict"] == "NOT_CONFIRMED"


def test_sinks_follow_buffers_forward_like_root_driver_follows_them_back(tmp_path):
    nl = _nl(tmp_path, _cut(SYNC, "ff1", "f0", [DLY, BUF]))
    s = nl.sinks("f0")
    assert s == {"loads": [("ff1", "D")], "through": ["eco_f0_0", "eco_f0_1"], "ports": []}
    assert nl.root_driver(nl.net_of("ff1", "D")) == ("ff0", "Q")
    assert nl.sinks("l")["ports"] == ["q"] and ("c1", "D") in nl.sinks("l")["loads"]


# ---- path under a what-if run ----

def _stage(pin, arr):
    return {"pin": pin, "cell": "c", "net": "n1", "arrival_ns": arr, "delay_ns": None, "slew_ns": 0.1, "load_pf": 0.01}


@pytest.fixture
def pws(tmp_path, monkeypatch):
    """A workspace whose what-if run shows a failing endpoint that the current run does not (no tools are run)."""
    for m in (pathview, cli, W):
        monkeypatch.setattr(m, "ROOT", tmp_path)
    monkeypatch.setattr(pathview, "rel", lambda p: str(p).replace(str(tmp_path) + "/", ""))
    monkeypatch.setattr(R, "tool_version", lambda: "test")
    (tmp_path / "n.v").write_text(SYNC)
    (tmp_path / "c.sdc").write_text("set_multicycle_path 4 -setup -to [get_cells r]\n")
    (tmp_path / "w.sdc").write_text("# dropped\n")
    (tmp_path / "p.spef").write_text("*SPEF\n")
    f = lambda n: {"path": n, "sha256": R.sha256(tmp_path / n)}
    hidden = {"group": "clk", "check": "setup", "launch_clock": "clk", "capture_clock": "clk", "startpoint": "d", "endpoint": "r/D", "slack_ns": -1.25,
              "arrival_ns": 3.0, "required_ns": 1.75, "depth": 1, "stages": [_stage("d", 0.0), _stage("r/D", 3.0)]}

    def rep(rid, sdc_file, setup):
        r = {"run_id": rid, "top": "t", "netlist": f("n.v"), "sdc": f(sdc_file), "parasitics": {"kind": "x"} | f("p.spef"),
             "corners": {"ss": {"violators": {"setup": setup, "hold": []}}, "ff": {"violators": {"setup": [], "hold": []}}}}
        (tmp_path / f"{rid}.json").write_text(json.dumps(r))
        return {"run_id": rid, "report": f"{rid}.json", "label": "whatif-drop" if setup else "init"}
    st = {"workspace": str(tmp_path), "top": "t", "sdc": "c.sdc", "current": {"netlist": "n.v", "spef": "p.spef", "run_id": "r0"},
          "runs": [rep("r0", "c.sdc", []), rep("wi", "w.sdc", [hidden])], "proofs": [], "eco": [], "proposals": [], "findings": []}
    (tmp_path / "state.json").write_text(json.dumps(st))
    asked = []

    def fake_tcl(script, log, timeout=900):
        text = script.read_text()
        asked.append(text)
        chk = {"path_group": "clk", "path_type": "max", "startpoint": "d", "endpoint": "r/D", "slack": 2.5e-9, "data_arrival_time": 3e-9,
               "required_time": 5.5e-9, "source_path": [{"pin": "d", "arrival": 0.0}, {"pin": "r/D", "arrival": 3e-9, "net": "n1"}]}
        (script.parent / "path.json").write_text(json.dumps({"checks": [] if "RESET_B" in text else [chk]}))
        log.write_text("@@DONE\n")
        return "@@DONE\n"
    monkeypatch.setattr(opensta, "run_tcl", fake_tcl)
    return str(tmp_path), asked


def _cli(capsys, *argv):
    code = 0
    try:
        cli.main(list(argv))
    except SystemExit as e:
        code = e.code
    return code, json.loads(capsys.readouterr().out)


def test_path_shows_a_hidden_path_under_the_what_if_run_that_exposes_it(pws, capsys):
    ws, asked = pws
    code, d = _cli(capsys, "path", "--ws", ws, "--cluster", "S01")                  # hidden under the constraints in force
    assert code == 2 and "no violating clusters" in d["message"]
    code, d = _cli(capsys, "path", "--ws", ws, "--whatif", "wi", "--cluster", "S01")
    assert code == 0 and d["run_id"] == "wi" and d["path"]["slack_ns"] == -1.25 and [s["pin"] for s in d["path"]["stages"]] == ["d", "r/D"]
    assert d["is_design_in_force"] and d["constraints"] == "w.sdc" and "analysis only" in d["view"]
    code, d = _cli(capsys, "path", "--ws", ws, "--whatif", "wi", "--endpoint", "r/D")   # failing there: read from that run, no new query
    assert code == 0 and d["run_id"] == "wi" and d["path"]["slack_ns"] == -1.25 and not asked
    # under the constraints in force the endpoint passes: one query, with the inputs of the current run, recorded as a run
    code, d = _cli(capsys, "path", "--ws", ws, "--endpoint", "r/D")
    assert code == 0 and d["run_id"].startswith("path-setup-") and d["path"]["slack_ns"] == 2.5 and len(asked) == 1
    assert "read_sdc c.sdc" in asked[0] and "-path_delay max -to [get_pins {r/D}]" in asked[0] and "read_spef p.spef" in asked[0]
    st = W.load(ws)
    q = json.loads((ROOT.__class__(ws) / st["runs"][-1]["report"]).read_text())
    assert st["runs"][-1]["run_id"] == d["run_id"] and q["kind"] == "path_query" and q["inputs_of_run"] == "r0" and q["sdc"]["path"] == "c.sdc"
    code, d = _cli(capsys, "path", "--ws", ws, "--whatif", "wi", "--endpoint", "r/D", "--check", "hold")
    assert code == 0 and "-path_delay min" in asked[-1] and "read_sdc w.sdc" in asked[-1] and "ff_n40C" in asked[-1]
    code, d = _cli(capsys, "path", "--ws", ws, "--endpoint", "ff0/RESET_B")         # no constrained path: said, not invented
    assert code == 0 and d["path"] is None and "no constrained setup path" in d["note"]
    code, d = _cli(capsys, "path", "--ws", ws, "--endpoint", "x")                   # an output port
    assert code == 0 and "[get_ports {x}]" in asked[-1]


def test_path_refuses_what_it_cannot_measure(pws, capsys):
    ws, asked = pws
    for argv in (["--endpoint", "nope/D"], ["--endpoint", "d"], ["--whatif", "zz", "--cluster", "S01"], ["--cluster", "S01", "--endpoint", "r/D"], []):
        code, d = _cli(capsys, "path", "--ws", ws, *argv)
        assert code == 2 and d["error"] == "WsError", argv
    _cli(capsys, "path", "--ws", ws, "--endpoint", "r/D")
    q = W.load(ws)["runs"][-1]["run_id"]
    code, d = _cli(capsys, "path", "--ws", ws, "--whatif", q, "--endpoint", "r/D")   # a path query is not a timing run
    assert code == 2 and "path query" in d["message"]
    n = len(asked)
    (ROOT.__class__(ws) / "w.sdc").write_text("# edited after the run\n")           # inputs changed since the run: no number
    code, d = _cli(capsys, "path", "--ws", ws, "--whatif", "wi", "--endpoint", "x")
    assert code == 2 and "changed since run wi" in d["message"] and len(asked) == n


@pytest.mark.tools
@pytest.mark.skipif(not S03.exists(), reason="run `sta-loop bench` first")
def test_path_query_agrees_with_the_what_if_run_it_is_made_on():
    shutil.rmtree(W.WORK / "pytest-g5", ignore_errors=True)
    W.init(S03, "pytest-g5")
    st = W.load("pytest-g5")
    line = next(e["line"] for e in sdc.entries((ROOT / st["sdc"]).read_text()) if e["command"] == "set_multicycle_path" and "-setup" in e["text"])
    wi = sdc.whatif("pytest-g5", st, drop=[line])
    rep = pathview.full_report(st, wi["run_id"])
    hidden = [p for p in rep["corners"]["ss"]["violators"]["setup"]
              if p["endpoint"] not in {q["endpoint"] for q in W.report_of(st)["corners"]["ss"]["violators"]["setup"]}]
    assert hidden, "dropping a multicycle exposes its paths"
    p = hidden[0]
    q = pathview.query("pytest-g5", st, rep, p["endpoint"], "setup")
    assert q["paths"][0]["slack_ns"] == p["slack_ns"] and q["paths"][0]["stages"] == p["stages"] and q["sdc"] == rep["sdc"]
    now = pathview.endpoint_path("pytest-g5", st, pathview.full_report(st, None), p["endpoint"], "setup")   # in force: relaxed, so it passes
    assert now["path"]["slack_ns"] > 0 > p["slack_ns"] and now["run_id"].startswith("path-setup-")


@pytest.mark.tools
@pytest.mark.skipif(not S03.exists(), reason="run `sta-loop bench` first")
def test_status_and_report_show_an_amended_finding(tmp_path, capsys):
    shutil.rmtree(W.WORK / "pytest-g5b", ignore_errors=True)
    W.init(S03, "pytest-g5b")
    st = W.load("pytest-g5b")
    (tmp_path / "f.json").write_text(json.dumps({"class": "design_rule", "disposition": "reported", "title": "t", "subject": "s", "explanation": "e",
                                                 "evidence": {"runs": [st["current"]["run_id"]]}}))
    (tmp_path / "a.json").write_text(json.dumps({"clusters": ["S01"], "explanation": "corrected"}))
    assert _cli(capsys, "finding", "--ws", "pytest-g5b", "--json", str(tmp_path / "f.json"))[1]["revision"] == 1
    assert _cli(capsys, "finding", "--ws", "pytest-g5b", "--json", str(tmp_path / "f.json"), "--reason", "x")[0] == 2    # --reason belongs to --amend
    assert _cli(capsys, "finding", "--ws", "pytest-g5b", "--amend", "F01", "--json", str(tmp_path / "a.json"))[0] == 2   # an amendment says why
    code, a = _cli(capsys, "finding", "--ws", "pytest-g5b", "--amend", "F01", "--json", str(tmp_path / "a.json"), "--reason", "cluster was missing")
    assert code == 0 and a["revision"] == 2 and a["clusters"] == ["S01"] and a["history"][0]["clusters"] == []
    row = _cli(capsys, "status", "--ws", "pytest-g5b")[1]["findings"][0]
    assert (row["revision"], row["clusters"], row["amended_fields"]) == (2, ["S01"], ["clusters", "explanation"]) and row["amended"]
    rep = _cli(capsys, "report", "--ws", "pytest-g5b")[1]
    assert rep["findings"][0]["clusters"] == ["S01"] and rep["findings"][0]["explanation"] == "corrected" and len(rep["findings"]) == 1
    assert rep["amended_findings"] == [{"finding": "F01", "revision": 2, "amended": a["amended"], "reason": "cluster was missing",
                                        "fields_changed_last": ["clusters", "explanation"], "earlier_versions": 1}]


# ---- amending a finding ----

def _ledger_ws(tmp_path):
    def run(rid, ends):
        hold = [{"endpoint": e, "slack_ns": s, "stages": [{"pin": e, "cell": "dfxtp_1", "net": "n_" + e[0]}]} for e, s in ends.items()]
        (tmp_path / f"{rid}.json").write_text(json.dumps({"run_id": rid, "corners": {"ss": {"violators": {"setup": [], "hold": []}}, "ff": {"violators": {"setup": [], "hold": hold}}}}))
        return {"run_id": rid, "report": str(tmp_path / f"{rid}.json"), "label": rid}

    def attempt(eid, ops, accepted):
        (tmp_path / f"{eid}.json").write_text(json.dumps(ops))
        return {"id": eid, "ops": str(tmp_path / f"{eid}.json"), "accepted": accepted, "post_run_id": "post-" + eid, "time": "2026-01-01T00:00:00",
                "gates": {"setup_not_worse": {"pass": True}, "hold_not_worse": {"pass": accepted}}}
    return {"workspace": "w", "runs": [run("r0", {"a_reg/D": -0.08, "b_reg/D": -0.02}), run("r1", {})], "proofs": [{"id": "V01"}],
            "proposals": [], "findings": [], "current": {"run_id": "r0"},
            "eco": [attempt("E01", [{"op": "hold_delay", "pin": "a_reg/D"}], False), attempt("E02", [{"op": "resize", "instance": "u9"}], True)]}


def test_amend_keeps_history_and_runs_every_ledger_check_again(tmp_path):
    st = _ledger_ws(tmp_path)
    f = {"class": "real_violation", "disposition": "eco_rejected", "title": "hold", "subject": "a_reg", "explanation": "e", "clusters": [],
         "violation": {"run": "r0", "check": "hold", "endpoints": ["a_reg/D"]}, "evidence": {"runs": ["r0"], "eco": ["E01"]}}
    first = dict(ledger.add(tmp_path, st, f))
    assert first["revision"] == 1 and "history" not in first

    def refused(changes, reason="why", fid="F01"):
        before = json.dumps(st["findings"])
        with pytest.raises(ledger.LedgerError):
            ledger.amend(tmp_path, st, fid, changes, reason)
        assert json.dumps(st["findings"]) == before                                  # a refused amendment changes nothing
    refused({"clusters": ["H01"]}, reason="")                                        # says why
    refused({"clusters": ["H01"]}, fid="F09")
    refused({})
    refused({"clusters": []})                                                        # changes nothing
    refused({"cluster": ["H01"]})                                                    # unknown field: not silently dropped
    refused({"clusters": "H01"})
    refused({"title": ""})
    refused({"evidence": {"runs": ["nope"]}})                                        # citations must exist
    refused({"evidence": {"runs": []}})
    refused({"evidence": {"run": ["r0"]}})
    # a class or disposition whose requirements are not met
    refused({"disposition": "eco_fixed"})                                            # cites no accepted ECO
    refused({"disposition": "eco_partial"})
    refused({"class": "constraint_bug", "disposition": "proposed_sdc"})              # no proposal, so no proof
    refused({"class": "unjustified_exception", "disposition": "reported"})           # no failed proof cited
    refused({"class": "constraint_bug_protected"})                                   # disposition does not belong to the class
    refused({"disposition": "eco_not_attempted", "evidence": {"eco": []}, "no_eco_reason": "x"})   # E01 did act on the path
    refused({"evidence": {"eco": ["E01", "E02"]}})                                   # eco_rejected citing an accepted ECO
    refused({"violation": {"run": "r0", "check": "hold", "endpoints": ["c_reg/D"]}})  # does not fail there
    refused({"violation": {"run": "r1", "check": "hold"}})                           # run not cited

    a = ledger.amend(tmp_path, st, "F01", {"clusters": ["H01"], "explanation": "better"}, "cluster was missing")
    assert (a["id"], a["revision"], a["clusters"], a["explanation"], a["time"]) == ("F01", 2, ["H01"], "better", first["time"])
    assert a["amended_fields"] == ["clusters", "explanation"] and a["amend_reason"] == "cluster was missing" and a["amended"]
    assert a["history"] == [{k: v for k, v in first.items() if k != "id"}]           # the original, whole, with its time
    assert a["violation"]["endpoints"] == ["a_reg/D"] and a["rejected_eco"][0]["id"] == "E01"   # derived parts are made again by the checks
    # widening the violation: checked against the cited run like a new entry
    b = ledger.amend(tmp_path, st, "F01", {"violation": {"run": "r0", "check": "hold"}}, "both endpoints")
    assert b["revision"] == 3 and b["violation"]["endpoints"] == ["a_reg/D", "b_reg/D"] and [h["revision"] for h in b["history"]] == [1, 2]
    assert b["history"][1]["amend_reason"] == "cluster was missing" and b["history"][1]["clusters"] == ["H01"]
    # a disposition whose requirements ARE met is allowed, and the open-violation record goes with the old disposition
    c = ledger.amend(tmp_path, st, "F01", {"disposition": "eco_partial", "evidence": {"eco": ["E01", "E02"]}}, "E02 was accepted")
    assert c["disposition"] == "eco_partial" and "violation" not in c and "rejected_eco" not in c and c["evidence"]["runs"] == ["r0"]
    assert c["history"][2]["violation"]["endpoints"] == ["a_reg/D", "b_reg/D"]
    saved = json.loads((tmp_path / "state.json").read_text())["findings"]
    assert len(saved) == 1 and saved[0]["revision"] == 4 and len(saved[0]["history"]) == 3
    # the checks run against the workspace as it is now: once nothing fails, the entry cannot go back to "open"
    st["current"]["run_id"] = "r1"
    refused({"disposition": "eco_rejected", "evidence": {"eco": ["E01"]}, "violation": {"run": "r0", "check": "hold"}})
    # a finding recorded before amendments existed (no revision field) is amended the same way
    st["findings"][0] = {k: v for k, v in first.items() if k != "revision"} | {"disposition": "eco_partial", "evidence": first["evidence"] | {"eco": ["E02"]}}
    d = ledger.amend(tmp_path, st, "F01", {"subject": "a_reg/D"}, "name the pin")
    assert d["revision"] == 2 and d["history"][0]["revision"] == 1


def test_gate_views_follow_the_amended_citations(tmp_path, monkeypatch):
    monkeypatch.setattr(view, "ROOT", tmp_path)
    base = ["create_clock -name clk -period 10 [get_ports clk]", "set_clock_uncertainty -setup 1.5 [get_clocks clk]",
            "set_multicycle_path 4 -setup -from [get_cells x*] -to [get_cells y*]"]
    (tmp_path / "w" / "whatif").mkdir(parents=True)
    (tmp_path / "c.sdc").write_text("\n".join(base) + "\n")
    (tmp_path / "intent.md").write_text("clk: uncertainty budget 0.25 ns setup\n")
    st = {"workspace": "w", "sdc": "c.sdc", "sdc_original": "c.sdc", "intent": "intent.md", "runs": [], "findings": [], "proposals": [], "proofs": [{"id": "V01", "verdict": "REFUTED"}], "eco": []}
    for name, lines in {"unc": [base[0], "set_clock_uncertainty -setup 0.25 [get_clocks clk]", base[2]], "drop": base[:2],
                        "mcp2": base[:2] + ["set_multicycle_path 2 -setup -from [get_cells x*] -to [get_cells y*]"]}.items():
        f = tmp_path / "w" / "whatif" / f"{name}.sdc"
        f.write_text("\n".join(lines) + "\n")
        (tmp_path / "w" / f"{name}.json").write_text(json.dumps({"sdc": {"path": f"w/whatif/{name}.sdc", "sha256": R.sha256(f)}}))
        st["runs"].append({"run_id": name, "label": "whatif-x", "report": f"w/{name}.json"})
    st["runs"].append({"run_id": "r0", "label": "init", "report": "w/none.json"})
    common = {"title": "t", "subject": "s", "explanation": "e"}
    ledger.add(tmp_path, st, common | {"class": "unjustified_exception", "disposition": "reported", "evidence": {"runs": ["drop"], "proofs": ["V01"]}})
    ledger.add(tmp_path, st, common | {"class": "constraint_bug_protected", "disposition": "reported_protected", "evidence": {"runs": ["mcp2"]}})
    p = view.plan(st)
    assert p["suspect_exception_lines"][0]["in_flagged_view"] == "removed" and not p["set_aside_lines"] and p["findings_not_used"][0]["finding"] == "F02"
    # an ECO gated under these views, then the findings are amended
    st["eco"].append({"id": "E01", "accepted": True, "time": "2000-01-01T00:00:00",
                      "gate_views": {"set_aside_lines": [], "suspect_exception_lines": [{"findings": ["F01"]}], "findings_not_used": []}})
    assert view.amended_since(st) == []
    ledger.amend(tmp_path, st, "F01", {"title": "typo fixed"}, "text only")
    assert view.amended_since(st) == []                                              # a corrected text changes no view
    ledger.amend(tmp_path, st, "F01", {"evidence": {"runs": ["mcp2"]}}, "the proven N is 2: cite the run that states it")
    ledger.amend(tmp_path, st, "F02", {"evidence": {"runs": ["r0", "unc"]}}, "the what-if run was not cited")
    p = view.plan(st)
    h = p["suspect_exception_lines"][0]
    assert (h["in_flagged_view"], h["replaced_by"], h["what_if_runs"]) == ("replaced", "set_multicycle_path 2 -setup -from [get_cells x*] -to [get_cells y*]", ["mcp2"])
    assert [(a["line"], a["finding"], a["what_if_run"]) for a in p["set_aside_lines"]] == [(2, ["F02"], ["unc"])] and not p["findings_not_used"]
    since = view.amended_since(st)
    assert [(x["eco"], x["finding"], x["fields_amended_since"], x["revision_now"], x["finding_still_gives_a_view"]) for x in since] == [("E01", "F01", ["evidence"], 3, True)]
    # an amendment cannot turn the exception finding into a set-aside: the class decides, and the class needs its own evidence
    ledger.amend(tmp_path, st, "F01", {"class": "constraint_bug_protected", "disposition": "reported_protected"}, "wrong class")
    p = view.plan(st)
    assert not p["suspect_exception_lines"] and [i["finding"] for i in p["findings_not_used"]] == ["F01"]
    assert view.amended_since(st)[0]["finding_still_gives_a_view"] is False and view.amended_since(st)[0]["fields_amended_since"] == ["class", "disposition", "evidence"]
