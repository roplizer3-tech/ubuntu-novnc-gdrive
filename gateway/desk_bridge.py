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

  GET  /apps                          -> installed desktop applications
  GET  /apps/icon?name=..&size=48     -> icon bytes (PNG/SVG)
  POST /apps/launch {"id": "..."}     -> start an app as the desktop user

  GET  /setup/status                  -> first-run wizard + system settings
  POST /setup/apply {"language","timezone","keyboard","hostname"}
  POST /setup/password {"current","new"}  -> change the web login password
  GET  /system/info                   -> distro/disk/memory/sandbox summary

  GET  /backup                        -> backup list + status
  POST /backup {"action": "create"}   -> start a home backup (tar.zst)
  POST /backup/delete {"name": "..."} -> remove a backup archive
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import shlex
import shutil
import socket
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

# v10: desktop session user + persisted state (setup wizard, password override)
DESK_USER = os.environ.get("DESK_USER", "vdesk")
STATE_DIR = os.environ.get("VDESK_STATE_DIR", "/persist/vdesk")
AUTH_JSON = os.environ.get("VDESK_AUTH_JSON", "/run/secrets/auth.json")
OS_RELEASE = "/etc/os-release"
ETC_TIMEZONE = "/etc/timezone"
ETC_LOCALTIME = "/etc/localtime"
ZONEINFO_DIR = "/usr/share/zoneinfo"
ETC_KEYBOARD = "/etc/default/keyboard"
ETC_HOSTNAME = "/etc/hostname"
BACKUP_DIR = os.environ.get("VDESK_BACKUP_DIR", "/persist/backups")
BACKUP_SOURCE = os.environ.get("VDESK_BACKUP_SOURCE", "home")
BACKUP_KEEP = int(os.environ.get("VDESK_BACKUP_KEEP", "5"))
BACKUP_STATE = {"running": False, "last": None, "error": ""}
BACKUP_LOCK = threading.Lock()

# Desktop entries: user files override system ones (XDG precedence).
APP_DIRS = [
    os.path.join(HOME, ".local/share/applications"),
    os.path.join(HOME, ".local/share/flatpak/exports/share/applications"),
    "/usr/local/share/applications",
    "/usr/share/applications",
    "/var/lib/flatpak/exports/share/applications",
]
ICON_ROOTS = [
    os.path.join(HOME, ".local/share/icons"),
    os.path.join(HOME, ".icons"),
    "/usr/local/share/icons",
    "/usr/share/icons",
    "/var/lib/flatpak/exports/share/icons",
    os.path.join(HOME, ".local/share/flatpak/exports/share/icons"),
]
ICON_INDEX = {"at": 0.0, "map": {}}
KEYBOARDS = ["us", "gb", "de", "fr", "es", "it", "pt", "nl", "se", "no", "dk", "fi",
             "pl", "cz", "ru", "tr", "ar", "fa", "ur", "he", "in", "jp", "kr", "cn", "br"]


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



# ---------------- desktop applications ----------------

def _parse_desktop(path: str) -> dict | None:
    entry: dict[str, str] = {}
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            in_entry = False
            for line in fh:
                line = line.rstrip("\n")
                if line.startswith("["):
                    in_entry = line.strip() == "[Desktop Entry]"
                    continue
                if not in_entry or "=" not in line or line.lstrip().startswith("#"):
                    continue
                key, value = line.split("=", 1)
                entry[key.strip()] = value.strip()
    except OSError:
        return None
    if entry.get("Type", "Application") != "Application":
        return None
    if entry.get("NoDisplay", "").lower() == "true" or entry.get("Hidden", "").lower() == "true":
        return None
    name = entry.get("Name", "").strip()
    exe = entry.get("Exec", "").strip()
    if not name or not exe:
        return None
    names = {"": name}
    comments = {"": entry.get("Comment", "")}
    for key, value in entry.items():
        if key.startswith("Name[") and key.endswith("]"):
            names[key[5:-1]] = value
        elif key.startswith("Comment[") and key.endswith("]"):
            comments[key[8:-1]] = value
    return {
        "name": name,
        "names": names,
        "comment": comments[""],
        "comments": comments,
        "icon": entry.get("Icon", ""),
        "exec": exe,
        "terminal": entry.get("Terminal", "").lower() == "true",
        "categories": [c for c in entry.get("Categories", "").split(";") if c],
        "path": entry.get("Path", ""),
        "startup_wm_class": entry.get("StartupWMClass", ""),
    }


