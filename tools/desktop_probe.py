#!/usr/bin/env python3
"""End-to-end vdesk web desktop probe.

Checks the public Nginx entrypoint the same way a browser does:
  / -> /desk/ -> login gate -> wrong-password rejections -> cookie login
  -> authenticated vdesk HTML + JS/CSS assets -> authenticated /desk/ws upgrade
  -> VDS1 handshake (WELCOME, HELLO/CONFIG with avcC, KEYFRAME_REQ -> VIDEO IDR,
     PING -> PONG) -> unauthenticated and cross-origin WebSocket rejection.

Usage:
  /usr/bin/python3 /system-init/scripts/desktop-probe.py --base-url http://127.0.0.1:6080/
  /usr/bin/python3 /system-init/scripts/desktop-probe.py --base-url http://127.0.0.1:6080/ --password secret
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import socket
import struct
import sys
import urllib.parse
from http.client import HTTPConnection

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"


class ProbeError(RuntimeError):
    pass


def http_request(base_url: str, method: str, path: str, *, body: bytes | None = None,
                 headers: dict[str, str] | None = None, timeout: float = 10.0):
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme != "http":
        raise ProbeError("probe supports http:// base URLs only")
    port = parts.port or 80
    conn = HTTPConnection(parts.hostname, port, timeout=timeout)
    req_headers = {"User-Agent": "vdesk-probe/1.0", "Connection": "close"}
    if headers:
        req_headers.update(headers)
    try:
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read(262144)
        resp_headers: dict[str, str] = {}
        set_cookies: list[str] = []
        for key, value in resp.getheaders():
            lk = key.lower()
            if lk == "set-cookie":
                set_cookies.append(value)
            else:
                resp_headers[lk] = value
        return resp.status, resp_headers, set_cookies, data
    finally:
        conn.close()


class WsClient:
    """Minimal RFC6455 client for the VDS1 probe."""

    def __init__(self, base_url: str, path: str, cookie: str | None = None,
                 origin: str | None = None, timeout: float = 8.0):
        parts = urllib.parse.urlsplit(base_url)
        if parts.scheme != "http":
            raise ProbeError("probe supports http:// base URLs only")
        port = parts.port or 80
        if origin is None:
            origin = f"{parts.scheme}://{parts.netloc}"
        self.key = base64.b64encode(os.urandom(16)).decode("ascii")
        lines = [
            f"GET {path} HTTP/1.1",
            f"Host: {parts.netloc}",
            "Upgrade: websocket",
            "Connection: Upgrade",
            f"Origin: {origin}",
            "Sec-WebSocket-Version: 13",
            f"Sec-WebSocket-Key: {self.key}",
        ]
        if cookie:
            lines.append(f"Cookie: {cookie}")
        self.sock = socket.create_connection((parts.hostname, port), timeout=timeout)
        self.sock.settimeout(timeout)
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("ascii"))
        self.buf = b""
        head = self._read_until(b"\r\n\r\n")
        head_lines = head.decode("latin1").split("\r\n")
        status_line = head_lines[0]
        match = re.match(r"HTTP/\d\.\d\s+(\d{3})", status_line)
        if not match:
            raise ProbeError(f"invalid HTTP response to WebSocket upgrade: {status_line!r}")
        self.status = int(match.group(1))
        self.headers: dict[str, str] = {}
        for line in head_lines[1:]:
            if ":" in line:
                k, v = line.split(":", 1)
                self.headers[k.strip().lower()] = v.strip()
        if self.status == 101:
            expect = base64.b64encode(hashlib.sha1((self.key + GUID).encode("ascii")).digest()).decode("ascii")
            if self.headers.get("sec-websocket-accept") != expect:
                raise ProbeError("WebSocket 101 with wrong Sec-WebSocket-Accept")
        else:
            self.sock.close()

    def _read_until(self, marker: bytes) -> bytes:
        while marker not in self.buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ProbeError("connection closed during WebSocket handshake")
            self.buf += chunk
            if len(self.buf) > 65536:
                raise ProbeError("WebSocket handshake response too large")
        head, self.buf = self.buf.split(marker, 1)
        return head

    def _recv_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ProbeError("WebSocket connection closed")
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
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._recv_exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._recv_exact(8))[0]
            if b1 & 0x80:
                mask = self._recv_exact(4)
            else:
                mask = None
            payload = self._recv_exact(n)
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x9:
                self.send_frame(0xA, payload)
                continue
            return opcode, payload

    def send_vds(self, msg_type: int, flags: int = 0, seq: int = 0, payload: bytes = b"") -> None:
        self.send_frame(0x2, struct.pack(">BBHII", msg_type, flags, 0, len(payload), seq) + payload)

    def recv_vds(self) -> tuple[int, int, int, bytes]:
        while True:
            opcode, payload = self.recv_frame()
            if opcode == 0x8:
                raise ProbeError("server closed the WebSocket during the probe")
            if opcode != 0x2:
                continue
            if len(payload) < 12:
                raise ProbeError("short VDS frame")
            mtype, flags, _rsv, length, seq = struct.unpack(">BBHII", payload[:12])
            if len(payload) != 12 + length:
                raise ProbeError("VDS frame length mismatch")
            return mtype, flags, seq, payload[12:]

    def close(self) -> None:
        try:
            self.send_frame(0x8, struct.pack(">H", 1000))
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def first_avcc_nal_type(payload: bytes) -> int:
    if len(payload) < 5:
        return -1
    length = struct.unpack(">I", payload[:4])[0]
    if length == 0 or 4 + length > len(payload):
        return -1
    return payload[4] & 0x1F


def run_probe(base_url: str, password: str, bad_attempts: int) -> dict:
    base_url = base_url.rstrip("/") + "/"

    status, headers, _cookies, _body = http_request(base_url, "GET", "/")
    if status != 302 or headers.get("location") != "/desk/":
        raise ProbeError(f"root redirect wrong: status={status} location={headers.get('location')}")

    status, headers, _cookies, _body = http_request(base_url, "GET", "/desk/")
    if status != 302 or not str(headers.get("location", "")).startswith("/login?next="):
        raise ProbeError(f"unauthenticated desktop should redirect to /login: status={status} location={headers.get('location')}")

    for legacy in ("/_novnc/v17/vnc.html", "/_kasm/", "/vnc.html", "/websockify"):
        status, headers, _cookies, _body = http_request(base_url, "GET", legacy)
        if status != 302 or headers.get("location") != "/desk/":
            raise ProbeError(f"legacy path {legacy} redirect wrong: status={status} location={headers.get('location')}")

    status, _headers, _cookies, body = http_request(base_url, "GET", "/login")
    if status != 200 or b"Kali Linux Cloud Desktop" not in body or b'name="password"' not in body:
        raise ProbeError(f"login page failed: status={status}")

    for index in range(bad_attempts):
        wrong = f"wrong-{index}-{os.urandom(4).hex()}"
        form = urllib.parse.urlencode({"password": wrong, "next": "/desk/"}).encode("ascii")
        status, _headers, _cookies, _body = http_request(
            base_url, "POST", "/login", body=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if status != 401:
            raise ProbeError(f"wrong password attempt {index + 1} returned HTTP {status}, expected 401")

    form = urllib.parse.urlencode({"password": password, "next": "/desk/"}).encode("utf-8")
    status, headers, set_cookies, _body = http_request(
        base_url, "POST", "/login", body=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    if status != 302 or headers.get("location") != "/desk/":
        raise ProbeError(f"login failed: status={status} location={headers.get('location')}")
    session_cookie = None
    for cookie in set_cookies:
        pair = cookie.split(";", 1)[0]
        if pair.startswith("desktop_session="):
            session_cookie = pair
            break
    if not session_cookie:
        raise ProbeError("login did not set desktop_session cookie")
    cookie_header = {"Cookie": session_cookie}

    status, headers, _cookies, body = http_request(base_url, "GET", "/desk/", headers=cookie_header)
    if status != 200 or b"vdesk" not in body:
        raise ProbeError(f"authenticated desktop HTML failed: status={status}")
    if b"app.js" not in body or b"style.css" not in body:
        raise ProbeError("desktop HTML does not reference app.js/style.css")
    if "text/html" not in headers.get("content-type", ""):
        raise ProbeError(f"desktop HTML content-type wrong: {headers.get('content-type')}")

    status, _headers, _cookies, asset_body = http_request(base_url, "GET", "/desk/app.js", headers=cookie_header)
    if status != 200 or len(asset_body) < 1000 or b"VideoDecoder" not in asset_body:
        raise ProbeError(f"vdesk app.js failed: status={status} size={len(asset_body)}")
    status, _headers, _cookies, css_body = http_request(base_url, "GET", "/desk/style.css", headers=cookie_header)
    if status != 200 or len(css_body) < 200:
        raise ProbeError(f"vdesk style.css failed: status={status} size={len(css_body)}")

    ws = WsClient(base_url, "/desk/ws", cookie=session_cookie)
    if ws.status != 101:
        raise ProbeError(f"authenticated /desk/ws upgrade returned {ws.status}, expected 101")

    mtype, _flags, _seq, welcome_body = ws.recv_vds()
    if mtype != 0x01:
        raise ProbeError(f"expected WELCOME frame, got type {mtype}")
    welcome = json.loads(welcome_body.decode("utf-8"))
    if welcome.get("proto") != 1 or welcome.get("server") != "vdesk":
        raise ProbeError(f"unexpected WELCOME payload: {welcome}")

    ws.send_vds(0x10, payload=json.dumps({"proto": 1, "name": "desktop-probe"}).encode("utf-8"))

    config = None
    for _ in range(100):
        mtype, _flags, _seq, body = ws.recv_vds()
        if mtype == 0x02:
            config = body
            break
        if mtype == 0x05:
            raise ProbeError(f"server returned ERROR before CONFIG: {body!r}")
    if config is None or len(config) < 8:
        raise ProbeError("no CONFIG frame received after HELLO")
    width, height, fps, codec_flag, desc_len = struct.unpack(">HHBBH", config[:8])
    desc = config[8:8 + desc_len]
    if len(desc) != desc_len or desc_len < 15 or desc[0] != 1:
        raise ProbeError(f"invalid avcC description: len={len(desc)}")
    if codec_flag != 1:
        raise ProbeError(f"unexpected codec id {codec_flag}")
    if desc[1] not in (0x42, 0x4D, 0x64):
        raise ProbeError(f"unexpected H.264 profile idc {desc[1]:#x}")
    if width < 64 or height < 64:
        raise ProbeError(f"implausible desktop size {width}x{height}")
    codec_str = "avc1." + desc[1:4].hex()

    ws.send_vds(0x12)  # KEYFRAME_REQ
    keyframe = None
    for _ in range(200):
        mtype, flags, _seq, body = ws.recv_vds()
        if mtype == 0x03 and (flags & 0x01):
            keyframe = body
            break
        if mtype == 0x05:
            raise ProbeError(f"server returned ERROR while waiting for video: {body!r}")
    if keyframe is None:
        raise ProbeError("no VIDEO keyframe received after KEYFRAME_REQ")
    nal_type = first_avcc_nal_type(keyframe)
    if nal_type != 5:
        raise ProbeError(f"first NAL unit of keyframe is type {nal_type}, expected IDR (5)")

    ws.send_vds(0x14, payload=b"VDSPING1")
    pong_ok = False
    for _ in range(200):
        mtype, _flags, _seq, body = ws.recv_vds()
        if mtype == 0x04:
            pong_ok = body == b"VDSPING1"
            break
    if not pong_ok:
        raise ProbeError("PING/PONG check failed")
    ws.close()

    unauth_ws = WsClient(base_url, "/desk/ws", cookie=None).status
    if unauth_ws == 101:
        raise ProbeError("unauthenticated /desk/ws upgrade was accepted")

    evil_ws = WsClient(base_url, "/desk/ws", cookie=session_cookie, origin="http://evil.example").status
    if evil_ws == 101:
        raise ProbeError("cross-origin /desk/ws upgrade was accepted")

    return {
        "ok": True,
        "root_redirect": "/desk/",
        "legacy_redirect": "/desk/",
        "bad_attempts_rejected": bad_attempts,
        "desktop_http": 200,
        "asset": "/desk/app.js",
        "asset_bytes": len(asset_body),
        "ws_upgrade": ws.status,
        "ws_welcome": True,
        "ws_config": True,
        "ws_video_keyframe": True,
        "ws_pong": pong_ok,
        "width": width,
        "height": height,
        "fps": fps,
        "codec": codec_str,
        "avcc_bytes": desc_len,
        "keyframe_bytes": len(keyframe),
        "first_nal_type": nal_type,
        "unauth_ws_blocked": True,
        "cross_origin_ws_blocked": True,
        "unauth_ws_status": unauth_ws,
        "cross_origin_ws_status": evil_ws,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:6080/")
    parser.add_argument("--password")
    parser.add_argument("--auth-json", default="/run/secrets/auth.json")
    parser.add_argument("--bad-attempts", type=int, default=3)
    args = parser.parse_args()

    password = args.password
    if not password:
        try:
            with open(args.auth_json, "r", encoding="utf-8") as fh:
                password = json.load(fh)["password"]
        except Exception as exc:  # noqa: BLE001
            print(json.dumps({"ok": False, "error": f"cannot read password: {exc}"}))
            return 1
    try:
        result = run_probe(args.base_url, password, args.bad_attempts)
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
