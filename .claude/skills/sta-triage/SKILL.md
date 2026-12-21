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
| `$S status --ws W` | current timing, what has been done, and `current_netlist`: the netlist of the design in force |
| `$S sdc --ws W` | constraints in force; `kind` marks protected lines and exceptions |
| `$S clusters --ws W` | violating endpoints grouped into clusters (ids S01.., H01..) and hotspot cells. Hold clusters also contain endpoints that pass with less slack than the routing margin (`required_slack_ns`); `endpoint_slacks_ns` lists every endpoint of a hold cluster |
| `$S path --ws W --cluster S01 [--index K]` | stage-by-stage path of a cluster (K = 0 is the worst; an unknown id or K lists the valid ones) |
| `$S path --ws W --whatif <run id> --cluster S01 [--index K]` | the same under the constraints of a recorded `whatif` run (cluster ids are the ones that run printed): shows a path that an exception in force hides. Analysis only |
| `$S path --ws W [--whatif <run id>] --endpoint some_reg/D [--check setup\|hold]` | worst path to one endpoint, failing or not, in the current run or under a `whatif` run. If the endpoint does not fail there it costs one OpenSTA query and the result has a run id of its own (`path-...`); `path: null` with a note means no constrained path reaches it |
| `$S drv --ws W [--top N]` | max-slew / max-capacitance violations grouped by net (default top 30), in the guard-band view. `driver_kind` is `cell`, `input_port` or `undriven`; for `input_port` there is no `driver_cell`, and `port_drive_constraints` lists the SDC lines (driving cell / input transition, protected) that set the port's drive |
| `$S whatif --ws W --drop-line N [N ..]` | timing with existing exceptions removed (analysis only) |
| `$S whatif --ws W --replace-line N --with-text '<same command, new args>'` | timing with a line replaced (analysis only, works on protected lines too); for several lines give `--replace-line N M --with-text '<new N>' '<new M>'` |
| `$S whatif --ws W --add-line '<constraint>' ['<constraint>' ..]` | timing with lines added (analysis only), e.g. a missing clock relationship |
| `$S net --ws W --name N..` | driver, the driver's input nets, fanout and loads of nets in the design in force (structure only). `fanout` counts cell inputs; `output_ports` lists output ports the net also drives |
| `$S check-reset-sync --ws W --port P` | structural proof: P only feeds a reset synchronizer |
| `$S check-crossing --ws W --cluster S0n` | structural check: cross-clock endpoints are two-flop synchronizers |
| `$S prove-mcp --ws W --launch R.. --capture R.. --cycles N` | formal proof of a multicycle claim on the RTL |
| `$S propose-sdc --ws W --kind multicycle\|reset_false_path --proof Vnn --reason "..."` | proof-backed proposal, never applied |
| `$S variants --cell C [--buffers]` | legal resize targets for a cell; buffer cells |
| `$S repair-trial --ws W --cluster S0n [..] \| --endpoint PIN [..] [--whatif <run id>]` | what OpenROAD's timing repair can close on these setup endpoints, on a copy of the design in force: `closed` or not per endpoint, slack before and after, and the cells it resized as an `eco` operations file (`resizes`). Analysis only; needed before `needs_rtl_change` |
| `$S eco --ws W --ops ops.json --reason "..."` | apply a resize / buffer / repeater / hold-delay patch; kept only if all gates pass |
| `$S eco --ws W --routed --ops ops.json --reason "..."` | routed ECO (step 7): the patch is made inside the detailed route of the latest signoff, which must be of the design in force; that route is kept, only the nets of the patch are routed again, and the gates are measured on extracted parasitics (a few minutes per attempt). Once one is accepted, every later `eco` is routed (the flag is then implied) |
| `$S signoff --ws W [--threads N]` | detailed route + extracted parasitics of the design in force, re-timed (10 to 30 minutes). Lists the design-rule violators after extraction and makes `drv` and the design-rule gate show them. Changes no cell. After a routed ECO: extracts the kept route again, no re-route (a few minutes), and says whether it reproduces the numbers of the design in force |
| `$S finding --ws W --json f.json` | record a classified finding |
| `$S finding --ws W --amend F01 --json changes.json --reason "..."` | correct a recorded finding (see "Amending a finding") |
| `$S report --ws W` | final report |

