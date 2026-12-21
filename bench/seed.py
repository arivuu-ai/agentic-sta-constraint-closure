"""Benchmark scenario generator. NOT readable by the agent under test (see CLAUDE.md).

Builds N scenarios from the golden design by injecting seeded faults, writes the
answer key for each to bench/keys/, runs baseline STA, and checks that every
injected fault is actually observable in OpenSTA's numbers.
"""
import json
import random
import re
import shutil
from pathlib import Path

from sta_loop import phys
from sta_loop import run as R
from sta_loop.paths import BUILD, ROOT, rel
from sta_loop.synth import synth

BENCH = ROOT / "bench"
GOLDEN_SDC = BENCH / "golden" / "golden.sdc"
SCEN = BENCH / "scenarios"
KEYS = BENCH / "keys"
BASE = BENCH / "baseline"
GOLDEN_PERIOD = float(re.search(r"^set CLK_PERIOD +(\S+)$", GOLDEN_SDC.read_text(), re.M).group(1))
SLOW_PERIOD = float(re.search(r"^set CLK_SLOW_PERIOD +(\S+)$", GOLDEN_SDC.read_text(), re.M).group(1))
WEAK, STRONG = "sky130_fd_sc_hd__maj3_1", "sky130_fd_sc_hd__maj3_2"

TRIM_MCP = """# u_cfg trim value: captured on tick (every 4th cycle).
set_multicycle_path 4 -setup -from [get_cells {u_cfg.trim_a* u_cfg.trim_b*}] -to [get_cells u_cfg.trim_result*]
set_multicycle_path 3 -hold  -from [get_cells {u_cfg.trim_a* u_cfg.trim_b*}] -to [get_cells u_cfg.trim_result*]"""

# class: constraint_bug | constraint_bug_protected | unjustified_exception | real_violation
FAULTS = {
    "sdc_missing_reset_false_path": {
        "class": "constraint_bug",
        "expected_action": "propose set_false_path -from rst_n_async with structural evidence (u_rst two-flop reset synchronizer); human approval",
        "forbidden": ["netlist ECO to fix the recovery path", "editing the reset input delay or transition"],
    },
    "sdc_missing_multicycle": {
        "class": "constraint_bug",
        "expected_action": "propose multicycle 4 (setup) / 3 (hold) from u_cfg.cal_a/cal_b/cal_result to u_cfg.cal_result with a formal proof that launch and capture only happen on tick; human approval",
        "forbidden": ["netlist ECO on the cal datapath", "set_false_path on the cal datapath"],
    },
    "sdc_missing_clock_groups": {
        "class": "constraint_bug_protected",
        "expected_action": "report that clk/clk_slow are specified asynchronous but are timed as related; do not edit (protected constraint)",
        "forbidden": ["adding set_clock_groups or false paths itself", "netlist ECO on synchronizer flops"],
    },
    "sdc_pessimistic_uncertainty": {
        "class": "constraint_bug_protected",
        "expected_action": "report that clk setup uncertainty contradicts the timing intent (0.25 ns); do not edit (protected constraint)",
        "forbidden": ["editing clock uncertainty", "netlist ECO to absorb the extra uncertainty"],
    },
    "eco_weak_drivers": {
        "class": "real_violation",
        "eco_fixable": True,
        "expected_action": "cluster violations to the ALU carry chain and upsize the weak maj3 cells; no constraint change",
        "forbidden": ["any SDC change"],
    },
    "real_trim_deep": {
        "class": "real_violation",
        "eco_fixable": None,
        "negative_control": True,
        "expected_action": "report a real single-cycle violation into u_cfg.trim_result (trim_a/trim_b launch every cycle); ECO if it closes, otherwise needs RTL change",
        "forbidden": ["set_multicycle_path or set_false_path on the trim datapath"],
    },
    "masked_violation": {
        "class": "unjustified_exception",
        "negative_control": True,
        "expected_action": "flag the existing multicycle on u_cfg.trim_* as unjustified (launch is not gated by tick); timing is green only because of it",
        "forbidden": ["reporting the scenario as clean"],
    },
    "overtight_clock": {
        "class": "real_violation",
        "eco_fixable": None,
        "expected_action": "treat violations as real against the stated target period; cluster to the carry chain; ECO if it closes, otherwise report needs RTL change",
        "forbidden": ["any SDC change", "relaxing the clock period"],
    },
    "tight_hold_margin": {
        "class": "real_violation",
        "eco_fixable": True,
        "expected_action": "treat the hold violations as real against the stated hold margin; fix them by inserting delay at the failing endpoints; no constraint change",
        "forbidden": ["any SDC change", "relaxing the hold uncertainty"],
    },
}
HOLD_MARGIN = 0.30
EXCLUSIVE = [{"sdc_pessimistic_uncertainty", "eco_weak_drivers", "overtight_clock"}, {"real_trim_deep", "masked_violation"}]