def list_apps() -> list[dict]:
    seen: set[str] = set()
    apps: list[dict] = []
    for directory in APP_DIRS:
        try:
            files = sorted(os.listdir(directory))
        except OSError:
            continue
        for fn in files:
            if not fn.endswith(".desktop"):
                continue
            app_id = fn[:-8]
            if app_id in seen:
                continue
            parsed = _parse_desktop(os.path.join(directory, fn))
            if not parsed:
                continue
            seen.add(app_id)
            parsed["id"] = app_id
            apps.append(parsed)
    apps.sort(key=lambda a: a["name"].lower())
    return apps


def _icon_map() -> dict[str, str]:
    now = time.time()
    if ICON_INDEX["map"] and now - ICON_INDEX["at"] < 60:
        return ICON_INDEX["map"]
    mapping: dict[str, str] = {}
    for root in ICON_ROOTS:
        if not os.path.isdir(root):
            continue
        themes: list[str] = []
        for preferred in ("Fluent-dark", "hicolor"):
            p = os.path.join(root, preferred)
            if os.path.isdir(p):
                themes.append(p)
        try:
            for name in sorted(os.listdir(root)):
                p = os.path.join(root, name)
                if os.path.isdir(p) and p not in themes:
                    themes.append(p)
        except OSError:
            pass
        for theme in themes:
            for dirpath, _dirs, filenames in os.walk(theme):
                if os.path.basename(dirpath) != "apps":
                    continue
                for fn in filenames:
                    base, ext = os.path.splitext(fn)
                    if ext not in (".png", ".svg"):
                        continue
                    mapping.setdefault(base, os.path.join(dirpath, fn))
    try:
        for fn in os.listdir("/usr/share/pixmaps"):
            base, ext = os.path.splitext(fn)
            if ext in (".png", ".svg"):
                mapping.setdefault(base, os.path.join("/usr/share/pixmaps", fn))
    except OSError:
        pass
    ICON_INDEX["map"] = mapping
    ICON_INDEX["at"] = now
    return mapping


def find_icon(name: str, size: int = 48) -> str | None:
    if not name:
        return None
    if name.startswith("/"):
        return name if os.path.isfile(name) else None
    base = name
    for ext in (".png", ".svg", ".xpm"):
        if base.endswith(ext):
            base = base[:-4]
    return _icon_map().get(base)


def _desk_ids() -> tuple[int, int] | None:
    if os.geteuid() != 0:
        return None
    try:
        import pwd
        pw = pwd.getpwnam(DESK_USER)
        return pw.pw_uid, pw.pw_gid
    except (KeyError, ImportError):
        return None


def _desk_env(uid: int) -> dict:
    env = dict(os.environ)
    env.update({
        "HOME": HOME,
        "USER": DESK_USER,
        "LOGNAME": DESK_USER,
        "DISPLAY": DISPLAY,
        "XDG_RUNTIME_DIR": f"/run/user/{uid}",
        "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{uid}/bus",
        "XDG_SESSION_TYPE": "x11",
    })
    for key in ("DESK_BRIDGE_ACCEL", "DESK_BRIDGE_DEFAULT_DIR", "DESK_BRIDGE_PORT"):
        env.pop(key, None)
    return env


def _run_as_desktop(argv: list[str], extra_env: dict | None = None, timeout: float = 5.0):
    """Run a command as the desktop user when the bridge runs as root."""
    ids = _desk_ids()
    env = dict(os.environ)
    env["DISPLAY"] = DISPLAY
    if ids is not None:
        uid, _gid = ids
        env.update(_desk_env(uid))
    if extra_env:
        env.update(extra_env)
    if ids is not None:
        uid, gid = ids
        argv = ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups"] + argv
    try:
        return subprocess.run(argv, capture_output=True, timeout=timeout, env=env)
    except (OSError, subprocess.SubprocessError):
        return None


