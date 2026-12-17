"""Routability of a global-routed design, and the gate that keeps an ECO from crowding the routing.

Why: the gates of eco.py measure timing and max slew / max capacitance on the global-route estimate. None of them
sees whether the design can still be routed in detail. Buffering a few hundred nets in one or two patches left
designs that the detailed router of `signoff` could not finish cleanly (route DRC violations: shorts and spacing on
met1), while the same scenarios fixed with resizes and repeaters routed with none (docs/results/h3-routability.md).

Measure: a full global route of the design with the settings of signoff.tcl (designs/picorv32/congestion.tcl, a fresh
OpenROAD process, nothing written back), and its usage: routing demand / routing resources over all layers, in percent
(OpenROAD's "Final congestion report", Total row). Global-route overflow is reported too, but it was 0 on every design
measured, the ones that later had 185 route violations included: usage is what moves.

Gate (eco.gate, `routable`): a patch may not take the usage above the usage of the design the workspace started from
plus ROUTE_USAGE_RISE_PCT; a design that is already above that limit may not get a higher usage from a patch.
This is a new gate, added to the others; no other gate changes.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from . import opensta
from .paths import CORNERS, DESIGN, ROOT, SETUP_CORNER, rel

CONGESTION_TCL = DESIGN / "congestion.tcl"
# Chosen from measurements (docs/results/h3-routability.md): global-route usage of a design minus that of the scenario
# it started from, against the route DRC violations of its detailed route (signoff). 44 finished blind runs with 0 route
# violations rose by 0.34 to 1.86 points (OpenROAD's own repair: 0.12 to 0.65); the 5 runs with 29 to 185 violations rose
# by 5.72 to 5.88. Half of one of those patches alone: +2.44 points, 0 violations (h3-t00h). The limit sits above every
# rise measured with a clean route and well below the smallest rise measured with violations.
ROUTE_USAGE_RISE_PCT = 3.0
TOTAL_RE = re.compile(r"^Total\s+(\d+)\s+(\d+)\s+([\d.]+)%\s+(\d+)\s*/\s*(\d+)\s*/\s*(\d+)", re.M)
LAYER_RE = re.compile(r"^(met\d)\s+(\d+)\s+(\d+)\s+([\d.]+)%", re.M)
WL_RE = re.compile(r"Total wirelength: (\d+) um")
HOT = 90.0   # a gcell at or above this usage (percent) is counted as hot (reported, not gated)


def _key(db: Path) -> str:
    h = hashlib.sha256()
    with open(db, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:16]


def parse(log: str, heatmap: Path | None = None) -> dict:
    t = TOTAL_RE.search(log)
    if t is None:
        raise opensta.OpenSTAError("no congestion report in the global-route log")
    res = {"usage_pct": float(t.group(3)), "demand": int(t.group(2)), "resource": int(t.group(1)), "overflow": int(t.group(6)),
           "usage_pct_by_layer": {m.group(1): float(m.group(4)) for m in LAYER_RE.finditer(log)},
           "wirelength_um": int(WL_RE.search(log).group(1)) if WL_RE.search(log) else None}
    if heatmap is not None and Path(heatmap).exists():
        vals = [float(ln.rsplit(",", 1)[1]) for ln in Path(heatmap).read_text().splitlines()[1:] if ln.strip()]
        res["gcells"] = len(vals)
        res[f"gcells_at_or_above_{int(HOT)}pct"] = sum(v >= HOT for v in vals)
    return res


def measure(db: Path, sdc: Path, out: Path) -> dict:
    """Global route of `db` (signoff settings) and its usage. `out` receives the log and the per-gcell usage map."""
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.time()
    log = opensta.run_openroad(CONGESTION_TCL, out / "congestion.log", {"PNR_DB": rel(db), "PNR_SDC": rel(sdc),
                                                                       "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(out)}, timeout=1800)
    res = parse(log, out / "routing_usage.csv")
    return res | {"db": rel(db), "log": rel(out / "congestion.log"), "seconds": round(time.time() - t0, 1),
                  "method": "full global route with the settings of signoff.tcl (congestion.tcl); usage = demand / resources, all layers"}


def of(ws_dir: Path, db: Path, sdc: Path) -> dict:
    """measure(), cached in the workspace by the content of the layout database (a design is measured once)."""
    k = _key(db)
    out = Path(ws_dir) / "routability" / k
    f = out / "routability.json"
    if f.exists():
        return json.loads(f.read_text()) | {"cached": True}
    res = measure(db, sdc, out) | {"key": k}
    f.write_text(json.dumps(res, indent=1))
    return res


def start(ws_dir: Path, st: dict) -> dict:
    """Usage of the design the workspace started from (its baseline), measured once."""
    if "routability_start" not in st:
        st["routability_start"] = of(ws_dir, ROOT / st["baseline"]["db"], ROOT / st["sdc"])
    return st["routability_start"]


def limit(start_usage: float) -> float:
    return round(start_usage + ROUTE_USAGE_RISE_PCT, 2)


def gate(start_: dict, before: dict, after: dict) -> dict:
    """Gate 7. Pass if the usage after the patch is at most the limit, or not above the usage before the patch."""
    lim = limit(start_["usage_pct"])
    u0, u1 = before["usage_pct"], after["usage_pct"]
    hot = f"gcells_at_or_above_{int(HOT)}pct"
    return {"pass": u1 <= lim or u1 <= u0, "usage_pct": [u0, u1], "limit_pct": lim, "start_usage_pct": start_["usage_pct"],
            "rise_allowed_pct": ROUTE_USAGE_RISE_PCT, "overflow": [before["overflow"], after["overflow"]],
            "wirelength_um": [before.get("wirelength_um"), after.get("wirelength_um")],
            hot: [before.get(hot), after.get(hot)], "logs": [before["log"], after["log"]],
            "note": "global-route usage (routing demand / resources, all layers; full global route with the signoff settings). It may not "
                    "exceed the usage of the design the workspace started from plus rise_allowed_pct; a design already above that limit may "
                    "not get a higher usage. Above the limit the detailed route of `signoff` is expected to leave route violations "
                    "(shorts and spacing) that no cell change in a routed ECO removes. Inserted cells (buffer_net, repeater, hold_delay) "
                    "add wires; resizes add none"}


def routed_note() -> dict:
    return {"pass": True, "skipped": "routed ECO: the detailed route itself is measured; its violations are gated in no_new_design_rule_violations"}
