"""Unit tests for the systemd simulator (systemd_shim.py)."""

from __future__ import annotations

import os
import pathlib
import time

import pytest


def write_unit(home: str, name: str, exec_start: str, **extra) -> None:
    lines = [
        "[Unit]",
        f"Description={name}",
        "",
        "[Service]",
        "Type=simple",
        f"ExecStart={exec_start}",
    ]
    for key, value in extra.items():
        lines.append(f"{key}={value}")
    lines += ["", "[Install]", "WantedBy=default.target", ""]
    path = pathlib.Path(home) / ".config" / "systemd" / "user" / f"{name}.service"
    path.write_text("\n".join(lines), encoding="utf-8")


def test_systemd_version_is_not_ubuntu(shim):
    assert "ubuntu" not in shim.SYSTEMD_VERSION.lower()


def test_start_stop_marks_manual_stop(shim, home):
    write_unit(home, "sleeper", "/bin/sleep 30")
    ok, msg = shim.start_unit("sleeper.service", user_mode=True, home=home)
    assert ok, msg
    active, pid, _ = shim.is_unit_active("sleeper.service", user_mode=True)
    assert active and pid > 0

    ok, _ = shim.stop_unit("sleeper.service", user_mode=True)
    assert ok
    active, _, state = shim.is_unit_active("sleeper.service", user_mode=True)
    assert not active
    assert state.get("manual_stop") is True
    assert state.get("failed") is False


def test_crash_sets_failed_state(shim, home):
    write_unit(home, "crasher", "/bin/false")
    ok, _ = shim.start_unit("crasher.service", user_mode=True, home=home)
    assert ok is False
    active, _, state = shim.is_unit_active("crasher.service", user_mode=True)
    assert not active
    assert state.get("failed") is True
    assert state.get("last_exit_code") == 1

    prop = shim.get_unit_property(
        "crasher.service", "org.freedesktop.systemd1.Unit", "ActiveState", user_mode=True, home=home
    )
    assert prop == ("s", "failed")


def test_restart_counter_increments(shim, home):
    write_unit(home, "flaky", "/bin/false")
    shim.start_unit("flaky.service", user_mode=True, home=home)
    shim.start_unit("flaky.service", user_mode=True, home=home)
    _, _, state = shim.is_unit_active("flaky.service", user_mode=True)
    assert state.get("restarts") == 1


def test_mask_unmask(shim, home):
    write_unit(home, "svc", "/bin/sleep 30")
    assert shim.is_unit_masked("svc.service", user_mode=True, home=home) is False

    ok, _ = shim.mask_unit("svc.service", user_mode=True, home=home)
    assert ok
    assert shim.is_unit_masked("svc.service", user_mode=True, home=home) is True
    # A masked unit cannot be loaded any more.
    assert shim.load_unit_config("svc.service", user_mode=True, home=home) is None

    ok, _ = shim.unmask_unit("svc.service", user_mode=True, home=home)
    assert ok
    assert shim.is_unit_masked("svc.service", user_mode=True, home=home) is False
    assert shim.load_unit_config("svc.service", user_mode=True, home=home) is not None


def test_enable_disable(shim, home):
    write_unit(home, "svc", "/bin/sleep 30")
    ok, _ = shim.enable_unit("svc.service", user_mode=True, home=home)
    assert ok
    assert shim.is_unit_enabled("svc.service", user_mode=True, home=home) is True
    shim.disable_unit("svc.service", user_mode=True, home=home)
    assert shim.is_unit_enabled("svc.service", user_mode=True, home=home) is False


def test_proc_metrics_sum_whole_process_group(shim, home):
    # The shell forks a child; metrics must count both processes.
    write_unit(home, "forker", "/bin/sh -c '/bin/sleep 30 & /bin/sleep 30'")
    ok, msg = shim.start_unit("forker.service", user_mode=True, home=home)
    assert ok, msg
    time.sleep(0.4)
    active, pid, _ = shim.is_unit_active("forker.service", user_mode=True)
    assert active
    tasks, rss, cmdline = shim._read_proc_metrics(pid)
    assert tasks >= 2
    assert rss > 0
    assert cmdline
    shim.stop_unit("forker.service", user_mode=True)