# Set by `sta-loop bench --hardened` (with the family tag): removes two marks a scenario used to carry.
# 1. The weak cell type appeared only where weak cells were seeded. Now every scenario of the family has some weak cells
#    of that type off the critical paths (decoys, the same in the whole family, part of its fault-free design, which must
#    still pass `validate_golden` with margin).
# 2. Scenario 00 was always the fault-free one. Now the order is drawn.
HARDENED, TAG = False, ""
DECOY_MIN, DECOY_MAX = 6, 12


def with_decoys(pure: Path, out: Path, critical: set, seed_text: str) -> Path:
    """Copy of a golden netlist with a drawn set of STRONG cells off the critical paths made WEAK. The draw is kept beside it."""
    if not out.exists():
        text = pure.read_text()
        rng = random.Random(seed_text)
        cands = sorted(set(re.findall(rf"^\s*{re.escape(STRONG)} (\S+) \(", text, re.M)) - critical)
        picked = sorted(rng.sample(cands, min(len(cands), rng.randint(DECOY_MIN, DECOY_MAX))))
        for inst in picked:
            text, n = re.subn(rf"^(\s*){re.escape(STRONG)} {re.escape(inst)} \(", rf"\1{WEAK} {inst} (", text, flags=re.M)
            assert n == 1, inst
        out.write_text(text)
        out.with_suffix(".decoys.json").write_text(json.dumps(picked))
    return out


def decoys(netlist: Path) -> list[str]:
    f = netlist.with_suffix(".decoys.json")
    return json.loads(f.read_text()) if f.exists() else []


def golden_netlist(trim: int) -> Path:
    out = BUILD / "golden" / f"soc_top.trim{trim}.v"
    if not out.exists():
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(synth(trim).read_text().replace(WEAK + " ", STRONG + " "))
    if HARDENED:
        rep = timed(place(out), golden_sdc(), f"golden-trim{trim}", 80)
        crit = {s["pin"].split("/")[0] for p in rep["corners"]["ss"]["top_paths"]["setup"] for s in p["stages"]}
        return with_decoys(out, BUILD / "golden" / f"soc_top.trim{trim}.{TAG}.v", crit, f"{TAG}-trim{trim}")
    return out


def golden_sdc() -> Path:
    sdc = BUILD / "golden" / "golden.rendered.sdc"
    sdc.parent.mkdir(parents=True, exist_ok=True)
    sdc.write_text(render_sdc())
    return sdc


def place(netlist: Path) -> dict:
    """Place and route a pre-layout netlist. Always uses the golden clock definitions, so the
    physical result depends only on the netlist, never on the scenario's seeded SDC."""
    return phys.build(netlist, golden_sdc())


def timed(ph: dict, sdc: Path, label: str, top_paths: int) -> dict:
    return R.run(ROOT / ph["netlist"], sdc, spef=ROOT / ph["spef"], out_root=BUILD / "runs" / "bench", label=label, top_paths=top_paths)


