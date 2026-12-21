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

> Because of those four copies we made 14 more cases with new layouts: 20 of 20 faults, nothing waved through, 2 hold
> failures after routing against 22 for OpenROAD's repair. One of the 3 clean cases was flagged, and the agent was right:
> that design misses setup by 0.09 ns once routed, which our generator had not checked.

> On the 29 cases we developed on, we ran everything twice: all 51 faults right both times, and both runs agreed every time.

Then say the three caveats on those numbers:

> First, the 14 are less new than they sound. Half of them have a constraints file identical to an earlier case, and every
> fault in them is one of 26 we had used before. The agent's procedure was written around those 26.
>
> Second, the OpenROAD we compare against is a weak recipe: one pass, on estimated wires, no margins, no delay cells.
> 20 of its 22 hold failures miss by under 10 ps. A second baseline was then run: the same repair on routing estimates, with margins (0.3 ns setup, 40 ps hold, 20% slew and capacitance) and delay cells allowed. Over the 35 runs of the 21 held-back and the 14 newer cases, after routing, violating pins are 74 for the loop, 5,497 for the first baseline and 168 for the second; hold endpoints failing 6, 43 and 9; setup endpoints failing 433, 264 and 241. Against the second baseline the loop has fewer violating pins in 14 runs and the same in 21, fewer hold failures in 2 runs, and never fewer setup failures (more in 10, mostly on paths that fail because of a seeded constraint fault, which the loop reports and does not repair). So most of the repair gap came from the weak recipe. What the loop adds is the classification, not a better repair.
>
> Third, the count is by fault, graded on the finding's class and its wording, not endpoint by endpoint.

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
On the larger designs the loop ends with fewer electrical violations: 1 to 3 pins against 128 to 428 for the weak recipe, and
against 2 to 20 for the fair one. On this small block the two are equal or one pin apart. On raw speed-up OpenROAD can be stronger: in two of the 21 cases it repaired a real adder path almost
completely (0.13 ns short) where our agent stopped at 1.0 and 1.8 ns. We fixed that: before the agent may say "needs a design change", the tool now runs
OpenROAD's repair on just those paths and refuses the claim for any it can close. Re-run, both adders close completely. We knew
those two cases by then, so it shows the fix works, not that it generalises. In three more of the 21 cases OpenROAD leaves
fewer setup failures, on paths whose constraints are wrong; the 14 newer cases add three more (d01, d02, q02).

**What went wrong along the way?** In the 58 repeat runs, 12 ended with wiring violations, 185 in the worst case, because the
agent added too many buffers at once and nothing checked for it. That is why there is now a seventh check. None since, in the 35 runs after it.

**What if the agent makes something up?** It cannot enter a number. Findings must cite a recorded run or proof, and the tool
checks them. It cannot edit constraints or approve its own proposals.

**Did the agent peek at the answers?** We read every tool call of the 95 runs whose transcripts we still have, 3,530 calls,
against an allowed list: none flagged, none wrote to the tool's own state, and every recorded fix and finding appears in a
transcript. Two limits. The transcripts of two early rounds, 43 runs, are gone. And a file opened from inside a script the
agent wrote would not be seen. Of the 3,530 calls, 2,144 run an inline script.

**Could the agent have peeked anyway?** Not in the last round. There the agents had no shell and no file access, only five
tools that refuse everything outside their own case, and the tool's records were read-only to them. Nine new cases, with the
tell-tale marks removed from the generator: 14 of 14 faults, nothing waved through, 3 of 3 clean cases kept clean, 5 of 780
calls refused, all of them a mistyped file path. Against OpenROAD's own repair on those nine,
after routing (loop / first recipe / fair recipe): 9 / 1,613 / 43 violating pins, 0 / 19 / 2 hold failures, 53 / 48 / 44 setup
endpoints failing.

**Is the grading just matching words in the agent's findings?** It was. It is now done a second time without reading any
text: the endpoints a finding's own tool runs show it is about, against the endpoints where the fault sits. Over all 104
scored runs, 164 of 175 gradings come out the same; the other 11 are older "needs a design change" findings whose records
hold no endpoints, so they cannot be graded that way. None is contradicted, and the three latest rounds agree in full.

**Did your own review find anything wrong?** Yes. Some "fixed" claims were not tight enough: 36 runs called the electrical
violations fixed with 2 pins left on the reset input, where one more buffer leaves 1. Those now read "partly fixed". A
"fixed" claim on a path that a wrong exception hides was tested with the exception still in place; it is now tested without
it. No timing or constraint finding changed class.

**How long does a full run take?** 12 to 87 minutes on the 21 held-back cases, 5 to 33 on the 14 newer ones. Almost all of
it is detailed routing.

**Will it scale to a real block?** Not shown. Our largest design is about 17,000 cells.

**Does it work with commercial tools?** Not today; it drives OpenSTA, OpenROAD and Yosys. The constraints format is the
industry one. Connecting another timing tool is work we have not done.

**What still needs a person?** Approving every constraint change, judging delay cells placed inside synchronizers, and
making the design changes it asks for.

## If you only have 5 minutes

Opening, then steps 1 to 4, then the results table and the ask. Use `--auto` and talk over it.
