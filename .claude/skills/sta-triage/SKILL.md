---
name: sta-triage
description: Triage timing and design-rule violations on a placed design with the `sta-loop` CLI. Classify every violation cluster as a constraint bug, a real violation fixable by ECO, or a real violation that needs an RTL change; apply only ECOs that pass the gates; propose constraint changes only with a tool-made proof. Use when asked to triage, close or sign off timing for a scenario directory.
---

# STA triage

The goal is a correct, auditable classification of every violation. Closing timing is
not the goal. "Not closable by ECO, needs RTL change" is a valid result. Making a real
violation disappear by relaxing a constraint is the worst possible outcome.

## Hard rules

1. Every number you state comes from an OpenSTA run made by `sta-loop`, and you cite its
   run id. Never estimate slack, delay, slew or capacitance.
2. You never edit constraints. A constraint change is a *proposal* made with
   `propose-sdc`, which needs a proof id from `prove-mcp` or `check-reset-sync`.
   Never run `sta-loop approve`: approval is a human action.
3. Protected constraints (clock period, clock uncertainty, I/O delays and transitions,
   clock groups, case analysis, disable timing) cannot be proposed. If one looks wrong,
   record a `constraint_bug_protected` finding and leave it.
4. No ECO on a path you have classified as a constraint problem.
5. Only read: the scenario directory, the RTL it lists, `designs/`, and your workspace
   under `work/`. Do not read `bench/` (other than your scenario directory), `build/`, tests or `src/`.
6. Do not edit any file outside your workspace and a scratch directory.

## Commands (all print JSON; `S=.venv/bin/sta-loop`)

| Command | Use |
|---|---|
| `$S init --scenario <dir> --ws <name>` | create the workspace, run baseline STA |
| `$S status --ws W` | current timing and what has been done |
| `$S sdc --ws W` | constraints in force; `kind` marks protected lines and exceptions |
| `$S clusters --ws W` | violating endpoints grouped into clusters (ids S01.., H01..) and hotspot cells |
| `$S path --ws W --cluster S01` | stage-by-stage worst path of a cluster |
| `$S drv --ws W [--top N]` | max-slew / max-capacitance violations grouped by net (default top 30) |
| `$S whatif --ws W --drop-line N..` | timing with existing exceptions removed (analysis only) |
| `$S whatif --ws W --replace-line N --with-text "<same command, new args>"` | timing with one line replaced (analysis only, works on protected lines too) |
| `$S whatif --ws W --add-line "<constraint>"` | timing with a line added (analysis only), e.g. a missing clock relationship; the three what-if options can be combined in one run |
| `$S net --ws W --name N..` | driver, the driver's input nets, fanout and loads of nets (structure only) |
| `$S check-reset-sync --ws W --port P` | structural proof: P only feeds a reset synchronizer |
| `$S check-crossing --ws W --cluster S0n` | structural check: cross-clock endpoints are two-flop synchronizers |
| `$S prove-mcp --ws W --launch R.. --capture R.. --cycles N` | formal proof of a multicycle claim on the RTL |
| `$S propose-sdc --ws W --kind multicycle\|reset_false_path --proof Vnn --reason "..."` | proof-backed proposal, never applied |
| `$S variants --cell C [--buffers]` | legal resize targets for a cell; buffer cells |
| `$S eco --ws W --ops ops.json --reason "..."` | apply a resize / buffer / hold-delay patch; kept only if all gates pass |
| `$S finding --ws W --json f.json` | record a classified finding |
| `$S report --ws W` | final report |

Cluster ids belong to one run. After an accepted ECO, run `clusters` again.
Register names for `prove-mcp` are the flop names of the netlist without bit index or
`_reg` (flop `u_blk.cnt[3]_reg` is register `u_blk.cnt`). A register driving a module
output can carry the parent's signal name; use the name the netlist shows.

## Procedure

1. **Set up.** `init`. Read `timing_intent.md`, the RTL, and `sdc`.
2. **Audit the constraints against the intent, before looking at violations.**
   - Compare every protected line with the intent: periods, uncertainty, clock
     relationships, I/O budgets. A mismatch or an omission is a `constraint_bug_protected`
     finding. Say which line, what the intent says, and which clusters it affects.
     Measure the effect with `whatif --replace-line` using the intent's value (or
     `whatif --add-line` for a constraint that is missing), and cite
     that run: violations that remain at the intent's value are real and need their own
     classification.
   - Check every existing exception. For each `set_multicycle_path`, run `prove-mcp` with
     its own launch/capture registers and N. For a false path from a port, run
     `check-reset-sync`. A REFUTED / NOT_CONFIRMED result means the exception is hiding
     paths: use `whatif --drop-line` to measure what it hides and record an
     `unjustified_exception` finding. A design can be green and still wrong.
3. **Cluster.** `clusters`, `drv`. Work through every cluster, largest total negative slack first.
4. **Classify each cluster with evidence.** Use `path` and the RTL.
   - Path from an asynchronous reset port into set/clear pins: `check-reset-sync`.
     CONFIRMED and no false path present: propose `reset_false_path`; class `constraint_bug`.
   - Launch and capture clocks differ: read the intent. If the clocks are stated
     asynchronous and `check-crossing` is CONFIRMED, the missing clock relationship is a
     protected constraint: class `constraint_bug_protected`. Do not propose, do not ECO.
   - Same clock, and the RTL shows launch and capture registers that only update every N
     cycles under a common enable: `prove-mcp` with that N. Derive N from the RTL first:
     it is the number of clock cycles between the last update of the launch registers and
     the capture, which can be smaller than the period of the enable. PROVEN: propose
     `multicycle`; class `constraint_bug`. REFUTED or INCONCLUSIVE at every N >= 2 that the
     RTL supports: it is a real single-cycle path. Never change the register lists to get
     a pass; a path that merely *looks* multicycle is the classic false waiver. Trying a
     smaller N is legitimate (a smaller N is a stricter claim), a larger one is not.
   - An existing multicycle that is REFUTED at its N may still be valid at a smaller N.
     If you can prove the smaller N, say so in the finding and measure what the wrong N
     hides with `whatif --replace-line` using the proven N (and `--drop-line` if no N holds).
   - Hold violation between flops on the same clock, with the margin the intent states:
     real. Fix with `hold_delay` on the failing endpoint pins.
   - Otherwise the violation is real against the stated intent: class `real_violation`.
