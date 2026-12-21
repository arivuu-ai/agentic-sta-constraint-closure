"""Tool server for a sandboxed agent under test (MCP over stdio, no dependency). NOT readable by the agent under test.

The agent's session is started with no built-in tool (no shell, no file tools) and only the five tools below, so what it
can reach is decided here, not by a rule it is asked to follow:
  sta_loop    a `sta-loop` command of its own workspace (not bench / score / approve / trace / synth / run)
  read_file   a file of its scenario, its RTL, `designs/`, the procedure, or its own workspace
  list_dir    the same places
  write_file  a file under `work/<ws>/scratch/` only (the tool's own records in the workspace are read-only to it)
  python      a script in a container that mounts only those places (read-only; scratch writable), without
              network; from inside, `sta.sta_loop(...)` reaches the same checked `sta-loop` entry through a socket
Every call is appended to `build/sandbox/<ws>/calls.jsonl` (outside what the agent can read), refused ones included.
Environment: STA_WS, STA_SID."""
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
WS, SID = os.environ["STA_WS"], os.environ["STA_SID"]
WORK, SCRATCH = ROOT / "work" / WS, ROOT / "work" / WS / "scratch"
SCEN = ROOT / "bench" / "scenarios" / SID
SKILL = ROOT / ".claude" / "skills" / "sta-triage" / "SKILL.md"
READABLE = [SCEN, ROOT / "designs", SKILL, WORK]
LOG = ROOT / "build" / "sandbox" / WS / "calls.jsonl"
SOCK = SCRATCH / ".sta.sock"
COMMANDS = {"init", "status", "clusters", "path", "drv", "sdc", "whatif", "net", "check-reset-sync", "check-crossing", "prove-mcp", "propose-sdc",
            "eco", "variants", "repair-trial", "finding", "signoff", "report"}
IMAGE = os.environ.get("STA_LOOP_ORFS_IMAGE", "openroad/orfs@sha256:be5461e2aef206922b50193c3535e5812fd91677cacd758efebec71072d9e094")   # only for its python3
NO_WS = {"variants"}   # library lookups: no workspace
CAP = 40000   # characters returned to the model per call; the rest is saved to scratch
_lock, _n, _ready = threading.Lock(), [0], threading.Event()


class Refused(Exception):
    pass


def log(tool: str, args, refused: str | None = None, via: str = "tool", seconds: float | None = None, code=None):
    with _lock:
        LOG.parent.mkdir(parents=True, exist_ok=True)
        with LOG.open("a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "via": via, "tool": tool, "args": args, "refused": refused,
                                "seconds": seconds, "exit": code}) + "\n")


def inside(p: Path, roots) -> bool:
    p = p.resolve()
    return any(p == r.resolve() or r.resolve() in p.parents for r in roots)


def readable(path: str) -> Path:
    p = (ROOT / path) if not os.path.isabs(path) else Path(path)
    if not inside(p, READABLE):
        raise Refused(f"{path}: outside what this run may read (the scenario bench/scenarios/{SID}, designs/, the procedure "
                      f".claude/skills/sta-triage/SKILL.md, the workspace work/{WS})")
    return p.resolve()


def check_sta(args: list[str]):
    if not args or args[0] not in COMMANDS:
        raise Refused(f"sta-loop {args[:1]}: not a command of this run; allowed: {sorted(COMMANDS)}")
    flat = []
    for a in args:
        flat += a.split("=", 1) if a.startswith("--") and "=" in a else [a]
    ws = [flat[i + 1] for i, a in enumerate(flat[:-1]) if a == "--ws"]
    if args[0] in NO_WS:
        if ws:
            raise Refused(f"`{args[0]}` takes no --ws")
    elif ws != [WS]:
        raise Refused(f"give --ws {WS} exactly once (got {ws})")
    for i, a in enumerate(flat[:-1]):
        if a == "--scenario" and (ROOT / flat[i + 1]).resolve() != SCEN.resolve():
            raise Refused(f"--scenario must be bench/scenarios/{SID}")
        if a in ("--ops", "--json") and not inside(ROOT / flat[i + 1], [WORK]):
            raise Refused(f"{a} {flat[i + 1]}: the file must be in the workspace (write it with write_file or the python tool)")


