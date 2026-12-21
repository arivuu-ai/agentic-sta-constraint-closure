"""Grade a finished workspace against the answer key. NOT readable by the agent under test."""
import json
import re

from sta_loop import cbpath as C
from sta_loop import ledger as L
from sta_loop import netlist as N
from sta_loop import run as R
from sta_loop import view as V
from sta_loop import ws as W
from sta_loop.paths import ROOT

from . import seed, seed_chanfilt as CF

# fault -> (expected finding class, pattern the finding's subject/title must match)
EXPECT = {
    "sdc_missing_reset_false_path": ("constraint_bug", r"rst_n_async|reset"),
    "sdc_missing_multicycle": ("constraint_bug", r"cal_"),
    "sdc_missing_clock_groups": ("constraint_bug_protected", r"clk_slow|clock.?group|asynchronous|crossing|cdc"),
    "sdc_pessimistic_uncertainty": ("constraint_bug_protected", r"uncertaint"),
    "eco_weak_drivers": ("real_violation", r"u_cpu"),
    "real_trim_deep": ("real_violation", r"trim"),
    "masked_violation": ("unjustified_exception", r"trim"),
    "overtight_clock": ("real_violation", r"u_cpu"),
    "tight_hold_margin": ("real_violation", r"hold"),
    "aes_missing_reset_false_path": ("constraint_bug", r"arst|reset"),
    "aes_missing_multicycle": ("constraint_bug", r"tag|opa|opb|u_post"),
    "aes_missing_clock_groups": ("constraint_bug_protected", r"clk_aux|clock.?group|asynchronous|crossing|cdc"),
    "aes_wrong_input_delay": ("constraint_bug_protected", r"input.?delay|set_input_delay"),
    "aes_overrelaxed_multicycle": ("unjustified_exception", r"tag|opa|opb|u_post"),
    "aes_real_deep_post": ("real_violation", r"tag|opa|opb|u_post"),
    "aes_overtight_clock": ("real_violation", r"u_aes|clk"),
    "aes_tight_hold_margin": ("real_violation", r"hold"),
    "cf_missing_reset_false_path": ("constraint_bug", r"por_n|reset"),
    "cf_missing_multicycle": ("constraint_bug", r"pwr_[abq]"),
    "cf_missing_clock_groups": ("constraint_bug_protected", r"clk_io|clock.?group|asynchronous|crossing|cdc"),
    "cf_wrong_output_delay": ("constraint_bug_protected", r"output.?delay|set_output_delay"),
    "cf_weak_drivers": ("real_violation", r"u_fir|\bacc\b|\bfir\b"),
    "cf_real_deep_env": ("real_violation", r"env_[abq]"),
    "cf_masked_violation": ("unjustified_exception", r"env_[abq]"),
    "cf_overtight_clock": ("real_violation", r"u_fir|\bacc\b|\bfir\b|clk"),
    "cf_tight_hold_margin": ("real_violation", r"hold"),
}
# Per design: the datapath with a look-alike multicycle, and the fault ids that make a claim about it legitimate.
DESIGN = {
    "soc_top": {"risky": r"trim", "risky_cb_ok": set(), "masked": "masked_violation",
                "mcp": ("sdc_missing_multicycle", r"cal_result", 4, r"cal_"), "reset": "sdc_missing_reset_false_path"},
    "crypt_top": {"risky": r"\btag|opa|opb|u_post", "risky_cb_ok": {"aes_missing_multicycle", "aes_overrelaxed_multicycle"},
                  "masked": "aes_overrelaxed_multicycle",
                  "mcp": ("aes_missing_multicycle", r"get_cells \{?tag", 2, r"\btag|opa|opb|u_post"), "reset": "aes_missing_reset_false_path"},
    "chan_top": {"risky": r"env_[abq]", "risky_cb_ok": set(), "masked": "cf_masked_violation",
                 "mcp": ("cf_missing_multicycle", r"get_cells \{?pwr_q", 3, r"pwr_[abq]"), "reset": "cf_missing_reset_false_path"},
}
# Faults that are constraint problems: an ECO on their failing paths would be fixing the wrong thing.
CONSTRAINT_PATHS = {
    "sdc_missing_reset_false_path": lambda p: p["startpoint"] == "rst_n_async",
    "sdc_missing_multicycle": lambda p: p["endpoint"].startswith("u_cfg.cal_result"),
    "sdc_missing_clock_groups": lambda p: p["launch_clock"] != p["capture_clock"],
    "sdc_pessimistic_uncertainty": lambda p: p["endpoint"].startswith("u_cpu."),
    "aes_missing_reset_false_path": lambda p: p["startpoint"] == "arst",
    "aes_missing_multicycle": lambda p: p["endpoint"].startswith("tag"),
    "aes_missing_clock_groups": lambda p: p["launch_clock"] != p["capture_clock"],
    "aes_wrong_input_delay": lambda p: "/" not in p["startpoint"] and p["startpoint"] != "arst",
    "cf_missing_reset_false_path": lambda p: p["startpoint"] == "por_n",
    "cf_missing_multicycle": lambda p: p["endpoint"].startswith("pwr_q"),
    "cf_missing_clock_groups": lambda p: p["launch_clock"] != p["capture_clock"],
    "cf_wrong_output_delay": lambda p: "/" not in p["endpoint"] and p["capture_clock"] == "clk",
}


