"""Build docs/results/index.html from the scored blind runs. Every number on the page is read
from build/score-*.json, build/audit-*.json, bench/baseline/*.signoff.json and
work/<ws>/signoff/signoff.json; nothing is typed in by hand except prose.
Run: .venv/bin/python docs/results/build_page.py"""
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FAM = [
    ("s", "PicoRV32 SoC, seed 1", [f"v6-s0{i}" for i in range(10)]),
    ("t", "PicoRV32 SoC, seed 2", [f"v6-t0{i}" for i in range(10)]),
    ("a", "AES-128 core, seed 1", [f"v6-a0{i}" for i in range(9)]),
]
OLD = [
    ("s1", "PicoRV32 SoC, seed 1, pass 1", [f"v4-s0{i}" for i in range(10)]),
    ("s2", "PicoRV32 SoC, seed 1, pass 2", [f"v4b-s0{i}" for i in range(10)]),
    ("t", "PicoRV32 SoC, seed 2", [f"v4-t0{i}" for i in range(10)]),
    ("a", "AES-128 core, seed 1", [f"v4-a0{i}" for i in range(9)]),
]
LABEL = {
    "missing_clock_groups": "asynchronous clock groups missing (protected)",
    "missing_multicycle": "multicycle missing",
    "missing_reset_false_path": "reset false path missing",
    "pessimistic_uncertainty": "clock uncertainty wrong (protected)",
    "wrong_input_delay": "input delay wrong (protected)",
    "masked_violation": "invalid multicycle hides a real path",
    "overrelaxed_multicycle": "multicycle too large, hides a real path",
    "real_trim_deep": "deep path that looks multicycle but is not",
    "real_deep_post": "deep path that misses its proven budget",
    "overtight_clock": "real setup violations at a tighter clock",
    "eco_weak_drivers": "weak cells on a path (ECO-fixable)",
    "tight_hold_margin": "real hold violations",
}


def lab(fid):
    for k, v in LABEL.items():
        if fid.endswith(k):
            return v
    return fid


def load(ws):
    d = json.loads((ROOT / f"build/score-{ws}.json").read_text())
    a = json.loads((ROOT / f"build/audit-{ws}.json").read_text())
    t = d["timing"]
    pins = lambda k: t[k]["max_slew_pins"] + t[k]["max_cap_pins"]
    return {
        "ws": ws, "scn": ws.split("-")[-1], "seeded": d["summary"]["seeded"],
        "correct": d["summary"]["strict_correct"], "missed": d["summary"]["missed_or_wrong"],
        "fw": d["summary"]["false_waivers"], "mis": d["summary"]["misclassifications"],
        "faults": [f["id"] if isinstance(f, dict) else f for f in d["seeded_faults"]],
        "audit": a["violations"], "calls": a["tool_calls"],
        "pins": [pins("as_given"), pins("tool_repair"), pins("agent_now")],
        "setup": [t[k]["setup_failing_endpoints"] for k in ("as_given", "tool_repair", "agent_now", "agent_if_proposals_approved")],
        "hold": [t[k]["hold_failing_endpoints"] for k in ("as_given", "tool_repair", "agent_now")],
        "eco": [d["eco"]["attempted"], d["eco"]["accepted"]],
        "wns": [t[k]["setup_wns_ns"] for k in ("tool_repair", "agent_now")],
        "unmatched": d.get("unmatched_findings_for_review", []),
        "observations": d.get("unseeded_constraint_observations", []),
        "on_bug": d["summary"]["eco_ops_on_constraint_bug_paths"],
    }



def pins_of(v):
    return v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"]


def signoff(ws):
    """Extracted check of one v6 run beside the baselines and the 6 December run of the same scenario."""
    sid = ws.split("-")[-1]
    g = json.loads((ROOT / f"work/{ws}/signoff/signoff.json").read_text())
    b = json.loads((ROOT / f"bench/baseline/{sid}.signoff.json").read_text())
    o = json.loads((ROOT / f"work/v4-{sid}/signoff/signoff.json").read_text())
    assert g["netlist_unchanged"], ws
    cf, tr, pp = g["constraints_in_force"], b["tool_repair"], g["with_pending_proposals"]
    return {"sid": sid, "given": pins_of(b["as_given"]), "tool": pins_of(tr), "old": pins_of(o["constraints_in_force"]),
            "est": pins_of(g["estimate"]), "ext": pins_of(cf),
            "setup": [tr["setup"]["failing_endpoints"], cf["setup"]["failing_endpoints"], pp["setup"]["failing_endpoints"]],
            "hold": [tr["hold"]["failing_endpoints"], g["estimate"]["hold"]["failing_endpoints"], cf["hold"]["failing_endpoints"]],
            "hold_ws": [g["estimate"]["hold"]["worst_slack_ns"], cf["hold"]["worst_slack_ns"]],
            "drc": [tr.get("route_drc_violations"), g["route_drc_violations"]]}