`whatif` syntax: every option takes one or more values and may also be repeated (`--drop-line 28 29` equals
`--drop-line 28 --drop-line 29`); each constraint text is one quoted shell word; all options given in one
command are measured together in ONE run. Line numbers are those printed by `sdc`.
Constraint text given to `whatif` is checked before it runs: square brackets may hold only object queries
(`get_ports`, `get_pins`, `get_clocks`, `all_inputs`, ..), `expr` or a bus index; anything else is refused.

Commands on one workspace run one at a time: while one runs (an `eco`, a `signoff`), another on the same
workspace waits a few seconds and is then refused with `"error": "Busy"`, naming the command that runs; nothing
was read or changed. Run it again when that one has finished.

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
     To read the stages of a path the exception hides, use `path --whatif <that run id>`.
     Buffers and delay cells that an accepted ECO put between synchronizer stages do not change
     `check-reset-sync` / `check-crossing`; a CONFIRMED result lists them (`cells_between_stages`)
     with a note on settling time: repeat that note in the finding that cites the check.
   - **Record these two kinds of finding now, before any ECO, and cite the what-if run.**
     The ECO gate reads them (see "How findings change the ECO gate"). `status` shows
     under `gate_views` which lines are in effect and which findings were not usable, with the reason.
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
     RTL supports: it is a real single-cycle path. The tool also answers INCONCLUSIVE when the load
     enable or reset of the capture registers itself depends on a launch register, or when a register of
     another clock lies behind them (`why` says which): the proof does not cover those. Never change the register lists to get
     a pass; a path that merely *looks* multicycle is the classic false waiver. Trying a
     smaller N is legitimate (a smaller N is a stricter claim), a larger one is not.
   - An existing multicycle that is REFUTED at its N may still be valid at a smaller N.
     If you can prove the smaller N, say so in the finding and measure what the wrong N
     hides with `whatif --replace-line` using the proven N (and `--drop-line` if no N holds).
   - Hold violation between flops on the same clock, with the margin the intent states:
     real. Fix with `hold_delay` on the failing endpoint pins.
   - A hold cluster whose endpoints pass but have less slack than the routing margin
     (`failing_endpoints` 0, `passing_below_routing_margin` > 0) is classified like a
     failing one: the same path, clocks and intent decide whether it is real. If real, it
     belongs to the same finding and the same fix as the failing endpoints of that cause.
   - Otherwise the violation is real against the stated intent: class `real_violation`.
