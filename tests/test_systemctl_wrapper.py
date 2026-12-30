"""Tests for systemctl-wrapper (is-failed, list-unit-files, mask/unmask)."""

from __future__ import annotations

import pathlib


def write_unit(home: str, name: str, exec_start: str, **extra) -> None:
    lines = ["[Unit]", f"Description={name}", "", "[Service]", "Type=simple", f"ExecStart={exec_start}"]
    for key, value in extra.items():
        lines.append(f"{key}={value}")
    lines += ["", "[Install]", "WantedBy=default.target", ""]
    path = pathlib.Path(home) / ".config" / "systemd" / "user" / f"{name}.service"
    path.write_text("\n".join(lines), encoding="utf-8")


def opts(**kw):
    base = {
        "user": True,
        "system": False,
        "machine": None,
        "quiet": False,
        "now": False,
        "value": False,
        "version": False,
        "properties": [],
        "raw_clean": [],
    }
    base.update(kw)
    return base


def test_is_failed_reports_failed_unit(wrapper, shim, home, capsys):
    write_unit(home, "crasher", "/bin/false")
    shim.start_unit("crasher.service", user_mode=True, home=home)
    rc = wrapper.run_unit_mode(opts(), ["is-failed", "crasher.service"], user_mode=True, home=home)
    out = capsys.readouterr().out.strip()
    assert out == "failed"
    assert rc == 0


def test_is_failed_active_unit_returns_nonzero(wrapper, shim, home, capsys):
    write_unit(home, "sleeper", "/bin/sleep 30")
    shim.start_unit("sleeper.service", user_mode=True, home=home)
    rc = wrapper.run_unit_mode(opts(), ["is-failed", "sleeper.service"], user_mode=True, home=home)
    out = capsys.readouterr().out.strip()
    assert out == "active"
    assert rc == 1
    shim.stop_unit("sleeper.service", user_mode=True)


def test_is_failed_inactive_unit(wrapper, shim, home, capsys):
    write_unit(home, "idle", "/bin/sleep 30")
    rc = wrapper.run_unit_mode(opts(), ["is-failed", "idle.service"], user_mode=True, home=home)
    out = capsys.readouterr().out.strip()
    assert out == "inactive"
    assert rc == 1


def test_list_unit_files_reports_real_state(wrapper, shim, home, capsys):
    write_unit(home, "a", "/bin/sleep 30")
    write_unit(home, "b", "/bin/sleep 30")
    write_unit(home, "c", "/bin/sleep 30")
    shim.enable_unit("a.service", user_mode=True, home=home)
    shim.mask_unit("c.service", user_mode=True, home=home)

    rc = wrapper.run_unit_mode(opts(), ["list-unit-files"], user_mode=True, home=home)
    assert rc == 0
    lines = {line.split()[0]: line.split()[1] for line in capsys.readouterr().out.strip().splitlines()}
    assert lines["a.service"] == "enabled"
    assert lines["b.service"] == "disabled"
    assert lines["c.service"] == "masked"


def test_mask_and_unmask_commands(wrapper, shim, home):
    write_unit(home, "svc", "/bin/sleep 30")
    assert wrapper.run_unit_mode(opts(), ["mask", "svc.service"], user_mode=True, home=home) == 0
    assert shim.is_unit_masked("svc.service", user_mode=True, home=home) is True
    assert wrapper.run_unit_mode(opts(), ["unmask", "svc.service"], user_mode=True, home=home) == 0
    assert shim.is_unit_masked("svc.service", user_mode=True, home=home) is False


def test_is_enabled_reports_masked(wrapper, shim, home, capsys):
    write_unit(home, "svc", "/bin/sleep 30")
    shim.mask_unit("svc.service", user_mode=True, home=home)
    rc = wrapper.run_unit_mode(opts(), ["is-enabled", "svc.service"], user_mode=True, home=home)
    assert capsys.readouterr().out.strip() == "masked"
    assert rc == 1