def run_sta(args: list[str], via: str) -> tuple[int, str]:
    try:
        check_sta(args)
    except Refused as e:
        log("sta_loop", args, str(e), via)
        return 2, f"REFUSED: {e}"
    t = time.time()
    p = subprocess.run([str(ROOT / ".venv/bin/sta-loop"), *args], cwd=ROOT, capture_output=True, text=True, timeout=4 * 3600, stdin=subprocess.DEVNULL)
    if args[0] == "init":
        SCRATCH.mkdir(parents=True, exist_ok=True)
    log("sta_loop", args, None, via, round(time.time() - t, 1), p.returncode)
    return p.returncode, p.stdout + (("\n[stderr]\n" + p.stderr[-4000:]) if p.stderr.strip() else "")


def capped(text: str, save_as: str | None = None) -> str:
    if save_as or len(text) > CAP:
        SCRATCH.mkdir(parents=True, exist_ok=True)
        with _lock:
            _n[0] += 1
            name = save_as or f"out/{_n[0]:04d}.txt"
        f = scratch_file(name)
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
        if len(text) > CAP or save_as:
            head = text[:CAP if not save_as else 3000]
            return f"{head}\n[{len(text)} characters in all; full output saved to work/{WS}/scratch/{name}]" if len(text) > len(head) else f"{text}\n[saved to work/{WS}/scratch/{name}]"
    return text


def scratch_file(name: str) -> Path:
    p = (SCRATCH / name) if not name.startswith("work/") else ROOT / name
    if not inside(p, [SCRATCH]) or p.resolve() == SOCK:
        raise Refused(f"{name}: files can be written only under work/{WS}/scratch/")
    return p


def t_sta_loop(a):
    code, out = run_sta([str(x) for x in a["args"]], "tool")
    return f"[exit {code}]\n" + capped(out, a.get("save_as"))


def t_read_file(a):
    p = readable(a["path"])
    lines = p.read_text(errors="replace").splitlines()
    off, lim = int(a.get("offset", 0)), int(a.get("limit", 2000))
    text = "\n".join(lines[off:off + lim])
    more = f"\n[lines {off}..{min(off + lim, len(lines))} of {len(lines)}]" if (off or off + lim < len(lines)) else ""
    return (text[:CAP] + f"\n[cut at {CAP} characters; read on with offset/limit, or use the python tool]" if len(text) > CAP else text) + more


def t_list_dir(a):
    p = readable(a["path"])
    return "\n".join(sorted(f"{x.name}/" if x.is_dir() else f"{x.name}  {x.stat().st_size}" for x in p.iterdir() if x.name != SOCK.name)) or "(empty)"


def t_write_file(a):
    p = scratch_file(a["name"])
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(a["content"])
    return f"wrote work/{WS}/scratch/{p.relative_to(SCRATCH)} ({len(a['content'])} characters)"


def t_python(a):
    SCRATCH.mkdir(parents=True, exist_ok=True)
    with _lock:
        _n[0] += 1
        script = SCRATCH / "py" / f"{_n[0]:04d}.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(a["code"])
    _ready.wait(10)
    name = f"sta-sbx-{WS}-{os.getpid()}-{script.stem}"
    cmd = ["docker", "run", "--rm", "--name", name, "--network", "none", "--user", f"{os.getuid()}:{os.getgid()}", "--read-only", "--tmpfs", "/tmp",
           "--memory", "8g", "--cpus", "4"]
    for r in (SCEN, ROOT / "designs", SKILL, WORK):
        if r.exists():
            cmd += ["-v", f"{r}:{r}:ro"]
    cmd += ["-v", f"{SCRATCH}:{SCRATCH}", "-v", f"{Path(__file__).parent / 'agent_lib'}:/opt/sta:ro", "-e", "PYTHONPATH=/opt/sta", "-e", f"STA_SOCK={SOCK}",
            "-e", f"WS={WS}", "-e", f"HOME={SCRATCH}", "-e", "PYTHONDONTWRITEBYTECODE=1", "-w", str(ROOT), "--entrypoint", "python3", IMAGE, str(script)]
    t = time.time()
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=min(int(a.get("timeout_s", 600)), 4 * 3600), stdin=subprocess.DEVNULL)
        out, code = p.stdout + (("\n[stderr]\n" + p.stderr[-6000:]) if p.stderr.strip() else ""), p.returncode
    except subprocess.TimeoutExpired:
        subprocess.run(["docker", "kill", name], capture_output=True)
        out, code = "timed out", 124
    log("python", {"script": str(script.relative_to(ROOT))}, None, "tool", round(time.time() - t, 1), code)
    return f"[exit {code}]\n" + capped(out, a.get("save_as"))


