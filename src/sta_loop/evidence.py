"""Structural evidence from the netlist. Each check returns CONFIRMED or NOT_CONFIRMED with reasons.

These are the only accepted proofs for a reset false path (reset synchronizer)
and the supporting evidence for a clock-domain-crossing finding (two-flop synchronizer).
"""
from . import netlist as N


def _async_pins(cell: str) -> set:
    ff = N.libinfo()[cell]["ff"] or {}
    return {v.strip("!() ") for k, v in ff.items() if k in ("clear", "preset")}


def clock_root(nl: N.Netlist, inst: str) -> str | None:
    cell = nl.cell(inst)
    for pin, a in N.libinfo()[cell]["pins"].items():
        if a["clock"]:
            d = nl.root_driver(nl.net_of(inst, pin))
            return d[1] if d[0] == "<port>" else f"{d[0]}/{d[1]}"
    return None


def _data_pin(cell: str) -> str:
    ns = (N.libinfo()[cell]["ff"] or {}).get("next_state", "")
    return "D" if "D" in N.libinfo()[cell]["pins"] else ns


BETWEEN_NOTE = ("buffers or delay cells sit between synchronizer stages. The structure is intact (they carry the same signal), so the "
                "verdict does not depend on them; but their delay is taken from the time the first stage has to settle before the "
                "next stage samples it. Report it; whether that margin is acceptable is a human decision (this tool computes no MTBF).")


def _between(nl: N.Netlist, a: str, b: str, cells: list) -> dict:
    return {"from": a, "to": b, "cells": [{"instance": c, "cell": nl.cell(c)} for c in cells]}


def reset_synchronizer(nl: N.Netlist, port: str) -> dict:
    """Is `port` an asynchronous reset that only feeds a reset synchronizer?"""
    reasons, chain, between = [], [], []
    if nl.ports.get(port) != "input":
        return {"kind": "reset_synchronizer", "verdict": "NOT_CONFIRMED", "port": port, "reasons": [f"{port} is not an input port"]}
    # The port may reach the flops directly or through buffers / inverters only (an active-high
    # reset feeding active-low set/clear pins needs an inverter).
    loads, todo, through, seen = [], [port], [], set()
    while todo:
        net = todo.pop()
        for inst, pin in nl.loads.get(net, []):
            cell = nl.cell(inst)
            pins = N.libinfo()[cell]["pins"]
            ins = [p for p, a in pins.items() if a["dir"] == "input"]
            outs = [p for p, a in pins.items() if a["dir"] == "output"]
            if not N.is_flop(cell) and len(ins) == 1 and len(outs) == 1 and inst not in seen:
                seen.add(inst)
                through.append(inst)
                todo.append(nl.net_of(inst, outs[0]))
            else:
                loads.append((inst, pin))
    if not loads:
        reasons.append("port drives nothing")
    flops = []
    for inst, pin in loads:
        cell = nl.cell(inst)
        if not N.is_flop(cell) or pin not in _async_pins(cell):
            reasons.append(f"{inst}/{pin} ({cell}) is not an asynchronous set/clear pin: the port reaches data logic")
        else:
            flops.append(inst)
    if not reasons:
        clocks = {clock_root(nl, f) for f in flops}
        if len(clocks) != 1:
            reasons.append(f"synchronizer flops are on different clocks: {sorted(map(str, clocks))}")
        heads = [f for f in flops if (nl.root_driver(nl.net_of(f, _data_pin(nl.cell(f)))) or ("",))[0] not in ("<port>", "<undriven>")
                 and nl.cell(nl.root_driver(nl.net_of(f, _data_pin(nl.cell(f))))[0]).endswith("conb_1")]
        if len(heads) != 1:
            reasons.append(f"expected exactly one first-stage flop with a constant D input, found {len(heads)}")
        else:
            cur, chain = heads[0], [heads[0]]
            while True:
                # Buffers and delay cells between two stages (an ECO may put them there) do not change the structure:
                # they are looked through exactly as the function gate does. Anything else in the way ends the chain.
                s = nl.sinks(nl.net_of(cur, "Q"))
                nxt = s["loads"]
                if (len(nxt) == 1 and not s["ports"] and nxt[0][0] in flops and nxt[0][0] not in chain
                        and nxt[0][1] == _data_pin(nl.cell(nxt[0][0]))):
                    between += [_between(nl, cur, nxt[0][0], s["through"])] if s["through"] else []
                    cur = nxt[0][0]
                    chain.append(cur)
                else:
                    break
            if len(chain) < 2:
                reasons.append("first-stage output does not feed a second flop directly and exclusively (buffers and delay cells are looked through; logic, a second load or an output port are not)")
            if set(chain) != set(flops):
                reasons.append(f"flops reset by the port but outside the chain: {sorted(set(flops) - set(chain))}")
    return {
        "kind": "reset_synchronizer", "port": port,
        "verdict": "CONFIRMED" if not reasons else "NOT_CONFIRMED",
        "chain": chain, "clock": clock_root(nl, chain[0]) if chain else None,
        "synchronized_output_net": nl.net_of(chain[-1], "Q") if chain else None,
        "through_buffers_or_inverters": through,
        "cells_between_stages": between, **({"note_cells_between_stages": BETWEEN_NOTE} if between else {}),
        "facts": [f"{port} reaches only asynchronous set/clear pins of {len(flops)} flops"
                  + (f", through {len(through)} buffer/inverter cells" if through else ""),
                  "first stage D is tied to a constant", f"{len(chain)} flops in series on one clock"] if not reasons else [],
        "reasons": reasons,
    }


