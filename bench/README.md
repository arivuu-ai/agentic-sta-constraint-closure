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
