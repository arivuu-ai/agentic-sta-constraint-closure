"""Structural reader for the gate-level netlist and the facts needed from Liberty.

Used for structure only (who drives what, which cell is a flop or a buffer).
Never used to compute timing: all timing numbers come from OpenSTA.
"""
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .paths import BUILD, CORNERS, SETUP_CORNER

CELL_RE = re.compile(r'^\s*cell \("([^"]+)"\) \{', re.M)
PIN_RE = re.compile(r'^\s*pin \("([^"]+)"\) \{', re.M)
FF_RE = re.compile(r'^\s*ff \("\w+","\w+"\) \{(.*?)\}', re.M | re.S)
ATTR_RE = re.compile(r'^\s*(\w+) : "?([^";]+)"?;', re.M)
INST_RE = re.compile(r"^\s*(sky130_fd_sc_hd__\w+)\s+(\\\S+|\w+)\s*\((.*?)\);", re.M | re.S)
CONN_RE = re.compile(r"\.(\w+)\(\s*(\\\S+|[^\s()]*)\s*\)")
ASSIGN_RE = re.compile(r"^\s*assign\s+(\\\S+|[\w\[\]]+)\s*=\s*(\\\S+|[\w\[\]]+)\s*;", re.M)
PORT_RE = re.compile(r"^\s*(input|output)\s+(?:\[(\d+):(\d+)\]\s+)?(\\\S+|\w+)\s*;", re.M)


def _name(s: str) -> str:
    return s[1:] if s.startswith("\\") else s


@lru_cache(maxsize=1)
def libinfo() -> dict:
    """cell -> {area, pins: {name: {dir, function, clock}}, ff: {clear, preset, clocked_on, next_state} | None}"""
    lib = CORNERS[SETUP_CORNER]
    cache = BUILD / "libinfo.json"
    stamp = f"{lib.stat().st_size}:{int(lib.stat().st_mtime)}"
    if cache.exists():
        d = json.loads(cache.read_text())
        if d.get("stamp") == stamp and d.get("v") == 2:
            return d["cells"]
    text = lib.read_text()
    starts = [(m.start(), m.group(1)) for m in CELL_RE.finditer(text)]
    cells = {}
    for i, (pos, name) in enumerate(starts):
        body = text[pos: starts[i + 1][0] if i + 1 < len(starts) else len(text)]
        pins = {}
        pstarts = [(m.start(), m.group(1)) for m in PIN_RE.finditer(body)]
        for j, (pp, pn) in enumerate(pstarts):
            pbody = body[pp: pstarts[j + 1][0] if j + 1 < len(pstarts) else len(body)]
            a = {}
            for k, v in ATTR_RE.findall(pbody):
                a.setdefault(k, v.strip())
            pins[pn] = {"dir": a.get("direction"), "function": a.get("function"), "clock": a.get("clock") == "true"}
        ff = FF_RE.search(body)
        area = re.search(r"^\s*area\s*:\s*([\d.]+)\s*;", body, re.M)
        cells[name] = {"area": float(area.group(1)) if area else None, "pins": pins,
                       "ff": dict(ATTR_RE.findall(ff.group(1))) if ff else None}
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"stamp": stamp, "v": 2, "cells": cells}))
    return cells


def is_buffer(cell: str) -> bool:
    """A cell whose single output is exactly its single input."""
    c = libinfo().get(cell)
    if not c or c["ff"]:
        return False
    ins = [p for p, a in c["pins"].items() if a["dir"] == "input"]
    outs = [(p, a) for p, a in c["pins"].items() if a["dir"] == "output"]
    return len(ins) == 1 and len(outs) == 1 and (outs[0][1]["function"] or "").strip("() ") == ins[0]


def is_flop(cell: str) -> bool:
    c = libinfo().get(cell)
    return bool(c and c["ff"])


def function_signature(cell: str) -> tuple:
    """Pins and logic function, ignoring drive strength. Two cells with the same signature are swappable."""
    c = libinfo()[cell]
    return (tuple(sorted((p, a["dir"], a["function"] or "") for p, a in c["pins"].items())),
            tuple(sorted((c["ff"] or {}).items())))


