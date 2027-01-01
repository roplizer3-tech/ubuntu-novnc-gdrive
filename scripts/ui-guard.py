#!/usr/bin/env python3
"""Performance guard for the desktop compositor.

Watches the container's CPU usage (cgroup v2 cpu.stat) and drops the expensive
visual effects when the machine is busy, then restores them when it is idle:

    busy  -> kill picom, write /run/ui-profile = lite
    idle  -> start picom again, write /run/ui-profile = full

This keeps the Miserable_Xfce look (shadows, rounded corners) without letting
software compositing starve the vdesk encoder on a 2 vCPU container.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

CGROUP_CPU_STAT = "/sys/fs/cgroup/cpu.stat"
PROFILE_FILE = "/run/ui-profile"
DESK_USER = os.environ.get("DESK_USER", "")
HOME = os.environ.get("HOME", "/root")
PICOM_CONF = os.path.join(HOME, ".config", "picom.conf")

SAMPLE_INTERVAL = 5.0
BUSY_SAMPLES = 4          # 20s of sustained load before disabling effects
IDLE_SAMPLES = 12         # 60s of calm before re-enabling
BUSY_THRESHOLD = 0.60     # fraction of one core
IDLE_THRESHOLD = 0.15

stopping = False


def _handle(signum, frame):  # noqa: ANN001, ARG001
    global stopping
    stopping = True


def read_usage_usec() -> int | None:
    try:
        with open(CGROUP_CPU_STAT, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("usage_usec "):
                    return int(line.split()[1])
    except (OSError, ValueError):
        return None
    return None


def picom_running() -> bool:
    try:
        out = subprocess.run(["pgrep", "-x", "picom"], capture_output=True, text=True, timeout=5)
        return out.returncode == 0
    except Exception:
        return False


def stop_picom() -> None:
    try:
        subprocess.run(["pkill", "-x", "picom"], timeout=5)
    except Exception:
        pass


def start_picom() -> None:
    if picom_running():
        return
    if not os.path.exists(PICOM_CONF):
        return
    cmd = ["picom", "--config", PICOM_CONF]
    if DESK_USER:
        # ui-guard runs as root; restart the compositor as the desktop user.
        try:
            import pwd
            pw = pwd.getpwnam(DESK_USER)
            cmd = ["setpriv", f"--reuid={pw.pw_uid}", f"--regid={pw.pw_gid}", "--init-groups"] + cmd
        except (KeyError, ImportError):
            pass
    try:
        subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


def write_profile(name: str) -> None:
    try:
        with open(PROFILE_FILE, "w", encoding="utf-8") as fh:
            fh.write(name + "\n")
    except OSError:
        pass


def main() -> int:
    signal.signal(signal.SIGTERM, _handle)
    signal.signal(signal.SIGINT, _handle)

    last = read_usage_usec()
    if last is None:
        print("[ui-guard] cgroup cpu.stat unavailable; guard idle", flush=True)
        return 0

    last_t = time.monotonic()
    busy = 0
    idle = 0
    profile = "full" if picom_running() else "lite"
    write_profile(profile)
    print(f"[ui-guard] started (profile={profile})", flush=True)

    while not stopping:
        time.sleep(SAMPLE_INTERVAL)
        now = read_usage_usec()
        t = time.monotonic()
        if now is None or t <= last_t:
            continue
        usage = (now - last) / 1e6 / (t - last_t)  # cores used (1.0 = one full core)
        last, last_t = now, t

        if usage >= BUSY_THRESHOLD:
            busy += 1
            idle = 0
        elif usage <= IDLE_THRESHOLD:
            idle += 1
            busy = 0
        else:
            busy = 0
            idle = 0

        if busy >= BUSY_SAMPLES and picom_running():
            print(f"[ui-guard] cpu {usage:.2f} cores -> disabling compositor", flush=True)
            stop_picom()
            write_profile("lite")
            profile = "lite"
            busy = 0

        if idle >= IDLE_SAMPLES and not picom_running() and profile != "full":
            start_picom()
            write_profile("full")
            profile = "full"
            idle = 0
            print("[ui-guard] idle -> compositor re-enabled", flush=True)

    print("[ui-guard] stopping", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
