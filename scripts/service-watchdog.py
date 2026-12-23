#!/usr/bin/env python3
"""Lightweight service supervisor for the simulated systemd units.

Replaces the old shell watchdog (which spawned systemctl3-core.py for every
unit every 15 seconds) with a single small Python process using systemd_shim
directly. Restarts crashed services according to their unit's Restart= and
RestartSec= settings, honours manual `systemctl stop`, and backs off on
crash loops.
"""

from __future__ import annotations

import glob
import os
import signal
import sys
import time

sys.path.insert(0, "/system-init/lib")
import systemd_shim as shim  # noqa: E402

POLL_INTERVAL = 1.5
SYSTEM_WANTS = "/etc/systemd/system/multi-user.target.wants"
USER_WANTS_GLOB = "/root/.config/systemd/user/*.wants/*.service"
RESTART_POLICIES = {"always", "on-success", "on-failure", "on-abnormal", "on-abort", "on-watchdog"}


def discover_units() -> list[tuple[str, bool]]:
    units: list[tuple[str, bool]] = []
    seen: set[tuple[str, bool]] = set()
    for path in sorted(glob.glob(os.path.join(SYSTEM_WANTS, "*.service"))):
        name = os.path.basename(path)
        key = (name, False)
        if key not in seen:
            seen.add(key)
            units.append(key)
    for path in sorted(glob.glob(USER_WANTS_GLOB)):
        name = os.path.basename(path)
        key = (name, True)
        if key not in seen:
            seen.add(key)
            units.append(key)
    return units


def main() -> int:
    stopping = False

    def _handle(signum, frame):  # noqa: ANN001, ARG001
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    print("[watchdog] service supervisor started", flush=True)
    state: dict[tuple[str, bool], dict] = {}
    while not stopping:
        now = time.monotonic()
        current = discover_units()
        current_keys = set(current)
        for key in list(state):
            if key not in current_keys:
                state.pop(key, None)

        for unit, user_mode in current:
            if stopping:
                break
            key = (unit, user_mode)
            active, _pid, st_data = shim.is_unit_active(unit, user_mode=user_mode)
            if active:
                state.pop(key, None)
                continue

            try:
                cfg = shim.load_unit_config(unit, user_mode=user_mode, home="/root") or {}
            except Exception:
                cfg = {}
            restart = str(cfg.get("restart") or "no").lower()
            if st_data.get("manual_stop") or restart not in RESTART_POLICIES:
                state.pop(key, None)
                continue

            restart_usec = float(cfg.get("restart_usec") or 100_000) / 1_000_000.0
            base_delay = max(0.5, min(restart_usec, 30.0))

            st = state.get(key)
            if st is None:
                state[key] = {"attempts": 0, "next_try": now + base_delay}
                continue
            if now < st["next_try"]:
                continue

            ok, msg = shim.start_unit(unit, user_mode=user_mode, home="/root")
            st["attempts"] += 1
            delay = min(base_delay * (2 ** min(st["attempts"] - 1, 4)), 60.0)
            st["next_try"] = time.monotonic() + delay
            if ok:
                print(f"[watchdog] restarted {unit} (attempt {st['attempts']}, backoff {delay:.1f}s)", flush=True)
            else:
                print(f"[watchdog] failed to restart {unit}: {msg}", flush=True)

        sleep_until = time.monotonic() + POLL_INTERVAL
        while not stopping and time.monotonic() < sleep_until:
            time.sleep(0.1)

    print("[watchdog] supervisor stopping", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
