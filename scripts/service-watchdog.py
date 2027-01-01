#!/usr/bin/env python3
"""Lightweight service supervisor for the simulated systemd units.

Replaces the old shell watchdog (which spawned systemctl3-core.py for every
unit every 15 seconds) with a single small Python process using systemd_shim
directly. Restarts crashed services according to their unit's Restart= and
RestartSec= settings, honours manual `systemctl stop`, enforces the unit's
StartLimitBurst/StartLimitIntervalSec, and probes the health of the services
that expose a port.
"""

from __future__ import annotations

import collections
import glob
import json
import os
import signal
import socket
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, "/system-init/lib")
import systemd_shim as shim  # noqa: E402

try:
    import timers  # noqa: E402
except ImportError:  # pragma: no cover - timers module ships with the image
    timers = None

POLL_INTERVAL = 1.5
SYSTEM_WANTS_DIRS = [
    "/etc/systemd/system/multi-user.target.wants",
    "/etc/systemd/system/timers.target.wants",
]
RESTART_POLICIES = {"always", "on-success", "on-failure", "on-abnormal", "on-abort", "on-watchdog"}
EVENTS_FILE = "/run/watchdog-events.jsonl"
PROBE_TIMEOUT = 2.0
PROBE_FAILURES_BEFORE_RESTART = 3

# unit -> ("http", host, port, path) | ("tcp", host, port, None)
HEALTH_CHECKS = {
    "vdesk.service": ("http", "127.0.0.1", 6090, "/healthz"),
    "gateway-nginx.service": ("tcp", "127.0.0.1", int(os.environ.get("PORT", "6080")), None),
    "port-gateway.service": ("tcp", "127.0.0.1", 6082, None),
    "desk-bridge.service": ("tcp", "127.0.0.1", 6095, None),
}


def log(message: str) -> None:
    print(f"[watchdog] {message}", flush=True)


