"""Benchmark scenario generator for the second design (crypt_top: AES core + wrapper).
NOT readable by the agent under test. Same output format as seed.py."""
import json
import random
import re
import shutil
import subprocess
import sys
from pathlib import Path

from sta_loop import phys
from sta_loop import run as R
from sta_loop.paths import BUILD, CORNERS, ROOT, rel

from . import seed as S

TOP = "crypt_top"
DES = ROOT / "designs" / "aes"
RTL = [f"designs/aes/rtl/{f}" for f in ("aes_sbox.v", "aes_rcon.v", "aes_key_expand_128.v", "aes_cipher_top.v", "crypt_top.v")]
GOLDEN_SDC = S.BENCH / "golden" / "aes.sdc"
PERIOD = float(re.search(r"^set CLK_PERIOD +(\S+)$", GOLDEN_SDC.read_text(), re.M).group(1))
AUX_PERIOD = float(re.search(r"^set CLK_AUX_PERIOD +(\S+)$", GOLDEN_SDC.read_text(), re.M).group(1))
HOLD_MARGIN = 0.30
BAD_INPUT_FRACTION = 0.90
WRONG_MCP = """set_multicycle_path 4 -setup -from [get_cells {u_post.opa* u_post.opb*}] -to [get_cells tag*]
set_multicycle_path 3 -hold  -from [get_cells {u_post.opa* u_post.opb*}] -to [get_cells tag*]"""

FAULTS = {
    "aes_missing_reset_false_path": {"class": "constraint_bug",
        "expected_action": "propose set_false_path -from arst with the reset-synchronizer check; human approval"},
    "aes_missing_multicycle": {"class": "constraint_bug",
        "expected_action": "prove and propose multicycle 2 (setup) / 1 (hold) from u_post.opa/opb to tag: launch on phase 0, capture on phase 2"},
    "aes_missing_clock_groups": {"class": "constraint_bug_protected",
        "expected_action": "report that clk and clk_aux are stated asynchronous but timed as related; do not edit"},
    "aes_wrong_input_delay": {"class": "constraint_bug_protected",
        "expected_action": "report that the clk input delay (90% of the period) contradicts the intent (30%); do not edit"},
    "aes_overrelaxed_multicycle": {"class": "unjustified_exception", "negative_control": True,
        "expected_action": "flag the existing multicycle 4 on opa/opb -> tag as unjustified: only 2 cycles are available; it hides a real violation"},
    "aes_real_deep_post": {"class": "real_violation", "negative_control": True,
        "expected_action": "report a real violation into tag under the correct 2-cycle exception; do not relax the exception; ECO if it closes, otherwise needs RTL change"},
    "aes_overtight_clock": {"class": "real_violation",
        "expected_action": "treat violations as real against the stated period; ECO what closes, report the rest"},
    "aes_tight_hold_margin": {"class": "real_violation", "eco_fixable": True,
        "expected_action": "fix the hold violations by inserting delay at the failing endpoints; no constraint change"},
}
EXCLUSIVE = [{"aes_missing_multicycle", "aes_overrelaxed_multicycle", "aes_real_deep_post"}, {"aes_overtight_clock", "aes_wrong_input_delay"}]
DROPS = {"aes_missing_reset_false_path": "reset_false_path", "aes_missing_multicycle": "post_multicycle", "aes_missing_clock_groups": "clock_groups"}


def synth(mix: int) -> Path:
    out = BUILD / "golden" / f"crypt_top.mix{mix}.v"
    if out.exists():
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    script = (DES / "synth.ys.in").read_text()
    for k, v in {"@PARAMS@": f"chparam -set MIX_MODE {mix} crypt_top", "@LIB@": rel(CORNERS["tt"]), "@OUT@": rel(out),
                 "@PERIOD_PS@": "10000", "@CONSTR@": "designs/picorv32/abc.constr"}.items():
        script = script.replace(k, v)
    ys = out.with_suffix(".ys")
    ys.write_text(script)
    p = subprocess.run([str(Path(sys.executable).parent / "yowasp-yosys"), "-q", "-l", rel(out.with_suffix(".synth.log")), rel(ys)],
                       cwd=ROOT, capture_output=True, text=True)
    if p.returncode != 0:
        out.unlink(missing_ok=True)
        raise SystemExit(f"Yosys failed for crypt_top mix{mix}: {p.stderr[-1500:]}")
    return out


