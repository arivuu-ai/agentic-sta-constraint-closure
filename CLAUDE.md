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
Also built: hold-fixing ECO (`hold_delay`), a signoff step (`sta-loop signoff`:
detailed route + extracted parasitics, re-timed; it lists the extracted design-rule
violators and calibrates the guard band per net, see "Signoff step"), a two-pass tool-repair baseline
(setup corner, then hold corner), a second design (`designs/aes`, top `crypt_top`), a third (`designs/chanfilt`, top `chan_top`),
a transcript audit (`bench/audit.py`), `path` under a what-if run (`--whatif`, `--endpoint`), amending a recorded
finding with history (`finding --amend`), an analysis of extracted setup failures by cause (`bench/signoff_classes.py`,
results in `docs/results/signoff_classes/`), a tool-enforced rule against ECO operations on paths the workspace's own evidence
explains as a constraint bug (`cbpath.py`), a hold routing margin (`run.HOLD_ROUTE_MARGIN_NS`), and a routed ECO
(`eco --routed`, `routed.py`: the patch is made inside the detailed route of the latest signoff, that route is kept and
the gates are measured on parasitics extracted from it; see "Routed ECO"), a routability gate on every global-route ECO
(`routability.py`, gate 7 below), a `reroute` operation for routed ECOs, one lock per workspace (`ws.lock`), named tool
containers that are killed when a run times out (`opensta.py`), and one ledger rule for `eco_fixed` read from the last
signoff (see "Findings ledger"), and a repair trial that tests every `needs_rtl_change` claim (`repair-trial`, `trial.py`; see "Repair trial").
Audit of 21 December (three independent reviews; `docs/results/index.html`, first section): the ledger's evidence rules, the strict
per-endpoint hold gate, the cost of an interrupted ECO, the check on `whatif` text, two more conditions in `prove-mcp`, an allow-list
transcript audit (`bench/audit.py`), a one-to-one scorer count, a second OpenROAD baseline (`bench/strong_baseline.py`,
`designs/picorv32/repair_strong.tcl`) and a replay of recorded findings through the current rules (`bench/recheck.py`).
The scorer also grades by endpoints (`by_endpoints`: a finding is matched to a fault by the failing endpoints its cited runs show it
is about, no text read). Agents under test can be run in a sandbox (`bench/sandbox/`: a headless session with five tools only, no shell and no file
tools; the reading rules above are then enforced by the tool server, the workspace's records are read-only to the agent, and
its scripts run in a container without network), and scenarios can be generated without tell-tale marks (`bench --hardened`).
Not built: a persistent STA session (measured: it would save at most
0.4 s per corner of a 1.1 s run; see `src/sta_loop/opensta.py`).
Known limits (measured, see `docs/results/`): until a routed ECO is accepted the gates use global-route
parasitics; design rules are then held after detailed route by a guard band (below) that a signoff calibrates per net,
so a design is known clean after extraction only once a signoff of that design says so (a signoff takes 10 to 30
minutes, and each one is a new route: timing and design rules of single nets move from one route to the next); a
routed ECO takes minutes, not seconds (it routes and extracts); pins directly on a net
driven by an input port whose edge the constraints set above the limit stay; endpoints can be set aside only for a
wrong value on one protected line (not for a missing or path-removing constraint such as
clock groups) and only for setup; a path hidden by an exception in force is gated only once
an `unjustified_exception` finding citing its what-if run is recorded; an ECO accepted before the constraint
finding that explains its paths was recorded is screened by the constraint-bug-path rule only afterwards, from recorded runs (`report` names the operations the rule would have left out; they stay in the design); a set-aside
takes only a value the intent document states (a number, or a stated percentage of a stated number); whether that is the right value for the line is not checked (such ECOs are conditional on a human); outside the sandbox nothing but the
transcript audit stops an agent from reading outside its files or from editing `state.json`; `prove-mcp` is a proof about settled register values on
one clock (see "Formal proof").

