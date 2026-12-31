#!/usr/bin/env python3
"""vdesk bridge: native clipboard sync + file sharing between the browser and the desktop.

Runs on loopback (127.0.0.1:6095) behind Nginx (auth_request enforces the
desktop login cookie).  The web client talks to it under /desk/bridge/.

Endpoints:
  GET  /healthz                     -> {"ok": true}
  GET  /clipboard                   -> {"text": "<X clipboard>"}
  POST /clipboard  {"text": "..."}  -> {"ok": true}
  GET  /files?path=/root/Desktop    -> directory listing
  GET  /files/download?path=...     -> file download (streamed)
  POST /files/upload?path=<dir>&name=<file>   body = raw file bytes
  POST /files/mkdir  {"path": "..."}          -> {"ok": true}
  POST /files/delete {"path": "..."}          -> {"ok": true}
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("DESK_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("DESK_BRIDGE_PORT", "6095"))
DISPLAY = os.environ.get("DISPLAY", ":1")
HOME = os.environ.get("HOME", "/root")
XCLIP = os.environ.get("XCLIP_BIN", "xclip")
DEFAULT_DIR = os.path.join(HOME, "Desktop")
MAX_CLIPBOARD = 4 * 1024 * 1024  # 4 MiB of text is plenty
PROTECTED = {"/", HOME, "/persist", "/etc", "/usr", "/var", "/home", "/tmp", "/boot"}


def _x_env() -> dict:
    env = dict(os.environ)
    env["DISPLAY"] = DISPLAY
    return env


def clipboard_get() -> str:
    # X11 target is "UTF8_STRING" (not the MIME charset name "UTF-8"): GTK/Qt
    # apps only answer UTF8_STRING, so requesting "UTF-8" returns nothing.
    try:
        res = subprocess.run(
            [XCLIP, "-selection", "clipboard", "-o", "-t", "UTF8_STRING"],
            capture_output=True, timeout=2.0, env=_x_env(),
        )
        if res.returncode != 0:
            return ""
        return res.stdout[:MAX_CLIPBOARD].decode("utf-8", "replace")
    except (OSError, subprocess.SubprocessError):
        return ""


def clipboard_set(text: str) -> bool:
    if len(text) > MAX_CLIPBOARD:
        return False
    try:
        # Advertise UTF8_STRING so every X11 app can paste what we set.
        subprocess.run(
            [XCLIP, "-selection", "clipboard", "-i", "-t", "UTF8_STRING"],
            input=text.encode("utf-8"),
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=3.0, env=_x_env(),
        )
        return True
    except (OSError, subprocess.SubprocessError):
        return False


def _norm_path(raw: str | None) -> str:
    if not raw:
        return DEFAULT_DIR
    path = os.path.normpath(raw)
    if not path.startswith("/"):
        path = os.path.normpath(os.path.join(HOME, path))
    return path


def list_dir(path: str, show_hidden: bool = False) -> dict:
    if not os.path.isdir(path):
        raise FileNotFoundError(path)
    entries = []
    try:
        names = os.listdir(path)
    except PermissionError:
        names = []
    for name in names:
        if name.startswith(".") and not show_hidden:
            continue
        full = os.path.join(path, name)
        try:
            st = os.lstat(full)
        except OSError:
            continue
        is_link = os.path.islink(full)
        is_dir = os.path.isdir(full)
        entries.append({
            "name": name,
            "dir": is_dir,
            "link": is_link,
            "size": 0 if is_dir else int(st.st_size),
            "mtime": float(st.st_mtime),
        })
    entries.sort(key=lambda e: (not e["dir"], e["name"].lower()))
    parent = os.path.dirname(path)
    return {"path": path, "parent": parent if parent != path else None, "entries": entries}


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "vdesk-bridge/1.0"

    def log_message(self, fmt, *args):  # noqa: A003 - keep logs quiet
        return

    # -- helpers ------------------------------------------------------------
    def _json(self, code: int, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = 0
        if length <= 0 or length > MAX_CLIPBOARD:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}
        return data if isinstance(data, dict) else {}

    # -- GET ----------------------------------------------------------------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        path = parsed.path

        if path == "/healthz":
            self._json(200, {"ok": True})
            return

        if path == "/clipboard":
            self._json(200, {"text": clipboard_get()})
            return

        if path == "/files":
            target = _norm_path((query.get("path") or [None])[0])
            show_hidden = (query.get("all") or ["0"])[0] in ("1", "true")
            try:
                self._json(200, list_dir(target, show_hidden))
            except FileNotFoundError:
                self._json(404, {"error": "not_found", "path": target})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return

        if path == "/files/download":
            target = _norm_path((query.get("path") or [None])[0])
            if not os.path.isfile(target):
                self._json(404, {"error": "not_found"})
                return
            try:
                size = os.path.getsize(target)
                name = os.path.basename(target)
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header(
                    "Content-Disposition",
                    "attachment; filename*=UTF-8''" + urllib.parse.quote(name),
                )
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(target, "rb") as fh:
                    while True:
                        chunk = fh.read(256 * 1024)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            except (OSError, BrokenPipeError):
                pass
            return

        self._json(404, {"error": "not_found"})

    # -- POST ---------------------------------------------------------------
    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        path = parsed.path

        if path == "/clipboard":
            data = self._read_json()
            text = data.get("text")
            if not isinstance(text, str):
                self._json(400, {"error": "bad_request"})
                return
            ok = clipboard_set(text)
            self._json(200 if ok else 500, {"ok": ok})
            return

        if path == "/files/upload":
            directory = _norm_path((query.get("path") or [None])[0])
            name = os.path.basename((query.get("name") or ["upload.bin"])[0].replace("\\", "/"))
            if not name or name in (".", ".."):
                self._json(400, {"error": "bad_name"})
                return
            if not os.path.isdir(directory):
                self._json(404, {"error": "no_such_dir", "path": directory})
                return
            try:
                length = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                length = 0
            dest = os.path.join(directory, name)
            tmp = os.path.join(directory, f".{name}.upload-{os.getpid()}")
            remaining = length
            try:
                with open(tmp, "wb") as out:
                    while remaining > 0:
                        chunk = self.rfile.read(min(256 * 1024, remaining))
                        if not chunk:
                            break
                        out.write(chunk)
                        remaining -= len(chunk)
                os.replace(tmp, dest)
                self._json(200, {"ok": True, "path": dest, "size": os.path.getsize(dest)})
            except OSError as exc:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                self._json(500, {"error": str(exc)})
            return

        if path == "/files/mkdir":
            data = self._read_json()
            target = _norm_path(data.get("path"))
            try:
                os.makedirs(target, exist_ok=True)
                self._json(200, {"ok": True, "path": target})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return

        if path == "/files/delete":
            data = self._read_json()
            target = _norm_path(data.get("path"))
            if target in PROTECTED or target == os.path.normpath(HOME):
                self._json(403, {"error": "protected"})
                return
            try:
                if os.path.isdir(target) and not os.path.islink(target):
                    shutil.rmtree(target)
                else:
                    os.unlink(target)
                self._json(200, {"ok": True})
            except FileNotFoundError:
                self._json(404, {"error": "not_found"})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return

        self._json(404, {"error": "not_found"})


def main() -> int:
    server = ThreadingHTTPServer((HOST, PORT), BridgeHandler)
    print(f"[desk-bridge] listening on {HOST}:{PORT}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
