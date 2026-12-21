"""Inside the python tool: run a sta-loop command of your own workspace.

    from sta import sta_loop, sta_json
    code, out = sta_loop("clusters", "--ws", WS)      # exit code and printed output (text)
    data = sta_json("drv", "--ws", WS)                # the output parsed as JSON (raises if the command failed)
"""
import json
import os
import socket


def sta_loop(*args):
    s = socket.socket(socket.AF_UNIX)
    s.connect(os.environ["STA_SOCK"])
    s.sendall((json.dumps({"args": [str(a) for a in args]}) + "\n").encode())
    buf = b""
    while chunk := s.recv(1 << 16):
        buf += chunk
    r = json.loads(buf)
    return r["code"], r["out"]


def sta_json(*args):
    code, out = sta_loop(*args)
    if code:
        raise RuntimeError(out[-3000:])
    return json.loads(out)