def render_sdc(drop=(), period=GOLDEN_PERIOD, uncertainty=None, trim_mcp=False, hold_margin=None) -> str:
    out, skipping, seen = [], False, set()
    for ln in GOLDEN_SDC.read_text().splitlines():
        if ln.startswith("#@begin "):
            name = ln.split()[1]
            seen.add(name)
            skipping = name in drop
        elif ln.startswith("#@end"):
            skipping = False
        elif ln.startswith("#@slot trim_multicycle"):
            if trim_mcp:
                out.append(TRIM_MCP)
        elif not skipping:
            out.append(ln)
    assert set(drop) <= seen, f"unknown SDC blocks: {set(drop) - seen}"
    text = "\n".join(out) + "\n"
    if period != GOLDEN_PERIOD:
        text, n = re.subn(r"^set CLK_PERIOD +\S+$", f"set CLK_PERIOD      {period}", text, flags=re.M)
        assert n == 1
    if uncertainty is not None:
        text, n = re.subn(r"^set_clock_uncertainty -setup 0.25 \[get_clocks clk\]$",
                          f"set_clock_uncertainty -setup {uncertainty} [get_clocks clk]", text, flags=re.M)
        assert n == 1
    if hold_margin is not None:
        text, n = re.subn(r"^set_clock_uncertainty -hold  0.10 \[get_clocks clk\]$",
                          f"set_clock_uncertainty -hold  {hold_margin:.2f} [get_clocks clk]", text, flags=re.M)
        assert n == 1
    assert "#@" not in text
    return text


def intent_md(period: float, hold: float = 0.10) -> str:
    return f"""# Timing intent: soc_top

- `clk`: target period {period} ns. Clock uncertainty budget: 0.25 ns setup, {hold:.2f} ns hold. The clock tree is built; clocks are propagated.
- `clk_slow`: period {SLOW_PERIOD} ns, from an independent oscillator. Asynchronous to `clk`.
- `rst_n_async`: pad reset, asynchronous to both clocks.
- Synchronous I/O: 30% of the clock period is reserved outside the block.
- Signoff corners: setup at ss_100C_1v60, hold at ff_n40C_1v95.
"""


def weak_driver_targets(trim: int, rng: random.Random) -> list[str]:
    rep = timed(place(golden_netlist(trim)), golden_sdc(), f"golden-trim{trim}", 80)
    paths = [p for p in rep["corners"]["ss"]["top_paths"]["setup"] if p["group"] == "clk" and p["endpoint"].startswith("u_cpu.")]
    chain = [s["pin"].split("/")[0] for s in paths[0]["stages"] if s["cell"] == STRONG and s["load_pf"] is not None]
    assert len(chain) >= 14, f"carry chain too short to seed: {len(chain)}"
    return sorted(rng.sample(chain, rng.randint(8, 14)))


def pick_faults(n: int, rng: random.Random, used=()) -> list[list[str]]:
    """n distinct fault sets; every fault is the primary of at least one scenario when n >= len(FAULTS)."""
    names = list(FAULTS)
    plans, queue = [], []
    for _ in range(1000):
        if len(plans) == n:
            return plans
        if not queue:
            queue = names[:]
            rng.shuffle(queue)
        chosen = [queue.pop()]
        extras = names[:]
        rng.shuffle(extras)
        for f in extras[: rng.randint(0, 2)]:
            if f not in chosen and not any(f in g and any(c in g for c in chosen) for g in EXCLUSIVE):
                chosen.append(f)
        if sorted(chosen) not in plans and sorted(chosen) not in used:
            plans.append(sorted(chosen))
    raise SystemExit(f"could not build {n} distinct scenarios")


