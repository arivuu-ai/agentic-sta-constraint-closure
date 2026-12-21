"""The tools around the benchmark that the rounds rely on: the sandbox tool server (what an agent under test can reach),
hardened scenario generation, the second OpenROAD baseline, and grading by endpoints. No Docker, no model."""
import importlib
import io
import json
import random
import sys

import pytest

from bench import score, seed as S, strong_baseline
from sta_loop import phys, run as R


@pytest.fixture
def sbx(tmp_path, monkeypatch):
    """The tool server of run `w1` on scenario `x01`, with the repository replaced by a directory of stand-ins."""
    monkeypatch.setenv("STA_WS", "w1")
    monkeypatch.setenv("STA_SID", "x01")
    m = importlib.reload(importlib.import_module("bench.sandbox.server"))
    root = tmp_path
    for f in ("bench/scenarios/x01/constraints.sdc", "bench/scenarios/x02/constraints.sdc", "bench/keys/x01.json", "bench/score.py",
              "designs/a/rtl/top.v", ".claude/skills/sta-triage/SKILL.md", "work/w1/state.json", "work/w1/scratch/ops.json",
              "work/w2/state.json", "src/sta_loop/eco.py", "CLAUDE.md", "build/sandbox/w1/keep"):
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text(f"content of {f}\n")
    monkeypatch.setattr(m, "ROOT", root)
    monkeypatch.setattr(m, "WORK", root / "work/w1")
    monkeypatch.setattr(m, "SCRATCH", root / "work/w1/scratch")
    monkeypatch.setattr(m, "SCEN", root / "bench/scenarios/x01")
    monkeypatch.setattr(m, "SKILL", root / ".claude/skills/sta-triage/SKILL.md")
    monkeypatch.setattr(m, "READABLE", [m.SCEN, root / "designs", m.SKILL, m.WORK])
    monkeypatch.setattr(m, "LOG", root / "build/sandbox/w1/calls.jsonl")
    monkeypatch.setattr(m, "SOCK", m.SCRATCH / ".sta.sock")
    monkeypatch.setattr(m, "serve_socket", lambda: None)
    return m, root


def test_sandbox_reads_only_the_runs_own_places(sbx):
    m, root = sbx
    for ok in ("bench/scenarios/x01/constraints.sdc", "designs/a/rtl/top.v", ".claude/skills/sta-triage/SKILL.md", "work/w1/state.json",
               str(root / "work/w1/state.json")):
        assert "content of" in m.t_read_file({"path": ok})
    (root / "work/w1/scratch/link").symlink_to(root / "bench/keys/x01.json")   # a link out of the scratch area is followed before the check
    for bad in ("bench/keys/x01.json", "bench/score.py", "bench/scenarios/x02/constraints.sdc", "bench/scenarios", "work/w2/state.json", "work",
                "src/sta_loop/eco.py", "CLAUDE.md", "build/sandbox/w1/keep", "work/w1/../w2/state.json", "designs/../CLAUDE.md",
                str(root / "bench/keys/x01.json"), "/etc/passwd", "work/w1/scratch/link", "."):
        with pytest.raises(m.Refused):
            m.t_read_file({"path": bad})
        with pytest.raises(m.Refused):
            m.t_list_dir({"path": bad})
    assert m.t_list_dir({"path": "work/w1"}).split() == ["scratch/", "state.json", "30"]


def test_sandbox_writes_only_scratch_and_never_the_tools_records(sbx):
    m, root = sbx
    m.t_write_file({"name": "p/ops.json", "content": "[]"})
    m.t_write_file({"name": "work/w1/scratch/q.json", "content": "[]"})
    assert (root / "work/w1/scratch/p/ops.json").read_text() == "[]" and (root / "work/w1/scratch/q.json").exists()
    before = (root / "work/w1/state.json").read_text()
    for bad in ("../state.json", "work/w1/state.json", "work/w2/scratch/x", "/tmp/x", "../../../bench/keys/x01.json", ".sta.sock", "work/w1/scratch/../state.json"):
        with pytest.raises(m.Refused):
            m.t_write_file({"name": bad, "content": "{}"})
    assert (root / "work/w1/state.json").read_text() == before


