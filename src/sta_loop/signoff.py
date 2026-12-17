"""Signoff step: detailed route + extraction of the design in force, and what the loop learns from it.

The ECO gates measure design rules on the global-route estimate with a guard band (run.DRV_GUARD_CAP_SCALE).
A signoff routes the design in detail, extracts parasitics (OpenRCX) and re-times it in fresh OpenSTA runs.
Besides the record, it does two things for the loop:

1. It lists the nets that violate max slew / max capacitance after extraction, in the form `drv` uses.
2. It measures, for every net, extracted wire capacitance / estimated wire capacitance, and stores the nets
   where that ratio is above the guard-band factor (work/<ws>/signoff/guard_nets.json). From then on the guard
   band of this workspace uses max(factor, measured ratio) per net, so `drv` and gate 5 see those nets as the
   extraction did. A fix is an ordinary ECO through every gate; the next signoff confirms it.

Why per net and not a larger factor: see docs/results/g4-extracted-design-rules.md. On 29 routed designs the
calibrated view flagged exactly the nets and pins that violated after extraction (no net missed, none extra).
Factors only ever rise (the largest ratio any signoff of the workspace measured for a net is kept), and never
fall below the plain factor: the calibrated guard band is at least as strict as the plain one.
"""
import json
import time
from pathlib import Path

from . import cluster, netlist as N, phys, run as R, sdc as S, ws as W
from .paths import ROOT, SETUP_CORNER, rel

# Two detailed routes of (nearly) the same design do not give a net the same extracted capacitance: the router
# reshuffles which wires run beside which. Measured on four designs routed twice, a few cells resized in between
# (docs/results/g4-extracted-design-rules.md): extracted capacitance of the second route / the first, for nets
# whose estimate did not change and with at least 0.02 pF of estimated wire (the size of the nets that violate
# only after extraction): 99th percentile 1.20 (picorv32) and 1.26 (aes); smaller nets vary more. So the factor a
# net carries is its measured ratio times this margin: a net that would violate in another route of the same
# design is shown too, not only one that violates in this route.
ROUTE_VARIATION = 1.25
LARGE = ("design.odb", "parasitics.spef")   # kept only for the latest signoff
PORT_EDGE_NOTE = ("driven by an input port whose edge is set by a constraint (set_input_transition): pins directly on this net see "
                  "that edge, which no ECO changes; a repeater after the port leaves one such pin (its own input)")
PORT_LOAD_NOTE = ("driven by an input port through its driving cell (set_driving_cell): the load on the port is what an ECO can "
                  "lower (repeater or buffer_net after the port)")


def net_caps(spef: Path) -> dict:
    """net -> wire capacitance in the SPEF's unit: the sum of its *CAP entries, coupling entries included
    (OpenSTA reads a coupling capacitance as capacitance to ground)."""
    names, caps, cur, in_cap = {}, {}, None, False
    for ln in Path(spef).read_text().splitlines():
        if ln.startswith("*"):
            t = ln.split()
            in_cap = t[0] == "*CAP"
            if t[0] == "*D_NET":
                cur = names.get(t[1], t[1]).replace("\\", "")
                caps[cur] = 0.0
            elif cur is None and len(t) == 2 and t[0][1:].isdigit():   # *NAME_MAP entry
                names[t[0]] = t[1]
        elif in_cap and cur is not None and ln.strip():
            caps[cur] += float(ln.rpartition(" ")[2])
    return caps


def ratios(est: dict, ext: dict) -> dict:
    """net -> extracted / estimated wire capacitance, for the nets where that ratio with the route-variation margin
    exceeds the guard-band factor (the others stay on the plain factor)."""
    return {n: round(ext[n] / c, 4) for n, c in est.items() if c > 0 and n in ext and ext[n] / c * ROUTE_VARIATION > R.DRV_GUARD_CAP_SCALE}


def factors(cal: dict) -> dict:
    """The per-net factors the guard band applies: measured ratio x route-variation margin (run.scale_spef keeps the floor)."""
    m = cal.get("route_variation", 1.0)
    return {n: round(r * m, 4) for n, r in cal["nets"].items()}


def _guard_file(ws) -> Path:
    return W.path(ws) / "signoff" / "guard_nets.json"


