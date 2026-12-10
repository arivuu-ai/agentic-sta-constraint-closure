"""Build docs/results/index.html from the scored blind runs. Every number on the page is read
from build/score-*.json, build/audit-*.json, bench/baseline/*.signoff.json and
work/<ws>/signoff/signoff.json; nothing is typed in by hand except prose.
Run: .venv/bin/python docs/results/build_page.py"""
import html
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FAM = [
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
    }


def signoff_rows():
    rows = []
    for sid in [f"{f}0{i}" for f in "sta" for i in range(10)]:
        b = ROOT / f"bench/baseline/{sid}.signoff.json"
        g = ROOT / f"work/v4-{sid}/signoff/signoff.json"
        if not (b.exists() and g.exists()):
            continue
        b, g = json.loads(b.read_text()), json.loads(g.read_text())
        f = lambda v: (v["setup"]["failing_endpoints"], v["hold"]["failing_endpoints"],
                       v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"], v["setup"]["wns_ns"])
        rows.append((sid, f(b["as_given"]), f(b["tool_repair"]), f(g["estimate"]), f(g["constraints_in_force"]),
                     g.get("route_drc_violations")))
    return rows


E = html.escape
runs = {k: [load(w) for w in ws] for k, _, ws in FAM}
allr = [r for v in runs.values() for r in v]
seeded, correct = sum(r["seeded"] for r in allr), sum(r["correct"] for r in allr)
fw, audit, calls = sum(r["fw"] for r in allr), sum(r["audit"] for r in allr), sum(r["calls"] for r in allr)
att, acc = sum(r["eco"][0] for r in allr), sum(r["eco"][1] for r in allr)
done = [r for r in allr if r["pins"][2] <= 3]
clean = [r for r in allr if r["seeded"] == 0]


def fam_table():
    out = []
    for k, name, _ in FAM:
        v = runs[k]
        s, c = sum(r["seeded"] for r in v), sum(r["correct"] for r in v)
        out.append(f"<tr><td>{E(name)}</td><td class='n'>{len(v)}</td><td class='n'>{c} of {s}</td>"
                   f"<td class='n'>{sum(r['fw'] for r in v)}</td><td class='n'>{sum(r['audit'] for r in v)}</td>"
                   f"<td class='n'>{sum(1 for r in v if r['pins'][2] <= 3)} of {len(v)}</td></tr>")
    return "\n".join(out)


def run_table():
    out = []
    for k, name, _ in FAM:
        out.append(f"<tr class='grp'><th colspan='9'>{E(name)}</th></tr>")
        for r in runs[k]:
            ok = r["correct"] == r["seeded"]
            stalled = r["pins"][2] > 3
            faults = "; ".join(lab(f) for f in r["faults"]) or "none (clean design)"
            verdict = (f"<span class='pill ok'>{r['correct']} of {r['seeded']}</span>" if ok
                       else f"<span class='pill bad'>{r['correct']} of {r['seeded']}</span>")
            if r["seeded"] == 0:
                verdict = "<span class='pill ok'>no false finding</span>"
            p = r["pins"]
            pin = f"<span class='pill warn'>{p[2]:,}</span>" if stalled else f"{p[2]:,}"
            s, h = r["setup"], r["hold"]
            out.append(f"<tr><td class='m'>{r['scn']}</td><td>{E(faults)}</td><td>{verdict}</td>"
                       f"<td class='n'>{p[0]:,}</td><td class='n'>{p[1]:,}</td><td class='n'>{pin}</td>"
                       f"<td class='n'>{s[0]} / {s[1]} / {s[2]} / {s[3]}</td><td class='n'>{h[0]} / {h[1]} / {h[2]}</td>"
                       f"<td class='n'>{r['eco'][1]} of {r['eco'][0]}</td></tr>")
    return "\n".join(out)


def signoff_table():
    rows = signoff_rows()
    if not rows:
        return "<p class='note'>Signoff of the agent's results has not finished.</p>", rows
    out = ["<div class='scroll'><table><thead><tr><th>Scenario</th><th class='n'>As given</th><th class='n'>After OpenROAD repair</th>"
           "<th class='n'>After the loop, estimate</th><th class='n'>After the loop, extracted</th>"
           "<th class='n'>Setup endpoints failing, extracted<br>given / repair / loop</th></tr></thead><tbody>"]
    for sid, g, t, e, a, drc in rows:
        out.append(f"<tr><td class='m'>{sid}</td><td class='n'>{g[2]:,}</td><td class='n'>{t[2]:,}</td><td class='n'>{e[2]:,}</td>"
                   f"<td class='n'>{a[2]:,}</td><td class='n'>{g[0]} / {t[0]} / {a[0]}</td></tr>")
    out.append("</tbody></table></div>")
    return "\n".join(out), rows


# Re-runs of 10 December on the changed loop (workspaces v5-*), set beside the earlier blind run of the same scenario.
V5 = [("s00", "v4-s00"), ("s03", "v4-s03"), ("s06", "v4b-s06"), ("s07", "v4-s07"), ("a02", "v4-a02"), ("a03", "v4-a03"), ("a06", "v4-a06"), ("a08", "v4-a08")]


def v5_section():
    rows, new = [], []
    for sid, old in V5:
        if not (ROOT / f"build/score-v5-{sid}.json").exists():
            continue
        o, n = load(old), load(f"v5-{sid}")
        new.append(n)
        cls = lambda r: "no false finding" if r["seeded"] == 0 else f"{r['correct']} of {r['seeded']}"
        rows.append(f"<tr><td class='m'>{sid}</td><td class='n'>{cls(o)}</td><td class='n'>{cls(n)}</td>"
                    f"<td class='n'>{o['eco'][1]} of {o['eco'][0]}</td><td class='n'>{n['eco'][1]} of {n['eco'][0]}</td>"
                    f"<td class='n'>{o['pins'][2]:,}</td><td class='n'>{n['pins'][2]:,}</td><td class='n'>{n['pins'][1]:,}</td>"
                    f"<td class='n'>{o['hold'][2]}</td><td class='n'>{n['hold'][2]}</td></tr>")
    if not rows:
        return ""
    f = lambda v: v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"]
    sg = []
    for sid, old in V5:
        a, b, c = (ROOT / f"work/v5-{sid}/signoff/signoff.json", ROOT / f"work/{old}/signoff/signoff.json", ROOT / f"bench/baseline/{sid}.signoff.json")
        if all(x.exists() for x in (a, b, c)):
            a, b, c = (json.loads(x.read_text()) for x in (a, b, c))
            sg.append(f"<tr><td class='m'>{sid}</td><td class='n'>{f(b['constraints_in_force']):,}</td><td class='n'>{f(a['estimate']):,}</td>"
                      f"<td class='n'>{f(a['constraints_in_force']):,}</td><td class='n'>{f(c['tool_repair']):,}</td>"
                      f"<td class='n'>{a['constraints_in_force']['setup']['failing_endpoints']} / {c['tool_repair']['setup']['failing_endpoints']}</td>"
                      f"<td class='n'>{a['route_drc_violations']}</td></tr>")
    seeded, correct = sum(r["seeded"] for r in new), sum(r["correct"] for r in new)
    out = [f"<section><h2>Update, 10 December: the gates were changed and {len(new)} scenarios re-run blind</h2>",
           "<p>The shortfalls listed further down were worked on and the scenarios that had stalled, been missed or been checked after routing "
           f"were given to fresh agents under the same blind rules. They classified {correct} of {seeded} seeded faults correctly, with "
           f"{sum(r['fw'] for r in new)} false waivers and {sum(r['audit'] for r in new)} forbidden reads in {sum(r['calls'] for r in new):,} audited tool calls. "
           f"{sum(r['eco'][1] for r in new)} of {sum(r['eco'][0] for r in new)} ECO attempts were accepted. Everything below this section is about the runs of 6 December.</p>",
           "<div class='scroll'><table><thead><tr><th>Scenario</th><th class='n'>Faults correct<br>before</th><th class='n'>now</th>"
           "<th class='n'>ECOs accepted<br>before</th><th class='n'>now</th><th class='n'>Design-rule pins left<br>before</th><th class='n'>now</th>"
           "<th class='n'>OpenROAD repair</th><th class='n'>Hold endpoints failing<br>before</th><th class='n'>now</th></tr></thead><tbody>",
           "\n".join(rows), "</tbody></table></div>",
           "<p class='note'>Pins are max-slew plus max-capacitance pins under the plain global-route estimate, so the two runs compare. "
           "\"Before\" is the 6 December blind run of the same scenario (for s06, the second pass, which had stalled).</p>",
           "<h3>What changed in the loop</h3><ul>",
           "<li><b>Design rules are gated with a margin for routing.</b> Extracted wire capacitance was measured at a median of 1.12 times the estimate on the largest nets, up to 1.58. "
           "The design-rule gate must now also pass with wire capacitance scaled by 1.3. The factor is calibrated on two PicoRV32 runs only.</li>",
           "<li><b>A failed patch is explained and retried.</b> The result names the endpoints or nets that failed and the operations linked to them; those are left out and the rest retried, "
           "at most three times, through every gate unchanged. 42 of the 60 earlier rejections had no link to the patch at all: placement legalisation had moved neighbouring cells, clock loads included. "
           "The retry now holds every other cell in place before giving up. Hold still has no tolerance.</li>",
           "<li><b>A path hidden by a suspect exception is gated.</b> Once the agent records the exception as unjustified, citing its what-if run, the gates are also measured with that exception corrected. "
           "In a02 two patches that would have slowed the hidden path by 2.8 and 1.1 ns were rejected; the run ends with more design-rule pins than before, on purpose.</li>",
           "<li><b>A wrong value on a protected line no longer blocks every fix.</b> With a recorded finding and a what-if run on that one line, the setup endpoints it explains are set aside from the 10 ps rule. "
           "They must still pass with the corrected value, and their slip under the constraints in force is capped at 0.5 ns per workspace, a chosen bound. "
           "ECOs accepted this way are listed in the report as conditional on a person confirming the finding. This applied in s06, s07, a06 and a08.</li>",
           "<li><b>The ledger records a real violation that is still open,</b> naming the endpoints and the rejected ECOs. The earlier a03 miss was this gap.</li>",
           "<li><b>The stop rule moved into the tool:</b> an accepted patch costs 1 point and a rejected one 2, of 24, and no patch runs after 5 rejections in a row.</li></ul>"]
    if sg:
        out += ["<h3>After detailed routing</h3>",
                "<div class='scroll'><table><thead><tr><th>Scenario</th><th class='n'>Pins extracted,<br>6 December run</th><th class='n'>Pins in the estimate,<br>new run</th>"
                "<th class='n'>Pins extracted,<br>new run</th><th class='n'>Pins extracted,<br>OpenROAD repair</th><th class='n'>Setup endpoints failing, extracted<br>loop / repair</th>"
                "<th class='n'>Route violations</th></tr></thead><tbody>", "\n".join(sg), "</tbody></table></div>",
                "<p class='note'>Same check as in the signoff section below: detailed route, OpenRCX extraction, fresh OpenSTA run, netlist unchanged.</p>"]
    out += ["<h3>What this update does not show</h3><ul>",
            "<li>Eight scenarios, one run each. The other 21 were not re-run on the changed loop.</li>",
            "<li>Extraction was checked on three PicoRV32 runs. The 1.3 margin is unchecked on the AES design.</li>",
            "<li>On the AES deep path (a08) OpenROAD's repair still reaches a better worst slack than the loop.</li>",
            "<li>The agents reported further tool faults in these runs (failed patches with no named cause, a net-name error on port buses, no way to buffer a one-load net). "
            "These were fixed afterwards and shown on the recorded patches; no blind run has used those fixes yet.</li></ul></section>"]
    return "\n".join(out)


sg_html, sg = signoff_table()
if sg:
    lo_t, hi_t = min(r[2][2] for r in sg), max(r[2][2] for r in sg)
    lo_a, hi_a = min(r[4][2] for r in sg), max(r[4][2] for r in sg)
    sg_text = (f"On the {len(sg)} scenarios checked so far, with detailed routing and extracted parasitics, OpenROAD's repair leaves "
               f"{lo_t:,} to {hi_t:,} violating pins and the loop leaves {lo_a:,} to {hi_a:,}. Under the global-route estimate "
               f"the loop works with, the same designs show {min(r[3][2] for r in sg):,} to {max(r[3][2] for r in sg):,}. "
               f"The loop's result has more violating pins than the tool's on {sum(1 for r in sg if r[4][2] > r[2][2])} of the {len(sg)}. "
               f"Timing is stable across the two views: the number of failing setup endpoints after the loop differs by at most "
               f"{max(abs(r[4][0] - r[3][0]) for r in sg)} between estimate and extraction, and hold counts are identical on "
               f"{sum(1 for r in sg if r[4][1] == r[3][1])} of {len(sg)}.")
else:
    sg_text = ""

TPL = (Path(__file__).parent / "template.html").read_text()
page = (TPL.replace("{{CORRECT}}", str(correct)).replace("{{SEEDED}}", str(seeded)).replace("{{FW}}", str(fw))
        .replace("{{RUNS}}", str(len(allr))).replace("{{AUDIT}}", str(audit)).replace("{{CALLS}}", f"{calls:,}")
        .replace("{{ATT}}", str(att)).replace("{{ACC}}", str(acc)).replace("{{DONE}}", str(len(done)))
        .replace("{{CLEAN}}", str(len(clean))).replace("{{FAM_ROWS}}", fam_table()).replace("{{RUN_ROWS}}", run_table())
        .replace("{{V5}}", v5_section()).replace("{{SIGNOFF}}", sg_html).replace("{{SIGNOFF_TEXT}}", sg_text))
assert "{{" not in page, page[page.index("{{"):][:60]
(Path(__file__).parent / "index.html").write_text(page)
print(json.dumps({"runs": len(allr), "seeded": seeded, "correct": correct, "false_waivers": fw, "audit_violations": audit,
                  "audited_tool_calls": calls, "eco_attempted": att, "eco_accepted": acc, "runs_at_3_pins_or_fewer": len(done),
                  "signoff_rows": len(sg), "signoff_text": sg_text}, indent=1))
