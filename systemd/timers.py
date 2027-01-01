"""Timer units for the vdesk systemd shim.

Supports the practical subset used by desktop/cloud units:
  [Timer]
  OnCalendar=*-*-* HH:MM:SS   (also minutely/hourly/daily/weekly/monthly/yearly,
                               weekdays "Mon..Fri", steps "*:0/15")
  OnBootSec=, OnActiveSec=, OnUnitActiveSec=  (systemd duration syntax)
  Unit=, Persistent=yes, AccuracySec=

The watchdog calls tick() every poll; due timers start their target unit (in a
thread so a slow oneshot never blocks supervision). State lives in
/run/vdesk-timers.json and drives `systemctl list-timers` / `status`.
"""

from __future__ import annotations

import glob
import json
import os
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Optional

import systemd_shim as shim

STATE_FILE = "/run/vdesk-timers.json"
SYSTEM_BASE = "/etc/systemd/system"
HOME_ROOT = "/home"
WEEKDAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
KEYWORDS = {
    "minutely": "*-*-* *:*:00",
    "hourly": "*-*-* *:00:00",
    "daily": "*-*-* 00:00:00",
    "weekly": "Mon *-*-* 00:00:00",
    "monthly": "*-*-01 00:00:00",
    "yearly": "*-01-01 00:00:00",
}
BOOT_TIME_FILE = "/proc/uptime"


def boot_time() -> float:
    try:
        with open(BOOT_TIME_FILE, "r", encoding="utf-8") as fh:
            uptime = float(fh.read().split()[0])
        return time.time() - uptime
    except (OSError, ValueError, IndexError):
        return time.time()


def _parse_weekdays(token: str) -> Optional[set[int]]:
    days: set[int] = set()
    for part in token.split(","):
        part = part.strip().lower()
        if not part:
            continue
        if ".." in part:
            a, b = part.split("..", 1)
            ia, ib = WEEKDAYS.get(a[:3]), WEEKDAYS.get(b[:3])
            if ia is None or ib is None:
                return None
            cur = ia
            while True:
                days.add(cur)
                if cur == ib:
                    break
                cur = (cur + 1) % 7
        elif "-" in part and len(part) > 3:
            a, b = part.split("-", 1)
            ia, ib = WEEKDAYS.get(a[:3]), WEEKDAYS.get(b[:3])
            if ia is None or ib is None:
                return None
            cur = ia
            while True:
                days.add(cur)
                if cur == ib:
                    break
                cur = (cur + 1) % 7
        else:
            idx = WEEKDAYS.get(part[:3])
            if idx is None:
                return None
            days.add(idx)
    return days or None


def _parse_component(part: str, lo: int, hi: int) -> Optional[list[int]]:
    part = part.strip()
    if not part:
        return None
    values: list[int] = []
    for chunk in part.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        step = 1
        if "/" in chunk:
            chunk, step_s = chunk.split("/", 1)
            try:
                step = max(1, int(step_s))
            except ValueError:
                return None
        if chunk == "*":
            start, end = lo, hi
        elif ".." in chunk:
            a, b = chunk.split("..", 1)
            try:
                start, end = int(a), int(b)
            except ValueError:
                return None
        elif "-" in chunk and len(chunk) > 2 and not chunk.startswith("-"):
            # "1-5" range shorthand
            a, b = chunk.split("-", 1)
            try:
                start, end = int(a), int(b)
            except ValueError:
                return None
        else:
            try:
                start = end = int(chunk)
            except ValueError:
                return None
        if start < lo or end > hi or start > end:
            return None
        values.extend(range(start, end + 1, step))
    if not values:
        return None
    return sorted(set(values))


