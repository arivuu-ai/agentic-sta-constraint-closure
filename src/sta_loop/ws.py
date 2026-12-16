"""Workspace: the loop's state for one scenario, under work/<name>/.

state.json records the design files currently in force, every OpenSTA run,
every ECO attempt, proof, proposal and finding. Scenario files are never edited.
"""
import json
import time
from pathlib import Path

from . import run as R
from .paths import ROOT, rel

WORK = ROOT / "work"


class WsError(RuntimeError):
    pass


def path(ws) -> Path:
    p = Path(ws)
    return p if p.is_absolute() else (ROOT / p if (ROOT / p).exists() or str(ws).startswith("work") else WORK / p)


def load(ws) -> dict:
    f = path(ws) / "state.json"
    if not f.exists():
        raise WsError(f"no workspace at {path(ws)}; run `sta-loop init --scenario <dir>` first")
    return json.loads(f.read_text())


def save(ws, st: dict):
    (path(ws) / "state.json").write_text(json.dumps(st, indent=1))


def sta(ws, st: dict, files: dict, sdc: Path, label: str) -> dict:
    """Run OpenSTA on `files` and register the run in the workspace."""
    rep = R.run(ROOT / files["netlist"], sdc, spef=ROOT / files["spef"], out_root=path(ws) / "runs",
                label=label, top_paths=3, viol_stages=True, top=st.get("top", "soc_top"), guard=True, guard_nets=guard_nets(st),
                extracted=routed(files))
    st.setdefault("runs", []).append({"run_id": rep["run_id"], "report": rep["report"], "label": label})
    return rep


def routed(files: dict) -> bool:
    """The files are a detail-routed design with extracted parasitics (routed ECO mode, see routed.py)."""
    return files.get("parasitics") == "extracted"


def guard_nets(st: dict) -> dict | None:
    """Per-net guard-band factors measured by this workspace's signoffs (signoff.py); None before the first one."""
    cal = st.get("guard_calibration")
    if not cal:
        return None
    from . import signoff
    d = json.loads((ROOT / cal["file"]).read_text())
    return d | {"file": cal["file"], "nets": signoff.factors(d)}


def report_of(st: dict, run_id: str | None = None) -> dict:
    rid = run_id or st["current"]["run_id"]
    for r in st["runs"]:
        if r["run_id"] == rid:
            return json.loads((ROOT / r["report"]).read_text())
    raise WsError(f"run {rid} is not a run of this workspace")


def init(scenario: Path, ws=None) -> dict:
    scenario = Path(scenario).resolve()
    meta = json.loads((scenario / "scenario.json").read_text())
    ws = path(ws or meta["scenario"])
    if (ws / "state.json").exists():
        raise WsError(f"workspace {ws} already exists")
    ws.mkdir(parents=True)
    files = {"netlist": rel(scenario / meta["netlist"]), "spef": rel(scenario / meta["spef"]), "db": rel(scenario / meta["db"])}
    st = {
        "workspace": rel(ws), "scenario": rel(scenario), "top": meta["top"], "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "rtl": meta["rtl"], "parameters": meta.get("parameters", {}), "intent": rel(scenario / meta["intent"]),
        "sdc_original": rel(scenario / meta["sdc"]), "sdc": rel(scenario / meta["sdc"]),
        "runs": [], "eco": [], "proofs": [], "proposals": [], "findings": [],
    }
    rep = sta(ws, st, files, ROOT / st["sdc"], "init")
    st["current"] = files | {"seq": 0, "run_id": rep["run_id"]}
    st["baseline"] = dict(st["current"])
    save(ws, st)
    return st


def headline(st: dict, run_id: str | None = None) -> dict:
    return R.headline(report_of(st, run_id))
