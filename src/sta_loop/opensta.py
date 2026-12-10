"""The only module that knows how the EDA tools (OpenSTA, OpenROAD) are launched.

Today: one container per call. A persistent session can replace `run_tcl` later
without changing callers.
"""
import os
import subprocess
from pathlib import Path

from .paths import ROOT, rel

IMAGE = os.environ.get("STA_LOOP_IMAGE", "openroad/opensta:latest")
STA_BIN = "/OpenSTA/build/sta"


class OpenSTAError(RuntimeError):
    pass


def docker_cmd(script: Path) -> list[str]:
    return [
        "docker", "run", "--rm",
        "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{ROOT}:/work", "-w", "/work",
        "--entrypoint", STA_BIN, IMAGE,
        "-no_init", "-no_splash", "-exit", rel(script),
    ]


def run_tcl(script: Path, log: Path, timeout: int = 900) -> str:
    """Run a Tcl script in OpenSTA, write the full log, return it. Raises on any Tcl error."""
    cmd = docker_cmd(script)
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = proc.stdout + proc.stderr
    log.write_text(out)
    errors = [ln for ln in out.splitlines() if ln.startswith("Error")]
    if proc.returncode != 0 or errors:
        raise OpenSTAError(f"OpenSTA failed (exit {proc.returncode}), see {log}:\n" + "\n".join(errors[:10]))
    return out


ORFS_IMAGE = os.environ.get("STA_LOOP_ORFS_IMAGE", "openroad/orfs:latest")
OPENROAD_BIN = "/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad"


def run_openroad(script: Path, log: Path, env: dict[str, str], timeout: int = 3600) -> str:
    """Run a Tcl script in OpenROAD (place and route, repair). Raises on any error."""
    cmd = ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}",
           "-v", f"{ROOT}:/work", "-w", "/work", "-e", "HOME=/tmp"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += ["--entrypoint", OPENROAD_BIN, ORFS_IMAGE, "-no_init", "-no_splash", "-exit", rel(script)]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    out = proc.stdout + proc.stderr
    log.write_text(out)
    errors = [ln for ln in out.splitlines() if ln.startswith(("[ERROR", "Error"))]
    if proc.returncode != 0 or errors or "@@PNR DONE" not in out:
        raise OpenSTAError(f"OpenROAD failed (exit {proc.returncode}), see {log}:\n" + "\n".join(errors[:10]))
    return out
