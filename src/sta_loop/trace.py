"""Trace page: one static HTML file per workspace that shows what the loop did, in order,
and why each step was allowed. It only renders what is already recorded in state.json and
the run reports; it computes nothing and estimates nothing."""
from __future__ import annotations

import html
import json
import re
from datetime import datetime
from pathlib import Path

from . import run as R
from .paths import ROOT

E = html.escape
_TS = re.compile(r"(\d{8}T\d{6})")

GATES = [
    ("ops_all_applied", "Every operation applied"),
    ("setup_not_worse", "Setup not worse (slow corner)"),
    ("something_improves", "Something improves"),
    ("hold_not_worse", "Hold not worse (fast corner)"),
    ("no_new_design_rule_violations", "No new max-slew / max-capacitance violation"),
    ("function_preserved", "Logic function preserved"),
]
CLASS = {
    "constraint_bug": "Constraint bug", "constraint_bug_protected": "Constraint bug on a protected line",
    "unjustified_exception": "Exception not justified", "real_violation": "Real violation", "design_rule": "Design rules",
}
DISP = {
    "proposed_sdc": "fix proposed, awaiting approval", "reported_protected": "reported, line left untouched",
    "reported": "reported", "eco_fixed": "fixed by ECO", "eco_partial": "partly fixed by ECO",
    "needs_rtl_change": "needs an RTL change",
    "eco_rejected": "not fixed: every ECO tried was rejected", "eco_not_attempted": "not fixed: no ECO tried",
}


def _ts(s: str | None):
    m = _TS.search(s or "")
    return datetime.strptime(m.group(1), "%Y%m%dT%H%M%S") if m else None


def _head(report_path: str):
    p = ROOT / report_path
    return R.headline(json.loads(p.read_text())) if p.exists() else None


def _pins(h):
    d = h["drv_violating_pins"]
    return d["max_slew"] + d["max_capacitance"]


def _gpins(h):
    """Pins violating in the guard-band view (what the design-rule gate enforces); None for a run without it."""
    d = (h or {}).get("drv_guard_violating_pins")
    return d["max_slew"] + d["max_capacitance"] if d else None


def _metrics(h):
    return (f"<span class='kv'><i>setup</i> {h['setup']['failing_endpoints']} failing, WNS {h['setup']['wns_ns']} ns</span>"
            f"<span class='kv'><i>hold</i> {h['hold']['failing_endpoints']} failing, WNS {h['hold']['wns_ns']} ns</span>"
            f"<span class='kv'><i>design rules</i> {_pins(h):,} pins"
            + (f" (plain estimate), {_gpins(h):,} with guard band" if _gpins(h) is not None else "") + "</span>")


def _pair(v, unit=""):
    return f"{v[0]:,} → {v[1]:,}{unit}" if isinstance(v, list) and len(v) == 2 else ""


def _gate_detail(key, g):
    out = []
    if key == "ops_all_applied" and g.get("failed"):
        out.append(f"{len(g['failed'])} failed")
    if key == "setup_not_worse":
        out.append(f"failing endpoints {_pair(g.get('failing_endpoints'))}")
        out.append(f"WNS {_pair(g.get('wns_ns'), ' ns')}")
        if g.get("new_failing_endpoints"):
            out.append("newly failing: " + ", ".join(g["new_failing_endpoints"][:3]))
        if g.get("worst_slip_of_a_failing_endpoint_ns"):
            out.append(f"worst slip {g['worst_slip_of_a_failing_endpoint_ns'] * 1000:.1f} ps, tolerance {g.get('tolerance_ns', 0) * 1000:.0f} ps")
    if key == "hold_not_worse":
        out.append(f"failing endpoints {_pair(g.get('failing_endpoints'))}")
        out.append(f"WNS {_pair(g.get('wns_ns'), ' ns')}")
        if g.get("new_violating_endpoints"):
            out.append("newly failing: " + ", ".join(g["new_violating_endpoints"][:3]))
        rm = g.get("routing_margin") or {}
        if rm:
            out.append(f"below the routing margin of {rm['required_slack_ns'] * 1000:.0f} ps {_pair(rm.get('endpoints_below_margin'))}")
            if rm.get("newly_below_margin"):
                out.append("lost the margin: " + ", ".join(rm["newly_below_margin"][:3]))
    if key == "no_new_design_rule_violations":
        gb = g.get("guard_band") or {}
        out.append(f"violating pins {_pair(g.get('violating_pins'))}" + (f" (plain estimate), {_pair(gb.get('violating_pins'))} with guard band" if gb else ""))
        if g.get("newly_violating_nets"):
            out.append("clean nets now violating: " + ", ".join(str(n) for n in g["newly_violating_nets"][:4]))
    return E("; ".join(o for o in out if o))


