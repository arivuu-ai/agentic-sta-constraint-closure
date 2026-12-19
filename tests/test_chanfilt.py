"""Third design (chan_top) wiring: constraints rendering, fault catalogue, scorer tables, CLI dispatch, and (with the
tools) the structures the fault catalogue relies on."""
import json
import random
import re
import shutil

import pytest

from bench import score, seed_chanfilt as C
from sta_loop import cli
from sta_loop import evidence as E
from sta_loop import formal
from sta_loop import netlist as N
from sta_loop.paths import BUILD, ROOT

HINTS = re.compile(r"multicycle|false.?path|slow|trap|mcp|negative|fault|bug|seed|mask|wrong|answer|real|bench", re.I)


def test_golden_sdc_renders_without_markers_and_with_every_block():
    t = C.render_sdc()
    assert "#@" not in t
    assert "set_false_path -from [get_ports por_n]" in t
    assert "set_clock_groups -asynchronous" in t
    assert re.search(r"^set_multicycle_path 3 -setup .*-to \[get_cells pwr_q\*\]$", t, re.M)
    assert re.search(r"^set_multicycle_path 2 -hold .*-to \[get_cells pwr_q\*\]$", t, re.M)
    assert "env_q" not in t and "env_a" not in t


@pytest.mark.parametrize("fault", sorted(C.DROPS))
def test_each_dropped_block_removes_only_its_lines(fault):
    full, t = C.render_sdc().splitlines(), C.render_sdc(drop={C.DROPS[fault]}).splitlines()
    gone = [ln for ln in full if ln not in t]
    assert gone and all(ln in full for ln in t)
    key = {"reset_false_path": "set_false_path", "clock_groups": "set_clock_groups", "stat_multicycle": "set_multicycle_path"}[C.DROPS[fault]]
    assert all(key in ln for ln in gone)


def test_value_faults_change_one_line_each():
    base = C.render_sdc().splitlines()
    for kw, pat in (({"period": 20.0}, r"^set CLK_PERIOD +20\.0$"),
                    ({"output_fraction": C.BAD_OUTPUT_FRACTION}, r"^set_output_delay \[expr \{0\.90 \* \$CLK_PERIOD\}\] -clock clk "),
                    ({"hold_margin": C.HOLD_MARGIN}, r"^set_clock_uncertainty -hold  0\.30 \[get_clocks clk\]$")):
        t = C.render_sdc(**kw).splitlines()
        diff = [ln for ln in t if ln not in base]
        assert len(diff) == 1 and re.search(pat, diff[0]), (kw, diff)
    t = C.render_sdc(wrong_mcp=True)
    assert t.count("env_q*") == 2 and t.count("set_multicycle_path") == 4


def test_render_refuses_an_unknown_block():
    with pytest.raises(AssertionError):
        C.render_sdc(drop={"no_such_block"})


def test_every_fault_is_graded_by_the_scorer():
    for f, k in C.FAULTS.items():
        assert score.EXPECT[f][0] == k["class"], f
        if k["class"] in ("constraint_bug", "constraint_bug_protected"):
            assert f in score.CONSTRAINT_PATHS, f
    d = score.DESIGN[C.TOP]
    assert d["masked"] in C.FAULTS and d["reset"] in C.FAULTS and d["mcp"][0] in C.FAULTS
    assert d["mcp"][2] == 3
    assert {C.FAULTS[f]["class"] for f in C.FAULTS} == {"constraint_bug", "constraint_bug_protected", "unjustified_exception", "real_violation"}
    assert not set(C.FAULTS) & {f for f in score.EXPECT if not f.startswith("cf_")}


def test_scorer_patterns_tell_the_two_lookalike_blocks_apart():
    assert re.search(score.DESIGN[C.TOP]["risky"], "env_q[3] fails") and not re.search(score.DESIGN[C.TOP]["risky"], "pwr_q[3]")
    # the output ports of both blocks name neither datapath
    for pat in (score.DESIGN[C.TOP]["risky"], score.DESIGN[C.TOP]["mcp"][3], score.EXPECT["cf_real_deep_env"][1]):
        assert not re.search(pat, "output delay on env_out* and pwr_out*")
    assert re.search(score.DESIGN[C.TOP]["mcp"][1], "set_multicycle_path 3 -setup -from [get_cells {u_stat.pwr_a*}] -to [get_cells {pwr_q*}]")
    assert not re.search(score.DESIGN[C.TOP]["mcp"][1], "-to [get_cells {env_q*}]")
    assert not re.search(score.EXPECT["cf_weak_drivers"][1], "eco accepted")


def test_pick_faults_covers_every_fault_and_respects_exclusions():
    plans = C.pick_faults(len(C.FAULTS), random.Random(11))
    assert len({tuple(p) for p in plans}) == len(plans) == len(C.FAULTS)
    assert set().union(*plans) == set(C.FAULTS)
    for p in plans:
        for g in C.EXCLUSIVE:
            assert len(g & set(p)) <= 1, p