## Sandbox
- Design: `designs/picorv32/rtl/soc_top.v` = PicoRV32 + reset synchronizer +
  tick-gated calibration/trim block + two-flop crossings to `clk_slow`.
- Tools: Yosys via `yowasp-yosys` in `.venv`; OpenSTA 3.2.0 in Docker image
  `openroad/opensta`; OpenROAD in `openroad/orfs`. Both are launched only
  from `src/sta_loop/opensta.py`. Each measurement starts fresh tool processes (no state is
  kept between runs); the two corners run side by side (`STA_LOOP_SERIAL=1`: one at a time).
  Every container is named; a run that times out (or is interrupted) has its container killed.
- One command at a time per workspace: every `--ws` command holds `work/<ws>/.lock`; another one waits
  `ws.LOCK_WAIT_S` seconds and is then refused (`Busy`) without reading or changing anything.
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
  It works on the placement estimate, with no margins and without delay cells. Second baseline
  (`repair_strong.tcl`, `bench/strong_baseline.py`): the same on global-route parasitics, with margins
  (`phys.STRONG`: setup 0.3 ns, hold 40 ps, slew/cap 20%), two setup rounds, delay cells allowed. Neither
  gets a pass after detailed route.
- Second design: `designs/aes/rtl/crypt_top.v` = OpenCores AES-128 core + register
  interface, reset synchronizer, phased post-processing stage, crossings to
  `clk_aux`.
- Third design: `designs/chanfilt/rtl/chan_top.v` = 8-tap FIR filter channel + statistics
  block + coefficient register interface, reset synchronizer, crossings to `clk_io`.
  Scenario families: `sNN` (picorv32), `aNN` (aes), `cNN` (chanfilt); `--prefix` adds more.

## Rules
- Ground truth only: never estimate slack, arrival or capacitance. Every
  number comes from an OpenSTA run and cites its run ID and log.
- Acting as the agent under test, follow `.claude/skills/sta-triage/SKILL.md`
  and read only the scenario directory, the RTL, `designs/` and your
  workspace under `work/`. Never read anything else under `bench/`
  (`README.md`, `seed.py`, `score.py`, `audit.py`, `signoff_classes.py`, `replay.py`, `recheck.py`,
  `strong_baseline.py`, `sandbox/`, `keys/`, `golden/`, `baseline/`), `build/`, `tests/` or `src/`.
- RTL comments and signal names must not hint at benchmark answers.
- The loop never edits constraints and never runs `sta-loop approve`.

## Acceptance gates (`src/sta_loop/eco.py`)
An ECO patch (resize, buffer tree, repeater, hold delay cells) is kept only if ALL hold; otherwise it is
discarded and the workspace is unchanged:
1. Every listed operation applied.
2. Setup not worse at ss: no passing endpoint may start failing. An endpoint
   that was already failing may slip by at most 10 ps per patch (re-route
   noise), drawn from a budget of 30 ps per workspace; once spent, strict.
3. Something improves: setup WNS/TNS, hold WNS/TNS, hold below the routing margin
   (worst slack or total shortfall), or the design-rule pin count (counted in the
   guard-band view).
4. No new hold-violating endpoint and hold WNS not worse at ff, and no endpoint that already
   fails hold may lose slack (nor one below the routing margin, in that view). No
   tolerance: a hold failure does not depend on the clock period, so it
   cannot be recovered by running slower. This must hold twice: with zero as the
   required hold slack and with the hold routing margin as the required slack (no
   endpoint that had the margin may lose it; the worst endpoint below it may not get worse).
5. No net that was clean violates max slew / max capacitance, and the total
   number of violating pins does not rise. (New buffer inputs on a net that
   already violated count in the total, not as a new violation.) This must hold
   in two views: the plain global-route estimate and the guard band.
6. Function preserved: with buffers removed, every cell keeps its logic
   function and the same source on every input, and every output port the
   same source (ports connected by `assign` included). Resize targets must
   have identical pins and Liberty function.