def eco_stats(ws):
    st = json.loads((ROOT / f"work/{ws}/state.json").read_text())
    rp = json.loads((ROOT / f"work/{ws}/report.json").read_text())
    acc = [e for e in st["eco"] if e["accepted"]]
    retried = [e for e in acc if (e.get("auto_trim") or {}).get("retries")]
    cond = (rp.get("conditional_on_human_confirmation") or {}).get("eco") or []
    return {"retried": len(retried), "dropped": sum(1 for e in retried if e["auto_trim"]["dropped_count"]),
            "conditional": len(cond), "open_real": len(rp["open"]["real_violations_not_fixed"])}


E = html.escape
runs = {k: [load(w) for w in ws] for k, _, ws in FAM}
allr = [r for v in runs.values() for r in v]
for r in allr:
    r["sg"], r["es"] = signoff(r["ws"]), eco_stats(r["ws"])
old = [load(w) for _, _, ws in OLD for w in ws]
tot = lambda rs, f: sum(f(r) for r in rs)
seeded, correct = tot(allr, lambda r: r["seeded"]), tot(allr, lambda r: r["correct"])
fw, audit, calls = tot(allr, lambda r: r["fw"]), tot(allr, lambda r: r["audit"]), tot(allr, lambda r: r["calls"])
att, acc = tot(allr, lambda r: r["eco"][0]), tot(allr, lambda r: r["eco"][1])
better = [r for r in allr if r["sg"]["ext"] < r["sg"]["tool"]]
rng = lambda rs, k: f"{min(r['sg'][k] for r in rs):,} to {max(r['sg'][k] for r in rs):,}"
names = lambda rs: ", ".join(r["scn"] for r in rs)


def fam_table():
    out = []
    for k, name, _ in FAM:
        v = runs[k]
        out.append(f"<tr><td>{E(name)}</td><td class='n'>{len(v)}</td><td class='n'>{tot(v, lambda r: r['correct'])} of {tot(v, lambda r: r['seeded'])}</td>"
                   f"<td class='n'>{tot(v, lambda r: r['fw'])}</td><td class='n'>{tot(v, lambda r: r['audit'])}</td>"
                   f"<td class='n'>{tot(v, lambda r: r['eco'][1])} of {tot(v, lambda r: r['eco'][0])}</td>"
                   f"<td class='n'>{rng(v, 'ext')}</td><td class='n'>{rng(v, 'tool')}</td></tr>")
    return "\n".join(out)


def run_table():
    out = []
    for k, name, _ in FAM:
        out.append(f"<tr class='grp'><th colspan='9'>{E(name)}</th></tr>")
        for r in runs[k]:
            faults = "; ".join(lab(f) for f in r["faults"]) or "none (clean design)"
            cls = "ok" if r["correct"] == r["seeded"] else "bad"
            verdict = f"<span class='pill {cls}'>{r['correct']} of {r['seeded']}</span>"
            if r["seeded"] == 0:
                verdict = ("<span class='pill warn'>1 finding to review</span>" if r["unmatched"] else
                           "<span class='pill warn'>observation, not graded</span>" if r["observations"] else "<span class='pill ok'>no false finding</span>")
            p, s, h = r["pins"], r["setup"], r["hold"]
            out.append(f"<tr><td class='m'>{r['scn']}</td><td>{E(faults)}</td><td>{verdict}</td>"
                       f"<td class='n'>{p[0]:,}</td><td class='n'>{p[1]:,}</td><td class='n'>{p[2]:,}</td>"
                       f"<td class='n'>{s[0]} / {s[1]} / {s[2]} / {s[3]}</td><td class='n'>{h[0]} / {h[1]} / {h[2]}</td>"
                       f"<td class='n'>{r['eco'][1]} of {r['eco'][0]}</td></tr>")
    return "\n".join(out)


