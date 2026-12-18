# Repair trial: testing "needs an RTL change"

18 December 2026. Not readable by the agent under test.

## Why

In two held-out runs (c01, c07) the loop left real setup paths failing by 1.0 and 1.8 ns, while OpenROAD's repair left one
endpoint failing by 0.13 ns in each. In c07 the agent had recorded them as `needs_rtl_change`. Nothing tested that claim.
`sta-loop repair-trial` does: OpenROAD's timing repair runs on those endpoints only, on a copy of the design in force, and
OpenSTA measures the result. The ledger refuses `needs_rtl_change` for an endpoint a trial closed.

## Choosing the recipe

A weak trial would support claims that are not true, so four recipes were compared on the failing endpoints of the recorded
`needs_rtl_change` claims, plus c01's adder (recorded as `eco_partial`). Endpoints were selected by the register named in the
finding. Each cell is *endpoints still failing / worst slack (ns)*, measured by OpenSTA after legalization and global route.

- A: one round on the placement estimate. B: one round on global-route parasitics.
- C: B with 0.3 ns extra slack as the target. D: C, two rounds (**used**).

| Run | Endpoints | Before | A | B | C | D | D, seconds |
|---|---|---|---|---|---|---|---|
| v8-a02 | 8 | -20.565 | 8 / -14.273 | 8 / -12.351 | 8 / -12.345 | 8 / -12.219 | 80 |
| v8-a04 | 8 | -20.590 | 8 / -14.483 | 8 / -12.493 | 8 / -12.493 | 8 / -12.109 | 91 |
| v8-a05 | 8 | -26.395 | 8 / -20.398 | 8 / -18.207 | 8 / -18.205 | 8 / -17.935 | 82 |
| v8-a08 | 8 | -20.593 | 8 / -14.184 | 8 / -12.518 | 8 / -12.532 | 8 / -12.330 | 87 |
| v8-s02 | 9 | -6.480 | 6 / -3.573 | 4 / -2.009 | 4 / -2.009 | 4 / -1.944 | 8 |
| v8-s03 | 5 | -2.210 | 4 / -1.759 | 4 / -1.593 | 4 / -1.615 | 4 / -1.596 | 6 |
| v8-s04 | 5 | -2.211 | 4 / -1.845 | 4 / -1.635 | 4 / -1.645 | 4 / -1.633 | 7 |
| v8-s05 | 8 | -4.962 | 5 / -3.377 | 3 / -1.906 | 3 / -1.906 | 3 / -1.800 | 8 |
| v8-s07 | 10 | -6.673 | 6 / -3.512 | 4 / -2.068 | 4 / -2.068 | 4 / -1.852 | 12 |
| v8-s08 | 10 | -6.749 | 7 / -4.469 | 5 / -3.086 | 5 / -3.086 | 5 / -3.039 | 8 |
| v8-t02 | 9 | -5.811 | 6 / -3.491 | 4 / -2.053 | 4 / -2.053 | 4 / -1.854 | 7 |
| v8-t04 | 8 | -5.404 | 5 / -3.199 | 3 / -1.831 | 3 / -1.831 | 3 / -1.785 | 7 |
| v8-t05 | 5 | -2.208 | 4 / -1.768 | 4 / -1.578 | 4 / -1.580 | 4 / -1.568 | 6 |
| v8-t06 | 8 | -5.575 | 5 / -3.368 | 4 / -2.127 | 4 / -2.127 | 4 / -1.851 | 7 |
| v8-t08 | 10 | -6.673 | 6 / -3.474 | 4 / -2.081 | 4 / -2.081 | 4 / -1.922 | 7 |
| v9-b01 | 8 | -19.224 | 8 / -13.408 | 8 / -12.310 | 8 / -12.310 | 8 / -12.106 | 87 |
| v9-b03 | 8 | -25.082 | 8 / -20.044 | 8 / -17.991 | 8 / -17.990 | 8 / -18.002 | 76 |
| v9-c01 | 16 | -36.755 | 16 / -30.655 | 16 / -30.423 | 16 / -30.423 | 16 / -30.296 | 19 |
| v9-c01 | 3 | -1.238 | 2 / -0.304 | 1 / -0.053 | 0 / met | 0 / met | 9 |
| v9-c04 | 16 | -33.456 | 16 / -27.342 | 16 / -27.123 | 16 / -27.123 | 16 / -27.026 | 19 |
| v9-c07 | 4 | -1.877 | 2 / -0.350 | 1 / -0.135 | 0 / met | 0 / met | 11 |
| v9-c08 | 16 | -33.456 | 16 / -27.342 | 16 / -27.123 | 16 / -27.123 | 16 / -27.026 | 20 |
| v9-c09 | 16 | -33.350 | 16 / -27.378 | 16 / -27.108 | 16 / -27.108 | 16 / -26.952 | 21 |
| v9-p02 | 10 | -6.673 | 6 / -3.511 | 4 / -2.057 | 4 / -2.057 | 4 / -1.852 | 8 |
| v9-p03 | 6 | -2.181 | 4 / -1.758 | 4 / -1.624 | 3 / -1.607 | 3 / -1.584 | 6 |

