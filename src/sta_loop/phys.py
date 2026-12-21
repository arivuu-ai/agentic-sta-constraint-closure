"""Physical builds in OpenROAD: place + clock tree + global route, and the tool repair baseline.

Outputs of a build directory: netlist.v (post clock tree), parasitics.spef
(global-route estimate), design.odb, pnr.log. Timing is always measured
afterwards by `run.run` in OpenSTA from netlist.v + parasitics.spef.
"""
import hashlib
import json
import re
import time
from pathlib import Path

from . import opensta
from .paths import BUILD, CORNERS, DESIGN, HOLD_CORNER, SETUP_CORNER, rel

PNR_TCL = DESIGN / "pnr.tcl"
REPAIR_TCL = DESIGN / "repair.tcl"
UTIL = 40
TAP_RE = re.compile(r"^\s*sky130_fd_sc_hd__tapvpwrvgnd_1 \S+ \(\);\n", re.M)
AREA_RE = re.compile(r"^Design area (\d+) um\^2 (\d+)% utilization\.$", re.M)


def _key(*paths: Path, extra: str = "") -> str:
    h = hashlib.sha256(extra.encode())
    for p in paths:
        h.update(Path(p).read_bytes())
    return h.hexdigest()[:16]


def _areas(log: str) -> list[dict]:
    return [{"area_um2": int(a), "utilization_pct": int(u)} for a, u in AREA_RE.findall(log)]


def _finish(out: Path, meta: dict) -> dict:
    # Tap cells are physical-only (no Liberty model, no pins): drop them from the timing netlist.
    v = out / "netlist.v"
    text, n = TAP_RE.subn("", v.read_text())
    v.write_text(text)
    meta["tap_cells_removed_from_netlist"] = n
    meta |= {"netlist": rel(out / "netlist.v"), "spef": rel(out / "parasitics.spef"),
             "db": rel(out / "design.odb"), "log": rel(out / "pnr.log")}
    (out / "phys.json").write_text(json.dumps(meta, indent=1))
    return meta


def build(netlist: Path, sdc: Path, out_root: Path = BUILD / "phys", top: str = "soc_top") -> dict:
    """Place and route `netlist`. Cached on netlist + clock-defining SDC + script."""
    key = _key(netlist, sdc, PNR_TCL, extra=f"util{UTIL}")
    out = Path(out_root) / key
    if (out / "phys.json").exists():
        return json.loads((out / "phys.json").read_text())
    out.mkdir(parents=True, exist_ok=True)
    log = opensta.run_openroad(PNR_TCL, out / "pnr.log", {
        "PNR_NETLIST": rel(netlist), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]),
        "PNR_OUT": rel(out), "PNR_UTIL": str(UTIL), "PNR_TOP": top})
    return _finish(out, {"kind": "place_cts_groute", "key": key, "source_netlist": rel(netlist), "design": _areas(log)[-1]})


def repair(db: Path, sdc: Path, out: Path) -> dict:
    """OpenROAD repair_design + repair_timing on a placed design, using `sdc` as given."""
    p1 = out / "setup_pass"
    p1.mkdir(parents=True, exist_ok=True)
    log1 = opensta.run_openroad(REPAIR_TCL, p1 / "pnr.log", {"PNR_REPAIR": "setup",
        "PNR_DB": rel(db), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(p1)})
    log2 = opensta.run_openroad(REPAIR_TCL, out / "pnr.log", {"PNR_REPAIR": "hold",
        "PNR_DB": rel(p1 / "design.odb"), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[HOLD_CORNER]), "PNR_OUT": rel(out)})
    notes = [ln for ln in (log1 + log2).splitlines() if ln.startswith(("[INFO RSZ", "[WARNING RSZ"))]
    return _finish(out, {"kind": "repair_design + repair_timing -setup (setup corner), then repair_timing -hold (hold corner)",
                         "source_db": rel(db), "area_before": _areas(log1)[0], "area_after": _areas(log2)[-1], "resizer_log": notes})


REPAIR_STRONG_TCL = DESIGN / "repair_strong.tcl"
STRONG = {"REPAIR_SETUP_MARGIN": "0.3", "REPAIR_HOLD_MARGIN": "0.04", "REPAIR_DRV_MARGIN": "20"}   # ns, ns (= run.HOLD_ROUTE_MARGIN_NS), percent