def calibrate(ws, st: dict, sid: str, est_spef: Path, ext_spef: Path) -> dict:
    """Merge this signoff's per-net ratios into the workspace's guard-band factors (largest ever measured wins)."""
    f = _guard_file(ws)
    old = json.loads(f.read_text()) if f.exists() else {"signoffs": [], "nets": {}}
    new = ratios(net_caps(est_spef), net_caps(ext_spef))
    nets = old["nets"] | {n: max(r, old["nets"].get(n, 0.0)) for n, r in new.items()}
    cal = {"floor": R.DRV_GUARD_CAP_SCALE, "route_variation": ROUTE_VARIATION, "signoffs": old["signoffs"] + [sid], "nets": dict(sorted(nets.items())),
           "note": "net -> the largest extracted/estimated wire-capacitance ratio a signoff of this workspace measured for it. In the "
                   "guard-band view its wire capacitance is scaled by that ratio x route_variation, or by the floor if that is larger. "
                   "Nets not listed carry the floor."}
    f.write_text(json.dumps(cal, indent=0))
    st["guard_calibration"] = {"file": rel(f), "signoffs": cal["signoffs"], "nets": len(nets)}
    return {"route_variation_margin": ROUTE_VARIATION, "nets_measured_above_the_plain_factor_in_this_signoff": sum(r > R.DRV_GUARD_CAP_SCALE for r in new.values()),
            "nets_with_a_factor_now": sum(r * ROUTE_VARIATION > R.DRV_GUARD_CAP_SCALE for r in nets.values()),
            "largest_ratio_in_this_signoff": max(new.values(), default=None), "file": rel(f)}


def _violators(rep: dict, nl: N.Netlist, st: dict, est: dict, ext: dict) -> dict:
    text = (ROOT / st["sdc"]).read_text()
    d = cluster.drv_clusters(rep, nl, lambda port: S.port_drive(text, port))
    for row in d["nets"]:
        a, b = est.get(row["net"]), ext.get(row["net"])
        row["extracted_over_estimated_wire_cap"] = round(b / a, 3) if a and b is not None else None
        if row["driver_kind"] == "input_port":
            row["port_edge_set_by_constraint"] = any(c["text"].lstrip().startswith("set_input_transition") for c in row.get("port_drive_constraints", []))
            row["note"] = PORT_EDGE_NOTE if row["port_edge_set_by_constraint"] else PORT_LOAD_NOTE
    return d | {"view": "extracted parasitics after detailed route"}


def _brief(rec: dict) -> dict:
    c = rec["constraints_in_force"]
    return {"id": rec["id"], "time": rec["time"], "design_revision": rec["design_revision"], "record": rec["record"],
            "route_drc_violations": rec["route_drc_violations"],
            "drv_violating_pins": sum(rec["extracted_violators"]["violating_pins"][k] for k in ("max_slew", "max_capacitance")),
            "drv_violating_pins_by_driver": rec["extracted_violators"]["violating_pins_by_driver"],
            "setup_failing_endpoints": c["setup"]["failing_endpoints"], "hold_failing_endpoints": c["hold"]["failing_endpoints"]}


def _existing(ws, st: dict) -> tuple[dict, dict, dict]:
    """A signoff made by an older version of the tool (files directly under signoff/), taken as it is."""
    o = W.path(ws) / "signoff"
    if st.get("signoffs") or not (o / "signoff.json").exists():
        raise W.WsError("--from-existing needs a signoff made before signoffs were numbered (work/<ws>/signoff/signoff.json) and no numbered one")
    old, ph = json.loads((o / "signoff.json").read_text()), json.loads((o / "phys.json").read_text())
    if old["estimate_run_id"] != st["current"]["run_id"] or not (ROOT / ph["spef"]).exists():
        raise W.WsError("the existing signoff is not of the design in force (or its parasitics are gone); run `signoff` without --from-existing")
    reps = {k: json.loads((o / "runs" / old[k]["run_id"] / "report.json").read_text()) for k in ("constraints_in_force", "with_pending_proposals")}
    return old, ph, reps


def _time(st: dict, ph: dict, o: Path) -> dict:
    """The two OpenSTA runs of a signoff on extracted parasitics: constraints in force, and with pending proposals."""
    pend = [p for p in st["proposals"] if p["status"] == "pending_human_approval"]
    (o / "with_proposals.sdc").write_text((ROOT / st["sdc"]).read_text().rstrip("\n") + "\n" + "".join("\n".join(p["lines"]) + "\n" for p in pend))
    return {name: R.run(ROOT / ph["netlist"], f, spef=ROOT / ph["spef"], out_root=o / "runs", label=f"signoff-{name}", top_paths=3,
                        top=st.get("top", "soc_top"), extracted=True)
            for name, f in (("constraints_in_force", ROOT / st["sdc"]), ("with_pending_proposals", o / "with_proposals.sdc"))}


def _by_driver(viol: dict) -> dict:
    by = {"cell": 0, "input_port": 0, "undriven": 0, "of_input_port_with_the_edge_set_by_constraint": 0}
    for row in viol["nets"]:
        by[row["driver_kind"]] += row["max_slew_pins"] + row["max_capacitance_pins"]
        if row.get("port_edge_set_by_constraint"):
            by["of_input_port_with_the_edge_set_by_constraint"] += row["max_slew_pins"] + row["max_capacitance_pins"]
    return by