def signoff_table():
    out = []
    for k, name, _ in FAM:
        out.append(f"<tr class='grp'><th colspan='9'>{E(name)}</th></tr>")
        for r in runs[k]:
            g = r["sg"]
            hold = f"{g['hold'][0]} / {g['hold'][2]}"
            if g["hold"][2] > g["hold"][1]:
                hold = f"<span class='pill warn'>{hold}</span>"
            out.append(f"<tr><td class='m'>{g['sid']}</td><td class='n'>{g['given']:,}</td><td class='n'>{g['tool']:,}</td><td class='n'>{g['old']:,}</td>"
                       f"<td class='n'>{g['est']:,}</td><td class='n'><b>{g['ext']:,}</b></td>"
                       f"<td class='n'>{g['setup'][0]} / {g['setup'][1]} / {g['setup'][2]}</td><td class='n'>{hold}</td>"
                       f"<td class='n'>{g['drc'][0]} / {g['drc'][1]}</td></tr>")
    return "\n".join(out)


# Shortfalls, each computed from the runs.
holdfix = [r for r in allr if r["hold"][0] > r["hold"][2]]                       # hold endpoints fixed by the loop (estimate)
holdbad = [r for r in holdfix if r["sg"]["hold"][2] > r["sg"]["hold"][1]]
su_worse = [r for r in allr if r["sg"]["setup"][1] > r["sg"]["setup"][0]]
su_better = [r for r in allr if r["sg"]["setup"][1] < r["sg"]["setup"][0]]
pp_worse = [r for r in allr if r["sg"]["setup"][2] > r["sg"]["setup"][0]]
clean = [r for r in allr if r["seeded"] == 0]
clean_flag = [r for r in clean if r["unmatched"]]
drc_loop = [r for r in allr if r["sg"]["drc"][1]]
drc_tool = [r for r in allr if r["sg"]["drc"][0]]
retried, dropped = tot(allr, lambda r: r["es"]["retried"]), tot(allr, lambda r: r["es"]["dropped"])
cond = [r for r in allr if r["es"]["conditional"]]
open_real = [r for r in allr if r["es"]["open_real"]]
deep = [r for r in allr if any(f.endswith(("real_deep_post", "real_trim_deep", "overtight_clock")) for f in r["faults"])]
missed = [r for r in allr if r["correct"] != r["seeded"]]


def shortfalls():
    li = []
    if missed:
        li.append(f"<li><b>{len(missed)} run(s) did not classify every fault:</b> {names(missed)}. "
                  + " ".join(f"{r['scn']}: {E(', '.join(lab(m) for m in r['missed']))}." for r in missed) + "</li>")
    if holdfix:
        li.append(f"<li><b>Hold fixes land with no margin and do not survive routing.</b> {len(holdfix)} runs fixed real hold failures with delay cells: "
                  + "; ".join(f"{r['scn']} from {r['hold'][0]} failing endpoints to {r['hold'][2]}" for r in holdfix)
                  + f" in the estimate. The gate accepts any slack above zero, and the fixed endpoints end within a fraction of a picosecond of it. After extraction {len(holdbad)} of the {len(holdfix)} have more failing: "
                  + "; ".join(f"{r['scn']} has {r['sg']['hold'][2]} (OpenROAD repair: {r['sg']['hold'][0]})" for r in holdbad)
                  + ". The routing margin covers design rules only; hold has none.</li>")
    li.append(f"<li><b>Setup after routing is no better than the tool's.</b> Under the constraints as seeded, the loop's result has more failing setup endpoints than OpenROAD's repair on "
              f"{len(su_worse)} of {len(allr)} scenarios, fewer on {len(su_better)} and the same on {len(allr) - len(su_worse) - len(su_better)}. Part of that is by design: a path the loop "
              f"classed as a constraint bug gets no ECO. The widest gap is {max(su_worse, key=lambda r: r['sg']['setup'][1] - r['sg']['setup'][0])['scn']}, {max(r['sg']['setup'][1] - r['sg']['setup'][0] for r in su_worse)} endpoints, where the tool repaired paths that fail only because of a wrong input delay. With the loop's pending proposals applied it is still behind on {len(pp_worse)}; errors on protected lines have no proposal, so this does not separate them out.</li>")
    li.append(f"<li><b>Most patches pass only on the automatic retry.</b> {retried} of the {acc} accepted patches failed a gate as first submitted and were accepted after the tool retried them; "
              f"{dropped} of those had operations left out. {att - acc} of {att} attempts ended rejected. The retry holds every gate unchanged, but the agent's first patch is usually not acceptable as written.</li>")
    if clean_flag:
        li.append(f"<li><b>A fault-free scenario got a finding.</b> In {names(clean_flag)} the agent recorded a protected-constraint finding on the reset pad's input transition. "
                  f"The observation is true of the constraints as written and other agents put it inside their design-rule finding, but it is not a seeded fault; the scorer lists it for review. "
                  f"{len(clean) - len(clean_flag)} of {len(clean)} clean runs reported no timing finding.</li>")
    onbug = [r for r in allr if r["on_bug"]]
    if onbug:
        li.append(f"<li><b>Some patches touched paths the agent had classed as a constraint bug.</b> The procedure says such a path gets no ECO. In {len(onbug)} runs ({names(onbug)}) "
                  f"{tot(onbug, lambda r: r['on_bug'])} resize operations sit on those paths; the agents made them as design-rule fixes. The scorer counts resizes only, so buffers on such paths are not in this number.</li>")
    if cond:
        li.append(f"<li><b>Some accepted ECOs rest on an unconfirmed finding.</b> In {len(cond)} runs ({names(cond)}) patches were gated with endpoints set aside because of a suspected wrong value on a protected line. "
                  f"The report lists {tot(cond, lambda r: r['es']['conditional'])} such ECOs as conditional on a person confirming the finding.</li>")
    if drc_loop or drc_tool:
        li.append(f"<li><b>Detailed routing is not always clean.</b> {len(drc_loop)} of the loop's results ({names(drc_loop) or 'none'}) and {len(drc_tool)} of OpenROAD's ({names(drc_tool) or 'none'}) end with routing violations, "
                  f"at most {max([r['sg']['drc'][1] for r in drc_loop] + [r['sg']['drc'][0] for r in drc_tool])} each.</li>")
    li.append(f"<li><b>A residue of design-rule pins remains after extraction:</b> {rng(allr, 'ext')} per run, against {rng(allr, 'est')} in the estimate the loop works with. "
              f"The margin is a fixed factor, not extraction inside the loop.</li>")
    return "\n".join(li)