def _eco(e):
    ok = e.get("accepted")
    gates = e.get("gates") or {}
    rows = []
    for key, name in GATES:
        g = gates.get(key)
        if g is None:
            continue
        mark = "<span class='pill ok'>pass</span>" if g.get("pass") else "<span class='pill bad'>fail</span>"
        rows.append(f"<tr><td>{E(name)}</td><td>{mark}</td><td>{_gate_detail(key, g)}</td></tr>")
    under = e.get("gate_measured_under") or {}
    trim = e.get("auto_trim") or {}
    notes = []
    if under.get("pending_proposals_included"):
        notes.append("Gates measured with pending proposals " + ", ".join(under["pending_proposals_included"])
                     + " applied for analysis, so a proven constraint bug cannot block a real fix.")
    if trim.get("dropped_count"):
        notes.append(f"Auto-trim left out {trim['dropped_count']} operation(s) in {trim.get('retries', 0)} retry(ies): "
                     "they were linked to a failed gate (or were the untried half of a patch nothing could be linked to); "
                     "the kept operations passed every gate.")
    tol = (gates.get("setup_not_worse") or {}).get("tolerance_used_ns")
    if tol:
        notes.append(f"Used {tol * 1000:.1f} ps of the 30 ps setup tolerance budget.")
    verdict = ("<span class='pill ok'>accepted</span>" if ok
               else "<span class='pill bad'>rejected, discarded, workspace unchanged</span>")
    ids = " · ".join(E(x) for x in (under.get("pre_run_id"), under.get("post_run_id")) if x)
    return ("eco ok" if ok else "eco bad", f"ECO {E(e['id'])}", verdict,
            f"<p>{E(e.get('reason', ''))}</p><p class='meta'>{e.get('operations', 0)} operation(s)</p>"
            f"<div class='scroll'><table><thead><tr><th>Gate</th><th>Result</th><th>Measured, before → after</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>"
            + "".join(f"<p class='meta'>{E(n)}</p>" for n in notes) + f"<p class='run'>runs: {ids}</p>")


def _proof(p):
    res = {}
    f = ROOT / p["result"]
    if f.exists():
        res = json.loads(f.read_text())
    good = p["verdict"] in ("PROVEN", "CONFIRMED")
    pill = f"<span class='pill {'ok' if good else 'bad'}'>{E(p['verdict'])}</span>"
    body = []
    if res.get("claim"):
        body.append(f"<p>Claim: {E(str(res['claim']))}</p>")
    if res.get("setup_cycles"):
        body.append(f"<p class='meta'>Cycles tested: {res['setup_cycles']}</p>")
    if res.get("method"):
        body.append(f"<p class='meta'>Method: {E(str(res['method']))}</p>")
    if isinstance(res.get("checks"), dict):
        body.append("<p class='meta'>Checks: " + E(", ".join(f"{k} = {v}" for k, v in res["checks"].items())) + "</p>")
    if res.get("port"):
        body.append(f"<p>Port <span class='m'>{E(res['port'])}</span>, synchronizer chain <span class='m'>{E(' → '.join(res.get('chain') or []))}</span> on clock <span class='m'>{E(str(res.get('clock')))}</span></p>")
    for k in ("facts", "reasons"):
        if res.get(k):
            body.append("<p class='meta'>" + E("; ".join(str(x) for x in res[k])) + "</p>")
    for ep in res.get("endpoints") or []:
        body.append(f"<p><span class='m'>{E(str(ep.get('launch_flop')))}</span> ({E(str(ep.get('launch_clock')))}) → <span class='m'>{E(str(ep.get('stage1')))}</span> → "
                    f"<span class='m'>{E(str(ep.get('stage2')))}</span> ({E(str(ep.get('capture_clock')))}): {E(str(ep.get('verdict')))}</p>")
    if res.get("netlist_sha256"):
        body.append(f"<p class='run'>netlist sha256 {E(res['netlist_sha256'][:16])}…</p>")
    log = (res.get("artifacts") or {}).get("log")
    body.append(f"<p class='run'>record: {E(p['result'])}{' · log: ' + E(log) if log else ''}</p>")
    kind = p["kind"].replace("_", " ")
    return "proof", f"Proof {E(p['id'])}: {E(kind)}", pill, "".join(body)


