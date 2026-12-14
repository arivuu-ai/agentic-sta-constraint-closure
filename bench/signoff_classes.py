"""Where do the loop's setup violations after extraction come from? Analysis only; no loop code is changed.
NOT readable by the agent under test.

For every finished workspace that has a signoff check (detailed route + extracted parasitics), each setup endpoint
that fails after extraction under the constraints in force is put in one class:

  (i)   explained by the agent's own recorded constraint finding or proposal: the endpoint PASSES when the same
        routed design and the same extracted parasitics are timed under (a) the constraints in force plus the pending
        proof-backed proposals (the signoff check's own second run), or (b) the constraints of a what-if run cited by a
        `constraint_bug_protected` / `constraint_bug` finding, plus the pending proposals. (b) is measured here:
        nothing is re-routed, the kept signoff netlist and SPEF are re-timed with OpenSTA.
  (ii)  on a path the agent recorded as an open real violation (`needs_rtl_change`, `eco_rejected`,
        `eco_not_attempted`, `eco_partial`): the endpoint is in the finding's `violation.endpoints`, or it fails setup
        in a run the finding cites, in a cluster of that run whose id the finding names (a finding that names no
        cluster: any failing setup endpoint of a cited run; marked as the weaker rule).
  (iii) unexplained: everything else. Sub-tags say whether the endpoint failed in the loop's last estimate run, whether
        an `eco_fixed` finding covers it, and whether OpenROAD's repair fails it too.

Class (i) is tested first, then (ii). "Explained" means "the agent said so and the tool measured it", not "correct":
the scorer's false-waiver count of the workspace is printed beside it.

Every number is read from an OpenSTA report: the signoff runs already on disk, or the re-timing runs made here
(run ids and report paths are in each workspace's JSON).

Usage: python -m bench.signoff_classes [--src <checkout holding work/, build/, bench/baseline>] [--prefix v6-] [--jobs 4]
Writes docs/results/signoff_classes/<ws>.json, summary.json and summary.md; re-timing runs go to build/signoff-classes/.
"""
import argparse
import json
import re
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from sta_loop import cluster, netlist as N, run as R
from sta_loop.paths import BUILD, ROOT

OUT = ROOT / "docs" / "results" / "signoff_classes"
OPEN = {"needs_rtl_change", "eco_rejected", "eco_not_attempted", "eco_partial"}


def _json(p):
    return json.loads(Path(p).read_text())


def _setup(rep: dict) -> dict:
    return {p["endpoint"]: p["slack_ns"] for p in rep["corners"]["ss"]["violators"]["setup"]}


def _one(d: Path, pattern: str) -> dict:
    hits = sorted(d.glob(pattern))
    if len(hits) != 1:
        raise RuntimeError(f"expected one report matching {d}/{pattern}, found {len(hits)}")
    return _json(hits[0])