def repair_strong(db: Path, sdc: Path, out: Path) -> dict:
    """The second tool baseline (repair_strong.tcl): the same repair on global-route parasitics, with margins and delay cells."""
    p1 = out / "setup_pass"
    p1.mkdir(parents=True, exist_ok=True)
    log1 = opensta.run_openroad(REPAIR_STRONG_TCL, p1 / "pnr.log", STRONG | {"PNR_REPAIR": "setup",
        "PNR_DB": rel(db), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(p1)})
    log2 = opensta.run_openroad(REPAIR_STRONG_TCL, out / "pnr.log", STRONG | {"PNR_REPAIR": "hold",
        "PNR_DB": rel(p1 / "design.odb"), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[HOLD_CORNER]), "PNR_OUT": rel(out)})
    notes = [ln for ln in (log1 + log2).splitlines() if ln.startswith(("[INFO RSZ", "[WARNING RSZ"))]
    return _finish(out, {"kind": "repair_design with margins + two rounds of repair_timing -setup with margin (setup corner), then repair_timing "
                                 "-hold with margin, delay cells allowed (hold corner); all on global-route parasitics",
                         "margins": STRONG, "source_db": rel(db), "area_before": _areas(log1)[0], "area_after": _areas(log2)[-1], "resizer_log": notes})


ECO_TCL = DESIGN / "eco.tcl"


class Unresolved(opensta.OpenSTAError):
    """The tool could not find a cell, net or pin a patch names. Found before any edit: nothing was changed."""


OVER_RE = re.compile(r"^@@ECO OVER_LIMIT resize (\S+): (\S+) \| (\w+)$", re.M)


def eco(db: Path, sdc: Path, ops_tcl: Path, out: Path, tag: str, hold: str = "none", pre_drv: dict | None = None, guard_scale: float = 1.0) -> dict:
    """Apply listed resize / buffer operations to a placed design, legalize and re-route.
    hold="all": cells the patch does not resize are not moved by legalization.
    pre_drv {"plain": nets, "guard": nets}: the nets that already violate a design rule in each view. When given, the run
    checks design rules itself once the patch is routed (see eco.tcl). If resizes are on or load a net that was clean
    and violates, nothing is written and the result is {"stopped": True, "over_limit": [{instance, net, view}]}."""
    out.mkdir(parents=True, exist_ok=True)
    env = {"PNR_DB": rel(db), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(out),
           "ECO_OPS": rel(ops_tcl), "ECO_TAG": tag, "ECO_HOLD": hold}
    if pre_drv is not None:
        (out / "pre_drv.txt").write_text("".join(f"{v} {{{n}}}\n" for v in ("plain", "guard") for n in sorted(pre_drv[v])))
        env |= {"ECO_PRE_DRV": rel(out / "pre_drv.txt"), "ECO_GUARD": str(guard_scale)}
    log = opensta.run_openroad(ECO_TCL, out / "pnr.log", env)
    bad = [ln[18:] for ln in log.splitlines() if ln.startswith("@@ECO UNRESOLVED ")]
    if bad:
        raise Unresolved("; ".join(bad[:20]) + (f" .. ({len(bad)} in all)" if len(bad) > 20 else ""))
    over = [{"instance": i, "net": n, "view": v} for i, n, v in OVER_RE.findall(log)]
    if "@@PNR STOPPED" in log:
        return {"stopped": True, "over_limit": over, "log": rel(out / "pnr.log")}
    areas = _areas(log)
    return _finish(out, {"kind": "eco", "source_db": rel(db), "area_before": areas[0], "area_after": areas[-1],
                         "ops_log": [ln[6:] for ln in log.splitlines() if ln.startswith("@@ECO ")]})


SIGNOFF_TCL = DESIGN / "signoff.tcl"


def signoff(db: Path, sdc: Path, out: Path, threads: int = 8) -> dict:
    """Detailed route + parasitic extraction (OpenRCX) of a placed design. No cell is changed."""
    out.mkdir(parents=True, exist_ok=True)
    log = opensta.run_openroad(SIGNOFF_TCL, out / "pnr.log", {
        "PNR_DB": rel(db), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(out),
        "PNR_THREADS": str(threads)}, timeout=7200)
    drc = re.search(r"^@@PNR route_drc_violations (\d+)$", log, re.M)
    reextract(out / "design.odb", out, log_name="extract.log")
    return _finish(out, {"kind": "detailed route + extracted parasitics (OpenRCX)", "source_db": rel(db), "extraction": EXTRACTION,
                         "route_drc_violations": int(drc.group(1)) if drc else None})


