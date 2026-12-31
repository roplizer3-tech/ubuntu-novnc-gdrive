#!/usr/bin/env python3
"""Clipboard protocol smoke test for vdesk-agent (VDS 0x15 / 0x16 / 0x17).

Connects to a running agent and exercises the native X11 clipboard path:
  * CLIPBOARD_SET  -> the X11 CLIPBOARD (and PRIMARY) hold the text and advertise
                      UTF8_STRING so real GTK/Qt apps can paste it
  * foreign copy   -> xclip takes the selection; the agent must broadcast
                      VDS_CLIPBOARD (flags=0) to connected clients
  * CLIPBOARD_GET  -> the agent re-reads the selection and answers the requester
                      with VDS_CLIPBOARD (flags=1)

Usage: python3 vdesk/tools/clip_smoke.py [--host 127.0.0.1] [--port 6090]
                                         [--display :1]
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time

try:
    HERE = os.path.dirname(os.path.abspath(__file__))
except NameError:  # piped through stdin
    HERE = os.getcwd()
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from ws_smoke import WsClient  # noqa: E402

VDS_CONFIG = 0x02
VDS_CLIPBOARD = 0x15
VDS_HELLO = 0x10
VDS_CLIPBOARD_SET = 0x16
VDS_CLIPBOARD_GET = 0x17


def xclip_get(display: str, target: str | None = None, selection: str = "clipboard") -> str:
    cmd = ["xclip", "-selection", selection, "-o"]
    if target:
        cmd += ["-t", target]
    res = subprocess.run(cmd, capture_output=True, timeout=3.0, env=dict(os.environ, DISPLAY=display))
    return res.stdout.decode("utf-8", "replace")


def xclip_set(display: str, text: str, selection: str = "clipboard") -> None:
    subprocess.run(
        ["xclip", "-selection", selection, "-i"],
        input=text.encode("utf-8"),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=3.0,
        env=dict(os.environ, DISPLAY=display),
    )


def wait_vds(cli: WsClient, mtype: int, timeout: float = 8.0) -> tuple[int, bytes]:
    end = time.time() + timeout
    while time.time() < end:
        cli.sock.settimeout(max(0.1, end - time.time()))
        t, flags, _seq, body = cli.recv_vds()
        if t == mtype:
            return flags, body
    raise RuntimeError(f"timeout waiting for VDS type {mtype:#x}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6090)
    ap.add_argument("--display", default=os.environ.get("DISPLAY", ":1"))
    args = ap.parse_args()

    cli = WsClient(args.host, args.port)
    if cli.status != 101:
        raise RuntimeError(f"websocket handshake failed: HTTP {cli.status}")
    try:
        cli.send_vds(VDS_HELLO, payload=json.dumps({"proto": 1}).encode())
        wait_vds(cli, VDS_CONFIG)

        # 1) browser -> remote: agent owns CLIPBOARD + PRIMARY, apps can paste
        text = "clip-smoke-مرحبا-from-browser"
        cli.send_vds(VDS_CLIPBOARD_SET, payload=text.encode("utf-8"))
        got = ""
        for _ in range(20):
            time.sleep(0.1)
            got = xclip_get(args.display)
            if got == text:
                break
        if got != text:
            raise RuntimeError(f"CLIPBOARD_SET not visible through xclip: {got!r}")
        targets = xclip_get(args.display, target="TARGETS").split()
        if "UTF8_STRING" not in targets:
            raise RuntimeError(f"UTF8_STRING not advertised, TARGETS={targets}")
        if xclip_get(args.display, selection="primary") != text:
            raise RuntimeError("PRIMARY was not updated alongside CLIPBOARD")

        # 2) remote app copies -> agent broadcasts to every client
        remote_text = "copied-in-remote-تطبيق"
        xclip_set(args.display, remote_text)
        flags, body = wait_vds(cli, VDS_CLIPBOARD)
        if body.decode("utf-8", "replace") != remote_text or flags != 0:
            raise RuntimeError(f"unexpected broadcast flags={flags} body={body!r}")

        # 3) explicit copy request -> direct reply (flags=1), even if unchanged
        cli.send_vds(VDS_CLIPBOARD_GET)
        flags, body = wait_vds(cli, VDS_CLIPBOARD)
        if body.decode("utf-8", "replace") != remote_text or flags != 1:
            raise RuntimeError(f"unexpected GET reply flags={flags} body={body!r}")

        # 4) a second client receives the mirror of a SET from the first one
        cli2 = WsClient(args.host, args.port)
        cli2.send_vds(VDS_HELLO, payload=json.dumps({"proto": 1}).encode())
        wait_vds(cli2, VDS_CONFIG)
        cli.send_vds(VDS_CLIPBOARD_SET, payload=b"mirror-to-second-client")
        flags, body = wait_vds(cli2, VDS_CLIPBOARD)
        if body != b"mirror-to-second-client":
            raise RuntimeError(f"second client did not get the mirrored text: {body!r}")
        cli2.close()
    finally:
        cli.close()

    print(json.dumps({"ok": True, "clipboard": "set+targets+broadcast+get+mirror"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