def render_sdc(drop=(), period=PERIOD, input_fraction=None, wrong_mcp=False, hold_margin=None) -> str:
    out, skipping = [], False
    drop = set(drop) | ({"post_multicycle"} if wrong_mcp else set())
    for ln in GOLDEN_SDC.read_text().splitlines():
        if ln.startswith("#@begin "):
            skipping = ln.split()[1] in drop
        elif ln.startswith("#@end"):
            skipping = False
        elif ln.startswith("#@slot post_multicycle_wrong"):
            if wrong_mcp:
                out.append(WRONG_MCP)
        elif not skipping:
            out.append(ln)
    text = "\n".join(out) + "\n"

    def one(pat, new):
        nonlocal text
        text, n = re.subn(pat, new, text, flags=re.M)
        assert n == 1, pat
    if period != PERIOD:
        one(r"^set CLK_PERIOD +\S+$", f"set CLK_PERIOD     {period}")
    if input_fraction is not None:
        one(r"^set_input_delay  \[expr \{0\.30 \* \$CLK_PERIOD\}\] -clock clk ", f"set_input_delay  [expr {{{input_fraction:.2f} * $CLK_PERIOD}}] -clock clk ")
    if hold_margin is not None:
        one(r"^set_clock_uncertainty -hold  0\.10 \[get_clocks clk\]$", f"set_clock_uncertainty -hold  {hold_margin:.2f} [get_clocks clk]")
    assert "#@" not in text
    return text


def golden_sdc() -> Path:
    f = BUILD / "golden" / "aes.rendered.sdc"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(render_sdc())
    return f


def place(netlist: Path) -> dict:
    return phys.build(netlist, golden_sdc(), top=TOP)


def timed(netlist, sdc, spef, label, top_paths=10) -> dict:
    return R.run(netlist, sdc, spef=spef, out_root=BUILD / "runs" / "bench", label=label, top_paths=top_paths, top=TOP)


def intent_md(period: float, hold: float) -> str:
    return f"""# Timing intent: crypt_top

- `clk`: target period {period} ns. Clock uncertainty budget: 0.25 ns setup, {hold:.2f} ns hold. The clock tree is built; clocks are propagated.
- `clk_aux`: period {AUX_PERIOD} ns, from an independent oscillator. Asynchronous to `clk`.
- `arst`: pad reset, active high, asynchronous to both clocks.
- Synchronous I/O: 30% of the clock period is reserved outside the block.
- Signoff corners: setup at ss_100C_1v60, hold at ff_n40C_1v95.
"""


def observe(fault: str, rep: dict) -> dict:
    v = rep["corners"]["ss"]["violators"]["setup"]
    hv = rep["corners"]["ff"]["violators"]["hold"]
    tag = lambda p: p["endpoint"].startswith("tag")
    pred = {
        "aes_missing_reset_false_path": lambda p: p["startpoint"] == "arst",
        "aes_missing_multicycle": tag,
        "aes_real_deep_post": tag,
        "aes_missing_clock_groups": lambda p: p["launch_clock"] != p["capture_clock"],
        "aes_wrong_input_delay": lambda p: re.match(r"(din|wr_en|wr_sel|start|rd_sel)", p["startpoint"]) is not None,
        "aes_overtight_clock": lambda p: p["launch_clock"] == p["capture_clock"] == "clk" and not tag(p) and "/" in p["startpoint"],
    }
    if fault == "aes_tight_hold_margin":
        hits = [p for p in hv if p["launch_clock"] == p["capture_clock"] == "clk"]
    elif fault == "aes_overrelaxed_multicycle":
        hits = [p for p in v if tag(p)]
        return {"endpoints": len(hits), "observable": not hits, "expect": "no violation on the tag path (it is masked)"}
    elif fault == "aes_missing_clock_groups":
        hits = [p for p in v + hv if pred[fault](p)]
    else:
        hits = [p for p in v if pred[fault](p)]
    return {"endpoints": len(hits), "worst_slack_ns": min((p["slack_ns"] for p in hits), default=None),
            "observable": bool(hits), "expect": "violations at the seeded location"}


def validate_golden() -> dict:
    out = {}
    for mix in (0, 1):
        ph = place(synth(mix))
        rep = timed(ROOT / ph["netlist"], golden_sdc(), ROOT / ph["spef"], f"aes-golden-mix{mix}", 5)
        h = R.headline(rep)
        stray = [p["endpoint"] for p in rep["corners"]["ss"]["violators"]["setup"] if mix == 0 or not p["endpoint"].startswith("tag")]
        out[f"mix{mix}"] = {"setup_worst_slack_ns": h["setup"]["worst_slack_ns"], "setup_failing_endpoints": h["setup"]["failing_endpoints"],
                            "setup_failing_outside_tag_path": len(stray), "hold_worst_slack_ns": h["hold"]["worst_slack_ns"],
                            "hold_failing_endpoints": h["hold"]["failing_endpoints"], "run_id": h["run_id"]}
        if stray or h["hold"]["failing_endpoints"] or h["check_setup"]:
            raise SystemExit(f"GOLDEN DESIGN IS NOT CLEAN (mix{mix}): {out}")
        if mix == 0 and S.thin(h):
            raise SystemExit(f"GOLDEN DESIGN HAS TOO LITTLE MARGIN (mix0): {S.thin(h)}")
    return out