def _routed(ws, st: dict, sid: str, o: Path, top: str) -> dict:
    """Signoff of a detail-routed design in force (routed ECO mode): the kept route is extracted again (no re-route) and
    re-timed. Nothing is calibrated (the design in force is already measured on extracted parasitics); the record says
    whether this extraction reproduces the numbers the design in force was accepted with."""
    cur, done, t0 = st["current"], st["signoffs"], time.time()
    ph = phys.reextract(ROOT / cur["db"], o)
    (o / "phys.json").write_text(json.dumps(ph, indent=1))
    secs = {"extraction_of_the_kept_route": round(time.time() - t0, 1)}
    t1 = time.time()
    reps = _time(st, ph, o)
    secs["timing_with_extracted_parasitics"] = round(time.time() - t1, 1)
    nl = N.read(ROOT / cur["netlist"])
    est, ext = net_caps(ROOT / cur["spef"]), net_caps(ROOT / ph["spef"])
    viol = _violators(reps["constraints_in_force"], nl, st, est, ext)
    viol["violating_pins_by_driver"] = _by_driver(viol)
    now = R.headline(W.report_of(st))
    again = R.headline(reps["constraints_in_force"])
    keys = ("setup", "hold", "drv_violating_pins")
    diff = max((abs(ext[n] - c) for n, c in est.items() if n in ext), default=0.0)
    same = {"run_of_the_design_in_force": now["run_id"], "run_of_this_extraction": again["run_id"],
            "nets_in_both": len(set(est) & set(ext)), "nets_only_in_one": len(set(est) ^ set(ext)), "largest_wire_cap_difference": diff,
            "setup_hold_design_rules_equal": all({k: v for k, v in now[k].items() if k != "failing_by_group"} == {k: v for k, v in again[k].items() if k != "failing_by_group"} for k in keys)}
    root = W.path(ws) / "signoff"
    rec = {"id": sid, "workspace": st["workspace"], "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "design_revision": cur["seq"],
           "record": rel(root / f"{sid}.json"), "files": rel(o), "taken_from_an_existing_signoff": False,
           "netlist_unchanged": nl.canonical() == N.read(ROOT / ph["netlist"]).canonical(),
           "route": f"kept: the design in force is detail-routed ({cur['route']['made_by']}); extracted again, not re-routed",
           "route_drc_violations": cur["route"]["route_drc_violations"], "parasitics": "extracted from the kept detailed route (OpenRCX)",
           "estimate_run_id": now["run_id"], "estimate": now,
           "constraints_in_force": again, "with_pending_proposals": R.headline(reps["with_pending_proposals"]),
           "extracted_violators": viol, "same_as_the_design_in_force": same,
           "guard_calibration": {"skipped": "the design in force is measured on extracted parasitics; the guard band is not used"}, "seconds": secs}
    if done:
        p, b = done[-1], _brief(rec)
        rec["since_previous_signoff"] = {"previous": p["id"], **{k: [p[k], b[k]] for k in (
            "design_revision", "drv_violating_pins", "drv_violating_pins_by_driver", "setup_failing_endpoints", "hold_failing_endpoints", "route_drc_violations")}}
        for q in done:
            for f in LARGE:
                if (ROOT / q["files"] / f) != ROOT / cur["db"]:
                    (ROOT / q["files"] / f).unlink(missing_ok=True)
    (root / f"{sid}.json").write_text(json.dumps(rec, indent=1))
    done.append(_brief(rec) | {"files": rec["files"]})
    (root / "signoff.json").write_text(json.dumps(rec | {"history": done}, indent=1))
    W.save(ws, st)
    return rec | {"history": done}


