#!/usr/bin/env python3
"""Make Chromium/Electron apps start normally for the desktop user.

The desktop runs as the unprivileged `vdesk` user (like a real Linux install),
so apps no longer refuse to run as root. Whether the Chromium sandbox itself
can be used depends on the container:

  * unprivileged user namespaces  -> namespace sandbox (works)
  * CAP_SYS_ADMIN + setuid helper -> SUID sandbox (works)
  * neither (default Docker/CranL)-> the kernel cannot sandbox at all

The desktop session probes this at login and writes the result to
$XDG_RUNTIME_DIR/sandbox-mode. This service makes sure every launcher honours
it, so the user never has to pass --no-sandbox by hand:

  * /etc/chromium.d/50-vdesk-sandbox  (Debian/Ubuntu chromium launcher)
  * ELECTRON_DISABLE_SANDBOX=1        (set by xstartup when needed)
  * wrappers for google-chrome, edge, brave... when the sandbox is unusable
  * chrome-sandbox helpers get root:root 4755 whenever they exist

It runs once at boot and then watches (cheap glob poll) so apps installed
later work on their first launch.
"""

from __future__ import annotations

import glob
import os
import stat
import sys
import time

DESK_USER = os.environ.get("VDESK_USER", "vdesk")
DESK_HOME = os.environ.get("VDESK_HOME", "/home/" + DESK_USER)

CHROMIUM_D = "/etc/chromium.d/50-vdesk-sandbox"
CHROMIUM_HOOK = """# vdesk OS: when the container kernel cannot sandbox (no user namespaces and
# no CAP_SYS_ADMIN for the setuid helper), Chromium refuses to start unless it
# is given --no-sandbox. The desktop session records the capability in
# $XDG_RUNTIME_DIR/sandbox-mode; on hosts that allow sandboxing nothing is
# added and the sandbox stays on.
if [ "$(cat "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/sandbox-mode" 2>/dev/null)" = "none" ]; then
  export CHROMIUM_FLAGS="${CHROMIUM_FLAGS:-} --no-sandbox"
fi
"""

WRAPPER_MARK = "# vdesk-sandbox-wrapper"
WRAPPER_TEMPLATE = """#!/bin/sh
# vdesk-sandbox-wrapper: adds --no-sandbox only when the kernel cannot sandbox.
# The real launcher lives next to this file as <name>.vdesk-real.
self="$0"
real="${self}.vdesk-real"
mode="$(cat "${XDG_RUNTIME_DIR:-/run/user/$(id -u)}/sandbox-mode" 2>/dev/null || true)"
if [ "$mode" = "none" ]; then
  exec "$real" --no-sandbox "$@"
fi
exec "$real" "$@"
"""

# Launchers that do not read /etc/chromium.d and would otherwise abort with
# "No usable sandbox!" on kernels where sandboxing is impossible.
LAUNCHERS = [
    "/usr/bin/google-chrome",
    "/usr/bin/google-chrome-stable",
    "/usr/bin/chromium-browser",
    "/usr/bin/microsoft-edge",
    "/usr/bin/microsoft-edge-stable",
    "/usr/bin/brave-browser",
    "/usr/bin/brave-browser-stable",
    "/usr/bin/vivaldi-stable",
    "/usr/bin/opera",
]

PATTERNS = [
    "/usr/lib/chromium/chrome-sandbox",
    "/usr/lib/chromium-browser/chrome-sandbox",
    "/usr/lib/*/chromium/chrome-sandbox",
    "/usr/lib/*/chrome-sandbox",
    "/usr/lib64/chromium/chrome-sandbox",
    "/opt/google/chrome/chrome-sandbox",
    "/opt/*/chrome-sandbox",
    "/opt/*/*/chrome-sandbox",
    "/opt/*/*/*/chrome-sandbox",
    "/usr/share/*/chrome-sandbox",
    "/usr/share/*/*/chrome-sandbox",
    "/usr/local/*/chrome-sandbox",
    "/usr/local/lib/*/chrome-sandbox",
    DESK_HOME + "/.local/share/*/chrome-sandbox",
    DESK_HOME + "/.local/share/*/*/chrome-sandbox",
    DESK_HOME + "/.config/*/chrome-sandbox",
    DESK_HOME + "/Applications/*/chrome-sandbox",
    DESK_HOME + "/Applications/*/*/chrome-sandbox",
]