def _proposal(p):
    wi = p.get("what_if") or {}
    h = wi.get("headline")
    body = [f"<pre>{E(chr(10).join(p.get('lines', [])))}</pre>", f"<p>{E(p.get('reason', ''))}</p>",
            f"<p class='meta'>Backed by proof {E(str(p.get('proof')))}. Not applied: a person has to approve it.</p>"]
    if h:
        body.append(f"<p class='meta'>Timing if this alone were approved:</p><p class='kvs'>{_metrics(h)}</p><p class='run'>run: {E(wi.get('run_id', ''))}</p>")
    return "prop", f"Proposal {E(p['id'])}", "<span class='pill warn'>awaiting approval</span>", "".join(body)


def _finding(f):
    ev = f.get("evidence") or {}
    cites = " · ".join(E(", ".join(v)) for k, v in ev.items() if v and k != "runs")
    runs = ", ".join(ev.get("runs") or [])
    names, opened, v = dict(GATES), "", f.get("violation")
    if v:   # a real violation recorded as not fixed: what the ledger checked, not what the agent wrote
        opened = (f"<p><span class='pill bad'>still open</span> {len(v['endpoints'])} {E(v['check'])} endpoint(s) failing in run {E(v['run'])}, "
                  f"worst slack {v['worst_slack_ns']:.4f} ns"
                  + (f"; {v['still_failing']} still failing in run {E(v['current_run'])} when recorded" if "current_run" in v else "") + ".</p>")
        if v.get("repair_trials"):
            rt = v["repair_trials"]
            opened += (f"<p class='meta'>Repair trial {E(', '.join(rt['ids']))}: OpenROAD's timing repair leaves them failing, worst slack "
                       f"{rt['worst_slack_after_ns']:.4f} ns.</p>")
        opened += "".join(f"<p class='meta'>ECO {E(r['id'])} rejected by: {E(', '.join(names.get(g, g) for g in r['failed_gates']))} "
                          f"({r['ops_on_these_paths']} operation(s) on these paths, run {E(r['gate_run_id'])})</p>" for r in f.get("rejected_eco", []))
        if f.get("no_eco_reason"):
            opened += f"<p class='meta'>No ECO tried: {E(f['no_eco_reason'])}</p>"
    return ("find", f"Finding {E(f['id'])}: {E(f.get('title', ''))}",
            f"<span class='pill'>{E(CLASS.get(f['class'], f['class']))}</span> <span class='meta'>{E(DISP.get(f['disposition'], f['disposition']))}</span>",
            f"<p class='meta'>{E(f.get('subject', ''))}</p><p>{E(f.get('explanation', ''))}</p>" + opened
            + (f"<p class='meta'>Amended {E(f['amended'])} (revision {f.get('revision')}; changed: {E(', '.join(f.get('amended_fields', [])))}): "
               f"{E(f.get('amend_reason', ''))}. Shown as amended; earlier versions are kept in the ledger.</p>" if f.get("amended") else "")
            + (f"<p class='run'>evidence: {cites}</p>" if cites else "") + (f"<p class='run'>runs: {E(runs)}</p>" if runs else ""))


