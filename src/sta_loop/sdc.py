"""Constraint handling: listing, what-if analysis, and proof-backed proposals.

The loop never edits constraints. A proposal is written to <ws>/proposed/ and
needs (1) a proof artifact produced by this tool and (2) human approval.
Protected constraints cannot be proposed at all; they are reported as findings.
"""
import fnmatch
import hashlib
import json
import time
from pathlib import Path

from . import cluster, netlist as N, run as R, ws as W
from .paths import ROOT, rel

PROTECTED = {"create_clock", "create_generated_clock", "set_clock_uncertainty", "set_clock_latency", "set_propagated_clock",
             "set_input_delay", "set_output_delay", "set_input_transition", "set_driving_cell", "set_load",
             "set_clock_groups", "set_case_analysis", "set_disable_timing", "set_clock_transition"}
EXCEPTIONS = {"set_false_path", "set_multicycle_path", "set_max_delay", "set_min_delay"}


class SdcError(RuntimeError):
    pass


def entries(text: str) -> list[dict]:
    out, buf, start = [], "", None
    for n, ln in enumerate(text.splitlines(), 1):
        if start is None:
            start = n
        buf += ln.rstrip("\\")
        if ln.endswith("\\"):
            continue
        s = buf.strip()
        if s and not s.startswith("#"):
            cmd = s.split()[0]
            kind = ("protected" if cmd in PROTECTED else "exception" if cmd in EXCEPTIONS
                    else "variable" if cmd == "set" else "other")
            out.append({"line": start, "last_line": n, "command": cmd, "kind": kind, "text": s})
        buf, start = "", None
    return out


def listing(st: dict) -> dict:
    text = (ROOT / st["sdc"]).read_text()
    return {"sdc": st["sdc"], "entries": entries(text),
            "note": "kind=protected: the loop may not change these, report suspected errors as findings. "
                    "kind=exception: timing exceptions; each one needs a justification that can be checked."}


def whatif(ws, st: dict, drop: list[int] = (), replace: tuple | None = None, add: list[str] = ()) -> dict:
    """Timing with the constraints changed for analysis only: exceptions removed, one line replaced
    (protected lines included), and/or lines added. Nothing is applied or proposed."""
    text = (ROOT / st["sdc"]).read_text()
    ents = {e["line"]: e for e in entries(text)}
    drop, add = list(drop or []), list(add or [])
    bad = [n for n in drop if n not in ents or ents[n]["kind"] != "exception"]
    if bad:
        raise SdcError(f"lines {bad} are not timing exceptions; --drop-line only removes set_false_path / set_multicycle_path / set_max_delay / set_min_delay")
    for t in add:
        if not t.split() or t.split()[0] not in PROTECTED | EXCEPTIONS:
            raise SdcError(f"--add-line must be one constraint command, got: {t!r}")
    lines = text.splitlines()
    gone = {i for n in drop for i in range(ents[n]["line"], ents[n]["last_line"] + 1)}
    change = {"removed": [ents[n]["text"] for n in drop], "added": add}
    if replace is not None:
        line, new_text = replace
        if line not in ents:
            raise SdcError(f"line {line} is not a constraint line")
        if line in drop:
            raise SdcError(f"line {line} is both dropped and replaced")
        e = ents[line]
        if not new_text.split() or new_text.split()[0] != e["command"]:
            raise SdcError(f"the replacement must be the same command ({e['command']}) with different arguments")
        lines[e["line"] - 1] = new_text
        gone |= set(range(e["line"] + 1, e["last_line"] + 1))
        change["replaced"] = {"line": line, "was": e["text"], "now": new_text}
    if not (drop or add or replace):
        raise SdcError("give --drop-line, --replace-line or --add-line")
    out = W.path(ws) / "whatif"
    out.mkdir(exist_ok=True)
    kind = "-".join(k for k, on in (("drop", drop), ("replace", replace), ("add", add)) if on)
    f = out / f"{kind}_{len(list(out.glob('*.sdc')))}.sdc"
    f.write_text("\n".join([ln for i, ln in enumerate(lines, 1) if i not in gone] + add) + "\n")
    rep = W.sta(ws, st, st["current"], f, f"whatif-{kind}")
    W.save(ws, st)
    nl = N.read(ROOT / st["current"]["netlist"])
    return {"what_if": "analysis only: constraints unchanged, nothing applied or proposed", **change,
            "run_id": rep["run_id"], "headline": R.headline(rep),
            "clusters": [cluster.public(c) | {"slowest_stages_of_worst_path": None} for c in cluster.timing_clusters(rep, nl)][:12]}


def whatif_drop(ws, st: dict, lines: list[int]) -> dict:
    return whatif(ws, st, drop=lines)


def whatif_replace(ws, st: dict, line: int, new_text: str) -> dict:
    r = whatif(ws, st, replace=(line, new_text))
    return r | {"was": r["replaced"]["was"], "now": r["replaced"]["now"]}


def _match(nl: N.Netlist, pattern: str) -> list[str]:
    return [i for i in nl.insts if fnmatch.fnmatchcase(i, pattern)]


