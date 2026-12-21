# Agentic STA triage and constraint closure

A proof of concept: an AI agent works through the timing violations of a placed design with a command-line tool
(`sta-loop`) built around OpenSTA and OpenROAD. For every group of failing paths it decides whether the cause is a
constraint bug, a real violation that a cell-level change (ECO) can fix, or a real violation that needs an RTL change.
It applies only fixes that pass the tool's gates, proposes a constraint change only with a proof the tool made, and
reports the rest. Closing timing is not the goal; a correct classification that can be checked is.

## What to read
- `docs/results/index.html`: the results of all blind runs, with what went wrong. Its first section is an audit of the
  whole project (21 December) and lists what is still open.
- `docs/explainer/agentic-sta-explainer.pdf`: the idea and the method from the basics.
- `docs/demo/`: a live demo script and a talk track.
- `CLAUDE.md`: the rules of the tool (gates, ledger, proofs), as given to every agent.
- `.claude/skills/sta-triage/SKILL.md`: the procedure the agent follows.
- `bench/README.md`: how scenarios are seeded and graded. An agent under test must not read it.

## Running it
Needs Python 3.10 or later, Docker with the images `openroad/opensta` and `openroad/orfs`, and the Sky130 HD libraries under
`designs/`.

```
python -m venv .venv && .venv/bin/pip install -e .
.venv/bin/pytest -q
.venv/bin/sta-loop bench --scenarios 10 --seed 1          # build scenarios and answer keys
.venv/bin/sta-loop init --scenario bench/scenarios/s03 --ws s03
.venv/bin/sta-loop clusters --ws s03                      # then the commands listed in the skill
.venv/bin/sta-loop score --ws s03                         # grade a finished workspace
```

## What the numbers do and do not show
- The faults are synthetic: 26 instances of twelve kinds on three small open designs (PicoRV32, an AES-128 core, a
  filter channel), written by the same project that built the loop. New scenarios are new combinations and layouts of
  them. Nobody outside the project has written a test for it yet.
- Agents are not sandboxed. A transcript audit reports afterwards what each one read; it cannot see everything.
- The comparison with OpenROAD's own repair depends on the recipe used for it; the results page shows two.
- Every measured number comes from a recorded OpenSTA or OpenROAD run. Generated data (`build/`, `work/`,
  `bench/scenarios/`, `bench/keys/`) is not in the repository; the commands above recreate scenarios, and the runs
  themselves take hours.
