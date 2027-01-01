#!/usr/bin/env python3
"""Lightweight cookie-session login gate for the vdesk web desktop.

Runs on 127.0.0.1:6084 behind Nginx:
  GET  /login    -> dark login page
  POST /login    -> validates password, sets signed HttpOnly cookie, redirects
  GET  /verify   -> Nginx auth_request target (204 valid / 401 invalid)
  GET  /logout   -> clears the cookie
  GET  /healthz  -> liveness probe

Credentials come from /run/secrets/auth.json (mode 600, regenerated at boot):
  {"password": "...", "cookie_secret": "<hex>"}
or, after the user changes the password in the setup wizard, a PBKDF2 hash:
  {"password_hash": "pbkdf2_sha256$<iterations>$<salt>$<hex>", "cookie_secret": "<hex>"}
The file is re-read whenever its mtime changes, so a password change takes
effect immediately without restarting the service.
"""

from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import sys
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

LISTEN_HOST = "127.0.0.1"
LISTEN_PORT = 6084
AUTH_JSON = os.environ.get("VDESK_AUTH_JSON", "/run/secrets/auth.json")
LOGIN_HTML = "/system-init/config/auth/login.html"

COOKIE_NAME = "desktop_session"
COOKIE_MAX_AGE = 30 * 24 * 3600
FAILURE_WINDOW = 300
MAX_FAILURES = 8
LOCKOUT_SECONDS = 300

_auth_lock = threading.Lock()
_auth_mtime = -1.0
_auth_plain = ""
_auth_hash = ""
_cookie_secret = b""


def _load_auth(force: bool = False) -> None:
    """Read auth.json, reloading when it changes on disk."""
    global _auth_mtime, _auth_plain, _auth_hash, _cookie_secret
    try:
        mtime = os.stat(AUTH_JSON).st_mtime
    except OSError:
        return
    with _auth_lock:
        if not force and mtime == _auth_mtime:
            return
        with open(AUTH_JSON, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        _auth_plain = str(data.get("password") or "")
        _auth_hash = str(data.get("password_hash") or "")
        _cookie_secret = bytes.fromhex(str(data["cookie_secret"]))
        _auth_mtime = mtime


def verify_password(candidate: str) -> bool:
    """Check a password against the plaintext or PBKDF2 hash in auth.json."""
    _load_auth()
    if _auth_hash:
        try:
            algo, iters, salt, expected = _auth_hash.split("$", 3)
            if algo != "pbkdf2_sha256":
                return False
            dk = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt.encode("utf-8"), int(iters))
            return hmac.compare_digest(dk.hex(), expected)
        except (ValueError, TypeError):
            return False
    if not _auth_plain:
        return False
    return hmac.compare_digest(candidate, _auth_plain)


def _secret() -> bytes:
    _load_auth()
    return _cookie_secret


_load_auth(force=True)

_failure_lock = threading.Lock()
_failures: dict[str, list[float]] = {}


def _sanitize_next(value: str | None) -> str:
    if not value:
        return "/desk/"
    value = value.strip()
    if (
        not value.startswith("/")
        or value.startswith("//")
        or "\\" in value
        or any(ord(ch) < 32 for ch in value)
        or value.startswith("/login")
        or value.startswith("/logout")
    ):
        return "/desk/"
    return value[:2048]


def _make_token() -> str:
    expires = int(time.time()) + COOKIE_MAX_AGE
    sig = hmac.new(_secret(), str(expires).encode("ascii"), hashlib.sha256).hexdigest()
    return f"{expires}.{sig}"