def classify(src: Path, ws: str) -> dict:
    sid = ws.split("-")[-1]
    wdir = src / "work" / ws
    st, so = _json(wdir / "state.json"), _json(wdir / "signoff" / "signoff.json")
    inforce = _one(wdir / "signoff" / "runs", "signoff-constraints_in_force-*/report.json")
    withp = _one(wdir / "signoff" / "runs", "signoff-with_pending_proposals-*/report.json")
    base = _json(src / "bench" / "baseline" / f"{sid}.signoff.json")["tool_repair"]
    tool = _one(src / "build" / "signoff" / sid / "tool_repair" / "runs", "*/report.json")
    if tool["run_id"] != base["run_id"] or len(_setup(tool)) != base["setup"]["failing_endpoints"]:
        raise RuntimeError(f"{sid}: tool-repair signoff report does not match bench/baseline/{sid}.signoff.json")
    fail = _setup(inforce)
    if len(fail) != so["constraints_in_force"]["setup"]["failing_endpoints"]:
        raise RuntimeError(f"{ws}: signoff report and signoff.json disagree")
    if st["sdc"] != st["sdc_original"]:
        raise RuntimeError(f"{ws}: constraints in force differ from the scenario's (an approved proposal); not handled")

    # the routed design and its extracted parasitics, as kept by the signoff check (copied under ROOT: the tools only see ROOT)
    work = BUILD / "signoff-classes" / ws
    work.mkdir(parents=True, exist_ok=True)
    files = {}
    for k, name in (("netlist", "netlist.v"), ("parasitics", "parasitics.spef")):
        f = work / name
        if not f.exists() or R.sha256(f) != inforce[k]["sha256"]:
            shutil.copyfile(wdir / "signoff" / name, f)
        if R.sha256(f) != inforce[k]["sha256"]:
            raise RuntimeError(f"{ws}: signoff/{name} is not the file the signoff run was timed on")
        files[k] = f
    pend = [ln for p in st["proposals"] if p["status"] == "pending_human_approval" for ln in p["lines"]]
    labels = {r["run_id"]: r for r in st["runs"]}

    def retime(name: str, text: str) -> dict:
        f = work / f"{name}.sdc"
        f.write_text(text)
        return R.run(files["netlist"], f, spef=files["parasitics"], out_root=work / "runs", label=f"classes-{name}", top_paths=3, top=st.get("top", "soc_top"))

    # self-check: re-timing here under the constraints in force reproduces the signoff run's failing endpoints
    again = retime("inforce", (src / st["sdc"]).read_text())
    if _setup(again) != fail:
        raise RuntimeError(f"{ws}: re-timing the kept signoff files does not reproduce the signoff run")

    # (i) explained by a proposal, or by the constraints of a what-if run a constraint finding cites
    why = {e: [] for e in fail}
    passes_p = set(fail) - set(_setup(withp))
    props = [p["id"] for p in st["proposals"] if p["status"] == "pending_human_approval"]
    for e in passes_p:
        why[e].append({"by": "pending proposals", "proposals": props, "run": withp["run_id"]})
    retimed = [{"view": "constraints in force (self-check)", "run_id": again["run_id"], "report": again["report"], "setup_failing": len(_setup(again))}]
    for f in st["findings"]:
        if f["class"] not in ("constraint_bug_protected", "constraint_bug"):
            continue
        for rid in dict.fromkeys(f["evidence"]["runs"]):
            r = labels[rid]
            if not r.get("label", "").startswith("whatif-") or re.match(r"whatif-P\d+", r["label"]):
                continue   # a proposal's own what-if is covered by the with-pending-proposals signoff run
            used = _json(src / r["report"])["sdc"]
            wf = src / used["path"]
            if not wf.exists() or R.sha256(wf) != used["sha256"]:
                retimed.append({"view": f"what-if run {rid}", "skipped": "its constraint file is missing or changed"})
                continue
            text = wf.read_text().rstrip("\n") + "\n" + "".join(ln + "\n" for ln in pend if ln not in wf.read_text())
            rep = retime(f"{f['id']}-{rid.split('-')[-1]}", text)
            ok = set(fail) - set(_setup(rep))
            retimed.append({"view": f"constraints of what-if run {rid} (cited by {f['id']}) + pending proposals", "run_id": rep["run_id"],
                            "report": rep["report"], "setup_failing": len(_setup(rep)), "in_force_failures_that_pass_here": len(ok)})
            for e in ok - passes_p:
                why[e].append({"by": f"{f['class']} finding", "finding": f["id"], "what_if_run": rid, "run": rep["run_id"]})

    # (ii) on a path recorded as an open real violation
    open_ = {e: [] for e in fail}
    fixed = {e: [] for e in fail}
    cache = {}

    def clusters_of(rid):
        if rid not in cache:
            rep = _json(src / labels[rid]["report"])
            cache[rid] = cluster.timing_clusters(rep) if "corners" in rep else []
        return cache[rid]
    for f in st["findings"]:
        if f["class"] != "real_violation":
            continue
        dest = open_ if f["disposition"] in OPEN else fixed
        for e in (f.get("violation") or {}).get("endpoints", []) if (f.get("violation") or {}).get("check") == "setup" else []:
            if e in dest:
                dest[e].append({"finding": f["id"], "disposition": f["disposition"], "rule": "listed in violation.endpoints"})
        for rid in dict.fromkeys(f["evidence"]["runs"]):
            for c in clusters_of(rid):
                if c["check"] != "setup" or (f["clusters"] and c["id"] not in f["clusters"]):
                    continue
                for p in c["_paths"]:
                    if p["endpoint"] in dest and not any(x["finding"] == f["id"] for x in dest[p["endpoint"]]):
                        dest[p["endpoint"]].append({"finding": f["id"], "disposition": f["disposition"], "run": rid, "cluster": c["id"],
                                                    "rule": "fails in a cited run, in a cluster the finding names" if f["clusters"] else
                                                            "weaker: the finding names no cluster; fails in a cited run"})

    est = _setup(_json(src / labels[st["current"]["run_id"]]["report"]))
    tfail = _setup(tool)
    text = {f["id"]: " ".join([f["title"], f["subject"], f["explanation"]]) for f in st["findings"]}
    rows = []
    for e, s in sorted(fail.items(), key=lambda x: x[1]):
        cls = "i" if why[e] else "ii" if open_[e] else "iii"
        row = {"endpoint": e, "slack_ns": s, "class": cls, "failed_in_last_estimate_run": e in est, "estimate_slack_ns": est.get(e),
               "fails_in_tool_repair_too": e in tfail, "tool_repair_slack_ns": tfail.get(e)}
        if cls == "i":
            row["explained_by"] = why[e]
        elif cls == "ii":
            row["open_findings"] = open_[e]
            row["register_named_in_finding_text"] = any(cluster.stem(e).split(".")[-1] in text[x["finding"]] for x in open_[e])
        else:
            row["recorded_as_eco_fixed"] = fixed[e]
        rows.append(row)
    n = lambda k: sum(r["class"] == k for r in rows)
    iii = [r for r in rows if r["class"] == "iii"]
    try:
        fw = _json(src / "build" / f"score-{ws}.json")["summary"]["false_waivers"]
    except (OSError, KeyError):
        fw = None
    res = {"workspace": ws, "scenario": sid,
           "tool_repair": {"run_id": tool["run_id"], "setup_failing_endpoints": len(tfail), "setup_wns_ns": tool["corners"]["ss"]["setup"]["wns_ns"]},
           "loop": {"run_id": inforce["run_id"], "setup_failing_endpoints": len(fail), "setup_wns_ns": inforce["corners"]["ss"]["setup"]["wns_ns"],
                    "with_pending_proposals_run_id": withp["run_id"], "with_pending_proposals_failing": len(_setup(withp)),
                    "estimate_run_id": st["current"]["run_id"], "estimate_failing": len(est)},
           "classes": {"i_explained_by_own_constraint_findings": n("i"),
                       "i_by_pending_proposals": sum(r["class"] == "i" and r["explained_by"][0]["by"] == "pending proposals" for r in rows),
                       "i_by_protected_or_other_constraint_finding_only": sum(r["class"] == "i" and r["explained_by"][0]["by"] != "pending proposals" for r in rows),
                       "ii_open_real_violation": n("ii"),
                       "ii_by_the_weaker_rule_only": sum(r["class"] == "ii" and all(x["rule"].startswith("weaker") for x in r["open_findings"]) for r in rows),
                       "ii_register_not_named_in_finding_text": sum(r["class"] == "ii" and not r["register_named_in_finding_text"] for r in rows),
                       "iii_unexplained": n("iii"),
                       "iii_passed_in_last_estimate_run": sum(not r["failed_in_last_estimate_run"] for r in iii),
                       "iii_covered_by_an_eco_fixed_finding": sum(bool(r["recorded_as_eco_fixed"]) for r in iii),
                       "iii_fails_in_tool_repair_too": sum(r["fails_in_tool_repair_too"] for r in iii),
                       "iii_worst_slack_ns": min((r["slack_ns"] for r in iii), default=None)},
           "tool_repair_endpoints_also_failing_in_loop": len(set(tfail) & set(fail)),
           "scorer_false_waivers": fw, "retiming_runs": retimed, "endpoints": rows}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"{ws}.json").write_text(json.dumps(res, indent=1))
    return res


