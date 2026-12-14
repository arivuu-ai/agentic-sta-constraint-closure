"""Stage-by-stage path of one endpoint under the inputs of a recorded run (the current run or a what-if run).

A path that an exception in force hides (a false path removes it, a multicycle relaxes it) is not in the violator list
of the current run, so `path --cluster` cannot show it. Under a what-if run it is visible: if the endpoint fails there,
its path is read from that run's report; if it does not fail there (or the caller asks for the other check), one OpenSTA
query is made with exactly the netlist, parasitics and constraints of that run and recorded as a run of its own.
Analysis only: nothing is applied or proposed, and every number is read from OpenSTA output.
"""
import json
import time

from . import netlist as N, opensta, run as R, ws as W
from .paths import CORNERS, HOLD_CORNER, ROOT, SETUP_CORNER, rel

CORNER = {"setup": SETUP_CORNER, "hold": HOLD_CORNER}
DELAY = {"setup": "max", "hold": "min"}


def full_report(st: dict, run_id: str | None) -> dict:
    """The report of a timing run of the whole design (not of a path query)."""
    rep = W.report_of(st, run_id)
    if "corners" not in rep:
        raise W.WsError(f"run {rep['run_id']} is a path query (one endpoint); give the id of a timing run, e.g. the run id a `whatif` printed")
    return rep


def design_of(st: dict, rep: dict) -> dict:
    same = rep["netlist"]["sha256"] == R.sha256(ROOT / st["current"]["netlist"])
    return {"netlist": rep["netlist"]["path"], "constraints": rep["sdc"]["path"], "is_design_in_force": same} | (
        {} if same else {"note": "this run was made on an earlier design revision; run the `whatif` again to see the path on the design in force"})


def _inputs(rep: dict) -> dict:
    """The files a recorded run was measured on, checked to be unchanged since."""
    files = {"netlist": rep["netlist"], "sdc": rep["sdc"], "spef": rep.get("parasitics", {})}
    for k, f in files.items():
        if not f.get("path"):
            raise W.WsError(f"run {rep['run_id']} records no {k} file")
        if not (ROOT / f["path"]).exists() or R.sha256(ROOT / f["path"]) != f["sha256"]:
            raise W.WsError(f"{f['path']} is missing or has changed since run {rep['run_id']}; make the `whatif` run again")
    return {k: ROOT / f["path"] for k, f in files.items()}


def query(ws, st: dict, rep: dict, endpoint: str, check: str) -> dict:
    """One OpenSTA query: the worst `check` path to `endpoint` under the inputs of run `rep`. Registered as a run."""
    f = _inputs(rep)
    nl = N.read(f["netlist"])
    inst, _, pin = endpoint.partition("/")
    if pin:
        if inst not in nl.insts or pin not in nl.insts[inst][1]:
            raise W.WsError(f"no pin {endpoint} in the netlist of run {rep['run_id']}; name an endpoint as the tool prints it, e.g. some_reg/D")
        obj = f"[get_pins {{{endpoint}}}]"
    else:
        if nl.ports.get(endpoint) != "output":
            raise W.WsError(f"{endpoint} is neither a cell pin (instance/pin) nor an output port of the netlist of run {rep['run_id']}")
        obj = f"[get_ports {{{endpoint}}}]"
    corner, top = CORNER[check], rep.get("top") or st.get("top", "soc_top")
    run_id = f"path-{check}-{time.strftime('%Y%m%dT%H%M%S')}-{rep['netlist']['sha256'][:6]}{rep['sdc']['sha256'][:6]}"
    base, n = run_id, 1
    while (W.path(ws) / "runs" / run_id).exists():   # two queries on the same inputs within one second
        n += 1
        run_id = f"{base}-{n}"
    out = W.path(ws) / "runs" / run_id / corner
    out.mkdir(parents=True)
    (out / "run.tcl").write_text("\n".join([
        f"read_liberty {rel(CORNERS[corner])}", f"read_verilog {rel(f['netlist'])}", f"link_design {top}", f"read_sdc {rel(f['sdc'])}",
        f"read_spef {rel(f['spef'])}",
        f"report_checks -path_delay {DELAY[check]} -to {obj} -group_path_count 1 -format json -digits 6 > {rel(out)}/path.json",
        'puts "@@DONE"', ""]))
    log = opensta.run_tcl(out / "run.tcl", out / "sta.log")
    if "@@DONE" not in log:
        raise R.ParseError(f"OpenSTA did not reach the end of {out / 'run.tcl'}")
    warnings = [ln for ln in log.splitlines() if ln.startswith("Warning") and not ln.startswith(f"Warning: {rel(CORNERS[corner])}")]
    paths = sorted((R.parse_path(c, True) for c in R.load_checks(out / "path.json", warnings)), key=lambda p: p["slack_ns"])
    report = {"run_id": run_id, "kind": "path_query", "inputs_of_run": rep["run_id"], "check": check, "corner": corner, "endpoint": endpoint,
              "tool": {"name": "OpenSTA", "version": R.tool_version(), "image": opensta.IMAGE}, "top": top,
              "netlist": rep["netlist"], "sdc": rep["sdc"], "parasitics": rep["parasitics"],
              "lib": {"path": rel(CORNERS[corner]), "sha256": R.sha256(CORNERS[corner])},
              "commands": rel(out / "run.tcl"), "log": rel(out / "sta.log"), "warnings": warnings, "paths": paths}
    (out.parent / "report.json").write_text(json.dumps(report, indent=1))
    st.setdefault("runs", []).append({"run_id": run_id, "report": rel(out.parent / "report.json"), "label": "path-query"})
    W.save(ws, st)
    return report


def endpoint_path(ws, st: dict, rep: dict, endpoint: str, check: str) -> dict:
    """-> {run_id, source, path | None}. From the run's own report when the endpoint fails there, else from one query."""
    hit = next((p for p in rep["corners"][CORNER[check]]["violators"][check] if p["endpoint"] == endpoint and p.get("stages")), None)
    if hit:
        return {"run_id": rep["run_id"], "source": f"the {check} violator list of run {rep['run_id']}", "path": hit}
    q = query(ws, st, rep, endpoint, check)
    res = {"run_id": q["run_id"], "source": f"one OpenSTA query with the netlist, parasitics and constraints of run {rep['run_id']} "
                                             f"(the endpoint does not fail {check} there)", "log": q["log"],
           "path": q["paths"][0] if q["paths"] else None}
    if not q["paths"]:
        res["note"] = (f"OpenSTA reports no constrained {check} path to {endpoint} under these constraints: every path to it is removed "
                       "(false path, clock groups, case analysis, disabled arc) or it is not a timing endpoint")
    return res