ECO_ROUTED_TCL = DESIGN / "eco_routed.tcl"
REEXTRACT_TCL = DESIGN / "reextract.tcl"
ROUTE_THREADS = 4
DRC_SRC_RE = re.compile(r"net:(\S+)")


def route_violation_nets(rpt: Path) -> list[str]:
    """Nets named by the violations of a detailed-route report (route_drc.rpt)."""
    if not Path(rpt).exists():
        return []
    nets = []
    for ln in Path(rpt).read_text().splitlines():
        if ln.strip().startswith("srcs:"):
            nets += DRC_SRC_RE.findall(ln)   # database names, escapes kept (that is how findNet looks them up)
    return sorted(set(nets))


def _num(log: str, key: str):
    m = re.search(rf"^@@PNR {key} (\S+)$", log, re.M)
    return None if m is None else float(m.group(1)) if "." in m.group(1) else int(m.group(1))


def eco_routed(db: Path, sdc: Path, ops_tcl: Path, out: Path, tag: str, reroute: list[str], threads: int = ROUTE_THREADS) -> dict:
    """Apply listed operations to a detail-routed design and keep its route (eco_routed.tcl): cells outside the patch
    are held in place, only the nets on the patch's cells (and nets named by route violations) are routed again, then
    parasitics are extracted (OpenRCX). The result is a routed design with extracted parasitics."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "reroute.txt").write_text("".join(n + "\n" for n in reroute))
    env = {"PNR_DB": rel(db), "PNR_SDC": rel(sdc), "PNR_LIB": rel(CORNERS[SETUP_CORNER]), "PNR_OUT": rel(out),
           "ECO_OPS": rel(ops_tcl), "ECO_TAG": tag, "PNR_THREADS": str(threads), "ECO_REROUTE": rel(out / "reroute.txt")}
    log = opensta.run_openroad(ECO_ROUTED_TCL, out / "pnr.log", env, timeout=7200)
    t0 = time.time()
    bad = [ln[18:] for ln in log.splitlines() if ln.startswith("@@ECO UNRESOLVED ")]
    if bad:
        raise Unresolved("; ".join(bad[:20]) + (f" .. ({len(bad)} in all)" if len(bad) > 20 else ""))
    unrouted = _num(log, "unrouted_nets")
    if unrouted:
        raise opensta.OpenSTAError(f"the detailed route left {unrouted} net(s) without wires, see {out / 'pnr.log'}")
    rr = re.search(r"^@@PNR rerouted_nets (\d+) (\d+) (\d+) (\d+)$", log, re.M)
    reextract(out / "design.odb", out, log_name="extract.log")
    areas = _areas(log)
    route = {"route_drc_violations": _num(log, "route_drc_violations"), "drc_report": rel(out / "route_drc.rpt"),
             "rerouted_nets": dict(zip(("all", "on_the_patch", "named_by_a_route_violation", "stored_wire_misread_by_the_router"), map(int, rr.groups()))) if rr else None,
             "seconds": {"global_route": _num(log, "seconds_global_route"), "to_end_of_detailed_route": _num(log, "seconds_detailed_route"),
                         "patch_and_route": _num(log, "seconds_total"), "extraction": round(time.time() - t0, 1)}}
    return _finish(out, {"kind": "routed eco", "parasitics": "extracted", "extraction": EXTRACTION, "source_db": rel(db), "area_before": areas[0], "area_after": areas[-1],
                         "route": route, "ops_log": [ln[6:] for ln in log.splitlines() if ln.startswith("@@ECO ") and not ln.startswith("@@ECO REROUTE")]})


EXTRACTION = "OpenRCX on the written layout database, in a fresh process (reextract.tcl)"


def reextract(db: Path, out: Path, log_name: str = "pnr.log") -> dict:
    """Parasitic extraction (OpenRCX) of a detail-routed design as it is: no cell and no wire is changed. Every
    extraction of a routed design (signoff, routed ECO, signoff of a routed design) is made this way, so that two
    measurements of one route are the same (measured: two runs give identical SPEF files)."""
    out.mkdir(parents=True, exist_ok=True)
    opensta.run_openroad(REEXTRACT_TCL, out / log_name, {"PNR_DB": rel(db), "PNR_OUT": rel(out)}, timeout=3600)
    v = out / "netlist.v"
    v.write_text(TAP_RE.sub("", v.read_text()))
    return {"kind": "extraction of a routed design (no re-route)", "parasitics": "extracted", "extraction": EXTRACTION, "source_db": rel(db),
            "netlist": rel(v), "spef": rel(out / "parasitics.spef"), "db": rel(db), "log": rel(out / log_name)}
