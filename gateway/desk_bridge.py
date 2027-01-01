#!/usr/bin/env python3
"""vdesk bridge: file manager + clipboard API between the browser and the desktop.

Runs on loopback (127.0.0.1:6095) behind Nginx (auth_request enforces the
desktop login cookie).  The web client talks to it under /desk/bridge/.

Endpoints:
  GET  /healthz                     -> {"ok": true}
  GET  /clipboard                   -> {"text": "<X clipboard>"}
  POST /clipboard  {"text": "..."}  -> {"ok": true}

  GET  /files?path=/root/Desktop    -> directory listing
  GET  /files/download?path=...     -> file download (X-Accel-Redirect when
                                       DESK_BRIDGE_ACCEL=1, streamed otherwise)
  POST /files/upload?path=<dir>&name=<file>   body = raw file bytes (one shot)
  POST /files/upload/init  {"dir","name","size"} -> {"id","chunk_size"}
  PUT  /files/upload/chunk?id=..&offset=..      body = chunk bytes
  POST /files/upload/finish {"id"}              -> {"ok","path","size"}
  POST /files/upload/abort  {"id"}              -> {"ok": true}
  POST /files/mkdir  {"path": "..."}            -> {"ok": true}
  POST /files/rename {"path","name"}            -> {"ok","path"}
  POST /files/delete {"path": "..."} or {"paths": [...]} -> {"ok","deleted"}
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HOST = os.environ.get("DESK_BRIDGE_HOST", "127.0.0.1")
PORT = int(os.environ.get("DESK_BRIDGE_PORT", "6095"))
DISPLAY = os.environ.get("DISPLAY", ":1")
HOME = os.environ.get("HOME", "/root")
XCLIP = os.environ.get("XCLIP_BIN", "xclip")
DEFAULT_DIR = os.environ.get("DESK_BRIDGE_DEFAULT_DIR") or os.path.join(HOME, "Desktop")
MAX_CLIPBOARD = 4 * 1024 * 1024  # 4 MiB of text is plenty
PROTECTED = {"/", HOME, "/persist", "/etc", "/usr", "/var", "/home", "/tmp", "/boot"}
# Nginx serves the actual bytes for downloads via an internal X-Accel-Redirect
# location (sendfile, Range support) when the bridge runs behind it.
ACCEL = os.environ.get("DESK_BRIDGE_ACCEL", "0") in ("1", "true", "yes")
ACCEL_PREFIX = os.environ.get("DESK_BRIDGE_ACCEL_PREFIX", "/_files_internal")
CHUNK_SIZE = 1024 * 1024  # 1 MiB per upload chunk
MAX_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024  # 64 GiB sanity limit
UPLOAD_TTL_S = 6 * 3600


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


def _safe_name(raw: str) -> str:
    name = (raw or "").replace("\\", "/")
    name = name.rstrip("/").split("/")[-1]
    if not name or name in (".", "..") or "\x00" in name:
        return ""
    return name


def _unique_dest(directory: str, name: str) -> str:
    """Pick a destination that does not overwrite an existing file."""
    dest = os.path.join(directory, name)
    if not os.path.exists(dest):
        return dest
    stem, ext = os.path.splitext(name)
    for i in range(1, 1000):
        cand = os.path.join(directory, f"{stem} ({i}){ext}")
        if not os.path.exists(cand):
            return cand
    return os.path.join(directory, f"{stem} ({uuid.uuid4().hex[:6]}){ext}")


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


class Upload:
    __slots__ = ("id", "dir", "name", "size", "path", "fh", "chunks", "created")

    def __init__(self, uid: str, directory: str, name: str, size: int):
        self.id = uid
        self.dir = directory
        self.name = name
        self.size = size
        self.path = os.path.join(directory, f".vdesk-{uid}.part")
        self.fh = open(self.path, "wb")
        self.fh.truncate(size)
        self.chunks: dict[int, int] = {}
        self.created = time.time()

    @property
    def received(self) -> int:
        return sum(self.chunks.values())

    def close(self) -> None:
        try:
            self.fh.close()
        except OSError:
            pass


UPLOADS: dict[str, Upload] = {}
UPLOADS_LOCK = threading.Lock()


def _gc_uploads() -> None:
    now = time.time()
    stale = [u for u in UPLOADS.values() if now - u.created > UPLOAD_TTL_S]
    for u in stale:
        UPLOADS.pop(u.id, None)
        u.close()
        try:
            os.unlink(u.path)
        except OSError:
            pass


class BridgeHandler(BaseHTTPRequestHandler):
    server_version = "vdesk-bridge/2.0"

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
                disp = "attachment; filename*=UTF-8''" + urllib.parse.quote(name)
                if ACCEL:
                    # Let Nginx stream the file itself (sendfile + Range).
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Disposition", disp)
                    self.send_header("X-Accel-Redirect", ACCEL_PREFIX + urllib.parse.quote(target, safe="/"))
                    self.send_header("X-Accel-Buffering", "no")
                    self.send_header("Content-Length", "0")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(size))
                self.send_header("Content-Disposition", disp)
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

    # -- PUT (upload chunks) -------------------------------------------------
    def do_PUT(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        query = urllib.parse.parse_qs(parsed.query)
        if parsed.path != "/files/upload/chunk":
            self._json(404, {"error": "not_found"})
            return
        uid = (query.get("id") or [""])[0]
        try:
            offset = int((query.get("offset") or ["-1"])[0])
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._json(400, {"error": "bad_request"})
            return
        with UPLOADS_LOCK:
            up = UPLOADS.get(uid)
        if up is None:
            self._json(404, {"error": "no_such_upload"})
            return
        if offset < 0 or length < 0 or offset + length > up.size or length > CHUNK_SIZE:
            self._json(400, {"error": "bad_range"})
            return
        remaining = length
        pos = offset
        try:
            while remaining > 0:
                chunk = self.rfile.read(min(256 * 1024, remaining))
                if not chunk:
                    break
                os.pwrite(up.fh.fileno(), chunk, pos)
                pos += len(chunk)
                remaining -= len(chunk)
            if remaining:
                self._json(400, {"error": "short_body"})
                return
            with UPLOADS_LOCK:
                up.chunks[offset] = length
                received = up.received
            self._json(200, {"ok": True, "received": received, "size": up.size})
        except OSError as exc:
            self._json(500, {"error": str(exc)})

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
            name = _safe_name((query.get("name") or ["upload.bin"])[0])
            if not name:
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
            tmp = os.path.join(directory, f".{name}.upload-{os.getpid()}-{uuid.uuid4().hex[:6]}")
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

        if path == "/files/upload/init":
            data = self._read_json()
            directory = _norm_path(data.get("dir"))
            name = _safe_name(str(data.get("name") or ""))
            try:
                size = int(data.get("size") or 0)
            except (TypeError, ValueError):
                size = -1
            if not name:
                self._json(400, {"error": "bad_name"})
                return
            if not os.path.isdir(directory):
                self._json(404, {"error": "no_such_dir", "path": directory})
                return
            if size < 0 or size > MAX_UPLOAD_BYTES:
                self._json(400, {"error": "bad_size"})
                return
            try:
                with UPLOADS_LOCK:
                    _gc_uploads()
                    uid = uuid.uuid4().hex[:16]
                    up = Upload(uid, directory, name, size)
                    UPLOADS[uid] = up
            except OSError as exc:
                self._json(500, {"error": str(exc)})
                return
            self._json(200, {"ok": True, "id": uid, "chunk_size": CHUNK_SIZE, "size": size})
            return

        if path == "/files/upload/finish":
            data = self._read_json()
            uid = str(data.get("id") or "")
            with UPLOADS_LOCK:
                up = UPLOADS.pop(uid, None)
            if up is None:
                self._json(404, {"error": "no_such_upload"})
                return
            try:
                if up.received != up.size:
                    with UPLOADS_LOCK:
                        UPLOADS[uid] = up  # keep it so the client can send the rest
                    self._json(400, {"error": "incomplete", "received": up.received, "size": up.size})
                    return
                up.fh.flush()
                os.fsync(up.fh.fileno())
                up.close()
                dest = _unique_dest(up.dir, up.name)
                os.replace(up.path, dest)
                self._json(200, {"ok": True, "path": dest, "size": up.size})
            except OSError as exc:
                up.close()
                try:
                    os.unlink(up.path)
                except OSError:
                    pass
                self._json(500, {"error": str(exc)})
            return

        if path == "/files/upload/abort":
            data = self._read_json()
            uid = str(data.get("id") or "")
            with UPLOADS_LOCK:
                up = UPLOADS.pop(uid, None)
            if up is not None:
                up.close()
                try:
                    os.unlink(up.path)
                except OSError:
                    pass
            self._json(200, {"ok": True})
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

        if path == "/files/rename":
            data = self._read_json()
            src = _norm_path(data.get("path"))
            name = _safe_name(str(data.get("name") or ""))
            if not name:
                self._json(400, {"error": "bad_name"})
                return
            if src in PROTECTED:
                self._json(403, {"error": "protected"})
                return
            if not os.path.exists(src):
                self._json(404, {"error": "not_found"})
                return
            dest = os.path.join(os.path.dirname(src), name)
            if dest == src:
                self._json(200, {"ok": True, "path": dest})
                return
            if os.path.exists(dest):
                self._json(409, {"error": "exists"})
                return
            try:
                os.rename(src, dest)
                self._json(200, {"ok": True, "path": dest})
            except OSError as exc:
                self._json(500, {"error": str(exc)})
            return

        if path == "/files/delete":
            data = self._read_json()
            targets = data.get("paths")
            if not isinstance(targets, list) or not targets:
                targets = [data.get("path")]
            deleted = 0
            for raw in targets[:200]:
                target = _norm_path(raw if isinstance(raw, str) else None)
                if target in PROTECTED or target == os.path.normpath(HOME):
                    self._json(403, {"error": "protected", "path": target})
                    return
                try:
                    if os.path.isdir(target) and not os.path.islink(target):
                        shutil.rmtree(target)
                    else:
                        os.unlink(target)
                    deleted += 1
                except FileNotFoundError:
                    continue
                except OSError as exc:
                    self._json(500, {"error": str(exc), "path": target})
                    return
            self._json(200, {"ok": True, "deleted": deleted})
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
