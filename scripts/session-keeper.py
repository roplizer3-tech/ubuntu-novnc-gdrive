#!/usr/bin/env python3
"""Save and restore the live desktop session across container restarts.

The filesystem already lives on /persist (packages, configs, files survive).
This daemon adds the running state: it snapshots the windows open on the X
display (command line, working directory, geometry, workspace) plus the active
systemd units into /persist/session, and on the next boot relaunches them.

Browsers reopen their own tabs: Chromium is relaunched with
--restore-last-session and its profile lives in the desktop user's home
(persisted on /persist).

Modes:
  --daemon    snapshot every few seconds (and on SIGTERM)
  --snapshot  write one snapshot now
  --restore   wait for the window manager, then relaunch saved apps/units
  --status    print a summary of the saved snapshot
"""

from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import sys
import time

SESSION_DIR = os.environ.get("SESSION_DIR", "/persist/session")
SNAPSHOT_PATH = os.path.join(SESSION_DIR, "session.json")
DISPLAY = os.environ.get("DISPLAY", ":1")
WMCTRL = os.environ.get("WMCTRL_BIN", "wmctrl")
SYSTEMCTL = "/system-init/bin/systemctl"
DESK_USER = os.environ.get("DESK_USER", "")
PIDFILE = "/run/session-keeper.pid"
RESTORE_FLAG = "/run/session-restore-done"
SNAPSHOT_INTERVAL = float(os.environ.get("SESSION_SNAPSHOT_INTERVAL", "5"))
GEOMETRY_TIMEOUT = float(os.environ.get("SESSION_GEOMETRY_TIMEOUT", "12"))

# Desktop-session infrastructure that must never be "restored" as an app.
SKIP_BASENAMES = {
    "xfwm4", "xfce4-session", "xfce4-panel", "xfdesktop", "xfce4-notifyd",
    "xfsettingsd", "xfconfd", "xfce4-power-manager", "xfce4-screensaver",
    "picom", "gnome-keyring-daemon", "dbus-launch", "dbus-daemon",
    "ui-guard.py", "vdesk-agent", "session-keeper.py", "Xvfb",
}
CHROMIUM_BINS = {
    "chromium", "chromium-browser", "google-chrome", "google-chrome-stable",
    "brave-browser", "microsoft-edge",
}
TERMINAL_BINS = {
    "xfce4-terminal", "xterm", "qterminal", "lxterminal", "gnome-terminal",
    "konsole", "alacritty", "kitty",
}
KEEP_ENV = (
    "DISPLAY", "XAUTHORITY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS",
    "HOME", "USER", "LANG", "LC_ALL", "XDG_CURRENT_DESKTOP", "XDG_SESSION_TYPE",
)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def log(message: str) -> None:
    try:
        os.makedirs(SESSION_DIR, exist_ok=True)
        with open(os.path.join(SESSION_DIR, "session-keeper.log"), "a", encoding="utf-8") as fh:
            fh.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}\n")
    except OSError:
        pass


def _env(display: str | None = None) -> dict:
    env = dict(os.environ)
    env["DISPLAY"] = display or os.environ.get("DISPLAY", DISPLAY)
    env.setdefault("XDG_RUNTIME_DIR", "/run/user/1000")
    # Match the session's sandbox capability so relaunched Electron apps start
    # exactly like they do from the desktop menu.
    try:
        mode_file = os.path.join(env["XDG_RUNTIME_DIR"], "sandbox-mode")
        with open(mode_file, "r", encoding="utf-8") as fh:
            if fh.read().strip() == "none":
                env["ELECTRON_DISABLE_SANDBOX"] = "1"
    except OSError:
        pass
    return env


def _can_access(path: str, uid: int, gids: list[int]) -> bool:
    """True when uid/gids can traverse and stat every component of path."""
    if uid == 0:
        return True
    cur = "/"
    for part in os.path.abspath(path).split("/")[1:]:
        cur = os.path.join(cur, part)
        try:
            st = os.stat(cur)
        except OSError:
            return False
        mode = st.st_mode
        if st.st_uid == uid:
            ok = mode & 0o100
        elif st.st_gid in gids:
            ok = mode & 0o010
        else:
            ok = mode & 0o001
        if not ok:
            return False
    return True


