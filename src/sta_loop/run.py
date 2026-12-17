"""Run OpenSTA on (netlist, sdc) and parse the result into one JSON report.

Every number in the report is read from OpenSTA output of this run. The only
arithmetic done here is unit conversion (s -> ns, F -> pF) and per-stage delay
as the difference of two consecutive OpenSTA arrival times.
"""
import hashlib
import json
import os
import re
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from pathlib import Path

from . import opensta
from .paths import BUILD, CORNERS, HOLD_CORNER, SETUP_CORNER, TOP, rel

DIGITS = 4
NS = 1e9
PF = 1e12

SUMMARY_RE = re.compile(r"^(tns|wns|worst slack) (max|min) (-?\d+\.\d+)$")
DRV_ROW_RE = re.compile(r"^(\S+)\s+(-?\d+\.?\d*)\s+(-?\d+\.?\d*)\s+(-?\d+\.?\d*) \(VIOLATED\)$")
DRV_SECTIONS = {"max slew": "max_slew", "max capacitance": "max_capacitance", "max fanout": "max_fanout"}
DRV_REPORT = "report_check_types -max_slew -max_capacitance -max_fanout -violators -digits {d} -no_line_splits > {f}"
# Guard band for design rules. The global-route estimate under-states wire capacitance compared with parasitics
# extracted after detailed route (OpenRCX), so a net just inside its limit in the estimate often violates once
# routed. Design rules are therefore also measured with every wire capacitance of the estimate multiplied by this
# factor (pin capacitances, resistances and every timing number unchanged; scaling resistance too changed nothing).
# Calibration, on two finished picorv32 runs whose designs were then routed and extracted: share of the nets
# violating after extraction that the scaled estimate also flags: x1.0 2%, x1.15 65%, x1.2 84%, x1.3 88% and 96%,
# x1.4 100% (one run), x1.5 98% and 100%; the number of flagged nets that do not violate after extraction grows
# from about 70 at x1.3 to about 150 at x1.5. Extracted/estimated wire capacitance of the 10% largest nets:
# median 1.12, 90th percentile 1.28. Re-measure when the platform, router settings or design family change.
DRV_GUARD_CAP_SCALE = 1.3
GUARD_VIEW = f"guard band: global-route estimate with wire capacitance x {DRV_GUARD_CAP_SCALE}"
# Routing margin for hold. Hold slack measured on the global-route estimate moves when the design is detail-routed
# and extracted, so an endpoint that passes hold by a few picoseconds in the estimate can fail afterwards. Hold is
# therefore also required to be at least this large (in ns, at the hold corner, constraints untouched): an endpoint
# below it is listed, clustered and gated like a failing one (eco.gate, gate 4). It only adds checks.
# Calibration, on 29 finished workspaces (two designs) that were then routed and extracted, per endpoint, extracted
# minus estimated hold slack at ff: of 20,080 endpoints with under 0.5 ns of estimated slack the median moved by
# -1.9 ps, 1% lost more than 31.9 ps, the largest loss was 57.4 ps (on an endpoint with 480 ps of slack). Of the
# 7,570 endpoints with under 250 ps, which are the ones a margin decides, the largest loss was 39.9 ps (35.3 ps
# under 150 ps, 25.8 ps under 50 ps). All 33 endpoints that passed in the estimate and failed after extraction had
# at most 16.2 ps of estimated slack; none had been touched by a patch (the 639 endpoints behind a delay cell kept
# at least 24 ps). The margin is the largest loss seen under 250 ps, rounded up. In the 25 workspaces whose
# constraints leave no endpoint near zero the smallest estimated hold slack is 85 ps, so the margin flags nothing
# there. Re-measure when the platform, router settings or design family change.
HOLD_ROUTE_MARGIN_NS = 0.040
HOLD_MARGIN_VIEW = f"hold routing margin: global-route estimate, hold slack required >= {HOLD_ROUTE_MARGIN_NS} ns"

