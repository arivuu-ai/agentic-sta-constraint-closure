"""Second tool baseline for a scenario: OpenROAD's repair on global-route parasitics with margins and delay cells
(designs/picorv32/repair_strong.tcl), then the same signoff check as the other baselines (detailed route + extracted
parasitics, timed under the scenario's constraints as given). NOT readable by the agent under test.
Usage: python -m bench.strong_baseline s03 [threads]   -> bench/baseline/s03.strong.json"""
import json
import sys

from sta_loop import phys
from sta_loop import run as R
from sta_loop.paths import BUILD, ROOT

from . import seed as S


def main(sid: str, threads: int = 8):
    scn = S.SCEN / sid
    top = json.loads((scn / "scenario.json").read_text())["top"]
    sdc = scn / "constraints.sdc"
    fix = phys.repair_strong(scn / "design.odb", sdc, BUILD / "repair_strong" / sid)
    est = R.run(ROOT / fix["netlist"], sdc, spef=ROOT / fix["spef"], out_root=BUILD / "repair_strong" / sid / "runs", label=f"{sid}-strong", top_paths=3, top=top)
    out = BUILD / "signoff" / sid / "tool_repair_strong"
    ph = phys.signoff(ROOT / fix["db"], sdc, out, threads)
    rep = R.run(ROOT / ph["netlist"], sdc, spef=ROOT / ph["spef"], out_root=out / "runs", label=f"signoff-{sid}-tool_repair_strong", top_paths=3, top=top)
    for f in (out / "design.odb", ROOT / fix["db"], BUILD / "repair_strong" / sid / "setup_pass" / "design.odb"):
        f.unlink(missing_ok=True)
    res = {"scenario": sid, "recipe": fix["kind"], "margins": fix["margins"], "area_um2": [fix["area_before"], fix["area_after"]],
           "estimate": R.headline(est), "after_route": R.headline(rep) | {"route_drc_violations": ph["route_drc_violations"]}}
    (S.BASE / f"{sid}.strong.json").write_text(json.dumps(res, indent=1))
    v = res["after_route"]
    print(json.dumps({sid: [v["setup"]["wns_ns"], v["setup"]["failing_endpoints"], v["hold"]["failing_endpoints"],
                            v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"], v["route_drc_violations"]]}))


if __name__ == "__main__":
    main(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 8)