def _chart(st, first):
    """Design-rule pins after each ECO attempt; rejected attempts are drawn at the count they
    would have reached and marked, because the workspace stays where it was."""
    drv = [(e, (e.get("gates") or {}).get("no_new_design_rule_violations") or {}) for e in st.get("eco", [])]
    # Guard-band counts (what the gate enforces) when the start and every attempt carry them; otherwise the plain estimate, as before.
    guard = _gpins(first) is not None and all((g.get("guard_band") or {}).get("violating_pins") for _, g in drv)
    start = _gpins(first) if guard else _pins(first)
    pts, cur = [("start", start, True)], start
    for e, g in drv:
        vp = g["guard_band"]["violating_pins"] if guard else g.get("violating_pins")
        if not vp:
            continue
        if e.get("accepted"):
            cur = vp[1]
        pts.append((e["id"], vp[1] if e.get("accepted") else cur, bool(e.get("accepted"))))
    if len(pts) < 2:
        return ""
    w, h, l, b, t = 640, 190, 56, 30, 14
    top = max(p[1] for p in pts) or 1
    x = lambda i: l + i * (w - l - 16) / (len(pts) - 1)
    y = lambda v: t + (h - t - b) * (1 - v / top)
    line = " ".join(f"{x(i):.1f},{y(p[1]):.1f}" for i, p in enumerate(pts))
    marks = []
    for i, (lab, v, ok) in enumerate(pts):
        cls = "dot" if ok else "dot rej"
        marks.append(f"<circle class='{cls}' cx='{x(i):.1f}' cy='{y(v):.1f}' r='4'><title>{E(lab)}: {v:,} pins{'' if ok else ' (rejected, unchanged)'}</title></circle>"
                     f"<text class='ax' x='{x(i):.1f}' y='{h - 10}' text-anchor='middle'>{E(lab)}</text>")
    grid = "".join(f"<line class='grid' x1='{l}' x2='{w - 16}' y1='{y(v):.1f}' y2='{y(v):.1f}'/>"
                   f"<text class='ax' x='{l - 8}' y='{y(v) + 4:.1f}' text-anchor='end'>{v:,}</text>" for v in (0, top // 2, top))
    return (f"<figure><svg viewBox='0 0 {w} {h}' role='img' aria-label='Violating design-rule pins after each ECO attempt'>{grid}"
            f"<polyline class='ln' points='{line}'/>{''.join(marks)}</svg>"
            f"<figcaption>Violating design-rule pins after each ECO attempt ({'guard band: global-route parasitics with wire capacitance scaled up, the view the gate enforces' if guard else 'global-route parasitics'}). Hollow points are rejected attempts: the design stays where it was. End: {pts[-1][1]:,}.</figcaption></figure>")


def build(ws: str, st: dict) -> dict:
    runs = st.get("runs", [])
    first = _head(runs[0]["report"]) if runs else None
    # the workspace is at the last ACCEPTED patch; a rejected one leaves it where it was
    by_id = {r["run_id"]: r for r in runs}
    acc_eco = [e for e in st.get("eco", []) if e.get("accepted") and e.get("post_run_id") in by_id]
    last_run = by_id[acc_eco[-1]["post_run_id"]] if acc_eco else (runs[0] if runs else None)
    last = _head(last_run["report"]) if last_run else None

    ev = []
    if first:
        ev.append((_ts(runs[0]["run_id"]), "meas", "Measure the design as given", "", f"<p class='kvs'>{_metrics(first)}</p><p class='run'>run: {E(runs[0]['run_id'])}</p>"))
    for r in runs:
        if r["label"].startswith("whatif") and not re.match(r"whatif-P\d+", r["label"]):
            h = _head(r["report"])
            if h:
                ev.append((_ts(r["run_id"]), "meas", "What-if analysis (nothing applied)", "", f"<p class='kvs'>{_metrics(h)}</p><p class='run'>run: {E(r['run_id'])}</p>"))
    for p in st.get("proofs", []):
        f = ROOT / p["result"]
        ev.append((datetime.fromtimestamp(f.stat().st_mtime) if f.exists() else None, *_proof(p)))
    for p in st.get("proposals", []):
        when = datetime.fromisoformat(p["created"]) if p.get("created") else None
        ev.append((when, *_proposal(p)))
    for e in st.get("eco", []):
        ev.append((_ts((e.get("gate_measured_under") or {}).get("post_run_id") or e.get("post_run_id")), *_eco(e)))
    for f in st.get("findings", []):
        ev.append((datetime.fromisoformat(f["time"]) if f.get("time") else None, *_finding(f)))
    ev.sort(key=lambda x: x[0] or datetime.max)

    steps = "".join(
        f"<li class='step {kind}'><div class='when'>{when.strftime('%H:%M:%S') if when else ''}</div>"
        f"<div class='card'><div class='hd'><h3>{title}</h3><div>{verdict}</div></div>{body}</div></li>"
        for when, kind, title, verdict, body in ev)
    eco = st.get("eco", [])
    acc = sum(1 for e in eco if e.get("accepted"))

    def tile(name, a, b):
        return f"<div class='tile'><span>{name}</span><b>{a:,} → {b:,}</b></div>"
    tiles = ""
    if first and last:
        tiles = (tile("Setup endpoints failing", first["setup"]["failing_endpoints"], last["setup"]["failing_endpoints"])
                 + tile("Hold endpoints failing", first["hold"]["failing_endpoints"], last["hold"]["failing_endpoints"])
                 + (tile("Design-rule pins violating (guard band, enforced)", _gpins(first), _gpins(last)) if None not in (_gpins(first), _gpins(last)) else "")
                 + tile("Design-rule pins violating" + (" (plain estimate)" if None not in (_gpins(first), _gpins(last)) else ""), _pins(first), _pins(last))
                 + f"<div class='tile'><span>ECO attempts accepted</span><b>{acc} of {len(eco)}</b></div>")
    verdicts = "".join(
        f"<tr><td class='m'>{E(f['id'])}</td><td>{E(CLASS.get(f['class'], f['class']))}</td><td>{E(DISP.get(f['disposition'], f['disposition']))}</td><td>{E(f.get('title', ''))}</td></tr>"
        for f in st.get("findings", []))
    pend = [p for p in st.get("proposals", []) if p.get("status") == "pending_human_approval"]
    note = (f"{len(pend)} constraint proposal(s) wait for a person's approval. Paths they cover stay failing under the constraints in force until then."
            if pend else "No constraint change is proposed.")
    page = (_PAGE.replace("{{WS}}", E(ws)).replace("{{SCN}}", E(st.get("scenario", ""))).replace("{{TOP}}", E(st.get("top", "")))
            .replace("{{SDC}}", E(st.get("sdc", ""))).replace("{{CREATED}}", E(st.get("created", "")))
            .replace("{{TILES}}", tiles).replace("{{VERDICTS}}", verdicts).replace("{{NOTE}}", E(note))
            .replace("{{CHART}}", _chart(st, first) if first else "").replace("{{STEPS}}", steps)
            .replace("{{LAST}}", E(last_run["run_id"]) if last_run else ""))
    out = ROOT / st["workspace"] / "trace.html"
    out.write_text(page)
    return {"trace": str(out.relative_to(ROOT)), "steps": len(ev), "eco_attempts": len(eco), "eco_accepted": acc,
            "proofs": len(st.get("proofs", [])), "proposals": len(st.get("proposals", [])), "findings": len(st.get("findings", []))}


_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Triage trace {{WS}}</title>
<style>
/* Layout: summary first, then one vertical timeline; time in a narrow left rail, one card per step. */
:root{--bg:#f6f7f8;--panel:#fff;--ink:#18212b;--muted:#5b6876;--line:#d9dee4;--accent:#0b6e75;
 --ok:#1f7a44;--warn:#9a5b00;--bad:#b3261e;--okbg:#e3f3e9;--warnbg:#fbeed6;--badbg:#fbe4e2;--chip:#e8ecf0;
 --body:system-ui,-apple-system,"Segoe UI",Roboto,sans-serif;--mono:ui-monospace,"SF Mono",Menlo,Consolas,monospace}
@media (prefers-color-scheme: dark){:root:not([data-theme="light"]){--bg:#11161b;--panel:#182028;--ink:#e6ebf0;--muted:#9aa7b4;--line:#2c3743;--accent:#58c4cb;
 --ok:#6fcf97;--warn:#f0b65a;--bad:#f28b82;--okbg:#173325;--warnbg:#3a2c10;--badbg:#3d1c1a;--chip:#26313c;color-scheme:dark}}
:root[data-theme="dark"]{--bg:#11161b;--panel:#182028;--ink:#e6ebf0;--muted:#9aa7b4;--line:#2c3743;--accent:#58c4cb;
 --ok:#6fcf97;--warn:#f0b65a;--bad:#f28b82;--okbg:#173325;--warnbg:#3a2c10;--badbg:#3d1c1a;--chip:#26313c;color-scheme:dark}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 var(--body)}
main{max-width:980px;margin:0 auto;padding:32px 20px 64px;display:flex;flex-direction:column;gap:30px}
header,section{display:flex;flex-direction:column;gap:12px}
h1{font-size:1.6rem;line-height:1.2;margin:0;text-wrap:balance}h2{font-size:1.1rem;margin:0;padding-top:12px;border-top:2px solid var(--ink)}
h3{font-size:.98rem;margin:0}p{margin:0}.meta{color:var(--muted);font-size:.86rem}
.m,.run,pre,code{font-family:var(--mono)}.run{font-size:.74rem;color:var(--muted);overflow-wrap:anywhere}
pre{margin:0;padding:10px 12px;background:var(--bg);border:1px solid var(--line);font-size:.8rem;overflow-x:auto;white-space:pre-wrap;overflow-wrap:anywhere}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:10px}
.tile{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--accent);padding:12px 14px;display:flex;flex-direction:column;gap:2px}
.tile span{color:var(--muted);font-size:.84rem}.tile b{font-size:1.35rem;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto;border:1px solid var(--line);background:var(--panel)}
table{border-collapse:collapse;width:100%;font-size:.85rem;font-variant-numeric:tabular-nums}
th,td{padding:6px 10px;text-align:left;vertical-align:top;border-bottom:1px solid var(--line)}thead th{color:var(--muted);font-weight:600;font-size:.78rem}
tbody tr:last-child td{border-bottom:0}
.pill{display:inline-block;padding:1px 8px;border-radius:10px;font-size:.78rem;font-weight:600;background:var(--chip);white-space:nowrap}
.pill.ok{background:var(--okbg);color:var(--ok)}.pill.warn{background:var(--warnbg);color:var(--warn)}.pill.bad{background:var(--badbg);color:var(--bad)}
ol.tl{list-style:none;margin:0;padding:0;display:flex;flex-direction:column;gap:12px}
.step{display:grid;grid-template-columns:70px 1fr;gap:12px}
.when{font-family:var(--mono);font-size:.76rem;color:var(--muted);padding-top:12px;text-align:right}
.card{background:var(--panel);border:1px solid var(--line);border-left:4px solid var(--muted);padding:12px 14px;display:flex;flex-direction:column;gap:8px;min-width:0}
.step.proof .card{border-left-color:var(--accent)}.step.prop .card{border-left-color:var(--warn)}
.step.eco.ok .card{border-left-color:var(--ok)}.step.eco.bad .card{border-left-color:var(--bad)}.step.find .card{border-left-color:var(--ink)}
.hd{display:flex;flex-wrap:wrap;gap:8px 12px;justify-content:space-between;align-items:baseline}
.kvs{display:flex;flex-wrap:wrap;gap:6px 18px;font-size:.86rem;font-variant-numeric:tabular-nums}.kv i{font-style:normal;color:var(--muted)}
figure{margin:0;background:var(--panel);border:1px solid var(--line);padding:12px}svg{width:100%;height:auto;display:block}
figcaption{color:var(--muted);font-size:.82rem;padding-top:6px}
.ln{fill:none;stroke:var(--accent);stroke-width:2}.dot{fill:var(--accent)}.dot.rej{fill:var(--panel);stroke:var(--bad);stroke-width:2}
.grid{stroke:var(--line);stroke-width:1}.ax{fill:var(--muted);font:11px var(--mono)}
@media (max-width:520px){.step{grid-template-columns:1fr}.when{text-align:left;padding-top:0}}
</style></head><body><main>
<header>
 <p class="meta">Triage trace · workspace <span class="m">{{WS}}</span> · started {{CREATED}}</p>
 <h1>What the loop did on <span class="m">{{SCN}}</span>, and why each step was allowed</h1>
 <p class="meta">Top <span class="m">{{TOP}}</span> · constraints in force <span class="m">{{SDC}}</span> (never edited by the loop) · every number is from an OpenSTA run, cited by run id</p>
</header>
<section><div class="tiles">{{TILES}}</div><p class="meta">Start → end, under the constraints in force. End state is run <span class="m">{{LAST}}</span>. {{NOTE}}</p></section>
<section><h2>Verdicts</h2><div class="scroll"><table><thead><tr><th>Id</th><th>Class</th><th>Outcome</th><th>What</th></tr></thead><tbody>{{VERDICTS}}</tbody></table></div></section>
<section><h2>Convergence</h2>{{CHART}}</section>
<section><h2>Steps, in order</h2><ol class="tl">{{STEPS}}</ol></section>
</main></body></html>
"""