# One factor cannot close the gap (measured on 29 routed and extracted designs, docs/results/g4-extracted-design-rules.md):
# the nets that violate only after extraction have extracted/estimated wire capacitance from 1.32 to 5.2, and a
# factor that flags all of them (x4) also flags about 800 (picorv32) to 2500 (aes) clean nets per design. So a
# workspace that has been through `sta-loop signoff` carries, per net, the ratio that signoff measured
# (signoff.py): the guard band then uses max(DRV_GUARD_CAP_SCALE, measured ratio x signoff.ROUTE_VARIATION) for
# that net. A per-net factor is never below DRV_GUARD_CAP_SCALE, so the calibrated view is at least as strict as
# the plain guard band.


EXTRACTED = "extracted after detailed route (OpenRCX), route kept"


def is_extracted(report: dict) -> bool:
    """A run on parasitics extracted from a kept detailed route (routed ECO mode)."""
    return report.get("parasitics", {}).get("kind") == EXTRACTED


def plain_view(report: dict) -> str:
    """Name of the view the plain design-rule numbers of a run are measured in."""
    return "extracted parasitics (detailed route kept)" if is_extracted(report) else "global-route estimate"


def guard_view(guard_nets: dict | None) -> str:
    """Name of the guard-band view; with factors measured by signoff, it says so."""
    if not guard_nets or not guard_nets.get("nets"):
        return GUARD_VIEW
    n = sum(f > DRV_GUARD_CAP_SCALE for f in guard_nets["nets"].values())
    margin = f" x {guard_nets['route_variation']} (route-to-route variation)" if guard_nets.get("route_variation") else ""
    return (f"{GUARD_VIEW}, and on {n} nets the larger extracted/estimated ratio measured by "
            f"signoff {' '.join(guard_nets.get('signoffs', []))}".rstrip() + margin)


class ParseError(RuntimeError):
    pass


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


@lru_cache(maxsize=1)
def tool_version() -> str:
    name = opensta.container_name()
    cmd = opensta.docker_cmd(Path(BUILD), name)[:-4] + ["-version"]
    try:
        return opensta.launch(cmd, name, 120).stdout.strip()
    except subprocess.TimeoutExpired:
        raise opensta.OpenSTAError("Docker did not start OpenSTA within 120 s (machine overloaded?); run the command again") from None


def side_by_side(keys, one, also=None) -> tuple[dict, object]:
    """({k: one(k)} in the order of `keys`, also()). The corners of a run are independent OpenSTA processes (each reads
    its own inputs and writes its own script, log and report files; nothing is kept between runs), so they are launched
    together instead of one after another. A corner whose launch fails is run once more on its own.
    STA_LOOP_SERIAL=1 restores one process at a time."""
    if os.environ.get("STA_LOOP_SERIAL") == "1" or len(keys) < 2:
        return {k: one(k) for k in keys}, also() if also else None
    with ThreadPoolExecutor(len(keys) + 1) as ex:
        extra = ex.submit(also) if also else None
        futs = {k: ex.submit(one, k) for k in keys}
    out = {}
    for k in keys:
        try:
            out[k] = futs[k].result()
        except (opensta.OpenSTAError, OSError):
            out[k] = one(k)
    return out, extra.result() if extra else None


def scale_spef(src: Path, dst: Path, cap_scale: float, per_net: dict | None = None):
    """Copy a SPEF with every capacitance (net totals and *CAP entries) multiplied by `cap_scale`.
    `per_net` (net name -> factor) gives single nets a larger factor; one below `cap_scale` is ignored."""
    out, in_cap, f, names, per_net = [], False, cap_scale, {}, per_net or {}
    for ln in Path(src).read_text().splitlines():
        if ln.startswith("*"):
            in_cap = ln.startswith("*CAP")
            if ln.startswith("*D_NET"):
                head, _, total = ln.rpartition(" ")
                net = head.split()[1]
                f = max(cap_scale, per_net.get(names.get(net, net).replace("\\", ""), cap_scale))
                ln = f"{head} {float(total) * f:.6g}"
            elif per_net and ln[1:2].isdigit() and len(ln.split()) == 2:   # *NAME_MAP entry
                names[ln.split()[0]] = ln.split()[1]
        elif in_cap and ln.strip():
            head, _, c = ln.rpartition(" ")
            ln = f"{head} {float(c) * f:.6g}"
        out.append(ln)
    Path(dst).write_text("\n".join(out) + "\n")