def _proof(st: dict, proof_id: str) -> dict:
    for p in st["proofs"]:
        if p["id"] == proof_id:
            return json.loads((ROOT / p["result"]).read_text()) | {"id": proof_id}
    raise SdcError(f"no proof {proof_id} in this workspace")


def propose(ws, st: dict, kind: str, proof_id: str, reason: str) -> dict:
    proof = _proof(st, proof_id)
    nl = N.read(ROOT / st["current"]["netlist"])
    if kind == "multicycle":
        if proof.get("kind") != "multicycle" or proof["verdict"] != "PROVEN":
            raise SdcError(f"proof {proof_id} is {proof.get('kind')}/{proof['verdict']}; a multicycle proposal needs a PROVEN multicycle proof")
        for f in proof["rtl"]:
            if hashlib.sha256((ROOT / f["path"]).read_bytes()).hexdigest() != f["sha256"]:
                raise SdcError("RTL changed since the proof was made")
        n = proof["setup_cycles"]
        pats = {}
        for side in ("launch", "capture"):
            pats[side] = [f"{r}*" for r in proof[side]]
            for pat, reg in zip(pats[side], proof[side]):
                hits = _match(nl, pat)
                stray = [i for i in hits if not N.is_flop(nl.cell(i)) or cluster.stem(i) != reg]
                if not hits or stray:
                    raise SdcError(f"pattern {pat} matches {len(hits)} cells, {len(stray)} of them outside the proven register {reg}: {stray[:5]}")
        frm, to = " ".join(pats["launch"]), " ".join(pats["capture"])
        lines = [f"set_multicycle_path {n} -setup -from [get_cells {{{frm}}}] -to [get_cells {{{to}}}]",
                 f"set_multicycle_path {n - 1} -hold  -from [get_cells {{{frm}}}] -to [get_cells {{{to}}}]"]
    elif kind == "reset_false_path":
        if proof.get("kind") != "reset_synchronizer" or proof["verdict"] != "CONFIRMED":
            raise SdcError(f"proof {proof_id} is {proof.get('kind')}/{proof['verdict']}; a reset false path needs a CONFIRMED reset synchronizer")
        if proof["netlist_sha256"] != R.sha256(ROOT / st["current"]["netlist"]):
            raise SdcError("netlist changed since the structural check; run check-reset-sync again")
        lines = [f"set_false_path -from [get_ports {proof['port']}]"]
    else:
        raise SdcError("only `multicycle` and `reset_false_path` can be proposed. Clock periods, uncertainty, I/O delays, "
                       "clock groups, case analysis and disable_timing are protected: record a finding instead.")
    existing = (ROOT / st["sdc"]).read_text()
    if any(ln in existing for ln in lines):
        raise SdcError("this constraint is already present")
    pid = f"P{len(st['proposals']) + 1:02d}"
    pdir = W.path(ws) / "proposed"
    pdir.mkdir(exist_ok=True)
    header = [f"# PROPOSED by sta-loop, NOT APPLIED. Needs human approval. Proposal {pid}.", f"# Reason: {reason}",
              f"# Proof: {proof_id} ({proof['kind']}, {proof['verdict']})"]
    (pdir / f"{pid}.sdc").write_text("\n".join(header + lines) + "\n")
    trial = pdir / f"{pid}.whatif.sdc"
    trial.write_text(existing.rstrip("\n") + "\n" + "\n".join(lines) + "\n")
    rep = W.sta(ws, st, st["current"], trial, f"whatif-{pid}")
    rec = {"id": pid, "kind": kind, "status": "pending_human_approval", "lines": lines, "reason": reason, "proof": proof_id,
           "file": rel(pdir / f"{pid}.sdc"), "created": time.strftime("%Y-%m-%dT%H:%M:%S"),
           "what_if": {"note": "timing if this proposal alone were approved; not applied", "run_id": rep["run_id"],
                       "before_run_id": st["current"]["run_id"], "headline": R.headline(rep)}}
    st["proposals"].append(rec)
    W.save(ws, st)
    return rec


def approve(ws, st: dict, pid: str, approved_by: str) -> dict:
    """Human action. Applies an approved proposal to the workspace's effective constraints."""
    rec = next((p for p in st["proposals"] if p["id"] == pid), None)
    if rec is None or rec["status"] != "pending_human_approval":
        raise SdcError(f"{pid} is not a pending proposal")
    rec |= {"status": "approved", "approved_by": approved_by, "approved": time.strftime("%Y-%m-%dT%H:%M:%S")}
    eff = W.path(ws) / "effective.sdc"
    text = (ROOT / st["sdc_original"]).read_text().rstrip("\n") + "\n"
    for p in st["proposals"]:
        if p["status"] == "approved":
            text += f"# approved proposal {p['id']} by {p['approved_by']} (proof {p['proof']})\n" + "\n".join(p["lines"]) + "\n"
    eff.write_text(text)
    st["sdc"] = rel(eff)
    rep = W.sta(ws, st, st["current"], eff, f"approved-{pid}")
    st["current"]["run_id"] = rep["run_id"]
    W.save(ws, st)
    return {"approved": pid, "run_id": rep["run_id"], "headline": R.headline(rep)}