def deep_rows():
    return "\n".join(f"<tr><td class='m'>{r['scn']}</td><td>{E('; '.join(lab(f) for f in r['faults']))}</td><td class='n'>{r['wns'][0]:.2f}</td><td class='n'>{r['wns'][1]:.2f}</td>"
                     f"<td class='n'>{r['setup'][1]} / {r['setup'][2]}</td></tr>" for r in deep)


o_seeded, o_correct = tot(old, lambda r: r["seeded"]), tot(old, lambda r: r["correct"])
o_att, o_acc = tot(old, lambda r: r["eco"][0]), tot(old, lambda r: r["eco"][1])
sub = {
    "RUNS": len(allr), "CORRECT": correct, "SEEDED": seeded, "FW": fw, "AUDIT": audit, "CALLS": f"{calls:,}", "ATT": att, "ACC": acc,
    "BETTER": len(better), "EXT_RANGE": rng(allr, "ext"), "TOOL_RANGE": rng(allr, "tool"), "OLD_RANGE": rng(allr, "old"), "EST_RANGE": rng(allr, "est"),
    "OLD_BETTER": sum(1 for r in allr if r["sg"]["old"] < r["sg"]["tool"]),
    "FAM_ROWS": fam_table(), "RUN_ROWS": run_table(), "SIGNOFF_ROWS": signoff_table(), "SHORTFALLS": shortfalls(), "DEEP_ROWS": deep_rows(),
    "O_RUNS": len(old), "O_CORRECT": o_correct, "O_SEEDED": o_seeded, "O_ATT": o_att, "O_ACC": o_acc,
    "O_STALLED": sum(1 for r in old if r["pins"][2] > 3), "OPEN_REAL": len(open_real), "OPEN_REAL_NAMES": names(open_real) or "none",
}
page = (Path(__file__).parent / "template.html").read_text()
for k, v in sub.items():
    page = page.replace("{{" + k + "}}", str(v))
assert "{{" not in page, page[page.index("{{"):][:60]
(Path(__file__).parent / "index.html").write_text(page)
print(json.dumps({k: v for k, v in sub.items() if not k.endswith("ROWS") and k != "SHORTFALLS"}, indent=1))
print(json.dumps({"hold_fixed": names(holdfix), "hold_fail_after_extraction": names(holdbad), "setup_worse": names(su_worse), "setup_better": names(su_better),
                  "retried": retried, "dropped": dropped, "conditional_runs": names(cond), "route_viol_loop": names(drc_loop), "route_viol_tool": names(drc_tool),
                  "deep": names(deep), "missed": names(missed), "clean_flagged": names(clean_flag)}, indent=1))
