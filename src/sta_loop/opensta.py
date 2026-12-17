"""The only module that knows how the EDA tools (OpenSTA, OpenROAD) are launched.

One container per call and nothing kept between calls: every run reads Liberty, netlist, SDC and parasitics
afresh, so no run can see another run's constraints. The corners of a run are launched side by side
(run.side_by_side), which is where the wall-clock of a measurement was cut.

A long-lived OpenSTA session was measured and not built. One corner of the picorv32 design takes about 1.1 s:
container and process start 0.25 s, Liberty 0.18 s, netlist + link 0.03 s, SDC 0.005 s, SPEF 0.23 s, timing
update 0.33 s, reports 0.06 s. A live process reset with `sta::clear_sta` gave identical report files for a second
SDC in 0.7 s, so a session saves at most 0.4 s per corner, only when the same netlist is measured again, and only
if a daemon outlives each CLI command. This OpenSTA has no command that resets constraints alone, and Tcl
variables set by one SDC stay visible to the next. Not worth a shared, stateful process.
"""
import os
import subprocess
import uuid
from pathlib import Path

from .paths import ROOT, rel

IMAGE = os.environ.get("STA_LOOP_IMAGE", "openroad/opensta@sha256:796803fdcc90e345cf6dde4dabb22aeb395b2a4f22794aaa190131e4c21ef23d")
STA_BIN = "/OpenSTA/build/sta"


class OpenSTAError(RuntimeError):
    pass


def container_name() -> str:
    """Every container gets a name, so that it can be stopped when the call that started it gives up on it."""
    return f"sta-loop-{os.getpid()}-{uuid.uuid4().hex[:12]}"


def kill(name: str):
    """Stop and remove a container by name (no error if it is gone already). Killing the docker CLI on a timeout does
    not stop the container it started: measured, an OpenROAD run left this way kept running for its full length."""
    try:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True, text=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        pass


def launch(cmd: list[str], name: str, timeout: int) -> subprocess.CompletedProcess:
    """subprocess.run of a `docker run --name <name>` command; on a timeout (or any interruption) the container is killed."""
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except BaseException:
        kill(name)
        raise


def docker_cmd(script: Path, name: str | None = None) -> list[str]:
    return [
        "docker", "run", "--rm", *(["--name", name] if name else []),
        "--user", f"{os.getuid()}:{os.getgid()}",
        "-v", f"{ROOT}:/work", "-w", "/work",
        "--entrypoint", STA_BIN, IMAGE,
        "-no_init", "-no_splash", "-exit", rel(script),
    ]


def run_tcl(script: Path, log: Path, timeout: int = 900) -> str:
    """Run a Tcl script in OpenSTA, write the full log, return it. Raises on any Tcl error."""
    name = container_name()
    try:
        proc = launch(docker_cmd(script, name), name, timeout)
    except subprocess.TimeoutExpired:
        log.write_text(f"@@TIMEOUT: OpenSTA did not finish within {timeout} s; container {name} was killed\n")
        raise OpenSTAError(f"OpenSTA did not finish within {timeout} s, see {log}") from None
    out = proc.stdout + proc.stderr
    log.write_text(out)
    errors = [ln for ln in out.splitlines() if ln.startswith("Error")]
    if proc.returncode != 0 or errors:
        raise OpenSTAError(f"OpenSTA failed (exit {proc.returncode}), see {log}:\n" + "\n".join(errors[:10]))
    return out


ORFS_IMAGE = os.environ.get("STA_LOOP_ORFS_IMAGE", "openroad/orfs@sha256:be5461e2aef206922b50193c3535e5812fd91677cacd758efebec71072d9e094")
OPENROAD_BIN = "/OpenROAD-flow-scripts/tools/install/OpenROAD/bin/openroad"


def run_openroad(script: Path, log: Path, env: dict[str, str], timeout: int = 3600) -> str:
    """Run a Tcl script in OpenROAD (place and route, repair). Raises on any error."""
    name = container_name()
    cmd = ["docker", "run", "--rm", "--name", name, "--user", f"{os.getuid()}:{os.getgid()}",
           "-v", f"{ROOT}:/work", "-w", "/work", "-e", "HOME=/tmp"]
    for k, v in env.items():
        cmd += ["-e", f"{k}={v}"]
    cmd += ["--entrypoint", OPENROAD_BIN, ORFS_IMAGE, "-no_init", "-no_splash", "-exit", rel(script)]
    try:
        proc = launch(cmd, name, timeout)
    except subprocess.TimeoutExpired:
        log.write_text(f"@@TIMEOUT: OpenROAD did not finish within {timeout} s; container {name} was killed\n")
        raise OpenSTAError(f"OpenROAD did not finish within {timeout} s (container killed), see {log}") from None
    out = proc.stdout + proc.stderr
    log.write_text(out)
    errors = [ln for ln in out.splitlines() if ln.startswith(("[ERROR", "Error"))]
    if proc.returncode != 0 or errors or "@@PNR DONE" not in out:
        raise OpenSTAError(f"OpenROAD failed (exit {proc.returncode}), see {log}:\n" + "\n".join(errors[:10]))
    return out
