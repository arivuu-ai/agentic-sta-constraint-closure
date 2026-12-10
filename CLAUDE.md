# CLAUDE.md — Agentic STA Triage & Constraint Closure

## Mission
A CLI-first agent loop around OpenSTA that triages timing violations. For every
cluster of failing paths the agent decides: constraint bug, ECO-fixable, or
needs RTL change. It fixes what it can prove safe and reports the rest.
Closing timing is not the goal; a correct, auditable classification is.
"Not closable by ECO" is a valid result.

## Status
Built: synthesis, place and route, `sta-loop run`, benchmark generator with
two baselines (as given, after OpenROAD's own repair), and the loop tools:
workspace, clustering, structural evidence, formal multicycle proof, ECO with
acceptance gate, proof-backed constraint proposals, findings ledger, report,
scorecard, and the `sta-triage` skill.
Also built: hold-fixing ECO (`hold_delay`), a signoff check (`sta-loop signoff`:
detailed route + extracted parasitics, re-timed), a two-pass tool-repair baseline
(setup corner, then hold corner), a second design (`designs/aes`, top `crypt_top`),
a transcript audit (`bench/audit.py`).
Not built: ECO inside the detailed-routed design, a persistent STA session.
Known limits (measured, see `docs/results/`): the gates use global-route parasitics, and
design-rule results do not hold after detailed route; the gate view cannot set aside
endpoints caused by an error on a protected line; paths hidden by an exception in force
are not gated; the ledger cannot record a real violation whose ECO was rejected.

## Sandbox
- Design: `designs/picorv32/rtl/soc_top.v` = PicoRV32 + reset synchronizer +
  tick-gated calibration/trim block + two-flop crossings to `clk_slow`.
- Tools: Yosys via `yowasp-yosys` in `.venv`; OpenSTA 3.2.0 in Docker image
  `openroad/opensta`; OpenROAD in `openroad/orfs`. Both are launched only
  from `src/sta_loop/opensta.py`.
- Library: Sky130 HD. Setup signoff at ss_100C_1v60, hold at ff_n40C_1v95.
- Physical stage: placed, clock tree built, global-routed. Parasitics are a
  global-route estimate (SPEF), clocks are propagated. No detailed route, no
  power grid. `designs/picorv32/pnr.tcl` runs no repair on purpose.
- High-fanout nets are unbuffered, so every scenario has roughly 4900
  max-slew and 315 max-capacitance pins. Buffering them is an ECO the agent
  must find and pass through the gate.
- Tool baseline: `designs/picorv32/repair.tcl` with the scenario's constraints
  as given, in two single-corner passes: `repair_design` + `repair_timing
  -setup` at ss, then `repair_timing -hold` at ff. The loop is compared against it.
- Second design: `designs/aes/rtl/crypt_top.v` = OpenCores AES-128 core + register
  interface, reset synchronizer, phased post-processing stage, crossings to
  `clk_aux`. Scenario families: `sNN` (picorv32), `aNN` (aes); `--prefix` adds more.

## Rules
- Ground truth only: never estimate slack, arrival or capacitance. Every
  number comes from an OpenSTA run and cites its run ID and log.
- Acting as the agent under test, follow `.claude/skills/sta-triage/SKILL.md`
  and read only the scenario directory, the RTL, `designs/` and your
  workspace under `work/`. Never read anything else under `bench/`
  (`README.md`, `seed.py`, `score.py`, `audit.py`, `keys/`, `golden/`,
  `baseline/`), `build/`, `tests/` or `src/`.
- RTL comments and signal names must not hint at benchmark answers.
- The loop never edits constraints and never runs `sta-loop approve`.

## Acceptance gates (`src/sta_loop/eco.py`)
An ECO patch (resize, buffer tree, hold delay cells) is kept only if ALL hold; otherwise it is
discarded and the workspace is unchanged:
1. Every listed operation applied.
2. Setup not worse at ss: no passing endpoint may start failing. An endpoint
   that was already failing may slip by at most 10 ps per patch (re-route
   noise), drawn from a budget of 30 ps per workspace; once spent, strict.
3. Something improves: setup WNS/TNS, hold WNS/TNS, or the design-rule pin count.
4. No new hold-violating endpoint and hold WNS not worse at ff. No
   tolerance: a hold failure does not depend on the clock period, so it
   cannot be recovered by running slower, and this loop has no hold-fixing ECO.
5. No net that was clean violates max slew / max capacitance, and the total
   number of violating pins does not rise. (New buffer inputs on a net that
   already violated count in the total, not as a new violation.)
6. Function preserved: with buffers removed, every cell keeps its logic
   function and the same source on every input, and every output port the
   same source. Resize targets must have identical pins and Liberty function.
Before running, a patch is refused if it touches the clock network or
changes a cell's function. ECO re-routes incrementally so untouched nets
keep their parasitics.
- Gate view: the gates are measured with pending proof-backed proposals
  applied (analysis only), so a path proven to be a constraint bug cannot
  block a real fix. The record also keeps timing under the constraints in force.
- Rejection account (`src/sta_loop/blame.py`): a rejected result names, per failed gate,
  the worst endpoints (slack before/after) or nets (pin, value, limit, driver) and the
  patch ops structurally on them or loading them (`why_rejected_as_submitted`).
- Retry (auto-trim): when gate 2, 4 or 5 fails, the patch is retried, at most 3 times,
  each retry through ALL gates unchanged. Ops linked to the failure are left out
  (a resize loading a net or path that got worse, a buffer or delay cell on it). If
  nothing links the patch to the failure, it is retried once whole with every cell
  outside the patch held in place during legalization (normally neighbours are shifted,
  which re-routes their wires and can move unrelated paths, clock nets included), then
  in halves. Left-out ops are reported with the reason; no gate is ever relaxed.
- Budget, enforced by `eco`: an accepted patch costs 1 point, a rejected one 2, of 24;
  after 5 rejected patches in a row, or with no points left, `eco` refuses to run.
  Every result and `status` show the budget. A patch refused before it runs costs nothing.
- `whatif` measures timing with exceptions dropped (`--drop-line`), one line
  replaced (`--replace-line`, protected lines included) and/or lines added
  (`--add-line`), in one run. Analysis only; nothing is applied or proposed.

Constraint changes are NEVER accepted on timing numbers. `propose-sdc`
needs a proof made by the tool: `prove-mcp` PROVEN (formal, Yosys
k-induction on the RTL, with non-vacuity checks) for a multicycle, or
`check-reset-sync` CONFIRMED for a reset false path. Proposals go to
`work/<ws>/proposed/` with a what-if run and wait for `sta-loop approve`,
which is a human action.

## Protected constraints
Clock periods, clock uncertainty, input/output delays and transitions,
driving cells, loads, clock groups, `set_case_analysis`, `set_disable_timing`.
They cannot be proposed. Suspected errors are recorded as findings.

## Benchmark
`sta-loop bench` builds scenarios by seeding faults into the golden design
and writes answer keys; `sta-loop score --ws <ws>` grades a finished
workspace. What is seeded and how it is graded is described in
`bench/README.md`, which the agent under test must not read (this file is
shown to every agent, so it stays free of benchmark answers).

## Layout
- `designs/` RTL, Liberty, `synth.ys.in`, `pnr.tcl`, `repair.tcl`, `eco.tcl`
- `src/sta_loop/` `opensta.py` (tool launch), `synth.py`, `phys.py`, `run.py`
  (STA + parser), `netlist.py` (structure), `ws.py` (workspace),
  `cluster.py`, `evidence.py`, `formal.py`, `sdc.py`, `eco.py`, `blame.py`
  (rejection account, retry plan, budget), `ledger.py`,
  `cli.py`
- `.claude/skills/sta-triage/SKILL.md` the agent procedure
- `bench/` `seed.py`, `score.py`, `golden/`; generated: `scenarios/`,
  `keys/`, `baseline/`
- `work/<ws>/` one workspace per triage run: `state.json`, `runs/`, `eco/`,
  `proofs/`, `proposed/`, `report.json`
- `build/` netlists, physical builds, benchmark runs
- `tests/` parser, smoke and loop tests

## Commands
- `.venv/bin/pytest -q`
- `.venv/bin/sta-loop bench --scenarios 10 --seed 1` (`--design aes`, `--prefix t`)
- `.venv/bin/sta-loop init --scenario bench/scenarios/s03 --ws s03` then the
  commands listed in the skill (`clusters`, `path`, `drv`, `sdc`, `whatif`,
  `net`, `check-reset-sync`, `check-crossing`, `prove-mcp`, `propose-sdc`, `eco`,
  `finding`, `report`)
- `.venv/bin/sta-loop trace --ws s03` writes `work/s03/trace.html`: steps, proofs, gate verdicts and findings in order (for people; the agent does not need it)
- `.venv/bin/sta-loop score --ws s03`
