# H3: route violations after detailed route, and the routability gate

Question: 12 of 56 signed-off blind runs (round v8, 58 runs) ended with route (DRC) violations after the detailed route
of `signoff`, five of them with 29 to 185, where OpenROAD's own repair ends with 0 (picorv32) or at most 9 (aes). No gate
and no stop rule looked at the route. What predicts it, and how is it kept out of the loop?

## Measure

`designs/picorv32/congestion.tcl`: a full global route of a placed design with the settings of `signoff.tcl`, in a
fresh OpenROAD process, nothing written back (about 2 s for picorv32, 3.5 s for aes). From it: usage = routing demand /
routing resources over all layers (OpenROAD "Final congestion report", Total row), overflow, wirelength, and the
per-gcell usage map (`gcells >= 90%`). Deterministic: the same database measured twice gives the same numbers
(t00 as given: 31.87 %, 541215 um, 229 hot gcells both times).

Measured on 114 designs: the final design of every signed-off v8 run whose last signoff is of the design in force
(56), the 29 scenarios as given, and OpenROAD's repair of each (29). Route DRC: the last signoff of the run, or the
baseline signoff records (`bench/baseline/<sid>.signoff.json`). Data: `work/h3data/metrics.json` (worktree).

| group | designs | route DRC | usage rise over the scenario as given (points) |
|---|---|---|---|
| v8 runs, route DRC 29..185 (v8r-t00 185, v8-s09 128, v8r-s09 114, v8r-t03 106, v8-t09 29) | 5 | 29..185 | 5.72 .. 5.88 |
| v8 runs, route DRC 0 | 44 | 0 | 0.34 .. 1.86 |
| v8 runs, route DRC 1..7 | 7 | 1..7 | 0.39 .. 1.76 |
| OpenROAD repair | 29 | 0 (27), 1 (t01), 9 (a04) | 0.12 .. 0.65 |

- Overflow was 0 on all 114 designs, the five with 29..185 violations included: overflow does not predict it.
- Usage, wirelength (+85 to +89 mm in the five, at most +43 mm elsewhere) and hot gcells (+589..+618 vs at most +181)
  separate the five from everything else. The 1..9 violations are not predicted by any of them (the scenario a05 as
  given has 1, OpenROAD's repair of a04 has 9): they are route noise of the same size as in the tool baseline.
- Cause in the five: one or two patches of `buffer_net` on 250..320 nets of fanout about 32 (1000+ inserted cells);
  the clean runs fixed the same nets by upsizing their drivers (no wires added).

Partial patches (scenario t00, the 326 `buffer_net` operations of v8r-t00's first patch, every 4th / every 2nd / all,
each as the only patch, then `signoff`, 4 threads):

| patch | usage % (rise) | route DRC | workspace |
|---|---|---|---|
| none (as given) | 31.87 | 0 (baseline signoff) | |
| 82 ops (1/4) | 33.01 (+1.14) | not routed | h3-t00q |
| 163 ops (1/2) | 34.31 (+2.44) | 0 (S01, 1683 s) | h3-t00h |
| 326 ops (all) | 37.66 (+5.79) | not known: the detailed route did not finish within the 7200 s timeout (the half took 1683 s) | h3-t00f |

## Gate (gate 7, `routability_not_worse`)

Usage after a global-route patch <= usage of the design the workspace started from + `ROUTE_USAGE_RISE_PCT`, or not
above the usage before the patch. `ROUTE_USAGE_RISE_PCT = 3.0`: above the largest rise measured with a clean route
(+2.44, half patch; +1.86 over 44 clean runs) and well below the smallest rise with violations (+5.72). A patch that
fails it is retried in halves (auto-trim). Not used in routed ECO mode (gate 5 counts route violations there).

## Replays (`bench/replay.py`, patches as submitted, new gates)

Bad runs: the patches that crowded the routing are trimmed; then generic design-rule patches made through the tool
(drivers upsized, `buffer_net` only on nets whose driver is already the strongest buffer, repeaters where a resize
failed), then `signoff`.

| run | original: route DRC / extracted DRV pins / setup fail, WNS / hold fail | trimmed patch | replay final usage | replay: route DRC / extracted pins / setup fail, WNS / hold fail |
|---|---|---|---|---|
| v8r-t00 | 185 / 2 / 0 / 0 (S03) | E01 326 -> 163 ops | 34.02 | 0 / 2 (port edge, floor) / 0 / 0 |
| v8r-t03 | 106 / 2 / 2, -0.762 / 0 (S03) | E04 250 -> 62 ops | 34.53 | S01: 1 / 5 (3 cell) / 2, -0.711 / 0; then routed ECO E12 (repeater + `reroute` of the violating net: route DRC 1 -> 0, 338 s), S02: 0 / 2 (floor) / 2, -0.715 / 0 |
| v8-s09 | 128 / 6 / 21, -10.018 / 1 (S04) | E01 321 -> 161, E07-E09 trimmed | 34.86 | 0 / 2 (floor) / 21, -10.101 / 1 (hold WNS -0.315 vs -0.326) |

Clean runs: v8-t05, v8r-s08 (picorv32) and v8-a04 (aes) replayed: no patch failed the routability gate (usage rose
to 33.61, 33.49, 33.89 against limits 34.87, 34.83, 36.05). Their other rejections are gate 3 on patches made after
a signoff (the replay makes no signoff, so the calibrated nets those patches fixed do not violate there).

Cost: one global route per attempt, 1.3 to 3.5 s on average per attempt (start and pre-patch designs are measured
once and cached by database content), about 15 to 25 % of an ECO's wall time on picorv32.

Setup in the replays: the same failing endpoints as the originals (t00 0, t03 2, s09 21; those of s09 and t03 are the
scenarios' constraint findings, not touched by ECO). After extraction the worst slack is 49 ps better (t03) and 82 ps
worse (s09) than the original's last signoff; in the gate view every patch passed gate 2 (setup slip within its
tolerance). Hold: no new failing endpoint.

Signoff ids: h3r-v8r-t00 S01 (signoff-constraints_in_force-20261218T002022-dfeec5324996), h3r-v8r-t03 S01
(…T005404-776a10ec9647) and S02 after the routed ECO (…T010043-e28ce6ec9647), h3r-v8-s09 S01 (…T012523-9d6662757d4f).

Not done: the full-patch probe (h3-t00f) did not finish routing within the signoff timeout, so its route DRC is not
measured; it was started before containers were named and its container kept running after the timeout until it was
removed by hand (the defect fixed in `opensta.py`). The 1..9 route violations seen in clean runs are not predicted by
usage; they are left to `signoff` / routed ECO (`reroute`), as shown on t03.