def parse_spec(expr: str):
    """Return (weekdays, year, month, day, hours, minutes, seconds) or None."""
    text = expr.strip()
    if not text:
        return None
    text = KEYWORDS.get(text.lower(), text)
    tokens = text.split()
    weekdays = None
    if tokens and tokens[0][0].isalpha():
        # After keyword expansion the only alpha token can be a weekday spec.
        parsed = _parse_weekdays(tokens[0])
        if parsed is None:
            return None
        weekdays = parsed
        tokens = tokens[1:]
    if not tokens:
        return None
    if len(tokens) == 1:
        date_spec, time_spec = "*-*-*", tokens[0]
    else:
        date_spec, time_spec = tokens[0], tokens[1]

    year = month = day = None
    if date_spec not in ("*", "*-*-*"):
        parts = date_spec.split("-")
        if len(parts) == 3:
            y, m, d = parts
            if y != "*":
                try:
                    year = int(y)
                except ValueError:
                    return None
            if m != "*":
                try:
                    month = int(m)
                except ValueError:
                    return None
                if not 1 <= month <= 12:
                    return None
            if d != "*":
                try:
                    day = int(d)
                except ValueError:
                    return None
                if not 1 <= day <= 31:
                    return None
        else:
            return None

    tparts = time_spec.split(":")
    if len(tparts) == 2:
        h_s, m_s, s_s = tparts[0], tparts[1], "0"
    elif len(tparts) == 3:
        h_s, m_s, s_s = tparts
    elif len(tparts) == 1:
        h_s, m_s, s_s = tparts[0], "0", "0"
    else:
        return None
    hours = _parse_component(h_s, 0, 23)
    minutes = _parse_component(m_s, 0, 59)
    seconds = _parse_component(s_s, 0, 59)
    if not hours or not minutes or not seconds:
        return None
    return weekdays, year, month, day, hours, minutes, seconds


def parse_calendar(expr: str, now: Optional[float] = None) -> Optional[float]:
    """Next epoch time strictly after `now` matching the calendar expression."""
    spec = parse_spec(expr)
    if spec is None:
        return None
    weekdays, year, month, day, hours, minutes, seconds = spec
    now = time.time() if now is None else now
    start = int(now) + 1
    day_dt = datetime.fromtimestamp(start).replace(hour=0, minute=0, second=0, microsecond=0)
    for offset in range(0, 400):
        cur = day_dt + timedelta(days=offset)
        if weekdays is not None and cur.weekday() not in weekdays:
            continue
        if year is not None and cur.year != year:
            continue
        if month is not None and cur.month != month:
            continue
        if day is not None and cur.day != day:
            continue
        day_start = int(cur.timestamp())
        for h in hours:
            base_h = day_start + h * 3600
            if base_h + 3599 < start:
                continue
            for mi in minutes:
                base_m = base_h + mi * 60
                if base_m + 59 < start:
                    continue
                for s in seconds:
                    ts = base_m + s
                    if ts >= start:
                        return float(ts)
    return None


def discover_timers() -> list[tuple[str, bool, str]]:
    """Enabled timers across system and all user scopes: (unit, user_mode, home)."""
    found: list[tuple[str, bool, str]] = []
    seen: set[tuple[str, bool, str]] = set()
    scopes = [(SYSTEM_BASE, False, "/root")]
    for home in ["/root"] + sorted(glob.glob(os.path.join(HOME_ROOT, "*"))):
        base = os.path.join(home, ".config", "systemd", "user")
        if os.path.isdir(base):
            scopes.append((base, True, home))
    for base, user_mode, home in scopes:
        for path in sorted(glob.glob(os.path.join(base, "*.wants", "*.timer"))):
            name = os.path.basename(path)
            key = (name, user_mode, home)
            if key in seen:
                continue
            seen.add(key)
            found.append(key)
    return found


def target_unit(unit: str, cfg: dict) -> str:
    target = (cfg.get("timer_unit") or "").strip()
    if target:
        return shim.normalize_unit_name(target)
    return unit[:-6] + ".service" if unit.endswith(".timer") else unit


def _load_state() -> dict:
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(data: dict) -> None:
    try:
        directory = os.path.dirname(STATE_FILE)
        if directory:
            os.makedirs(directory, exist_ok=True)
        tmp = STATE_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
        os.replace(tmp, STATE_FILE)
    except OSError:
        pass


def _key(unit: str, user_mode: bool, home: str) -> str:
    return f"{'u' if user_mode else 's'}:{unit}:{home}"


def next_due(unit: str, cfg: dict, st: dict, now: float) -> Optional[float]:
    """Earliest next trigger time for a timer, or None when it will not run again."""
    armed = float(st.get("armed") or now)
    last = float(st.get("last") or 0)
    candidates: list[float] = []
    if cfg.get("on_boot_sec") and not st.get("boot_fired"):
        candidates.append(max(boot_time() + cfg["on_boot_sec"] / 1e6, now))
    if cfg.get("on_active_sec") and not st.get("active_fired"):
        candidates.append(max(armed + cfg["on_active_sec"] / 1e6, now))
    if cfg.get("on_unit_active_sec"):
        base = last if last else armed
        due = base + cfg["on_unit_active_sec"] / 1e6
        candidates.append(max(due, now))
    for expr in cfg.get("on_calendar") or []:
        base = max(now, last)
        nxt = parse_calendar(expr, base)
        if nxt is not None:
            candidates.append(nxt)
    if not candidates:
        return None
    return min(candidates)