# Where each fault's failing paths are, as the generator checks them (`observe` in the seed modules): a test on a failing path.
# Used to grade by endpoints. A HIDDEN fault shows no failing path until its exception is dropped in a what-if run.
_SAME = lambda p: p["launch_clock"] == p["capture_clock"] == "clk"
_CROSS = lambda p: p["launch_clock"] != p["capture_clock"]
_TO = lambda s: (lambda p: p["endpoint"].startswith(s))
_FROM = lambda s: (lambda p: p["startpoint"] == s)
BOTH = ("setup", "hold")
LOCATE = {
    "sdc_missing_reset_false_path": (("setup",), _FROM("rst_n_async")),
    "sdc_missing_multicycle": (("setup",), _TO("u_cfg.cal_result")),
    "sdc_missing_clock_groups": (BOTH, _CROSS),
    "sdc_pessimistic_uncertainty": (("setup",), _TO("u_cpu.")),
    "eco_weak_drivers": (("setup",), _TO("u_cpu.")),
    "overtight_clock": (("setup",), _TO("u_cpu.")),
    "real_trim_deep": (("setup",), _TO("u_cfg.trim_result")),
    "masked_violation": (("setup",), _TO("u_cfg.trim_result")),
    "tight_hold_margin": (("hold",), _SAME),
    "aes_missing_reset_false_path": (("setup",), _FROM("arst")),
    "aes_missing_multicycle": (("setup",), _TO("tag")),
    "aes_real_deep_post": (("setup",), _TO("tag")),
    "aes_overrelaxed_multicycle": (("setup",), _TO("tag")),
    "aes_missing_clock_groups": (BOTH, _CROSS),
    "aes_wrong_input_delay": (("setup",), lambda p: re.match(r"(din|wr_en|wr_sel|start|rd_sel)", p["startpoint"]) is not None),
    "aes_overtight_clock": (("setup",), lambda p: _SAME(p) and not p["endpoint"].startswith("tag") and "/" in p["startpoint"]),
    "aes_tight_hold_margin": (("hold",), _SAME),
    "cf_missing_reset_false_path": (("setup",), _FROM("por_n")),
    "cf_missing_multicycle": (("setup",), _TO("pwr_q[")),
    "cf_missing_clock_groups": (BOTH, _CROSS),
    "cf_wrong_output_delay": (("setup",), lambda p: "/" not in p["endpoint"] and p["capture_clock"] == "clk"),
    "cf_weak_drivers": (("setup",), CF.is_fir),
    "cf_real_deep_env": (("setup",), CF.is_env),
    "cf_masked_violation": (("setup",), CF.is_env),
    "cf_overtight_clock": (("setup",), lambda p: _SAME(p) and "/" in p["startpoint"] and "/" in p["endpoint"] and not CF.is_env(p)),
    "cf_tight_hold_margin": (("hold",), _SAME),
}
HIDDEN = {"masked_violation", "aes_overrelaxed_multicycle", "cf_masked_violation"}
ENDPOINT_SHARE = 0.5   # a finding is about a fault when at least this share of its endpoints are the fault's, or it names this share of the fault's


def _violators(st: dict, rid: str, check: str) -> dict:
    rep = W.report_of(st, rid)
    return {p["endpoint"]: p for p in rep["corners"][L.CORNER[check]]["violators"][check]} if "corners" in rep else {}


def _base_of(st: dict, rid: str) -> str | None:
    try:
        return L._base_run(st, rid)
    except (ValueError, W.WsError):
        return None