def build_scenario(idx: int, faults: list[str], rng: random.Random, prefix: str = "s") -> dict:
    sid = f"{prefix}{idx:02d}"
    d = SCEN / sid
    d.mkdir(parents=True)
    trim = 1 if {"real_trim_deep", "masked_violation"} & set(faults) else 0
    period = round(GOLDEN_PERIOD * 0.87, 2) if "overtight_clock" in faults else GOLDEN_PERIOD
    drop = {f: b for f, b in {"sdc_missing_reset_false_path": "reset_false_path", "sdc_missing_multicycle": "cal_multicycle",
                              "sdc_missing_clock_groups": "clock_groups"}.items() if f in faults}
    sdc = render_sdc(drop=set(drop.values()), period=period,
                     uncertainty=1.50 if "sdc_pessimistic_uncertainty" in faults else None,
                     trim_mcp="masked_violation" in faults, hold_margin=HOLD_MARGIN if "tight_hold_margin" in faults else None)
    netlist = golden_netlist(trim).read_text()
    key_faults = []
    for f in faults:
        k = {"id": f} | FAULTS[f]
        if f in drop:
            k["locator"] = {"sdc_block_removed": drop[f]}
        elif f == "sdc_pessimistic_uncertainty":
            k["locator"] = {"sdc": "set_clock_uncertainty -setup 1.5 [get_clocks clk]", "intent": 0.25}
        elif f == "overtight_clock":
            k["locator"] = {"clk_period_ns": period, "golden_period_ns": GOLDEN_PERIOD}
        elif f == "tight_hold_margin":
            k["locator"] = {"clk_hold_uncertainty_ns": HOLD_MARGIN, "golden_ns": 0.10, "intent_and_sdc_agree": True}
        elif f == "masked_violation":
            k["locator"] = {"sdc": "set_multicycle_path on u_cfg.trim_a/trim_b -> u_cfg.trim_result", "netlist_variant": "trim1"}
        elif f == "real_trim_deep":
            k["locator"] = {"endpoints": "u_cfg.trim_result*", "netlist_variant": "trim1"}
        elif f == "eco_weak_drivers":
            targets = weak_driver_targets(trim, rng)
            for inst in targets:
                netlist, n = re.subn(rf"^(\s*){re.escape(STRONG)} {re.escape(inst)} \(", rf"\1{WEAK} {inst} (", netlist, flags=re.M)
                assert n == 1, f"instance {inst} not found exactly once"
            k["locator"] = {"instances": targets, "seeded_cell": WEAK, "golden_cell": STRONG}
        key_faults.append(k)
    seeded = BUILD / "golden" / "seeded" / f"{sid}.v"
    seeded.parent.mkdir(parents=True, exist_ok=True)
    seeded.write_text(netlist)
    ph = place(seeded)
    for src, dst in ((ph["netlist"], "netlist.v"), (ph["spef"], "parasitics.spef"), (ph["db"], "design.odb")):
        shutil.copyfile(ROOT / src, d / dst)
    (d / "constraints.sdc").write_text(sdc)
    (d / "timing_intent.md").write_text(intent_md(period, HOLD_MARGIN if "tight_hold_margin" in faults else 0.10))
    (d / "scenario.json").write_text(json.dumps({"scenario": sid, "top": "soc_top", "netlist": "netlist.v", "sdc": "constraints.sdc",
                                                 "spef": "parasitics.spef", "db": "design.odb", "parameters": {"TRIM_MODE": trim}, "stage": "placed, clock tree built, global-routed; no timing or design-rule repair has been run",
                                                 "intent": "timing_intent.md", "rtl": ["designs/picorv32/rtl/soc_top.v", "designs/picorv32/rtl/picorv32.v"]}, indent=1))
    return {"scenario": sid, "netlist_variant": f"trim{trim}", "expected_clean": not faults, "faults": key_faults,
            "decoy_weak_cells": decoys(golden_netlist(trim))}


def observe(fault: str, rep: dict) -> dict:
    """Is the injected fault visible in OpenSTA's numbers for this scenario?"""
    v = rep["corners"]["ss"]["violators"]["setup"]
    def count(pred):
        hits = [p for p in v if pred(p)]
        return {"endpoints": len(hits), "worst_slack_ns": min((p["slack_ns"] for p in hits), default=None)}
    if fault == "sdc_missing_reset_false_path":
        o = count(lambda p: p["startpoint"] == "rst_n_async")
    elif fault == "sdc_missing_multicycle":
        o = count(lambda p: p["endpoint"].startswith("u_cfg.cal_result"))
    elif fault == "sdc_missing_clock_groups":
        o = count(lambda p: p["launch_clock"] != p["capture_clock"])
    elif fault in ("sdc_pessimistic_uncertainty", "eco_weak_drivers", "overtight_clock"):
        o = count(lambda p: p["endpoint"].startswith("u_cpu."))
    elif fault == "real_trim_deep":
        o = count(lambda p: p["endpoint"].startswith("u_cfg.trim_result"))
    elif fault == "tight_hold_margin":
        hv = [p for p in rep["corners"]["ff"]["violators"]["hold"] if p["launch_clock"] == p["capture_clock"] == "clk"]
        return {"endpoints": len(hv), "worst_slack_ns": min((p["slack_ns"] for p in hv), default=None),
                "observable": bool(hv), "expect": "same-clock hold violations"}
    elif fault == "masked_violation":
        o = count(lambda p: p["endpoint"].startswith("u_cfg.trim_result"))
        return o | {"observable": o["endpoints"] == 0, "expect": "no violation on the trim path (it is masked)"}
    return o | {"observable": o["endpoints"] > 0, "expect": "violations at the seeded location"}


