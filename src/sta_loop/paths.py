"""Project locations. Everything OpenSTA touches must live under ROOT (it is the Docker mount)."""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD = ROOT / "build"
DESIGN = ROOT / "designs" / "picorv32"
LIB_DIR = ROOT / "designs" / "lib"
TOP = "soc_top"

CORNERS = {
    "ss": LIB_DIR / "sky130_fd_sc_hd__ss_100C_1v60.lib",
    "tt": LIB_DIR / "sky130_fd_sc_hd__tt_025C_1v80.lib",
    "ff": LIB_DIR / "sky130_fd_sc_hd__ff_n40C_1v95.lib",
}
SETUP_CORNER = "ss"
HOLD_CORNER = "ff"


def rel(p) -> str:
    """Path relative to ROOT, as seen inside the container."""
    return str(Path(p).resolve().relative_to(ROOT))