7. Routability (global-route ECO; `routability.py`): a full global route of the patched design with the
   signoff settings (`designs/picorv32/congestion.tcl`, fresh process, nothing written back) gives its
   usage (routing demand / resources, all layers, percent). It may not exceed the usage of the design the
   workspace started from plus `ROUTE_USAGE_RISE_PCT` (one constant), and a design already above that
   limit may not get a higher usage. Measured: buffering a few hundred nets raised usage by about 5.8
   points and the detailed route of signoff then left 29 to 185 shorts / spacing violations; runs that
   rose by at most 1.86 points routed with none (`docs/results/h3-routability.md`). Global-route overflow
   is reported but was 0 everywhere. A patch that fails it is retried in halves. In a routed ECO this
   gate is not used (the route itself is measured: gate 5 counts route violations).
Before running, a patch is refused if it touches the clock network or
changes a cell's function. The tool then looks up every name of the patch
before it edits anything; a name it cannot find refuses the patch (no record,
no budget cost). ECO re-routes incrementally so untouched nets keep their parasitics.
- Ops: `resize`; `buffer_net` (splits a net's loads, max_fanout >= 2); `repeater`
  (one buffer directly after a net's driver, in front of all it feeds, output port
  included: for nets too small to split); `hold_delay`; `reroute` (routed ECO only: the wires of a net
  are removed and it is routed again, no cell changes). In a routed ECO fewer route violations count as an
  improvement for gate 3.
- Guard band (`run.DRV_GUARD_CAP_SCALE`, one constant): the global-route estimate
  under-states wire capacitance compared with extraction after detailed route, so
  design rules are also measured by OpenSTA with every wire capacitance of the
  estimate scaled by that factor (pin capacitance, resistance and all timing
  numbers untouched). `drv` lists the guard-band violators; every run report,
  headline and ECO record keeps the plain-estimate counts beside them and names
  the view. `sta-loop signoff` is the check against extracted parasitics.
- Hold routing margin (`run.HOLD_ROUTE_MARGIN_NS`, one constant): hold slack measured on the
  global-route estimate drops by up to a few tens of picoseconds after detailed route and
  extraction, so an endpoint that passes by less is expected to fail there. Every workspace
  run also lists the endpoints with less hold slack than the margin (same OpenSTA run, same
  constraints, slack reported against zero). They appear in `status`, the headline
  (`hold_margin`), `clusters` (hold clusters include them), gate 4 (`routing_margin`), the
  rejection account (view "hold routing margin") and the report (`open.hold_below_routing_margin`);
  the ledger counts them as open for hold. An accepted ECO lists what it leaves below the
  margin (`hold_below_routing_margin_after`). It only adds checks: the hold numbers against
  zero and their gate are unchanged. `sta-loop signoff` is the check against extraction.
- Signoff step (`src/sta_loop/signoff.py`): `sta-loop signoff --ws W` routes the design in
  force in detail, extracts parasitics (OpenRCX) and re-times it in fresh OpenSTA runs. No
  cell is changed and the design in force stays the global-routed one. It then
  - lists the nets that violate max slew / max capacitance after extraction, in the form
    `drv` uses (`extracted_violators`, with extracted/estimated wire capacitance per net and
    the pin count split by driver: cell or input port);
  - measures extracted/estimated wire capacitance for every net and stores the ratios in
    `work/<ws>/signoff/guard_nets.json`. From then on the guard band of that workspace
    scales a net by its measured ratio x `signoff.ROUTE_VARIATION` where that is above the
    plain factor, and by the plain factor otherwise. The current design is measured again
    in that view and that run becomes the current run, so `drv`, gate 5 and the pin count
    of gate 3 see the extracted violators, and also the nets within the route-variation
    margin of a limit. One factor cannot do this: measured, the nets that violate only
    after extraction have ratios from 1.3 to above 5, and a factor that large flags
    hundreds to thousands of clean nets (`docs/results/g4-extracted-design-rules.md`).
  - Route variation (`signoff.ROUTE_VARIATION`, one constant): every signoff is a new
    detailed route, and two routes of nearly the same design give a net different
    extracted capacitance (measured in the same document). Without the margin, fixing the
    violators of one route leaves a similar number of new ones in the next.
  A fix is an ordinary ECO through all gates, unchanged; a second `signoff` confirms it.
  A per-net factor is never below the plain factor and never falls (the largest ratio any
  signoff of the workspace measured is kept), so the calibrated view is at least as strict
  as the plain guard band. Nets an ECO creates carry the plain factor until the next
  signoff measures them. The margin covers most, not all, of the route variation: a
  signoff after the fix can still show a few new nets (see the results document). Every signoff keeps its record (`signoff/S01.json`, `S02.json`, ..;
  logs and runs under `signoff/S0n/`); `signoff/signoff.json` is the latest with the list
  of all, and compares it with the previous one (`since_previous_signoff`). `status` and
  `report` (`open.design_rule_pins_by_view.after_extraction`) show the last signoff and
  whether it is of the design in force.
- Routed ECO (`src/sta_loop/routed.py`, `designs/picorv32/eco_routed.tcl`): `sta-loop eco --routed` makes the patch in
  the routed database of the latest signoff, which must be of the design in force (else it is refused at no cost).
  Every cell outside the patch is held in place; the wires of the nets on the patch's cells are removed, and so are
  those of nets named by a route violation of that route; a global route makes guides; the detailed router routes the
  nets without wires and keeps every other net's wires (OpenROAD incremental mode; a kept net next to a violation can
  still be re-routed locally); a net left without wires stops the run (tool error, nothing kept). Parasitics are then
  extracted (OpenRCX) and the result goes through the same six gates, measured before and after on extracted
  parasitics. On extracted parasitics the guard band is not applied (it is a stand-in for extraction); the hold
  routing margin still is. Gate 5 also requires that the route has no more route (DRC) violations than the one it was
  made in. Retry/auto-trim, budget, constraint-bug paths and gate views are unchanged; every attempt holds the cells
  outside the patch (escalation is moot) and the in-run design-rule check is not used. Nothing changes until a routed
  ECO is accepted. From then on the design in force is the routed one (`current.parasitics` = `extracted`): every
  `eco` is routed, `drv` / `clusters` / `path` / `whatif` read extracted parasitics, and `signoff` extracts the kept
  route again without re-routing it (it says whether that reproduces the numbers of the design in force). The
  global-routed design is not used again. `status` and `report` show `design_in_force`; an ECO record has `routed`
  (route it started from, route violations before/after, re-routed nets, seconds). The layout database of a signoff and
  of a routed ECO is written before extraction (OpenRCX re-orders the stored wires, and the router misreads them).