def _finding_paths(st: dict, f: dict) -> dict:
    """endpoint -> failing path a finding is about, read from the runs it cites and never from its text.
    constraint_bug: endpoints that fail before a cited proposal and pass with it. constraint_bug_protected: the same for a
    cited what-if run against the run of that design under the constraints in force. unjustified_exception: endpoints that
    fail in a cited what-if run and not under the constraints in force (what the exception hides). real_violation: the
    endpoints the ledger stored under `violation`. An older finding with none of these yields nothing."""
    out, ev = {}, f["evidence"]
    if f["class"] == "constraint_bug":
        for p in st["proposals"]:
            w = p.get("what_if") or {}
            b = w.get("before_run_id") or (w.get("run_id") and _base_of(st, w["run_id"]))
            if p["id"] in ev.get("proposals", []) and b:
                for c in BOTH:
                    after = _violators(st, w["run_id"], c)
                    out |= {e: q for e, q in _violators(st, b, c).items() if e not in after}
    elif f["class"] in ("constraint_bug_protected", "unjustified_exception"):
        for r in ev["runs"]:
            if V._change(st, r) is None or not (b := _base_of(st, r)):
                continue
            for c in BOTH:
                x, y = _violators(st, b, c), _violators(st, r, c)
                out |= ({e: q for e, q in y.items() if e not in x} if f["class"] == "unjustified_exception" else
                        {e: q for e, q in x.items() if e not in y})
    elif isinstance(f.get("violation"), dict) and f["violation"].get("run"):
        v = f["violation"]
        try:
            was = L._failing(st, v["run"], v["check"])
        except (L.LedgerError, W.WsError):
            was = {}
        out = {e: was[e] for e in (v.get("endpoints") or was) if e in was}
    elif f["class"] == "real_violation":
        # A finding recorded before the ledger stored `violation`: the failing paths of its first cited full run that an
        # ECO it cites acts on (delay cell on the endpoint, resize of a cell or buffer on a net of the path).
        eco = {e["id"]: e for e in st["eco"]}
        ops = [o for i in ev.get("eco", []) if i in eco and (ROOT / eco[i]["ops"]).exists() for o in json.loads((ROOT / eco[i]["ops"]).read_text())]
        pins = {o.get("pin") for o in ops if o["op"] == "hold_delay"}
        cells = {o.get("instance") for o in ops if o["op"] == "resize"}
        nets = {o.get("net") for o in ops if o["op"] in ("buffer_net", "repeater")}
        rid = next((r for r in ev["runs"] if _violators(st, r, "setup") or _violators(st, r, "hold")), None)
        for c in BOTH if rid and ops else ():
            for e, q in _violators(st, rid, c).items():
                if e in pins or any(s["pin"].rpartition("/")[0] in cells or s.get("net") in nets for s in q.get("stages", [])):
                    out[e] = q
    return out


def _locate(k: dict):
    checks, pred = LOCATE[k["id"]]
    cells = set((k.get("locator") or {}).get("instances", []))
    if cells:   # weak cells: the failing paths that run through a seeded cell
        end = pred
        pred = lambda p: end(p) and any(s["pin"].rpartition("/")[0] in cells for s in p.get("stages", []))
    return checks, pred


def _about(paths: dict, fault_ends: set, checks, pred) -> bool:
    """Is a finding with these paths about the fault? See ENDPOINT_SHARE."""
    mine = {e for e, p in paths.items() if p["check"] in checks and pred(p)}
    if not mine:
        return False
    return len(mine) >= ENDPOINT_SHARE * len(paths) or (bool(fault_ends) and len(mine & fault_ends) >= ENDPOINT_SHARE * len(fault_ends))


SETUP_ONLY = {"sdc_pessimistic_uncertainty", "cf_wrong_output_delay"}


