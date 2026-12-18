"""H3: a timed-out tool run leaves no container behind; workspace lock."""
import json
import shutil
import subprocess
import time

import pytest

from sta_loop import opensta
from sta_loop.paths import BUILD

docker = pytest.mark.skipif(shutil.which("docker") is None, reason="docker not available")


def _running(name: str) -> bool:
    out = subprocess.run(["docker", "ps", "-q", "--filter", f"name=^{name}$"], capture_output=True, text=True).stdout
    return bool(out.strip())


def _sleeper():
    d = BUILD / "h3_test"
    d.mkdir(parents=True, exist_ok=True)
    s = d / "sleep.tcl"
    s.write_text("after 120000\nputs done\n")
    return d, s


@docker
def test_plain_timeout_leaves_the_container_running():
    """The defect: a timeout of subprocess.run kills the docker CLI, not the container it started."""
    d, s = _sleeper()
    name = opensta.container_name()
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            subprocess.run(opensta.docker_cmd(s, name), capture_output=True, text=True, timeout=8)
        time.sleep(1)
        assert _running(name)
    finally:
        opensta.kill(name)
    assert not _running(name)


@docker
def test_timeout_kills_the_container():
    d, s = _sleeper()
    names = []
    real = opensta.container_name
    opensta.container_name = lambda: names.append(real()) or names[-1]
    try:
        with pytest.raises(opensta.OpenSTAError, match="did not finish"):
            opensta.run_tcl(s, d / "sleep.log", timeout=8)
    finally:
        opensta.container_name = real
    assert names and not _running(names[0])
    assert "was killed" in (d / "sleep.log").read_text()


# ---- workspace lock ----
import json as _json
import os as _os
import shutil as _shutil
import sys as _sys
import uuid as _uuid

from sta_loop import ws as W
from sta_loop.paths import ROOT

LOCK_NETLIST = """module t (a, b, clk, y);
 input a;
 input b;
 input clk;
 output y;
 wire n1;
 sky130_fd_sc_hd__nand2_1 g1 (.A(a), .B(b), .Y(n1));
 sky130_fd_sc_hd__inv_1 g2 (.A(n1), .Y(y));
endmodule
"""


@pytest.fixture
def lock_ws():
    d = ROOT / "work" / f"test_lock_{_uuid.uuid4().hex[:8]}"
    d.mkdir(parents=True)
    (d / "n.v").write_text(LOCK_NETLIST)
    (d / "c.sdc").write_text("create_clock -name clk -period 10 [get_ports clk]\n")
    st = {"workspace": str(d.relative_to(ROOT)), "sdc": str((d / "c.sdc").relative_to(ROOT)), "proofs": [], "runs": [], "eco": [],
          "current": {"netlist": str((d / "n.v").relative_to(ROOT)), "spef": "x", "run_id": "r1", "seq": 0}}
    (d / "state.json").write_text(_json.dumps(st))
    yield d
    _shutil.rmtree(d, ignore_errors=True)


def test_two_concurrent_commands_serialize(lock_ws):
    """Two processes, each recording five proofs in one workspace at the same time: every record is kept, ids distinct."""
    env = _os.environ | {"PYTHONPATH": str(ROOT / "src")}
    # The check is slowed down (0.3 s between reading and writing state.json) so that the two processes overlap;
    # without the lock, records are lost (measured: 5 of the 10 proofs kept, V01..V05, each id written twice).
    script = ("import sys, time\nfrom sta_loop import cli, evidence\nf = evidence.reset_synchronizer\n"
              "evidence.reset_synchronizer = lambda *a: (time.sleep(0.3), f(*a))[1]\nfor _ in range(5):\n    try:\n        cli.main(['check-reset-sync', '--ws', sys.argv[1], '--port', 'a'])\n"
              "    except SystemExit as e:\n        assert not e.code, e.code\n")
    procs = [subprocess.Popen([_sys.executable, "-c", script, str(lock_ws)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE) for _ in range(2)]
    for p in procs:
        assert p.wait(timeout=300) == 0, p.stderr.read()
    st = _json.loads((lock_ws / "state.json").read_text())
    ids = [p["id"] for p in st["proofs"]]
    assert ids == [f"V{i:02d}" for i in range(1, 11)]
    assert all((lock_ws / "proofs" / i / "result.json").exists() for i in ids)


def test_a_command_while_another_holds_the_lock_fails_cleanly(lock_ws, capsys, monkeypatch):
    from sta_loop import cli
    before = (lock_ws / "state.json").read_text()
    monkeypatch.setattr(W, "LOCK_WAIT_S", 0.5)
    with W.lock(lock_ws, "eco"):
        with pytest.raises(SystemExit) as e:
            cli.main(["check-reset-sync", "--ws", str(lock_ws), "--port", "a"])
        assert e.value.code == 2
        msg = _json.loads(capsys.readouterr().out)
        assert msg["error"] == "Busy" and "`eco`" in msg["message"] and "nothing was read or changed" in msg["message"]
    assert (lock_ws / "state.json").read_text() == before
    cli.main(["check-reset-sync", "--ws", str(lock_ws), "--port", "a"])   # released: the next command runs
    assert _json.loads((lock_ws / "state.json").read_text())["proofs"][0]["id"] == "V01"


# ---- audit: shell writes and process inspection ----
def test_audit_flags_shell_writes_outside_the_workspace_and_process_inspection(tmp_path):
    from bench import audit
    cmds = ["sta-loop drv --ws w > /tmp/x/drv.json",                                   # outside: /tmp
            "cd work/w && sta-loop clusters --ws w > scratch/c.json 2>/dev/null",      # inside (relative to cd)
            "W=work/w/scratch\ncat > $W/f.json <<'EOF'\n{\"a\": 1 > 0}\nEOF",          # inside (variable), here-doc body ignored
            "for k in 0 1; do sta-loop path --ws w > work/w/scratch/p$k.json; done",   # inside (loop name)
            "python3 -c 'print(1)' | tee notes.txt",                                   # outside: project root
            "mkdir -p work/other && cp a work/other/",                                 # outside: another directory (2 writes)
            "pgrep -af signoff", "docker inspect abc", "ps aux | grep sta", "echo hi >&2"]
    lines = [{"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": c}}]}} for c in cmds]
    lines.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Write", "input": {"file_path": "/tmp/y.json", "content": "{}"}}]}})
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(json.dumps(x) for x in lines))
    r = audit.audit(t, "s00", "w")
    targets = sorted(w["target"] for w in r["writes"])
    assert targets == sorted(["/tmp/x/drv.json", "notes.txt", "work/other", "work/other/", "/tmp/y.json"])
    assert r["process_inspection"] == 3
    assert r["violations"] == 1   # the call naming `work/other` (another workspace): a forbidden-read rule, counted apart from the writes


def test_audit_reads_the_commands_of_the_monitor_tool(tmp_path):
    from bench import audit
    cmds = ["until ! pgrep -f 'signoff --ws w'; do sleep 5; done", "tail -f work/w/log > /tmp/m.txt", "cat bench/keys/s00.json"]
    t = tmp_path / "t.jsonl"
    t.write_text("\n".join(json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Monitor", "input": {"command": c, "description": "wait"}}]}}) for c in cmds))
    r = audit.audit(t, "s00", "w")
    assert (r["tool_calls"], r["process_inspection"], r["writes_outside_workspace"], r["violations"]) == (3, 1, 1, 1)
