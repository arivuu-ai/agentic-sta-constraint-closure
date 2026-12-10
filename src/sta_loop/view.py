"""Gate views: the constraint sets the ECO acceptance gates are measured under.

Base view: the constraints in force plus pending proof-backed proposals (see eco._gate_view).
Recorded findings add to it. Both additions are derived from a `whatif` run the finding cites (a file this
tool wrote under <ws>/whatif/, compared with the scenario's constraints), never from free text:

- `unjustified_exception`: the exception lines its what-if runs removed or replaced are dropped in a second
  view, and setup/hold are gated there as well. A path hidden by a suspect exception cannot be made worse.
  This only adds checks.
- `constraint_bug_protected` citing a what-if that changes nothing but the value on one protected line: the
  endpoints that fail in the base view and pass with that value are attributed to the line and SET ASIDE
  from the base setup comparison. They are still gated: in the second view (which carries the replaced value)
  by the normal rule, and in the base view their largest slip is drawn from a fixed budget per workspace.
  Every other endpoint is compared in the base view exactly as without a set-aside.

Nothing here changes the constraints in force; an ECO accepted with a set-aside is conditional on a human
confirming the finding, and the ECO record and the report say so.
"""
import difflib
import hashlib
import json
import re

from . import run as R, sdc as S, ws as W
from .paths import ROOT, SETUP_CORNER, rel

EPS = 1e-4
# Protected commands whose error is a wrong number. Commands that remove paths from analysis (clock groups,
# case analysis, disable timing) can never set endpoints aside. `set` covers a period defined as a variable.
VALUE_CMDS = {"create_clock", "set_clock_uncertainty", "set_clock_latency", "set_clock_transition", "set_input_delay",
              "set_output_delay", "set_input_transition", "set_load", "set"}
_VALUE = re.compile(r"\[expr\s*\{[^{}]*\}\]|\$\w+|(?<![\w.$\[{*-])-?\d+(?:\.\d+)?(?![\w.\]*])")
# Under the base view a set-aside endpoint may slip; the largest slip of each accepted patch is drawn from this budget per workspace,
# so no set-aside endpoint can end up more than this much worse under the constraints in force.
SET_ASIDE_BUDGET_NS = 0.5
ASIDE_RULE = ("setup endpoints that fail in the base view and pass with the finding's value are set aside from the base comparison; "
              "they must still satisfy the normal rule in the view with that value, and their largest slip in the base view is drawn "
              f"from a budget of {SET_ASIDE_BUDGET_NS} ns per workspace. Hold is never set aside. "
              "Conditional on a human confirming the finding; constraints in force are unchanged.")


def _shape(text: str) -> str:
    """A constraint line with its numeric values masked: equal shapes differ only in values."""
    return re.sub(r"\s+", " ", _VALUE.sub("#", text)).strip()


def _change(st: dict, run_id: str) -> dict | None:
    """What a `whatif` run of this workspace changed relative to the scenario's constraints (None: not such a run)."""
    r = next((r for r in st["runs"] if r["run_id"] == run_id), None)
    if r is None or not r.get("label", "").startswith("whatif-"):
        return None
    try:
        used = json.loads((ROOT / r["report"]).read_text())["sdc"]
    except (OSError, ValueError, KeyError):
        return None
    f = ROOT / used["path"]
    if f.parent != ROOT / st["workspace"] / "whatif" or not f.exists() or R.sha256(f) != used["sha256"]:
        return None
    a, b = S.entries((ROOT / st["sdc_original"]).read_text()), S.entries(f.read_text())
    ch = {"replaced": [], "dropped": [], "added": []}
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, [e["text"] for e in a], [e["text"] for e in b], autojunk=False).get_opcodes():
        if op == "equal":
            continue
        if op == "replace" and i2 - i1 == j2 - j1 and all(x["command"] == y["command"] for x, y in zip(a[i1:i2], b[j1:j2])):
            ch["replaced"] += [(x, y["text"]) for x, y in zip(a[i1:i2], b[j1:j2])]
        else:
            ch["dropped"] += a[i1:i2]
            ch["added"] += [y["text"] for y in b[j1:j2]]
    return ch