def crossing_synchronizers(nl: N.Netlist, endpoints: list[str]) -> dict:
    """For capture flops of a cross-clock path: is each the first stage of a two-flop synchronizer?"""
    rows, ok = [], True
    for ep in endpoints:
        inst = ep.split("/")[0]
        row = {"endpoint": ep}
        if inst not in nl.insts or not N.is_flop(nl.cell(inst)):
            row["verdict"], row["reason"] = "NOT_CONFIRMED", "endpoint is not a flop"
        else:
            src = nl.root_driver(nl.net_of(inst, _data_pin(nl.cell(inst))))
            s = nl.sinks(nl.net_of(inst, "Q"))   # buffers and delay cells after the first stage are looked through
            loads = s["loads"]
            if src[0] in ("<port>", "<undriven>") or not N.is_flop(nl.cell(src[0])):
                row["verdict"], row["reason"] = "NOT_CONFIRMED", "data input is not driven directly by a flop (logic or a port in the crossing)"
            elif len(loads) != 1 or s["ports"] or not N.is_flop(nl.cell(loads[0][0])) or loads[0][1] != _data_pin(nl.cell(loads[0][0])):
                row["verdict"], row["reason"] = "NOT_CONFIRMED", ("first stage does not feed exactly one flop (buffers and delay cells are looked "
                                                                  "through; logic, a second load or an output port are not)")
            elif clock_root(nl, loads[0][0]) != clock_root(nl, inst):
                row["verdict"], row["reason"] = "NOT_CONFIRMED", "second stage is on a different clock"
            else:
                row |= {"verdict": "CONFIRMED", "launch_flop": src[0], "launch_clock": clock_root(nl, src[0]),
                        "stage1": inst, "stage2": loads[0][0], "capture_clock": clock_root(nl, inst)}
                if s["through"]:
                    row |= {"cells_between_stages": [_between(nl, inst, loads[0][0], s["through"])], "note_cells_between_stages": BETWEEN_NOTE}
        ok &= row["verdict"] == "CONFIRMED"
        rows.append(row)
    return {"kind": "crossing_synchronizers", "verdict": "CONFIRMED" if ok and rows else "NOT_CONFIRMED", "endpoints": rows}