def test_sandbox_runs_only_this_workspaces_triage_commands(sbx):
    m, root = sbx
    ok = [["status", "--ws", "w1"], ["clusters", "--ws=w1"], ["variants", "--cell", "sky130_fd_sc_hd__buf_1"],
          ["init", "--scenario", "bench/scenarios/x01", "--ws", "w1"], ["eco", "--ws", "w1", "--ops", "work/w1/scratch/ops.json", "--reason", "x"],
          ["finding", "--ws", "w1", "--json=work/w1/scratch/ops.json"]]
    for a in ok:
        m.check_sta(a)
    bad = [["score", "--ws", "w1"], ["approve", "--ws", "w1", "--id", "P01"], ["bench", "--scenarios", "3"], ["trace", "--ws", "w1"], ["run"], [],
           ["status"], ["status", "--ws", "w2"], ["status", "--ws=w2"], ["status", "--ws", "w1", "--ws", "w2"], ["variants", "--ws", "w1"],
           ["init", "--scenario", "bench/scenarios/x02", "--ws", "w1"], ["init", "--scenario=bench/scenarios/x02", "--ws", "w1"],
           ["eco", "--ws", "w1", "--ops", "bench/keys/x01.json"], ["eco", "--ws", "w1", "--ops", "work/w2/state.json"],
           ["finding", "--ws", "w1", "--json", "work/w1/../w2/state.json"], ["eco", "--ws", "w1", "--ops", "ops.json"]]
    for a in bad:
        with pytest.raises(m.Refused):
            m.check_sta(a)
    # a refused command is not run, and is logged with the reason
    assert m.run_sta(["score", "--ws", "w1"], "tool")[0] == 2
    last = json.loads((root / "build/sandbox/w1/calls.jsonl").read_text().splitlines()[-1])
    assert last["tool"] == "sta_loop" and last["args"] == ["score", "--ws", "w1"] and "not a command of this run" in last["refused"]


