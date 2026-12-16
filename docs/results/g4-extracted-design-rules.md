# Design rules after detailed route: what the guard band misses, and the signoff step

Every number below comes from an OpenSTA run. Inputs: the 29 blind-run workspaces `work/v6-<sid>` (code
d80e63b), each with its last global-route estimate (`current.spef`) and its signoff
(`signoff/parasitics.spef`, OpenRCX after detailed route; violators in
`signoff/runs/signoff-constraints_in_force-*/ss/drv.json`). The what-if scaling runs are fresh OpenSTA
sessions at ss (`report_check_types -violators`) on the estimate with wire capacitance, and in two variants
resistance, multiplied by a factor.

## 1. What violates after extraction but not in the guard band (x1.3)

| family | workspaces | extracted violating nets | on a net driven by an input port | cell-driven | cell-driven shown by guard x1.3 |
|---|---|---|---|---|---|
| aes (`a`) | 9 | 57 | 9 nets, 15 pins | 48 nets, 215 pins | 0 |
| picorv32 (`s`) | 10 | 22 | 10 nets, 13 pins | 12 nets, 54 pins | 0 |
| picorv32 (`t`) | 10 | 26 | 10 nets, 16 pins | 16 nets, 79 pins | 0 |

The port-driven net is the reset pad in every workspace (the constraints give the port a 3.0 ns edge, the
limit is 1.5 ns). The guard band shows it, and no ECO can fix pins directly on it.

The cell-driven residue (76 nets, 348 pins), none of it on a net made by an ECO:

| | aes | picorv32 `s` | picorv32 `t` |
|---|---|---|---|
| extracted / estimated wire capacitance: min, median, 90th pct, max | 1.32, 1.54, 2.96, 5.18 | 1.33, 1.43, 2.10, 2.32 | 1.34, 1.44, 1.55, 2.05 |
| coupling share of the extracted capacitance, median | 0.60 | 0.64 | 0.65 |
| extracted / estimated resistance, median | 0.85 | 0.70 | 0.80 |
| estimated wire capacitance, median (pF) | 0.022 | 0.026 | 0.030 |
| fanout 1 or 2 / 3 to 10 | 26 / 22 | 8 / 4 | 10 / 6 |
| worst slew slack, median (ns) | -0.048 | -0.044 | -0.063 |
| most frequent drivers | nor2_1 (21), xnor2_1 (6) | clkbuf_1, o21ai_0 (3 each) | clkbuf_1 (4), o211ai_1, o21ai_0 (3 each) |

So the residue is small nets (1 to 10 loads) with a weak driver that sit just inside the limit in the estimate
and whose routed wire is 1.3 to 5 times heavier than estimated, mostly through coupling to neighbours, which
the global-route estimate does not model. Resistance is not the cause (the median extracted resistance of these nets is below the estimate).

Is one factor the right model? No. Extracted / estimated wire capacitance over all nets:

| estimated wire cap (pF) | aes: median, 90th, 99th pct, share above 1.3 | picorv32: median, 90th, 99th pct, share above 1.3 |
|---|---|---|
| below 0.005 | 0.96, 1.53, 2.73, 19% | 0.99, 1.51, 2.64, 20% |
| 0.005 to 0.02 | 1.08, 1.36, 1.64, 16% | 0.96, 1.25, 1.53, 7% |
| 0.02 to 0.05 | 1.09, 1.26, 1.43, 6% | 1.09, 1.26, 1.41, 6% |
| above 0.05 | 1.04, 1.15, 1.29, 1% | 1.15, 1.29, 1.43, 9% |

The median net is estimated correctly; the residue is the tail, and the tail is wide. A single factor that
catches it flags mostly clean nets:

