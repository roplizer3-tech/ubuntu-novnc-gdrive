#!/usr/bin/env python3
"""End-to-end noVNC connection probe: HTTP redirect -> WebSocket -> RFB auth -> framebuffer update.

Used by CI and for live diagnostics inside a container:

    /usr/bin/python3 /system-init/scripts/rfb-ws-probe.py --root-url http://127.0.0.1:6080/ --vncpasswd-file /run/secrets/vncpasswd

It follows the same URL resolution as noVNC (`new URL(path, location.href)`),
authenticates with VncAuth, checks that bad passwords are rejected without
locking out the client, and verifies concurrent shared clients both receive
framebuffer updates.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import http.client
import json
import os
import secrets
import socket
import ssl
import struct
import subprocess
import sys
import urllib.parse


class ProbeError(RuntimeError):
    pass


def reverse_bits(byte: int) -> int:
    value = 0
    for _ in range(8):
        value = (value << 1) | (byte & 1)
        byte >>= 1
    return value


def reverse_bytes(data: bytes) -> bytes:
    return bytes(reverse_bits(b) for b in data)


def des_ecb(key: bytes, data: bytes, decrypt: bool = False) -> bytes:
    args = [
        "openssl", "enc", "-des-ecb", "-K", key.hex(), "-nopad",
        "-provider", "legacy", "-provider", "default",
    ]
    if decrypt:
        args.append("-d")
    proc = subprocess.run(args, input=data, capture_output=True)
    if proc.returncode != 0:
        raise ProbeError("openssl DES failed: " + proc.stderr.decode("utf-8", "replace")[:200])
    return proc.stdout


def password_from_vncpasswd(path: str) -> bytes:
    """Decode TigerVNC's obfuscated 8-byte password file (fixed-key DES)."""
    with open(path, "rb") as fh:
        stored = fh.read(8)
    if len(stored) != 8:
        raise ProbeError(f"{path}: expected 8 bytes, got {len(stored)}")
    fixed_key = reverse_bytes(bytes([23, 82, 107, 6, 35, 78, 88, 7]))
    plain = des_ecb(fixed_key, stored, decrypt=True)
    return plain.split(b"\x00", 1)[0]


def vnc_auth_key(password: bytes) -> bytes:
    return reverse_bytes((password + b"\x00" * 8)[:8])


def http_get_no_redirect(url: str, timeout: float = 10.0) -> tuple[int, dict[str, str], bytes]:
    parts = urllib.parse.urlsplit(url)
    if parts.scheme not in ("http", "https"):
        raise ProbeError(f"unsupported URL scheme: {parts.scheme}")
    port = parts.port or (443 if parts.scheme == "https" else 80)
    target = parts.path or "/"
    if parts.query:
        target += "?" + parts.query
    if parts.scheme == "https":
        conn: http.client.HTTPConnection = http.client.HTTPSConnection(
            parts.hostname, port, timeout=timeout,
            context=ssl.create_default_context(),
        )
    else:
        conn = http.client.HTTPConnection(parts.hostname, port, timeout=timeout)
    try:
        conn.request("GET", target, headers={"User-Agent": "rfb-ws-probe/1.0"})
        resp = conn.getresponse()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        body = resp.read(1024)
        return resp.status, headers, body
    finally:
        conn.close()


def discover_ws_url(root_url: str) -> tuple[str, str]:
    """Resolve the noVNC page and its WebSocket URL the same way the browser does."""
    status, headers, _ = http_get_no_redirect(root_url)
    if status not in (301, 302, 303, 307, 308):
        raise ProbeError(f"root URL returned HTTP {status}, expected redirect")
    location = headers.get("location")
    if not location:
        raise ProbeError("root redirect has no Location header")
    page_url = urllib.parse.urljoin(root_url, location)
    parts = urllib.parse.urlsplit(page_url)
    query = urllib.parse.parse_qs(parts.query)
    path_param = query.get("path", ["websockify"])[0]
    if not parts.path.endswith("/vnc.html"):
        raise ProbeError(f"redirect does not point at vnc.html: {page_url}")
    # This is equivalent to noVNC 1.7's: new URL(path, location.href)
    ws_target = urllib.parse.urljoin(page_url, path_param)
    ws_parts = urllib.parse.urlsplit(ws_target)
    scheme = "wss" if ws_parts.scheme in ("https", "wss") else "ws"
    ws_url = urllib.parse.urlunsplit((scheme, ws_parts.netloc, ws_parts.path, ws_parts.query, ""))
    return page_url, ws_url