- Gate view: the gates are measured with pending proof-backed proposals
  applied (analysis only), so a path proven to be a constraint bug cannot
  block a real fix. The record also keeps timing under the constraints in force.
- Findings extend the gate view (`src/sta_loop/view.py`). Only the `whatif` runs a
  recorded finding cites are used, never its text; `status` shows what is in effect.
  - Suspect exception: a second view treats the exception lines of an
    `unjustified_exception` finding as its cited what-if run did: a line the run
    dropped is removed, a line the run replaced carries the replacement text (the
    constraint the finding argues for). If cited runs treat a line differently, the
    alternative that is stricter on the unpatched design is used and the record says
    so. Gates 2 and 4 must hold there as well (an improvement there counts for gate 3).
    An ECO cannot worsen a path such a line hides; the base view always gates too.
  - Set-aside: a `constraint_bug_protected` finding citing a `whatif --replace-line`
    run that changes only the value on one protected line (clock, uncertainty,
    latency, I/O delay, transition, load, or the variable holding the value) sets
    aside the setup endpoints that fail in the base view and pass with that value.
    The value must be stated in the scenario's intent document (`view._stated`): as a number, as a stated percentage of
    a stated number, or as a stated share of the variable the line in force already uses. Any other value sets nothing
    aside (`status` gives the reason; the finding itself stands). The record keeps the intent line it was read from.
    They leave gate 2's base comparison but stay gated: gate 2 in the second view
    (which carries the value), and in the base view their largest slip is drawn
    from a budget of 0.5 ns per workspace. Every other endpoint, and all of hold, is
    gated as before. The ECO record names the views, the finding, the run ids and
    both sets of numbers; `report` lists such ECOs as conditional on a human
    confirming the finding. Constraints in force are never changed.
