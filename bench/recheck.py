"""Replay every recorded finding of finished workspaces through the ledger rules as they are now, without changing any
workspace. Benchmark side; NOT readable by the agent under test.

    python -m bench.recheck v8 v8r v9 v10 v11   -> build/recheck-ledger.json

A finding that the current rules would refuse is listed with the reason. Findings recorded before a field existed
(`violation` for eco_fixed and needs_rtl_change) cannot be replayed and are counted apart. A check that needs a new
OpenSTA run (a violation cited from a what-if run) is not made here and is counted as `needs_a_run`."""
import collections
import json
import sys

from sta_loop import ledger, view
from sta_loop.paths import BUILD, ROOT


def main(gens: list[str]) -> dict:
    def no_run(*a, **k):
        raise ledger.LedgerError("NEEDS_A_RUN")
    view._pre = no_run
    n, rows = collections.Counter(), []
    for p in sorted((ROOT / "work").glob("*/state.json")):
        w = p.parent.name
        if w.split("-")[0] not in gens:
            continue
        st = json.loads(p.read_text())
        n["workspaces"] += 1
        for f in st["findings"]:
            k = f"{f['class']}/{f['disposition']}"
            n["findings"] += 1
            if f["disposition"] in ("needs_rtl_change", "eco_fixed") and f["class"] == "real_violation" and not f.get("violation"):
                n["recorded_before_the_endpoint_list_existed"] += 1
                continue
            try:
                ledger._check(st, ledger._as_written(f), None)
                n["accepted"] += 1
            except ledger.LedgerError as e:
                m = str(e)
                if "NEEDS_A_RUN" in m:
                    n["needs_a_run"] += 1
                    continue
                why = ("design-rule 'fixed' with a pin left that a repeater behind the port removes" if "design-rule pin(s) an ECO can fix and 0 route" in m
                       else "design-rule 'partly fixed' recorded before the last routed check showed nothing fixable left" if "record eco_fixed" in m
                       else "design-rule 'fixed' with a route violation left" if "route violation(s); record eco_partial" in m else "other")
                n["refused"] += 1
                n["refused: " + why] += 1
                rows.append({"workspace": w, "finding": f["id"], "claim": k, "why": why, "message": m[:300]})
    out = {"generations": gens, "counts": dict(n), "refused": rows}
    (BUILD / "recheck-ledger.json").write_text(json.dumps(out, indent=1))
    return out


if __name__ == "__main__":
    print(json.dumps(main(sys.argv[1:] or ["v8", "v8r", "v9", "v10", "v11"])["counts"], indent=1))