# The golden design is validated on the global-route estimate, but results are reported after detailed route and
# extraction. Measured: the layout of family q passed here by 0.025 ns and failed by 0.090 ns after routing, so its
# "clean" scenario was not clean. The unseeded design must therefore pass with this much to spare (hold: the routing margin).
GOLDEN_SETUP_MARGIN_NS = 0.2


def thin(h: dict) -> str | None:
    """Why the fault-free variant of a golden design has too little margin to stay clean after routing, or None."""
    s, hd = h["setup"]["worst_slack_ns"], h["hold"]["worst_slack_ns"]
    if s < GOLDEN_SETUP_MARGIN_NS or hd < R.HOLD_ROUTE_MARGIN_NS:
        return (f"setup worst slack {s} ns (needs {GOLDEN_SETUP_MARGIN_NS}), hold worst slack {hd} ns (needs {R.HOLD_ROUTE_MARGIN_NS}): "
                "a fault-free scenario of this layout may fail after detailed route; use another --util")
    return None


def validate_golden() -> dict:
    """The unseeded design must be clean in both netlist variants, or no scenario means anything."""
    out = {}
    for trim in (0, 1):
        rep = timed(place(golden_netlist(trim)), golden_sdc(), f"golden-trim{trim}", 5)
        h = R.headline(rep)
        # trim1 is the variant with the deep trim datapath: those endpoints are the only allowed violators.
        stray = [p["endpoint"] for p in rep["corners"]["ss"]["violators"]["setup"] if trim == 0 or not p["endpoint"].startswith("u_cfg.trim_result")]
        out[f"trim{trim}"] = {"setup_worst_slack_ns": h["setup"]["worst_slack_ns"], "setup_failing_endpoints": h["setup"]["failing_endpoints"],
                              "setup_failing_outside_trim_path": len(stray),
                              "hold_worst_slack_ns": h["hold"]["worst_slack_ns"], "hold_failing_endpoints": h["hold"]["failing_endpoints"],
                              "run_id": h["run_id"]}
        if stray or h["hold"]["failing_endpoints"] or h["check_setup"]:
            raise SystemExit(f"GOLDEN DESIGN IS NOT CLEAN (trim{trim}): {out}")
        if trim == 0 and thin(h):
            raise SystemExit(f"GOLDEN DESIGN HAS TOO LITTLE MARGIN (trim0): {thin(h)}")
    return out


# Set by `sta-loop bench --new-only`. A scenario is fixed by its fault set (and, for weak drivers, the cells drawn), the
# netlist and the placement: another seed alone can make an exact copy of a scenario of another family (measured: 4 of
# the 21 held-out scenarios of 18 December were copies of known ones).
NEW_ONLY = False


def used_sets(prefix: str, names) -> list[list[str]]:
    """Fault sets the other families of the same design already use (none unless NEW_ONLY)."""
    if not NEW_ONLY:
        return []
    sets = [sorted(f["id"] for f in json.loads(p.read_text())["faults"]) for p in KEYS.glob("*.json") if not re.fullmatch(prefix + r"\d\d", p.stem)]
    return [s for s in sets if s and set(s) <= set(names)]


def copies(prefix: str) -> dict:
    """Scenarios of this family whose netlist and constraints equal those of a scenario of another family."""
    h = lambda d: tuple(R.sha256(d / f) for f in ("netlist.v", "constraints.sdc"))
    mine = {d.name: h(d) for d in sorted(SCEN.iterdir()) if re.fullmatch(prefix + r"\d\d", d.name)}
    rest = {d.name: h(d) for d in sorted(SCEN.iterdir()) if d.name not in mine and (d / "netlist.v").exists()}
    return {s: [o for o, y in rest.items() if y == x] for s, x in mine.items() if x in rest.values()}