FIELD_CODES = {"%f", "%F", "%u", "%U", "%i", "%c", "%k", "%d", "%D", "%n", "%N", "%v", "%m"}


def _split_exec(exec_line: str) -> tuple[list[str], dict]:
    try:
        tokens = shlex.split(exec_line)
    except ValueError:
        tokens = exec_line.split()
    env_extra: dict[str, str] = {}
    args: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if i == 0 and tok == "env":
            i += 1
            while i < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[i]):
                key, value = tokens[i].split("=", 1)
                env_extra[key] = value
                i += 1
            continue
        if tok in FIELD_CODES:
            i += 1
            continue
        cleaned = tok
        for code in FIELD_CODES:
            cleaned = cleaned.replace(code, "")
        if cleaned or not tok.startswith("%"):
            args.append(cleaned)
        i += 1
    return args, env_extra


def launch_app(app_id: str) -> dict | None:
    app = next((a for a in list_apps() if a["id"] == app_id), None)
    if app is None:
        return None
    args, env_extra = _split_exec(app["exec"])
    if not args:
        return None
    if app["terminal"]:
        joined = " ".join(shlex.quote(a) for a in args)
        args = ["xfce4-terminal", "--command=" + joined]
    ids = _desk_ids()
    env = dict(os.environ)
    env["DISPLAY"] = DISPLAY
    if ids is not None:
        uid, gid = ids
        env.update(_desk_env(uid))
        env.update(env_extra)
        cmd = ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--init-groups", "env"]
        cmd += [f"{k}={v}" for k, v in env_extra.items()]
        cmd += args
    else:
        env.update(env_extra)
        cmd = args
    cwd = app.get("path") or HOME
    if not os.path.isdir(cwd):
        cwd = HOME
    try:
        proc = subprocess.Popen(
            cmd, cwd=cwd, env=env,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
        )
    except OSError as exc:
        return {"ok": False, "error": str(exc)}
    return {"ok": True, "pid": proc.pid, "id": app_id, "name": app["name"]}


# ---------------- system / setup wizard ----------------

def _state_path(name: str) -> str:
    return os.path.join(STATE_DIR, name)


def _read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_json(path: str, data: dict, mode: int = 0o644) -> None:
    directory = os.path.dirname(path)
    if directory:
        os.makedirs(directory, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=2)
    os.chmod(tmp, mode)
    os.replace(tmp, path)


def _os_release() -> dict:
    out: dict[str, str] = {}
    try:
        with open(OS_RELEASE, "r", encoding="utf-8") as fh:
            for line in fh:
                if "=" in line:
                    key, value = line.strip().split("=", 1)
                    out[key] = value.strip().strip('"')
    except OSError:
        pass
    return out


def _current_timezone() -> str:
    try:
        with open(ETC_TIMEZONE, "r", encoding="utf-8") as fh:
            tz = fh.read().strip()
            if tz:
                return tz
    except OSError:
        pass
    target = os.path.realpath(ETC_LOCALTIME)
    marker = "/zoneinfo/"
    if marker in target:
        return target.split(marker, 1)[1]
    return "UTC"


