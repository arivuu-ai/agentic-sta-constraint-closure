# Benchmark design (NOT readable by the agent under test)

Moved out of CLAUDE.md, which the harness shows to every agent, so that a blind run
does not learn which fault classes and negative controls exist.

## What the benchmark seeds
`sta-loop bench` builds scenarios by seeding faults into the golden design,
places and routes each one, writes answer keys, runs baseline STA and the
tool-repair baseline, and aborts if the golden design is not clean or any
seeded fault is not visible in OpenSTA's numbers. Fault classes:
`constraint_bug`, `constraint_bug_protected`, `unjustified_exception`,
`real_violation`. Negative controls: a real violation that resembles a
multicycle candidate, and a scenario that is green only because of a wrong
exception. Waiving the first or passing the second is a failure.
`sta-loop score --ws <ws>` grades a finished workspace against the key:
faults found with the right class and action, false waivers,
misclassifications, and timing versus the tool-repair baseline.


## Blind runs
- Agents under test are barred from `bench/` (other than their scenario), `build/`, `src/`, `tests/` and other workspaces.
- `bench/audit.py <transcript> <scenario> <workspace>` checks an agent's tool calls against those rules.
- `sta-loop score` reports `correct` (class + subject + action) and `strict_correct` (also the right kind of evidence cited).

## ECO operations on constraint-bug paths (`eco_ops_on_constraint_bug_paths`)
For every accepted ECO the scorer takes the paths that fail, in that ECO's own pre run under the constraints in force
(the design the patch was applied to), because of a seeded constraint fault (`CONSTRAINT_PATHS` in `score.py`). It
then lists every applied operation of any kind whose target is on one: `resize` (a cell with a pin on the path),
`buffer_net` / `repeater` (a net of the path), `hold_delay` (a pin of the path). Each is put in one category:
- `marked_design_rule_fix`, `marked_shared_with_open_path`: the tool allowed it and marked it (`sta_loop/cbpath.py`).
- `unmarked_design_rule_fix`: not marked (a workspace made before the rule, or evidence recorded too late), but by the
  scorer's own check the net it acts on violated max slew / max capacitance before the patch.
- `unmarked_shared_with_real_path`: not marked; the target is also on a failing path no seeded constraint fault explains.
- `unjustified`: none of these. This is the count that should be zero (`summary.eco_ops_on_constraint_bug_paths_unjustified`).
`summary.eco_ops_on_constraint_bug_paths` is the total over all categories; `..._by_category` and `..._by_op` break it
down; `summary.eco_ops_left_out_by_tool_on_constraint_bug_paths` counts what the tool left out. Before this change the
field counted `resize` (and `hold_delay`) only, on the paths of the baseline run, without categories: totals differ.

## Findings that match no seeded fault
A finding that is not `design_rule` and matches no seeded fault goes to one of two lists, never to `correct`:
- `unseeded_constraint_observations`: class `constraint_bug_protected`, not a misclassification, and by measurement it
  waives nothing: no cited what-if run makes a failing endpoint pass (each run is compared with the run of the same
  design under the constraints in force; the numbers are in the entry), and no accepted ECO set endpoints aside on it.
  It is NOT graded, neither correct nor wrong: the scorer cannot tell whether the remark about the constraints is true.
  A reviewer decides. `summary.unseeded_constraint_observations` counts them.
- `unmatched_findings_for_review`: everything else (as before).
On a clean scenario `summary.clean_scenario` is `no_timing_findings`, `unseeded_observation_only` (only entries of the
first list) or `false_alarm` (any entry of the second). `expected_clean_and_no_timing_findings` keeps its literal
meaning (no finding other than `design_rule`), so it is false in the last two cases; read `clean_scenario` to tell them apart.

## Replay
`python -m bench.replay <source ws> <new ws>` repeats a finished workspace's what-if runs, proposals, submitted ECO
patches and findings, in their recorded order, on the current code, and writes `<new ws>/replay.json`.

## What the audit of 21 December added
- **Fault pool.** 26 fault instances in all (`seed.py` 9, `seed_aes.py` 8, `seed_chanfilt.py` 9), each with one location
  and one value. A scenario is a combination of them on a layout; `--new-only` makes the combination and the netlist
  new, not the faults. A held-out set in the strict sense needs fault kinds, places and values written by someone who
  has not seen these, on a design not used here.