def plan(st: dict) -> dict:
    """Lines of the constraints in force that recorded findings flag, with the what-if runs they rest on."""
    cur = {e["text"]: e for e in S.entries((ROOT / st["sdc"]).read_text())}
    cand, hidden, ignored = {}, {}, []
    for f in st["findings"]:
        if f["class"] not in ("constraint_bug_protected", "unjustified_exception"):
            continue
        used, why = False, "cites no `whatif` run of this workspace"
        for rid in f["evidence"]["runs"]:
            ch = _change(st, rid)
            if ch is None:
                continue
            if f["class"] == "unjustified_exception":
                why = "its what-if runs remove or replace no timing exception that is in force"
                for e in [x for x, _ in ch["replaced"]] + ch["dropped"]:
                    if e["kind"] == "exception" and e["text"] in cur:
                        h = hidden.setdefault(e["text"], {"line": cur[e["text"]]["line"], "text": e["text"], "findings": [], "what_if_runs": []})
                        h["findings"] += [f["id"]] if f["id"] not in h["findings"] else []
                        h["what_if_runs"].append(rid)
                        used = True
                continue
            if len(ch["replaced"]) != 1 or ch["dropped"] or ch["added"]:
                why = "a set-aside needs a what-if run that only replaces one line (`whatif --replace-line`, nothing dropped or added)"
                continue
            e, now = ch["replaced"][0]
            if e["command"] not in VALUE_CMDS or e["kind"] == "exception" or e["text"] not in cur:
                why = f"{e['command']} cannot set endpoints aside (only a wrong value on a clock, uncertainty, latency, I/O delay, transition or load line can)"
            elif _shape(e["text"]) != _shape(now):
                why = "the replacement changes more than the value on the line (options, clocks and objects must stay the same)"
            else:
                cand.setdefault(e["text"], []).append({"line": cur[e["text"]]["line"], "was": e["text"], "now": now, "finding": f["id"], "what_if_run": rid})
                used = True
        if not used:
            ignored.append({"finding": f["id"], "reason": why})
    aside = []
    for text, c in cand.items():
        if len({x["now"] for x in c}) > 1:
            ignored += [{"finding": i, "reason": f"line {c[0]['line']} is replaced by different values in the cited what-if runs; cite one value"}
                        for i in sorted({x["finding"] for x in c})]
        else:
            aside.append(c[0] | {"finding": sorted({x["finding"] for x in c}), "what_if_run": [x["what_if_run"] for x in c]})
    return {"set_aside_lines": sorted(aside, key=lambda x: x["line"]), "suspect_exception_lines": sorted(hidden.values(), key=lambda x: x["line"]),
            "findings_not_used": ignored}


def _write(ws, st: dict, name: str, repl: dict, drop: set):
    """In-force constraints with `repl` lines replaced and `drop` lines removed, then pending proposals (as the base view)."""
    text = (ROOT / st["sdc"]).read_text()
    lines, gone = text.splitlines(), set()
    for e in S.entries(text):
        if e["text"] in repl or e["text"] in drop:
            gone |= set(range(e["line"] + (e["text"] in repl), e["last_line"] + 1))
            if e["text"] in repl:
                lines[e["line"] - 1] = repl[e["text"]]
    out = "\n".join(ln for i, ln in enumerate(lines, 1) if i not in gone) + "\n# gate view only: analysis, nothing applied\n"
    for p in st["proposals"]:
        if p["status"] == "pending_human_approval":
            out += "\n".join(ln for ln in p["lines"] if ln not in out) + "\n"
    d = W.path(ws) / "gate_views"
    d.mkdir(exist_ok=True)
    f = d / f"{name}_{hashlib.sha256(out.encode()).hexdigest()[:8]}.sdc"
    f.write_text(out)
    return f