@dataclass
class Netlist:
    insts: dict = field(default_factory=dict)      # name -> (cell, {pin: net})
    ports: dict = field(default_factory=dict)      # bit name -> "input" | "output"
    driver: dict = field(default_factory=dict)     # net -> (inst, pin) or ("<port>", name)
    loads: dict = field(default_factory=dict)      # net -> [(inst, pin)]
    assigns: dict = field(default_factory=dict)    # output port bit -> the net it is assigned from (`assign port = net;`)

    def cell(self, inst: str) -> str:
        return self.insts[inst][0]

    def net_of(self, inst: str, pin: str) -> str | None:
        return self.insts[inst][1].get(pin)

    def root_driver(self, net: str) -> tuple:
        """Follow buffers backwards to the real source of a net."""
        seen = set()
        while True:
            if net not in self.driver and net in self.assigns:
                net = self.assigns[net]
            d = self.driver.get(net)
            if d is None or d[0] == "<port>" or not is_buffer(self.cell(d[0])) or net in seen:
                return d if d is not None else ("<undriven>", net)
            seen.add(net)
            inp = next(p for p, a in libinfo()[self.cell(d[0])]["pins"].items() if a["dir"] == "input")
            net = self.net_of(d[0], inp)

    def sinks(self, net: str) -> dict:
        """What a net really feeds, looking forward through buffers (the same cells `root_driver` and `canonical`
        look through, delay cells included): the non-buffer input pins reached, the buffers passed on the way,
        and the output ports reached. Structure only."""
        loads, through, ports, todo, seen = [], [], [], [net], set()
        while todo:
            n = todo.pop()
            if n in seen:
                continue
            seen.add(n)
            ports += self.out_ports(n)
            for inst, pin in self.loads.get(n, []):
                if is_buffer(self.cell(inst)):
                    through.append(inst)
                    todo += [x for p, x in self.insts[inst][1].items() if libinfo()[self.cell(inst)]["pins"].get(p, {}).get("dir") == "output"]
                else:
                    loads.append((inst, pin))
        return {"loads": loads, "through": through, "ports": ports}

    def fanout(self, net: str) -> int:
        return len(self.loads.get(net, []))

    def out_ports(self, net: str) -> list:
        """Output ports this net drives (the port is the net itself, or is assigned from it)."""
        return ([net] if self.ports.get(net) == "output" else []) + [p for p, n in self.assigns.items() if n == net and self.ports.get(p) == "output"]

    def canonical(self) -> dict:
        """Logic view with buffers removed: every non-buffer input pin and every output port,
        mapped to its root driver. Equal views = same function for buffer/resize edits."""
        view = {}
        for name, (cell, conns) in self.insts.items():
            if is_buffer(cell):
                continue
            pins = libinfo()[cell]["pins"]
            view[name] = (function_signature(cell),
                          tuple(sorted((p, self.root_driver(n)) for p, n in conns.items() if pins.get(p, {}).get("dir") == "input")))
        for p, d in self.ports.items():
            if d == "output":
                view[f"<port>{p}"] = self.root_driver(p)
        return view


def read(path: Path) -> Netlist:
    text = Path(path).read_text()
    nl = Netlist()
    lib = libinfo()
    for d, hi, lo, name in PORT_RE.findall(text):
        name = _name(name)
        if hi:
            for i in range(min(int(hi), int(lo)), max(int(hi), int(lo)) + 1):
                nl.ports[f"{name}[{i}]"] = d
        else:
            nl.ports[name] = d
    for p, d in nl.ports.items():
        if d == "input":
            nl.driver[p] = ("<port>", p)
    nl.assigns = {_name(a): _name(b) for a, b in ASSIGN_RE.findall(text)}
    for cell, inst, body in INST_RE.findall(text):
        if cell not in lib:
            continue  # physical-only cell
        inst = _name(inst)
        conns = {pin: _name(net) for pin, net in CONN_RE.findall(body) if net}
        nl.insts[inst] = (cell, conns)
        for pin, net in conns.items():
            d = lib[cell]["pins"].get(pin, {}).get("dir")
            if d == "output":
                nl.driver[net] = (inst, pin)
            elif d == "input":
                nl.loads.setdefault(net, []).append((inst, pin))
    return nl


DONT_USE = ("lpflow", "probe", "clkdly", "dlygate", "dlymetal")


def usable(cell: str) -> bool:
    """Cells excluded from synthesis (special-purpose) are not valid ECO targets either."""
    return not any(k in cell for k in DONT_USE)