def emit_event(kind: str, unit: str, **fields) -> None:
    """Append a JSON line to the watchdog event log (best effort)."""
    record = {"ts": round(time.time(), 3), "event": kind, "unit": unit}
    record.update(fields)
    try:
        with open(EVENTS_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except OSError:
        pass


def probe(unit: str) -> bool | None:
    """Return True/False for a configured health check, None when not configured."""
    spec = HEALTH_CHECKS.get(unit)
    if not spec:
        return None
    kind, host, port, path = spec
    try:
        if kind == "http":
            url = f"http://{host}:{port}{path}"
            with urllib.request.urlopen(url, timeout=PROBE_TIMEOUT) as resp:
                return 200 <= resp.status < 400
        with socket.create_connection((host, port), timeout=PROBE_TIMEOUT):
            return True
    except (OSError, urllib.error.URLError, ValueError):
        return False


def user_homes() -> list[str]:
    homes = ["/root"]
    for path in sorted(glob.glob("/home/*")):
        if os.path.isdir(os.path.join(path, ".config", "systemd", "user")):
            homes.append(path)
    return homes


def discover_units() -> list[tuple[str, bool, str]]:
    """Enabled services in the system scope and every user's --user scope."""
    units: list[tuple[str, bool, str]] = []
    seen: set[tuple[str, bool, str]] = set()
    for wants in SYSTEM_WANTS_DIRS:
        for path in sorted(glob.glob(os.path.join(wants, "*.service"))):
            key = (os.path.basename(path), False, "/root")
            if key not in seen:
                seen.add(key)
                units.append(key)
    for home in user_homes():
        pattern = os.path.join(home, ".config", "systemd", "user", "*.wants", "*.service")
        for path in sorted(glob.glob(pattern)):
            key = (os.path.basename(path), True, home)
            if key not in seen:
                seen.add(key)
                units.append(key)
    return units


def mark_failed(unit: str, user_mode: bool) -> None:
    """Persist a failed state so `systemctl is-failed` reports it."""
    try:
        active, _pid, st = shim.is_unit_active(unit, user_mode=user_mode)
        if active:
            return
        st = dict(st or {})
        st.update({"pid": 0, "active": False, "remain_active": False, "failed": True})
        shim.write_unit_state(unit, st, user_mode=user_mode)
    except Exception as exc:  # pragma: no cover - defensive
        log(f"could not persist failed state for {unit}: {exc}")


def main() -> int:
    stopping = False

    def _handle(signum, frame):  # noqa: ANN001, ARG001
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    log("service supervisor started")
    state: dict[tuple[str, bool, str], dict] = {}
    restart_history: dict[tuple[str, bool, str], collections.deque] = collections.defaultdict(collections.deque)
    probe_failures: dict[tuple[str, bool, str], int] = collections.defaultdict(int)
    gave_up: set[tuple[str, bool, str]] = set()

    while not stopping:
        now = time.monotonic()
        current = discover_units()
        current_keys = set(current)
        for key in list(state):
            if key not in current_keys:
                state.pop(key, None)
        for key in list(probe_failures):
            if key not in current_keys:
                probe_failures.pop(key, None)

        for unit, user_mode, home in current:
            if stopping:
                break
            key = (unit, user_mode, home)
            active, _pid, st_data = shim.is_unit_active(unit, user_mode=user_mode)

            if active:
                state.pop(key, None)
                gave_up.discard(key)
                # Health probe: restart a hung service after repeated failures.
                healthy = probe(unit)
                if healthy is None or healthy:
                    probe_failures[key] = 0
                    continue
                probe_failures[key] += 1
                if probe_failures[key] < PROBE_FAILURES_BEFORE_RESTART:
                    continue
                probe_failures[key] = 0
                try:
                    cfg = shim.load_unit_config(unit, user_mode=user_mode, home=home) or {}
                except Exception:
                    cfg = {}
                if str(cfg.get("restart") or "no").lower() not in RESTART_POLICIES:
                    continue
                log(f"{unit} failed health probe {PROBE_FAILURES_BEFORE_RESTART}x; restarting")
                emit_event("probe_restart", unit, user_mode=user_mode)
                shim.stop_unit(unit, user_mode=user_mode)
                ok, msg = shim.start_unit(unit, user_mode=user_mode, home=home)
                if not ok:
                    log(f"failed to restart {unit} after probe failure: {msg}")
                continue

            try:
                cfg = shim.load_unit_config(unit, user_mode=user_mode, home=home) or {}
            except Exception:
                cfg = {}
            restart = str(cfg.get("restart") or "no").lower()
            if st_data.get("manual_stop") or restart not in RESTART_POLICIES:
                state.pop(key, None)
                continue
            if key in gave_up:
                continue

            restart_usec = float(cfg.get("restart_usec") or 100_000) / 1_000_000.0
            base_delay = max(0.5, min(restart_usec, 30.0))
            burst = int(cfg.get("start_limit_burst") or 5)
            interval = float(cfg.get("start_limit_interval_usec") or 10_000_000) / 1_000_000.0

            st = state.get(key)
            if st is None:
                state[key] = {"attempts": 0, "next_try": now + base_delay}
                continue
            if now < st["next_try"]:
                continue

            # Start limit: too many restarts inside the configured window.
            hist = restart_history[key]
            while hist and (now - hist[0]) > interval:
                hist.popleft()
            if burst > 0 and len(hist) >= burst:
                gave_up.add(key)
                mark_failed(unit, user_mode)
                log(f"{unit} hit start limit ({burst} restarts in {interval:.0f}s); giving up")
                emit_event("start_limit", unit, user_mode=user_mode, restarts=len(hist))
                state.pop(key, None)
                continue

            ok, msg = shim.start_unit(unit, user_mode=user_mode, home=home)
            hist.append(now)
            st["attempts"] += 1
            delay = min(base_delay * (2 ** min(st["attempts"] - 1, 4)), 60.0)
            st["next_try"] = time.monotonic() + delay
            if ok:
                log(f"restarted {unit} (attempt {st['attempts']}, backoff {delay:.1f}s)")
                emit_event("restart", unit, user_mode=user_mode, attempt=st["attempts"], backoff=round(delay, 1))
            else:
                log(f"failed to restart {unit}: {msg}")
                emit_event("restart_failed", unit, user_mode=user_mode, error=str(msg)[:200])

        if timers is not None:
            try:
                for tunit, ttarget in timers.tick():
                    log(f"timer {tunit} triggered {ttarget}")
                    emit_event("timer", tunit, target=ttarget)
            except Exception as exc:  # noqa: BLE001 - scheduling must never stop supervision
                log(f"timer tick error: {exc}")

        sleep_until = time.monotonic() + POLL_INTERVAL
        while not stopping and time.monotonic() < sleep_until:
            time.sleep(0.1)

    log("supervisor stopping")
    return 0


if __name__ == "__main__":
    sys.exit(main())