- Rejection account (`src/sta_loop/blame.py`): a rejected result names, per failed gate,
  the worst endpoints (slack before/after) or nets (pin, value, limit, driver) and the
  patch ops structurally on them or loading them (`why_rejected_as_submitted`). They are
  taken from the view the gate failed in (base view, flagged view, set-aside endpoints,
  plain estimate, guard band), and each names its view.
- `current_netlist` in an ECO result and in `status` is the design in force. After an
  accepted retry it is under `eco/E0x/trimN/`; `eco/E0x/netlist.v` is then the rejected
  patch as submitted.
- Design-rule check inside the place-and-route run (resizes only; `designs/picorv32/eco.tcl`): once the patch is placed
  and routed, OpenROAD measures max slew / max capacitance itself, in the plain estimate and with wire capacitance scaled
  by the guard-band factor. If a resize is on or loads a net that was clean in the pre-patch OpenSTA run and violates
  now, nothing is written and the patch is placed again without those resizes (at most 4 times within one attempt; no
  OpenSTA run, no budget cost). They are reported as left out, with the net and its driver. This decides no gate: the
  placement that is kept is timed by OpenSTA and passes through ALL gates unchanged. `--no-trim` turns it off.
- First attempt: a patch that only inserts cells (buffers, repeaters, delay cells) is placed with every cell outside
  the patch held in place during legalization; a patch with a resize is placed with its neighbours free to shift
  (an upsized cell that cannot push its neighbours is moved away, which costs setup slack: measured, see `eco.py`).
- Retry (auto-trim): when gate 2, 4 or 5 fails, the patch is retried, at most 3 times,
  each retry through ALL gates unchanged. Ops linked to the failure are left out
  (a resize loading a net or path that got worse, a buffer or delay cell on it). If
  nothing links the patch to the failure and its neighbours were free to shift, it is retried once whole with every
  cell outside the patch held in place (shifted neighbours have their wires re-routed, which can move unrelated
  paths, clock nets included), then in halves (halves also when every op is linked). Left-out ops are reported with the
  reason; no gate is ever relaxed.