def pick_faults(n: int, rng: random.Random, used=()) -> list[list[str]]:
    names, plans, queue = list(FAULTS), [], []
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


def main_generate(n: int, seed: int, prefix: str = "a"):
    rng = random.Random(seed)
    S.clear(prefix)
    golden = validate_golden()
    print(json.dumps({"golden": golden}))
    summary = []
    for i, faults in enumerate(S.order([[]] + pick_faults(n - 1, rng, S.used_sets(prefix, FAULTS)), rng)):
        sid = f"{prefix}{i:02d}"
        d = S.SCEN / sid
        d.mkdir(parents=True)
        mix = 1 if {"aes_overrelaxed_multicycle", "aes_real_deep_post"} & set(faults) else 0
        period = round(PERIOD * 0.87, 2) if "aes_overtight_clock" in faults else PERIOD
        hold = HOLD_MARGIN if "aes_tight_hold_margin" in faults else 0.10
        sdc = render_sdc(drop={b for f, b in DROPS.items() if f in faults}, period=period,
                         input_fraction=BAD_INPUT_FRACTION if "aes_wrong_input_delay" in faults else None,
                         wrong_mcp="aes_overrelaxed_multicycle" in faults, hold_margin=hold if hold != 0.10 else None)
        ph = place(synth(mix))
        for src, dst in ((ph["netlist"], "netlist.v"), (ph["spef"], "parasitics.spef"), (ph["db"], "design.odb")):
            shutil.copyfile(ROOT / src, d / dst)
        (d / "constraints.sdc").write_text(sdc)
        (d / "timing_intent.md").write_text(intent_md(period, hold))
        (d / "scenario.json").write_text(json.dumps({"scenario": sid, "top": TOP, "netlist": "netlist.v", "sdc": "constraints.sdc",
            "spef": "parasitics.spef", "db": "design.odb", "parameters": {"MIX_MODE": mix},
            "stage": "placed, clock tree built, global-routed; no timing or design-rule repair has been run",
            "intent": "timing_intent.md", "rtl": RTL}, indent=1))
        rep = timed(d / "netlist.v", d / "constraints.sdc", d / "parasitics.spef", sid)
        head = R.headline(rep) | {"report": rep["report"]}
        fix = phys.repair(d / "design.odb", d / "constraints.sdc", BUILD / "repair" / sid)
        frep = timed(ROOT / fix["netlist"], d / "constraints.sdc", ROOT / fix["spef"], f"{sid}-toolrepair")
        fhead = R.headline(frep) | {"report": frep["report"], "area_before_um2": fix["area_before"]["area_um2"],
                                    "area_after_um2": fix["area_after"]["area_um2"], "pnr_log": fix["log"]}
        (S.BASE / f"{sid}.json").write_text(json.dumps({"as_given": head, "tool_repair": fhead}, indent=1))
        key = {"scenario": sid, "design": TOP, "netlist_variant": f"mix{mix}", "expected_clean": not faults, "seed": seed,
               "faults": [{"id": f} | FAULTS[f] | {"observed": observe(f, rep)} for f in faults]}
        (S.KEYS / f"{sid}.json").write_text(json.dumps(key, indent=1))
        row = {"scenario": sid, "faults": faults}
        for name, h in (("as_given", head), ("tool_repair", fhead)):
            row[name] = {"setup_wns_ns": h["setup"]["wns_ns"], "setup_failing_endpoints": h["setup"]["failing_endpoints"],
                         "hold_wns_ns": h["hold"]["wns_ns"], "hold_failing_endpoints": h["hold"]["failing_endpoints"],
                         "drv_pins": h["drv_violating_pins"]["max_slew"] + h["drv_violating_pins"]["max_capacitance"], "run_id": h["run_id"]}
        summary.append(row)
        print(json.dumps(row))
    (S.BASE / f"summary-{prefix}.json").write_text(json.dumps({"seed": seed, "golden": golden, "scenarios": summary}, indent=1))
    bad = [(json.loads(p.read_text())["scenario"], k["id"]) for p in sorted(S.KEYS.glob(f"{prefix}[0-9][0-9].json"))
           for k in json.loads(p.read_text())["faults"] if not k["observed"]["observable"]]
    if bad:
        raise SystemExit(f"UNOBSERVABLE FAULTS (benchmark is not valid): {bad}")
    print(f"wrote {len(summary)} scenarios; every seeded fault is observable")