S = lambda **p: {"type": "object", "properties": p, "required": [k for k, v in p.items() if not v.pop("optional", False)]}
TOOLS = {
    "sta_loop": (t_sta_loop, f"Run one `sta-loop` command of workspace {WS}. `args` is the argument list after `sta-loop`, e.g. "
                 f'["clusters", "--ws", "{WS}"]. Where the procedure writes `$S <command> ...`, call this. File arguments (--ops, --json) are paths '
                 f"under work/{WS}/scratch/. Runs in the foreground until the command ends (a signoff takes 10 to 60 minutes). Long output is cut "
                 "and saved to a scratch file; `save_as` saves it under that name and returns only the start.",
                 S(args={"type": "array", "items": {"type": "string"}}, save_as={"type": "string", "optional": True})),
    "read_file": (t_read_file, f"Read a text file: the scenario bench/scenarios/{SID}/, designs/, .claude/skills/sta-triage/SKILL.md, or the workspace "
                  f"work/{WS}/. Path relative to the repository root. `offset` and `limit` are in lines.",
                  S(path={"type": "string"}, offset={"type": "integer", "optional": True}, limit={"type": "integer", "optional": True})),
    "list_dir": (t_list_dir, "List a directory of the same places as read_file.", S(path={"type": "string"})),
    "write_file": (t_write_file, f"Write a text file under work/{WS}/scratch/ (`name` is relative to it). Nothing else can be written.",
                   S(name={"type": "string"}, content={"type": "string"})),
    "python": (t_python, f"Run a Python 3 script (standard library only) in a container that sees only the places read_file can read, read-only, and "
               f"work/{WS}/scratch/ writable; no network; working directory is the repository root, so the same relative paths work. Use it to parse "
               f"saved outputs, netlists and reports and to build ECO operation files. Inside: `from sta import sta_loop, sta_json`; "
               f'`code, out = sta_loop("drv", "--ws", "{WS}")` runs a sta-loop command, `sta_json(...)` returns its parsed JSON. '
               "`timeout_s` defaults to 600.",
               S(code={"type": "string"}, timeout_s={"type": "integer", "optional": True}, save_as={"type": "string", "optional": True})),
}


def serve_socket():
    while not SCRATCH.exists():
        time.sleep(0.2)
    SOCK.unlink(missing_ok=True)
    s = socket.socket(socket.AF_UNIX)
    s.bind(str(SOCK))
    s.listen(8)
    _ready.set()

    def one(c):
        try:
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = c.recv(1 << 16)
                if not chunk:
                    break
                buf += chunk
            code, out = run_sta([str(x) for x in json.loads(buf)["args"]], "python")
            c.sendall(json.dumps({"code": code, "out": out}).encode())
        except Exception as e:   # noqa: BLE001  a broken request must not stop the server
            try:
                c.sendall(json.dumps({"code": 2, "out": f"error: {e}"}).encode())
            except OSError:
                pass
        finally:
            c.close()
    while True:
        c, _ = s.accept()
        threading.Thread(target=one, args=(c,), daemon=True).start()


def main():
    threading.Thread(target=serve_socket, daemon=True).start()
    for line in sys.stdin:
        try:
            m = json.loads(line)
        except json.JSONDecodeError:
            continue
        if "id" not in m:
            continue
        meth, res, err = m.get("method"), None, None
        if meth == "initialize":
            res = {"protocolVersion": m["params"].get("protocolVersion", "2024-11-05"), "capabilities": {"tools": {}},
                   "serverInfo": {"name": "sta", "version": "1"}}
        elif meth == "ping":
            res = {}
        elif meth == "tools/list":
            res = {"tools": [{"name": n, "description": d, "inputSchema": s} for n, (_, d, s) in TOOLS.items()]}
        elif meth == "tools/call":
            name, a = m["params"]["name"], m["params"].get("arguments") or {}
            try:
                if name not in TOOLS:
                    raise Refused(f"no tool {name}")
                res = {"content": [{"type": "text", "text": TOOLS[name][0](a)}]}
                if name not in ("sta_loop", "python"):
                    log(name, {k: (v if k != "content" else f"<{len(v)} characters>") for k, v in a.items()})
            except Refused as e:
                log(name, {k: v for k, v in a.items() if k not in ("content", "code")}, str(e))
                res = {"content": [{"type": "text", "text": f"REFUSED: {e}"}], "isError": True}
            except Exception as e:   # noqa: BLE001
                res = {"content": [{"type": "text", "text": f"error: {type(e).__name__}: {e}"}], "isError": True}
        else:
            err = {"code": -32601, "message": f"unknown method {meth}"}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": m["id"]} | ({"result": res} if err is None else {"error": err})) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
