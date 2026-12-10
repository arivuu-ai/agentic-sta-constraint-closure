"""Yosys synthesis of soc_top to a Sky130 gate-level netlist."""
import subprocess
import sys
from pathlib import Path

from .paths import BUILD, CORNERS, DESIGN, ROOT, rel

SYNTH_PERIOD_PS = 10000  # deliberately unreachable: best-effort delay mapping on every path


def netlist_path(trim_mode: int) -> Path:
    return BUILD / "netlists" / f"soc_top.trim{trim_mode}.v"


def synth(trim_mode: int = 0, force: bool = False) -> Path:
    out = netlist_path(trim_mode)
    if out.exists() and not force:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    script = (DESIGN / "synth.ys.in").read_text()
    for key, val in {
        "@TRIM_MODE@": str(trim_mode),
        "@LIB@": rel(CORNERS["tt"]),
        "@OUT@": rel(out),
        "@PERIOD_PS@": str(SYNTH_PERIOD_PS),
        "@CONSTR@": rel(DESIGN / "abc.constr"),
    }.items():
        script = script.replace(key, val)
    ys = out.with_suffix(".ys")
    ys.write_text(script)
    log = out.with_suffix(".synth.log")
    yosys = Path(sys.executable).parent / "yowasp-yosys"
    proc = subprocess.run([str(yosys), "-q", "-l", rel(log), rel(ys)], cwd=ROOT, capture_output=True, text=True)
    if proc.returncode != 0:
        out.unlink(missing_ok=True)
        raise RuntimeError(f"Yosys failed, see {log}:\n{proc.stdout[-2000:]}{proc.stderr[-2000:]}")
    return out