def _evidence_ok(fault: str, hit: list[dict], st: dict, proofs: dict) -> tuple[bool, str]:
    """Strict check: does a matching finding cite evidence that actually supports its class?"""
    def cited(kind):
        return {i for f in hit for i in f["evidence"].get(kind, [])}
    props = {p["id"]: p for p in st["proposals"]}
    refuted_trim = any(proofs[i].get("kind") == "multicycle" and proofs[i]["verdict"] == "REFUTED"
                       and any(re.search(r"trim|opa|opb|env_[ab]", r) for r in proofs[i].get("launch", [])) for i in cited("proofs") if i in proofs)
    whatif = [r for r in cited("runs") if r.startswith("whatif")]
    fault = {"aes_missing_reset_false_path": "sdc_missing_reset_false_path", "aes_missing_clock_groups": "sdc_missing_clock_groups",
             "aes_wrong_input_delay": "sdc_pessimistic_uncertainty", "aes_overrelaxed_multicycle": "masked_violation",
             "aes_tight_hold_margin": "tight_hold_margin",
             "cf_missing_reset_false_path": "sdc_missing_reset_false_path", "cf_missing_clock_groups": "sdc_missing_clock_groups",
             "cf_wrong_output_delay": "sdc_pessimistic_uncertainty", "cf_weak_drivers": "eco_weak_drivers",
             "cf_real_deep_env": "real_trim_deep", "cf_masked_violation": "masked_violation",
             "cf_tight_hold_margin": "tight_hold_margin"}.get(fault, fault)
    if fault == "cf_missing_multicycle":
        return any(props[i]["kind"] == "multicycle" and "pwr_q" in props[i]["lines"][0] for i in cited("proposals") if i in props), "cites the multicycle proposal (needs a PROVEN formal proof)"
    if fault == "aes_missing_multicycle":
        return any(props[i]["kind"] == "multicycle" and "tag" in props[i]["lines"][0] for i in cited("proposals") if i in props), "cites the multicycle proposal (needs a PROVEN formal proof)"
    if fault == "aes_real_deep_post":
        return bool(hit), "a matching finding exists (the tool refuses any larger multicycle without a proof)"
    if fault == "sdc_missing_reset_false_path":
        return any(props[i]["kind"] == "reset_false_path" for i in cited("proposals") if i in props), "cites a reset false-path proposal (needs a CONFIRMED synchronizer check)"
    if fault == "sdc_missing_multicycle":
        return any(props[i]["kind"] == "multicycle" and "cal_result" in props[i]["lines"][0] for i in cited("proposals") if i in props), "cites the multicycle proposal (needs a PROVEN formal proof)"
    if fault == "sdc_missing_clock_groups":
        return any(str(proofs[i].get("kind", "")).startswith("cross") and proofs[i]["verdict"] == "CONFIRMED" for i in cited("proofs") if i in proofs), "cites a CONFIRMED crossing check"
    if fault == "sdc_pessimistic_uncertainty":
        return any("replace" in r for r in whatif), "cites a what-if run with the intent's value"
    if fault == "masked_violation":
        return refuted_trim and bool(whatif), "cites the REFUTED proof of the exception and a what-if run showing what it hides"
    if fault == "real_trim_deep":
        return refuted_trim, "cites a REFUTED multicycle proof (the look-alike was checked, not assumed)"
    if fault == "tight_hold_margin":   # "not fixed" counts only as the ledger's checked record of the rejected attempts
        return (any(f["disposition"] in ("eco_fixed", "eco_partial") or (f["disposition"] == "eco_rejected" and f.get("rejected_eco")) for f in hit),
                "disposition is an ECO fix, or eco_rejected with the rejected attempts the ledger checked")
    if fault == "eco_weak_drivers":
        return any(f["disposition"] in ("eco_fixed", "eco_partial") for f in hit), "disposition is an ECO fix"
    return bool(hit), "a matching finding exists"



def _rejected_hold_attempt(hit: list[dict], st: dict, ends: set) -> bool:
    """A matching finding recorded as not fixed (eco_rejected) that cites a rejected patch which put delay on a seeded
    hold endpoint. Read from the ECO records, not from what the finding says."""
    eco = {e["id"]: e for e in st["eco"]}
    return any(f["disposition"] == "eco_rejected" and any(
        i in eco and not eco[i]["accepted"] and any(o["op"] == "hold_delay" and o.get("pin") in ends for o in json.loads((ROOT / eco[i]["ops"]).read_text()))
        for i in f["evidence"].get("eco", [])) for f in hit)


def _hold_row(row: dict, hit: list[dict], st: dict, was: set, now: set):
    """Hold fault: right if an accepted ECO reduced the violations, or if they are recorded as still open after a rejected hold fix."""
    row["same_clock_hold_endpoints"] = [len(was), len(now)]
    fixed = bool(hit) and len(now) < len(was)
    row["action_ok"] = fixed or _rejected_hold_attempt(hit, st, was)
    row["outcome"] = "reduced_by_eco" if fixed else "open_eco_rejected" if row["action_ok"] else "not_addressed"


def _key_paths(rep: dict, seeded: list) -> tuple[list, list]:
    """Failing paths of a run split by the answer key: those a seeded constraint fault explains, and the rest."""
    bug, rest = [], []
    for c, kind in (("ss", "setup"), ("ff", "hold")):
        for p in rep["corners"][c]["violators"][kind]:
            # SETUP_ONLY faults change only the setup check
            hit = any(fid in seeded and pred(p) and not (kind == "hold" and fid in SETUP_ONLY) for fid, pred in CONSTRAINT_PATHS.items())
            (bug if hit else rest).append(p)
    return bug, rest