class WebSocket:
    """Minimal RFC6455 client (binary frames, ping/pong, close) using stdlib sockets."""

    def __init__(self, url: str, timeout: float = 15.0):
        parts = urllib.parse.urlsplit(url)
        if parts.scheme not in ("ws", "wss"):
            raise ProbeError(f"unsupported WebSocket URL: {url}")
        port = parts.port or (443 if parts.scheme == "wss" else 80)
        self.sock = socket.create_connection((parts.hostname, port), timeout=timeout)
        if parts.scheme == "wss":
            self.sock = ssl.create_default_context().wrap_socket(self.sock, server_hostname=parts.hostname)
        self.sock.settimeout(timeout)
        target = parts.path or "/"
        if parts.query:
            target += "?" + parts.query
        key = base64.b64encode(os.urandom(16)).decode("ascii")
        request = (
            f"GET {target} HTTP/1.1\r\n"
            f"Host: {parts.netloc}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Sec-WebSocket-Protocol: binary\r\n"
            "\r\n"
        ).encode("ascii")
        self.sock.sendall(request)
        raw = b""
        while b"\r\n\r\n" not in raw:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ProbeError("connection closed during WebSocket upgrade")
            raw += chunk
            if len(raw) > 65536:
                raise ProbeError("oversized WebSocket upgrade response")
        head, self._raw = raw.split(b"\r\n\r\n", 1)
        lines = head.decode("latin1").split("\r\n")
        status_line = lines[0] if lines else ""
        if " 101 " not in status_line:
            raise ProbeError(f"WebSocket upgrade failed: {status_line}")
        headers = {}
        for line in lines[1:]:
            if ":" in line:
                name, value = line.split(":", 1)
                headers[name.strip().lower()] = value.strip()
        expected = base64.b64encode(
            hashlib.sha1((key + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode("ascii")).digest()
        ).decode("ascii")
        if headers.get("sec-websocket-accept") != expected:
            raise ProbeError("invalid Sec-WebSocket-Accept from server")
        if "binary" not in headers.get("sec-websocket-protocol", "").lower():
            raise ProbeError("server did not accept the 'binary' WebSocket subprotocol")
        self._rfb_buf = b""
        self.ready_headers = headers

    def close(self) -> None:
        try:
            self.send_frame(0x8, struct.pack(">H", 1000))
        except Exception:
            pass
        try:
            self.sock.close()
        except Exception:
            pass

    def _read_raw(self, count: int) -> bytes:
        data = self._raw[:count]
        self._raw = self._raw[count:]
        while len(data) < count:
            chunk = self.sock.recv(count - len(data))
            if not chunk:
                raise ProbeError("WebSocket connection closed unexpectedly")
            data += chunk
        return data

    def send_frame(self, opcode: int, payload: bytes) -> None:
        header = bytearray([0x80 | opcode])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack(">H", length))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack(">Q", length))
        mask = secrets.token_bytes(4)
        header.extend(mask)
        masked = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
        self.sock.sendall(bytes(header) + masked)

    def _pump(self) -> None:
        fragments: list[bytes] = []
        while True:
            b1, b2 = self._read_raw(2)
            fin = bool(b1 & 0x80)
            opcode = b1 & 0x0F
            masked = bool(b2 & 0x80)
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_raw(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_raw(8))[0]
            if length > 64 * 1024 * 1024:
                raise ProbeError("WebSocket frame too large")
            mask = self._read_raw(4) if masked else None
            payload = self._read_raw(length)
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))
            if opcode == 0x8:
                raise ProbeError("server closed WebSocket during RFB session")
            if opcode == 0x9:
                self.send_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode in (0x1, 0x2):
                fragments = [payload]
                if fin:
                    self._rfb_buf += payload
                    return
                continue
            if opcode == 0x0 and fragments:
                fragments.append(payload)
                if fin:
                    self._rfb_buf += b"".join(fragments)
                    return

    def send(self, data: bytes) -> None:
        self.send_frame(0x2, data)

    def recv_exact(self, count: int) -> bytes:
        while len(self._rfb_buf) < count:
            self._pump()
        data, self._rfb_buf = self._rfb_buf[:count], self._rfb_buf[count:]
        return data