| wire cap factor | aes: residue nets caught (of 48); clean nets flagged per workspace (median) | picorv32 `s` (of 12) | picorv32 `t` (of 16) |
|---|---|---|---|
| 1.3 (in force) | 0; 0 | 0; 0 | 0; 0 |
| 1.5 | 31; 119 | 10; 73 | 13; 76 |
| 1.75 | 38; 331 | 12; 160 | 15; 164 |
| 2.0 | 41; 580 | 12; 238 | 16; 243 |
| 3.0 | 45; 1742 | 12; 546 | 16; 530 |
| 4.0 | 47; 2461 | 12; 792 | 16; 785 |
| 1.3, resistance x 2 | 0; 1 | 0; 0 | 0; 1 |

A per-design factor does not help either (aes needs more than x4 for the last net). Scaling resistance adds
nothing.

What does reproduce the extraction is the ratio of each net: with every net scaled by max(1.3, its own
extracted / estimated ratio), the guard-band view of all 29 workspaces flags exactly the nets that violate
after extraction, with the same pin counts (1 to 50 per workspace), no net missed and none extra.

## 2. A second route of the same design is a different draw

Four of the workspaces were copied, a few drivers resized (2 to 12 cells), and routed and extracted again
(signoff S02 of `work/g4-<sid>`; first route: the v6 signoff). For the nets whose estimate did not change,
extracted wire capacitance of the second route / the first:

| estimated wire cap (pF) | picorv32 (s03, t05): 90th, 95th, 99th pct | aes (a04, a05): 90th, 95th, 99th pct |
|---|---|---|
| below 0.005 | 1.30, 1.47, 2.03 | 1.31, 1.50, 2.21 |
| 0.005 to 0.02 | 1.14, 1.21, 1.36 | 1.16, 1.23, 1.40 |
| 0.02 to 0.05 | 1.09, 1.12, 1.20 | 1.10, 1.14, 1.26 |
| above 0.05 | 1.07, 1.10, 1.17 | 1.09, 1.14, 1.22 |

The median is 1.00 in every class. So the ratio of a net is only partly a property of the net: the router
decides anew which wires run beside which. Consequence, measured: with the per-net ratio alone (no margin),
fixing every violator of the first route left 8, 9, 17 and 20 violating pins in the second (from 16, 17, 37,
50): the nets fixed stayed fixed, and 1 (picorv32) or 4 (aes) other nets per design went over a limit, with
second/first ratios of 1.05 to 2.27 for those nets.

`signoff.ROUTE_VARIATION` = 1.25 is chosen from this table: the 99th percentile for nets of at least 0.02 pF
estimated wire, the size of the residue nets (1.20 picorv32, 1.26 aes). Replayed on the second routes, a
margin of 1.25 on the first route's ratios shows 7 of those 10 new nets (1.1: 5, 1.15: 7, 1.3: 8); the other three
moved by 1.44, 1.52 and 2.27 (all aes). The price is more nets to fix: with ratio x 1.25 the view flags 26 to
91 nets per workspace on the 29 first routes (1 to 12 of them violate in that route).

## 3. What was built

`sta-loop signoff` is now a step of the loop (`src/sta_loop/signoff.py`; see CLAUDE.md, "Signoff step"):
it lists the extracted violators in the form `drv` uses, stores the per-net ratios above 1.3, and
re-measures the design in force with them (ratio x `signoff.ROUTE_VARIATION`, never below 1.3), so that `drv`, gate 5 and the pin count of gate 3 see the
extracted violators. The fix is an ordinary ECO in the global-routed flow, through all gates unchanged; a
second signoff confirms it, and both records are kept. One constant was added (`ROUTE_VARIATION`, section 2);
the floor stays `run.DRV_GUARD_CAP_SCALE`, and a per-net factor can only raise it.

Not chosen: gate 5 on extracted parasitics for every ECO (a detailed route with extraction took 14 to 39 minutes
here, on a loaded machine with 4 threads, against 6 to 50 seconds for an ECO), and a larger or per-class factor (table above).

## 4. Result on four workspaces

Copies `work/g4-<sid>` of `work/v6-<sid>`. S01 is the v6 signoff taken as it is (`--from-existing`); then
closing ECOs, signoff S02, closing ECOs with the route-variation margin, signoff S03. All numbers are under
the constraints in force, from the signoff runs named in `work/g4-<sid>/signoff/S0n.json`.