def guard_tcl(netlist: Path, sdc: Path, lib: Path, out_dir: Path, guard_spef: Path, top: str = TOP) -> str:
    """Design rules only, under the guard-band parasitics. A session of its own: OpenSTA adds a second
    read_spef to the parasitics already loaded instead of replacing them (measured), so it cannot share one."""
    return "\n".join([f"read_liberty {rel(lib)}", f"read_verilog {rel(netlist)}", f"link_design {top}", f"read_sdc {rel(sdc)}",
                      f"read_spef {rel(guard_spef)}", DRV_REPORT.format(d=DIGITS, f=f"{rel(out_dir)}/drv_guard.txt"), 'puts "@@DONE"', ""])


def build_tcl(netlist: Path, sdc: Path, lib: Path, out_dir: Path, top_paths: int, spef: Path | None = None, top: str = TOP,
              hold_margin: float | None = None) -> str:
    o = rel(out_dir)
    return "\n".join([
        f"read_liberty {rel(lib)}",
        f"read_verilog {rel(netlist)}",
        f"link_design {top}",
        f"read_sdc {rel(sdc)}",
        *([f"read_spef {rel(spef)}"] if spef else []),
        'puts "@@BEGIN summary"',
        f"report_tns -max -digits {DIGITS}", f"report_wns -max -digits {DIGITS}", f"report_worst_slack -max -digits {DIGITS}",
        f"report_tns -min -digits {DIGITS}", f"report_wns -min -digits {DIGITS}", f"report_worst_slack -min -digits {DIGITS}",
        'puts "@@END summary"',
        'puts "@@BEGIN check_setup"', "check_setup -verbose", 'puts "@@END check_setup"',
        f"report_checks -path_delay max -slack_max 0 -group_path_count 1000000 -format json -digits 6 > {o}/viol_max.json",
        f"report_checks -path_delay min -slack_max 0 -group_path_count 1000000 -format json -digits 6 > {o}/viol_min.json",
        f"report_checks -path_delay max -group_path_count {top_paths} -format json -digits 6 > {o}/top_max.json",
        f"report_checks -path_delay min -group_path_count {top_paths} -format json -digits 6 > {o}/top_min.json",
        DRV_REPORT.format(d=DIGITS, f=f"{o}/drv.txt"),
        *([f"report_checks -path_delay min -slack_max {hold_margin} -group_path_count 1000000 -format json -digits 6 > {o}/margin_min.json"]
          if hold_margin is not None else []),
        'puts "@@DONE"',
        "",
    ])


def section(log: str, name: str) -> list[str]:
    m = re.search(rf"^@@BEGIN {name}\n(.*?)^@@END {name}$", log, re.S | re.M)
    if not m:
        raise ParseError(f"section '{name}' missing from OpenSTA log")
    return [ln for ln in m.group(1).splitlines() if ln.strip()]


def parse_summary(lines: list[str]) -> dict:
    found = {}
    for ln in lines:
        m = SUMMARY_RE.match(ln.strip())
        if m:
            found[(m.group(1), m.group(2))] = float(m.group(3))
    out = {}
    for mode, key in (("max", "setup"), ("min", "hold")):
        try:
            out[key] = {"wns_ns": found[("wns", mode)], "tns_ns": found[("tns", mode)],
                        "worst_slack_ns": found[("worst slack", mode)]}
        except KeyError as e:
            raise ParseError(f"summary line missing: {e.args[0]}") from None
    return out


def _ns(x):
    return None if x is None else round(x * NS, 6)


