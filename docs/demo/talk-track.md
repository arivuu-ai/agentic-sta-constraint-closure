# Demo and talk track

About 12 minutes: 2 to frame it, 6 live, 2 on results, 2 on the ask. The live commands take about 50 seconds in total;
the rest is you talking.

## Before you start

- From the repository root, Docker running, terminal at least 130 columns wide, large font.
- Rehearse once: `.venv/bin/python docs/demo/demo.py --auto`
- Open `work/v9-c08/trace.html` in a browser tab, and the results page in another.
- Live version: `.venv/bin/python docs/demo/demo.py` (press Enter before each step).
- If anything fails live, show `docs/demo/recorded-output.txt`. It is a recording of the same script; say so.
- It runs only on a machine that has `bench/scenarios/c08` and `work/v9-c08`. Neither is in git.

## Opening (2 min)

> When a chip misses timing, every failing path has one of three causes. The rule we gave the tool is wrong. The path is
> slow and a small fix will do. Or the path is slow and the design has to change. In the report they look the same.
>
> Mix them up one way and you waste cells on paths that were fine. Mix them up the other way and you ship a broken chip.
>
> There is a fourth case, and it is the one I want to show you: the report looks fine, because a wrong rule is hiding the failure.

## Live demo (6 min)

**1. What the timing tool says today.**
> This is a small signal-processing block with a 25.4 ns clock. Two setup failures, one hold failure. Nothing dramatic.

**2. What those failures are.**
> All three sit between two clocks that have nothing to do with each other. The design note says so, the constraints file
> does not. The circuit has the proper synchronizers. Add the missing line as a what-if, and everything passes.
>
> Most people would stop here: one constraint missing, the block is clean. That is wrong.

Pause on that line. It is the setup for step 4.

**3. Is each exception true?**
> Two lines tell the tool "this path has three clock cycles, relax". Nobody re-checks lines like these. We ask for a proof
> from the source code. The first is proven. The second is refuted: those registers load on every clock.

**4. What the false exception was hiding.**
> Take the false line away. Sixteen more endpoints fail, the worst by 33 ns. The signal arrives at 59 ns and is needed at 26,
> through 153 cells in a row. No cell swap fixes that. The design has to change.
>
> If the exception were true, 59 ns would fit in three cycles. That is why the report looked clean.

OpenROAD's own repair, given the same files, never mentions this path. It was told not to look.

**5. Could the agent wave it through anyway?**
> Agents make mistakes, so the rules are in the tool, not in the prompt. Ask it to propose that exception on the failed proof:
> refused. And a proposal that does have a proof still waits for a person.

**6. A real fix.**
> Three overloaded nets. The patch is placed, routed and timed, and has to pass seven checks. Accepted: 427 violating pins
> down to 143, in under ten seconds.

**7. A bad fix, and an illegal one.**
> Same nets, weakest buffers, to save area. Rejected, and the design is untouched. Now swap a gate for one with different
> logic: refused before it even runs.

**8. What a person receives.**
> This is from the finished blind run on this same block. Four findings, each with its evidence: the missing clock line, the
> false exception, the path that needs a design change, and the electrical fixes. After full routing, two pins are left, both
> set by a constraint, and no wiring violations.

Switch to the trace page and scroll once, top to bottom: every step, proof and gate decision in order.

## Results (2 min)

> That block was one of 21 test cases held back until the code was frozen. They carry 34 planted faults, 8 of them traps like
> this one. Four of the 21 turned out to be copies of cases we already knew. On the 17 new ones it was 31 of 31.

| | 21 held-back cases |
|---|---|
| Faults classified correctly | 34 of 34 |
| Real failures waved through | 0 |
| Clean designs wrongly flagged | 0 of 3 |
| Designs left with wiring violations | 0 (OpenROAD's repair: 1) |
| Hold failures after routing, all cases | 4, all from a missing clock constraint (OpenROAD's repair: 21) |

> Because of those four copies we made 14 more cases and checked that none repeats an old one: 20 of 20 faults, nothing waved
> through, 2 hold failures after routing against 22 for OpenROAD's repair.

> On the 29 cases we developed on, we ran everything twice: 102 of 102, and both runs agreed every time.

Then say the limits yourself, before anyone asks:

> These faults are planted, by us. The designs are small and open. One corner each for setup and hold. This shows the method
> works. It does not show it works on your chip.

## The ask (2 min)

> What would settle it is one real block: its constraints, its timing reports, and what turned out to be wrong in them. An
> old, taped-out block is ideal, because the answer is already known. We run it blind and you grade it.

If that is hard to share, ask for a smaller thing: the constraints file and a list of exceptions that were later found wrong.

## Questions to expect

**Has it ever been wrong?** Yes. In the first round it got 69 of 70. It found real hold failures but could not record them
as still open; that was a gap in the tool, since fixed. It has never called a real failure a constraint problem.

**Is it better than OpenROAD's repair?** They do different jobs. Repair trusts the constraints and fixes what it is shown.
On the larger designs the loop ends with far fewer electrical violations (2 or 3 pins against 128 to 378). On this small
block the two are equal. On raw speed-up OpenROAD can be stronger: in two of the 21 cases it repaired a real adder path almost
completely (0.13 ns short) where our agent stopped at 1.0 and 1.8 ns. We fixed that: before the agent may say "needs a design change", the tool now runs
OpenROAD's repair on just those paths and refuses the claim for any it can close. Re-run, both adders close completely. We knew
those two cases by then, so it shows the fix works, not that it generalises. In three more cases OpenROAD leaves fewer setup
failures, on paths whose constraints are wrong.

**What went wrong along the way?** In the 58 repeat runs, 12 ended with wiring violations, 185 in the worst case, because the
agent added too many buffers at once and nothing checked for it. That is why there is now a seventh check. None since, in 35 held-back runs.

**What if the agent makes something up?** It cannot enter a number. Findings must cite a recorded run or proof, and the tool
checks them. It cannot edit constraints or approve its own proposals.

**How long does a full run take?** 12 to 87 minutes on the held-back cases. Almost all of it is detailed routing.

**Will it scale to a real block?** Not shown. Our largest design is about 17,000 cells.

**Does it work with commercial tools?** Not today; it drives OpenSTA, OpenROAD and Yosys. The constraints format is the
industry one. Connecting another timing tool is work we have not done.

**What still needs a person?** Approving every constraint change, judging delay cells placed inside synchronizers, and
making the design changes it asks for.

## If you only have 5 minutes

Opening, then steps 1 to 4, then the results table and the ask. Use `--auto` and talk over it.
