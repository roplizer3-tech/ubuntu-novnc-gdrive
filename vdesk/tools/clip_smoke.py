#!/usr/bin/env python3
"""Clipboard + connection protocol smoke test for vdesk-agent (VDS1).

Connects to a running agent and exercises the native X11 clipboard path plus
the v8 connection messages:
  * CLIPBOARD_SET  -> the X11 CLIPBOARD (and PRIMARY) hold the text and advertise
                      UTF8_STRING so real GTK/Qt apps can paste it
  * foreign copy   -> xclip takes the selection; the agent must broadcast
                      VDS_CLIPBOARD (flags=0) to connected clients
  * CLIPBOARD_GET  -> the agent re-reads the selection and answers the requester
                      with VDS_CLIPBOARD (flags=1)
  * CLIP_HISTORY   -> previews of recent copies, CLIP_PICK activates an entry,
                      CLIP_CLEAR empties the list
  * STATS          -> 1 Hz JSON with fps/kbps/encode time/queue
  * FLOW           -> client backpressure message is accepted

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
VDS_STATS = 0x08
VDS_CLIPBOARD = 0x15
VDS_CLIP_HISTORY = 0x1B
VDS_HELLO = 0x10
VDS_CLIPBOARD_SET = 0x16
VDS_CLIPBOARD_GET = 0x17
VDS_FLOW = 0x18
VDS_CLIP_PICK = 0x1C
VDS_CLIP_CLEAR = 0x1D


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
        cli.send_vds(VDS_HELLO, payload=json.dumps({"proto": 2}).encode())
        wait_vds(cli, VDS_CONFIG)
        # v8: history arrives right after CONFIG (may already hold earlier copies)
        hist = json.loads(wait_vds(cli, VDS_CLIP_HISTORY)[1])
        if not isinstance(hist.get("items"), list):
            raise RuntimeError(f"bad history payload: {hist}")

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
        hist = json.loads(wait_vds(cli, VDS_CLIP_HISTORY)[1])
        if not hist["items"] or hist["items"][0]["src"] != 1 or hist["items"][0]["preview"] != text:
            raise RuntimeError(f"history missing browser entry: {hist}")

        # 2) remote app copies -> agent broadcasts to every client
        remote_text = "copied-in-remote-تطبيق"
        xclip_set(args.display, remote_text)
        flags, body = wait_vds(cli, VDS_CLIPBOARD)
        if body.decode("utf-8", "replace") != remote_text or flags != 0:
            raise RuntimeError(f"unexpected broadcast flags={flags} body={body!r}")
        hist = json.loads(wait_vds(cli, VDS_CLIP_HISTORY)[1])
        if hist["items"][0]["src"] != 0 or hist["items"][0]["preview"] != remote_text:
            raise RuntimeError(f"history missing desktop entry: {hist}")

        # 3) explicit copy request -> direct reply (flags=1), even if unchanged
        cli.send_vds(VDS_CLIPBOARD_GET)
        flags, body = wait_vds(cli, VDS_CLIPBOARD)
        if body.decode("utf-8", "replace") != remote_text or flags != 1:
            raise RuntimeError(f"unexpected GET reply flags={flags} body={body!r}")
        wait_vds(cli, VDS_CLIP_HISTORY)  # re-recorded remote entry

        # 4) a second client receives the mirror of a SET from the first one
        cli2 = WsClient(args.host, args.port)
        cli2.send_vds(VDS_HELLO, payload=json.dumps({"proto": 2}).encode())
        wait_vds(cli2, VDS_CONFIG)
        wait_vds(cli2, VDS_CLIP_HISTORY)
        cli.send_vds(VDS_CLIPBOARD_SET, payload=b"mirror-to-second-client")
        flags, body = wait_vds(cli2, VDS_CLIPBOARD)
        if body != b"mirror-to-second-client":
            raise RuntimeError(f"second client did not get the mirrored text: {body!r}")

        # 5) history pick: the earlier browser text must become the desktop
        #    clipboard again and be mirrored to both clients
        hist = json.loads(wait_vds(cli, VDS_CLIP_HISTORY)[1])
        if hist["items"][0]["preview"] != "mirror-to-second-client":
            raise RuntimeError(f"unexpected history head: {hist}")
        idx = next(i for i, it in enumerate(hist["items"]) if it["preview"] == text)
        cli.send_vds(VDS_CLIP_PICK, payload=bytes([idx]))
        flags, body = wait_vds(cli, VDS_CLIPBOARD)
        if body.decode("utf-8", "replace") != text:
            raise RuntimeError(f"CLIP_PICK did not activate the entry: {body!r}")
        if xclip_get(args.display) != text:
            raise RuntimeError("CLIP_PICK did not set the X11 clipboard")
        flags, body = wait_vds(cli2, VDS_CLIPBOARD)
        if body.decode("utf-8", "replace") != text:
            raise RuntimeError(f"CLIP_PICK was not mirrored to client2: {body!r}")

        # 6) stats: 1 Hz JSON with the fields the dashboard needs
        deadline = time.time() + 4.0
        stats = None
        while time.time() < deadline:
            cli.sock.settimeout(max(0.1, deadline - time.time()))
            t, _f, _q, b = cli.recv_vds()
            if t == VDS_STATS:
                stats = json.loads(b)
                break
        if not stats or not {"fps", "kbps", "enc", "q", "clients", "mode"} <= set(stats):
            raise RuntimeError(f"no usable STATS frame: {stats}")

        # 7) flow control is accepted (busy then ok) without breaking the stream
        cli.send_vds(VDS_FLOW, payload=bytes([1]))
        time.sleep(0.2)
        cli.send_vds(VDS_FLOW, payload=bytes([0]))
        time.sleep(0.2)

        # 8) clear history
        cli.send_vds(VDS_CLIP_CLEAR)
        hist = json.loads(wait_vds(cli, VDS_CLIP_HISTORY)[1])
        if hist["items"]:
            raise RuntimeError(f"CLIP_CLEAR left entries: {hist}")
        cli2.close()
    finally:
        cli.close()

    print(json.dumps({"ok": True, "clipboard": "set+targets+broadcast+get+mirror+history+pick+clear",
                      "stats": "ok", "flow": "ok"}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
