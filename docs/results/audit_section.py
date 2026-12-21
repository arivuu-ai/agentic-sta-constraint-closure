"""The section of the results page about the audit of 21 December (three independent reviews: tool rules, published
numbers, benchmark). Used by build_page.py.

Every number is read from stored files: build/audit2-*.json (the rewritten transcript audit), build/score2-*.json (the
stricter scorer), build/recheck-ledger.json (recorded findings replayed through the ledger rules of 21 December),
bench/baseline/*.signoff.json and *.strong.json (the two OpenROAD baselines) and work/<ws>/signoff/signoff.json.
The sentences that state a count without computing it here say where the count comes from in a comment beside them."""
import json
from pathlib import Path


def _pins(v: dict) -> int:
    return v["drv_violating_pins"]["max_slew"] + v["drv_violating_pins"]["max_capacitance"]


def compare(root: Path, wss: list[str]) -> dict:
    """Loop, first baseline and second baseline after detailed route, over the runs whose second baseline exists."""
    r = dict(n=0, pins=[0, 0, 0], hold=[0, 0, 0], setup=[0, 0, 0], drc=[0, 0, 0], p=[0, 0, 0], h=[0, 0, 0], s=[0, 0, 0], hold_worst=[0.0, 0.0, 0.0])
    for w in wss:
        sid = w.split("-", 1)[1]
        f, g = root / f"bench/baseline/{sid}.strong.json", root / f"work/{w}/signoff/signoff.json"
        if not f.exists() or not g.exists():
            continue
        g = json.loads(g.read_text())
        vs = [g["constraints_in_force"] | {"route_drc_violations": g["route_drc_violations"]},
              json.loads((root / f"bench/baseline/{sid}.signoff.json").read_text())["tool_repair"], json.loads(f.read_text())["after_route"]]
        r["n"] += 1
        for i, v in enumerate(vs):
            r["pins"][i] += _pins(v)
            r["hold"][i] += v["hold"]["failing_endpoints"]
            r["setup"][i] += v["setup"]["failing_endpoints"]
            r["drc"][i] += (v.get("route_drc_violations") or 0) > 0
            r["hold_worst"][i] = min(r["hold_worst"][i], v["hold"]["wns_ns"])
        for key, val in (("p", _pins), ("h", lambda v: v["hold"]["failing_endpoints"]), ("s", lambda v: v["setup"]["failing_endpoints"])):
            a, b = val(vs[0]), val(vs[2])
            r[key][0 if a < b else 1 if a == b else 2] += 1
    return r