def parse_path(chk: dict, with_stages: bool) -> dict:
    p = {
        "group": chk["path_group"],
        "check": {"max": "setup", "min": "hold"}[chk["path_type"]],
        "startpoint": chk["startpoint"],
        "endpoint": chk["endpoint"],
        "launch_clock": chk.get("source_clock"),
        "capture_clock": chk.get("target_clock"),
        "slack_ns": _ns(chk["slack"]),
        "arrival_ns": _ns(chk["data_arrival_time"]),
        "required_ns": _ns(chk["required_time"]),
        "margin_ns": _ns(chk.get("margin")),
        "depth": sum(1 for s in chk.get("source_path", []) if "capacitance" in s),
    }
    if with_stages:
        stages, prev = [], None
        for s in chk.get("source_path", []):
            arr = _ns(s.get("arrival"))
            stages.append({
                "pin": s["pin"], "cell": s.get("cell"), "net": s.get("net"),
                "arrival_ns": arr,
                "delay_ns": None if prev is None or arr is None else round(arr - prev, 6),
                "slew_ns": _ns(s.get("slew")),
                "load_pf": None if "capacitance" not in s else round(s["capacitance"] * PF, 6),
            })
            prev = arr
        p["stages"] = stages
    return p


def load_checks(path: Path, warnings: list[str]) -> list[dict]:
    """OpenSTA may print warnings into a redirected report before the JSON; keep them, never drop them."""
    try:
        text = path.read_text()
        start = text.index('{"checks"')
        for ln in text[:start].splitlines():
            if not ln.startswith("Warning"):
                raise ValueError(f"unexpected text before JSON: {ln!r}")
            if ln not in warnings:
                warnings.append(ln)
        return json.loads(text[start:])["checks"]
    except (OSError, ValueError, KeyError) as e:
        raise ParseError(f"cannot parse {path}: {e}") from None


def parse_drv(text: str) -> dict:
    out = {v: [] for v in DRV_SECTIONS.values()}
    cur = None
    for ln in text.splitlines():
        s = ln.strip()
        if s in DRV_SECTIONS:
            cur = DRV_SECTIONS[s]
            continue
        m = DRV_ROW_RE.match(s)
        if m:
            if cur is None:
                raise ParseError(f"DRV row outside a section: {s}")
            out[cur].append({"pin": m.group(1), "limit": float(m.group(2)), "value": float(m.group(3)), "slack": float(m.group(4))})
        elif "VIOLATED" in s:
            raise ParseError(f"unparsed DRV row: {s}")
    return out


def _by_group(paths: list[dict]) -> dict:
    g = {}
    for p in paths:
        d = g.setdefault(p["group"], {"failing_endpoints": 0, "worst_slack_ns": 0.0})
        d["failing_endpoints"] += 1
        d["worst_slack_ns"] = min(d["worst_slack_ns"], p["slack_ns"])
    return g