def _fire(unit: str, user_mode: bool, home: str, target: str, now: float) -> None:
    """Run the target unit in a worker thread and update the timer state."""
    state = _load_state()
    key = _key(unit, user_mode, home)
    entry = state.get(key) or {}
    ok, msg = False, ""
    try:
        ok, msg = shim.start_unit(target, user_mode=user_mode, home=home)
    except Exception as exc:  # noqa: BLE001 - never kill the scheduler
        msg = str(exc)
    state = _load_state()
    entry = state.get(key) or {}
    cfg = shim.load_unit_config(unit, user_mode=user_mode, home=home) or {}
    entry["last"] = now
    entry["running"] = False
    entry["count"] = int(entry.get("count") or 0) + 1
    entry["last_result"] = "ok" if ok else (msg or "error")
    if cfg.get("on_boot_sec"):
        entry["boot_fired"] = True
    if cfg.get("on_active_sec"):
        entry["active_fired"] = True
    entry["next"] = next_due(unit, cfg, entry, now)
    state[key] = entry
    _save_state(state)


def tick(now: Optional[float] = None, sync: bool = False) -> list[tuple[str, str]]:
    """Start every due timer; returns [(timer, target)] for this pass."""
    now = time.time() if now is None else now
    state = _load_state()
    fired: list[tuple[str, str]] = []
    due: list[tuple[str, bool, str, str]] = []
    changed = False
    for unit, user_mode, home in discover_timers():
        key = _key(unit, user_mode, home)
        cfg = shim.load_unit_config(unit, user_mode=user_mode, home=home)
        if not cfg:
            continue
        st = state.get(key)
        if st is None:
            st = {"armed": now, "last": 0, "next": None, "running": False, "count": 0}
            st["next"] = next_due(unit, cfg, st, now)
            if cfg.get("persistent") and cfg.get("on_calendar") and not st.get("last"):
                # Persistent calendar timers catch up once right after boot.
                st["next"] = now
            state[key] = st
            changed = True
        if st.get("manual_stop"):
            continue
        if st.get("running"):
            continue
        nxt = st.get("next")
        if nxt is None:
            st["next"] = next_due(unit, cfg, st, now)
            changed = True
            nxt = st.get("next")
        if nxt is None or now < float(nxt):
            continue
        target = target_unit(unit, cfg)
        st["running"] = True
        st["last"] = now
        state[key] = st
        changed = True
        fired.append((unit, target))
        due.append((unit, user_mode, home, target))
    if changed:
        _save_state(state)
    for unit, user_mode, home, target in due:
        if sync:
            _fire(unit, user_mode, home, target, now)
        else:
            threading.Thread(target=_fire, args=(unit, user_mode, home, target, now), daemon=True).start()
    return fired


def describe(unit: str, user_mode: bool, home: str, now: Optional[float] = None) -> dict:
    """Current scheduling info for list-timers/status (computes on demand)."""
    now = time.time() if now is None else now
    cfg = shim.load_unit_config(unit, user_mode=user_mode, home=home) or {}
    st = _load_state().get(_key(unit, user_mode, home)) or {}
    active, _pid, _raw = shim.is_unit_active(unit, user_mode=user_mode)
    nxt = st.get("next")
    if nxt is None and not st.get("manual_stop"):
        nxt = next_due(unit, cfg, {"armed": st.get("armed") or now, "last": st.get("last") or 0}, now)
    return {
        "unit": unit,
        "target": target_unit(unit, cfg),
        "active": active,
        "next": nxt,
        "last": st.get("last") or None,
        "count": int(st.get("count") or 0),
    }


def list_timers(user_mode: bool = False, home: str = "/root", now: Optional[float] = None) -> list[dict]:
    out = []
    for unit, umode, uhome in discover_timers():
        if umode != user_mode:
            continue
        if user_mode and uhome != home:
            continue
        out.append(describe(unit, umode, uhome, now))
    out.sort(key=lambda d: (d["next"] is None, d["next"] or 0, d["unit"]))
    return out