def _pre(ws, st: dict, files: dict, sdc, label: str) -> dict:
    """STA of the unpatched design under a view; reused while neither the design nor the view changes."""
    key = f"{R.sha256(ROOT / files['netlist'])[:16]}:{files['spef']}:{R.sha256(sdc)[:16]}"
    cache = st.setdefault("gate_view_runs", {})
    if key not in cache:
        cache[key] = W.sta(ws, st, files, sdc, label)["run_id"]
    return W.report_of(st, cache[key])


def _fail(rep: dict, c: str = SETUP_CORNER, k: str = "setup") -> dict:
    return {p["endpoint"]: p["slack_ns"] for p in rep["corners"][c]["violators"][k]}


def prepare(ws, st: dict, files: dict, pre0: dict, eid: str) -> dict:
    """Views for one ECO: write their constraints, time the unpatched design, attribute endpoints. `pre0` is the base-view run."""
    x = plan(st)
    repl = {a["was"]: a["now"] for a in x["set_aside_lines"]}
    drop = {h["text"] for h in x["suspect_exception_lines"]}
    x["active"], x["aside"] = bool(repl or drop), set()
    if not x["active"]:
        return x
    if repl:
        f = _write(ws, st, "set_aside", repl, set())
        pre_a = _pre(ws, st, files, f, f"eco-{eid}-pre-setaside")
        x["aside"] = set(_fail(pre0)) - set(_fail(pre_a))
        x["attribution"] = {"sdc": rel(f), "base_run_id": pre0["run_id"], "what_if_run_id": pre_a["run_id"]}
    f = _write(ws, st, "flagged", repl, drop) if drop else f
    x["pre"] = _pre(ws, st, files, f, f"eco-{eid}-pre-flagged") if drop else pre_a
    x["sdc"] = f
    return x


def _without(rep: dict, aside: set) -> dict:
    """The report with set-aside setup endpoints removed; worst and total slack are those of the endpoints that remain."""
    cr = dict(rep["corners"][SETUP_CORNER])
    v = [p for p in cr["violators"]["setup"] if p["endpoint"] not in aside]
    cr["violators"] = cr["violators"] | {"setup": v}
    cr["setup"] = cr["setup"] | {"wns_ns": round(min([p["slack_ns"] for p in v] + [0.0]), 4), "tns_ns": round(sum(p["slack_ns"] for p in v), 4), "failing_endpoints": len(v)}
    return dict(rep, corners=rep["corners"] | {SETUP_CORNER: cr})


def _slips(a: dict, b: dict) -> list:
    """Endpoints failing before and after that got worse, largest slip first."""
    return sorted(((round(a[e] - b[e], 6), e) for e in b if e in a and a[e] - b[e] > EPS), reverse=True)


def _group(pre: dict, post: dict, aside: set, left: float) -> dict:
    """Set-aside endpoints under the base view: measured, and their largest slip is drawn from the workspace budget."""
    a, b = ({e: s for e, s in _fail(r).items() if e in aside} for r in (pre, post))
    worse = _slips(a, b)
    slip = worse[0][0] if worse else 0.0
    return {"pass": slip <= left + EPS, "endpoints": len(aside), "still_failing_in_base_view": [len(a), len(b)],
            "worst_slack_ns": [min(d.values(), default=0.0) for d in (a, b)], "total_negative_slack_ns": [round(sum(d.values()), 4) for d in (a, b)],
            "endpoints_that_got_worse": len(worse), "largest_slips_ns": [{"endpoint": e, "slip_ns": s} for s, e in worse[:5]],
            "largest_slip_ns": slip, "slip_budget_left_ns": round(left, 6), "slip_budget_ns": SET_ASIDE_BUDGET_NS}


