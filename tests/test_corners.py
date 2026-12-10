"""The corners of a run are launched side by side. The result must not depend on that."""
import threading

import pytest

from sta_loop import opensta, run as R
from sta_loop.paths import BUILD, ROOT

S03 = ROOT / "bench" / "scenarios" / "s03"


def test_corners_overlap_keep_their_order_and_a_failed_launch_is_retried_alone(monkeypatch):
    monkeypatch.delenv("STA_LOOP_SERIAL", raising=False)
    both = threading.Barrier(2, timeout=10)   # passes only if the two corners are in flight at the same time
    calls = []

    def one(c):
        calls.append(c)
        if calls.count(c) == 1:
            both.wait()
            if c == "ff":
                raise opensta.OpenSTAError("docker: resource temporarily unavailable")
        return c.upper()
    out, extra = R.side_by_side(["ss", "ff"], one, lambda: "v1")
    assert list(out.items()) == [("ss", "SS"), ("ff", "FF")] and extra == "v1"
    assert sorted(calls) == ["ff", "ff", "ss"]

    def broken(c):
        raise opensta.OpenSTAError(f"Error: {c}")
    with pytest.raises(opensta.OpenSTAError, match="Error: ss"):   # a real tool error still surfaces
        R.side_by_side(["ss", "ff"], broken)
    with pytest.raises(KeyError):   # anything else is not retried
        R.side_by_side(["ss", "ff"], lambda c: {}[c])


def test_serial_switch_runs_one_corner_at_a_time(monkeypatch):
    monkeypatch.setenv("STA_LOOP_SERIAL", "1")
    live, peak, order = [], [], []

    def one(c):
        live.append(c)
        peak.append(len(live))
        order.append(c)
        live.remove(c)
        return c
    assert R.side_by_side(["ss", "ff"], one, lambda: order.append("v") or "v") == ({"ss": "ss", "ff": "ff"}, "v")
    assert max(peak) == 1 and order == ["ss", "ff", "v"]


def _files(d):
    return {str(f.relative_to(d)): f.read_bytes() for f in sorted(d.rglob("*")) if f.is_file() and f.name not in ("run.tcl", "report.json")}


@pytest.mark.tools
@pytest.mark.skipif(not S03.exists(), reason="run `sta-loop bench` first")
def test_side_by_side_corners_give_the_same_bytes_as_one_at_a_time(monkeypatch):
    reps = {}
    for mode in ("1", "0"):
        monkeypatch.setenv("STA_LOOP_SERIAL", mode)
        reps[mode] = R.run(S03 / "netlist.v", S03 / "constraints.sdc", spef=S03 / "parasitics.spef", out_root=BUILD / "runs" / f"pytest-serial{mode}",
                           label="corners", top_paths=3, viol_stages=True)
    a, b = (_files(BUILD / "runs" / f"pytest-serial{m}" / reps[m]["run_id"]) for m in ("1", "0"))
    assert sorted(a) == sorted(b) and len(a) == 14 and all(a[k] == b[k] for k in a)   # logs and raw reports of both corners
    strip = lambda r: {c: {k: v for k, v in d.items() if k not in ("commands", "log", "drv")} | {"drv": {k: v for k, v in d["drv"].items() if k != "detail"}}
                       for c, d in r["corners"].items()}
    assert strip(reps["1"]) == strip(reps["0"]) and list(reps["0"]["corners"]) == ["ss", "ff"]
    assert reps["1"]["tool"] == reps["0"]["tool"] and reps["0"]["tool"]["version"]