def build(root: Path, rounds: list[tuple[str, list[str]]]) -> str:
    files = lambda pre, wss: [root / f"build/{pre}-{w}.json" for w in wss]
    if not all(f.exists() for _, wss in rounds for f in files("audit2", wss) + files("score2", wss)) or not (root / "build/recheck-ledger.json").exists():
        return ""
    cell = lambda x: f"<td class='n'>{x}</td>"
    A = lambda wss: [json.loads(f.read_text()) for f in files("audit2", wss)]
    Sc = lambda wss: [json.loads(f.read_text())["summary"] for f in files("score2", wss)]
    sm = lambda wss, k: sum(a[k] for a in A(wss))
    arow = lambda name, f: f"<tr><td>{name}</td>" + "".join(cell(f(wss)) for _, wss in rounds) + "</tr>"
    allw = [w for _, wss in rounds for w in wss]
    calls, inline = sm(allw, "tool_calls"), sm(allw, "inline_scripts")
    rc = json.loads((root / "build/recheck-ledger.json").read_text())["counts"]
    pinleft = rc.get("refused: design-rule 'fixed' with a pin left that a repeater behind the port removes", 0)
    sc = Sc(allw)
    # grading by endpoints (build/score3-*.json, written by the scorer of 21 December for every scored run)
    e3 = [r for f in sorted((root / "build").glob("score3-*.json")) for r in json.loads(f.read_text())["faults"]]
    e_all, e_ok = len(e3), sum(r["by_endpoints"]["one_to_one_strict_correct"] for r in e3)
    e_blind = [r for r in e3 if r["one_to_one_strict_correct"] != r["by_endpoints"]["one_to_one_strict_correct"]]
    e_none = sum(1 for r in e_blind if set(r["findings"]) & set(r["by_endpoints"]["findings_of_this_class_with_no_endpoints_on_record"]))
    e_runs = len(list((root / "build").glob("score3-*.json")))
    out = [
        "<section><h2>Audit, 21 December: what was wrong with this work, and what was changed</h2>",
        "<p>All of the work was audited by three independent reviewers (AI agents that had not built it): one read the tool's rules against its code, "
        "one recomputed every published number from the stored runs, one looked for anything that makes the benchmark less trustworthy than it is "
        "presented. The classification results reproduce. The comparison with OpenROAD, the audit of what the agents read and several of the tool's own "
        "checks were weaker than this page said. Each point says what was found and what was done about it.</p>",
        "<h3>1. The comparison with OpenROAD was not like for like</h3>",
        "<p>The OpenROAD baseline in every other table on this page is one repair pass on the placement estimate, with no margins and with delay cells "
        "excluded. The loop works on routing estimates, keeps a 40 ps hold margin, uses delay cells and goes on fixing after the design is routed. "
        "A second baseline was added: the same repair on routing estimates, with a 0.3 ns setup margin, a 40 ps hold margin, a 20% slew and capacitance "
        "margin and delay cells allowed. It still gets no pass after routing, which the loop does.</p>"]
    rows = []
    for name, wss in rounds:
        r = compare(root, wss)
        if not r["n"] or len(wss) < 5:
            continue
        tri = lambda k: f"{r[k][0]:,} / {r[k][1]:,} / <b>{r[k][2]:,}</b>"
        three = lambda k: " / ".join(str(x) for x in r[k])
        rows.append(f"<tr><td>{name} ({r['n']} of {len(wss)} runs compared)</td>{cell(tri('pins'))}{cell(tri('hold'))}{cell(tri('setup'))}{cell(tri('drc'))}"
                    f"{cell(three('p'))}{cell(three('h'))}{cell(three('s'))}</tr>")
    if rows:
        out += ["<div class='scroll'><table><thead><tr><th>After detailed routing, all runs together</th><th class='n'>Violating pins<br>loop / first baseline / <b>second</b></th>"
                "<th class='n'>Hold endpoints failing<br>loop / first / <b>second</b></th><th class='n'>Setup endpoints failing<br>loop / first / <b>second</b></th>"
                "<th class='n'>Runs with route violations<br>loop / first / <b>second</b></th><th class='n'>Pins: runs where the loop has<br>fewer / equal / more than the second</th>"
                "<th class='n'>Hold: fewer / equal / more</th><th class='n'>Setup: fewer / equal / more</th></tr></thead><tbody>", "\n".join(rows), "</tbody></table></div>",
                "<p class='note'>Constraints as seeded on all three sides, same routing and extraction script. Setup counts include paths that fail only because of a seeded "
                "constraint fault, which the loop reports and does not repair.</p>",
                "<p><b>What this changes.</b> Most of the gap in violating pins and hold failures shown elsewhere on this page came from the weak recipe. Against the second "
                "baseline the loop is still ahead on pins in some runs and never behind, about equal on hold, and behind on setup endpoints, partly because OpenROAD also "
                "speeds up paths whose only fault is a wrong constraint. What the loop adds is the classification and the proof-backed constraint findings, not a better repair.</p>"]
    else:
        out += ["<p class='note'>The second baseline is still being run; its numbers will be added here.</p>"]
    out += [
        "<h3>2. The check on what the agents read was a list of forbidden words</h3>",
        "<p>The transcript audit matched a short list of path names. It did not see a search over the whole repository, a listing of other runs' "
        "workspaces, git, a forbidden command reached through a shell variable, a subagent, or an edit of the tool's own state file. It was rewritten "
        "as an allow-list: every path a call names must be inside the run's scenario, the designs, the procedure or its own workspace. Every kept "
        "transcript was audited again.</p>",
        "<div class='scroll'><table><thead><tr><th>Rewritten audit</th>" + "".join(f"<th class='n'>{n}</th>" for n, _ in rounds) + "</tr></thead><tbody>",
        arow("Runs", len), arow("Tool calls audited", lambda w: f"{sm(w, 'tool_calls'):,}"),
        arow("<b>Calls outside the allow-list</b>", lambda w: f"<b>{sm(w, 'violations')}</b>"),
        arow("Writes to the tool's own state", lambda w: sm(w, "tool_state_writes")),
        arow("Transcript accounts for every recorded ECO and finding", lambda w: f"{sum(a['coverage'].get('transcript_accounts_for_every_record', False) for a in A(w))} of {len(w)}"),
        arow("Looks at other processes or containers", lambda w: f"{sm(w, 'process_inspection')} in {sum(1 for a in A(w) if a['process_inspection'])} runs"),
        arow("Writes outside the workspace", lambda w: sm(w, "writes_outside_workspace")),
        arow("Calls that run an inline script", lambda w: f"{sm(w, 'inline_scripts'):,}"),
        "</tbody></table></div>",
        f"<p class='note'>What it still cannot see: a path that an inline script builds while it runs ({inline:,} of the {calls:,} calls run an inline script; "
        "paths written out in them are checked). Nothing prevents a read; the audit only reports it afterwards. The transcripts of the runs of 10 to 14 December "
        "(43 runs) were not kept, so their '0 forbidden reads' rests on the old audit. Where agents looked at other processes it was mostly to wait "
        "for their own jobs; one listed the environment of other runs' containers. Transcripts are now kept with the build.</p>",
        "<h3>3. The tool accepted some claims on thin evidence</h3><ul>",
        "<li><b>A path hidden by a wrong exception</b> was tested for 'fixed' and 'still open' under the constraints that hide it, so the test passed by itself. "
        "It is now timed again without the exception, on the current design and on the routed one. The one recorded claim that depended on it (q01) is true. "
        # work/v11-q01: report.json before and after the change (4 endpoints of F04; u_cfg.trim_result[27])
        "The report of that run had also shown 4 hidden endpoints as closed that still fail, and missed one more that a repair trial had closed.</li>",
        "<li><b>Findings could cite evidence that was not about them.</b> A constraint finding needed only some run id; a wrong-exception finding needed only "
        "some proof, even a successful one; 'fixed' needed only some accepted ECO, and the failure could come from the run of a rejected patch. Each now has to "
        "cite a what-if run that shows the effect, a proof that failed, or an accepted ECO that acts on the path, and the tool records which endpoints the evidence explains.</li>",
        "<li><b>'Needs a design change' and 'still open' could be manufactured</b> from a what-if run with a tightened clock. Only a what-if run that removes or "
        "replaces an exception is accepted now.</li>",
        # measured over the accepted ECOs of the same 95 workspaces: gate-view pre and post runs of each
        "<li><b>Hold:</b> an endpoint that already failed could get worse as long as the worst one did not. Now no failing endpoint, and none below the 40 ps margin, "
        "may lose slack. Of 606 accepted patches in these runs, 1 would have been rejected (by 2.1 ps).</li>",
        "<li><b>The ECO budget could be avoided</b> by stopping a patch after its timing was on disk. A started attempt that never finishes now costs what a rejected one costs.</li>",
        "<li><b>What-if constraint text was run as Tcl</b> with the whole repository writable. Brackets may now hold only object queries and arithmetic.</li>",
        "<li><b>The multicycle proof</b> did not cover an enable that itself depends on the launching register, or registers of another clock behind it. Both now give "
        "'inconclusive'. The proofs used in the benchmark come out the same.</li>",
        f"<li><b>Replaying all {rc['findings']} recorded findings through the new rules:</b> none of the timing or constraint claims that could be replayed was refused "
        f"({rc['recorded_before_the_endpoint_list_existed']} older ones carry no endpoint list and cannot be replayed). <b>{pinleft} design-rule 'fixed' claims were refused:</b> "
        "they had left 1 or 2 pins on the reset-port net that one more buffer behind the port removes (tried on a copy of q00: 2 pins to 1, all gates passed). The tool "
        "had counted every pin on such a net as unfixable. It now counts one, and those claims would be 'partly fixed'. "
        f"({rc['refused'] - pinleft} more claim was refused for a route violation left; it was recorded on 17 December, before that rule existed.)</li></ul>",
        "<h3>4. The benchmark is narrower than 'new scenarios' suggests</h3><ul>",
        # bench/seed*.py FAULTS: 9 + 8 + 9; bench/keys and sha256 of bench/scenarios/*/constraints.sdc
        "<li><b>26 fault instances in all</b> (9 on the processor, 8 on the AES core, 9 on the filter), each with one location and one value. A new scenario is a new "
        "combination and a new layout of these. All 20 faults of the 14 newest scenarios had been seen before, and 7 of the 14 constraint files are identical to earlier "
        "ones. The procedure the agents follow has a branch for each kind of fault and was written while watching runs on them.</li>",
        "<li><b>s00 and t00 are the same scenario</b>, so the 29 known scenarios are 28, and the fault-free cases of the early rounds are two distinct designs.</li>",
        "<li><b>The scorer matches words, not endpoints:</b> a fault counts as found when a finding of the right class mentions the right block. Scored again with each "
        f"finding credited to one fault only, the result is the same ({sum(x['one_to_one_strict_correct'] for x in sc)} of {sum(x['seeded'] for x in sc)} over these "
        f"{len(allw)} runs, each known fault counted once per run). Extra findings cost nothing on a faulty scenario: {sum(x['unmatched_findings'] for x in sc)} match no seeded "
        f"fault and are listed for review. {sum(x['misclassifications'] for x in sc)} finding is flagged as a misclassification; it is the word pattern misreading a correct hold finding (b02). "
        f"<b>Graded a second time by endpoints</b> (added after this audit; no text is read: the failing endpoints a finding's cited runs show it is about, against the "
        f"endpoints where the generator checks the fault): over all {e_runs} scored runs, {e_ok} of {e_all} fault gradings come out the same. The other "
        f"{len(e_blind)} cannot be graded this way" + (f": all {e_none} are older 'needs a design change' findings whose records hold no endpoints" if e_none == len(e_blind) else f" ({e_none} for lack of recorded endpoints)")
        + ". None is contradicted. The three latest rounds agree in full.</li>",
        "<li><b>The fault-free processor layout of the newest set was not fault-free</b> (q00, reported below). The generator now requires 0.2 ns of setup margin "
        "and the hold margin before it accepts a layout; that one had 0.025 ns.</li>",
        "<li><b>Scenario files carry fingerprints</b> that someone who knows the generator could read (one cell type appears only where weak cells were seeded; a "
        "parameter is 1 only when a deep-path fault is present; scenario 00 is always the clean one). The agents are not told these and the audit shows no search "
        "outside their files. The first and the third are removed in the final round above; the parameter stays, because it is the design itself.</li></ul>",
        "<h3>Still open after this audit</h3><ul>",
        "<li>A held-out test worth the name needs fault kinds, places and values that nobody on the project has seen, written by someone else, on a design not used here.</li>",
        "<li><b>Closed in the final round above:</b> agents now run in a sandbox that holds only their files; the scenario marks are removed by a generator option; "
        "the rules changed in this audit were tried in nine fresh runs.</li>",
        "<li><b>Closed since:</b> the scorer also grades by endpoints (above). An ECO accepted before the constraint finding that explains its paths is now screened "
        "afterwards by the same rule, and the report names the operations that rule would have left out; in the 23 runs of the two latest rounds there is no such ECO. "
        "The sandbox checks, the hardened generator and the second baseline have tests.</li>",
        "<li><b>Closed since:</b> a constraint finding sets endpoints aside in the ECO gates only for a value the scenario's intent document states (a number, or a "
        "stated percentage of a stated number); any other value sets nothing aside. Replayed on all 186 recorded workspaces, the 46 set-asides ever made all used "
        "such a value. Whether it is the right value for that line is still for a person: these ECOs stay listed as conditional.</li>",
        "<li>The side-load buffering that lets OpenROAD close some real paths the loop leaves open is not built.</li></ul></section>"]
    return "\n".join(out)


