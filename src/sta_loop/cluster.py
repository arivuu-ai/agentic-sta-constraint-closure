"""Group OpenSTA violations into clusters. Grouping only: every number is copied from the run."""
import re
from collections import Counter

from . import netlist as N, run as R
from .paths import HOLD_CORNER, SETUP_CORNER


def stem(pin: str) -> str:
    """u_cpu.pcpi_rs1[31]_reg/D -> u_cpu.pcpi_rs1 ; mem_rdata[3] -> mem_rdata"""
    name = pin.split("/")[0]
    name = re.sub(r"_reg$", "", name)
    return re.sub(r"(\[\d+\])+$", "", name)


def _pin_kind(pin: str) -> str:
    return pin.split("/")[1] if "/" in pin else "port"


def timing_clusters(report: dict, nl: N.Netlist | None = None) -> list[dict]:
    out = []
    for check, corner in (("setup", SETUP_CORNER), ("hold", HOLD_CORNER)):
        groups = {}
        low = R.below_hold_margin(report) if check == "hold" else None   # hold: endpoints below the routing margin count too
        need = report["corners"][corner]["hold_margin"]["required_slack_ns"] if low is not None else None
        for p in report["corners"][corner]["violators"][check] if low is None else low:
            key = (p["group"], p["launch_clock"], p["capture_clock"], stem(p["endpoint"]))
            groups.setdefault(key, []).append(p)
        cl = []
        for (group, lc, cc, estem), paths in groups.items():
            paths.sort(key=lambda p: p["slack_ns"])
            w = paths[0]
            insts = [[s["pin"].split("/")[0] for s in p.get("stages", []) if "/" in s["pin"]] for p in paths]
            shared = [i for i in dict.fromkeys(insts[0]) if all(i in set(x) for x in insts)] if insts and insts[0] else []
            slow = sorted((s for s in w.get("stages", []) if s["delay_ns"] is not None and s["load_pf"] is not None),
                          key=lambda s: -s["delay_ns"])[:5]
            cl.append({
                "check": check, "corner": corner, "path_group": group, "launch_clock": lc, "capture_clock": cc,
                "endpoint_stem": estem, "endpoint_pins": sorted({_pin_kind(p["endpoint"]) for p in paths}),
                "endpoints": len(paths),
                "startpoint_stems": dict(Counter(stem(p["startpoint"]) for p in paths).most_common(6)),
                "worst_slack_ns": w["slack_ns"], "tns_ns": round(sum(min(p["slack_ns"], 0.0) for p in paths), 6),
                **({"required_slack_ns": need, "failing_endpoints": sum(1 for p in paths if p["slack_ns"] < 0),
                    "passing_below_routing_margin": sum(1 for p in paths if p["slack_ns"] >= 0),
                    "total_shortfall_to_margin_ns": round(sum(need - p["slack_ns"] for p in paths), 6),
                    "endpoint_slacks_ns": {p["endpoint"]: p["slack_ns"] for p in paths}} if need is not None else {}),
                "logic_depth": [min(p["depth"] for p in paths), max(p["depth"] for p in paths)],
                "worst_path": {k: w[k] for k in ("startpoint", "endpoint", "slack_ns", "arrival_ns", "required_ns")},
                "instances_on_every_path": len(shared),
                "slowest_stages_of_worst_path": [
                    {"pin": s["pin"], "cell": s["cell"], "net": s["net"], "delay_ns": s["delay_ns"], "slew_ns": s["slew_ns"],
                     "load_pf": s["load_pf"], "fanout": nl.fanout(s["net"]) if nl and s["net"] else None} for s in slow],
                "_paths": paths, "_shared": shared,
            })
        cl.sort(key=lambda c: (c["tns_ns"], -c.get("total_shortfall_to_margin_ns", 0.0)))
        for i, c in enumerate(cl, 1):
            c["id"] = f"{'S' if check == 'setup' else 'H'}{i:02d}"
        out += cl
    return out