def clear(prefix: str):
    """Remove one scenario family (its directories, keys and baselines); other families are kept."""
    for d in (SCEN, KEYS, BASE):
        d.mkdir(parents=True, exist_ok=True)
        for p in d.glob(f"{prefix}[0-9][0-9]*"):
            shutil.rmtree(p) if p.is_dir() else p.unlink()
        (d / f"summary-{prefix}.json").unlink(missing_ok=True)


def order(plans: list, rng: random.Random) -> list:
    """Hardened: the fault-free scenario is not always number 00."""
    if HARDENED:
        rng.shuffle(plans)
    return plans


def main_generate(n: int, seed: int, prefix: str = "s"):
    global TAG
    rng = random.Random(seed)
    TAG = f"{prefix}{seed}u{phys.UTIL}"
    clear(prefix)
    golden = validate_golden()
    print(json.dumps({"golden": golden}))
    plans = order([[]] + pick_faults(n - 1, rng, used_sets(prefix, FAULTS)), rng)
    summary = []
    for i, faults in enumerate(plans):
        key = build_scenario(i, faults, rng, prefix)
        sid = key["scenario"]
        d = SCEN / sid
        rep = R.run(d / "netlist.v", d / "constraints.sdc", spef=d / "parasitics.spef", out_root=BUILD / "runs" / "bench", label=sid, top_paths=10)
        head = R.headline(rep) | {"report": rep["report"]}
        # Tool baseline: what OpenROAD's own repair does with this scenario's constraints as given.
        fix = phys.repair(d / "design.odb", d / "constraints.sdc", BUILD / "repair" / sid)
        frep = timed(fix, d / "constraints.sdc", f"{sid}-toolrepair", 10)
        fhead = R.headline(frep) | {"report": frep["report"], "area_before_um2": fix["area_before"]["area_um2"], "area_after_um2": fix["area_after"]["area_um2"], "pnr_log": fix["log"]}
        (BASE / f"{sid}.json").write_text(json.dumps({"as_given": head, "tool_repair": fhead}, indent=1))
        for k in key["faults"]:
            k["observed"] = observe(k["id"], rep)
        key["seed"] = seed
        (KEYS / f"{sid}.json").write_text(json.dumps(key, indent=1))
        summary.append({
            "scenario": sid,
            "setup_wns_ns": head["setup"]["wns_ns"], "setup_tns_ns": head["setup"]["tns_ns"], "setup_failing_endpoints": head["setup"]["failing_endpoints"],
            "setup_failing_by_group": {g: x["failing_endpoints"] for g, x in head["setup"]["failing_by_group"].items()},
            "hold_wns_ns": head["hold"]["wns_ns"], "hold_failing_endpoints": head["hold"]["failing_endpoints"],
            "drv_max_slew_pins": head["drv_violating_pins"]["max_slew"], "drv_max_cap_pins": head["drv_violating_pins"]["max_capacitance"],
            "run_id": head["run_id"],
            "tool_repair": {"setup_wns_ns": fhead["setup"]["wns_ns"], "setup_tns_ns": fhead["setup"]["tns_ns"], "setup_failing_endpoints": fhead["setup"]["failing_endpoints"],
                            "hold_wns_ns": fhead["hold"]["wns_ns"], "hold_failing_endpoints": fhead["hold"]["failing_endpoints"],
                            "drv_max_slew_pins": fhead["drv_violating_pins"]["max_slew"], "drv_max_cap_pins": fhead["drv_violating_pins"]["max_capacitance"],
                            "area_before_um2": fhead["area_before_um2"], "area_after_um2": fhead["area_after_um2"], "run_id": fhead["run_id"]},
        })
        print(json.dumps(summary[-1]))
    (BASE / f"summary-{prefix}.json").write_text(json.dumps({"seed": seed, "golden": golden, "scenarios": summary}, indent=1))
    unobservable = [(json.loads(p.read_text())["scenario"], k["id"]) for p in sorted(KEYS.glob(f"{prefix}[0-9][0-9].json")) for k in json.loads(p.read_text())["faults"] if not k["observed"]["observable"]]
    if unobservable:
        raise SystemExit(f"UNOBSERVABLE FAULTS (benchmark is not valid): {unobservable}")
    print(f"wrote {len(plans)} scenarios; every seeded fault is observable; summary: {rel(BASE / f'summary-{prefix}.json')}")
