#!/usr/bin/env python3
"""VDS3 protocol smoke test for vdesk-agent (channels, cache, ACK/NACK, resume).

Verifies the v3 16-byte frame header and the C1 features end to end:
  * WELCOME advertises proto 3 + vds3/resume/keyframe-cache capabilities
  * HELLO proto 3 -> SESSION (JSON) + CONFIG, frames on the right channels
  * keyframe cache: a second client gets the cached IDR + GOP immediately
    without waiting for the encoder
  * ACK is accepted and reported in STATS
  * session resume: after an abrupt disconnect the agent replays every frame
    the client missed (contiguous seqs) and marks the session resumed; frames
    are generated with KEYFRAME_REQ so the test needs no visible X changes
    (works inside a full XFCE session where the root window is covered)
  * NACK + PING/PONG keep working after resume

Usage: python3 vdesk/tools/vds3_smoke.py [--host 127.0.0.1] [--port 6090] [--display :1]
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import struct
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ws_smoke import SmokeError, WsClient, http_get_json  # noqa: E402

VDS_SESSION = 0x09
VDS_CONFIG = 0x02
VDS_VIDEO = 0x03
VDS_PONG = 0x04
VDS_STATS = 0x08
VDS_HELLO = 0x10
VDS_PING = 0x14
VDS_ACK = 0x1E
VDS_NACK = 0x1F


def channel_for(mtype: int) -> int:
    if mtype in (VDS_VIDEO, 0x07):
        return 1
    if mtype == 0x11:
        return 2
    if mtype in (0x15, 0x16, 0x17, 0x1B, 0x1C, 0x1D):
        return 3
    return 0


class V3Client:
    """WsClient with the VDS3 16-byte header."""

    def __init__(self, host: str, port: int, timeout: float = 8.0):
        self.ws = WsClient(host, port, timeout=timeout)
        if self.ws.status != 101:
            raise SmokeError(f"websocket upgrade returned {self.ws.status}")
        self.frames: list[tuple[int, int, int, int, bytes]] = []
        self.last_seq = 0
        self.session = ""
        self.welcome = self.recv_legacy()

    def recv_legacy(self):
        mtype, _flags, _seq, body = self.ws.recv_vds()
        if mtype != 0x01:
            raise SmokeError(f"expected WELCOME, got {mtype}")
        return json.loads(body.decode("utf-8"))

    def hello(self, proto: int = 3, resume: dict | None = None):
        payload = {"proto": proto, "name": "vds3-smoke", "caps": ["avc1", "vds3", "ack", "resume"]}
        if resume:
            payload["resume"] = resume
        self.ws.send_vds(VDS_HELLO, payload=json.dumps(payload).encode("utf-8"))

    def send_v3(self, mtype: int, flags: int = 0, seq: int = 0, payload: bytes = b""):
        hdr = struct.pack(
            ">BBBBIII", 3, mtype, flags, channel_for(mtype), seq,
            int(time.time() * 1000) & 0xFFFFFFFF, len(payload),
        )
        self.ws.send_frame(0x2, hdr + payload)

    def recv_v3(self):
        while True:
            opcode, payload = self.ws.recv_frame()
            if opcode == 0x8:
                raise SmokeError("server closed websocket")
            if opcode != 0x2:
                continue
            if len(payload) < 16:
                raise SmokeError("short vds3 frame")
            ver, mtype, flags, ch, seq, _ts, length = struct.unpack(">BBBBIII", payload[:16])
            if ver != 3:
                raise SmokeError(f"bad vds3 version {ver}")
            if len(payload) != 16 + length:
                raise SmokeError(f"vds3 length mismatch ({len(payload)} != {16 + length})")
            body = payload[16:]
            if mtype in (VDS_VIDEO, 0x07) and ch != 1:
                raise SmokeError(f"video/patch on wrong channel {ch}")
            if mtype in (VDS_CONFIG, VDS_SESSION) and ch != 0:
                raise SmokeError(f"control message {mtype} on channel {ch}")
            if mtype in (VDS_VIDEO, 0x07):
                self.last_seq = max(self.last_seq, seq)
            self.frames.append((mtype, flags, ch, seq, body))
            return mtype, flags, ch, seq, body

    def wait(self, types, timeout: float = 6.0):
        end = time.time() + timeout
        while time.time() < end:
            self.ws.sock.settimeout(max(0.05, end - time.time()))
            try:
                m = self.recv_v3()
            except socket.timeout:
                break
            if m[0] in types:
                return m
        raise SmokeError(f"timeout waiting for {types}")

    def drain(self, seconds: float):
        """Read frames for a while (keeps the socket moving)."""
        end = time.time() + seconds
        while time.time() < end:
            self.ws.sock.settimeout(max(0.05, end - time.time()))
            try:
                self.recv_v3()
            except socket.timeout:
                break

    def close_abrupt(self):
        try:
            self.ws.sock.close()
        except OSError:
            pass

    def close(self):
        self.ws.close()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6090)
    ap.add_argument("--display", default=os.environ.get("DISPLAY", ":1"),
                    help="accepted for compatibility; frames are generated with KEYFRAME_REQ")
    args = ap.parse_args()

    # ---- client A: handshake, framing, channels ----
    a = V3Client(args.host, args.port)
    w = a.welcome
    if w.get("proto") != 3 or "vds3" not in (w.get("caps") or []):
        raise SmokeError(f"WELCOME is not VDS3: {w}")
    if "resume" not in w["caps"] or "keyframe-cache" not in w["caps"]:
        raise SmokeError(f"VDS3 caps missing: {w['caps']}")
    session = w["session"]
    a.hello(3)
    mtype, _f, ch, _s, body = a.wait({VDS_SESSION})
    sess = json.loads(body.decode("utf-8"))
    if sess.get("proto") != 3 or sess.get("resumed") is not False or "idr" not in sess or "seq" not in sess:
        raise SmokeError(f"bad SESSION: {sess}")
    if ch != 0:
        raise SmokeError("SESSION on non-control channel")
    mtype, _f, _ch, _s, cfg = a.wait({VDS_CONFIG})
    width, height, fps, codec, dlen = struct.unpack(">HHBBH", cfg[:8])
    if codec != 1 or len(cfg) != 8 + dlen or dlen < 4:
        raise SmokeError("bad CONFIG")
    mtype, flags, ch, idr_seq, idr_body = a.wait({VDS_VIDEO}, timeout=8.0)
    if not (flags & 1) or ch != 1:
        raise SmokeError(f"first video frame is not an IDR on channel 1 (flags={flags} ch={ch})")
    if idr_seq <= 0:
        raise SmokeError("video frame without a stream seq")
    a.drain(0.2)

    # ---- ACK is accepted and shows up in STATS ----
    a.send_v3(VDS_ACK, payload=struct.pack(">I", a.last_seq))
    stats = None
    end = time.time() + 4.0
    while time.time() < end and stats is None:
        mtype, _f, _ch, _s, body = a.wait({VDS_STATS}, timeout=max(0.2, end - time.time()))
        data = json.loads(body.decode("utf-8"))
        if {"ack", "seq", "resumes", "tfps", "crf", "mbps"} <= set(data):
            stats = data
    if stats is None:
        raise SmokeError("STATS missing ack/seq/resumes/tfps/crf/mbps fields")
    if stats["seq"] < idr_seq:
        raise SmokeError(f"STATS seq {stats['seq']} < idr_seq {idr_seq}")

    # ---- PING/PONG over VDS3 ----
    a.send_v3(VDS_PING, payload=b"abcdefgh")
    mtype, _f, ch, _s, body = a.wait({VDS_PONG}, timeout=3.0)
    if body != b"abcdefgh":
        raise SmokeError("VDS3 PING/PONG echo failed")

    # ---- runtime quality control: crf + maxrate + fps target ----
    a.send_v3(0x13, payload=bytes([30, 2, 24]))  # SET_QUALITY crf=30 2Mbps 24fps
    time.sleep(0.35)
    health = http_get_json(args.host, args.port, "/healthz")
    if health.get("fps") != 24 or health.get("crf") != 30:
        raise SmokeError(f"SET_QUALITY not applied: fps={health.get('fps')} crf={health.get('crf')}")
    a.send_v3(0x13, payload=bytes([22, 6, 60]))
    time.sleep(0.2)

    # ---- client B: cached keyframe (no encoder wait, static screen) ----
    b = V3Client(args.host, args.port)
    b.hello(3)
    mtype, _f, _ch, _s, body = b.wait({VDS_SESSION})
    sess_b = json.loads(body.decode("utf-8"))
    if sess_b.get("resumed") is not False:
        raise SmokeError(f"fresh client resumed? {sess_b}")
    if sess_b.get("idr") is not True:
        raise SmokeError(f"keyframe cache not offered: {sess_b}")
    b.wait({VDS_CONFIG})
    mtype, flags, ch, seq, body = b.wait({VDS_VIDEO}, timeout=3.0)
    if not (flags & 1) or seq != idr_seq:
        raise SmokeError(f"cached IDR not replayed (flags={flags} seq={seq} expected {idr_seq})")
    if body != idr_body:
        raise SmokeError("cached IDR payload differs from the original")

    # ---- session resume: miss frames while disconnected ----
    # KEYFRAME_REQ makes the agent encode on demand, so this works on a static
    # screen and inside a full desktop session (no visible damage required).
    last_seen = a.last_seq
    a.close_abrupt()
    time.sleep(0.3)
    for _ in range(3):
        b.send_v3(0x12)  # KEYFRAME_REQ
        time.sleep(0.22)
        b.drain(0.15)
    b.drain(0.4)
    missed_upto = b.last_seq
    if missed_upto <= last_seen:
        raise SmokeError(f"no frames were sent while the client was away (last_seen={last_seen}, b={missed_upto})")

    a2 = V3Client(args.host, args.port)
    a2.hello(3, resume={"session": session, "seq": last_seen})
    mtype, _f, _ch, _s, body = a2.wait({VDS_SESSION})
    sess2 = json.loads(body.decode("utf-8"))
    if sess2.get("resumed") is not True:
        raise SmokeError(f"resume was not accepted: {sess2}")
    a2.wait({VDS_CONFIG})
    replayed = []
    end = time.time() + 1.5
    while time.time() < end and a2.last_seq < missed_upto:
        a2.ws.sock.settimeout(max(0.05, end - time.time()))
        try:
            mtype, flags, ch, seq, body = a2.recv_v3()
        except socket.timeout:
            break
        if mtype in (VDS_VIDEO, 0x07):
            replayed.append(seq)
    if not replayed:
        raise SmokeError("no frames replayed after resume")
    expected = last_seen + 1
    for seq in replayed:
        if seq != expected:
            raise SmokeError(f"replay gap: got {seq}, expected {expected} (replayed={replayed[:8]})")
        expected += 1
    if a2.last_seq < missed_upto:
        raise SmokeError(f"replay stopped at {a2.last_seq}, missed frames up to {missed_upto}")

    # ---- NACK of a lost keyframe is answered with that IDR ----
    a2.send_v3(VDS_NACK, payload=struct.pack(">I", idr_seq))
    got_idr = False
    end = time.time() + 2.5
    while time.time() < end and not got_idr:
        a2.ws.sock.settimeout(max(0.05, end - time.time()))
        try:
            mtype, flags, ch, seq, body = a2.recv_v3()
        except socket.timeout:
            break
        if mtype == VDS_VIDEO and (flags & 1) and seq == idr_seq:
            got_idr = True
    if not got_idr:
        raise SmokeError(f"NACK {idr_seq} did not resend the cached IDR")

    # ---- unknown NACK + PING keeps the connection healthy ----
    a2.send_v3(VDS_NACK, payload=struct.pack(">I", last_seen + 999))
    time.sleep(0.1)
    a2.send_v3(VDS_PING, payload=b"12345678")
    mtype, _f, _ch, _s, body = a2.wait({VDS_PONG}, timeout=3.0)
    if body != b"12345678":
        raise SmokeError("PING/PONG failed after NACK")

    b.close()
    a2.close()
    print(json.dumps({
        "ok": True,
        "vds3": "framing+channels",
        "session": {"proto": sess["proto"], "idr": sess["idr"], "resumed": sess2["resumed"]},
        "keyframe_cache": {"idr_seq": idr_seq, "cached": True},
        "resume": {"last_seen": last_seen, "replayed": len(replayed), "upto": missed_upto},
        "stats": {"ack": stats["ack"], "seq": stats["seq"], "tfps": stats["tfps"], "crf": stats["crf"]},
        "quality": {"crf": health["crf"], "fps": health["fps"]},
    }))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SmokeError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        sys.exit(1)
