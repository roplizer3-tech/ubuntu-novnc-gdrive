#!/usr/bin/env python3
"""Fast protocol smoke test for vdesk-agent (development / CI helper).

Connects to a running vdesk-agent with a minimal RFC6455 client and verifies:
  /healthz JSON, WELCOME, HELLO -> CONFIG (avcC), KEYFRAME_REQ -> VIDEO IDR,
  PING -> PONG echo, INPUT frames accepted without killing the agent, and
  cross-origin WebSocket requests rejected (403).

Usage: python3 vdesk/tools/ws_smoke.py [--host 127.0.0.1] [--port 6090]
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import socket
import struct
import sys
import urllib.request

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class SmokeError(RuntimeError):
    pass


class WsClient:
    def __init__(self, host: str, port: int, *, origin: str | None = None, timeout: float = 8.0):
        self.sock = socket.create_connection((host, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.buf = b""
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        if origin is None:
            origin = f"http://{host}:{port}"
        req = (
            f"GET /ws HTTP/1.1\r\n"
            f"Host: {host}:{port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Origin: {origin}\r\n"
            f"Sec-WebSocket-Version: 13\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"\r\n"
        ).encode("ascii")
        self.sock.sendall(req)
        head = self._read_until(b"\r\n\r\n")
        lines = head.decode("latin1").split("\r\n")
        status = int(lines[0].split(" ")[1])
        self.status = status
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        if status == 101:
            expect = base64.b64encode(hashlib.sha1((key + GUID).encode("ascii")).digest()).decode("ascii")
            if headers.get("sec-websocket-accept") != expect:
                raise SmokeError("bad Sec-WebSocket-Accept")
        else:
            self.sock.close()

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise SmokeError("connection closed during handshake")
            self.buf += chunk
            if len(self.buf) > 65536:
                raise SmokeError("handshake too large")
        head, self.buf = self.buf.split(marker, 1)
        return head

    def _recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise SmokeError("connection closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def send_frame(self, opcode: int, payload: bytes) -> None:
        mask = os.urandom(4)
        hdr = bytearray([0x80 | opcode])
        n = len(payload)
        if n < 126:
            hdr.append(0x80 | n)
        elif n <= 0xFFFF:
            hdr.append(0x80 | 126)
            hdr += struct.pack(">H", n)
        else:
            hdr.append(0x80 | 127)
            hdr += struct.pack(">Q", n)
        hdr += mask
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(hdr) + masked)

    def recv_frame(self) -> tuple[int, bytes]:
        while True:
            b0, b1 = self._recv_exact(2)
            opcode = b0 & 0x0F
            masked = bool(b1 & 0x80)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else None
            payload = self._recv_exact(n)
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x9:  # ping
                self.send_frame(0xA, payload)
                continue
            return opcode, payload

    def send_vds(self, msg_type: int, flags: int = 0, seq: int = 0, payload: bytes = b"") -> None:
        self.send_frame(0x2, struct.pack(">BBHII", msg_type, flags, 0, len(payload), seq) + payload)

    def recv_vds(self) -> tuple[int, int, int, bytes]:
        while True:
            opcode, payload = self.recv_frame()
            if opcode == 0x8:
                raise SmokeError("server closed websocket")
            if opcode != 0x2:
                continue
            if len(payload) < 12:
                raise SmokeError("short vds frame")
            mtype, flags, _rsv, length, seq = struct.unpack(">BBHII", payload[:12])
            if len(payload) != 12 + length:
                raise SmokeError("vds length mismatch")
            return mtype, flags, seq, payload[12:]

    def close(self) -> None:
        try:
            self.send_frame(0x8, struct.pack(">H", 1000))
        except OSError:
            pass
        self.sock.close()


def http_get_json(host: str, port: int, path: str) -> dict:
    with urllib.request.urlopen(f"http://{host}:{port}{path}", timeout=5) as resp:
        return json.loads(resp.read().decode("utf-8"))


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=6090)
    args = ap.parse_args()

    health = http_get_json(args.host, args.port, "/healthz")
    if not health.get("ok"):
        raise SmokeError(f"health not ok: {health}")

    ws = WsClient(args.host, args.port)
    if ws.status != 101:
        raise SmokeError(f"websocket upgrade returned {ws.status}")

    mtype, _flags, _seq, body = ws.recv_vds()
    if mtype != 0x01:
        raise SmokeError(f"expected WELCOME, got type {mtype}")
    welcome = json.loads(body.decode("utf-8"))
    if welcome.get("proto") not in (1, 2, 3) or welcome.get("server") != "vdesk":
        raise SmokeError(f"bad WELCOME: {welcome}")

    ws.send_vds(0x10, payload=json.dumps({"proto": 2, "name": "ws-smoke"}).encode("utf-8"))

    config = None
    deadline_reads = 50
    for _ in range(deadline_reads):
        mtype, _flags, _seq, body = ws.recv_vds()
        if mtype == 0x02:
            config = body
            break
        if mtype == 0x05:
            raise SmokeError(f"server error: {body!r}")
    if config is None:
        raise SmokeError("no CONFIG received")
    width, height, fps, codec, desc_len = struct.unpack(">HHBBH", config[:8])
    desc = config[8:8 + desc_len]
    if len(desc) != desc_len or desc_len < 15 or desc[0] != 1:
        raise SmokeError(f"bad avcC description: len={desc_len}")
    codec_str = "avc1." + desc[1:4].hex()

    ws.send_vds(0x12)  # KEYFRAME_REQ
    keyframe = None
    for _ in range(200):
        mtype, flags, _seq, body = ws.recv_vds()
        if mtype == 0x03 and (flags & 1):
            keyframe = body
            break
        if mtype == 0x05:
            raise SmokeError(f"server error: {body!r}")
    if keyframe is None:
        raise SmokeError("no VIDEO keyframe received")
    # first AVCC NAL unit
    nal_len = struct.unpack(">I", keyframe[:4])[0]
    first_nal_type = keyframe[4] & 0x1F
    if first_nal_type != 5:
        raise SmokeError(f"first NAL of keyframe is type {first_nal_type}, expected IDR (5)")

    ws.send_vds(0x14, payload=b"12345678")
    pong_ok = False
    for _ in range(200):
        mtype, _flags, _seq, body = ws.recv_vds()
        if mtype == 0x04:
            pong_ok = body == b"12345678"
            break
    if not pong_ok:
        raise SmokeError("PING/PONG echo failed")

    # exercise input injection: move, wheel up, key 'a' press/release
    ws.send_vds(0x11, payload=struct.pack(">BHH", 1, 100, 100))
    ws.send_vds(0x11, payload=bytes([2, 4, 1]) + struct.pack(">HH", 100, 100))
    ws.send_vds(0x11, payload=bytes([2, 4, 0]) + struct.pack(">HH", 100, 100))
    ws.send_vds(0x11, payload=bytes([3, 1, 0, 0]) + struct.pack(">I", ord("a")))
    ws.send_vds(0x11, payload=bytes([3, 0, 0, 0]) + struct.pack(">I", ord("a")))
    ws.send_vds(0x14, payload=b"abcdefgh")
    input_ok = False
    for _ in range(300):
        mtype, _flags, _seq, body = ws.recv_vds()
        if mtype == 0x04 and body == b"abcdefgh":
            input_ok = True
            break
    if not input_ok:
        raise SmokeError("agent did not answer after INPUT frames")
    ws.close()

    bad = WsClient(args.host, args.port, origin="http://evil.example")
    bad_status = bad.status
    bad.close()
    if bad_status == 101:
        raise SmokeError("cross-origin websocket was accepted")

    health2 = http_get_json(args.host, args.port, "/healthz")
    if health2.get("frames", 0) < 1:
        raise SmokeError("agent health shows no encoded frames")

    print(json.dumps({
        "ok": True,
        "width": width,
        "height": height,
        "fps": fps,
        "codec": codec_str,
        "avcc_len": desc_len,
        "keyframe_bytes": len(keyframe),
        "first_nal_type": first_nal_type,
        "pong": pong_ok,
        "input_ping": input_ok,
        "bad_origin_status": bad_status,
        "health_frames": health2.get("frames"),
        "shm": health.get("shm"),
        "damage": health.get("damage"),
        "cursor": health.get("cursor"),
    }))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        sys.exit(1)
