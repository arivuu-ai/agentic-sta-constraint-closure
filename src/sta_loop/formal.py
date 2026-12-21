"""Formal check of a multicycle claim on the RTL, with Yosys (k-induction).

Claim for `set_multicycle_path N -setup -from L -to C`:
  whenever a capture register in C is enabled to load, every launch register in L
  has held its value for the previous N cycles (so data had N cycles to settle).
The capture enable is taken from the structure of the elaborated RTL (the enable
of the flip-flops Yosys infers). A capture register with no enable loads every
cycle, so the claim can only hold if the launch registers never change.

Verdicts: PROVEN, REFUTED (counterexample exists), INCONCLUSIVE.
A PROVEN verdict also requires two sanity checks to be reachable, so the proof
is not vacuous: the capture enable can fire, and a launch register can change.
"""
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

from .paths import ROOT, rel

YOSYS = Path(sys.executable).parent / "yowasp-yosys"
MAX_STEPS = 40
FF_TYPES = {"$dff", "$dffe", "$adff", "$adffe", "$sdff", "$sdffe", "$sdffce", "$dffsr", "$dffsre", "$aldff", "$aldffe"}


class FormalError(RuntimeError):
    pass


def _yosys(script: Path, log: Path) -> str:
    p = subprocess.run([str(YOSYS), "-s", script.name], cwd=script.parent, capture_output=True, text=True, timeout=1800)
    log.write_text(p.stdout + p.stderr)
    return p.stdout + p.stderr


def _prep(rtl: list[Path], params: dict, work: Path, top: str) -> str:
    files = " ".join(str(Path(f).resolve()) for f in rtl)
    files = " ".join(f"-I{d}" for d in sorted({str(Path(f).resolve().parent) for f in rtl})) + " " + files
    ch = "\n".join(f"chparam -set {k} {v} {top}" for k, v in params.items())
    return f"read_verilog -sv {files}\n{ch}\nhierarchy -top {top}\nproc\nflatten\nmemory\nopt_expr\nopt_dff\nopt_clean\n"


def _sig(bit, names: dict) -> str:
    """Yosys signal expression for one bit id of the flattened design."""
    if isinstance(bit, str):
        return f"1'b{bit}" if bit in "01" else "1'b0"
    name, idx, width = names[bit]
    return name if width == 1 else f"{name}[{idx}]"