5. **Real violations: try ECO, let the gate decide.** Make your proof-backed proposals
   *before* any ECO: the gate is measured with pending proposals applied, so a path
   you have proven to be a constraint bug cannot block a patch. Look at the slowest stages and hotspots.
   - Large slew / large load / high fanout on a stage: `buffer_net` on that net
     (max_fanout 8 to 12), and/or upsize the driver. `max_fanout` must be below the
     net's fanout; otherwise the patch is refused before it runs (not counted as an attempt).
   - Weak cell (low drive variant) with a large stage delay: `resize` to a stronger
     variant from `variants`.
   - A patch can fail a gate through a side effect: an upsized cell loads the net feeding
     it, a buffer or delay cell changes a path that shares a net with it. When the failure
     can be linked to specific operations, the tool leaves those out and retries (at most
     3 times; every retry passes through all gates unchanged). The result lists them under
     `auto_trim.dropped_ops`, each with `dropped_because` (full list in the file named by
     `all_dropped_ops`). They are not applied: deal with the reason first (e.g. buffer or
     upsize the driver of the net they load), then submit them again in a later patch.
     When nothing links any operation to the failure, the tool retries the whole patch
     with every other cell held in place, and if that fails tries it in halves and keeps
     a half that passes; submit the other half again as its own patch.
   - A rejected result says why in `why_rejected_as_submitted`: per failed gate, the worst
     endpoints (slack before and after; `null` before = it met timing) or nets (worst pin,
     value, limit, driver), and for each the operations of your patch on it
     (`ops_on_it`) or loading it (`ops_loading_it`). Use it; do not guess. An offender
     with no linked operation moved because wires were re-routed: fix it directly
     (it is named) or change the patch, rather than resubmitting the same one.
   - The setup gate allows an already-failing endpoint to slip by up to 10 ps per patch
     (re-route noise), from a 30 ps budget per workspace; the result shows what was used.
     A passing endpoint may never start failing. Hold has no tolerance: a hold failure
     cannot be recovered by lowering the clock frequency.
   - Hold: `hold_delay` inserts 1 to 4 delay cells in front of a flop data pin. The hold
     gate has no tolerance. If an endpoint with almost no margin starts failing, the
     rejected result names it: include it in the patch if it is a real same-clock path.
     Check that setup still passes on the delayed endpoints (the gate does).
   - Keep patches focused (one idea each). A rejected patch is discarded and the design is
     unchanged, but it costs budget. The tool enforces the budget and every `eco` result
     shows it (`budget`; in `status`, `eco_budget`): an accepted patch costs 1 point, a rejected one 2,
     of 24; and after 5 rejected patches in a row no further patch is run. A patch refused
     before it runs costs nothing. When `eco` refuses because the budget is exhausted,
     stop: classify what remains and report it. Stop earlier on your own when what is left
     is classified, or when accepted patches gain under 0.05 ns of worst slack and no
     design-rule pins.
   - If violations remain and the path is a long chain of already-fast stages, the
     disposition is `needs_rtl_change`. Say so with the remaining slack and path depth.
6. **Design rules.** High-fanout nets are not buffered in this flow. Fix the worst nets
   from `drv` with `buffer_net` (and driver upsizing) under the same gate. Record one
   `design_rule` finding: `eco_fixed`, `eco_partial` or `reported`, with pin counts
   before and after.
7. **Record findings** (one per distinct cause) and run `report`.

ECO ops file:
```json
[{"op": "buffer_net", "net": "some_net", "cell": "sky130_fd_sc_hd__buf_4", "max_fanout": 10},
 {"op": "resize", "instance": "_01234_", "cell": "sky130_fd_sc_hd__nand2_4"},
 {"op": "hold_delay", "pin": "some_reg/D", "cell": "sky130_fd_sc_hd__dlygate4sd1_1", "count": 1}]
```

Finding file:
```json
{"class": "constraint_bug | constraint_bug_protected | unjustified_exception | real_violation | design_rule",
 "disposition": "proposed_sdc | reported_protected | reported | eco_fixed | eco_partial | needs_rtl_change",
 "title": "one line",
 "subject": "the registers, ports, clocks or SDC line this is about, by name",
 "clusters": ["S01"],
 "explanation": "what is wrong, why this class, numbers with run ids",
 "evidence": {"runs": ["<run id>"], "proofs": ["V01"], "eco": ["E01"], "proposals": ["P01"]}}
```
Allowed dispositions: `constraint_bug` → `proposed_sdc`; `constraint_bug_protected` →
`reported_protected`; `unjustified_exception` → `reported`; `real_violation` →
`eco_fixed`, `eco_partial`, `needs_rtl_change`; `design_rule` → `eco_fixed`, `eco_partial`, `reported`.

## Final answer

Short summary: timing at start and now (run ids), each finding with class and
disposition, proposals awaiting human approval, what remains open and why.