def run_corner(netlist: Path, sdc: Path, corner: str, out_dir: Path, top_paths: int = 10, spef: Path | None = None,
               viol_stages: bool = False, top: str = TOP, guard: bool = False, guard_nets: dict | None = None, extracted: bool = False) -> dict:
    """extracted: `spef` was extracted after detailed route (routed ECO mode). The guard band is a stand-in for extraction on
    the global-route estimate, so it is not applied to extracted parasitics; the hold routing margin is (it only adds checks)."""
    lib = CORNERS[corner]
    out_dir.mkdir(parents=True, exist_ok=True)
    script = out_dir / "run.tcl"
    guard_spef = out_dir / "guard.spef" if guard and spef and corner == SETUP_CORNER and not extracted else None
    margin = HOLD_ROUTE_MARGIN_NS if guard and spef and corner == HOLD_CORNER else None
    script.write_text(build_tcl(netlist, sdc, lib, out_dir, top_paths, spef, top, margin))
    log_path = out_dir / "sta.log"
    log = opensta.run_tcl(script, log_path)
    if guard_spef:
        scale_spef(spef, guard_spef, DRV_GUARD_CAP_SCALE, (guard_nets or {}).get("nets"))
        (out_dir / "guard.tcl").write_text(guard_tcl(netlist, sdc, lib, out_dir, guard_spef, top))
        try:
            if "@@DONE" not in opensta.run_tcl(out_dir / "guard.tcl", out_dir / "guard.log"):
                raise ParseError(f"OpenSTA did not reach the end of {out_dir / 'guard.tcl'}")
        finally:
            guard_spef.unlink(missing_ok=True)   # large, and reproducible from the estimate + the factor
    if "@@DONE" not in log:
        raise ParseError(f"OpenSTA did not reach the end of {script}")

    summary = parse_summary(section(log, "summary"))
    check_setup = section(log, "check_setup")
    lib_warnings = sum(1 for ln in log.splitlines() if ln.startswith(f"Warning: {rel(lib)}"))
    warnings = [ln for ln in log.splitlines() if ln.startswith("Warning") and not ln.startswith(f"Warning: {rel(lib)}")]
    viol = {"setup": [parse_path(c, viol_stages) for c in load_checks(out_dir / "viol_max.json", warnings)],
            "hold": [parse_path(c, viol_stages) for c in load_checks(out_dir / "viol_min.json", warnings)]}
    top = {"setup": [parse_path(c, True) for c in load_checks(out_dir / "top_max.json", warnings)],
           "hold": [parse_path(c, True) for c in load_checks(out_dir / "top_min.json", warnings)]}
    drv = parse_drv((out_dir / "drv.txt").read_text())

    for key in ("setup", "hold"):
        s, v = summary[key], viol[key]
        if any(p["slack_ns"] >= 0 for p in v):
            raise ParseError(f"{corner}/{key}: non-negative slack in the violator list")
        if (s["wns_ns"] < 0) != bool(v):
            raise ParseError(f"{corner}/{key}: wns={s['wns_ns']} but {len(v)} violating endpoints parsed")
        if v and abs(min(p["slack_ns"] for p in v) - s["wns_ns"]) > 10 ** -DIGITS:
            raise ParseError(f"{corner}/{key}: worst parsed path slack disagrees with report_wns")
        v.sort(key=lambda p: p["slack_ns"])
        top[key].sort(key=lambda p: p["slack_ns"])
        s["failing_endpoints"] = len(v)
        s["failing_by_group"] = _by_group(v)

    (out_dir / "drv.json").write_text(json.dumps(drv, indent=1))
    extra = {}
    if guard_spef:
        gdrv = parse_drv((out_dir / "drv_guard.txt").read_text())
        (out_dir / "drv_guard.json").write_text(json.dumps(gdrv, indent=1))
        extra["drv_guard"] = {k: {"violating_pins": len(v), "worst": min(v, key=lambda r: r["slack"]) if v else None}
                              for k, v in gdrv.items()} | {"detail": rel(out_dir / "drv_guard.json"), "view": guard_view(guard_nets),
                                                           "commands": rel(out_dir / "guard.tcl"), "log": rel(out_dir / "guard.log"),
                                                           "wire_cap_scale": DRV_GUARD_CAP_SCALE}
        if guard_nets and guard_nets.get("nets"):
            extra["drv_guard"]["per_net_scale"] = {"nets": sum(f > DRV_GUARD_CAP_SCALE for f in guard_nets["nets"].values()), "largest": max(guard_nets["nets"].values()),
                                                   "route_variation_margin": guard_nets.get("route_variation"),
                                                   "measured_by_signoff": guard_nets.get("signoffs", []), "file": guard_nets.get("file")}
    if margin is not None:
        # Endpoints that pass hold with less than the routing margin. The failing ones stay in violators["hold"].
        failing = {p["endpoint"] for p in viol["hold"]}
        low = [parse_path(c, viol_stages) for c in load_checks(out_dir / "margin_min.json", warnings)]
        if failing - {p["endpoint"] for p in low} or any(p["slack_ns"] >= margin for p in low):
            raise ParseError(f"{corner}/hold: the list of endpoints below the routing margin disagrees with the violator list")
        band = sorted((p for p in low if p["endpoint"] not in failing), key=lambda p: p["slack_ns"])
        view = HOLD_MARGIN_VIEW.replace("global-route estimate", "extracted parasitics (detailed route kept)") if extracted else HOLD_MARGIN_VIEW
        extra["hold_margin"] = {"required_slack_ns": margin, "view": view, "endpoints_below_margin": len(low),
                                "of_which_failing": len(failing), "worst_slack_ns": min((p["slack_ns"] for p in low), default=None),
                                "passing_below_margin": band}
    return extra | {
        "corner": corner,
        "lib": {"path": rel(lib), "sha256": sha256(lib)},
        "commands": rel(script),
        "log": rel(log_path),
        "setup": summary["setup"],
        "hold": summary["hold"],
        "check_setup": check_setup,
        "warnings": warnings,
        "liberty_warnings": lib_warnings,
        "drv": {k: {"violating_pins": len(v), "worst": min(v, key=lambda r: r["slack"]) if v else None}
                for k, v in drv.items()} | {"detail": rel(out_dir / "drv.json")},
        "violators": viol,
        "top_paths": top,
    }