def prove_multicycle(rtl: list[Path], params: dict, launch: list[str], capture: list[str], cycles: int, work: Path, top: str = "soc_top") -> dict:
    """`launch` / `capture` are flattened RTL register names, e.g. u_cfg.cal_a."""
    if cycles < 2:
        raise FormalError("a multicycle claim needs N >= 2")
    work.mkdir(parents=True, exist_ok=True)
    prep = _prep(rtl, params, work, top)
    (work / "elab.ys").write_text(prep + "write_json elab.json\n")
    out = _yosys(work / "elab.ys", work / "elab.log")
    if not (work / "elab.json").exists():
        raise FormalError(f"RTL elaboration failed, see {work / 'elab.log'}:\n{out[-800:]}")
    mod = json.loads((work / "elab.json").read_text())["modules"][top]
    nets = mod["netnames"]
    names = {}
    for n, v in nets.items():   # prefer public names for readability
        for i, b in enumerate(v["bits"]):
            if not isinstance(b, str) and (b not in names or (names[b][0].startswith("$") and not n.startswith("$"))):
                names[b] = (n, i, len(v["bits"]))
    missing = [r for r in launch + capture if r not in nets]
    if missing:
        raise FormalError(f"not registers in the RTL: {missing} (use flattened names such as u_cfg.cal_a)")

    ffs = [c for c in mod["cells"].values() if c["type"] in FF_TYPES]
    q_owner = {b: c for c in ffs for b in c["connections"]["Q"]}
    # Bits tied to a constant (optimised-away flops) carry no data and are skipped; anything else must be a flop output.
    not_regs = [r for r in launch + capture if any(not isinstance(b, str) and b not in q_owner for b in nets[r]["bits"])
                or not any(b in q_owner for b in nets[r]["bits"] if not isinstance(b, str))]
    if not_regs:
        raise FormalError(f"not flip-flop outputs in the RTL: {not_regs}")
    reg_bits = {r: [b for b in nets[r]["bits"] if not isinstance(b, str)] for r in launch + capture}

    enables, always_on, clocks = [], [], set()
    for r in capture:
        for b in reg_bits[r]:
            c = q_owner[b]
            clocks.add(c["connections"]["CLK"][0])
            if "EN" in c["connections"]:
                pol = int(c["parameters"].get("EN_POLARITY", "1"), 2)
                e = (c["connections"]["EN"][0], pol)
                if e not in enables:
                    enables.append(e)
            elif r not in always_on:
                always_on.append(r)
    for r in launch:
        clocks |= {q_owner[b]["connections"]["CLK"][0] for b in reg_bits[r]}
    if len(clocks) != 1:
        raise FormalError("launch and capture registers are not all on one clock; this check does not apply")

    # Two conditions the induction below does not cover; either one makes the result INCONCLUSIVE (no proposal).
    # 1. The capture registers' load enable (or reset) must not depend combinationally on a launch register. The
    #    constraint relaxes every path from launch to capture, the one through the enable included: if the enable is
    #    computed from a launch value that has just changed, it can be sampled wrong, and the proof (which reasons about
    #    settled values) says nothing about that.
    # 2. Every register that launch, the enable or the reset depend on, through any number of register stages, must be
    #    on the same clock: the induction steps all registers together, which is not how another clock behaves.
    driver = {b: c for c in mod["cells"].values() if c["type"] not in FF_TYPES
              for p, bits in c["connections"].items() if c.get("port_directions", {}).get(p) == "output" for b in bits if not isinstance(b, str)}

    def cone(bits) -> set:
        """Register outputs and ports the given bits depend on combinationally."""
        seen, todo, ends = set(), [b for b in bits if not isinstance(b, str)], set()
        while todo:
            b = todo.pop()
            if b in seen:
                continue
            seen.add(b)
            c = driver.get(b)
            if c is None:
                ends.add(b)
                continue
            todo += [x for p, bs in c["connections"].items() if c.get("port_directions", {}).get(p) == "input" for x in bs if not isinstance(x, str)]
        return ends
    ctrl = [b for r in capture for q in reg_bits[r] for p in ("EN", "SRST", "ARST") for b in q_owner[q]["connections"].get(p, [])]
    lset = {b for r in launch for b in reg_bits[r]}
    blocked = None
    if cone(ctrl) & lset:
        blocked = ("the load enable or reset of the capture registers depends combinationally on a launch register: a multicycle from launch to "
                   "capture would also relax that path, which this check does not cover")
    else:
        seen, todo = set(), list(lset | (cone(ctrl) & set(q_owner)))
        while todo and blocked is None:
            b = todo.pop()
            if b in seen:
                continue
            seen.add(b)
            c = q_owner[b]
            if c["connections"]["CLK"][0] != next(iter(clocks)):
                blocked = f"{_sig(b, names)}, which the launch registers or the capture enable depend on, is a register of another clock: this check assumes one clock"
            todo += [x for p in ("D", "EN", "SRST", "ARST") for x in cone(c["connections"].get(p, [])) if x in q_owner]

    clk = _sig(clocks.pop(), names)
    en_terms = [(_sig(b, names) if pol else f"~{_sig(b, names)}") for b, pol in enables]
    enable_desc = "always enabled (no load enable on: " + ", ".join(always_on) + ")" if always_on else " | ".join(en_terms)
    lbits = [b for r in launch for b in reg_bits[r]]
    W = len(lbits)

    hist = "".join(f"    reg [{W - 1}:0] h{i};\n" for i in range(1, cycles))
    shift = "".join(f" h{i} <= {'l' if i == 1 else f'h{i - 1}'};" for i in range(1, cycles))
    eqs = " && ".join(f"({'l' if i == 1 else f'h{i - 1}'} == h{i})" for i in range(1, cycles))
    (work / "checker.v").write_text(f"""// Generated by sta-loop prove-mcp. N = {cycles}.
module mcp_chk #(parameter MODE = 0) (input clk, input en, input [{W - 1}:0] l);
{hist}    reg [{cycles - 1}:0] valid = 0;
    always @(posedge clk) begin{shift} valid <= {{valid[{cycles - 2}:0], 1'b1}}; end
    wire stable = {eqs};
    wire ok = valid[{cycles - 2}];
    always @* begin
        if (MODE == 0 && ok) assert (!en || stable);   // the claim
        if (MODE == 1 && ok) assert (!en);              // sanity: must be refutable (enable fires)
        if (MODE == 2 && ok) assert (l == h1);          // sanity: must be refutable (launch changes)
    end
endmodule
""")
    # Yosys signal lists: comma separated, most significant first, no spaces.
    en_expr = "1'b1" if always_on else ",".join(_sig(b, names) for b, _ in enables)
    en_w = 1 if always_on else len(enables)
    en_inv = f"{en_w}'b" + ("0" if always_on else "".join("0" if pol else "1" for _, pol in enables))
    l_expr = ",".join(_sig(b, names) for b in reversed(lbits))
    script = prep + f"""select -module {top}
add -output chk_en_bits {en_w}
add -output chk_l {W}
add -output chk_clk 1
connect -set chk_en_bits {en_expr}
connect -set chk_l {l_expr}
connect -set chk_clk {clk}
select -clear
write_json exposed.json
"""
    (work / "expose.ys").write_text(script)
    out = _yosys(work / "expose.ys", work / "expose.log")
    if not (work / "exposed.json").exists():
        raise FormalError(f"could not attach the checker, see {work / 'expose.log'}:\n{out[-800:]}")
    ports = json.loads((work / "exposed.json").read_text())["modules"][top]["ports"]
    ins = {p: len(v["bits"]) for p, v in ports.items() if v["direction"] == "input"}
    decl = "".join(f"    input [{w - 1}:0] {p},\n" for p, w in ins.items())
    conn = ", ".join(f".{p}({p})" for p in ins)
    tops = ""
    for mode in (0, 1, 2):
        tops += f"""module mcp_top{mode} (
{decl.rstrip().rstrip(',')}
);
    wire [{en_w - 1}:0] e; wire [{W - 1}:0] l; wire c;
    {top} dut ({conn}, .chk_en_bits(e), .chk_l(l), .chk_clk(c));
    mcp_chk #(.MODE({mode})) chk (.clk(c), .en(|(e ^ {en_inv})), .l(l));
endmodule
"""
    (work / "tops.v").write_text(tops)
    script += "read_verilog -sv checker.v tops.v\ndesign -save base\n"
    for mode, tag in ((0, "claim"), (1, "enable_fires"), (2, "launch_changes")):
        script += f"""design -load base
hierarchy -top mcp_top{mode}
proc
flatten
async2sync
opt_clean -purge
log @@SAT {tag}
sat -tempinduct -prove-asserts -maxsteps {MAX_STEPS} -show-regs -show-inputs mcp_top{mode}
log @@END {tag}
"""
    (work / "prove.ys").write_text(script)
    out = _yosys(work / "prove.ys", work / "prove.log")
    if re.search(r"^ERROR:", out, re.M):
        raise FormalError(f"the proof run failed, see {work / 'prove.log'}: " + re.search(r"^ERROR:.*$", out, re.M).group(0)[:300])
    res = {}
    for tag in ("claim", "enable_fires", "launch_changes"):
        m = re.search(rf"@@SAT {tag}\n(.*?)@@END {tag}", out, re.S)
        body = m.group(1) if m else ""
        res[tag] = "proven" if "SUCCESS!" in body else "refuted" if "FAIL!" in body else "inconclusive"
    if res["claim"] == "refuted":
        verdict = "REFUTED"
    elif res["claim"] == "proven" and res["enable_fires"] == "refuted" and res["launch_changes"] == "refuted":
        verdict = "PROVEN"
    else:
        verdict = "INCONCLUSIVE"
    if blocked and verdict == "PROVEN":
        verdict = "INCONCLUSIVE"
    result = {
        "kind": "multicycle",
        "verdict": verdict,
        "claim": f"whenever {capture} may load, {launch} have been stable for {cycles} cycles",
        "setup_cycles": cycles,
        "launch": launch, "capture": capture,
        "capture_enable": enable_desc,
        "checks": {"claim": res["claim"],
                   "sanity_enable_can_fire": res["enable_fires"] == "refuted",
                   "sanity_launch_can_change": res["launch_changes"] == "refuted"},
        "method": f"Yosys sat -tempinduct on the elaborated RTL, max {MAX_STEPS} steps; async resets modelled as synchronous",
        "rtl": [{"path": rel(f), "sha256": hashlib.sha256(Path(f).read_bytes()).hexdigest()} for f in rtl],
        "parameters": params,
        "artifacts": {"script": rel(work / "prove.ys"), "checker": rel(work / "checker.v"), "log": rel(work / "prove.log")},
    }
    result["checks"]["enable_independent_of_launch_and_one_clock"] = blocked is None
    if verdict == "INCONCLUSIVE":
        result["why"] = blocked if blocked and res["claim"] == "proven" else ("claim not settled within the step limit" if res["claim"] == "inconclusive"
                         else "claim holds only vacuously: the enable never fires or the launch registers never change")
    (work / "result.json").write_text(json.dumps(result, indent=1))
    return result
