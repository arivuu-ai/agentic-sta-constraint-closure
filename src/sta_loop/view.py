"""Gate views: the constraint sets the ECO acceptance gates are measured under.

Base view: the constraints in force plus pending proof-backed proposals (see eco._gate_view).
Recorded findings add to it. Both additions are derived from a `whatif` run the finding cites (a file this
tool wrote under <ws>/whatif/, compared with the scenario's constraints), never from free text:

- `unjustified_exception`: a second view treats each exception line the way the cited what-if run did: a line
  the run dropped is removed, a line the run replaced carries the replacement text (the constraint the finding
  argues for, e.g. a proven smaller multicycle), and setup/hold are gated there as well. If cited runs treat
  a line differently, the alternative that is stricter on the unpatched design is used and the record says so.
  A path hidden by a suspect exception cannot be made worse. This only adds checks: the base view always gates too.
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
UNDECIDED = "the stricter of the cited alternatives, measured when an ECO is gated"
# Protected commands whose error is a wrong number. Commands that remove paths from analysis (clock groups,
# case analysis, disable timing) can never set endpoints aside. `set` covers a period defined as a variable.
VALUE_CMDS = {"create_clock", "set_clock_uncertainty", "set_clock_latency", "set_clock_transition", "set_input_delay",
              "set_output_delay", "set_input_transition", "set_load", "set"}
_VALUE = re.compile(r"\[expr\s*\{[^{}]*\}\]|\$\w+|(?<![\w.$\[{*-])-?\d+(?:\.\d+)?(?![\w.\]*])")
# Under the base view a set-aside endpoint may slip; the largest slip of each accepted patch is drawn from this budget per workspace,
# so no set-aside endpoint can end up more than this much worse under the constraints in force.
SET_ASIDE_BUDGET_NS = 0.5
ASIDE_RULE = ("setup endpoints that fail in the base view and pass with the finding's value are set aside from the base comparison; "
              "the value must be a number the intent document states; "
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
    b = S.entries(f.read_text())
    # A what-if run is made from the constraints in force at that time: the scenario's, or after an approval the
    # effective ones. The run does not record which, so the base that explains the file with fewer changes is used.
    cands = [_diff(S.entries((ROOT / p).read_text()), b) for p in dict.fromkeys((st["sdc_original"], st["sdc"]))]
    return min(cands, key=lambda c: sum(len(v) for v in c.values()))


def _diff(a: list, b: list) -> dict:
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


def _stated(st: dict, was: str, now: str) -> tuple[dict | None, str]:
    """A set-aside takes only a value the scenario's intent document states. Returns (where it is stated, why not).
    The values that differ between the line in force and its replacement must be plain numbers, and each must appear as a
    number in the intent document. This ties the value to a document the agent did not write; whether it is the right
    number for this line is still for a person to confirm (the ECO stays conditional)."""
    try:
        lines = (ROOT / st["intent"]).read_text().splitlines()
    except (KeyError, OSError, TypeError):
        return None, "the workspace has no readable intent document, and a set-aside takes only a value that document states"
    num = r"(?<![\w.])(\d+(?:\.\d+)?)"
    stated = [(float(n), i, ln) for i, ln in enumerate(lines, 1) for n in re.findall(num + r"(?![\w.]*\d)", ln)]
    share = [(float(n), i, ln) for i, ln in enumerate(lines, 1) for n in re.findall(num + r"\s*%", ln)]
    scaled = re.compile(r"\[expr\s*\{\s*(\d+(?:\.\d+)?)\s*\*\s*(\$\w+)\s*\}\]")
    found = []
    for x, y in zip(_VALUE.findall(was), _VALUE.findall(now)):
        if x == y:
            continue
        where = lambda i, ln: {"value": y, "intent_line": i, "text": ln.strip()[:200]}
        a, b = scaled.fullmatch(x), scaled.fullmatch(y)
        if a and b and a.group(2) == b.group(2):   # a share of the same variable, as in the line in force: the share must be stated
            hit = next((where(i, ln) for p, i, ln in share if abs(p - 100 * float(b.group(1))) < 1e-6), None)
        else:
            try:
                v = float(y)
            except ValueError:
                return None, f"the replacement value must be a plain number, or a stated share of the variable the line in force uses, not {y}"
            hit = next((where(i, ln) for n, i, ln in stated if abs(n - v) < 1e-9), None)
            if hit is None:   # a stated percentage of a stated number (an I/O budget given as a share of the clock period)
                hit = next((where(i, ln) | {"as": f"{p:g}% of {n:g} (intent line {k})"} for p, i, ln in share for n, k, _ in stated if abs(n * p / 100 - v) < 1e-6), None)
        if hit is None:
            return None, (f"the value {y} is not stated in the intent document {st['intent']} (as a number, or as a stated percentage of a stated "
                          "number): a set-aside takes only a value that document gives, in the unit of the constraint line. The finding stands; "
                          "the ECO gates set nothing aside for it")
        found.append(hit)
    return {"file": st["intent"], "values": found}, ""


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
                for e, now in ch["replaced"] + [(e, None) for e in ch["dropped"]]:
                    if e["kind"] == "exception" and e["text"] in cur:
                        h = hidden.setdefault(e["text"], {"line": cur[e["text"]]["line"], "text": e["text"], "findings": [], "what_if_runs": [], "cited": []})
                        h["findings"] += [f["id"]] if f["id"] not in h["findings"] else []
                        h["what_if_runs"].append(rid)
                        h["cited"].append({"what_if_run": rid, "action": "replaced" if now else "removed"} | ({"text": now} if now else {}))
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
                where, why = _stated(st, e["text"], now)
                if where:
                    cand.setdefault(e["text"], []).append({"line": cur[e["text"]]["line"], "was": e["text"], "now": now, "finding": f["id"], "what_if_run": rid,
                                                           "value_stated_in_intent": where})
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
    for h in hidden.values():   # one treatment if the cited runs agree; otherwise prepare() measures which is stricter
        how = {c.get("text") for c in h["cited"]}
        h["in_flagged_view"] = UNDECIDED if len(how) > 1 else "removed" if None in how else "replaced"
        h |= {"replaced_by": h["cited"][0]["text"]} if h["in_flagged_view"] == "replaced" else {}
    return {"set_aside_lines": sorted(aside, key=lambda x: x["line"]), "suspect_exception_lines": sorted(hidden.values(), key=lambda x: x["line"]),
            "findings_not_used": ignored}


def _used(gv: dict) -> set:
    """ids of the findings a recorded gate view was derived from"""
    return {i for a in gv.get("set_aside_lines", []) for i in a["finding"]} | {i for h in gv.get("suspect_exception_lines", []) for i in h["findings"]}


def amended_since(st: dict) -> list[dict]:
    """ECO attempts whose gate view was derived from a finding whose class or citations were amended after the attempt
    (the two things a view reads; a corrected text or cluster list changes no view). The views always follow the findings
    as they are now (plan() reads the current entries); this lists where a past verdict rested on an earlier version."""
    by_id, out = {f["id"]: f for f in st["findings"]}, []
    used_now = None
    for e in st["eco"]:
        for i in sorted(_used(e.get("gate_views") or {})):
            f = by_id.get(i) or {}
            later = [v for v in f.get("history", []) + [f] if v.get("amended", "") > (e.get("time") or "")
                     and {"class", "evidence"} & set(v.get("amended_fields", []))]
            if later:
                used_now = _used(plan(st)) if used_now is None else used_now
                out.append({"eco": e["id"], "accepted": e["accepted"], "gated": e.get("time"), "finding": i, "amended": later[-1]["amended"],
                            "fields_amended_since": sorted({k for v in later for k in v["amended_fields"]}),
                            "revision_now": f.get("revision", 1), "finding_still_gives_a_view": i in used_now})
    return out


def _variants(susp: list) -> list:
    """Treatments of the suspect lines to consider, each {line text: replacement text | None (removed)}. One if the cited
    runs agree on every line; otherwise one per cited run that touches a disputed line (a disputed line that run does
    not touch is removed in its variant)."""
    fixed = {h["text"]: h.get("replaced_by") for h in susp if h["in_flagged_view"] != UNDECIDED}
    disputed = [h for h in susp if h["in_flagged_view"] == UNDECIDED]
    out = []
    for r in dict.fromkeys(c["what_if_run"] for h in disputed for c in h["cited"]):
        v = fixed | {h["text"]: next((c.get("text") for c in h["cited"] if c["what_if_run"] == r), None) for h in disputed}
        out += [v] if v not in out else []
    return out or [fixed]


def _write(ws, st: dict, name: str, repl: dict, drop: set, add: list | None = None):
    """In-force constraints with `repl` lines replaced and `drop` lines removed, then pending proposals (as the base view),
    then the `add` lines that are not there yet."""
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
    for ln in add or []:
        out += ln + "\n" if ln not in out else ""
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
    susp = x["suspect_exception_lines"]
    x["active"], x["aside"] = bool(repl or susp), set()
    if not x["active"]:
        return x
    if repl:
        f = _write(ws, st, "set_aside", repl, set())
        pre_a = _pre(ws, st, files, f, f"eco-{eid}-pre-setaside")
        x["aside"] = set(_fail(pre0)) - set(_fail(pre_a))
        x["attribution"] = {"sdc": rel(f), "base_run_id": pre0["run_id"], "what_if_run_id": pre_a["run_id"]}
    if not susp:
        x["pre"], x["sdc"] = pre_a, f
        return x
    cands = []
    for v in _variants(susp):
        f = _write(ws, st, "flagged", repl | {t: now for t, now in v.items() if now}, {t for t, now in v.items() if now is None})
        cands.append((v, f, _pre(ws, st, files, f, f"eco-{eid}-pre-flagged")))
    # Stricter = worse setup on the unpatched design (worst slack, passing or not, then total), then worse hold. Ties keep the first cited.
    key = lambda c: [R.headline(c[2])[k][n] for k in ("setup", "hold") for n in ("worst_slack_ns", "tns_ns")]
    v, x["sdc"], x["pre"] = min(cands, key=key)
    for h in susp:
        if h["in_flagged_view"] == UNDECIDED:
            h["in_flagged_view"] = "replaced" if v[h["text"]] else "removed"
            h |= {"replaced_by": v[h["text"]]} if v[h["text"]] else {}
            h["chosen"] = "cited what-if runs treat this line differently; the alternative that is stricter on the unpatched design is gated"
    if len(cands) > 1:
        x["flagged_choice"] = {"rule": "cited what-if runs disagree on a suspect line: the unpatched design was timed under each alternative and the one "
                                       "with the worse setup (worst slack, then total; then hold) is the flagged view",
                               "alternatives": [{"sdc": rel(c[1]), "pre_run_id": c[2]["run_id"], "chosen": c[1] == x["sdc"]}
                                                | dict(zip(("setup_worst_slack_ns", "setup_tns_ns", "hold_worst_slack_ns", "hold_tns_ns"), key(c))) for c in cands]}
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
    return combine(run_gate, g, x, st, pre0, post0, W.sta(ws, st, ph, x["sdc"], f"{label}-flagged"))


def combine(run_gate, g: dict, x: dict, st: dict, pre0: dict, post0: dict, post1: dict) -> dict:
    """The verdict of judge() from runs that exist: `post1` is the patched design timed under the flagged view."""
    x["post"], x["post_run_id"], aside = post1, post1["run_id"], x["aside"]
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
                             "is": "the base view with the set-aside values in place and every suspect exception line treated as the cited what-if run "
                                   "treated it (removed, or replaced by that run's text: see in_flagged_view on each line); setup and hold are gated here as well"}
                            | ({"choice": x["flagged_choice"]} if x.get("flagged_choice") else {})}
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