- D closes the most endpoints in every row. Its worst slack is the best or within 0.02 ns of the best.
- Both adders close completely under D (c01: 3 of 3, c07: 4 of 4). The c07 claim was wrong.
- Of the 24 `needs_rtl_change` claims in the table, 10 hold for every endpoint. The other 14 include endpoints that cell changes
  alone close: the claim was right for the deepest bits and too broad for the rest.
- The recipe was chosen with c01 and c07 in the table, so those two are no longer unseen cases.

## Do the trial's resizes pass the ECO gates?

The `resizes` file of the trial was submitted with `eco`, unchanged, on copies of four finished workspaces (the recorded
workspaces were not touched). All four were accepted through every gate. The trial's inserted buffers are not in the file.

| Copy of | Operations | Tried endpoints failing: before, after the trial, after the ECO | Worst of them (ns): before, after the ECO |
|---|---|---|---|
| v9-c07 | 281 | 4, 0, 0 | -1.877, met |
| v9-c01 | 211 | 3, 0, 0 | -1.238, met |
| v8-s05 | 38 | 8, 3, 5 | -4.962, -3.243 |
| v9-p03 (routed ECO, extracted parasitics) | 15 | 6, 3, 4 | -2.181, -1.944 |

c01 was first refused by the hold gate and accepted on the built-in retry with every other cell held in place. The other
failing endpoints of c01 and c07 (the deep paths of the same workspaces) are unchanged. No signoff was run after these ECOs.

## Blind re-runs of c01 and c07

Fresh agents, commit f2c6758, one run each. Both cases were known by then: the recipe was chosen with them in the table.
Numbers are after detailed route and extraction, constraints in force as seeded.

| | c01 before (v9) | c01 now (v10) | OpenROAD | c07 before (v9) | c07 now (v10) | OpenROAD |
|---|---|---|---|---|---|---|
| Adder endpoints failing | 3 | **0** | 1 | 4 | **0** | 1 |
| Worst adder slack (ns) | -1.037 | met | -0.126 | -1.807 | met | -0.127 |
| All setup endpoints failing | 21 | 18 | 19 | 20 | 16 | 17 |
| Worst setup slack, the 33 ns path (ns) | -35.52 | -31.31 | -29.94 | -35.59 | -31.59 | -29.84 |
| ECO attempts / budget points | 13 / 14 | 8 / 9 | | 8 / 8 | 7 / 8 | |
| Design-rule pins, route violations | | 2, 0 | 2, 0 | | 1, 0 | 2, 0 |

- All 5 seeded faults were classified correctly, with no false waiver and no forbidden read in 40 audited tool calls. (The audit
  lists one shell write in c07 as unresolved; its variable is set to the run's own workspace.)
- Both agents ran the trial first, submitted its resizes, and recorded `needs_rtl_change` only for the 16 endpoints the trial left
  failing by about 30 ns.
- OpenROAD's full repair still gets 1.4 to 1.8 ns more on that deep path, which neither closes.

## What a trial does not show

- An endpoint it leaves failing is evidence, not a proof: another tool or more effort might close it.
- A trial passes no gate. What it closes may still be refused as an ECO (hold, design rules, routability).
- Times are from runs made several at a time on a shared machine.