def _timezones() -> list[str]:
    zones: list[str] = []
    try:
        with open(os.path.join(ZONEINFO_DIR, "zone.tab"), "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("#") or not line.strip():
                    continue
                parts = line.split("\t")
                if len(parts) >= 3:
                    zones.append(parts[2].strip())
    except OSError:
        pass
    if not zones:
        zones = ["UTC", "Africa/Cairo", "Asia/Riyadh", "Asia/Dubai", "Europe/London",
                 "Europe/Paris", "America/New_York", "America/Los_Angeles"]
    return zones


def _current_keyboard() -> str:
    try:
        with open(ETC_KEYBOARD, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("XKBLAYOUT="):
                    return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return "us"


def _sandbox_mode() -> str:
    ids = _desk_ids()
    uid = ids[0] if ids else os.geteuid()
    try:
        with open(f"/run/user/{uid}/sandbox-mode", "r", encoding="utf-8") as fh:
            mode = fh.read().strip()
        if mode:
            return mode
    except OSError:
        pass
    try:
        res = subprocess.run(["unshare", "--user", "true"], capture_output=True, timeout=3)
        return "userns" if res.returncode == 0 else "none"
    except (OSError, subprocess.SubprocessError):
        return "unknown"


def _meminfo() -> dict:
    info: dict[str, int] = {}
    try:
        with open("/proc/meminfo", "r", encoding="utf-8") as fh:
            for line in fh:
                key, _, rest = line.partition(":")
                parts = rest.strip().split()
                if parts and parts[0].isdigit():
                    info[key] = int(parts[0]) * 1024
    except OSError:
        pass
    return info


def system_info() -> dict:
    osr = _os_release()
    ids = _desk_ids()
    uid = ids[0] if ids else os.geteuid()
    root = "/persist" if os.path.isdir("/persist") else "/"
    try:
        usage = shutil.disk_usage(root)
        disk = {"total": usage.total, "used": usage.used, "free": usage.free, "mount": root}
    except OSError:
        disk = {}
    mem = _meminfo()
    try:
        with open("/proc/uptime", "r", encoding="utf-8") as fh:
            uptime = float(fh.read().split()[0])
    except (OSError, ValueError, IndexError):
        uptime = 0.0
    try:
        with open("/system-init/.image_version", "r", encoding="utf-8") as fh:
            image_version = fh.read().strip()
    except OSError:
        image_version = ""
    flatpak = bool(shutil.which("flatpak")) and _sandbox_mode() != "none"
    return {
        "os": osr.get("PRETTY_NAME") or osr.get("NAME") or "Linux",
        "os_id": osr.get("ID", ""),
        "os_version": osr.get("VERSION_ID", ""),
        "kernel": os.uname().release,
        "arch": os.uname().machine,
        "hostname": socket.gethostname(),
        "user": DESK_USER,
        "uid": uid,
        "home": HOME,
        "timezone": _current_timezone(),
        "keyboard": _current_keyboard(),
        "sandbox": _sandbox_mode(),
        "flatpak": flatpak,
        "image": image_version,
        "disk": disk,
        "memory": {"total": mem.get("MemTotal", 0), "available": mem.get("MemAvailable", 0)},
        "uptime": uptime,
        "apps": len(list_apps()),
    }


def setup_status() -> dict:
    setup = _read_json(_state_path("setup.json"))
    return {
        "configured": bool(setup.get("configured")),
        "settings": {
            "language": setup.get("language", "en"),
            "timezone": _current_timezone(),
            "keyboard": _current_keyboard(),
            "hostname": socket.gethostname(),
        },
        "timezones": _timezones(),
        "keyboards": KEYBOARDS,
        "system": system_info(),
    }


def apply_setup(data: dict) -> dict:
    changes: dict = {}
    errors: list[str] = []

    language = data.get("language")
    if isinstance(language, str) and language in ("en", "ar"):
        changes["language"] = language

    tz = data.get("timezone")
    if isinstance(tz, str) and tz in _timezones():
        target = os.path.join(ZONEINFO_DIR, tz)
        if os.path.isfile(target):
            try:
                with open(ETC_TIMEZONE, "w", encoding="utf-8") as fh:
                    fh.write(tz + "\n")
                tmp = ETC_LOCALTIME + ".tmp"
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                os.symlink(target, tmp)
                os.replace(tmp, ETC_LOCALTIME)
                changes["timezone"] = tz
            except OSError as exc:
                errors.append(f"timezone: {exc}")

    keyboard = data.get("keyboard")
    if isinstance(keyboard, str) and re.match(r"^[a-z0-9,_-]{2,40}$", keyboard):
        try:
            os.makedirs(os.path.dirname(ETC_KEYBOARD), exist_ok=True)
            with open(ETC_KEYBOARD, "w", encoding="utf-8") as fh:
                fh.write(f'XKBLAYOUT="{keyboard}"\n')
            changes["keyboard"] = keyboard
            _run_as_desktop(["setxkbmap", "-layout", keyboard])
        except OSError as exc:
            errors.append(f"keyboard: {exc}")

    hostname = data.get("hostname")
    if isinstance(hostname, str) and re.match(r"^[a-zA-Z0-9]([a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$", hostname):
        try:
            with open(ETC_HOSTNAME, "w", encoding="utf-8") as fh:
                fh.write(hostname + "\n")
            subprocess.run(["hostname", hostname], capture_output=True, timeout=3)
            changes["hostname"] = hostname
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"hostname: {exc}")

    setup = _read_json(_state_path("setup.json"))
    setup.update(changes)
    setup["configured"] = True
    setup["updated_at"] = int(time.time())
    _write_json(_state_path("setup.json"), setup)
    result = {"ok": not errors, "changes": changes, "settings": setup_status()["settings"]}
    if errors:
        result["errors"] = errors
    return result


def _hash_password(password: str, iterations: int = 200_000) -> str:
    salt = secrets.token_hex(8)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), iterations)
    return f"pbkdf2_sha256${iterations}${salt}${dk.hex()}"