def summary(results: list) -> str:
    head = ["scenario", "tool repair", "loop", "(i) own constraint finding", "of which proposals", "(ii) open real violation", "(iii) unexplained",
            "(iii) passed in estimate", "(iii) worst slack ns", "loop > tool"]
    lines = ["# Setup endpoints failing after extraction: OpenROAD repair vs the loop, by class", "",
             "Built by `bench/signoff_classes.py`; classes are defined in its docstring. Per-endpoint detail and run ids: `<workspace>.json` beside this file.", "",
             "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    tot = [0] * 6
    for r in results:
        c, t, l = r["classes"], r["tool_repair"]["setup_failing_endpoints"], r["loop"]["setup_failing_endpoints"]
        vals = [t, l, c["i_explained_by_own_constraint_findings"], c["i_by_pending_proposals"], c["ii_open_real_violation"], c["iii_unexplained"]]
        tot = [a + b for a, b in zip(tot, vals)]
        lines.append(f"| {r['scenario']} | " + " | ".join(map(str, vals)) + f" | {c['iii_passed_in_last_estimate_run']} | "
                     f"{'' if c['iii_worst_slack_ns'] is None else c['iii_worst_slack_ns']} | {'yes' if l > t else ''} |")
    lines.append("| **all** | " + " | ".join(f"**{v}**" for v in tot) + f" | **{sum(r['classes']['iii_passed_in_last_estimate_run'] for r in results)}** | | "
                 f"**{sum(r['loop']['setup_failing_endpoints'] > r['tool_repair']['setup_failing_endpoints'] for r in results)}** |")
    return "\n".join(lines) + "\n"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--src", default=str(ROOT), help="checkout that holds work/, build/signoff and bench/baseline (read only)")
    ap.add_argument("--prefix", default="v6-")
    ap.add_argument("--jobs", type=int, default=4)
    a = ap.parse_args()
    src = Path(a.src).resolve()
    wss = sorted(p.parent.parent.name for p in (src / "work").glob(f"{a.prefix}*/signoff/signoff.json"))
    order = {"s": 0, "t": 1, "a": 2}
    wss.sort(key=lambda w: (order.get(w.split("-")[-1][0], 9), w))
    with ThreadPoolExecutor(a.jobs) as ex:
        results = list(ex.map(lambda w: classify(src, w), wss))
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps([{k: r[k] for k in ("workspace", "scenario", "tool_repair", "loop", "classes", "scorer_false_waivers")} for r in results], indent=1))
    (OUT / "summary.md").write_text(summary(results))
    print(summary(results))


if __name__ == "__main__":
    main()
