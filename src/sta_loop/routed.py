"""Routed ECO mode: ECOs made inside a detailed route that is kept, gated on parasitics extracted from it.

Why: every `signoff` routes the global-routed design in force from scratch, and two routes of nearly the same design
give single nets different extracted capacitance. Fixing the extracted violators of one route in the global-routed
design and routing again therefore leaves a few new violators in the next route (docs/results/g4-extracted-design-rules.md).
A routed ECO keeps the route it was measured on: the patch is applied to the routed database, every cell outside the
patch is held in place, only the nets on the patch's cells are routed again (OpenROAD's detailed router keeps the wires
of every other net), and parasitics are extracted again (designs/picorv32/eco_routed.tcl, phys.eco_routed).

How it fits the loop:
- Start: `eco --routed` takes the routed design of the latest signoff, which must be of the design in force. Nothing
  changes until a routed ECO is accepted. From then on the design in force is the routed one (state.json
  current.parasitics = "extracted"); every later `eco` is routed, and `drv`, `clusters`, `path`, `whatif` and the gates
  read extracted parasitics. The global-routed design is not used again.
- Gates: the same six, unchanged, measured on extracted parasitics before and after. The guard band is a stand-in for
  extraction on the global-route estimate and is not applied to extracted parasitics; the hold routing margin still is
  (it only adds checks). Gate 5 also requires that the route has no more route (DRC) violations than before.
- Retry/auto-trim, budget, constraint-bug paths and gate views: unchanged. Every attempt holds the cells outside the
  patch in place (moving a neighbour would break its wires); the in-run design-rule check of the global-route flow is
  not used (it measures the estimate).
- `signoff` of a routed design in force extracts the kept route again (no re-route) and re-times it.
"""
import json

from . import phys, ws as W
from .paths import ROOT, rel


def source(st: dict) -> dict:
    """The routed design a routed ECO starts from: the routed design in force, or the route of the latest signoff."""
    cur = st["current"]
    if W.routed(cur):
        return cur
    done = st.get("signoffs") or []
    if not done:
        raise W.WsError("a routed ECO needs a detailed route: run `signoff` first (it routes the design in force)")
    s = done[-1]
    rec = json.loads((ROOT / s["record"]).read_text())
    if s["design_revision"] != cur["seq"] or not rec.get("netlist_unchanged", True):
        raise W.WsError(f"the latest signoff {s['id']} is of design revision {s['design_revision']}, the design in force is revision "
                        f"{cur['seq']}: run `signoff` on the design in force first, then `eco --routed`")
    ph = json.loads((ROOT / s["files"] / "phys.json").read_text())
    if not (ROOT / ph["db"]).exists():
        raise W.WsError(f"the routed database of signoff {s['id']} is gone ({ph['db']}); run `signoff` again")
    if ph.get("extraction") != phys.EXTRACTION:
        # A signoff whose parasitics were extracted inside the routing run: the route is measured again the way every
        # routed ECO measures it (extraction of the written database in a fresh process), once, and kept beside it.
        d = ROOT / s["files"] / "extracted_again"
        f = d / "phys.json"
        if not f.exists():
            d.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(phys.reextract(ROOT / ph["db"], d), indent=1))
        ph = json.loads(f.read_text())
    return {"netlist": ph["netlist"], "spef": ph["spef"], "db": ph["db"], "seq": cur["seq"], "parasitics": "extracted",
            "route": {"made_by": f"signoff {s['id']}", "route_drc_violations": s["route_drc_violations"],
                      "drc_report": rel(ROOT / s["files"] / "route_drc.rpt")}}


def in_force(eid: str, ph: dict) -> dict:
    """Fields of state.json `current` for an accepted routed ECO."""
    return {"parasitics": "extracted", "route": {"made_by": f"routed eco {eid}", "route_drc_violations": ph["route"]["route_drc_violations"],
                                                 "drc_report": ph["route"]["drc_report"]}}


def record(cur: dict, ph: dict, steps: list) -> dict:
    """The routed part of an ECO record: the route it started from and what the place-and-route run of the kept attempt did."""
    return {"started_from": cur["route"]["made_by"], "route_drc_violations": [cur["route"]["route_drc_violations"], ph["route"]["route_drc_violations"]],
            "rerouted_nets": ph["route"]["rerouted_nets"], "seconds": ph["route"]["seconds"], "attempts": len(steps),
            "parasitics": "extracted from the kept detailed route (OpenRCX)"}


def describe(st: dict) -> dict:
    """For `status` and `report`: which kind of design is in force."""
    cur = st["current"]
    if not W.routed(cur):
        return {"routing": "global route", "parasitics": "global-route estimate",
                "routed_eco": "not started: `eco --routed` starts it from the routed design of the latest signoff, which must be of the design in force"}
    first = next((e["id"] for e in st["eco"] if e.get("routed") and e["accepted"]), None)
    return {"routing": "detailed route, kept", "parasitics": "extracted (OpenRCX) from that route", "route_made_by": cur["route"]["made_by"],
            "route_drc_violations": cur["route"]["route_drc_violations"], "routed_since": first,
            "note": "every ECO is a routed ECO now; `signoff` extracts this route again without re-routing it"}
