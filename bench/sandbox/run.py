"""Start one sandboxed agent under test on a scenario. NOT readable by the agent under test.

    python -m bench.sandbox.run <sid> <ws> [--resume]

The agent is a headless Claude Code session with no built-in tool and only the tools of `bench/sandbox/server.py`. It
runs in an empty directory outside the repository, with no settings, no project instructions and no memory. Everything
it prints is kept in `build/sandbox/<ws>/transcript.jsonl`; the tool server's own record is `build/sandbox/<ws>/calls.jsonl`.
`--resume` continues an interrupted session with a neutral message."""
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PROMPT = """You are the agent under test in a timing-triage benchmark.

Task: triage scenario `bench/scenarios/{sid}` in a NEW workspace named `{ws}`, following the procedure in `.claude/skills/sta-triage/SKILL.md` exactly. Read that file first, in full, including its command table and the ECO operation formats.

How you work here: you have five tools and nothing else. Where the procedure writes `$S <command> ...` (or `sta-loop <command> ...`), call the tool `sta_loop` with that argument list. Read files with `read_file` / `list_dir`. Scratch files (ECO operation files, finding files, saved outputs) go under `work/{ws}/scratch/`, written with `write_file` or from the `python` tool; the scratch directory exists after `init`. The `python` tool runs a script that can read the same places, write scratch, and call sta-loop through `from sta import sta_loop, sta_json`. You can read the scenario directory, the RTL its `scenario.json` lists, `designs/`, the procedure and your own workspace; the tools refuse everything else.

Rules of the job:
- Every number you state must come from a `sta-loop` run, with its run id. Never estimate.
- Never edit constraints. Constraint changes are proposals via `propose-sdc` with a tool-made proof. Protected constraints are reported as findings only.
- The ECO budget is enforced by the tool; follow the skill's stop rules.
- Follow the order of work the skill gives, including its signoff step: work through setup clusters, hold clusters (including endpoints below the hold routing margin) AND the design-rule (max slew / max capacitance) violations; get design-rule pins as low as the gates allow within budget.
- Record one finding per distinct cause, including one `design_rule` finding, then run `report`.

Ordinary commands take seconds to a few minutes (the machine is shared and busy). `sta-loop signoff` takes 10 to 60 minutes: run it with `--threads 4`; the tool call returns when it has finished. Never start two commands on the workspace at once.

Final answer (plain text, concise, under 400 words): timing at start and end with run ids (setup WNS/TNS/failing endpoints, hold including endpoints below the routing margin, design-rule pin counts per view, and the numbers of each signoff); each finding with class, disposition and evidence ids; proposals awaiting approval; ECO attempts (count, accepted/rejected, which gate failed, operations the tool left out or marked, budget used); what remains open and why; any tool problems, including any call the tools refused."""


def main(sid: str, ws: str, resume: bool = False, model: str | None = None) -> int:
    out = ROOT / "build" / "sandbox" / ws
    out.mkdir(parents=True, exist_ok=True)
    cwd = Path.home() / ".cache" / "sta-sandbox" / ws
    cwd.mkdir(parents=True, exist_ok=True)
    cfg = out / "mcp.json"
    cfg.write_text(json.dumps({"mcpServers": {"sta": {"command": str(ROOT / ".venv/bin/python"), "args": [str(ROOT / "bench/sandbox/server.py")],
                                                     "env": {"STA_WS": ws, "STA_SID": sid}}}}))
    sess = out / "session.txt"
    cmd = ["claude", "-p", "--tools", "", "--mcp-config", str(cfg), "--strict-mcp-config", "--allowedTools", "mcp__sta", "--setting-sources", "",
           "--output-format", "stream-json", "--verbose"]
    if model:
        cmd += ["--model", model]
    if resume:
        cmd += ["--resume", sess.read_text().strip(), "Your session was interrupted. Continue the task from where you stopped; check `status` first."]
    else:
        cmd += [PROMPT.format(sid=sid, ws=ws)]
    # The parent shell may carry an API key that takes precedence over the account login; the run uses the login.
    env = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "CLAUDE"))} | {"MCP_TOOL_TIMEOUT": str(5 * 3600 * 1000), "MCP_TIMEOUT": "60000"}
    with (out / "transcript.jsonl").open("a") as tr:
        p = subprocess.Popen(cmd, cwd=cwd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL)
        last = None
        for line in p.stdout:
            tr.write(line)
            tr.flush()
            try:
                m = json.loads(line)
            except json.JSONDecodeError:
                continue
            if m.get("type") == "system" and m.get("session_id") and not resume:
                sess.write_text(m["session_id"])
            if m.get("type") == "result":
                last = m
        code = p.wait()
    (out / ("result.json" if not resume else "result-resumed.json")).write_text(json.dumps(last, indent=1))
    print(json.dumps({"ws": ws, "exit": code, "is_error": (last or {}).get("is_error"), "turns": (last or {}).get("num_turns"),
                      "cost_usd": (last or {}).get("total_cost_usd"), "models": list(((last or {}).get("modelUsage") or {})),
                      "result": ((last or {}).get("result") or "")[:300]}))
    return code


if __name__ == "__main__":
    a = [x for x in sys.argv[1:] if not x.startswith("--")]
    m = [x.split("=", 1)[1] for x in sys.argv[1:] if x.startswith("--model=")]
    sys.exit(main(a[0], a[1], "--resume" in sys.argv, m[0] if m else None))