def _valid_token(token: str | None) -> bool:
    if not token or "." not in token:
        return False
    expires_s, sig = token.split(".", 1)
    try:
        expires = int(expires_s)
    except ValueError:
        return False
    if expires < int(time.time()):
        return False
    expected = hmac.new(_secret(), expires_s.encode("ascii"), hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


def _cookie_value(header: str | None) -> str | None:
    if not header:
        return None
    for part in header.split(";"):
        name, sep, value = part.strip().partition("=")
        if sep and name == COOKIE_NAME:
            return value.strip().strip('"')
    return None


def _render_login(next_url: str, error: str | None = None) -> bytes:
    with open(LOGIN_HTML, "r", encoding="utf-8") as fh:
        page = fh.read()
    error_block = ""
    if error:
        error_block = f'<div class="error" role="alert">{html.escape(error)}</div>'
    page = page.replace("__ERROR_BLOCK__", error_block).replace(
        "__NEXT__", html.escape(next_url, quote=True)
    )
    return page.encode("utf-8")


def _client_ip(handler: BaseHTTPRequestHandler) -> str:
    return (
        handler.headers.get("X-Real-IP")
        or handler.client_address[0]
        or "unknown"
    ).strip()


def _is_locked(ip: str, now: float) -> bool:
    with _failure_lock:
        entry = _failures.get(ip)
        if not entry:
            return False
        count, first_ts, locked_until = entry
        if locked_until and now < locked_until:
            return True
        if now - first_ts > FAILURE_WINDOW:
            _failures.pop(ip, None)
            return False
        return False


def _record_failure(ip: str, now: float) -> None:
    with _failure_lock:
        count, first_ts, _locked = _failures.get(ip, [0, now, 0.0])
        if now - first_ts > FAILURE_WINDOW:
            count, first_ts = 0, now
        count += 1
        locked_until = now + LOCKOUT_SECONDS if count >= MAX_FAILURES else 0.0
        _failures[ip] = [count, first_ts, locked_until]


def _clear_failures(ip: str) -> None:
    with _failure_lock:
        _failures.pop(ip, None)


class AuthHandler(BaseHTTPRequestHandler):
    server_version = "DesktopAuth/1.0"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A003
        # Keep logs quiet for successful polls; only report unexpected errors.
        if args and str(args[1]).startswith(("4", "5")):
            sys.stderr.write("[desktop-auth] " + (fmt % args) + "\n")

    def _send(self, code: int, body: bytes = b"", content_type: str = "text/plain; charset=utf-8", extra_headers: dict[str, str] | None = None) -> None:
        self.send_response(code)
        if content_type:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if extra_headers:
            for key, value in extra_headers.items():
                self.send_header(key, value)
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _redirect(self, location: str, cookies: list[str] | None = None) -> None:
        self.send_response(302)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-store")
        if cookies:
            for cookie in cookies:
                self.send_header("Set-Cookie", cookie)
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path == "/healthz":
            self._send(200, b'{"ok":true}', "application/json")
            return
        if parsed.path == "/verify":
            token = _cookie_value(self.headers.get("Cookie"))
            if _valid_token(token):
                self._send(204, b"", "")
            else:
                self._send(401, b"", "")
            return
        if parsed.path == "/logout":
            cookie = f"{COOKIE_NAME}=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax"
            self._redirect("/login", [cookie])
            return
        if parsed.path == "/login":
            if _valid_token(_cookie_value(self.headers.get("Cookie"))):
                self._redirect("/desk/")
                return
            query = urllib.parse.parse_qs(parsed.query)
            next_url = _sanitize_next(query.get("next", [None])[0])
            self._send(200, _render_login(next_url), "text/html; charset=utf-8")
            return
        self._send(404, b"Not found")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlsplit(self.path)
        if parsed.path != "/login":
            self._send(404, b"Not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if length < 0 or length > 16384:
            self._send(413, b"Payload too large")
            return
        raw = self.rfile.read(length).decode("utf-8", "replace")
        form = urllib.parse.parse_qs(raw, keep_blank_values=True)
        password = form.get("password", [""])[0]
        next_url = _sanitize_next(form.get("next", [None])[0])
        ip = _client_ip(self)
        now = time.time()

        if _is_locked(ip, now):
            self._send(
                429,
                _render_login(next_url, "محاولات كثيرة غير صحيحة. حاول مرة أخرى بعد 5 دقائق."),
                "text/html; charset=utf-8",
                {"Retry-After": str(LOCKOUT_SECONDS)},
            )
            return

        if verify_password(password):
            _clear_failures(ip)
            cookie = (
                f"{COOKIE_NAME}={_make_token()}; Path=/; Max-Age={COOKIE_MAX_AGE}; "
                "HttpOnly; SameSite=Lax"
            )
            self._redirect(next_url, [cookie])
            return

        _record_failure(ip, now)
        self._send(401, _render_login(next_url, "كلمة المرور غير صحيحة."), "text/html; charset=utf-8")


class AuthServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True


def main() -> int:
    server = AuthServer((LISTEN_HOST, LISTEN_PORT), AuthHandler)
    print(f"[desktop-auth] listening on http://{LISTEN_HOST}:{LISTEN_PORT}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