def judge(run_gate, g: dict, x: dict | None, ws, st: dict, ph: dict, pre0: dict, post0: dict, label: str) -> dict:
    """Combine the base verdict `g` with the views. `run_gate(pre, post)` is the ordinary gate for this patch."""
    if not x or not x["active"]:
        return g
    post1 = W.sta(ws, st, ph, x["sdc"], f"{label}-flagged")
    x["post_run_id"], aside = post1["run_id"], x["aside"]
    if aside:
        g = run_gate(_without(pre0, aside), _without(post0, aside))
    g1, gs = run_gate(x["pre"], post1)["gates"], g["gates"]["setup_not_worse"]
    for k in ("setup_not_worse", "hold_not_worse"):
        g["gates"][k]["in_flagged_view"] = {n: v for n, v in g1[k].items() if n not in ("note", "tolerance_ns", "tolerance_used_ns")}
        g["gates"][k]["pass"] = g["gates"][k]["pass"] and g1[k]["pass"]
    gs["in_flagged_view"]["largest_slips_ns"] = [{"endpoint": e, "slip_ns": s} for s, e in _slips(_fail(x["pre"]), _fail(post1))[:5]]
    used = max(gs["tolerance_used_ns"], g1["setup_not_worse"]["tolerance_used_ns"])
    if aside:
        gs["set_aside"] = _group(pre0, post0, aside, max(0.0, SET_ASIDE_BUDGET_NS - st.get("set_aside_slip_used_ns", 0.0)))
        gs["note_set_aside"] = "the numbers of this gate exclude the set-aside endpoints; `set_aside` and `in_flagged_view` show how those were checked"
        gs["pass"] = gs["pass"] and gs["set_aside"]["pass"]
    gs["tolerance_used_ns"] = used if gs["pass"] else 0.0
    g["gates"]["something_improves"]["pass"] = g["gates"]["something_improves"]["pass"] or g1["something_improves"]["pass"]
    g["accepted"] = all(v["pass"] for v in g["gates"].values())
    return g


def accepted(st: dict, g: dict):
    """Book the set-aside slip of an accepted patch against the workspace budget."""
    sa = g["gates"]["setup_not_worse"].get("set_aside")
    if sa:
        st["set_aside_slip_used_ns"] = round(st.get("set_aside_slip_used_ns", 0.0) + sa["largest_slip_ns"], 6)


def record(ws, x: dict, eid: str) -> dict:
    """What the ECO record says about the views it was gated under."""
    out = {k: x[k] for k in ("set_aside_lines", "suspect_exception_lines", "findings_not_used")}
    if not x["active"]:
        return out
    out |= {"flagged_view": {"sdc": rel(x["sdc"]), "pre_run_id": x["pre"]["run_id"], "post_run_id": x.get("post_run_id"),
                             "is": "the base view with the set-aside values in place and the suspect exception lines removed; setup and hold are gated here as well"}}
    if x["set_aside_lines"]:
        f = W.path(ws) / "eco" / eid / "set_aside_endpoints.json"
        f.write_text(json.dumps(sorted(x["aside"]), indent=1))
        out["set_aside"] = x["attribution"] | {"conditional_on_findings": sorted({i for a in x["set_aside_lines"] for i in a["finding"]}),
                                               "setup_endpoints": len(x["aside"]), "endpoint_list": rel(f), "rule": ASIDE_RULE}
    return out


def conditions(st: dict) -> list[dict]:
    """Accepted ECOs that rest on a set-aside, for the report."""
    return [{"eco": e["id"], "findings": e["gate_views"]["set_aside"]["conditional_on_findings"],
             "lines": [{k: a[k] for k in ("line", "was", "now")} for a in e["gate_views"]["set_aside_lines"]],
             "setup_endpoints_set_aside": e["gate_views"]["set_aside"]["setup_endpoints"]}
            for e in st["eco"] if e["accepted"] and e.get("gate_views", {}).get("set_aside", {}).get("setup_endpoints")]