def _desk_ids() -> tuple[int, int, list[int]] | None:
    """uid/gid/groups of the desktop user when the keeper runs as root."""
    if not DESK_USER:
        return None
    try:
        import pwd
        import grp
        pw = pwd.getpwnam(DESK_USER)
        gids = {pw.pw_gid}
        for g in grp.getgrall():
            if DESK_USER in g.gr_mem:
                gids.add(g.gr_gid)
        return pw.pw_uid, pw.pw_gid, sorted(gids)
    except (KeyError, ImportError):
        return None


def _run(cmd: list[str], timeout: float = 5.0, env: dict | None = None) -> tuple[int, str]:
    try:
        res = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout,
            env=env or _env(),
        )
        return res.returncode, res.stdout or ""
    except (OSError, subprocess.SubprocessError):
        return 1, ""


def _read_proc_cmdline(pid: int) -> list[str]:
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as fh:
            raw = fh.read()
    except OSError:
        return []
    return [part.decode("utf-8", "replace") for part in raw.split(b"\0") if part]


def _read_proc_cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def _read_proc_env(pid: int) -> dict:
    try:
        with open(f"/proc/{pid}/environ", "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}
    out = {}
    for item in raw.split(b"\0"):
        if b"=" not in item:
            continue
        key, _, val = item.partition(b"=")
        k = key.decode("utf-8", "replace")
        if k in KEEP_ENV:
            out[k] = val.decode("utf-8", "replace")
    return out


def _all_pids() -> list[int]:
    pids = []
    try:
        for name in os.listdir("/proc"):
            if name.isdigit():
                pids.append(int(name))
    except OSError:
        pass
    return pids


def _ppid_of(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8", errors="replace") as fh:
            data = fh.read()
        rest = data[data.rfind(")") + 2:].split()
        return int(rest[1])
    except (OSError, ValueError, IndexError):
        return 0


def _descendants(pid: int) -> set[int]:
    children: dict[int, list[int]] = {}
    for p in _all_pids():
        children.setdefault(_ppid_of(p), []).append(p)
    out: set[int] = set()
    stack = [pid]
    while stack:
        cur = stack.pop()
        for child in children.get(cur, []):
            if child not in out:
                out.add(child)
                stack.append(child)
    return out


def _basename(cmd: str) -> str:
    return os.path.basename(cmd)


def _is_skipped(cmdline: list[str]) -> bool:
    if not cmdline:
        return True
    base = _basename(cmdline[0])
    if base in SKIP_BASENAMES:
        return True
    joined = " ".join(cmdline)
    if "/system-init/" in joined:
        return True
    return False


# ---------------------------------------------------------------------------
# window enumeration (wmctrl -l -G -p)
# ---------------------------------------------------------------------------

def parse_wmctrl(text: str) -> list[dict]:
    """Parse `wmctrl -l -G -p` output into window dicts.

    wmctrl prints: <id> <desktop> <pid> <x> <y> <w> <h> <host> <title...>
    """
    windows: list[dict] = []
    for line in text.splitlines():
        line = line.rstrip("\n")
        if not line.strip():
            continue
        parts = line.split(None, 8)
        if len(parts) < 8:
            continue
        wid, desktop, pid, x, y, w, h = parts[:7]
        try:
            entry = {
                "id": wid,
                "desktop": int(desktop),
                "pid": int(pid),
                "x": int(x), "y": int(y), "w": int(w), "h": int(h),
                "host": parts[7] if len(parts) > 7 else "",
                "title": parts[8] if len(parts) > 8 else "",
            }
        except ValueError:
            continue
        if entry["pid"] <= 0:
            continue
        windows.append(entry)
    return windows


def list_windows(display: str | None = None) -> list[dict] | None:
    rc, out = _run([WMCTRL, "-l", "-G", "-p"], timeout=5, env=_env(display))
    if rc != 0:
        return None
    return parse_wmctrl(out)


def collect_windows(display: str | None = None) -> list[dict] | None:
    """Snapshot the user applications that currently own a window.

    Returns None when the window manager cannot be queried (X shutting down),
    so callers keep the previous snapshot instead of saving an empty one.
    """
    wins = list_windows(display)
    if wins is None:
        return None
    entries: dict[int, dict] = {}
    for win in wins:
        pid = win.get("pid", 0)
        if pid <= 1 or pid in entries:
            continue
        cmdline = _read_proc_cmdline(pid)
        if _is_skipped(cmdline):
            continue
        entries[pid] = {
            "pid": pid,
            "cmdline": cmdline,
            "cwd": _read_proc_cwd(pid),
            "env": _read_proc_env(pid),
            "desktop": win["desktop"],
            "x": win["x"], "y": win["y"], "w": win["w"], "h": win["h"],
            "title": win.get("title", ""),
        }
    return list(entries.values())


# ---------------------------------------------------------------------------
# systemd units (enabled units already start via entrypoint; this covers
# units that were started manually and not enabled)
# ---------------------------------------------------------------------------

def _load_shim():
    lib = "/system-init/lib"
    if lib not in sys.path:
        sys.path.insert(0, lib)
    try:
        import systemd_shim as shim  # type: ignore
        return shim
    except Exception:
        return None


def collect_units() -> list[dict]:
    shim = _load_shim()
    if shim is None:
        return []
    out: list[dict] = []
    for user_mode in (False, True):
        try:
            units = shim.list_all_units(user_mode=user_mode, home=os.environ.get("HOME", "/root"))
        except Exception:
            continue
        for unit in units:
            try:
                active, _pid, _st = shim.is_unit_active(unit, user_mode=user_mode)
            except Exception:
                continue
            if active:
                out.append({"unit": unit, "user": user_mode})
    return out


def unit_is_active(unit: str, user_mode: bool) -> bool:
    shim = _load_shim()
    if shim is not None:
        try:
            active, _pid, _st = shim.is_unit_active(unit, user_mode=user_mode)
            return bool(active)
        except Exception:
            return False
    cmd = [SYSTEMCTL] + (["--user"] if user_mode else []) + ["is-active", unit]
    rc, out = _run(cmd, timeout=5)
    return rc == 0 and "active" in out


def start_unit(unit: str, user_mode: bool) -> None:
    cmd = [SYSTEMCTL] + (["--user"] if user_mode else []) + ["start", unit]
    try:
        subprocess.run(
            cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        pass


def unit_is_enabled(unit: str, user_mode: bool) -> bool:
    shim = _load_shim()
    if shim is not None:
        try:
            return bool(shim.is_unit_enabled(unit, user_mode=user_mode, home=os.environ.get("HOME", "/root")))
        except Exception:
            return False
    cmd = [SYSTEMCTL] + (["--user"] if user_mode else []) + ["is-enabled", unit]
    rc, out = _run(cmd, timeout=5)
    return rc == 0 and "enabled" in out


# ---------------------------------------------------------------------------
# snapshot / restore
# ---------------------------------------------------------------------------

def write_snapshot(data: dict) -> None:
    os.makedirs(SESSION_DIR, exist_ok=True)
    tmp = SNAPSHOT_PATH + f".tmp.{os.getpid()}"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False, indent=1)
    os.replace(tmp, SNAPSHOT_PATH)


def snapshot(display: str | None = None) -> dict:
    windows = collect_windows(display)
    if windows is None:
        log("snapshot: window manager unavailable; keeping previous snapshot")
        return load_snapshot() or {}
    data = {
        "version": 1,
        "saved_at": time.time(),
        "windows": windows,
        "units": collect_units(),
    }
    write_snapshot(data)
    return data


def load_snapshot() -> dict | None:
    try:
        with open(SNAPSHOT_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def build_restore_cmd(entry: dict) -> list[str]:
    """Return the command line used to relaunch a saved window entry."""
    raw = list(entry.get("cmdline") or [])
    if not raw:
        return []
    # Drop session-manager client ids from the previous boot (stale).
    cmd: list[str] = []
    skip_next = False
    for arg in raw:
        if skip_next:
            skip_next = False
            continue
        if arg == "--sm-client-id":
            skip_next = True
            continue
        if arg.startswith("--sm-client-id="):
            continue
        cmd.append(arg)
    if not cmd:
        return []
    base = _basename(cmd[0])
    if base in CHROMIUM_BINS and "--restore-last-session" not in cmd:
        cmd.append("--restore-last-session")
    cwd = entry.get("cwd") or ""
    if base in TERMINAL_BINS and cwd and os.path.isdir(cwd):
        if not any(arg.startswith("--working-directory") for arg in cmd):
            cmd.append(f"--working-directory={cwd}")
    return cmd


def _is_running(cmdline: list[str]) -> bool:
    target = " ".join(cmdline)
    for pid in _all_pids():
        if pid == os.getpid():
            continue
        if " ".join(_read_proc_cmdline(pid)) == target:
            return True
    return False


def wait_for_wm(timeout: float = 90.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        rc, _ = _run([WMCTRL, "-m"], timeout=3)
        if rc == 0:
            return True
        time.sleep(1.0)
    return False


def apply_geometry(pid: int, entry: dict, timeout: float = 12.0) -> bool:
    """Move the window created by `pid` to its saved geometry/workspace."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        family = {pid} | _descendants(pid)
        wins = list_windows() or []
        for win in wins:
            if win.get("pid") not in family:
                continue
            wid = win["id"]
            if entry.get("desktop", -1) >= 0:
                _run([WMCTRL, "-i", "-r", wid, "-t", str(entry["desktop"])], timeout=3)
            geo = f"0,{entry.get('x', 0)},{entry.get('y', 0)},{entry.get('w', 800)},{entry.get('h', 600)}"
            _run([WMCTRL, "-i", "-r", wid, "-e", geo], timeout=3)
            return True
        time.sleep(0.3)
    return False


def _log_signal(signum, _frame):  # noqa: ANN001
    log(f"restore: got signal {signum}")


def restore(display: str | None = None) -> int:
    for sig in (signal.SIGHUP, signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, _log_signal)
        except (OSError, ValueError):
            pass
    try:
        return _restore(display)
    except Exception as exc:  # pragma: no cover - defensive
        import traceback
        log(f"restore: crashed: {exc}\n{traceback.format_exc()}")
        return 1
    finally:
        try:
            with open(RESTORE_FLAG, "w", encoding="utf-8") as fh:
                fh.write(str(time.time()))
        except OSError:
            pass


def _restore(display: str | None = None) -> int:
    data = load_snapshot()
    if not data:
        log("restore: no snapshot")
        return 0
    log(f"restore: waiting for WM (display={os.environ.get('DISPLAY', DISPLAY)})")
    if not wait_for_wm(90.0):
        log("restore: window manager did not appear")
        return 1
    log(f"restore: window manager ready (pid={os.getpid()}, "
        f"windows={len(data.get('windows', []))}, units={len(data.get('units', []))})")

    # 1) restart services that were running but not enabled (enabled units
    #    are started by the entrypoint on every boot).
    for item in data.get("units", []):
        unit = item.get("unit")
        user_mode = bool(item.get("user"))
        if not unit:
            continue
        if unit_is_enabled(unit, user_mode):
            continue
        if not unit_is_active(unit, user_mode):
            log(f"restore: starting unit {unit} (user={user_mode})")
            start_unit(unit, user_mode)
    log("restore: units done")

    # 2) relaunch user applications (skipping anything already running)
    env_base = _env(display)
    for entry in data.get("windows", []):
        cmd = build_restore_cmd(entry)
        if not cmd:
            log(f"restore: empty cmdline for entry {entry.get('title')!r}")
            continue
        exe = cmd[0]
        if os.path.sep not in exe:
            if shutil.which(exe, path=env_base.get("PATH")) is None:
                log(f"restore: executable not found in PATH: {exe} (PATH={env_base.get('PATH')})")
                continue
        elif not os.path.exists(exe):
            log(f"restore: executable missing: {exe}")
            continue
        log(f"restore: launching {' '.join(cmd)}")
        if _is_running(cmd):
            log(f"restore: already running: {' '.join(cmd)}")
            continue
        env = dict(env_base)
        for key, val in (entry.get("env") or {}).items():
            # Current session env wins (DISPLAY/DBUS address are new each boot);
            # only carry over variables the new session does not define.
            if key in KEEP_ENV and key not in env:
                env[key] = val
        cwd = entry.get("cwd") or None
        if cwd and not os.path.isdir(cwd):
            cwd = None
        ids = _desk_ids()
        if ids is not None:
            uid, gid, gids = ids
            home = os.environ.get("HOME", "/home/" + DESK_USER)
            if cwd and not _can_access(cwd, uid, gids):
                # Old root-only cwd (e.g. /root after the v9 user switch):
                # relaunch in the desktop home instead of failing.
                cwd = None
                cmd = [
                    f"--working-directory={home}" if a.startswith("--working-directory") else a
                    for a in cmd
                ]
        try:
            if ids is not None:
                uid, gid, gids = ids
                proc = subprocess.Popen(
                    cmd, cwd=cwd, env=env, user=uid, group=gid, extra_groups=gids,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True,
                )
            else:
                proc = subprocess.Popen(
                    cmd, cwd=cwd, env=env,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True,
                )
        except OSError as exc:
            log(f"restore: launch failed {' '.join(cmd)}: {exc}")
            continue
        ok = apply_geometry(proc.pid, entry, timeout=GEOMETRY_TIMEOUT)
        log(f"restore: launched {' '.join(cmd)} pid={proc.pid} geometry={'ok' if ok else 'timeout'}")
    return 0


# ---------------------------------------------------------------------------
# daemon
# ---------------------------------------------------------------------------

def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def run_daemon() -> int:
    try:
        if os.path.exists(PIDFILE):
            with open(PIDFILE, "r", encoding="utf-8") as fh:
                old = int(fh.read().strip() or "0")
            if old and old != os.getpid() and _pid_alive(old):
                return 0
    except (OSError, ValueError):
        pass
    try:
        with open(PIDFILE, "w", encoding="utf-8") as fh:
            fh.write(str(os.getpid()))
    except OSError:
        pass

    stopping = False

    def _stop(_signum, _frame):  # noqa: ANN001, ARG001
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    # Wait for --restore to finish (it runs at session start) so the first
    # snapshot never overwrites the saved session with an empty window list.
    # Only a flag written during this boot counts (docker restart keeps /run).
    started_at = time.time()
    deadline = started_at + 90.0
    while not stopping and time.time() < deadline:
        try:
            if os.path.exists(RESTORE_FLAG) and os.path.getmtime(RESTORE_FLAG) >= started_at - 1.0:
                break
        except OSError:
            pass
        time.sleep(0.2)

    while not stopping:
        try:
            snapshot()
        except Exception:
            pass
        # sleep in small slices so SIGTERM is handled promptly
        for _ in range(int(max(1, SNAPSHOT_INTERVAL * 10))):
            if stopping:
                break
            time.sleep(0.1)
    try:
        os.unlink(PIDFILE)
    except OSError:
        pass
    return 0


def status() -> int:
    data = load_snapshot()
    if not data:
        print("no saved session")
        return 1
    print(f"saved_at: {data.get('saved_at')}")
    print(f"windows: {len(data.get('windows', []))}")
    for w in data.get("windows", []):
        print("  -", " ".join(w.get("cmdline", []))[:100],
              f"[{w.get('w')}x{w.get('h')}+{w.get('x')}+{w.get('y')} ws={w.get('desktop')}]")
    print(f"units: {len(data.get('units', []))}")
    for u in data.get("units", []):
        print("  -", ("user " if u.get("user") else "system ") + str(u.get("unit")))
    return 0


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "--daemon"
    if mode == "--daemon":
        return run_daemon()
    if mode == "--snapshot":
        data = snapshot()
        print(f"snapshot: {len(data['windows'])} window(s), {len(data['units'])} unit(s)")
        return 0
    if mode == "--restore":
        return restore()
    if mode == "--status":
        return status()
    print(f"usage: {argv[0]} [--daemon|--snapshot|--restore|--status]", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
