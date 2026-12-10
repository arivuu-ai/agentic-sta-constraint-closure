"""Signoff check (detailed route + extracted parasitics) of a scenario's two baselines:
the design as given and after OpenROAD's repair. NOT readable by the agent under test.
Usage: python -m bench.signoff_baseline s03 [threads]"""
import json
import sys

from sta_loop import phys
from sta_loop import run as R
from sta_loop.paths import BUILD, ROOT

from . import seed as S


def main(sid: str, threads: int = 8):
    scn = S.SCEN / sid
    top = json.loads((scn / "scenario.json").read_text())["top"]
    res = {"scenario": sid}
    for name, db in (("as_given", scn / "design.odb"), ("tool_repair", BUILD / "repair" / sid / "design.odb")):
        out = BUILD / "signoff" / sid / name
        ph = phys.signoff(db, scn / "constraints.sdc", out, threads)
        rep = R.run(ROOT / ph["netlist"], scn / "constraints.sdc", spef=ROOT / ph["spef"], out_root=out / "runs", label=f"signoff-{sid}-{name}", top_paths=3, top=top)
        res[name] = R.headline(rep) | {"route_drc_violations": ph["route_drc_violations"]}
        for f in ("design.odb",):
            (out / f).unlink(missing_ok=True)
    (S.BASE / f"{sid}.signoff.json").write_text(json.dumps(res, indent=1))
    print(json.dumps({sid: {k: [v["setup"]["wns_ns"], v["setup"]["failing_endpoints"], v["hold"]["failing_endpoints"],
                                v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"]] for k, v in res.items() if k != "scenario"}}))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 8)
