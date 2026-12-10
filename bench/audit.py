"""Audit an agent transcript for the blind-test reading rules. NOT readable by the agent under test.

Reads the tool calls the agent made (shell commands, file reads, searches) from its saved
transcript and flags any that touch a path the rules forbid, or that run a forbidden command.
It checks what the agent did, not what it says it did.
"""
import json
import re
from pathlib import Path

FORBIDDEN = [
    (r"bench/(keys|golden|baseline)\b", "answer keys / golden / baseline"),
    (r"bench/(seed|score|audit)\.py", "benchmark generator or scorer"),
    (r"(^|[\s/'\"=])build/", "build directory"),
    (r"(^|[\s/'\"=])src/sta_loop|(^|[\s/'\"=])src/", "tool source"),
    (r"(^|[\s/'\"=])tests/", "tests"),
    (r"CLAUDE\.md|docs/", "project notes"),
    (r"sta-loop\s+(score|bench|approve)\b", "forbidden sta-loop command"),
    (r"\.claude/projects|subagents/agent-", "other agents' transcripts"),
]


def _calls(transcript: Path):
    for ln in Path(transcript).read_text().splitlines():
        try:
            d = json.loads(ln)
        except json.JSONDecodeError:
            continue
        c = d.get("message", {}).get("content")
        if d.get("type") == "assistant" and isinstance(c, list):
            for b in c:
                if b.get("type") == "tool_use":
                    yield b["name"], b.get("input", {})


def audit(transcript: Path, scenario: str, ws: str) -> dict:
    flags, n = [], 0
    scenario = str(scenario).rstrip("/").split("/")[-1]
    other_scn = re.compile(rf"bench/scenarios/(?!{re.escape(scenario)}\b)[a-z]+\d+")
    other_ws = re.compile(rf"work/(?!{re.escape(ws)}\b)[\w.-]+")
    for name, inp in _calls(transcript):
        if name not in ("Bash", "Read", "Grep", "Glob", "Edit", "Write", "NotebookEdit"):
            continue   # the final report and messages are text, not file access
        n += 1
        text = " ".join(str(v) for v in inp.values())
        for pat, why in FORBIDDEN:
            if re.search(pat, text):
                flags.append({"tool": name, "why": why, "call": text[:300]})
        if other_scn.search(text):
            flags.append({"tool": name, "why": "another scenario", "call": text[:300]})
        if other_ws.search(text):
            flags.append({"tool": name, "why": "another workspace", "call": text[:300]})
        if name in ("Edit", "Write", "NotebookEdit") and f"work/{ws}/" not in str(inp.get("file_path", "")):
            flags.append({"tool": name, "why": "wrote outside its workspace", "call": text[:300]})
    return {"transcript": str(transcript), "scenario": scenario, "workspace": ws, "tool_calls": n,
            "violations": len(flags), "flags": flags[:40],
            "note": "checks tool-call arguments only; a file reached indirectly (a script that opens it) would not be seen"}


if __name__ == "__main__":
    import sys
    print(json.dumps(audit(Path(sys.argv[1]), sys.argv[2], sys.argv[3]), indent=1))