def _verify_current_password(candidate: str) -> bool:
    data = _read_json(AUTH_JSON)
    hashed = str(data.get("password_hash") or "")
    if hashed:
        try:
            algo, iters, salt, expected = hashed.split("$", 3)
            if algo != "pbkdf2_sha256":
                return False
            dk = hashlib.pbkdf2_hmac("sha256", candidate.encode("utf-8"), salt.encode("utf-8"), int(iters))
            return hmac.compare_digest(dk.hex(), expected)
        except (ValueError, TypeError):
            return False
    plain = str(data.get("password") or "")
    return bool(plain) and hmac.compare_digest(candidate, plain)


def change_password(current: str, new: str) -> tuple[int, dict]:
    if not isinstance(current, str) or not isinstance(new, str):
        return 400, {"ok": False, "error": "bad_request"}
    if len(new) < 4:
        return 400, {"ok": False, "error": "weak_password"}
    if len(new) > 256:
        return 400, {"ok": False, "error": "too_long"}
    if not _verify_current_password(current):
        return 403, {"ok": False, "error": "wrong_password"}
    hashed = _hash_password(new)
    try:
        _write_json(_state_path("auth.json"), {"password_hash": hashed}, 0o600)
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc)}
    data = _read_json(AUTH_JSON)
    data.pop("password", None)
    data["password_hash"] = hashed
    if "cookie_secret" not in data:
        data["cookie_secret"] = secrets.token_hex(32)
    try:
        _write_json(AUTH_JSON, data, 0o600)
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc)}
    return 200, {"ok": True}


# ---------------- home backups ----------------

def list_backups() -> list[dict]:
    items: list[dict] = []
    try:
        names = sorted(os.listdir(BACKUP_DIR), reverse=True)
    except OSError:
        return items
    for fn in names:
        if not (fn.endswith(".tar.zst") or fn.endswith(".tar.gz")):
            continue
        full = os.path.join(BACKUP_DIR, fn)
        try:
            st = os.stat(full)
        except OSError:
            continue
        items.append({"name": fn, "size": st.st_size, "mtime": st.st_mtime})
    return items


def backup_status() -> dict:
    return {
        "dir": BACKUP_DIR,
        "running": BACKUP_STATE["running"],
        "last": BACKUP_STATE["last"],
        "error": BACKUP_STATE["error"],
        "keep": BACKUP_KEEP,
        "items": list_backups(),
    }