def run(ws, st: dict, threads: int = 8, from_existing: bool = False) -> dict:
    cur, top = st["current"], st.get("top", "soc_top")
    done = st.setdefault("signoffs", [])
    sid = f"S{len(done) + 1:02d}"
    root = W.path(ws) / "signoff"
    secs, t0 = {}, time.time()
    if W.routed(cur):
        if from_existing:
            raise W.WsError("--from-existing does not apply: the design in force is detail-routed (routed ECO); `signoff` extracts that route again")
        return _routed(ws, st, sid, root / sid, top)
    if from_existing:
        old, ph, reps = _existing(ws, st)
        o, drc = root, old["route_drc_violations"]
    else:
        o = root / sid
        ph = phys.signoff(ROOT / cur["db"], ROOT / st["sdc"], o, threads)
        drc = ph["route_drc_violations"]
        secs["detailed_route_and_extraction"] = round(time.time() - t0, 1)
        t1 = time.time()
        reps = _time(st, ph, o)
        secs["timing_with_extracted_parasitics"] = round(time.time() - t1, 1)
    nl = N.read(ROOT / cur["netlist"])
    est, ext = net_caps(ROOT / cur["spef"]), net_caps(ROOT / ph["spef"])
    viol = _violators(reps["constraints_in_force"], nl, st, est, ext)
    viol["violating_pins_by_driver"] = _by_driver(viol)

    # The estimate as the gates saw it before this signoff, then the same design measured again with the factors
    # this signoff adds. Timing is identical in both (same netlist, parasitics and constraints); only the
    # guard-band design-rule view changes, and the re-measured run becomes the workspace's current run.
    before = R.headline(W.report_of(st))
    t2 = time.time()
    cal = calibrate(ws, st, sid, ROOT / cur["spef"], ROOT / ph["spef"])
    rep = W.sta(ws, st, cur, ROOT / st["sdc"], f"signoff-{sid}-calibrated")
    secs["re_measure_with_calibrated_guard_band"] = round(time.time() - t2, 1)
    cur["run_id"] = rep["run_id"]
    shown = {d["net"] for d in cluster.drv_clusters(rep, nl, guard=True)["nets"]}
    found = {d["net"] for d in viol["nets"]}
    for row in viol["nets"]:
        row["in_guard_band_now"] = row["net"] in shown
    after = R.headline(rep)
    cal |= {"calibrated_run_id": rep["run_id"], "view": after["drv_guard_violating_pins"]["view"],
            "guard_band_pins": {"before_this_signoff": before.get("drv_guard_violating_pins"), "now": after["drv_guard_violating_pins"]},
            "extracted_violating_nets": len(found), "of_which_the_guard_band_now_shows": len(found & shown),
            "extracted_violating_nets_not_shown": sorted(found - shown)[:40],
            "shown_but_not_violating_in_this_route": len(shown - found),
            "note": "`drv` now lists the nets the calibrated guard band shows; gate 5 and the improvement test of gate 3 use the same view. "
                    "Nets shown that do not violate in this route are within the route-variation margin of a limit: another detailed route "
                    "of this design (every signoff makes a new one) can push them over, so they are to be fixed as well"}

    rec = {"id": sid, "workspace": st["workspace"], "time": time.strftime("%Y-%m-%dT%H:%M:%S"), "design_revision": cur["seq"],
           "record": rel(root / f"{sid}.json"), "files": rel(o), "taken_from_an_existing_signoff": from_existing,
           "netlist_unchanged": nl.canonical() == N.read(ROOT / ph["netlist"]).canonical(),
           "route_drc_violations": drc, "parasitics": "extracted from detailed route (OpenRCX)",
           "estimate_run_id": before["run_id"], "estimate": before,
           "constraints_in_force": R.headline(reps["constraints_in_force"]), "with_pending_proposals": R.headline(reps["with_pending_proposals"]),
           "extracted_violators": viol, "guard_calibration": cal, "seconds": secs}
    if done:
        p, b = done[-1], _brief(rec)
        rec["since_previous_signoff"] = {"previous": p["id"], **{k: [p[k], b[k]] for k in (
            "design_revision", "drv_violating_pins", "drv_violating_pins_by_driver", "setup_failing_endpoints", "hold_failing_endpoints", "route_drc_violations")}}
        for q in done:   # layout database and parasitics of earlier signoffs are large and no longer needed
            for f in LARGE:
                (ROOT / q["files"] / f).unlink(missing_ok=True)
    (root / f"{sid}.json").write_text(json.dumps(rec, indent=1))
    done.append(_brief(rec) | {"files": rec["files"]})
    # signoff.json is always the latest record, with the list of all of them
    (root / "signoff.json").write_text(json.dumps(rec | {"history": done}, indent=1))
    W.save(ws, st)
    return rec | {"history": done}


def public(rec: dict, top: int = 30) -> dict:
    """The record as printed: the violator list cut to `top` nets (the file keeps all)."""
    v = rec["extracted_violators"]
    if "same_as_the_design_in_force" in rec:
        return rec | {"extracted_violators": v | {"nets": v["nets"][:top]},
                      "next": "the design in force is detail-routed: `drv` lists these violators already (it reads the extracted parasitics of the kept route). "
                              "Fix cell-driven ones with `eco` (routed, all gates apply); record what remains in the design_rule finding."}
    return rec | {"extracted_violators": v | {"nets": v["nets"][:top]},
                  "next": "nets driven by a cell, or by an input port through its driving cell, are fixable in kind: `drv` lists them now; fix them with an ECO (all gates apply), "
                          "together with the other nets `drv` shows (within the route-variation margin of a limit), then run `signoff` again to confirm. Record what a signoff still shows in the design_rule finding."}