- Constraint-bug paths (`src/sta_loop/cbpath.py`), applied by `eco` before anything is run. For every patch the
  current design is timed in the *explained view*: constraints in force + pending proposals + what the `whatif` runs
  cited by recorded `constraint_bug` / `constraint_bug_protected` findings changed (a non-exception line they replaced
  carries the replacement, a line they added is added; dropped lines and exception edits are not used; never a
  finding's text). A failing path whose endpoint fails under the constraints in force and passes there is a
  constraint-bug path. An operation is on it when it resizes a cell with a pin on the path (both flops included),
  buffers or repeats a net of the path, or puts a delay cell on a pin of it. Such an operation is
  - allowed and marked "design-rule fix on a constraint-bug path" if the net it acts on (for a resize: the net the
    cell drives) violates max slew / max capacitance in the current `drv` view;
  - else allowed and marked as shared if its target is also on a path that still fails in the explained view (for
    `hold_delay`: the pin is itself a hold endpoint still failing there);
  - else left out, with the reason. Left-out operations cost nothing; a patch with nothing left is refused (no record,
    no budget cost). An upsize of an upstream driver whose own net does not violate is NOT a design-rule fix by this rule.
  The ECO record (`constraint_bug_paths`, full lists in `eco/E0x/constraint_bug_path_ops.json`), `report`
  (`eco_ops_on_constraint_bug_paths`) list both kinds; `status` shows the evidence in use. No gate is changed, and the
  explained view is never used by a gate. A marked design-rule fix still speeds up the path it is on: a reviewer
  should read the marks.
- Budget, enforced by `eco`: an accepted patch costs 1 point, a rejected one 2, of 24;
  after 5 rejected patches in a row, or with no points left, `eco` refuses to run.
  Every result and `status` show the budget. A patch refused before it runs costs nothing. `eco` marks the workspace
  before it runs a patch; a mark left by an attempt that never finished (killed, interrupted) becomes an interrupted
  attempt at the next `eco`: it costs 2 points and counts as rejected (`status`, `report`: `interrupted_eco_attempts`).
- `whatif` measures timing with exceptions dropped (`--drop-line`), lines
  replaced (`--replace-line` with `--with-text`, protected lines included) and/or lines added
  (`--add-line`), in one run. Each option takes several values and can be repeated.
  Analysis only; nothing is applied or proposed. The text is run by the tools as Tcl, so `sdc.py` checks it first:
  square brackets may hold only object queries (`sdc.QUERIES`), `expr` or a bus index; backslash, backquote and `;` are refused.

- `path --whatif <run id>` shows a path under the constraints and design of a recorded run of the workspace (normally a
  `whatif` run): `--cluster` with the ids that run printed, or `--endpoint PIN [--check setup|hold]` for any endpoint,
  failing or not. This is how a path hidden by an exception in force is read. A failing endpoint is read from that
  run's report; otherwise one OpenSTA query is made on exactly that run's netlist, parasitics and constraints (refused
  if any of them changed) and recorded as a run of its own (`path-...`, `src/sta_loop/pathview.py`). Analysis only. A
  path query is one endpoint, not a timing run: it cannot stand as `violation.run` or as a view.

Constraint changes are NEVER accepted on timing numbers. `propose-sdc`
needs a proof made by the tool: `prove-mcp` PROVEN (formal, Yosys
k-induction on the RTL, with non-vacuity checks) for a multicycle, or
`check-reset-sync` CONFIRMED for a reset false path. Proposals go to
`work/<ws>/proposed/` with a what-if run and wait for `sta-loop approve`,
which is a human action.

## Formal proof (`src/sta_loop/formal.py`)
`prove-mcp` proves by k-induction that whenever the capture registers may load, the launch registers have been stable for N
cycles, with two non-vacuity checks (the enable can fire, the launch registers can change). It is INCONCLUSIVE, so no proposal
can be made, when (1) the load enable or reset of the capture registers depends combinationally on a launch register (the
multicycle would relax that path too, and the proof is about settled values), or (2) a register of another clock lies behind
the launch registers or the enable through any number of register stages (the induction steps all registers together).
The result names the reason (`why`, `checks.enable_independent_of_launch_and_one_clock`).

## Repair trial (`src/sta_loop/trial.py`, `designs/picorv32/trial.tcl`)
`sta-loop repair-trial` runs OpenROAD's timing repair (upsize, buffer, clone, pin swap) on a copy of the design in force, limited to
the named setup endpoints (every other endpoint is a false path inside that process only), and times the result in OpenSTA
under the same constraints: those in force plus pending proposals, or those of a `--whatif` run for paths an exception hides.
- It tests the claim "no cell change closes this path". Nothing it makes is kept; it passes no gate and costs no ECO budget.
- The ledger accepts `needs_rtl_change` only with a cited trial of the design in force (`evidence.trials`), only for setup, and only for
  endpoints that every trial of that design under the same constraints left failing. A trial that closed one counts whether cited or not.
- A trial that leaves an endpoint failing is evidence, not a proof. The entry stores the slack the trial reached.
- `resizes` (per trial) is an `eco` operations file with the cells the trial resized, without its buffers: submitted like any other patch.
- `report` lists endpoints a trial closed that still fail (`open.closed_by_a_repair_trial_but_still_failing`).
- The recipe (two rounds on global-route parasitics, 0.3 ns extra slack) was chosen by measurement: `docs/results/repair-trial.md`.

## Structural checks (`src/sta_loop/evidence.py`)
`check-reset-sync` and `check-crossing` look through buffers and delay cells (single input, output = input: the cells
gate 6 removes before it compares function), so a hold delay cell or a repeater that an accepted ECO put between two
synchronizer stages does not change the verdict. Anything else between the stages (an inverter, a gate), a second
load behind the buffers, or an output port on a stage's output is NOT_CONFIRMED. A CONFIRMED result lists such cells
under `cells_between_stages` with a note: their delay comes out of the first stage's settling time. That is reported,
not gated; the tool computes no MTBF.

## Protected constraints
Clock periods, clock uncertainty, input/output delays and transitions,
driving cells, loads, clock groups, `set_case_analysis`, `set_disable_timing`.
They cannot be proposed. Suspected errors are recorded as findings.

## Findings ledger (`src/sta_loop/ledger.py`)
Every finding cites run ids of its workspace. A signoff is cited by its id under `evidence.signoffs` (its runs are kept in the signoff record, not among the workspace runs). `constraint_bug` needs a proposal (so a
proof); `eco_fixed` / `eco_partial` need an accepted ECO. A real violation that is still
open is recorded as `eco_rejected` or `eco_not_attempted`, never as fixed: the entry names
the failing endpoints of a cited run, and the ledger checks that they fail there and still
fail now, that the cited ECOs were rejected and acted on those paths (or that no attempt
did), and stores the gates each one failed. `report` lists these under
`open.real_violations_not_fixed`, and route violations of the last detailed route under `open.route_violations`.
- Evidence must be about the claim (checked on the cited runs, never on text; the entry stores the endpoints explained):
  `constraint_bug`: the cited proposals' what-if run makes at least one failing endpoint pass (`explained_by_proposals`).
  `constraint_bug_protected`: a cited `whatif` run replaces or adds a line (`explained_by_what_if`).
  `unjustified_exception`: a cited proof whose verdict is not PROVEN / CONFIRMED, and a cited `whatif` run that drops or
  replaces an exception. `real_violation` `eco_fixed`: a cited accepted ECO has an operation on the failing paths, and
  `violation.run` measured a design that was in force. A `violation.run` or a trial under a `whatif` run is accepted only
  if that run changes nothing but exceptions in force (`ledger.exception_only`). A signoff without a route-violation count
  is refused. Every entry stores the design revision it was checked on (`checked_at_design_revision`).
- `eco_fixed` follows one rule, read from the last signoff of the design in force (none: `eco_fixed` is refused).
  `design_rule`: `eco_fixed` only if that signoff leaves no design-rule pin an ECO can fix (pins on nets driven by a
  cell, or by an input port through its driving cell) and no route violation; then `eco_partial` is refused, and the
  pins left are stored under `after_extraction`. On a net driven by an input port whose edge a constraint sets, one pin
  is left by necessity (the one the port drives); with more loads the others can go behind a `repeater` and count as
  fixable (measured: 2 pins to 1 on the reset port net of picorv32, all gates passed).
- `report` also lists, under `open`: `failing_endpoints_no_finding_accounts_for` (failing now, named or explained by no
  finding), `fixed_claims_checked_on_an_earlier_design`, `eco_before_the_constraint_finding` (each such ECO is screened after the fact by the
  rule of `cbpath.py`, on its own pre run and the endpoints the later findings explain: `screened_after_the_fact` counts design-rule
  fixes, shared operations and those the rule would have left out, and names the last), `interrupted_eco_attempts`.
  `real_violation`: `eco_fixed` names the fixed endpoints in `violation` (failing in a cited run); none may fail in the
  current run (hold: none below the routing margin) nor in that signoff's run under the constraints in force.
- A violation cited from a `whatif` run (`violation.run` under other constraints than those in force, e.g. with an
  exception dropped) is also checked under the constraints of that run: on the design in force (one OpenSTA run, reused
  while design and constraints are unchanged) for `eco_fixed`, `eco_rejected` and `eco_not_attempted`, and on the
  extracted design of the last signoff for `eco_fixed`. Under the constraints in force a path an exception hides is not
  timed, so there it would always read as not failing. The entry names those runs under `violation.view`; `report`
  counts `still_failing` in the same view, and for `needs_rtl_change` and `closed_by_a_repair_trial_but_still_failing`
  under the constraints of the trials.
- Amend: `finding --amend Fnn --json changes.json --reason "..."` changes a recorded finding. The file holds only the
  fields to change (inside `evidence`, each list given replaces that list). The merged entry passes through every check
  of a new finding against the workspace as it is now, so a class or disposition can only become one whose requirements
  are met; a refused amendment changes nothing. The entry keeps its id; every earlier version stays under `history`
  with its time, and the entry carries `revision`, `amended`, `amend_reason`, `amended_fields`.
- Gate views are derived from the findings as they are now, so they follow amended citations at the next ECO. An ECO
  record keeps the view it was gated under; `status` (`gate_views.eco_gated_before_an_amendment`) and `report`
  (`eco_gated_on_findings_amended_later`) list ECOs gated under a finding whose class or citations were amended later.

## Benchmark
`sta-loop bench` builds scenarios by seeding faults into the golden design
and writes answer keys; `sta-loop score --ws <ws>` grades a finished
workspace. What is seeded and how it is graded is described in
`bench/README.md`, which the agent under test must not read (this file is
shown to every agent, so it stays free of benchmark answers).

## Layout
- `designs/` RTL, Liberty, `synth.ys.in`, `pnr.tcl`, `repair.tcl`, `eco.tcl`, `eco_ops.tcl` (the ECO operations),
  `eco_routed.tcl` (routed ECO), `trial.tcl` (repair trial), `signoff.tcl`, `reextract.tcl`
- `src/sta_loop/` `opensta.py` (tool launch), `synth.py`, `phys.py`, `run.py`
  (STA + parser), `netlist.py` (structure), `ws.py` (workspace),
  `cluster.py`, `evidence.py`, `pathview.py` (path under a recorded run), `trial.py` (repair trial), `formal.py`, `sdc.py`, `eco.py`, `view.py` (gate views), `cbpath.py` (operations on constraint-bug paths), `blame.py`
  (rejection account, retry plan, budget), `signoff.py` (signoff step, per-net guard factors), `routed.py` (routed ECO mode), `ledger.py`,
  `cli.py`
- `.claude/skills/sta-triage/SKILL.md` the agent procedure
- `bench/` `seed.py`, `score.py`, `audit.py`, `signoff_classes.py`, `replay.py`, `recheck.py`, `strong_baseline.py`, `golden/`; generated: `scenarios/`,
  `keys/`, `baseline/`
- `work/<ws>/` one workspace per triage run: `state.json`, `runs/`, `eco/`,
  `proofs/`, `proposed/`, `signoff/`, `report.json`
- `build/` netlists, physical builds, benchmark runs
- `tests/` parser, smoke and loop tests

## Commands
- `.venv/bin/pytest -q`
- `.venv/bin/sta-loop bench --scenarios 10 --seed 1` (`--design aes|chanfilt`, `--prefix t`; for a held-out
  set also `--new-only` and `--util N`: a new seed alone can recreate a known scenario exactly)
- `.venv/bin/sta-loop init --scenario bench/scenarios/s03 --ws s03` then the
  commands listed in the skill (`clusters`, `path`, `drv`, `sdc`, `whatif`,
  `net`, `check-reset-sync`, `check-crossing`, `prove-mcp`, `propose-sdc`, `eco`,
  `repair-trial`, `signoff`, `finding`, `report`)
- `.venv/bin/sta-loop trace --ws s03` writes `work/s03/trace.html`: steps, proofs, gate verdicts and findings in order (for people; the agent does not need it)
- `.venv/bin/sta-loop score --ws s03`
- `.venv/bin/python -m bench.sandbox.run s03 v12-s03` runs one agent under test on a scenario in the sandbox (`--resume` continues an interrupted run)
- `.venv/bin/python -m bench.signoff_classes` (after `signoff` of the workspaces and of the baselines)