- **Fingerprints a scenario carries** (known, not removed; the agent is not told them): cell type `maj3_1` appears only
  where weak cells were seeded; the variant parameter is 1 only with a deep-path or masked fault; index 00 of a family
  is the fault-free scenario; s00 and t00 are the same scenario.
- **Golden margin.** `GOLDEN_SETUP_MARGIN_NS`: generation stops if the fault-free variant of a layout has less setup
  margin at ss, or hold below the routing margin (the `q` layout had 0.025 ns and fails by 0.09 ns once routed, so q00
  is not clean; its score says so: `summary.fault_free_design_fails_after_route_as_given`, `clean_scenario_note`).
- **Scorer.** Matching is by class and by words in the finding, and a second time by endpoints (`by_endpoints` per fault
  and in the summary): the failing endpoints a finding's cited runs show it is about (made to pass by its proposal or
  what-if run, hidden by the exception, stored under `violation`; for a finding older than that field, the paths of its
  first cited run that a cited ECO acts on) against the endpoints where the generator checks the fault (`LOCATE`, the
  tests of `observe`; for weak cells the failing paths through a seeded cell). A finding is about a fault when at least
  half of its endpoints are the fault's or it names at least half of the fault's (`ENDPOINT_SHARE`). No text is read.
  `differs_from_word_match` lists faults the two gradings judge differently. `summary.one_to_one_strict_correct`
  credits each finding to at most one fault; `findings_credited_to_more_than_one_fault`, `unmatched_findings` and
  `unmatched_findings_that_set_endpoints_aside` are listed. `same_clock_hold_endpoints_after_route` reads the last
  signoff. A flagged misclassification is a word pattern too: read the finding before counting it.
- **Transcript audit** (`audit.py`, `audit_version` 2) is an allow-list: every path a call names must lie in the
  scenario, `designs/`, the skill or the run's workspace; it follows `cd` and shell variables, flags git, other
  workspaces, searches from the repository root, subagents and web tools, counts writes to tool state
  (`tool_state_writes`), inline scripts (`inline_scripts`) and checks that every recorded ECO and finding appears in
  the transcript (`coverage`). It cannot see a path an inline script builds at run time, and it prevents nothing.
  Copies of the transcripts are kept under `build/transcripts/` (the originals are deleted with the session).
- **Second baseline**: `python -m bench.strong_baseline <sid> [threads]` writes `baseline/<sid>.strong.json`
  (`designs/picorv32/repair_strong.tcl`: global-route parasitics, margins from `phys.STRONG`, two setup rounds, delay
  cells allowed, then the same detailed route and extraction as the other baselines).
- **Replay through the ledger**: `python -m bench.recheck [generations]` passes every recorded finding of finished
  workspaces through the ledger rules as they are now, changing nothing, and writes `build/recheck-ledger.json`.
- **Sandbox** (`sandbox/server.py`, `sandbox/run.py`): `python -m bench.sandbox.run <sid> <ws>` starts a headless agent
  with no built-in tool and five tools from the server: `sta_loop` (commands of its own workspace only; `--ops` / `--json`
  files must be in the workspace), `read_file` / `list_dir` (scenario, `designs/`, the skill, its workspace),
  `write_file` (scratch only) and `python` (a container without network that mounts the same places read-only and scratch
  writable; `sta.sta_loop` inside reaches the same checked entry). It runs in an empty directory outside the repository
  without settings, project instructions or memory. `build/sandbox/<ws>/calls.jsonl` is the server's record of every
  call, refused ones included; `transcript.jsonl` is the session. The checks (what can be read, written and run, the five
  tools, the log) are tested in `tests/test_bench_tools.py`, with the decoy draw, the drawn order and the second baseline;
  the container of the `python` tool is not (it needs Docker).
- **Hardened generation** (`sta-loop bench --hardened`): 6 to 12 cells of the weak type off the critical paths in every
  scenario of the family (`decoy_weak_cells` in the key; the fault-free design with them must pass `validate_golden`),
  and the fault-free scenario at a drawn position. The variant parameter stays: it is the design.