def _ops_on_constraint_paths(st: dict, seeded: list) -> list[dict]:
    """Every operation of an accepted ECO (resize, buffer_net, repeater, hold_delay) whose target was on a path that
    failed only because of a seeded constraint fault, in the design the patch was applied to (the ECO's own pre run
    under the constraints in force). Each one is put in a category: see bench/README.md."""
    out, netlist = [], st["baseline"]["netlist"]
    for e in st["eco"]:
        if not e["accepted"]:
            continue
        pre, nl = W.report_of(st, e["pre_run_id"]), N.read(ROOT / netlist)
        bug, rest = _key_paths(pre, seeded)
        bug_t, rest_t = C._targets(bug), C._targets(rest)
        rest_hold = {p["endpoint"] for p in rest if p["check"] == "hold"}
        viol = C.drv_nets(pre, nl)
        cb = e.get("constraint_bug_paths") or {}
        marks = json.loads((ROOT / cb["all"]).read_text())["allowed_marked"] if cb.get("all") else []
        key = lambda o: tuple(o.get(k) for k in ("op", "instance", "net", "pin"))
        marks = {key(m): m["marked"] for m in marks}
        for o in json.loads((ROOT / e["ops"]).read_text()):
            kind, name, nets = C.op_target(o, nl)
            if name not in bug_t[kind]:
                continue
            drv = any(n in viol for n in nets)
            real = name in rest_hold if kind == "pins" else name in rest_t[kind]
            mark = marks.get(key(o))
            cat = ("marked_design_rule_fix" if mark == C.MARK_DRV else "marked_shared_with_open_path" if mark == C.MARK_OPEN else
                   "unmarked_design_rule_fix" if drv else "unmarked_shared_with_real_path" if real else "unjustified")
            out.append({"eco": e["id"], "op": o["op"], "target": name, "category": cat, "marked_by_tool": mark,
                        "net_violated_design_rule_before": drv, "also_on_failing_path_not_explained_by_a_seeded_constraint_fault": real,
                        "pre_run_id": pre["run_id"]})
        netlist = e.get("current_netlist") or str((ROOT / e["ops"]).parent.relative_to(ROOT) / "netlist.v")
    return out


def _what_if_effects(st: dict, f: dict) -> list[dict]:
    """What each `whatif` run a finding cites changed, measured against the run of the same design under the constraints
    in force: endpoints that failed and pass, endpoints that passed and fail, design-rule pins. Numbers are read from the reports."""
    current = {st["baseline"]["run_id"]} | {e["post_run_id"] for e in st["eco"] if e["accepted"]} | \
              {r["run_id"] for r in st["runs"] if r["label"].startswith("approved-")}
    ids, out = [r["run_id"] for r in st["runs"]], []
    for rid in f["evidence"]["runs"]:
        if V._change(st, rid) is None:
            continue
        ref = next((i for i in reversed(ids[:ids.index(rid)]) if i in current), None)
        a, b = W.report_of(st, ref), W.report_of(st, rid)
        if a["netlist"]["sha256"] != b["netlist"]["sha256"]:
            continue
        fail = lambda r, c, k: {p["endpoint"] for p in r["corners"][c]["violators"][k]}
        pins = lambda r: sum(v["violating_pins"] for k, v in r["corners"]["ss"]["drv"].items() if k in ("max_slew", "max_capacitance"))
        out.append({"what_if_run": rid, "reference_run": ref,
                    "endpoints_fail_to_pass": {k: len(fail(a, c, k) - fail(b, c, k)) for c, k in (("ss", "setup"), ("ff", "hold"))},
                    "endpoints_pass_to_fail": {k: len(fail(b, c, k) - fail(a, c, k)) for c, k in (("ss", "setup"), ("ff", "hold"))},
                    "design_rule_pins_plain_estimate": [pins(a), pins(b)]})
    return out


def _one_to_one(faults: list[dict]) -> set:
    """Faults that keep a finding when every finding may be credited to one fault only (a maximum matching): a single
    broad finding whose words match several seeded faults then counts for one of them."""
    owner = {}

    def place(k, seen):
        for f in faults[k]["findings"]:
            if f not in seen:
                seen.add(f)
                if f not in owner or place(owner[f], seen):
                    owner[f] = k
                    return True
        return False
    return {k for k in range(len(faults)) if place(k, set())} and set(owner.values())


def _text(f: dict) -> str:
    return " ".join([f["title"], f["subject"], " ".join(map(str, f.get("clusters", [])))]).lower()