class RFBSession:
    def __init__(self, ws: WebSocket):
        self.ws = ws
        self.width = 0
        self.height = 0
        self.name = ""
        self.bpp = 0

    def _read_security_types(self) -> list[int]:
        count = self.ws.recv_exact(1)[0]
        if count == 0:
            length = struct.unpack(">I", self.ws.recv_exact(4))[0]
            reason = self.ws.recv_exact(length).decode("utf-8", "replace")
            raise ProbeError(f"VNC server refused connection: {reason}")
        return list(self.ws.recv_exact(count))

    def _begin(self) -> list[int]:
        version = self.ws.recv_exact(12)
        if not version.startswith(b"RFB "):
            raise ProbeError(f"unexpected RFB greeting: {version!r}")
        self.ws.send(b"RFB 003.008\n")
        return self._read_security_types()

    def authenticate(self, password: bytes, shared: bool = True) -> None:
        types = self._begin()
        if 2 not in types:
            raise ProbeError(f"VncAuth not offered; security types={types}")
        if 1 in types and 2 not in types:
            raise ProbeError("server offers only None security")
        self.ws.send(b"\x02")
        challenge = self.ws.recv_exact(16)
        response = des_ecb(vnc_auth_key(password), challenge)
        self.ws.send(response)
        result = struct.unpack(">I", self.ws.recv_exact(4))[0]
        if result != 0:
            raise ProbeError("VNC authentication failed")
        self.ws.send(b"\x01" if shared else b"\x00")
        self.width, self.height = struct.unpack(">HH", self.ws.recv_exact(4))
        pixel_format = self.ws.recv_exact(16)
        self.bpp = pixel_format[0]
        name_len = struct.unpack(">I", self.ws.recv_exact(4))[0]
        self.name = self.ws.recv_exact(name_len).decode("utf-8", "replace") if name_len else ""
        if self.width <= 0 or self.height <= 0:
            raise ProbeError(f"invalid framebuffer size {self.width}x{self.height}")

    def expect_auth_failure(self, password: bytes) -> None:
        types = self._begin()
        if 2 not in types:
            raise ProbeError(f"VncAuth not offered; security types={types}")
        self.ws.send(b"\x02")
        challenge = self.ws.recv_exact(16)
        self.ws.send(des_ecb(vnc_auth_key(password), challenge))
        result = struct.unpack(">I", self.ws.recv_exact(4))[0]
        if result == 0:
            raise ProbeError("VNC server accepted a wrong password")

    def request_update(self) -> int:
        self.ws.send(struct.pack(">BBHHHH", 3, 0, 0, 0, self.width, self.height))
        for _ in range(12):
            message_type = self.ws.recv_exact(1)[0]
            if message_type == 0:  # FramebufferUpdate
                self.ws.recv_exact(1)
                return struct.unpack(">H", self.ws.recv_exact(2))[0]
            if message_type == 1:  # SetColourMapEntries
                self.ws.recv_exact(1)
                _first, count = struct.unpack(">HH", self.ws.recv_exact(4))
                self.ws.recv_exact(count * 6)
                continue
            if message_type == 2:  # Bell
                continue
            if message_type == 3:  # ServerCutText
                self.ws.recv_exact(3)
                length = struct.unpack(">I", self.ws.recv_exact(4))[0]
                self.ws.recv_exact(length)
                continue
            raise ProbeError(f"unexpected RFB server message type {message_type}")
        raise ProbeError("no FramebufferUpdate received after request")


def _open_shared_client(ws_url: str, password: bytes) -> tuple[WebSocket, RFBSession]:
    ws = WebSocket(ws_url)
    session = RFBSession(ws)
    session.authenticate(password, shared=True)
    return ws, session


def run_probe(
    *,
    root_url: str | None,
    ws_url: str | None,
    password: bytes,
    bad_attempts: int,
    clients: int,
    timeout: float,
) -> dict:
    page_url = None
    if ws_url is None:
        if not root_url:
            raise ProbeError("either root_url or ws_url is required")
        page_url, ws_url = discover_ws_url(root_url)

    payload = secrets.token_bytes(32)
    wrong_password = base64.b64encode(secrets.token_bytes(24))

    for _ in range(bad_attempts):
        ws = WebSocket(ws_url, timeout=timeout)
        try:
            RFBSession(ws).expect_auth_failure(wrong_password)
        finally:
            ws.close()

    open_clients: list[tuple[WebSocket, RFBSession]] = []
    try:
        # Connect all clients before requesting updates; with AlwaysShared=1 every
        # client must stay connected and receive its own FramebufferUpdate.
        for _ in range(clients):
            open_clients.append(_open_shared_client(ws_url, password))
        for ws, session in open_clients:
            rects = session.request_update()
            if rects <= 0:
                raise ProbeError("FramebufferUpdate contained no rectangles")
        first = open_clients[0][1]
        result = {
            "ok": True,
            "page_url": page_url,
            "ws_url": ws_url,
            "width": first.width,
            "height": first.height,
            "bpp": first.bpp,
            "desktop": first.name,
            "bad_attempts_rejected": bad_attempts,
            "shared_clients_ok": len(open_clients),
        }
    finally:
        for ws, _session in open_clients:
            ws.close()
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root-url", default="http://127.0.0.1:6080/",
                        help="noVNC entry URL that should redirect to vnc.html")
    parser.add_argument("--ws-url", help="connect directly to this WebSocket URL (skips redirect discovery)")
    parser.add_argument("--password", help="VNC password (test/CI use)")
    parser.add_argument("--vncpasswd-file", help="decode TigerVNC obfuscated password file")
    parser.add_argument("--bad-attempts", type=int, default=3)
    parser.add_argument("--clients", type=int, default=2)
    parser.add_argument("--timeout", type=float, default=15.0)
    args = parser.parse_args()

    if bool(args.password) == bool(args.vncpasswd_file):
        parser.error("provide exactly one of --password or --vncpasswd-file")
    password = args.password.encode("utf-8") if args.password else password_from_vncpasswd(args.vncpasswd_file)
    try:
        result = run_probe(
            root_url=None if args.ws_url else args.root_url,
            ws_url=args.ws_url,
            password=password,
            bad_attempts=args.bad_attempts,
            clients=args.clients,
            timeout=args.timeout,
        )
    except Exception as exc:  # noqa: BLE001
        print(json.dumps({"ok": False, "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
