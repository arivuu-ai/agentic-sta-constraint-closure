"""Live demo on scenario c08: a clean-looking report that hides a 33 ns failure.

Every number shown is read from the JSON of a real `sta-loop` command run in front of you; nothing is stored here.
Run from the repository root:
  .venv/bin/python docs/demo/demo.py            pauses before each step (Enter)
  .venv/bin/python docs/demo/demo.py --auto     no pauses (rehearsal, recording)
  .venv/bin/python docs/demo/demo.py --raw      also prints each command's full JSON
Each run makes a new workspace work/demo-<time>. The last step reads the finished blind run in work/v9-c08.
"""
import argparse
import json
import shlex
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
HERE = "docs/demo"
FINISHED = "work/v9-c08"
BOLD, DIM, RED, GREEN, CYAN, OFF = ("\033[1m", "\033[2m", "\033[31m", "\033[32m", "\033[36m", "\033[0m") if sys.stdout.isatty() else ("",) * 6
ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--auto", action="store_true")
ap.add_argument("--raw", action="store_true")
A = ap.parse_args()
WS = "demo-" + time.strftime("%Y%m%d-%H%M%S")


def step(n, title):
    if not A.auto:
        input(f"\n{DIM}[Enter]{OFF}")
    print(f"\n{BOLD}{CYAN}{n}. {title}{OFF}")


def run(*args, refused=False):
    """Run one sta-loop command. A command that fails when it should not (or the reverse) stops the demo."""
    print(f"{DIM}$ sta-loop {' '.join(shlex.quote(a) for a in args)}{OFF}")
    t = time.time()
    p = subprocess.run([".venv/bin/sta-loop", *args], cwd=ROOT, capture_output=True, text=True)
    if (p.returncode != 0) != refused:
        sys.exit(f"{RED}unexpected exit code {p.returncode}{OFF}\n{p.stdout}\n{p.stderr}")
    if A.raw:
        print(p.stdout)
    d = json.loads(p.stdout)
    d["_s"] = time.time() - t
    return d


def say(k, v, colour=""):
    print(f"   {k:<34}{colour}{v}{OFF if colour else ''}")


def timing(h):
    for c in ("setup", "hold"):
        n = h[c]["failing_endpoints"]
        say(f"{c} endpoints failing", f"{n}   worst slack {h[c]['worst_slack_ns']} ns", RED if n else GREEN)


def took(d, rid=None):
    print(f"   {DIM}{d['_s']:.1f} s{'   run ' + rid if rid else ''}{OFF}")


def gates(e):
    for k, g in e["gates"].items():
        say(k, "pass" if g["pass"] else "FAIL", GREEN if g["pass"] else RED)
    v = e["gates"]["no_new_design_rule_violations"]["violating_pins"]
    say("violating pins before -> after", f"{v[0]} -> {v[1]}")
    say("patch", "ACCEPTED" if e["accepted"] else "REJECTED, design unchanged", GREEN if e["accepted"] else RED)


step(1, "What the timing tool says today")
d = run("init", "--scenario", "bench/scenarios/c08", "--ws", WS)
timing(d["timing"])
took(d, d["timing"]["run_id"])

step(2, "What those failures are")
d = run("clusters", "--ws", WS)
for c in d["clusters"]:
    say(f"{c['id']} {c['check']}", f"{c['launch_clock']} -> {c['capture_clock']}   {c['worst_slack_ns']} ns   {c['endpoints']} endpoint")
x = run("check-crossing", "--ws", WS, "--cluster", "S01")
say("two-flop synchronizer", x["verdict"], GREEN)
d = run("whatif", "--ws", WS, "--add-line", "set_clock_groups -asynchronous -group [get_clocks clk] -group [get_clocks clk_io]")
timing(d["headline"])
took(d, d["run_id"])

step(3, "Two exceptions are in force. Is each one true?")
d = run("sdc", "--ws", WS)
for e in d["entries"]:
    if e["command"] == "set_multicycle_path" and "-setup" in e["text"]:
        say(f"line {e['line']}", e["text"])
good = run("prove-mcp", "--ws", WS, "--launch", "u_stat.pwr_a", "u_stat.pwr_b", "pwr_q", "--capture", "pwr_q", "--cycles", "3")
say("pwr: 3 cycles", good["verdict"], GREEN if good["verdict"] == "PROVEN" else RED)
took(good)
bad = run("prove-mcp", "--ws", WS, "--launch", "u_stat.env_a", "u_stat.env_b", "--capture", "env_q", "--cycles", "3")
say("env: 3 cycles", bad["verdict"], GREEN if bad["verdict"] == "PROVEN" else RED)
took(bad)

step(4, "What the false exception was hiding")
env = [str(e["line"]) for e in d["entries"] if e["command"] == "set_multicycle_path" and "env_a" in e["text"]]
w = run("whatif", "--ws", WS, "--drop-line", *env)
timing(w["headline"])
p = run("path", "--ws", WS, "--whatif", w["run_id"], "--cluster", w["clusters"][0]["id"])["path"]
say("worst path", f"{p['startpoint']} -> {p['endpoint']}")
say("data arrives / is needed at", f"{p['arrival_ns']} ns / {p['required_ns']} ns", RED)
say("cells in series", p["depth"])
took(w, w["run_id"])

step(5, "Could the agent wave it through anyway?")
r = run("propose-sdc", "--ws", WS, "--kind", "multicycle", "--proof", bad["proof_id"], "--reason", "demo", refused=True)
say("tool refuses", r["message"], RED)

step(6, "A real fix, through the gates")
e = run("eco", "--ws", WS, "--ops", f"{HERE}/good_patch.json", "--reason", "buffer three overloaded nets")
gates(e)
took(e, e["post_run_id"])

step(7, "A bad fix, and an illegal one")
e = run("eco", "--ws", WS, "--ops", f"{HERE}/bad_patch.json", "--no-trim", "--reason", "save area: weakest buffers")
gates(e)
took(e, e["post_run_id"])
r = run("eco", "--ws", WS, "--ops", f"{HERE}/function_change.json", "--reason", "change a gate", refused=True)
say("tool refuses", r["message"], RED)

step(8, "What a person receives (the finished blind run on this scenario)")
rep = json.loads((ROOT / FINISHED / "report.json").read_text())
for f in rep["findings"]:
    print(f"   {f['id']}  {BOLD}{f['class']}{OFF} / {f['disposition']}\n       {f['title']}")
so = json.loads((ROOT / FINISHED / "signoff/signoff.json").read_text())
v = so["constraints_in_force"]["drv_violating_pins"]
say("after detailed routing: pins", v["max_slew"] + v["max_capacitance"])
say("route violations", so["route_drc_violations"], RED if so["route_drc_violations"] else GREEN)
t = json.loads(subprocess.run([".venv/bin/sta-loop", "trace", "--ws", "v9-c08"], cwd=ROOT, capture_output=True, text=True, check=True).stdout)
say("full trace page", t["trace"])
print(f"\n{DIM}workspace of this demo: work/{WS}{OFF}")