Extracted violating pins (of which on the reset port net, whose edge the constraints set to 3.0 ns against a
1.5 ns limit: no ECO can fix those):

| workspace | S01 (v6) | S02: violators of S01 fixed | S03: nets within the margin fixed too | floor | setup failing endpoints S01 / S03 | hold failing endpoints S01 / S02 / S03 | route violations |
|---|---|---|---|---|---|---|---|
| a05 | 50 (1) | 20 (1) | 10 (1) | 1: `e04t2_rep1_90/A` on `arst` | 8 / 8 | 0 / 0 / 0 | 0 / 0 / 0 |
| a04 | 37 (1) | 17 (1) | 16 (1) | 1: on `arst` | 2 / 2 | 9 / 11 / 10 | 0 / 0 / 0 |
| t05 | 17 (2) | 9 (2) | 9 (2) | 2: `rst_n_reg/RESET_B`, `u_rst.ff[0]_reg/RESET_B` on `rst_n_async` | 5 / 4 | 0 / 0 / 0 | 0 / 0 / 0 |
| s03 | 16 (2) | 8 (2) | 2 (2) | 2: the same two pins | 8 / 8 | 0 / 0 / 0 | 0 / 0 / 0 |

The target (down to the floor) is met on s03 only. In the other three, every net fixed stayed fixed, and S03
shows 1 (t05), 2 (a05) and 4 (a04) cell-driven nets that were clean in both earlier routes and whose
extracted/estimated ratio in the third route is 1.41 to 2.95. In a04 the number of hold-failing endpoints is
one above the v6 signoff (two above in S02); the endpoints that come and go fail by less than 9 ps, the worst
one (-0.43 ns) is the same in all three.

ECOs of the closing rounds, all through the unchanged gates: a05 E09 to E12 (11, 84 of 93, 9, 2 operations;
all accepted), a04 E11 to E15 (10 of 11, 2, 94 of 99, 5, 2; all accepted), t05 E13 (2), E14 (64 resizes,
rejected by gate 5), E15 (64 repeaters, accepted), s03 E10 to E12 (2, 53 of 69, 16; accepted). After them
the calibrated guard band showed only the reset-port pins in all four.

Run time added: a signoff took 866 to 2353 s (detailed route and extraction; 4 threads, machine shared and
loaded), plus 4 to 9 s for its two OpenSTA runs and 4 to 9 s to re-measure with the calibrated guard band;
a closing ECO 6 to 50 s.

## 5. What this does not solve

Fixing in the global-routed design and routing again from scratch cannot converge to zero: each route is a new
draw from the nets near a limit, and the margin that would cover the largest moves seen (x2.3 between two
routes) flags far more than can be fixed. Closing the last nets needs the fix to keep the route it was
measured on, i.e. an ECO inside the detailed-routed design with incremental routing. Built afterwards: section 6.

## 6. Routed ECO: the fix keeps the route it was measured on

`sta-loop eco --routed` (`src/sta_loop/routed.py`, `designs/picorv32/eco_routed.tcl`; CLAUDE.md, "Routed ECO") makes
the patch inside the routed database of the latest signoff: cells outside the patch are held, the nets on the
patch's cells and the nets of a route violation lose their wires, a global route makes guides, and OpenROAD's
detailed router routes the nets without wires and keeps every other net's wires (incremental mode, rip-up mode INCR
in `drt/src/dr/FlexDR.cpp`). The design is then extracted and gated on extracted parasitics.

What had to be found out first (all measured in this OpenROAD build):
- `global_route -start_incremental` on a database read from disk writes guides the detailed router rejects
  (DRT-0218 on 42 nets, a04) even with no change; a full global route (1 to 3 s) does not.
- OpenRCX re-orders the stored wires of every net, and the router misreads re-ordered wires when it reads them back:
  a database written after extraction gave 176,577 violations at the first iteration with nothing changed (a04),
  and the same route of s03 written after extraction had 89 nets the router stops on (DRT-1010); written before
  extraction, 0 such nets. So the signoff and the routed ECO write the database first, and every extraction of a
  route is made from the written database in a fresh process (`reextract.tcl`). Two such extractions are identical;
  an extraction made inside the routing run is not (same wire capacitance per net, a differently ordered RC network,
  setup WNS 15 ps apart on s03). A signoff extracted the old way is extracted again once when the routed mode starts.