def run(netlist: Path, sdc: Path, out_root: Path = BUILD / "runs", corners=(SETUP_CORNER, HOLD_CORNER),
        top_paths: int = 10, label: str = "run", spef: Path | None = None, viol_stages: bool = False, top: str = TOP,
        guard: bool = False, guard_nets: dict | None = None, extracted: bool = False) -> dict:
    netlist, sdc = Path(netlist).resolve(), Path(sdc).resolve()
    spef = Path(spef).resolve() if spef else None
    n_sha, s_sha = sha256(netlist), sha256(sdc)
    run_id = f"{label}-{time.strftime('%Y%m%dT%H%M%S')}-{n_sha[:6]}{s_sha[:6]}"
    out_dir = Path(out_root) / run_id
    per_corner, version = side_by_side(list(corners), lambda c: run_corner(netlist, sdc, c, out_dir / c, top_paths, spef, viol_stages, top, guard, guard_nets, extracted), tool_version)
    report = {
        "run_id": run_id,
        "tool": {"name": "OpenSTA", "version": version, "image": opensta.IMAGE},
        "top": top,
        "netlist": {"path": rel(netlist), "sha256": n_sha},
        "sdc": {"path": rel(sdc), "sha256": s_sha},
        "units": {"time": "ns", "capacitance": "pF"},
        "parasitics": {"kind": EXTRACTED if extracted else "global-route estimate (SPEF)", "path": rel(spef), "sha256": sha256(spef)} if spef
        else {"kind": "none (pre-layout netlist, no wire load)"},
        "signoff": {"setup_corner": SETUP_CORNER, "hold_corner": HOLD_CORNER},
        "corners": per_corner,
    }
    (out_dir / "report.json").write_text(json.dumps(report, indent=1))
    report["report"] = rel(out_dir / "report.json")
    return report


def headline(report: dict) -> dict:
    """Signoff numbers: setup from the slow corner, hold from the fast corner."""
    c = report["corners"]
    su, ho = c[SETUP_CORNER], c[HOLD_CORNER]
    guard = {"drv_guard_violating_pins": {k: su["drv_guard"][k]["violating_pins"] for k in DRV_SECTIONS.values()}
             | {"corner": SETUP_CORNER, "view": su["drv_guard"]["view"]}} if "drv_guard" in su else {}
    if "hold_margin" in ho:
        guard["hold_margin"] = {k: ho["hold_margin"][k] for k in ("required_slack_ns", "endpoints_below_margin", "of_which_failing", "worst_slack_ns", "view")} | {"corner": HOLD_CORNER}
    return guard | {
        "run_id": report["run_id"],
        "setup": {k: su["setup"][k] for k in ("wns_ns", "tns_ns", "worst_slack_ns", "failing_endpoints", "failing_by_group")} | {"corner": SETUP_CORNER},
        "hold": {k: ho["hold"][k] for k in ("wns_ns", "tns_ns", "worst_slack_ns", "failing_endpoints", "failing_by_group")} | {"corner": HOLD_CORNER},
        "drv_violating_pins": {k: su["drv"][k]["violating_pins"] for k in DRV_SECTIONS.values()} | {"corner": SETUP_CORNER},
        "check_setup": su["check_setup"],
        "warnings": su["warnings"],
    }


def below_hold_margin(report: dict) -> list[dict] | None:
    """Hold paths of a run with less slack than the routing margin, failing ones included, worst first.
    None for a run made without the margin view."""
    ho = report["corners"][HOLD_CORNER]
    if "hold_margin" not in ho:
        return None
    return sorted(ho["violators"]["hold"] + ho["hold_margin"]["passing_below_margin"], key=lambda p: p["slack_ns"])