def _candidates():
    seen = set()
    for pat in PATTERNS:
        try:
            matches = glob.glob(pat)
        except OSError:
            continue
        for path in matches:
            if path in seen:
                continue
            seen.add(path)
            yield path


def fix_suid(path: str) -> bool:
    """Return True when the helper was changed to root:root 4755."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    if not stat.S_ISREG(st.st_mode):
        return False
    changed = False
    if st.st_uid != 0 or st.st_gid != 0:
        try:
            os.chown(path, 0, 0)
            changed = True
        except OSError:
            return False
    if stat.S_IMODE(st.st_mode) != 0o4755:
        try:
            os.chmod(path, 0o4755)
            changed = True
        except OSError:
            return False
    return changed


def ensure_hook() -> bool:
    try:
        if os.path.isfile(CHROMIUM_D):
            with open(CHROMIUM_D, "r", encoding="utf-8") as fh:
                if "--no-sandbox" in fh.read():
                    return False
        os.makedirs(os.path.dirname(CHROMIUM_D), exist_ok=True)
        with open(CHROMIUM_D, "w", encoding="utf-8") as fh:
            fh.write(CHROMIUM_HOOK)
        os.chmod(CHROMIUM_D, 0o644)
        print(f"[sandbox-fixer] wrote {CHROMIUM_D}", flush=True)
        return True
    except OSError:
        return False


def _is_wrapper(path: str) -> bool:
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return WRAPPER_MARK in fh.read(512)
    except OSError:
        return False


def wrap_launcher(path: str) -> bool:
    """Wrap a Chrome-family launcher so it adds --no-sandbox when needed."""
    if not os.path.lexists(path):
        return False
    if not os.path.islink(path) and _is_wrapper(path):
        return False
    try:
        target = os.path.realpath(path)
        # Another launcher may already have been wrapped; follow its real file.
        if _is_wrapper(target):
            target = os.path.realpath(target + ".vdesk-real")
        if not os.path.exists(target) or _is_wrapper(target):
            return False
        real = path + ".vdesk-real"
        if os.path.islink(path):
            os.unlink(path)
            if not os.path.lexists(real):
                os.symlink(target, real)
        else:
            if os.path.exists(real):
                os.replace(path, real)  # package reinstall: refresh the target
            else:
                os.rename(path, real)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(WRAPPER_TEMPLATE)
        os.chmod(path, 0o755)
        os.chown(path, 0, 0)
        print(f"[sandbox-fixer] wrapped {path} -> {target}", flush=True)
        return True
    except OSError as exc:
        print(f"[sandbox-fixer] could not wrap {path}: {exc}", flush=True)
    return False


def scan() -> int:
    fixed = 0
    if ensure_hook():
        fixed += 1
    for path in _candidates():
        if fix_suid(path):
            fixed += 1
            print(f"[sandbox-fixer] {path} -> root:root 4755", flush=True)
    for path in LAUNCHERS:
        if wrap_launcher(path):
            fixed += 1
    return fixed


def main() -> int:
    if "--once" in sys.argv:
        n = scan()
        print(f"[sandbox-fixer] {n} change(s)", flush=True)
        return 0
    print("[sandbox-fixer] watching Chromium/Electron launchers", flush=True)
    while True:
        try:
            scan()
        except Exception as exc:  # pragma: no cover - keep the daemon alive
            print(f"[sandbox-fixer] scan error: {exc}", flush=True)
        time.sleep(4)


if __name__ == "__main__":
    sys.exit(main())
