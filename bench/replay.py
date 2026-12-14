"""Replay a finished workspace's recorded steps on the current code. Benchmark side; NOT readable by the agent under test.

    python -m bench.replay <source workspace> <new workspace>

A new workspace is made from the same scenario. The source's what-if runs, proposals, ECO patches (each as it was
SUBMITTED: eco/E0x/ops.json) and findings are repeated in their recorded order, with every cited id mapped to the id
the replay produced. Proof records are copied (they are about the RTL and the scenario's netlist, not about the code
under test). An operation naming something that does not exist in the replayed design (because an earlier patch
ended differently) is dropped from its patch and counted.
"""
import json
import re
import shutil
import sys
import time

from sta_loop import eco as E, ledger as L, netlist as N, sdc as S, view as V, ws as W
from sta_loop.paths import ROOT

_T = re.compile(r"-(\d{8}T\d{6})-")


def _when(run_id: str) -> str:
    t = _T.search(run_id).group(1)
    return f"{t[:4]}-{t[4:6]}-{t[6:11]}:{t[11:13]}:{t[13:15]}"


def _exists(op: dict, nl: N.Netlist) -> bool:
    if op["op"] == "resize":
        return op["instance"] in nl.insts
    if op["op"] == "hold_delay":
        return op["pin"].rpartition("/")[0] in nl.insts
    return op["net"] in nl.driver


def replay(src: str, dst: str) -> dict:
    a = W.load(src)
    st = W.init(ROOT / a["scenario"], dst)
    dst_dir = W.path(dst)
    shutil.copytree(W.path(src) / "proofs", dst_dir / "proofs", dirs_exist_ok=True)
    st["proofs"] = [p | {"result": p["result"].replace(a["workspace"], st["workspace"], 1)} for p in a["proofs"]]
    W.save(dst, st)

    events, seen = [], set()
    for r in a["runs"]:
        lab = r["label"]
        if lab.startswith("whatif-P"):
            events.append((_when(r["run_id"]), 0, "propose", next(p for p in a["proposals"] if p["what_if"]["run_id"] == r["run_id"])))
        elif lab.startswith("whatif-"):
            events.append((_when(r["run_id"]), 0, "whatif", r))
        elif lab.startswith("eco-E") and lab[4:7] not in seen:
            seen.add(lab[4:7])
            events.append((_when(r["run_id"]), 1, "eco", next(e for e in a["eco"] if e["id"] == lab[4:7])))
    events += [(f["time"], 2, "finding", f) for f in a["findings"]]
    runs, ecos, props, log = {a["baseline"]["run_id"]: st["baseline"]["run_id"]}, {}, {}, []
    labels = {r["run_id"]: r["label"] for r in a["runs"]}
    for _, _, kind, x in sorted(events, key=lambda e: e[:2]):
        st = W.load(dst)
        if kind == "whatif":
            ch = V._change(a, x["run_id"])
            res = S.whatif(dst, st, drop=[e["line"] for e in ch["dropped"]], replace=[(e["line"], t) for e, t in ch["replaced"]], add=ch["added"])
            runs[x["run_id"]] = res["run_id"]
            log.append({"whatif": x["run_id"], "as": res["run_id"]})
        elif kind == "propose":
            res = S.propose(dst, st, x["kind"], x["proof"], x["reason"])
            props[x["id"]], runs[x["what_if"]["run_id"]] = res["id"], res["what_if"]["run_id"]
            log.append({"proposal": x["id"], "as": res["id"], "lines": res["lines"]})
        elif kind == "eco":
            ops = json.loads((W.path(src) / "eco" / x["id"] / "ops.json").read_text())
            nl = N.read(ROOT / st["current"]["netlist"])
            gone = [o for o in ops if not _exists(o, nl)]
            row = {"eco": x["id"], "submitted": len(ops), "names_not_in_replayed_design": len(gone), "original_accepted": x["accepted"],
                   "original_applied_operations": x["operations"]}
            try:
                res = E.apply(dst, st, [o for o in ops if _exists(o, nl)], x["reason"])
                ecos[x["id"]] = res["id"]
                c = res["constraint_bug_paths"]
                row |= {"as": res["id"], "accepted": res["accepted"], "applied_operations": res["operations"] if res["accepted"] else 0,
                        "left_out_on_constraint_bug_paths": c["left_out_count"], "allowed_marked": c["allowed_marked_count"],
                        "auto_trim_dropped": res["auto_trim"]["dropped_count"], "failed_gates": [k for k, v in res["gates"].items() if not v["pass"]],
                        "guard_band_pins_after": W.headline(W.load(dst)).get("drv_guard_violating_pins")}
            except E.EcoError as err:
                row |= {"refused": str(err)[:400]}
            log.append(row)
            print(json.dumps(row), flush=True)
        else:
            st_runs = {r["label"]: r["run_id"] for r in st["runs"]}
            ev = x["evidence"]
            f = {k: x[k] for k in ("class", "disposition", "title", "subject", "clusters", "explanation")}
            f["evidence"] = {"runs": list(dict.fromkeys(runs.get(r) or st_runs.get(labels.get(r)) or st["current"]["run_id"] for r in ev["runs"])),
                             "proofs": ev["proofs"], "eco": [ecos[i] for i in ev["eco"] if i in ecos], "proposals": [props[i] for i in ev["proposals"] if i in props]}
            if x.get("violation"):
                f["violation"] = {"run": runs.get(x["violation"]["run"], st["current"]["run_id"]), "check": x["violation"]["check"], "endpoints": x["violation"]["endpoints"]}
                f["no_eco_reason"] = x.get("no_eco_reason")
            try:
                res = L.add(dst, st, f)
                log.append({"finding": x["id"], "as": res["id"], "class": x["class"]})
            except L.LedgerError as err:
                log.append({"finding": x["id"], "refused": str(err)[:300]})
            print(json.dumps(log[-1]), flush=True)
    st = W.load(dst)
    out = {"source": a["workspace"], "replay": st["workspace"], "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "steps": log,
           "final": {"source": W.headline(a), "replay": W.headline(st)}}
    (dst_dir / "replay.json").write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    r = replay(sys.argv[1], sys.argv[2])
    print(json.dumps(r["final"], indent=1))
