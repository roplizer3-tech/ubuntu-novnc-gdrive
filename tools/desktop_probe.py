#!/usr/bin/env python3
"""End-to-end KasmVNC web desktop probe.

Checks the public Nginx entrypoint the same way a browser does:
  / -> /_kasm/ -> login gate -> wrong-password rejections -> cookie login
  -> authenticated KasmVNC HTML + static asset -> authenticated /websockify upgrade

Usage:
  /usr/bin/python3 /system-init/scripts/desktop-probe.py --base-url http://127.0.0.1:6080/
  /usr/bin/python3 /system-init/scripts/desktop-probe.py --base-url http://127.0.0.1:6080/ --password secret
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import socket
import sys
import urllib.parse
from http.client import HTTPConnection


class ProbeError(RuntimeError):
    pass


def http_request(base_url: str, method: str, path: str, *, body: bytes | None = None, headers: dict[str, str] | None = None, timeout: float = 10.0):
    parts = urllib.parse.urlsplit(base_url)
    if parts.scheme != "http":
        raise ProbeError("probe supports http:// base URLs only")
    port = parts.port or 80
    conn = HTTPConnection(parts.hostname, port, timeout=timeout)
    req_headers = {"User-Agent": "desktop-probe/1.0", "Connection": "close"}
    if headers:
        req_headers.update(headers)
    try:
        conn.request(method, path, body=body, headers=req_headers)
        resp = conn.getresponse()
        data = resp.read(65536)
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


def check_ws_upgrade(base_url: str, path: str, cookie: str | None, timeout: float = 8.0) -> int:
    parts = urllib.parse.urlsplit(base_url)
    port = parts.port or 80
    origin = f"{parts.scheme}://{parts.netloc}"
    key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {parts.netloc}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Origin: {origin}",
        "Sec-WebSocket-Version: 13",
        f"Sec-WebSocket-Key: {key}",
        "Sec-WebSocket-Protocol: binary",
    ]
    if cookie:
        lines.append(f"Cookie: {cookie}")
    request = ("\r\n".join(lines) + "\r\n\r\n").encode("ascii")
    sock = socket.create_connection((parts.hostname, port), timeout=timeout)
    try:
        sock.settimeout(timeout)
        sock.sendall(request)
        raw = b""
        while b"\r\n\r\n" not in raw and len(raw) < 65536:
            chunk = sock.recv(4096)
            if not chunk:
                break
            raw += chunk
        head = raw.split(b"\r\n\r\n", 1)[0].decode("latin1")
        status_line = head.split("\r\n", 1)[0]
        match = re.match(r"HTTP/\d\.\d\s+(\d{3})", status_line)
        if not match:
            raise ProbeError(f"invalid HTTP response to WebSocket upgrade: {status_line!r}")
        return int(match.group(1))
    finally:
        sock.close()


def run_probe(base_url: str, password: str, bad_attempts: int) -> dict:
    base_url = base_url.rstrip("/") + "/"

    status, headers, _cookies, _body = http_request(base_url, "GET", "/")
    if status != 302 or headers.get("location") != "/_kasm/":
        raise ProbeError(f"root redirect wrong: status={status} location={headers.get('location')}")

    status, headers, _cookies, _body = http_request(base_url, "GET", "/_kasm/")
    if status != 302 or not str(headers.get("location", "")).startswith("/login?next="):
        raise ProbeError(f"unauthenticated desktop should redirect to /login: status={status} location={headers.get('location')}")

    status, _headers, _cookies, body = http_request(base_url, "GET", "/login")
    if status != 200 or b"Kali Linux Cloud Desktop" not in body or b'name="password"' not in body:
        raise ProbeError(f"login page failed: status={status}")

    for index in range(bad_attempts):
        wrong = f"wrong-{index}-{os.urandom(4).hex()}"
        form = urllib.parse.urlencode({"password": wrong, "next": "/_kasm/"}).encode("ascii")
        status, _headers, _cookies, _body = http_request(
            base_url, "POST", "/login", body=form,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        if status != 401:
            raise ProbeError(f"wrong password attempt {index + 1} returned HTTP {status}, expected 401")

    form = urllib.parse.urlencode({"password": password, "next": "/_kasm/"}).encode("utf-8")
    status, headers, set_cookies, _body = http_request(
        base_url, "POST", "/login", body=form,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    if status != 302 or headers.get("location") != "/_kasm/":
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

    status, headers, _cookies, body = http_request(base_url, "GET", "/_kasm/", headers=cookie_header)
    if status != 200 or b"KasmVNC" not in body:
        raise ProbeError(f"authenticated desktop HTML failed: status={status}")

    asset_match = re.search(rb'(?:src|href)="\./(assets/[^"]+\.(?:js|css))"', body)
    if not asset_match:
        raise ProbeError("could not find a KasmVNC JS/CSS asset in the desktop HTML")
    asset_path = "/_kasm/" + asset_match.group(1).decode("ascii")
    status, _headers, _cookies, asset_body = http_request(base_url, "GET", asset_path, headers=cookie_header)
    if status != 200 or len(asset_body) < 100:
        raise ProbeError(f"KasmVNC asset failed: status={status} size={len(asset_body)} path={asset_path}")

    ws_status = check_ws_upgrade(base_url, "/websockify", session_cookie)
    if ws_status != 101:
        raise ProbeError(f"authenticated /websockify upgrade returned {ws_status}, expected 101")

    unauth_ws = check_ws_upgrade(base_url, "/websockify", None)
    if unauth_ws == 101:
        raise ProbeError("unauthenticated /websockify upgrade was accepted")

    return {
        "ok": True,
        "root_redirect": "/_kasm/",
        "bad_attempts_rejected": bad_attempts,
        "desktop_http": 200,
        "asset": asset_path,
        "ws_upgrade": ws_status,
        "unauth_ws_blocked": True,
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
