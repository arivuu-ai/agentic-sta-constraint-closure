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
    for i in range(10):
        sid = f"s0{i}"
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


sg_html, sg = signoff_table()
if sg:
    lo_t, hi_t = min(r[2][2] for r in sg), max(r[2][2] for r in sg)
    lo_a, hi_a = min(r[4][2] for r in sg), max(r[4][2] for r in sg)
    sg_text = (f"On the {len(sg)} original scenarios, with detailed routing and extracted parasitics, OpenROAD's repair leaves "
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
        .replace("{{SIGNOFF}}", sg_html).replace("{{SIGNOFF_TEXT}}", sg_text))
assert "{{" not in page, page[page.index("{{"):][:60]
(Path(__file__).parent / "index.html").write_text(page)
print(json.dumps({"runs": len(allr), "seeded": seeded, "correct": correct, "false_waivers": fw, "audit_violations": audit,
                  "audited_tool_calls": calls, "eco_attempted": att, "eco_accepted": acc, "runs_at_3_pins_or_fewer": len(done),
                  "signoff_rows": len(sg), "signoff_text": sg_text}, indent=1))