R7 = [f"{f}{i:02d}" for f in "reg" for i in range(3)]


def round7(root: Path) -> str:
    """The round of 21 December: 9 scenarios generated with --hardened, agents in the sandbox, on the audited code.
    Reads build/score2-v12-*.json, build/sandbox/v12-*/calls.jsonl and result.json, work/v12-*/signoff/signoff.json
    and the baselines of those scenarios when they exist."""
    if not all((root / f"build/score2-v12-{s}.json").exists() for s in R7):
        return ""
    cell = lambda x: f"<td class='n'>{x}</td>"
    rows, tot = [], dict(c=0, s=0, fw=0, clean=0, cleanok=0, acc=0, att=0, calls=0, refused=0, cost=0.0, base=0)
    name = {"r": "processor", "e": "AES core", "g": "filter channel"}
    for s in R7:
        w = f"v12-{s}"
        d = json.loads((root / f"build/score2-{w}.json").read_text())
        sm = d["summary"]
        g = json.loads((root / f"work/{w}/signoff/signoff.json").read_text())
        c = g["constraints_in_force"]
        calls = [json.loads(x) for x in (root / f"build/sandbox/{w}/calls.jsonl").read_text().splitlines()]
        res = json.loads((root / f"build/sandbox/{w}/result.json").read_text())
        tot["c"] += sm["one_to_one_strict_correct"]; tot["s"] += sm["seeded"]; tot["fw"] += sm["false_waivers"]
        tot["clean"] += sm["seeded"] == 0; tot["cleanok"] += sm.get("clean_scenario") == "no_timing_findings"
        tot["acc"] += d["eco"]["accepted"]; tot["att"] += d["eco"]["attempted"]; tot["calls"] += len(calls)
        tot["refused"] += sum(1 for x in calls if x["refused"]); tot["cost"] += res.get("total_cost_usd") or 0
        b1, b2 = root / f"bench/baseline/{s}.signoff.json", root / f"bench/baseline/{s}.strong.json"
        if b1.exists() and b2.exists():
            tot["base"] += 1
            o, n = json.loads(b1.read_text())["tool_repair"], json.loads(b2.read_text())["after_route"]
            tri = lambda f: f"{f(c)} / {f(o)} / <b>{f(n)}</b>"
            for k, f in (("p", _pins), ("h", lambda v: v["hold"]["failing_endpoints"]), ("u", lambda v: v["setup"]["failing_endpoints"])):
                for i, v in enumerate((c, o, n)):
                    tot[f"{k}{i}"] = tot.get(f"{k}{i}", 0) + f(v)
        else:
            tri = lambda f: f"{f(c)} / &ndash; / &ndash;"
        rows.append(f"<tr><td>{s} ({name[s[0]]})</td>{cell(str(sm['one_to_one_strict_correct']) + ' of ' + str(sm['seeded']) if sm['seeded'] else 'fault-free: ' + ('kept clean' if sm.get('clean_scenario') == 'no_timing_findings' else 'flagged'))}"
                    f"{cell(str(d['eco']['accepted']) + ' of ' + str(d['eco']['attempted']))}{cell(tri(_pins))}{cell(tri(lambda v: v['hold']['failing_endpoints']))}"
                    f"{cell(tri(lambda v: v['setup']['failing_endpoints']))}{cell(g['route_drc_violations'])}{cell(str(len(calls)) + ' / ' + str(sum(1 for x in calls if x['refused'])))}</tr>")
    return "\n".join([
        "<section><h2>Final round, 21 December: 9 new scenarios, agents in a sandbox, on the audited code</h2>",
        "<p>This round answers three points of the audit below at once. <b>The agents could not read anything else:</b> each ran as a separate session with no shell "
        "and no file tools, only five tools from a server that refuses everything outside the run's scenario, the designs, the procedure and its own workspace. "
        "The tool's own records were read-only to the agent, scripts ran in a container without network, and every call was logged by the server. "
        "<b>The scenario marks are gone:</b> weak cells of the seeded type also sit off the critical paths in every scenario, and the fault-free scenario is at a drawn "
        "position. <b>The rules changed in the audit were in force.</b></p>",
        "<div class='scroll'><table><thead><tr><th>Scenario</th><th class='n'>Faults correct<br>(one finding per fault)</th><th class='n'>ECOs accepted</th>"
        "<th class='n'>Violating pins<br>loop / first baseline / <b>second</b></th><th class='n'>Hold endpoints failing<br>loop / first / <b>second</b></th>"
        "<th class='n'>Setup endpoints failing<br>loop / first / <b>second</b></th><th class='n'>Route violations (loop)</th><th class='n'>Tool calls / refused</th></tr></thead><tbody>",
        "\n".join(rows), "</tbody></table></div>",
        f"<p class='note'>After detailed routing and extraction, constraints as seeded. Baselines are OpenROAD's repair in the weak and the fair recipe of the audit section"
        + ("" if tot["base"] == len(R7) else f" ({tot['base']} of {len(R7)} measured so far)") + ". "
        "Setup failures left by the loop are on paths its constraint findings explain or that it recorded as needing a design change after a repair trial"
        + (f" (every report lists 0 failing endpoints no finding accounts for). All nine together, loop / first / second baseline: violating pins "
           f"{tot['p0']} / {tot['p1']:,} / {tot['p2']}, hold endpoints failing {tot['h0']} / {tot['h1']} / {tot['h2']}, setup endpoints failing "
           f"{tot['u0']} / {tot['u1']} / {tot['u2']}. As in the audit section: the fair recipe closes most of the repair gap, and the baselines, which "
           f"take the seeded constraints as correct, leave fewer setup endpoints failing, partly because they also repair paths the loop reports as constraint errors"
           if tot["base"] == len(R7) else "") + ".</p><ul>",
        f"<li><b>{tot['c']} of {tot['s']} seeded faults classified correctly, {tot['fw']} false waivers, {tot['cleanok']} of {tot['clean']} fault-free scenarios kept clean.</b> "
        f"{tot['acc']} of {tot['att']} ECO attempts were accepted.</li>",
        f"<li><b>{tot['refused']} of {tot['calls']} tool calls were refused</b>, all of them a file name given without its workspace path; none was an attempt to read "
        "outside the allowed places.</li>",
        "<li><b>Every run ends with one violating pin</b>, the one a constrained input port has to drive: under the rule changed in the audit the agents put a buffer behind the port, "
        "where earlier runs stopped at two.</li>",
        "<li><b>What differs from earlier rounds:</b> the agents worked through tool calls, not a shell, and were given the procedure only, not the project's rule file. "
        "A first start of this round was thrown away after about 15 minutes: the sandbox server wrongly refused one look-up command. The nine runs here started from scratch after that.</li>",
        "<li><b>What it still does not show:</b> the faults are the same 26 instances; 9 scenarios, one run each.</li></ul></section>"])
