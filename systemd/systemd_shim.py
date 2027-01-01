#!/usr/bin/env python3
"""Lightweight systemd --user + D-Bus property simulator for container environments."""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import subprocess
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

SYSTEMD_VERSION = "255.4-kali"
STATE_DIR = "/run/systemd-user-pids"
LOG_DIR = "/var/log/systemd-user"


def ensure_dirs(home: Optional[str] = None) -> None:
    os.makedirs(STATE_DIR, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    if home:
        os.makedirs(os.path.join(home, ".config", "systemd", "user", "default.target.wants"), exist_ok=True)


def resolve_home(machine_user: Optional[str] = None) -> str:
    if machine_user:
        user = machine_user.rstrip("@")
        if user == "root" or user == "0":
            return "/root"
        candidate = os.path.join("/home", user)
        if os.path.isdir(candidate):
            return candidate
    return os.environ.get("HOME") or "/root"


def unit_search_paths(user_mode: bool = True, home: Optional[str] = None) -> List[str]:
    if user_mode:
        h = home or resolve_home()
        return [
            os.path.join(h, ".config", "systemd", "user"),
            "/etc/systemd/user",
            "/usr/local/lib/systemd/user",
            "/usr/lib/systemd/user",
            "/lib/systemd/user",
        ]
    return [
        "/etc/systemd/system",
        "/usr/local/lib/systemd/system",
        "/usr/lib/systemd/system",
        "/lib/systemd/system",
    ]


def normalize_unit_name(unit: str) -> str:
    unit = unit.strip()
    if "." not in unit:
        return f"{unit}.service"
    return unit


def escape_unit_name(name: str) -> str:
    out: List[str] = []
    for ch in name:
        if ch.isalnum():
            out.append(ch)
        else:
            out.append(f"_{ord(ch):02x}")
    return "".join(out)


def unescape_unit_name(escaped: str) -> str:
    return re.sub(r"_([0-9a-fA-F]{2})", lambda m: chr(int(m.group(1), 16)), escaped)


def unit_object_path(unit: str) -> str:
    return f"/org/freedesktop/systemd1/unit/{escape_unit_name(unit)}"


def unit_from_object_path(obj_path: str) -> Optional[str]:
    prefix = "/org/freedesktop/systemd1/unit/"
    if not obj_path.startswith(prefix):
        return None
    tail = obj_path[len(prefix):]
    if not tail:
        return None
    return unescape_unit_name(tail)


def find_unit_file(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Optional[str]:
    unit = normalize_unit_name(unit)
    for d in unit_search_paths(user_mode=user_mode, home=home):
        path = os.path.join(d, unit)
        if os.path.isfile(path):
            return path
    return None


def is_unit_masked(unit: str, user_mode: bool = True, home: Optional[str] = None) -> bool:
    """A masked unit is a symlink to /dev/null in the unit directory."""
    unit = normalize_unit_name(unit)
    if user_mode:
        base = os.path.join(home or resolve_home(), ".config", "systemd", "user")
    else:
        base = "/etc/systemd/system"
    path = os.path.join(base, unit)
    try:
        return os.path.islink(path) and os.readlink(path) == "/dev/null"
    except OSError:
        return False


def find_dropins(unit: str, user_mode: bool = True, home: Optional[str] = None) -> List[str]:
    unit = normalize_unit_name(unit)
    dropins: Dict[str, str] = {}
    for d in reversed(unit_search_paths(user_mode=user_mode, home=home)):
        ddir = os.path.join(d, f"{unit}.d")
        if os.path.isdir(ddir):
            for fname in sorted(os.listdir(ddir)):
                if fname.endswith(".conf"):
                    fpath = os.path.join(ddir, fname)
                    if os.path.isfile(fpath):
                        dropins[fname] = fpath
    return [dropins[k] for k in sorted(dropins.keys())]


def _parse_ini_lines(path: str) -> List[Tuple[str, str, str]]:
    entries: List[Tuple[str, str, str]] = []
    section = ""
    pending = ""
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw_line in f:
            line = raw_line.rstrip("\r\n")
            stripped = line.strip()
            if not pending and (not stripped or stripped.startswith("#") or stripped.startswith(";")):
                continue
            if line.endswith("\\"):
                pending += line[:-1] + " "
                continue
            if pending:
                line = pending + line.lstrip()
                pending = ""
                stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                section = stripped[1:-1].strip()
                continue
            if "=" in line:
                k, v = line.split("=", 1)
                entries.append((section, k.strip(), v.strip()))
    return entries


def _strip_exec_prefix(cmd: str) -> str:
    # Systemd accepts leading modifiers -, @, +, !, !!
    i = 0
    while i < len(cmd) and cmd[i] in "-@+!:":
        i += 1
    return cmd[i:].strip()


def _parse_env_assignments(val: str) -> List[str]:
    try:
        tokens = shlex.split(val)
    except ValueError:
        tokens = [val]
    return [t for t in tokens if "=" in t]


def parse_duration_usec(val: str, default_usec: int) -> int:
    s = val.strip().lower()
    if not s:
        return default_usec
    if s == "infinity":
        return (1 << 64) - 1
    if s.isdigit():
        return int(s) * 1_000_000
    total_usec = 0
    matches = re.findall(r"(\d+(?:\.\d+)?)\s*(usec|us|msec|ms|sec|s|min|m|hr|h)?", s)
    matched_any = False
    for num_str, unit in matches:
        if not num_str:
            continue
        matched_any = True
        num = float(num_str)
        if unit in ("us", "usec"):
            total_usec += int(num)
        elif unit in ("ms", "msec"):
            total_usec += int(num * 1_000)
        elif unit in ("", "s", "sec"):
            total_usec += int(num * 1_000_000)
        elif unit in ("m", "min"):
            total_usec += int(num * 60 * 1_000_000)
        elif unit in ("h", "hr"):
            total_usec += int(num * 3600 * 1_000_000)
    return total_usec if matched_any else default_usec


def format_usec(usec: int) -> str:
    if usec <= 0:
        return "0"
    if usec >= (1 << 63):
        return "infinity"
    if usec < 1_000_000:
        if usec % 1000 == 0:
            return f"{usec // 1000}ms"
        return f"{usec}us"
    secs, rem_usec = divmod(usec, 1_000_000)
    if rem_usec:
        return f"{secs}s"
    mins, rem_secs = divmod(secs, 60)
    hrs, rem_mins = divmod(mins, 60)
    parts: List[str] = []
    if hrs:
        parts.append(f"{hrs}h")
    if rem_mins:
        parts.append(f"{rem_mins}min")
    if rem_secs:
        parts.append(f"{rem_secs}s")
    return " ".join(parts) if parts else "0"


def load_unit_config(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Optional[Dict[str, Any]]:
    unit = normalize_unit_name(unit)
    frag = find_unit_file(unit, user_mode=user_mode, home=home)
    if not frag:
        return None
    dropins = find_dropins(unit, user_mode=user_mode, home=home)
    cfg: Dict[str, Any] = {
        "id": unit,
        "fragment_path": frag,
        "dropin_paths": dropins,
        "description": unit,
        "type": "simple",
        "restart": "no",
        "kill_mode": "control-group",
        "user": "",
        "group": "",
        "working_directory": "",
        "remain_after_exit": False,
        "environment": [],
        "environment_files": [],
        "exec_start_pre": [],
        "exec_start": [],
        "wanted_by": ["default.target" if user_mode else "multi-user.target"],
        "after": [],
        "wants": [],
        "start_limit_burst": 5,
        "start_limit_interval_usec": 10_000_000,
        "restart_usec": 100_000,
        "timeout_stop_usec": 90_000_000,
        "timeout_start_usec": 90_000_000,
        "delegate": False,
        "delegate_subgroup": "",
        "oom_policy": "stop",
        # [Timer] (systemd timers, see systemd/timers.py)
        "on_calendar": [],
        "on_boot_sec": 0,
        "on_active_sec": 0,
        "on_unit_active_sec": 0,
        "timer_unit": "",
        "persistent": False,
        "accuracy_usec": 60_000_000,
    }

    for p in [frag] + dropins:
        for section, key, val in _parse_ini_lines(p):
            if section == "Unit":
                if key == "Description":
                    cfg["description"] = val
                elif key == "After":
                    cfg["after"] = cfg["after"] + val.split() if val else []
                elif key == "Wants":
                    cfg["wants"] = cfg["wants"] + val.split() if val else []
                elif key == "StartLimitBurst":
                    try:
                        cfg["start_limit_burst"] = int(val)
                    except ValueError:
                        pass
                elif key in ("StartLimitIntervalSec", "StartLimitInterval"):
                    cfg["start_limit_interval_usec"] = parse_duration_usec(val, 10_000_000)
            elif section == "Service":
                if key == "Type":
                    cfg["type"] = val or "simple"
                elif key == "Restart":
                    cfg["restart"] = val or "no"
                elif key == "RestartSec":
                    cfg["restart_usec"] = parse_duration_usec(val, 100_000)
                elif key == "TimeoutStopSec":
                    cfg["timeout_stop_usec"] = parse_duration_usec(val, 90_000_000)
                elif key == "TimeoutStartSec":
                    cfg["timeout_start_usec"] = parse_duration_usec(val, 90_000_000)
                elif key == "Delegate":
                    cfg["delegate"] = val.lower() in ("1", "yes", "true", "on")
                elif key == "DelegateSubgroup":
                    cfg["delegate_subgroup"] = val
                elif key == "OOMPolicy":
                    cfg["oom_policy"] = val or "stop"
                elif key == "KillMode":
                    cfg["kill_mode"] = val or "control-group"
                elif key == "User":
                    cfg["user"] = val
                elif key == "Group":
                    cfg["group"] = val
                elif key == "WorkingDirectory":
                    cfg["working_directory"] = val
                elif key == "RemainAfterExit":
                    cfg["remain_after_exit"] = val.lower() in ("1", "yes", "true", "on")
                elif key == "Environment":
                    if not val:
                        cfg["environment"] = []
                    else:
                        cfg["environment"].extend(_parse_env_assignments(val))
                elif key == "EnvironmentFile":
                    if not val:
                        cfg["environment_files"] = []
                    else:
                        ignore_missing = val.startswith("-")
                        fpath = val[1:].strip() if ignore_missing else val.strip()
                        cfg["environment_files"].append([fpath, ignore_missing])
                elif key == "ExecStartPre":
                    if not val:
                        cfg["exec_start_pre"] = []
                    else:
                        cfg["exec_start_pre"].append(_strip_exec_prefix(val))
                elif key == "ExecStart":
                    if not val:
                        cfg["exec_start"] = []
                    else:
                        cfg["exec_start"].append(_strip_exec_prefix(val))
            elif section == "Timer":
                if key == "OnCalendar":
                    if val:
                        cfg["on_calendar"].append(val)
                elif key == "OnBootSec":
                    cfg["on_boot_sec"] = parse_duration_usec(val, 0)
                elif key == "OnActiveSec":
                    cfg["on_active_sec"] = parse_duration_usec(val, 0)
                elif key == "OnUnitActiveSec":
                    cfg["on_unit_active_sec"] = parse_duration_usec(val, 0)
                elif key == "Unit":
                    cfg["timer_unit"] = val
                elif key == "Persistent":
                    cfg["persistent"] = val.lower() in ("1", "yes", "true", "on")
                elif key == "AccuracySec":
                    cfg["accuracy_usec"] = parse_duration_usec(val, 60_000_000)
            elif section == "Install":
                if key == "WantedBy":
                    if val:
                        cfg["wanted_by"] = val.split()

    return cfg


def _state_file(unit: str, user_mode: bool = True) -> str:
    ensure_dirs()
    scope = "user" if user_mode else "system"
    safe = escape_unit_name(normalize_unit_name(unit))
    return os.path.join(STATE_DIR, f"{scope}_{safe}.json")


def is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    stat_path = f"/proc/{pid}/stat"
    try:
        with open(stat_path, "r", encoding="utf-8", errors="replace") as f:
            data = f.read()
        rparen = data.rfind(")")
        if rparen != -1:
            rest = data[rparen + 2:].lstrip()
            if rest and rest[0] in ("Z", "X"):
                return False
        return True
    except OSError:
        return False


def read_unit_state(unit: str, user_mode: bool = True) -> Dict[str, Any]:
    path = _state_file(unit, user_mode=user_mode)
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def write_unit_state(unit: str, state: Dict[str, Any], user_mode: bool = True) -> None:
    path = _state_file(unit, user_mode=user_mode)
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f)
    os.replace(tmp, path)


def is_unit_active(unit: str, user_mode: bool = True) -> Tuple[bool, int, Dict[str, Any]]:
    unit = normalize_unit_name(unit)
    st = read_unit_state(unit, user_mode=user_mode)
    if unit.endswith(".timer"):
        if st:
            if st.get("manual_stop"):
                return False, 0, st
            if "active" in st:
                return bool(st.get("active") and st.get("remain_active")), 0, st
            # Scheduler state (armed by the watchdog): active (waiting).
            return True, 0, st
        # An enabled timer is armed automatically by the watchdog at boot.
        return (is_unit_enabled(unit, user_mode=user_mode), 0, st)
    pid = int(st.get("pid") or 0)
    if pid > 0 and is_pid_alive(pid):
        return True, pid, st
    if st.get("remain_active") and st.get("active"):
        return True, 0, st
    return False, 0, st


def _expand_env_value(raw: str, env: Dict[str, str]) -> str:
    if raw.startswith("~"):
        raw = os.path.expanduser(raw)
    return raw


def _build_process_env(cfg: Dict[str, Any], home: str) -> Dict[str, str]:
    env = os.environ.copy()
    env.setdefault("HOME", home)
    env.setdefault("USER", "root" if home == "/root" else os.path.basename(home))
    env.setdefault("LANG", "en_US.UTF-8")
    extra_bins = [
        os.path.join(home, ".openclaw", "bin"),
        os.path.join(home, ".local", "bin"),
        "/usr/local/sbin",
        "/usr/local/bin",
        "/usr/sbin",
        "/usr/bin",
        "/sbin",
        "/bin",
    ]
    existing_path = env.get("PATH", "")
    parts = [p for p in extra_bins if os.path.isdir(p)] + ([existing_path] if existing_path else [])
    env["PATH"] = ":".join(dict.fromkeys(parts))

    for fpath, _ignore in cfg.get("environment_files", []):
        expanded = fpath.replace("%h", home).replace("~", home)
        if os.path.isfile(expanded):
            try:
                with open(expanded, "r", encoding="utf-8", errors="replace") as f:
                    for raw in f:
                        line = raw.strip()
                        if not line or line.startswith("#") or "=" not in line:
                            continue
                        k, v = line.split("=", 1)
                        k = k.strip()
                        v = v.strip()
                        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                            v = v[1:-1]
                        env[k] = v
            except OSError:
                pass

    for item in cfg.get("environment", []):
        if "=" in item:
            k, v = item.split("=", 1)
            env[k] = _expand_env_value(v, env)
    return env


def start_unit(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[bool, str]:
    h = home or resolve_home()
    ensure_dirs(h)
    unit = normalize_unit_name(unit)
    cfg = load_unit_config(unit, user_mode=user_mode, home=h)
    if not cfg:
        return False, f"Unit {unit} not found."

    if unit.endswith(".timer"):
        # Timers are virtual units: the watchdog (systemd/timers.py) schedules
        # the target; here we only track the armed/stopped state.
        prev = read_unit_state(unit, user_mode=user_mode)
        now_usec = int(time.time() * 1_000_000)
        write_unit_state(unit, {
            "pid": 0,
            "active": True,
            "remain_active": True,
            "manual_stop": False,
            "failed": False,
            "armed_at_usec": prev.get("armed_at_usec") if not prev.get("manual_stop") and prev.get("armed_at_usec") else now_usec,
            "started_at_usec": prev.get("started_at_usec") or now_usec,
        }, user_mode=user_mode)
        return True, ""

    active, existing_pid, _ = is_unit_active(unit, user_mode=user_mode)
    if active:
        return True, f"{unit} already active (pid {existing_pid})."

    prev = read_unit_state(unit, user_mode=user_mode)
    restarts = int(prev.get("restarts") or 0)
    if prev and not prev.get("manual_stop") and int(prev.get("last_exit_code") or 0) != 0:
        restarts += 1

    env = _build_process_env(cfg, h)
    cwd = cfg.get("working_directory") or h
    cwd = cwd.replace("%h", h)
    if not os.path.isdir(cwd):
        cwd = h

    for pre_cmd in cfg.get("exec_start_pre", []):
        if not pre_cmd:
            continue
        argv = shlex.split(pre_cmd.replace("%h", h))
        if argv:
            subprocess.run(argv, cwd=cwd, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    exec_list = cfg.get("exec_start", [])
    if not exec_list:
        if cfg.get("remain_after_exit"):
            write_unit_state(unit, {
                "pid": 0,
                "active": True,
                "remain_active": True,
                "invocation_id": uuid.uuid4().hex,
                "started_at_usec": int(time.time() * 1_000_000),
                "last_exit_code": 0,
            }, user_mode=user_mode)
            return True, ""
        return False, f"Unit {unit} has no ExecStart configured."

    cmd_str = exec_list[-1].replace("%h", h)
    argv = shlex.split(cmd_str)
    if not argv:
        return False, f"Unit {unit} ExecStart is empty."

    log_path = os.path.join(LOG_DIR, f"{escape_unit_name(unit)}.log")
    with open(log_path, "a", encoding="utf-8", errors="replace") as logf:
        logf.write(f"\n=== Starting {unit} at {time.strftime('%Y-%m-%d %H:%M:%S')} ===\n")
        logf.flush()
        if cfg.get("type") == "oneshot":
            res = subprocess.run(argv, cwd=cwd, env=env, stdout=logf, stderr=subprocess.STDOUT)
            write_unit_state(unit, {
                "pid": 0,
                "active": cfg.get("remain_after_exit", False),
                "remain_active": cfg.get("remain_after_exit", False),
                "failed": res.returncode != 0,
                "restarts": restarts,
                "invocation_id": uuid.uuid4().hex,
                "started_at_usec": int(time.time() * 1_000_000),
                "last_exit_code": res.returncode,
            }, user_mode=user_mode)
            return res.returncode == 0, "" if res.returncode == 0 else f"Oneshot exited with {res.returncode}"

        proc = subprocess.Popen(
            argv,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=logf,
            stderr=subprocess.STDOUT,
            start_new_session=True,
            close_fds=True,
        )

    time.sleep(0.15)
    rc = proc.poll()
    inv_id = uuid.uuid4().hex
    now_usec = int(time.time() * 1_000_000)
    if rc is not None:
        write_unit_state(unit, {
            "pid": 0,
            "active": False,
            "remain_active": False,
            "failed": rc != 0,
            "restarts": restarts,
            "invocation_id": inv_id,
            "started_at_usec": now_usec,
            "exited_at_usec": int(time.time() * 1_000_000),
            "last_exit_code": rc,
        }, user_mode=user_mode)
        if rc == 0 and cfg.get("remain_after_exit"):
            write_unit_state(unit, {
                "pid": 0,
                "active": True,
                "remain_active": True,
                "failed": False,
                "restarts": restarts,
                "invocation_id": inv_id,
                "started_at_usec": now_usec,
                "last_exit_code": 0,
            }, user_mode=user_mode)
            return True, ""
        return False, f"Process exited immediately with code {rc} (see {log_path})"

    write_unit_state(unit, {
        "pid": proc.pid,
        "pgid": proc.pid,
        "active": True,
        "remain_active": False,
        "failed": False,
        "restarts": restarts,
        "invocation_id": inv_id,
        "started_at_usec": now_usec,
        "last_exit_code": 0,
    }, user_mode=user_mode)
    return True, ""


def stop_unit(unit: str, user_mode: bool = True) -> Tuple[bool, str]:
    unit = normalize_unit_name(unit)
    active, pid, st = is_unit_active(unit, user_mode=user_mode)
    # Persist manual_stop before signalling so the supervisor never fights `systemctl stop`.
    st["manual_stop"] = True
    write_unit_state(unit, st, user_mode=user_mode)
    if pid > 0 and active:
        try:
            os.killpg(pid, signal.SIGTERM)
        except OSError:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
        for _ in range(50):
            if not is_pid_alive(pid):
                break
            time.sleep(0.1)
        if is_pid_alive(pid):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass
    st["pid"] = 0
    st["active"] = False
    st["remain_active"] = False
    st["failed"] = False
    st["exited_at_usec"] = int(time.time() * 1_000_000)
    st["manual_stop"] = True
    write_unit_state(unit, st, user_mode=user_mode)
    return True, ""


def restart_unit(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[bool, str]:
    stop_unit(unit, user_mode=user_mode)
    return start_unit(unit, user_mode=user_mode, home=home)


def is_unit_enabled(unit: str, user_mode: bool = True, home: Optional[str] = None) -> bool:
    h = home or resolve_home()
    unit = normalize_unit_name(unit)
    base_dir = os.path.join(h, ".config", "systemd", "user") if user_mode else "/etc/systemd/system"
    if not os.path.isdir(base_dir):
        return False
    for entry in os.listdir(base_dir):
        if entry.endswith(".wants"):
            link_path = os.path.join(base_dir, entry, unit)
            if os.path.islink(link_path) or os.path.exists(link_path):
                return True
    return False


def enable_unit(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[bool, str]:
    h = home or resolve_home()
    unit = normalize_unit_name(unit)
    cfg = load_unit_config(unit, user_mode=user_mode, home=h)
    if not cfg:
        return False, f"Unit file {unit} does not exist."
    base_dir = os.path.join(h, ".config", "systemd", "user") if user_mode else "/etc/systemd/system"
    targets = cfg.get("wanted_by") or ["default.target" if user_mode else "multi-user.target"]
    for tgt in targets:
        wdir = os.path.join(base_dir, f"{tgt}.wants")
        os.makedirs(wdir, exist_ok=True)
        lpath = os.path.join(wdir, unit)
        if os.path.lexists(lpath):
            os.unlink(lpath)
        os.symlink(cfg["fragment_path"], lpath)
    return True, ""


def disable_unit(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[bool, str]:
    h = home or resolve_home()
    unit = normalize_unit_name(unit)
    base_dir = os.path.join(h, ".config", "systemd", "user") if user_mode else "/etc/systemd/system"
    if os.path.isdir(base_dir):
        for entry in os.listdir(base_dir):
            if entry.endswith(".wants"):
                lpath = os.path.join(base_dir, entry, unit)
                if os.path.lexists(lpath):
                    os.unlink(lpath)
    return True, ""


def mask_unit(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[bool, str]:
    h = home or resolve_home()
    unit = normalize_unit_name(unit)
    base_dir = os.path.join(h, ".config", "systemd", "user") if user_mode else "/etc/systemd/system"
    os.makedirs(base_dir, exist_ok=True)
    lpath = os.path.join(base_dir, unit)
    if os.path.lexists(lpath):
        if os.path.islink(lpath) and os.readlink(lpath) == "/dev/null":
            return True, ""
        try:
            # Keep the original unit file so `unmask` can restore it.
            os.replace(lpath, lpath + ".masked-orig")
        except OSError as exc:
            return False, f"cannot mask {unit}: {exc}"
    try:
        os.symlink("/dev/null", lpath)
    except OSError as exc:
        return False, f"cannot mask {unit}: {exc}"
    return True, ""


def unmask_unit(unit: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[bool, str]:
    h = home or resolve_home()
    unit = normalize_unit_name(unit)
    base_dir = os.path.join(h, ".config", "systemd", "user") if user_mode else "/etc/systemd/system"
    lpath = os.path.join(base_dir, unit)
    if os.path.islink(lpath) and os.readlink(lpath) == "/dev/null":
        try:
            os.unlink(lpath)
        except OSError as exc:
            return False, f"cannot unmask {unit}: {exc}"
    orig = lpath + ".masked-orig"
    if os.path.exists(orig):
        try:
            os.replace(orig, lpath)
        except OSError as exc:
            return False, f"cannot unmask {unit}: {exc}"
    return True, ""


def _read_proc_metrics(pid: int) -> Tuple[int, int, str]:
    """Return (tasks, rss_bytes, cmdline) summed over the unit's process group.

    Units are started with start_new_session=True, so the leader pid is also the
    process-group id. Summing the whole group accounts for forked workers
    instead of reporting only the main process (systemd reports cgroup totals).
    """
    if pid <= 0 or not is_pid_alive(pid):
        return 0, 0, ""
    tasks = 0
    mem_bytes = 0
    cmdline = ""
    try:
        for entry in os.listdir("/proc"):
            if not entry.isdigit():
                continue
            p = int(entry)
            try:
                with open(f"/proc/{p}/stat", "r", encoding="utf-8", errors="replace") as f:
                    stat = f.read()
                rparen = stat.rfind(")")
                if rparen == -1:
                    continue
                fields = stat[rparen + 2:].split()
                # fields: state ppid pgrp ...
                if len(fields) < 3:
                    continue
                if int(fields[2]) != pid and p != pid:
                    continue
                with open(f"/proc/{p}/status", "r", encoding="utf-8", errors="replace") as sf:
                    for line in sf:
                        if line.startswith("Threads:"):
                            try:
                                tasks += int(line.split(":", 1)[1].strip())
                            except ValueError:
                                pass
                        elif line.startswith("VmRSS:"):
                            parts = line.split(":", 1)[1].strip().split()
                            if parts:
                                try:
                                    mem_bytes += int(parts[0]) * 1024
                                except ValueError:
                                    pass
            except (OSError, ValueError):
                continue
    except OSError:
        pass
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            raw = f.read().replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
            cmdline = raw
    except OSError:
        pass
    return tasks, mem_bytes, cmdline


def list_all_units(user_mode: bool = True, home: Optional[str] = None) -> List[str]:
    found: set[str] = set()
    for d in unit_search_paths(user_mode=user_mode, home=home):
        if os.path.isdir(d):
            for fname in os.listdir(d):
                if not fname.endswith((".service", ".timer", ".target")):
                    continue
                path = os.path.join(d, fname)
                if os.path.isfile(path) or (os.path.islink(path) and os.readlink(path) == "/dev/null"):
                    found.add(fname)
    return sorted(found)


def get_manager_property(prop: str, user_mode: bool = True, home: Optional[str] = None) -> Tuple[str, Any]:
    h = home or resolve_home()
    if prop == "Version":
        return "s", SYSTEMD_VERSION
    if prop == "UnitPath":
        return "as", unit_search_paths(user_mode=user_mode, home=h)
    if prop == "Environment":
        return "as", [f"{k}={v}" for k, v in sorted(os.environ.items())]
    return "s", ""


def get_unit_property(
    unit: str, iface: str, prop: str, user_mode: bool = True, home: Optional[str] = None
) -> Optional[Tuple[str, Any]]:
    h = home or resolve_home()
    unit = normalize_unit_name(unit)
    cfg = load_unit_config(unit, user_mode=user_mode, home=h)
    active, pid, st = is_unit_active(unit, user_mode=user_mode)
    enabled = is_unit_enabled(unit, user_mode=user_mode, home=h)

    started_usec = int(st.get("started_at_usec") or 0)
    exited_usec = int(st.get("exited_at_usec") or 0)
    inv_hex = st.get("invocation_id") or ("0" * 32)
    try:
        inv_bytes = list(bytes.fromhex(inv_hex))
    except ValueError:
        inv_bytes = [0] * 16

    if iface == "org.freedesktop.systemd1.Unit":
        failed = bool(st.get("failed")) and not active
        masked = is_unit_masked(unit, user_mode=user_mode, home=h)
        load_state = "masked" if masked else ("loaded" if cfg else "not-found")
        active_state = "active" if active else ("failed" if failed else "inactive")
        sub_state = "running" if active else ("failed" if failed else "dead")
        unit_file_state = "enabled" if enabled else ("disabled" if cfg else "not-found")
        mapping: Dict[str, Tuple[str, Any]] = {
            "Id": ("s", unit),
            "Description": ("s", cfg["description"] if cfg else unit),
            "LoadState": ("s", load_state),
            "ActiveState": ("s", active_state),
            "SubState": ("s", sub_state),
            "UnitFileState": ("s", unit_file_state),
            "FragmentPath": ("s", cfg["fragment_path"] if cfg else ""),
            "DropInPaths": ("as", cfg["dropin_paths"] if cfg else []),
            "NeedDaemonReload": ("b", False),
            "CanStart": ("b", True),
            "CanStop": ("b", True),
            "CanReload": ("b", False),
            "RefuseManualStart": ("b", False),
            "RefuseManualStop": ("b", False),
            "After": ("as", cfg["after"] if cfg else []),
            "Wants": ("as", cfg["wants"] if cfg else []),
            "StartLimitBurst": ("u", cfg["start_limit_burst"] if cfg else 5),
            "StartLimitIntervalUSec": ("t", cfg["start_limit_interval_usec"] if cfg else 10_000_000),
            "StartLimitAction": ("s", "none"),
            "ConditionResult": ("b", True),
            "AssertResult": ("b", True),
            "ActiveEnterTimestamp": ("t", started_usec if active else 0),
            "ActiveExitTimestamp": ("t", exited_usec if not active else 0),
            "InactiveEnterTimestamp": ("t", exited_usec if not active else 0),
            "InactiveExitTimestamp": ("t", started_usec if active else 0),
            "InvocationID": ("ay", inv_bytes),
        }
        return mapping.get(prop, ("s", ""))

    if iface == "org.freedesktop.systemd1.Service":
        tasks, mem_bytes, _ = _read_proc_metrics(pid)
        cgroup = f"/user.slice/user-0.slice/user@0.service/app.slice/{unit}" if active else ""
        exec_items: List[Any] = []
        if cfg and cfg.get("exec_start"):
            for raw_cmd in cfg["exec_start"]:
                expanded = raw_cmd.replace("%h", h)
                try:
                    argv = shlex.split(expanded)
                except ValueError:
                    argv = expanded.split()
                if argv:
                    exec_items.append([
                        argv[0],
                        argv,
                        False,
                        started_usec if active else 0,
                        started_usec if active else 0,
                        0,
                        0,
                        pid,
                        1 if active else 0,
                        int(st.get("last_exit_code") or 0),
                    ])
        mapping = {
            "Type": ("s", cfg["type"] if cfg else "simple"),
            "Restart": ("s", cfg["restart"] if cfg else "no"),
            "RestartUSec": ("t", cfg["restart_usec"] if cfg else 100_000),
            "TimeoutStopUSec": ("t", cfg["timeout_stop_usec"] if cfg else 90_000_000),
            "TimeoutStartUSec": ("t", cfg["timeout_start_usec"] if cfg else 90_000_000),
            "Delegate": ("b", cfg["delegate"] if cfg else False),
            "DelegateSubgroup": ("s", cfg["delegate_subgroup"] if cfg else ""),
            "OOMPolicy": ("s", cfg["oom_policy"] if cfg else "stop"),
            "Result": ("s", "exit-code" if (st.get("failed") and not active) else "success"),
            "NRestarts": ("u", int(st.get("restarts") or 0)),
            "MainPID": ("u", pid),
            "ExecMainPID": ("u", pid),
            "ExecMainStatus": ("i", int(st.get("last_exit_code") or 0)),
            "ExecMainCode": ("i", 1 if active else 0),
            "ExecMainStartTimestamp": ("t", started_usec if active else 0),
            "ExecMainExitTimestamp": ("t", exited_usec if not active else 0),
            "ControlGroup": ("s", cgroup),
            "KillMode": ("s", cfg["kill_mode"] if cfg else "control-group"),
            "TasksCurrent": ("t", tasks),
            "MemoryCurrent": ("t", mem_bytes),
            "User": ("s", cfg["user"] if cfg else ""),
            "Group": ("s", cfg["group"] if cfg else ""),
            "WorkingDirectory": ("s", cfg["working_directory"].replace("%h", h) if cfg and cfg["working_directory"] else ""),
            "Environment": ("as", cfg["environment"] if cfg else []),
            "EnvironmentFiles": ("a(sb)", cfg["environment_files"] if cfg else []),
            "UnsetEnvironment": ("as", []),
            "PassEnvironment": ("as", []),
            "ExecStart": ("a(sasbttttuii)", exec_items),
            "StatusText": ("s", ""),
            "PAMName": ("s", ""),
            "RootDirectory": ("s", ""),
            "RootImage": ("s", ""),
            "BindPaths": ("a(ssbt)", []),
            "BindReadOnlyPaths": ("a(ssbt)", []),
            "TemporaryFileSystem": ("a(ss)", []),
            "MountImages": ("a(ssba(ss))", []),
            "ExtensionImages": ("a(sba(ss))", []),
            "ExtensionDirectories": ("as", []),
            "InaccessiblePaths": ("as", []),
            "ReadOnlyPaths": ("as", []),
            "ReadWritePaths": ("as", []),
            "StateDirectory": ("as", []),
            "ConfigurationDirectory": ("as", []),
            "RuntimeDirectory": ("as", []),
            "CacheDirectory": ("as", []),
            "LogsDirectory": ("as", []),
            "SupplementaryGroups": ("as", []),
            "PrivateTmp": ("b", False),
            "PrivateUsers": ("b", False),
            "DynamicUser": ("b", False),
            "ProtectHome": ("s", "no"),
            "ProtectSystem": ("s", "no"),
        }
        return mapping.get(prop, ("s", ""))

    return None


def get_unit_processes(unit: str, user_mode: bool = True) -> List[List[Any]]:
    unit = normalize_unit_name(unit)
    active, pid, _ = is_unit_active(unit, user_mode=user_mode)
    if not active or pid <= 0:
        return []
    _, _, cmdline = _read_proc_metrics(pid)
    cgroup = f"/user.slice/user-0.slice/user@0.service/app.slice/{unit}"
    return [[cgroup, pid, cmdline or unit]]