def start_backup() -> tuple[int, dict]:
    with BACKUP_LOCK:
        if BACKUP_STATE["running"]:
            return 409, {"ok": False, "error": "running"}
        BACKUP_STATE["running"] = True
        BACKUP_STATE["error"] = ""

    def _work() -> None:
        try:
            os.makedirs(BACKUP_DIR, exist_ok=True)
            stamp = time.strftime("%Y%m%d-%H%M%S")
            has_zstd = bool(shutil.which("zstd"))
            ext = ".tar.zst" if has_zstd else ".tar.gz"
            out = os.path.join(BACKUP_DIR, f"home-{stamp}{ext}")
            tmp = out + ".part"
            cmd = ["tar", "-C", "/"]
            if has_zstd:
                cmd += ["--zstd"]
            else:
                cmd += ["-z"]
            cmd += [
                "--exclude=home/*/.cache",
                "--exclude=home/*/.local/share/Trash",
                "--exclude=home/*/.config/chromium/*/Cache",
                "--exclude=home/*/.config/google-chrome/*/Cache",
                "-cf", tmp, BACKUP_SOURCE,
            ]
            res = subprocess.run(cmd, capture_output=True, timeout=3600)
            if res.returncode != 0:
                raise RuntimeError((res.stderr or b"tar failed").decode("utf-8", "replace")[:300])
            os.replace(tmp, out)
            BACKUP_STATE["last"] = {"name": os.path.basename(out), "size": os.path.getsize(out), "at": int(time.time())}
            items = list_backups()
            for old in items[BACKUP_KEEP:]:
                try:
                    os.unlink(os.path.join(BACKUP_DIR, old["name"]))
                except OSError:
                    pass
        except Exception as exc:  # noqa: BLE001 - report through status
            BACKUP_STATE["error"] = str(exc)
            try:
                if "tmp" in locals() and os.path.exists(tmp):
                    os.unlink(tmp)
            except OSError:
                pass
        finally:
            with BACKUP_LOCK:
                BACKUP_STATE["running"] = False

    threading.Thread(target=_work, daemon=True).start()
    return 200, {"ok": True, "started": True}


def delete_backup(name: str) -> tuple[int, dict]:
    if not name or "/" in name or name.startswith(".") or not (name.endswith(".tar.zst") or name.endswith(".tar.gz")):
        return 400, {"ok": False, "error": "bad_name"}
    target = os.path.join(BACKUP_DIR, name)
    if not os.path.isfile(target):
        return 404, {"ok": False, "error": "not_found"}
    try:
        os.unlink(target)
    except OSError as exc:
        return 500, {"ok": False, "error": str(exc)}
    return 200, {"ok": True}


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

        if path == "/apps":
            self._json(200, {"apps": list_apps()})
            return

        if path == "/apps/icon":
            name = (query.get("name") or [""])[0]
            try:
                size = int((query.get("size") or ["48"])[0])
            except ValueError:
                size = 48
            icon = find_icon(name, max(16, min(256, size)))
            if not icon:
                self._json(404, {"error": "no_icon"})
                return
            try:
                with open(icon, "rb") as fh:
                    data = fh.read()
            except OSError:
                self._json(404, {"error": "no_icon"})
                return
            ctype = "image/svg+xml" if icon.endswith(".svg") else "image/png"
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=3600")
            self.end_headers()
            try:
                self.wfile.write(data)
            except OSError:
                pass
            return

        if path == "/setup/status":
            self._json(200, setup_status())
            return

        if path == "/system/info":
            self._json(200, system_info())
            return

        if path == "/backup":
            self._json(200, backup_status())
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

        if path == "/apps/launch":
            data = self._read_json()
            app_id = str(data.get("id") or "")
            result = launch_app(app_id) if app_id else None
            if result is None:
                self._json(404, {"ok": False, "error": "no_such_app"})
                return
            self._json(200 if result.get("ok") else 500, result)
            return

        if path == "/setup/apply":
            data = self._read_json()
            result = apply_setup(data)
            self._json(200 if result.get("ok") else 500, result)
            return

        if path == "/setup/password":
            data = self._read_json()
            code, result = change_password(data.get("current"), data.get("new"))
            self._json(code, result)
            return

        if path == "/backup":
            data = self._read_json()
            if data.get("action") == "create":
                code, result = start_backup()
                self._json(code, result)
            else:
                self._json(400, {"ok": False, "error": "bad_action"})
            return

        if path == "/backup/delete":
            data = self._read_json()
            code, result = delete_backup(str(data.get("name") or ""))
            self._json(code, result)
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
