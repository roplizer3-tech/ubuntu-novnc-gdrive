"""Tests for systemd/timers.py (calendar parser, scheduling, list-timers)."""

from __future__ import annotations

import os
import pathlib
import time

import pytest


def _write_unit(base: pathlib.Path, name: str, text: str) -> None:
    base.mkdir(parents=True, exist_ok=True)
    (base / name).write_text(text, encoding="utf-8")


@pytest.fixture()
def timer_env(timers, shim, tmp_path, monkeypatch):
    """Point the shim search path + timers discovery at a tmp system tree."""
    system_dir = tmp_path / "etc-systemd"
    system_dir.mkdir()
    monkeypatch.setattr(shim, "unit_search_paths",
                        lambda user_mode=True, home=None: [str(system_dir)])
    monkeypatch.setattr(timers, "SYSTEM_BASE", str(system_dir))
    monkeypatch.setattr(timers, "HOME_ROOT", str(tmp_path / "nohomes"))
    (system_dir / "multi-user.target.wants").mkdir()
    return system_dir


def test_calendar_parser(timers):
    base = time.mktime((2027, 1, 1, 12, 0, 0, 0, 0, -1))  # Friday noon
    fmt = lambda ts: time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))  # noqa: E731
    assert fmt(timers.parse_calendar("*-*-* 03:30:00", base)) == "2027-01-02 03:30:00"
    assert fmt(timers.parse_calendar("daily", base)) == "2027-01-02 00:00:00"
    assert fmt(timers.parse_calendar("minutely", base)) == "2027-01-01 12:01:00"
    assert fmt(timers.parse_calendar("hourly", base)) == "2027-01-01 13:00:00"
    assert fmt(timers.parse_calendar("*-*-* *:0/15:00", base)) == "2027-01-01 13:00:00"
    # Friday noon -> next weekday 09:00 is Monday
    assert fmt(timers.parse_calendar("Mon..Fri *-*-* 09:00:00", base)) == "2027-01-04 09:00:00"
    # exact date in the past has no next match
    assert timers.parse_calendar("2020-01-01 00:00:00", base) is None
    # yearly rolls over
    assert fmt(timers.parse_calendar("yearly", base)) == "2028-01-01 00:00:00"
    assert timers.parse_spec("not a spec") is None


def test_timer_fires_and_reschedules(timers, shim, timer_env):
    _write_unit(timer_env, "demo.service",
                "[Unit]\nDescription=Demo\n[Service]\nType=oneshot\nExecStart=/bin/true\n")
    _write_unit(timer_env, "demo.timer",
                "[Unit]\nDescription=Demo timer\n[Timer]\nOnUnitActiveSec=60\nUnit=demo.service\n"
                "[Install]\nWantedBy=multi-user.target\n")
    os.symlink(timer_env / "demo.timer",
               timer_env / "multi-user.target.wants" / "demo.timer")

    now = 1_800_000_000.0
    key = timers._key("demo.timer", False, "/root")
    # OnUnitActiveSec counts from the last activation: first run after 60s
    assert timers.tick(now=now, sync=True) == []
    state = timers._load_state()[key]
    assert state["next"] == pytest.approx(now + 60)

    # not due yet
    assert timers.tick(now=now + 30, sync=True) == []
    # due: fires and reschedules 60s after the run
    fired = timers.tick(now=now + 61, sync=True)
    assert fired == [("demo.timer", "demo.service")]
    state = timers._load_state()[key]
    assert state["last"] == now + 61 and state["count"] == 1
    assert state["next"] == pytest.approx(now + 61 + 60)
    assert timers.tick(now=now + 90, sync=True) == []
    fired = timers.tick(now=now + 122, sync=True)
    assert fired == [("demo.timer", "demo.service")]
    state = timers._load_state()[key]
    assert state["count"] == 2


def test_calendar_timer_waits_until_due(timers, shim, timer_env):
    _write_unit(timer_env, "cal.service",
                "[Unit]\nDescription=Cal\n[Service]\nType=oneshot\nExecStart=/bin/true\n")
    _write_unit(timer_env, "cal.timer",
                "[Unit]\nDescription=Cal timer\n[Timer]\nOnCalendar=*-*-* 03:30:00\n"
                "[Install]\nWantedBy=multi-user.target\n")
    os.symlink(timer_env / "cal.timer", timer_env / "multi-user.target.wants" / "cal.timer")

    now = time.mktime((2027, 1, 1, 12, 0, 0, 0, 0, -1))
    assert timers.tick(now=now, sync=True) == []
    state = timers._load_state()[timers._key("cal.timer", False, "/root")]
    expected = time.mktime((2027, 1, 2, 3, 30, 0, 0, 0, -1))
    assert state["next"] == pytest.approx(expected)
    fired = timers.tick(now=expected + 1, sync=True)
    assert fired == [("cal.timer", "cal.service")]
    state = timers._load_state()[timers._key("cal.timer", False, "/root")]
    assert state["last"] == expected + 1
    assert state["next"] == pytest.approx(expected + 86400)


def test_stopped_timer_is_skipped(timers, shim, timer_env):
    _write_unit(timer_env, "stop.service",
                "[Unit]\nDescription=Stop\n[Service]\nType=oneshot\nExecStart=/bin/true\n")
    _write_unit(timer_env, "stop.timer",
                "[Unit]\nDescription=Stop timer\n[Timer]\nOnActiveSec=0\n"
                "[Install]\nWantedBy=multi-user.target\n")
    os.symlink(timer_env / "stop.timer", timer_env / "multi-user.target.wants" / "stop.timer")
    shim.stop_unit("stop.timer", user_mode=False)
    assert timers.tick(now=time.time(), sync=True) == []


def test_wrapper_list_timers(wrapper, timers, shim, timer_env, capsys):
    _write_unit(timer_env, "listed.service",
                "[Unit]\nDescription=Listed\n[Service]\nType=oneshot\nExecStart=/bin/true\n")
    _write_unit(timer_env, "listed.timer",
                "[Unit]\nDescription=Listed timer\n[Timer]\nOnCalendar=*-*-* 04:15:00\n"
                "[Install]\nWantedBy=multi-user.target\n")
    os.symlink(timer_env / "listed.timer", timer_env / "multi-user.target.wants" / "listed.timer")
    opts = {
        "user": False, "system": True, "machine": None, "quiet": False, "now": False,
        "value": False, "version": False, "properties": [], "raw_clean": [],
    }
    rc = wrapper.run_unit_mode(opts, ["list-timers"], user_mode=False, home="/root")
    out = capsys.readouterr().out
    assert rc == 0
    assert "listed.timer" in out
    assert "listed.service" in out
    assert "04:15:00" in out
    assert "1 timers listed" in out