- With guides on every net the router can re-route a kept net next to a violation in later iterations; with guides
  only on the re-routed nets 22 violations were left on s03 that it could not touch.

Result on copies of `work/v7-a04` and `work/v6-{s03,t05,a05}` (signoff of the design in force with the new scripts,
then routed ECOs; constraints in force; "start" is the routed pre-run of the first routed ECO; numbers from the
runs named; the final check is a `signoff` of the routed design, which extracts the kept route again):

| workspace | start: pins after extraction (port floor), route violations | routed ECO | after: pins, route violations | setup WNS / failing, start -> after | hold WNS / failing | re-extraction | seconds |
|---|---|---|---|---|---|---|---|
| a04 | 14 (3), 1 | E07: 2 ops + the 2 nets of the route violation, accepted | 3 (3), 0 | -1.8533 / 2 -> -1.8521 / 2 | -0.4106 / 1 -> -0.4106 / 1 | S05: equal | 1882 |
| s03 | 16 (2), 0 | E10: 2 ops, accepted | 2 (2), 0 | -2.6567 / 8 -> -2.6562 / 8 | 0 failing, worst 0.1006 -> 0.1006 | S04: equal | 349 |
| t05 | 17 (2), 0 | E13: 2 ops, accepted | 2 (2), 0 | -2.0853 / 6 -> -2.0855 / 6 | 0 failing -> 0 | S03: equal | 444 |
| a05 | 50 (1), 0 | E09: 11 repeaters, accepted | 1 (1), 0 | -25.1234 / 8 -> -25.1238 / 8 | 0 failing -> 0 | S03: equal | 174 |

Run ids: a04 start `eco-E07-routed-pre-20261217T014745-097b60eddd46`, after `eco-E07-20261217T021850-839fdaeddd46`,
re-extraction `signoff-constraints_in_force-20261217T021918-839fdaeddd46`; s03 `eco-E10-routed-pre-20261217T020236-91919cbb947c`,
`eco-E10-inforce-20261217T020810-144891bb947c`, `signoff-constraints_in_force-20261217T021130-144891bb947c`; t05
`eco-E13-routed-pre-20261217T012124-9f6a76aace63`, `eco-E13-20261217T012840-d3e805aace63`,
`signoff-constraints_in_force-20261217T012915-d3e805aace63`; a05 `eco-E09-routed-pre-20261217T031524-23205064c968`,
`eco-E09-20261217T031811-102b3564c968`, `signoff-constraints_in_force-20261217T032817-102b3564c968`.

Each reached the floor (only pins on the reset input port, whose edge the constraints set to 3.0 ns against a 1.5 ns
limit) in one routed ECO, with 0 route violations, and the count held when the kept route was extracted again. Setup
and hold are not worse on a04 and s03. On t05 the worst setup endpoint moved by 0.19 ps and on a05 by 0.40 ps, inside
the gate's 10 ps tolerance for an already failing endpoint but worse: on a05 all eight failing endpoints moved by
0.40 ps through a lower capture clock latency, no patched net on their paths. Cause: a route read back from the
database shows spacing violations between clock and signal wires that the original run did not report (23 on s03
with nothing changed), and the router's repair of them can move a clock wire. Taking the guides off the clock nets
(so they cannot move) left 11 of them unrepaired on s03; not adopted. Of 7,774 nets of s03, a two-operation routed
ECO changed the extracted wire capacitance of 161 by more than 1%; 6,803 were identical. Time of a routed ECO:
6 to 7 minutes on picorv32, 3 to 31 minutes on aes (most of it in the router's later iterations), on a machine with a load
of 50 to 75; a new signoff took 37 to 41 minutes (picorv32) and 87 to 117 minutes (aes) on the same machine.