def hotspots(report: dict, nl: N.Netlist, top: int = 25) -> list[dict]:
    """Instances that lie on the most violating setup paths."""
    count, worst = Counter(), {}
    for p in report["corners"][SETUP_CORNER]["violators"]["setup"]:
        for s in p.get("stages", []):
            if s["delay_ns"] is None or s["load_pf"] is None or "/" not in s["pin"]:
                continue
            inst = s["pin"].split("/")[0]
            count[inst] += 1
            if inst not in worst or s["delay_ns"] > worst[inst]["delay_ns"]:
                worst[inst] = s
    return [{"instance": i, "cell": worst[i]["cell"], "violating_paths_through": n, "max_stage_delay_ns": worst[i]["delay_ns"],
             "slew_ns": worst[i]["slew_ns"], "load_pf": worst[i]["load_pf"], "net": worst[i]["net"],
             "fanout": nl.fanout(worst[i]["net"]) if worst[i]["net"] else None} for i, n in count.most_common(top)]


def has_guard(report: dict) -> bool:
    return "drv_guard" in report["corners"][SETUP_CORNER]


def drv_rows(report: dict, guard: bool = False) -> dict:
    """kind -> violating rows for the setup corner, read from the run's drv.json (or drv_guard.json: the guard-band view)."""
    import json
    from .paths import ROOT
    detail = json.loads((ROOT / report["corners"][SETUP_CORNER]["drv_guard" if guard else "drv"]["detail"]).read_text())
    return detail


def drv_clusters(report: dict, nl: N.Netlist, port_drive=None, guard: bool = False) -> dict:
    """`port_drive(port)` -> the SDC lines that set the drive of an input port (given by the caller)."""
    detail = drv_rows(report, guard)
    nets = {}
    for kind in ("max_slew", "max_capacitance"):
        for row in detail[kind]:
            pin = row["pin"]
            if "/" in pin:
                inst, p = pin.split("/")
                net = nl.net_of(inst, p) if inst in nl.insts else None
            else:
                net = nl.assigns.get(pin, pin)   # an output port bit: the net it is assigned from
            if net is None:
                continue
            d = nets.setdefault(net, {"net": net, "max_slew_pins": 0, "max_capacitance_pins": 0, "worst_slew_slack_ns": 0.0,
                                      "worst_slew_ns": 0.0, "worst_cap_slack_pf": 0.0})
            if kind == "max_slew":
                d["max_slew_pins"] += 1
                if row["slack"] < d["worst_slew_slack_ns"]:
                    d["worst_slew_slack_ns"], d["worst_slew_ns"] = row["slack"], row["value"]
            else:
                d["max_capacitance_pins"] += 1
                d["worst_cap_slack_pf"] = min(d["worst_cap_slack_pf"], row["slack"])
    for net, d in nets.items():
        drv = nl.driver.get(net)
        d["fanout"] = nl.fanout(net)
        d["output_ports"] = len(nl.out_ports(net))
        d["driver"] = None if drv is None else (f"port {drv[1]}" if drv[0] == "<port>" else f"{drv[0]}/{drv[1]}")
        d["driver_cell"] = nl.cell(drv[0]) if drv and drv[0] != "<port>" else None
        d["driver_kind"] = "undriven" if drv is None else "input_port" if drv[0] == "<port>" else "cell"
        if d["driver_kind"] == "input_port":   # driver_cell is null because no cell drives the net, not because of a parsing gap
            d["driver_port"] = drv[1]
            if port_drive:
                d["port_drive_constraints"] = port_drive(drv[1])
    rows = sorted(nets.values(), key=lambda d: (-(d["max_slew_pins"] + d["max_capacitance_pins"]), d["worst_slew_slack_ns"]))
    for i, d in enumerate(rows, 1):
        d["id"] = f"D{i:03d}"
    return {"corner": SETUP_CORNER, "view": report["corners"][SETUP_CORNER]["drv_guard"]["view"] if guard else "global-route estimate",
            "violating_pins": {k: len(detail[k]) for k in ("max_slew", "max_capacitance", "max_fanout")},
            "nets_with_violations": len(rows), "nets": rows}


def public(c: dict) -> dict:
    return {k: v for k, v in c.items() if not k.startswith("_")}
