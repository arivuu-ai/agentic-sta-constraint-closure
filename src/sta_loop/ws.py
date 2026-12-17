"""Workspace: the loop's state for one scenario, under work/<name>/.

state.json records the design files currently in force, every OpenSTA run,
every ECO attempt, proof, proposal and finding. Scenario files are never edited.
"""
import contextlib
import fcntl
import json
import os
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


# Workspace lock. Two commands at once in one workspace read the same state.json and the later write lost the other's
# record (two proofs got the same id). Every command on a workspace holds an exclusive lock on work/<ws>/.lock while it
# runs; a second command waits at most LOCK_WAIT_S for it and then stops without having read or changed anything,
# naming the command that holds the lock. Short commands therefore run one after the other; a command started while a
# long one (an ECO, a signoff) runs is refused cleanly and can be run again when that one has finished.
LOCK_WAIT_S = 10


class Busy(WsError):
    pass


@contextlib.contextmanager
def lock(ws, command: str, wait: float | None = None):
    wait = LOCK_WAIT_S if wait is None else wait
    d = path(ws)
    if not (d / "state.json").exists():   # no workspace (yet): nothing to protect; the command reports that itself
        yield
        return
    f = open(d / ".lock", "a+")
    try:
        t0 = time.time()
        while True:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.time() - t0 >= wait:
                    f.seek(0)
                    held = f.read().strip() or "another command"
                    raise Busy(f"workspace {rel(d)} is busy: {held}. Commands on one workspace run one at a time; nothing was "
                               f"read or changed. Run this command again when that one has finished (waited {wait:.0f} s)") from None
                time.sleep(0.2)
        f.seek(0)
        f.truncate()
        f.write(f"`{command}` (pid {os.getpid()}) running since {time.strftime('%Y-%m-%dT%H:%M:%S')}\n")
        f.flush()
        yield
    finally:
        f.close()   # closing the file releases the lock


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
