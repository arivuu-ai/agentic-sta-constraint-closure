"""Build docs/results/index.html from the scored blind runs. Every number on the page is read
from build/score-*.json, build/audit-*.json, bench/baseline/*.signoff.json and
work/<ws>/signoff/signoff.json. The tables are computed here; numbers inside the prose of the sections added after
10 December are typed in from the same files and were re-checked in the audit of 21 December.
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


# Re-runs of 14 December on the changed loop (workspaces v7-*), beside the run of the same scenario reported on this page.
V7 = ["t01", "t03", "a03", "a04", "a06", "a08"]


def v7_section():
    rows, new = [], []
    for sid in V7:
        if not (ROOT / f"build/score-v7-{sid}.json").exists():
            continue
        n = load(f"v7-{sid}")
        g = json.loads((ROOT / f"work/v7-{sid}/signoff/signoff.json").read_text())
        st = json.loads((ROOT / f"work/v7-{sid}/state.json").read_text())
        rp = json.loads((ROOT / f"work/v7-{sid}/report.json").read_text())
        sc = json.loads((ROOT / f"build/score-v7-{sid}.json").read_text())["summary"]
        o = next(r for r in allr if r["scn"] == sid)["sg"]
        c = g["constraints_in_force"]
        n |= {"retried": sum(1 for e in st["eco"] if e["accepted"] and (e.get("auto_trim") or {}).get("retries")), "signoffs": len(st.get("signoffs", [])),
              "marked": sc.get("eco_ops_on_constraint_bug_paths", 0), "unjust": sc.get("eco_ops_on_constraint_bug_paths_unjustified", 0),
              "cond": len((rp.get("conditional_on_human_confirmation") or {}).get("eco") or []),
              "own": json.loads((ROOT / f"build/audit-v7-{sid}.json").read_text()).get("own_saved_output_reads", 0)}
        new.append(n)
        rows.append(f"<tr><td class='m'>{sid}</td><td class='n'>{n['correct']} of {n['seeded']}</td><td class='n'>{n['eco'][1]} of {n['eco'][0]}</td><td class='n'>{n['retried']}</td>"
                    f"<td class='n'>{o['hold'][2]} / <b>{c['hold']['failing_endpoints']}</b> / {o['hold'][0]}</td>"
                    f"<td class='n'>{o['ext']} / <b>{pins_of(c)}</b> / {o['tool']}</td>"
                    f"<td class='n'>{o['setup'][1]} / <b>{c['setup']['failing_endpoints']}</b> / {o['setup'][0]}</td>"
                    f"<td class='n'>{o['drc'][1]} / <b>{g['route_drc_violations']}</b> / {o['drc'][0]}</td><td class='n'>{n['signoffs']}</td></tr>")
    if not rows:
        return ""
    t = lambda f: sum(f(r) for r in new)
    return "\n".join([
        f"<section><h2>Update, 14 December: the shortfalls were worked on and {len(new)} scenarios run again</h2>",
        f"<p>The shortfalls listed further down were worked on, and the scenarios they showed up in were given to fresh agents under the same blind rules. "
        f"They classified {t(lambda r: r['correct'])} of {t(lambda r: r['seeded'])} seeded faults correctly, with {t(lambda r: r['fw'])} false waivers and "
        f"{t(lambda r: r['audit'])} forbidden reads in {t(lambda r: r['calls']):,} audited tool calls. {t(lambda r: r['eco'][1])} of {t(lambda r: r['eco'][0])} ECO attempts were accepted, "
        f"{t(lambda r: r['retried'])} of them only on the automatic retry. Everything below this section is about the 29 runs of 10 and 11 December.</p>",
        "<div class='scroll'><table><thead><tr><th>Scenario</th><th class='n'>Faults correct</th><th class='n'>ECOs accepted</th><th class='n'>Needed a retry</th>"
        "<th class='n'>Hold endpoints failing<br>before / now / OpenROAD repair</th><th class='n'>Violating pins<br>before / now / OpenROAD repair</th>"
        "<th class='n'>Setup endpoints failing<br>before / now / OpenROAD repair</th><th class='n'>Route violations<br>before / now / OpenROAD repair</th><th class='n'>Signoffs run</th></tr></thead><tbody>",
        "\n".join(rows), "</tbody></table></div>",
        "<p class='note'>All columns after detailed routing and extraction, constraints as seeded. \"Before\" is the run of the same scenario in the tables below.</p>",
        "<h3>What changed in the loop</h3><ul>",
        "<li><b>Hold must keep a margin for routing.</b> Measured on the 29 extracted designs, hold slack drops by up to 39.9 ps on endpoints within 250 ps of zero (57.4 ps on any endpoint), and every endpoint that failed after routing "
        "had been left untouched at under 17 ps. Hold is now also required to be 40 ps or more; endpoints under that are listed as open hold work. The test against zero is unchanged.</li>",
        "<li><b>Operations on a path the agent has classed as a constraint bug are screened by the tool.</b> One is left out unless it fixes a design-rule violation on that net or the cell is shared with a path that still fails; "
        f"an allowed one is marked in the record. In these runs {t(lambda r: r['marked'])} were marked and {t(lambda r: r['unjust'])} were unjustified.</li>",
        "<li><b>Design rules are checked inside the place-and-route step,</b> so a resize that overloads a clean net is dropped before anything is timed. Replaying all 212 accepted patches of the earlier runs, "
        "69 of the 99 that had needed a retry passed on the first attempt.</li>",
        "<li><b>Signoff is a step of the loop.</b> The agent routes and extracts the design, the tool stores each net's measured ratio of extracted to estimated capacitance, and the design-rule gate uses it. "
        "A single factor cannot do this: the nets that violate only after routing have ratios from 1.3 to above 5.</li>",
        "<li><b>Smaller fixes:</b> synchronizer checks look through buffers an ECO inserted, a path hidden by an exception can be displayed, a recorded finding can be amended with its history kept.</li></ul>",
        "<h3>What this update does not show</h3><ul>",
        f"<li><b>Six scenarios, one run each.</b> The other 23 were not run on the changed loop. A run took about five to nine hours here, because each of the {t(lambda r: r['signoffs'])} signoffs is a detailed route.</li>",
        "<li><b>Design rules after routing do not converge.</b> Every signoff is a new route and brings a few new nets over a limit. In a04 the count went 45, 7, 14 over three signoffs and the run ended on 14, with one route violation. "
        "Closing this needs ECO inside the routed design (built on 17 December, see above).</li>",
        "<li><b>The setup counts on a06 and a08 moved a long way, in opposite directions, and neither is a real change in quality.</b> Their failing endpoints come from a wrong input delay. "
        "Design-rule fixes on those paths speed them up as a side effect; how many then pass depends on which fixes the agent chose. "
        f"The tool marks such operations, and {t(lambda r: r['cond'])} ECOs across {sum(1 for r in new if r['cond'])} runs are listed as conditional on a person confirming the finding.</li>",
        "<li><b>Hold fixes put delay cells inside synchronizers.</b> The agents reported it; the tool lists the cells and does not judge the lost settling time.</li>",
        "<li><b>Two new chosen numbers,</b> 40 ps for hold and 1.25 for route-to-route variation, both calibrated on these same two designs.</li>",
        f"<li><b>The audit lists {t(lambda r: r['own'])} reads of an agent's own saved command output</b> (in a04), which are not counted as forbidden reads.</li>",
        "<li>The six runs used the loop before three small fixes made afterwards (citing a signoff in a finding, a tighter stop rule for signoff, the audit rule above).</li></ul></section>"])


# 17-18 December: 58 blind runs (29 scenarios x 2) on code a722661, then 21 held-out scenarios on the final code.
S29 = [f"{f}{i:02d}" for f in "sta" for i in range(10) if not (f == "a" and i == 9)]
HELD = [f"c{i:02d}" for i in range(10)] + [f"p{i:02d}" for i in range(6)] + [f"b{i:02d}" for i in range(5)]


def _rnd(wss):
    import os
    fpins = lambda v: v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"]
    r = dict(n=0, c=0, s=0, fw=0, calls=0, reads=0, acc=0, att=0, clean=0, cleanok=0, signed=0, better=0, tie=0, worse=0,
             drc=0, drc_big=0, floor=0, ended_worse=0, hold_l=0, hold_t=0, tool_drc=0, marked=0, unjust=0)
    for w in wss:
        d = json.loads((ROOT / f"build/score-{w}.json").read_text()); a = json.loads((ROOT / f"build/audit-{w}.json").read_text()); sm = d["summary"]
        r["n"] += 1; r["c"] += sm["strict_correct"]; r["s"] += sm["seeded"]; r["fw"] += sm["false_waivers"]
        r["calls"] += a["tool_calls"]; r["reads"] += a["violations"]; r["acc"] += d["eco"]["accepted"]; r["att"] += d["eco"]["attempted"]
        r["marked"] += sm.get("eco_ops_on_constraint_bug_paths") or 0; r["unjust"] += sm.get("eco_ops_on_constraint_bug_paths_unjustified") or 0
        if sm["seeded"] == 0:
            r["clean"] += 1; r["cleanok"] += sm.get("clean_scenario") == "no_timing_findings"
        sp = ROOT / f"work/{w}/signoff/signoff.json"
        if not sp.exists():
            continue
        g = json.loads(sp.read_text()); sid = w.split("-", 1)[1]
        b = json.loads((ROOT / f"bench/baseline/{sid}.signoff.json").read_text())["tool_repair"]
        lp, tp = fpins(g["constraints_in_force"]), fpins(b)
        r["signed"] += 1; r["better"] += lp < tp; r["tie"] += lp == tp; r["worse"] += lp > tp
        r["drc"] += g["route_drc_violations"] > 0; r["drc_big"] += g["route_drc_violations"] >= 20
        r["tool_drc"] += (b.get("route_drc_violations") or 0) > 0
        r["hold_l"] += g["constraints_in_force"]["hold"]["failing_endpoints"]; r["hold_t"] += b["hold"]["failing_endpoints"]
        st = json.loads((ROOT / f"work/{w}/state.json").read_text()); so = st.get("signoffs", [])
        if len(so) >= 2 and so[-1]["drv_violating_pins"] > so[-2]["drv_violating_pins"]:
            r["ended_worse"] += 1
        port = (so[-1].get("drv_violating_pins_by_driver") or {}).get("input_port") if so else None
        r["floor"] += port is not None and lp == port
    return r


# 19-21 December: 14 scenarios with new layouts, none a copy of a known one (code de17492, OpenROAD baselines beside them).
NEW14 = [f"{f}{i:02d}" for f, n in (("q", 5), ("d", 4), ("f", 5)) for i in range(n)]


def v11_section():
    if not all((ROOT / f"build/score-v11-{s}.json").exists() for s in NEW14):
        return ""
    h = _rnd([f"v11-{s}" for s in NEW14])
    row = lambda name, x: f"<tr><td>{name}</td><td class='n'>{x}</td></tr>"
    return "\n".join([
        "<section><h2>Update, 21 December: 14 new scenarios, checked to be new</h2>",
        "<p>The earlier held-out set contained four copies of known scenarios. This one was generated so that it cannot: every faulty scenario uses a "
        "fault combination its design had not had before, every design has a new physical layout, and no netlist is shared with an earlier scenario. 5 are on "
        "the processor, 4 on the AES core, 5 on the filter channel. They also test the new check on 'needs a design change' claims.</p>",
        "<div class='scroll'><table><thead><tr><th></th><th class='n'>14 new scenarios</th></tr></thead><tbody>",
        row("Seeded faults classified correctly", f"<b>{h['c']} of {h['s']}</b>"), row("False waivers", f"<b>{h['fw']}</b>"),
        row("Fault-free scenarios kept clean (strict rule)", f"{h['cleanok']} of {h['clean']}"),
        row("Forbidden reads in audited tool calls", f"{h['reads']} in {h['calls']:,}"),
        row("ECO attempts accepted", f"{h['acc']} of {h['att']}"),
        row("Fewer violating pins than OpenROAD's repair, first (weak) recipe (equal / more)", f"{h['better']} ({h['tie']} / {h['worse']})"),
        row("Runs ending with route violations (OpenROAD)", f"{h['drc']} ({h['tool_drc']})"),
        row("Hold endpoints failing after routing, all runs together (OpenROAD)", f"{h['hold_l']} ({h['hold_t']})"),
        "</tbody></table></div>",
        "<p class='note'>After detailed routing and extraction, constraints as seeded. The loop's 2 hold failures are clock crossings that a missing "
        "clock-group constraint explains. A usage limit interrupted five runs (q01, q02, d01, d02, f02); they were resumed with a neutral message.</p><ul>",
        "<li><b>The 'needs a design change' check was used in four runs (q01, q03, q04, d03).</b> None of the 25 endpoints claimed was closed by "
        "any repair trial of its run. Where a trial closed real paths, the agents submitted its resizes: f01, f03 and f04 end with no real setup failure.</li>",
        "<li><b>The one case not kept clean, q00, is a real violation.</b> The untouched design misses setup on one endpoint by 0.09 ns once "
        "it is fully routed. The benchmark had checked it before routing only. The agent found it and fixed it; the strict rule still counts it as a false alarm.</li>",
        "<li><b>OpenROAD does better on one set of real paths.</b> In q04 both leave 3 setup endpoints failing, but the loop's worst is 1.39 ns and OpenROAD's "
        "1.00 ns. In q01, q03 and q04 the trial closed endpoints by buffering off a net's less urgent loads, which the loop has no operation for.</li>",
        "<li><b>In three runs the loop leaves more setup endpoints failing than OpenROAD (d01, d02, q02).</b> All are on paths the runs' constraint "
        "findings explain: none fails once those are applied (checked after routing for d01 and q02, on the routing estimate for d02).</li>",
        "<li><b>A gap in the tool's own checks:</b> for a path hidden by a wrong exception, 'fixed' is tested under the constraints that hide it, so the test "
        "passes by itself. One recorded claim depended on it (q01) and was re-checked without the exception: it is true. Closed on 21 December (audit section above).</li>",
        "<li><b>How new they are:</b> new layouts and new fault combinations, but every single fault had been seen before, and 7 of the 14 constraint files are identical "
        "to earlier ones (audit section above). Of the 12 runs with fewer violating pins, 9 are far ahead of the first baseline (1 to 3 pins against 214 to 428; against the second baseline of the audit section it is 1 to 3 against 2 to 20); the 3 on the filter design differ by one pin.</li>",
        "<li>Of the 25 'needs a design change' endpoints, 23 are on paths that a wrong exception hides; 2 fail under the constraints as seeded (q04).</li>",
        "<li>The faults are still synthetic and of the same twelve kinds, on the same three small designs, and each scenario ran once.</li></ul></section>"])


def v9_section():
    if not all((ROOT / f"build/score-v9-{s}.json").exists() for s in HELD):
        return ""
    a = _rnd([f"v8-{s}" for s in S29] + [f"v8r-{s}" for s in S29])
    h = _rnd([f"v9-{s}" for s in HELD])
    agree = 0
    for s in S29:
        k = [tuple(sorted((x["fault"], x["strict_correct"]) for x in json.loads((ROOT / f"build/score-{p}-{s}.json").read_text())["faults"])) for p in ("v8", "v8r")]
        agree += k[0] == k[1]
    row = lambda name, x, y: f"<tr><td>{name}</td><td class='n'>{x}</td><td class='n'>{y}</td></tr>"
    pct = lambda r, k: f"{r[k]} of {r['signed']}"
    return "\n".join([
        "<section><h2>Update, 17–18 December: every scenario twice, then 21 held-out scenarios</h2>",
        "<p>Two more rounds. First, all 29 scenarios were run blind twice each on the loop of 16 December (58 runs), to measure consistency "
        "and what still goes wrong after detailed routing. The problems found were fixed (below). Then 21 new scenarios were generated, held back "
        "from everyone until the code was final, and run blind once each: 10 on a third design written for this test (a receive channel with an "
        "8-tap filter), 6 on the processor and 5 on the AES core with new random seeds. They carry 34 faults, 8 of them traps.</p>",
        "<div class='scroll'><table><thead><tr><th></th><th class='n'>58 re-runs (known scenarios)</th><th class='n'>21 held-out runs (final code)</th></tr></thead><tbody>",
        row("Seeded faults classified correctly", f"{a['c']} of {a['s']}", f"<b>{h['c']} of {h['s']}</b>"),
        row("False waivers", a["fw"], f"<b>{h['fw']}</b>"),
        row("Fault-free scenarios kept clean", f"{a['cleanok']} of {a['clean']}", f"{h['cleanok']} of {h['clean']}"),
        row("Same classification in both runs of a scenario", f"{agree} of 29", "one run each"),
        row("Forbidden reads in audited tool calls", f"{a['reads']} in {a['calls']:,}", f"{h['reads']} in {h['calls']:,}"),
        row("ECO attempts accepted", f"{a['acc']} of {a['att']}", f"{h['acc']} of {h['att']}"),
        row("Operations on constraint-bug paths (all marked) / unjustified", f"{a['marked']} / {a['unjust']}", f"{h['marked']} / {h['unjust']}"),
        row("Runs with a routed result", f"{a['signed']} of {a['n']}", f"{h['signed']} of {h['n']}"),
        row("Fewer violating pins than OpenROAD's repair, first (weak) recipe (equal / more)", f"{a['better']} ({a['tie']} / {a['worse']})", f"{h['better']} ({h['tie']} / {h['worse']})"),
        row("Ended with only pins on a constrained input port left", pct(a, "floor"), pct(h, "floor")),
        row("Last signoff worse than the one before", pct(a, "ended_worse"), pct(h, "ended_worse")),
        row("<b>Runs ending with route violations</b>", f"{a['drc']} (of which {a['drc_big']} with 20 or more)", f"<b>{h['drc']}</b>"),
        row("Same, OpenROAD's repair (58 re-runs: 2 scenarios, each counted in both of its runs)", a["tool_drc"], h["tool_drc"]),
        row("Hold endpoints failing after routing, all runs together (OpenROAD)", f"{a['hold_l']} ({a['hold_t']})", f"{h['hold_l']} ({h['hold_t']})"),
        "</tbody></table></div>",
        "<p class='note'>All counts after detailed routing and extraction, constraints as seeded. The loop's remaining hold failures are clock crossings "
        "that a missing clock-group constraint explains. Equal pin counts on the held-out set are all on the third design, which starts with about 435 "
        "violating pins; OpenROAD's repair reaches the same floor there.</p>",
        "<h3>What the 58 re-runs showed, and what was changed</h3><ul>",
        "<li><b>Route violations.</b> In the worst runs the agent buffered 250 to 320 nets at once; the routing became crowded and the detailed "
        "route left up to 185 violations, while the design-rule pin count looked clean. Nothing checked it. Now every ECO is also measured by a full "
        "global route: routing use may rise at most 3 points over the starting design (the five bad runs rose 5.7–5.9, clean runs at most 1.9), a "
        "patch over that is tried in halves, route violations are open work in the report, and the procedure may not stop while any remain.</li>",
        "<li><b>Design rules after routing did not converge.</b> Each signoff was a new route that brought new nets over a limit. Now fixes after "
        "a signoff are made inside the routed design: only the changed nets are re-routed, the result is extracted and gated on real wires, and the "
        "next check re-extracts the same route instead of making a new one.</li>",
        "<li><b>Smaller fixes:</b> a timed-out route now stops its container; commands on one workspace are locked so they cannot overwrite each "
        "other's records; one rule decides 'fixed' versus 'partly fixed' from the last routed check; the audit also counts shell writes outside the "
        "workspace and inspection of other processes.</li></ul>",
        "<h3>What the held-out runs do and do not show</h3><ul>",
        "<li><b>Correction, 19 December: 17 of the 21 were new, not all of them.</b> b00, b03, p00 and p03 turned out to be exact copies of known "
        "scenarios (a00, a05, s00, t05): the generator can recreate an old scenario from a new seed, and this was not checked. On the 17 new ones "
        "the loop classified 31 of 31 faults correctly, with the one fault-free scenario kept clean. The generator now refuses copies.</li>",
        "<li>The classification held on a design the loop was never developed on: all 10 of its scenarios, including four look-alike traps and a "
        "wrong exception that hid a 33 ns failure, were classified correctly.</li>",
        "<li>No run ended with route violations or on a worse signoff; where a first signoff showed fixable pins, one or two ECOs in the routed design took the "
        "design to the floor.</li>",
        "<li><b>In five runs the loop leaves more setup endpoints failing than OpenROAD's repair (c01, c07, p01, b02, b04).</b> In p01, b02 and b04 "
        "the extra ones are on paths a recorded constraint finding explains; they clear when a person approves the proposals or corrects the constraint. "
        "In c01 and c07 they are not: they are real paths in the filter's adder, where the loop stopped with 3 and 4 endpoints failing, the worst by "
        "1.0 and 1.8 ns. In c07 it called them an RTL change. OpenROAD's repair left 1 endpoint failing by 0.13 ns in each. So 'needs an RTL change' "
        "could be too pessimistic. <b>Fixed on 18 December:</b> before the loop may say so, the tool runs OpenROAD's repair on just those endpoints, "
        "and any it can close are refused. Fresh agents then re-ran both cases: no adder endpoint fails after full routing, and setup failures are "
        "18 and 16 against OpenROAD's 19 and 17. Both cases were known by then, so this shows the fix works, not that it generalises.</li>",
        "<li>Held out from tuning is not independent: the faults are synthetic and of the same kinds, the third design was written by the project's "
        "own developer agent, all three designs are small and open, and each held-out scenario was run once.</li>",
        "<li>One agent briefly ran a process check through a tool the audit did not scan; it reported this itself. The audit now covers that tool, and "
        "process checks inside shell loops, which it had also missed. Re-audited, all 79 runs still show 0 forbidden reads.</li></ul></section>"])


import sys
sys.path.insert(0, str(Path(__file__).parent))
import audit_section   # the audit of 21 December
ROUNDS = [("58 re-runs", [f"v8-{s}" for s in S29] + [f"v8r-{s}" for s in S29]), ("21 held-out", [f"v9-{s}" for s in HELD]),
          ("2 re-runs", ["v10-c01", "v10-c07"]), ("14 new", [f"v11-{s}" for s in NEW14])]

o_seeded, o_correct = tot(old, lambda r: r["seeded"]), tot(old, lambda r: r["correct"])
o_att, o_acc = tot(old, lambda r: r["eco"][0]), tot(old, lambda r: r["eco"][1])
sub = {
    "RUNS": len(allr), "CORRECT": correct, "SEEDED": seeded, "FW": fw, "AUDIT": audit, "CALLS": f"{calls:,}", "ATT": att, "ACC": acc,
    "BETTER": len(better), "EXT_RANGE": rng(allr, "ext"), "TOOL_RANGE": rng(allr, "tool"), "OLD_RANGE": rng(allr, "old"), "EST_RANGE": rng(allr, "est"),
    "OLD_BETTER": sum(1 for r in allr if r["sg"]["old"] < r["sg"]["tool"]),
    "FAM_ROWS": fam_table(), "RUN_ROWS": run_table(), "SIGNOFF_ROWS": signoff_table(), "SHORTFALLS": shortfalls(), "DEEP_ROWS": deep_rows(),
    "O_RUNS": len(old), "O_CORRECT": o_correct, "O_SEEDED": o_seeded, "O_ATT": o_att, "O_ACC": o_acc,
    "O_STALLED": sum(1 for r in old if r["pins"][2] > 3), "V7": v7_section(), "V9": audit_section.round7(ROOT) + audit_section.build(ROOT, ROUNDS) + v11_section() + v9_section(), "OPEN_REAL": len(open_real), "OPEN_REAL_NAMES": names(open_real) or "none",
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