def test_sandbox_offers_five_tools_and_logs_every_call(sbx, monkeypatch):
    m, root = sbx
    msgs = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}}, {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": "bench/keys/x01.json"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "read_file", "arguments": {"path": "designs/a/rtl/top.v"}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "bash", "arguments": {"command": "cat bench/keys/x01.json"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "write_file", "arguments": {"name": "../state.json", "content": "{}"}}}]
    out = io.StringIO()
    monkeypatch.setattr(sys, "stdin", io.StringIO("".join(json.dumps(x) + "\n" for x in msgs)))
    monkeypatch.setattr(sys, "stdout", out)
    m.main()
    res = {r["id"]: r["result"] for r in map(json.loads, out.getvalue().splitlines())}
    assert sorted(t["name"] for t in res[2]["tools"]) == ["list_dir", "python", "read_file", "sta_loop", "write_file"]
    assert res[3]["isError"] and res[3]["content"][0]["text"].startswith("REFUSED") and "content of bench/keys" not in json.dumps(res)
    assert "content of designs/a/rtl/top.v" in res[4]["content"][0]["text"] and res[5]["isError"] and res[6]["isError"]
    log = [json.loads(x) for x in (root / "build/sandbox/w1/calls.jsonl").read_text().splitlines()]
    assert [(x["tool"], bool(x["refused"])) for x in log] == [("read_file", True), ("read_file", False), ("bash", True), ("write_file", True)]
    assert "content" not in log[3]["args"]


def _netlist(n=40):
    return "module t;\n" + "".join(f" {S.STRONG} c{i:02d} (.A(a{i}), .X(x{i}));\n" for i in range(n)) + f" {S.WEAK} w0 (.A(a), .X(x));\nendmodule\n"


def test_hardened_decoys_are_weak_cells_off_the_critical_paths_and_reproducible(tmp_path):
    pure = tmp_path / "g.v"
    pure.write_text(_netlist())
    crit = {f"c{i:02d}" for i in range(0, 40, 2)}
    a = S.with_decoys(pure, tmp_path / "a.v", crit, "fam-trim0")
    picked = S.decoys(a)
    assert S.DECOY_MIN <= len(picked) <= S.DECOY_MAX and not set(picked) & crit and picked == sorted(set(picked))
    text = a.read_text()
    assert all(f"{S.WEAK} {i} (" in text for i in picked) and text.count(S.WEAK + " ") == 1 + len(picked)
    # nothing else differs from the fault-free netlist, and no critical cell was touched
    assert text.replace(S.WEAK + " c", S.STRONG + " c") == pure.read_text()
    # the same family tag draws the same cells; another tag draws others; a second call keeps the file
    assert S.decoys(S.with_decoys(pure, tmp_path / "b.v", crit, "fam-trim0")) == picked
    assert S.decoys(S.with_decoys(pure, tmp_path / "c.v", crit, "other-trim0")) != picked
    pure.write_text("changed")
    assert S.with_decoys(pure, tmp_path / "a.v", crit, "fam-trim0").read_text() == text
    assert S.decoys(pure) == []


def test_hardened_order_moves_the_fault_free_scenario(monkeypatch):
    plans = [[], ["a"], ["b"], ["c"], ["d"], ["e"]]
    assert S.order(list(plans), random.Random(1)) == plans            # not hardened: the fault-free one stays first
    monkeypatch.setattr(S, "HARDENED", True)
    drawn = [S.order(list(plans), random.Random(i)) for i in range(20)]
    assert all(sorted(d) == sorted(plans) for d in drawn) and len({d.index([]) for d in drawn}) > 2


def test_second_baseline_uses_margins_and_reports_the_routed_result(tmp_path, monkeypatch):
    # the recipe: margins are real and the hold margin is the loop's own routing margin
    assert float(phys.STRONG["REPAIR_HOLD_MARGIN"]) == R.HOLD_ROUTE_MARGIN_NS and float(phys.STRONG["REPAIR_SETUP_MARGIN"]) > 0
    tcl = phys.REPAIR_STRONG_TCL.read_text()
    assert all(f"::env({k})" in tcl for k in phys.STRONG) and "repair_timing -hold" in tcl and "repair_timing -setup" in tcl
    scn = tmp_path / "scenarios/x01"
    scn.mkdir(parents=True)
    (scn / "scenario.json").write_text(json.dumps({"top": "t"}))
    (scn / "constraints.sdc").write_text("create_clock -name clk -period 10 [get_ports clk]\n")
    monkeypatch.setattr(S, "SCEN", tmp_path / "scenarios")
    monkeypatch.setattr(S, "BASE", tmp_path)
    monkeypatch.setattr(strong_baseline, "BUILD", tmp_path / "build")
    seen = []
    monkeypatch.setattr(phys, "repair_strong", lambda db, sdc, out: seen.append(("repair", db.name, sdc)) or {
        "netlist": "est.v", "spef": "est.spef", "db": str(tmp_path / "est.odb"), "kind": "k", "margins": phys.STRONG, "area_before": 1.0, "area_after": 2.0})
    monkeypatch.setattr(phys, "signoff", lambda db, sdc, out, threads: seen.append(("route", sdc)) or {"netlist": "r.v", "spef": "r.spef", "route_drc_violations": 3})
    monkeypatch.setattr(R, "run", lambda nl, sdc, **k: {"label": k["label"], "sdc": sdc, "netlist": nl.name})
    monkeypatch.setattr(R, "headline", lambda rep: {"setup": {"wns_ns": -1.0, "failing_endpoints": 7 if "signoff" in rep["label"] else 1},
                                                    "hold": {"failing_endpoints": 2}, "drv_violating_pins": {"max_slew": 4, "max_capacitance": 1}})
    strong_baseline.main("x01")
    d = json.loads((tmp_path / "x01.strong.json").read_text())
    # both steps use the scenario's constraints as given; the numbers that count are those after routing
    assert [s[-1] for s in seen] == [scn / "constraints.sdc"] * 2 and seen[0][1] == "design.odb"
    assert d["after_route"]["setup"]["failing_endpoints"] == 7 and d["estimate"]["setup"]["failing_endpoints"] == 1
    assert d["after_route"]["route_drc_violations"] == 3 and d["margins"] == phys.STRONG and d["area_um2"] == [1.0, 2.0]


def _p(end, start="f/Q", check="setup", launch="clk", capture="clk", cells=()):
    return {"endpoint": end, "startpoint": start, "check": check, "launch_clock": launch, "capture_clock": capture,
            "stages": [{"pin": f"{c}/X", "net": f"n_{c}"} for c in cells]}


def test_a_finding_is_matched_to_a_fault_by_its_endpoints_not_its_words():
    checks, pred = score._locate({"id": "sdc_missing_multicycle"})
    fault = {f"u_cfg.cal_result[{i}]_reg/D" for i in range(8)}
    cal = {e: _p(e) for e in sorted(fault)}
    cpu = {f"u_cpu.r[{i}]_reg/D": _p(f"u_cpu.r[{i}]_reg/D") for i in range(30)}
    assert score._about(cal, fault, checks, pred)                                   # the finding is about these endpoints only
    assert score._about(dict(list(cal.items())[:2]), fault, checks, pred)           # a part of them, and nothing else
    assert score._about(cal | cpu, fault, checks, pred)                             # a broad finding that names at least half of the fault's
    assert not score._about(dict(list(cal.items())[:2]) | cpu, fault, checks, pred) # a broad finding that touches the fault in passing
    assert not score._about(cpu, fault, checks, pred) and not score._about({}, fault, checks, pred)
    # a hidden fault has no failing endpoint at the start: the share of the finding's own endpoints decides
    assert score._about(cal, set(), checks, pred) and not score._about(dict(list(cal.items())[:2]) | cpu, set(), checks, pred)
    # the check matters: a hold fault is not matched by setup endpoints of the same flops
    hchecks, hpred = score._locate({"id": "tight_hold_margin"})
    assert not score._about(cpu, set(cpu), hchecks, hpred) and score._about({e: p | {"check": "hold"} for e, p in cpu.items()}, set(cpu), hchecks, hpred)
    # weak cells: only failing paths through a seeded cell belong to the fault
    wchecks, wpred = score._locate({"id": "eco_weak_drivers", "locator": {"instances": ["_7_"]}})
    assert wpred(_p("u_cpu.a_reg/D", cells=["_3_", "_7_"])) and not wpred(_p("u_cpu.a_reg/D", cells=["_3_"])) and not wpred(_p("x_reg/D", cells=["_7_"]))
    assert set(score.LOCATE) == set(score.EXPECT)