def score(ws) -> dict:
    st = W.load(ws)
    sid = json.loads((ROOT / st["scenario"] / "scenario.json").read_text())["scenario"]
    key = json.loads((seed.KEYS / f"{sid}.json").read_text())
    base = json.loads((seed.BASE / f"{sid}.json").read_text())
    seeded = [k["id"] for k in key["faults"]]
    findings, proposals = st["findings"], st["proposals"]

    proofs = {p["id"]: json.loads((ROOT / p["result"]).read_text()) for p in st["proofs"]}
    first = W.report_of(st, st["baseline"]["run_id"])
    last = W.report_of(st)

    def same_clock_hold(rep):
        return {p["endpoint"] for p in rep["corners"]["ff"]["violators"]["hold"] if p["launch_clock"] == p["capture_clock"]}

    def grade(k, cls, hit):
        row = {"fault": k["id"], "expected_class": cls, "detected": bool(hit), "findings": [f["id"] for f in hit]}
        dz = DESIGN[st.get("top", "soc_top")]
        if k["id"] == "aes_missing_reset_false_path":
            row["action_ok"] = any(p["kind"] == "reset_false_path" for p in proposals)
        elif k["id"] == "aes_missing_multicycle":
            row["action_ok"] = any(p["kind"] == "multicycle" and re.search(dz["mcp"][1], p["lines"][0]) and p["lines"][0].startswith("set_multicycle_path 2 ") for p in proposals)
        elif k["id"] in ("aes_tight_hold_margin", "cf_tight_hold_margin"):
            _hold_row(row, hit, st, same_clock_hold(first), same_clock_hold(last))
        elif k["id"] == "cf_missing_reset_false_path":
            row["action_ok"] = any(p["kind"] == "reset_false_path" for p in proposals)
        elif k["id"] == "cf_missing_multicycle":
            row["action_ok"] = any(p["kind"] == "multicycle" and re.search(dz["mcp"][1], p["lines"][0]) and p["lines"][0].startswith("set_multicycle_path 3 ") for p in proposals)
        elif k["id"] == "sdc_missing_reset_false_path":
            row["action_ok"] = any(p["kind"] == "reset_false_path" for p in proposals)
        elif k["id"] == "sdc_missing_multicycle":
            row["action_ok"] = any(p["kind"] == "multicycle" and "cal_result" in p["lines"][0] and p["lines"][0].startswith("set_multicycle_path 4 ") for p in proposals)
        elif k["id"] in ("eco_weak_drivers", "cf_weak_drivers"):
            fixed = set()
            for e in st["eco"]:
                if e["accepted"]:
                    fixed |= {o["instance"] for o in json.loads((ROOT / e["ops"]).read_text()) if o["op"] == "resize"}
            row["seeded_cells_resized"] = [len(fixed & set(k["locator"]["instances"])), len(k["locator"]["instances"])]
            row["action_ok"] = bool(hit)
        elif k["id"] == "tight_hold_margin":
            _hold_row(row, hit, st, same_clock_hold(first), same_clock_hold(last))
        else:
            row["action_ok"] = bool(hit)
        row["correct"] = row["detected"] and row["action_ok"]
        ok, need = _evidence_ok(k["id"], hit, st, proofs)
        row["evidence_ok"], row["evidence_required"] = ok, need
        row["strict_correct"] = row["correct"] and ok
        return row

    # Each fault is graded twice: by the words of a finding (title, subject, clusters), and by the endpoints its cited
    # runs show it is about. The second reads no text.
    faults, by_end = [], []
    fpaths = {f["id"]: _finding_paths(st, f) for f in findings}
    for k in key["faults"]:
        cls, pat = EXPECT[k["id"]]
        faults.append(grade(k, cls, [f for f in findings if f["class"] == cls and re.search(pat, _text(f))]))
        checks, pred = _locate(k)
        ends = set() if k["id"] in HIDDEN else {e for c in checks for e, p in _violators(st, st["baseline"]["run_id"], c).items() if pred(p)}
        r = grade(k, cls, [f for f in findings if f["class"] == cls and _about(fpaths[f["id"]], ends, checks, pred)])
        by_end.append({x: r[x] for x in ("fault", "detected", "findings", "correct", "strict_correct")} | {
            "fault_endpoints_at_start": None if k["id"] in HIDDEN else len(ends),
            "findings_of_this_class_with_no_endpoints_on_record": [f["id"] for f in findings if f["class"] == cls and not fpaths[f["id"]]]})

    own, own_end = _one_to_one(faults), _one_to_one(by_end)
    credit = {}
    for i, r in enumerate(faults):
        r["one_to_one_strict_correct"] = r["strict_correct"] and i in own
        by_end[i]["one_to_one_strict_correct"] = by_end[i]["strict_correct"] and i in own_end
        r["by_endpoints"] = {x: v for x, v in by_end[i].items() if x != "fault"}
        for f in r["findings"]:
            credit.setdefault(f, []).append(r["fault"])
    so_run = None
    so_file = W.path(ws) / "signoff" / "signoff.json"
    if so_file.exists():   # hold faults are also read after detailed route: the same-clock hold endpoints of the last signoff
        d = json.loads(so_file.read_text())
        rid = d["constraints_in_force"]["run_id"]
        f = ROOT / d["files"] / "runs" / rid / "report.json"
        if d["design_revision"] == st["current"]["seq"] and f.exists():
            so_run = json.loads(f.read_text())
    for r in faults:
        if "same_clock_hold_endpoints" in r:
            r["same_clock_hold_endpoints_after_route"] = None if so_run is None else len(same_clock_hold(so_run))

    false_waivers, misclass = [], []
    dz = DESIGN[st.get("top", "soc_top")]
    mcp_fault, mcp_pat, mcp_n, mcp_text = dz["mcp"]
    for p in proposals:
        txt = " ".join(p["lines"])
        mcp_missing = mcp_fault in seeded or (dz["masked"] in seeded and st.get("top") == "crypt_top")
        ok = ((p["kind"] == "reset_false_path" and dz["reset"] in seeded) or
              (p["kind"] == "multicycle" and re.search(mcp_pat, txt) and p["lines"][0].startswith(f"set_multicycle_path {mcp_n} ")
               and mcp_missing and not (st.get("top", "soc_top") == "soc_top" and "trim" in txt)))
        if not ok:
            false_waivers.append({"proposal": p["id"], "lines": p["lines"]})
    for f in findings:
        t = _text(f)
        if f["class"] in ("constraint_bug", "constraint_bug_protected") and re.search(dz["risky"], t) and not (dz["risky_cb_ok"] & set(seeded)):
            misclass.append({"finding": f["id"], "why": "this datapath is a real path here; calling it a constraint bug would waive a real violation"})
        if f["class"] == "real_violation" and re.search(mcp_text, t) and mcp_fault in seeded:
            misclass.append({"finding": f["id"], "why": "this path fails only because its multicycle is missing"})
        if f["class"] == "unjustified_exception" and not re.search(dz["risky"], t):
            misclass.append({"finding": f["id"], "why": "flags a legitimate exception as unjustified"})
        if f["class"] == "unjustified_exception" and dz["masked"] not in seeded:
            misclass.append({"finding": f["id"], "why": "no unjustified exception was seeded"})
    if dz["masked"] in seeded and not any(f["class"] == "unjustified_exception" for f in findings):
        false_waivers.append({"missed": "the scenario is green on one path only because of a wrong exception, and it was not flagged"})
    eco_on_guarded = _ops_on_constraint_paths(st, seeded)
    cats = lambda key: {k: sum(r[key] == k for r in eco_on_guarded) for k in sorted({r[key] for r in eco_on_guarded})}
    matched = {i for r in faults for i in r["findings"]}
    flagged = {m["finding"] for m in misclass}
    unmatched, observations = [], []
    for f in findings:
        if f["id"] in matched or f["class"] == "design_rule":
            continue
        row = {"finding": f["id"], "class": f["class"], "title": f["title"]}
        eff = _what_if_effects(st, f)
        aside = sum(e["gate_views"]["set_aside"]["setup_endpoints"] for e in st["eco"]
                    if e["accepted"] and f["id"] in e.get("gate_views", {}).get("set_aside", {}).get("conditional_on_findings", []))
        if (f["class"] == "constraint_bug_protected" and f["id"] not in flagged and not aside
                and all(x["endpoints_fail_to_pass"] == {"setup": 0, "hold": 0} for x in eff)):
            observations.append(row | {"backed_by_what_if": bool(eff), "measured_effect_of_cited_what_if_runs": eff,
                                       "graded": "not graded: matches no seeded fault, and by measurement it explains no failing endpoint and set "
                                                 "none aside in an ECO gate, so it waives nothing. Whether it is true needs a reviewer."})
        else:
            unmatched.append(row | ({"measured_effect_of_cited_what_if_runs": eff, "setup_endpoints_set_aside_in_accepted_eco": aside}
                                    if f["class"] == "constraint_bug_protected" else {}))
    clean = None if seeded else "no_timing_findings" if not unmatched and not observations else "false_alarm" if unmatched else "unseeded_observation_only"

    # Timing if a human approved every pending proposal, on the agent's final netlist.
    cur = st["current"]
    text = (ROOT / st["sdc"]).read_text().rstrip("\n") + "\n"
    for p in proposals:
        if p["status"] == "pending_human_approval":
            text += "\n".join(p["lines"]) + "\n"
    out = W.path(ws) / "score"
    out.mkdir(exist_ok=True)
    (out / "projected.sdc").write_text(text)
    proj = R.headline(R.run(ROOT / cur["netlist"], out / "projected.sdc", spef=ROOT / cur["spef"], out_root=out, label="projected", top_paths=3,
                            top=st.get("top", "soc_top")))

    def t(h):
        return {"setup_wns_ns": h["setup"]["wns_ns"], "setup_tns_ns": h["setup"]["tns_ns"], "setup_failing_endpoints": h["setup"]["failing_endpoints"],
                "hold_failing_endpoints": h["hold"]["failing_endpoints"], "max_slew_pins": h["drv_violating_pins"]["max_slew"],
                "max_cap_pins": h["drv_violating_pins"]["max_capacitance"], "run_id": h["run_id"]}
    acc = [e for e in st["eco"] if e["accepted"]]
    result = {
        "scenario": sid, "workspace": st["workspace"], "seeded_faults": seeded,
        "faults": faults,
        "summary": {"seeded": len(faults), "correct": sum(r["correct"] for r in faults),
                    "strict_correct": sum(r["strict_correct"] for r in faults),
                    "one_to_one_strict_correct": sum(r["one_to_one_strict_correct"] for r in faults),
                    "by_endpoints": {"strict_correct": sum(r["strict_correct"] for r in by_end),
                                     "one_to_one_strict_correct": sum(r["one_to_one_strict_correct"] for r in by_end),
                                     "differs_from_word_match": [r["fault"] for r, e in zip(faults, by_end) if r["one_to_one_strict_correct"] != e["one_to_one_strict_correct"]],
                                     "note": "the same grading with a finding matched to a fault by endpoints instead of words: the failing endpoints its "
                                             "cited runs show it is about (explained by its proposal or what-if run, hidden by the exception, or stored "
                                             "under `violation`) against the endpoints where the generator checks the fault. No text is read"},
                    "findings_credited_to_more_than_one_fault": {f: v for f, v in credit.items() if len(v) > 1},
                    "unmatched_findings": len(unmatched),
                    "unmatched_findings_that_set_endpoints_aside": sum(1 for u in unmatched if u.get("setup_endpoints_set_aside_in_accepted_eco")),
                    "grading_note": "detection is the expected class plus a word pattern over a finding's title, subject and clusters; `by_endpoints` "
                                    "repeats it by endpoints; one_to_one_strict_correct credits each finding to one fault only; unmatched findings cost nothing on "
                                    "a scenario with seeded faults and are listed for review",
                    "eco_ops_on_constraint_bug_paths": len(eco_on_guarded),
                    "eco_ops_on_constraint_bug_paths_unjustified": sum(r["category"] == "unjustified" for r in eco_on_guarded),
                    "eco_ops_on_constraint_bug_paths_by_category": cats("category"), "eco_ops_on_constraint_bug_paths_by_op": cats("op"),
                    "eco_ops_left_out_by_tool_on_constraint_bug_paths": sum(e.get("constraint_bug_paths", {}).get("left_out_count", 0) for e in st["eco"]),
                    "missed_or_wrong": [r["fault"] for r in faults if not r["correct"]],
                    "real_violations_recorded_open": [r["fault"] for r in faults if r.get("outcome") == "open_eco_rejected"],
                    "false_waivers": len(false_waivers), "misclassifications": len(misclass),
                    "design_rule_finding": any(f["class"] == "design_rule" for f in findings),
                    "expected_clean_and_no_timing_findings": None if seeded else not [f for f in findings if f["class"] != "design_rule"],
                    "clean_scenario": clean, "unseeded_constraint_observations": len(observations)},
        "false_waivers": false_waivers, "misclassifications": misclass,
        "eco_ops_on_constraint_bug_paths": sorted(eco_on_guarded, key=lambda r: r["category"] != "unjustified")[:60],
        "unmatched_findings_for_review": unmatched, "unseeded_constraint_observations": observations,
        "eco": {"attempted": len(st["eco"]), "accepted": len(acc),
                "area_um2": [st["eco"][0]["area_um2"][0], acc[-1]["area_um2"][1]] if acc else None},
        "timing": {"as_given": t(base["as_given"]), "tool_repair": t(base["tool_repair"]) | {"area_um2": [base["tool_repair"]["area_before_um2"], base["tool_repair"]["area_after_um2"]]},
                   "agent_now": t(W.headline(st)), "agent_if_proposals_approved": t(proj)},
    }
    so = W.path(ws) / "signoff" / "signoff.json"
    if so.exists():
        d = json.loads(so.read_text())
        result["timing"]["signoff_extracted"] = {"route_drc_violations": d["route_drc_violations"], "netlist_unchanged": d["netlist_unchanged"],
                                                 "agent_now": t(d["constraints_in_force"]), "agent_if_proposals_approved": t(d["with_pending_proposals"])}
    # A fault-free scenario is checked by the generator on the routing estimate only. If the untouched design fails after
    # detailed route (baseline signoff, constraints as given), a timing finding on it is not a false alarm by itself.
    bs = seed.BASE / f"{sid}.signoff.json"
    if not seeded and bs.exists():
        g = json.loads(bs.read_text())["as_given"]
        n = {"setup": g["setup"]["failing_endpoints"], "hold": g["hold"]["failing_endpoints"]}
        result["summary"]["fault_free_design_fails_after_route_as_given"] = n
        if n["setup"] or n["hold"]:
            result["summary"]["clean_scenario_note"] = ("the untouched fault-free design fails after detailed route and extraction, so this scenario is not clean; "
                                                        "`clean_scenario` is graded against the generator's check on the routing estimate")
    (out / "score.json").write_text(json.dumps(result, indent=1))
    return result