def test_observe_reads_the_seeded_locations():
    def path(s, e, lc="clk", cc="clk", slack=-1.0):
        return {"startpoint": s, "endpoint": e, "launch_clock": lc, "capture_clock": cc, "slack_ns": slack}
    rep = {"corners": {"ss": {"violators": {"setup": [path("por_n", "u_rst.q[0]_reg/RESET_B"), path("u_stat.pwr_a[1]_reg/Q", "pwr_q[3]_reg/D"),
                                                      path("acc[2]_reg/Q", "y_out[3]"), path("u_fir.x[1][2]_reg/Q", "acc[4]_reg/D"),
                                                      path("ev_t_reg/Q", "ev_s[0]_reg/D", "clk", "clk_io")]}},
                       "ff": {"violators": {"hold": [path("u_fir.x[0][1]_reg/Q", "u_fir.x[1][1]_reg/D", slack=-0.05)]}}}}
    for f in C.FAULTS:
        o = C.observe(f, rep)
        assert o["observable"] is (f != "cf_real_deep_env"), (f, o)


def test_intent_names_both_clocks_and_the_reset():
    t = C.intent_md(C.PERIOD, 0.10)
    assert f"target period {C.PERIOD} ns" in t and "`clk_io`" in t and "`por_n`" in t and "0.10 ns hold" in t


def test_rtl_and_golden_constraints_carry_no_hints():
    rtl = (ROOT / C.RTL[0]).read_text()
    assert not HINTS.search(rtl), HINTS.search(rtl)
    comments = [ln for ln in C.render_sdc(wrong_mcp=True).splitlines() if ln.startswith("#")]
    assert not any(HINTS.search(ln) for ln in comments), comments


def test_cli_dispatches_the_third_design_with_its_own_prefix(monkeypatch):
    calls = []
    monkeypatch.setattr(C, "main_generate", lambda n, seed, prefix: calls.append((n, seed, prefix)))
    cli.main(["bench", "--design", "chanfilt", "--scenarios", "3", "--seed", "7"])
    cli.main(["bench", "--design", "chanfilt", "--scenarios", "2", "--seed", "8", "--prefix", "q"])
    assert calls == [(3, 7, "c"), (2, 8, "q")]


tools = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")


@pytest.mark.tools
def test_stat_block_multicycle_is_provable_and_the_lookalike_is_not():
    tmp_path = BUILD / "test_chanfilt"
    rtl = [ROOT / f for f in C.RTL]
    ok = formal.prove_multicycle(rtl, {C.PARAM: 0}, ["u_stat.pwr_a", "u_stat.pwr_b", "pwr_q"], ["pwr_q"], 3, tmp_path / "p", top=C.TOP)
    assert ok["verdict"] == "PROVEN", ok
    bad = formal.prove_multicycle(rtl, {C.PARAM: 1}, ["u_stat.env_a", "u_stat.env_b"], ["env_q"], 2, tmp_path / "e", top=C.TOP)
    assert bad["verdict"] == "REFUTED", bad


@pytest.mark.tools
@tools
def test_golden_has_a_reset_synchronizer_and_two_flop_crossings():
    nl = N.read(C.golden_netlist(0))
    r = E.reset_synchronizer(nl, "por_n")
    assert r["verdict"] == "CONFIRMED" and len(r["chain"]) == 2, r
    x = E.crossing_synchronizers(nl, ["ev_s[0]_reg/D", "req_s[0]_reg/D"])
    assert x["verdict"] == "CONFIRMED", x


def test_a_held_out_set_skips_used_fault_sets_and_finds_copies(tmp_path, monkeypatch):
    """Another seed alone can recreate a known scenario exactly; --new-only must prevent it."""
    from bench import seed as S
    for name in ("SCEN", "KEYS"):
        monkeypatch.setattr(S, name, tmp_path / name.lower())
        (tmp_path / name.lower()).mkdir()
    known = C.pick_faults(4, random.Random(5))
    for i, p in enumerate(known):
        (S.KEYS / f"c{i:02d}.json").write_text(json.dumps({"faults": [{"id": f} for f in p]}))
    (S.KEYS / "a00.json").write_text(json.dumps({"faults": [{"id": "aes_missing_multicycle"}]}))   # another design: not counted
    assert S.used_sets("f", C.FAULTS) == []                          # off by default
    monkeypatch.setattr(S, "NEW_ONLY", True)
    used = S.used_sets("f", C.FAULTS)
    assert sorted(used) == sorted(known) and S.used_sets("c", C.FAULTS) == []
    assert not [p for p in C.pick_faults(4, random.Random(5), used) if p in known]
    for sid, text in (("c00", "x"), ("f00", "x"), ("f01", "y")):
        (S.SCEN / sid).mkdir()
        for f in ("netlist.v", "constraints.sdc"):
            (S.SCEN / sid / f).write_text(text)
    assert S.copies("f") == {"f00": ["c00"]}