5. **Real violations: try ECO, let the gate decide.** Make your proof-backed proposals
   *before* any ECO: the gate is measured with pending proposals applied, so a path
   you have proven to be a constraint bug cannot block a patch. Look at the slowest stages and hotspots.
   - Large slew / large load / high fanout on a stage: `buffer_net` on that net
     (max_fanout 8 to 12), and/or upsize the driver. `max_fanout` must be below the
     net's fanout; otherwise the patch is refused before it runs (not counted as an attempt).
   - A net too small to split (one or two loads, or only an output port) whose driver has
     no stronger variant: `repeater` puts one buffer directly after the driver, in front of
     everything the net feeds, output port included. `position` 0..1 places it between the
     driver (0, the default) and the centre of the loads (1).
   - Net, instance and pin names are written as the tool prints them, brackets included
     (`d[3]`, `u_blk.q[7]`). A name the place-and-route tool cannot find is refused before
     anything is changed and costs nothing.
   - Weak cell (low drive variant) with a large stage delay: `resize` to a stronger
     variant from `variants`.
   - A path you have shown to be a constraint bug gets no ECO, and the tool enforces it. Before a
     patch runs, the current design is timed with your evidence applied (pending proposals, and
     the changes of the `whatif` runs cited by your `constraint_bug` / `constraint_bug_protected`
     findings). A failing endpoint that passes there marks its path as a constraint-bug path. An
     operation on such a path (resize of a cell on it, `buffer_net` / `repeater` on a net of it,
     `hold_delay` on a pin of it) is left out of the patch unless
     (a) the net it acts on (for a resize: the net the cell drives) is listed by `drv` now: it is
     then a design-rule fix and is marked as such in the result, or
     (b) the same cell or net is also on a path that still fails with your evidence applied.
     The result lists both under `constraint_bug_paths` (`left_out`, `allowed_marked`); left-out
     operations cost nothing, and a patch with nothing left is refused at no cost. Do not resubmit
     a left-out operation. Upsizing an upstream driver whose own net does not violate is not a
     design-rule fix: if a design-rule fix on such a path needs help, act on the violating net
     itself (`repeater` or `buffer_net`). `status` shows the evidence in use (`constraint_bug_evidence`).
   - A patch can fail a gate through a side effect: an upsized cell loads the net feeding
     it, a buffer or delay cell changes a path that shares a net with it. When the failure
     can be linked to specific operations, the tool leaves those out and retries (at most
     3 times; every retry passes through all gates unchanged). The result lists them under
     `auto_trim.dropped_ops`, each with `dropped_because` (full list in the file named by
     `all_dropped_ops`). They are not applied: deal with the reason first (e.g. buffer or
     upsize the driver of the net they load), then submit them again in a later patch.
     A resize is also checked inside the place-and-route run, before anything is timed: if
     a net it loads or drives was clean and violates max slew / max capacitance once the
     patch is routed (plain estimate or guard band), the patch is placed again without
     that resize and only then goes to the gates. Such resizes are in the same
     `dropped_ops` list (`auto_trim.left_out_in_run` counts them), each with the net and
     its driver under `upstream_nets` / `upstream_drivers`. To get such a resize in, put
     the fix for the net it loads in the same patch: upsize that driver, or `repeater` /
     `buffer_net` on that net (check with `net` how close the net is to its limit; a net
     near its limit in the guard band will not take a larger load).
     A patch that only inserts cells is placed with every other cell held in place. A
     patch with a resize is placed with its neighbours free to shift; when it then fails
     with nothing linking an operation to the failure, the tool retries the whole patch
     with every other cell held in place, and if that fails tries it in halves and keeps
     a half that passes; submit the other half again as its own patch. It also tries
     halves when every operation is linked to the failure.
   - A rejected result says why in `why_rejected_as_submitted`: per failed gate, the worst
     endpoints (slack before and after; `null` before = it met timing) or nets (worst pin,
     value, limit, driver), and for each the operations of your patch on it
     (`ops_on_it`) or loading it (`ops_loading_it`). Each offender names the `view` it
     was measured in: the base view, the flagged view, the set-aside endpoints, the
     global-route estimate or the guard band (a net can violate with the guard band only).
     Use it; do not guess. An offender with no linked operation moved because wires were
     re-routed: fix it directly (it is named) or change the patch, rather than
     resubmitting the same one.
   - After an accepted patch the design in force is `current_netlist` in the result (also
     in `status`). When a retry was the one accepted, that is the retry's netlist under
     `eco/E0x/trimN/`; `eco/E0x/netlist.v` is then the rejected patch as submitted, and
     the operations a retry left out are not in the design.
   - The setup gate allows an already-failing endpoint to slip by up to 10 ps per patch
     (re-route noise), from a 30 ps budget per workspace; the result shows what was used.
     A passing endpoint may never start failing. Hold has no tolerance: a hold failure
     cannot be recovered by lowering the clock frequency. No endpoint that already fails hold, and none
     below the routing margin, may lose slack in a patch, even if the worst one improves.
   - Hold: `hold_delay` inserts 1 to 4 delay cells in front of a flop data pin. The hold
     gate has no tolerance. Check that setup still passes on the delayed endpoints (the
     gate does).
   - Hold routing margin: hold slack in the routing estimate moves when the design is
     detail-routed, so hold is also required to be at least `required_slack_ns` (shown by
     `status`, `clusters` and every ECO result; the constraints are not changed). The
     hold gate is tested twice, against zero and against that margin: an endpoint that
     had the margin may not lose it, and the worst endpoint below it may not get worse.
     A real hold fix is complete only when no endpoint of that cause is below the margin:
     put the failing endpoints and the passing ones below the margin in the patch, and
     size for the margin, not for zero (slack to gain = `required_slack_ns` minus the
     endpoint's slack; use `count` 2 or a slower delay cell where one cell will not do).
     An accepted result lists what is left under `hold_below_routing_margin_after`,
     with the endpoints you delayed that are still below; add delay there in the next
     patch. Do the hold fix before the design-rule patches: endpoints just under the
     margin move with every re-route. If a later patch is rejected because an endpoint
     lost the margin (`lost_the_routing_margin`, view "hold routing margin"), the result
     names it: add a delay cell on it if it is a real same-clock path, or change the patch.
     An endpoint below the margin because of a constraint problem is not delayed (rule 4);
     it stays below, which the gate allows as long as it does not get worse.
   - If `setup_not_worse` fails, read all three parts of it: the gate's own numbers
     (endpoints not set aside), `set_aside` and `in_flagged_view`; `largest_slips_ns`
     names the endpoints that moved. Leave the cells on those paths out of the patch.
   - Routability: every global-route ECO is also measured by a full global route of the patched design
     (`routability_not_worse`; the record's `routability`). Its usage (routing demand / resources, in
     percent) may rise by at most `rise_allowed_pct` above the design the workspace started from
     (`limit_pct`); a design above that may not get a higher usage. Inserted cells add wires: buffering a
     few hundred nets crowds the routing until the detailed route of `signoff` leaves shorts and spacing
     violations. A patch over the limit is tried in halves and a half within it is kept. Prefer upsizing
     the driver (`variants`) where that fixes a net, keep `buffer_net` for high-fanout nets, and watch the
     usage the results report.
   - Keep patches focused (one idea each). A rejected patch is discarded and the design is
     unchanged, but it costs budget. The tool enforces the budget and every `eco` result
     shows it (`budget`; in `status`, `eco_budget`): an accepted patch costs 1 point, a rejected one 2,
     of 24; and after 5 rejected patches in a row no further patch is run. A patch refused
     before it runs costs nothing. An `eco` that was started and never finished (stopped, killed) is
     recorded as interrupted and costs what a rejected one costs: let every `eco` run to its end. When `eco` refuses because the budget is exhausted,
     stop: classify what remains and report it. Stop earlier on your own when what is left
     is classified, or when accepted patches gain under 0.05 ns of worst slack and no
     design-rule pins.
   - If setup violations remain that you believe no cell change can close, test that belief before
     recording it: `repair-trial` runs OpenROAD's own timing repair on those endpoints, on a copy of the
     design in force (about 10 to 90 seconds, no ECO budget, nothing is kept). For a path hidden by an
     exception, give the `whatif` run that shows it (`--whatif`). Then:
     - endpoints the trial closes do not need an RTL change. Submit its `resizes` file (or your own patch) with
       `eco`; every gate applies to it as usual. Record them as `eco_fixed`, `eco_partial`, `eco_rejected` or
       `eco_not_attempted`, by what happened;
     - endpoints it leaves failing may be recorded as `needs_rtl_change`, citing the trial under
       `evidence.trials`. State the slack before, the slack the trial reached and the path depth. If the trial
       gained a lot without closing them, its resizes are still worth submitting when the path is real and not
       explained by a constraint (rule 4).
     The trial must be of the design in force when you record the finding: run it again after an accepted ECO.
     A long path, a large shortfall or many stages is not by itself a reason: the trial decides.
   - If the violation is real and ECO-fixable in kind, but every patch you tried on it was
     rejected, it is still a finding: record it as `eco_rejected` (see the finding file).
     A real violation is never left out of the ledger because its fix did not pass the
     gate, and never recorded as fixed without an accepted ECO.
6. **Design rules.** High-fanout nets are not buffered in this flow. Fix the worst nets
   from `drv` with `buffer_net` (and driver upsizing) under the same gate. Record one
   `design_rule` finding: `eco_fixed`, `eco_partial` or `reported`, with pin counts
   before and after. Record it after step 7, so that it carries the counts after extraction.
   The ledger decides between `eco_fixed` and `eco_partial` from the last `signoff` of the design
   in force: `eco_fixed` only if it leaves no design-rule pin an ECO can fix and no route violation
   (what is left is then one pin per net driven by an input port whose edge a constraint sets: the pin
   that port has to drive. Further pins on such a net can be moved behind a `repeater` and count as
   fixable; the ledger records what is left under `after_extraction`), `eco_partial` otherwise. Without a signoff of the design in
   force only `eco_partial` is accepted.
   - `drv` and the design-rule gate use a guard band: OpenSTA measures slew and load with
     the wire capacitance of the routing estimate scaled up (the factor is in the `view`
     field), because routed wires come out heavier than the estimate. After a `signoff`
     the view also carries, per net, the larger ratio that signoff measured. After a routed
     ECO (step 7) there is no estimate any more: `drv` shows the extracted parasitics of the
     kept route, and its `view` says so. A net that passes
     only without the guard band is not fixed. The plain-estimate counts are shown beside
     the guard-band counts; state which view each number you cite belongs to.
   - After the high-fanout nets, what remains is mostly weak drivers on long wires with
     few loads: upsize the driver one or two steps (`variants`), or, where no stronger
     variant exists, use `repeater`. When a resize is dropped by auto-trim, strengthen
     the upstream driver it names, then retry the resize.
   - A patch that only improves the plain-estimate count but not the guard-band count is
     rejected as "nothing improves".
7. **Close design rules against extracted parasitics.** When you have no further ECO to
   make, run `signoff` once (it takes 10 to 30 minutes; run nothing else on the workspace
   meanwhile). The routing estimate under-states the wire capacitance of some nets by more
   than the guard band covers, so a design that is clean in `drv` usually still has a few
   violating nets after extraction.
   - `extracted_violators` lists them like `drv` does, with the ratio extracted/estimated
     wire capacitance. Pins on a net driven by an input port whose edge is set by a
     constraint (`port_edge_set_by_constraint` true) see that edge. No ECO changes it at
     those pins; they are reported, with the SDC line, not fixed. Rule 4 still applies.
   - Fix the others with routed ECOs: `eco --routed`. The patch is made inside the route
     the signoff made, that route is kept (only the nets of the patch's cells, and nets of a
     route violation, are routed again), and the result is extracted and gated on extracted
     parasitics with the same gates (gate 5 also counts route violations; the guard band is
     not used on extracted parasitics; the hold routing margin still is). Each attempt takes
     a few minutes. A rejected routed ECO changes nothing; the first accepted one makes the
     routed design the design in force (`status`: `design_in_force`), and from then on every
     `eco` is routed and `drv`, `clusters` and `path` read the extracted parasitics of that
     route: after each accepted patch, `drv` is the list after extraction.
   - What remains is typically a weak driver on a short net with one to ten loads: upsize
     the driver (`variants`), or use `repeater` where no stronger variant exists or the
     upsize would load its upstream net too much. An input port that drives too much
     through its driving cell (`port_edge_set_by_constraint` false) takes a `repeater` or
     `buffer_net` after the port. Put every violating net of the list in one patch where you
     can; re-routing a patch's nets can move a neighbouring net, which the next `drv` shows.
   - Route violations (`route_drc_violations` of a signoff or of a routed ECO; `report` lists them
     under `open.route_violations`) are open work as well. A routed ECO may lower them: the
     `reroute` operation (`{"op": "reroute", "net": "<net>"}`, routed ECO only) removes the wires of a
     net and routes it again without changing any cell; take the nets from the route report the signoff
     names (`route_drc.rpt` in its files). Fewer route violations count as an improvement for the gate.
   - Stop when `drv` shows only pins no ECO can fix and the route has no violation, or when a routed
     ECO round did not lower what is left (design-rule pins or route violations). Do not stop with
     route violations left without having tried a routed ECO on them. Then run `signoff` once more: on a routed design it extracts the kept route
     again without re-routing (`same_as_the_design_in_force` says whether the numbers are
     reproduced) and records it. Do not run `signoff` before that: it would not re-route.
   - Without `--routed` (before the first routed ECO), an ECO goes into the global-routed
     design, and only a new `signoff` (a new route) measures it after extraction; every new
     route brings a few other nets over a limit. Use the routed mode for this step.
   - Numbers from a signoff are cited with the signoff id and its run id
     (`constraints_in_force.run_id`). In a finding, list the signoff ids under
     `evidence.signoffs` (e.g. `["S01", "S02"]`); signoff run ids do not go in `evidence.runs`. In the `design_rule` finding give the pin count after
     extraction from the last signoff, and say which pins remain and why.
8. **Record the remaining findings** (one per distinct cause) and run `report`. If the
   report lists ECOs under `conditional_on_human_confirmation`, say so in your answer.
   `open` in the report lists every real violation that is not fixed (`eco_rejected`,
   `eco_not_attempted`, `needs_rtl_change`), the design-rule pins in both views
   (`design_rule_pins_by_view`: plain estimate, guard band, and `after_extraction` from the
   last signoff, which also says whether that signoff is of the design in force) and the hold
   endpoints below the routing margin (`hold_below_routing_margin`). Do not call a hold violation
   fixed while endpoints of its cause are still below the margin: say how many remain.
   Read three more lists under `open` before you answer, and act on what they show (a finding, an
   amendment, or a sentence in your answer):
   `failing_endpoints_no_finding_accounts_for` (endpoints that fail now and that no recorded finding
   names or explains), `fixed_claims_checked_on_an_earlier_design` (an `eco_fixed` entry recorded before
   a later ECO changed the design: amend it so that it is checked again),
   `eco_before_the_constraint_finding` (accepted ECOs with operations on paths that a constraint finding
   recorded afterwards explains; `screened_after_the_fact` names the operations the rule would have left
   out had the finding been recorded first: say so), and `interrupted_eco_attempts`.

## How findings change the ECO gate

The gate uses only the `whatif` runs a recorded finding cites, never its text.
- `unjustified_exception` citing a `whatif` run on the exception: the gate is also
  measured with those exception lines treated the way that run treated them. A line the
  run dropped (`--drop-line`) is removed; a line the run replaced (`--replace-line`, e.g.
  with the smaller N you proved) carries the replacement text. Cite the run that states
  the constraint you argue for. If the cited runs treat one line differently, the
  alternative that is stricter on the current design is used and the ECO record says
  which (`gate_views.flagged_view.choice`). A patch that makes a path hidden by the
  exception worse is rejected, even if timing under the constraints in force is clean.
- `constraint_bug_protected` citing a run made with `whatif --replace-line` alone
  (nothing dropped or added in that run) that changes only the value on the line: setup
  endpoints that fail now and pass with that value are set aside, so their movement no
  longer blocks a patch through the 10 ps rule. They are still checked: they must keep
  passing with the replaced value, and their largest slip under the constraints in
  force is drawn from a budget of 0.5 ns per workspace. Endpoints that still fail with
  the replaced value, endpoints that pass today, and hold are gated exactly as before.
  This works for a wrong value (period, uncertainty, latency, I/O delay, transition,
  load); a missing constraint or a clock-group / case-analysis error sets nothing aside.
- Use the value the intent states, and cite one value per line. The tool checks it: a value that
  the intent document does not state (as a number, or as a stated percentage of a stated number)
  sets nothing aside, and `status` says why under `findings_not_used`. The set-aside does not
  change any constraint and proves nothing: the accepted ECO is conditional on a human
  confirming the finding, and the ECO record and the report say so.

ECO ops file:
```json
[{"op": "buffer_net", "net": "some_net", "cell": "sky130_fd_sc_hd__buf_4", "max_fanout": 10},
 {"op": "repeater", "net": "some_bus[3]", "cell": "sky130_fd_sc_hd__buf_4", "position": 0.0},
 {"op": "resize", "instance": "_01234_", "cell": "sky130_fd_sc_hd__nand2_4"},
 {"op": "hold_delay", "pin": "some_reg/D", "cell": "sky130_fd_sc_hd__dlygate4sd1_1", "count": 1},
 {"op": "reroute", "net": "some_net"}]
```
(`reroute`: routed ECO only.)
```

Finding file:
```json
{"class": "constraint_bug | constraint_bug_protected | unjustified_exception | real_violation | design_rule",
 "disposition": "proposed_sdc | reported_protected | reported | eco_fixed | eco_partial | needs_rtl_change | eco_rejected | eco_not_attempted",
 "title": "one line",
 "subject": "the registers, ports, clocks or SDC line this is about, by name",
 "clusters": ["S01"],
 "explanation": "what is wrong, why this class, numbers with run ids",
 "evidence": {"runs": ["<run id>"], "proofs": ["V01"], "eco": ["E01"], "proposals": ["P01"], "signoffs": ["S01"], "trials": ["T01"]}}
```
Allowed dispositions: `constraint_bug` → `proposed_sdc`; `constraint_bug_protected` →
`reported_protected`; `unjustified_exception` → `reported`; `real_violation` →
`eco_fixed`, `eco_partial`, `needs_rtl_change`, `eco_rejected`, `eco_not_attempted`;
`design_rule` → `eco_fixed`, `eco_partial`, `reported`.

What a constraint finding must cite (the tool checks the runs, never the text, and stores which failing
endpoints the evidence explains):
- `constraint_bug`: a proposal whose what-if run makes at least one failing endpoint pass.
- `constraint_bug_protected`: a `whatif` run that replaces the suspected line or adds the missing one.
- `unjustified_exception`: the proof or structural check that FAILED for the exception (not a PROVEN /
  CONFIRMED one), and a `whatif` run that drops or replaces that exception.
- A `violation.run` or a `repair-trial` under a `whatif` run is accepted only if that run changes nothing
  but exceptions in force (dropped or replaced): a failure that exists only under a changed clock, delay
  or added line is not a violation of this design.

`eco_fixed` and `eco_partial` must cite an accepted ECO. For a `real_violation` recorded as `eco_fixed`,
the cited ECO must have an operation on the failing paths, and `violation.run` must be a run of a design
that was in force (not the run of a rejected patch). A `real_violation` recorded as `eco_fixed`
also names what it fixed, in the form below (`"violation": {"run", "check", "endpoints"}`, the
endpoints failing in that run): none of them may fail in the current run (hold: none below the routing
margin) nor after extraction in the last `signoff`, which must be of the design in force. Otherwise
record `eco_partial`. If `violation.run` is a `whatif` run (a path that an exception in force hides
fails only there), the tool times the design in force, and the extracted design of that signoff,
under the constraints of that run as well: "fixed" and "still open" are read there too, and the
entry names those runs under `view`. A real violation that is still
open is recorded as not fixed, and the tool checks the entry against the workspace:
```json
{"class": "real_violation", "disposition": "eco_rejected",
 "violation": {"run": "<run id, also listed in evidence.runs>", "check": "setup | hold",
               "endpoints": ["some_reg/D"]},
 "evidence": {"runs": ["<run id>"], "eco": ["E03", "E04"]}, "...": "title, subject, explanation as above"}
```
- `violation.endpoints` must fail that check in that run (setup at ss, hold at ff); leave
  it out to mean every failing endpoint of that check in that run. At least one must
  still fail in the current run. For hold, an endpoint below the routing margin counts
  as failing here, so one that passes against zero but is still below the margin can be
  recorded as open.
- `eco_rejected`: `evidence.eco` lists only rejected attempts, and at least one of them
  has an operation on those failing paths. The ledger adds the gates each one failed.
- `eco_not_attempted`: no ECO attempt has an operation on those paths; `evidence.eco` is
  empty and `"no_eco_reason": "..."` says why nothing was tried.
- `needs_rtl_change` (setup only): `evidence.trials` lists at least one `repair-trial` of the design in
  force. `"violation": {"endpoints": [..]}` names endpoints the trial leaves failing; leave it out to mean all
  of them. An endpoint that any trial under the same constraints closed is refused: split it off into its own
  finding. The ledger adds the slack the trial reached.

## Amending a finding

A recorded finding is never left wrong and never recorded twice: amend it.
`changes.json` holds only the fields to change, e.g. `{"clusters": ["S01", "S02"]}` or
`{"explanation": "...", "evidence": {"runs": ["<run id>", "<run id>"]}}`. A field given replaces the
recorded one; inside `evidence` each list given replaces that list, the others stay.
- The amended entry passes through every check of a new finding, against the workspace as it is
  now. A class or disposition can be changed only into one whose requirements are met (a proposal
  for `constraint_bug`, an accepted ECO for `eco_fixed`, endpoints that still fail for `eco_rejected`).
- The id stays. Earlier versions are kept with their time (`history`); `status` and `report` show
  the revision.
- The ECO gate reads the findings as they are now: after amending the runs a finding cites, check
  `gate_views` in `status`. ECOs already gated are not re-judged; `status` lists the ones gated
  before a class or citation changed.
- A `path-...` run id (one endpoint) can be cited in `evidence.runs` beside a full run, but not as
  `violation.run` and not as the what-if run a gate view rests on.

## Final answer

Short summary: timing at start and now (run ids), each finding with class and
disposition, proposals awaiting human approval, what remains open and why.
