"""Tests for scripts/session-keeper.py (live desktop session save/restore)."""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import sys
import time

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "session-keeper.py"


def _load():
    spec = importlib.util.spec_from_file_location("session_keeper", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_parse_wmctrl_real_format():
    sk = _load()
    out = (
        "0x01e00003  0 673 4 103 854 524 245546f20097 Terminal\n"
        "0x01400003 -1 611 0 0 1280 27 245546f20097 xfce4-panel\n"
        "0x0120001b -1 625 0 0 1280 720 245546f20097 Desktop\n"
        "garbage line\n"
        "0x03a00005  0 10 10 100 100 notanumber host title\n"
    )
    wins = sk.parse_wmctrl(out)
    assert len(wins) == 3
    assert wins[0] == {
        "id": "0x01e00003", "desktop": 0, "pid": 673,
        "x": 4, "y": 103, "w": 854, "h": 524,
        "host": "245546f20097", "title": "Terminal",
    }
    assert wins[1]["desktop"] == -1 and wins[1]["pid"] == 611
    assert wins[1]["w"] == 1280 and wins[1]["h"] == 27
    assert wins[2]["pid"] == 625


def test_build_restore_cmd_chromium_and_terminal():
    sk = _load()
    chrom = sk.build_restore_cmd({"cmdline": ["/usr/bin/chromium", "--no-sandbox"], "cwd": "/root"})
    assert chrom[-1] == "--restore-last-session"
    # already present: not duplicated
    chrom2 = sk.build_restore_cmd({"cmdline": ["chromium", "--restore-last-session"], "cwd": "/root"})
    assert chrom2.count("--restore-last-session") == 1

    term = sk.build_restore_cmd({"cmdline": ["xfce4-terminal"], "cwd": "/root"})
    assert "--working-directory=/root" in term
    term2 = sk.build_restore_cmd({"cmdline": ["xfce4-terminal", "--working-directory=/tmp"], "cwd": "/root"})
    assert sum(a.startswith("--working-directory") for a in term2) == 1


def test_is_skipped_filters_desktop_infrastructure():
    sk = _load()
    assert sk._is_skipped(["xfwm4"])
    assert sk._is_skipped(["xfce4-panel", "--sm-client-id", "x"])
    assert sk._is_skipped(["python3", "/system-init/scripts/ui-guard.py"])
    assert sk._is_skipped([])
    assert not sk._is_skipped(["xfce4-terminal"])
    assert not sk._is_skipped(["/usr/bin/chromium", "--restore-last-session"])


def _make_fake_wmctrl(tmp_path: pathlib.Path, windows: str) -> pathlib.Path:
    path = tmp_path / "wmctrl"
    path.write_text(
        "#!/bin/sh\n"
        "case \"$1\" in\n"
        "  -m) exit 0 ;;\n"
        "  -l) printf '%s\\n' '" + windows.replace("'", "'\\''") + "'; exit 0 ;;\n"
        "  *) exit 0 ;;\n"
        "esac\n"
    )
    path.chmod(0o755)
    return path


def test_snapshot_captures_open_window(tmp_path, monkeypatch):
    sk = _load()
    sleeper = subprocess.Popen(["sleep", "30"])
    try:
        windows = f"0x03a00003  0 {sleeper.pid} 10 20 500 400 host Sleep Window"
        fake = _make_fake_wmctrl(tmp_path, windows)
        monkeypatch.setenv("WMCTRL_BIN", str(fake))
        monkeypatch.setattr(sk, "WMCTRL", str(fake))
        monkeypatch.setenv("SESSION_DIR", str(tmp_path / "session"))
        monkeypatch.setattr(sk, "SESSION_DIR", str(tmp_path / "session"))
        monkeypatch.setattr(sk, "SNAPSHOT_PATH", str(tmp_path / "session" / "session.json"))

        data = sk.snapshot()
        assert len(data["windows"]) == 1
        entry = data["windows"][0]
        assert entry["cmdline"][0].endswith("sleep")
        assert entry["cmdline"][1] == "30"
        assert entry["w"] == 500 and entry["h"] == 400
        assert (tmp_path / "session" / "session.json").exists()
    finally:
        sleeper.terminate()
        sleeper.wait(timeout=5)


def test_restore_relaunches_saved_app(tmp_path, monkeypatch):
    sk = _load()
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    marker = tmp_path / "marker"
    cmd = [sys.executable, "-c", f"open({str(marker)!r}, 'w').write('up'); import time; time.sleep(5)"]
    (session_dir / "session.json").write_text(json.dumps({
        "version": 1,
        "windows": [{
            "pid": 999999, "cmdline": cmd, "cwd": str(tmp_path), "env": {},
            "desktop": 0, "x": 10, "y": 20, "w": 300, "h": 200, "title": "t",
        }],
        "units": [],
    }))
    fake = _make_fake_wmctrl(tmp_path, "")
    monkeypatch.setenv("WMCTRL_BIN", str(fake))
    monkeypatch.setattr(sk, "WMCTRL", str(fake))
    monkeypatch.setenv("SESSION_GEOMETRY_TIMEOUT", "0.5")
    monkeypatch.setattr(sk, "SESSION_DIR", str(session_dir))
    monkeypatch.setattr(sk, "SNAPSHOT_PATH", str(session_dir / "session.json"))
    monkeypatch.setattr(sk, "GEOMETRY_TIMEOUT", 0.5)

    rc = sk.restore()
    assert rc == 0
    deadline = time.time() + 5
    while time.time() < deadline and not marker.exists():
        time.sleep(0.05)
    assert marker.exists(), "restore did not relaunch the saved process"


def test_restore_without_snapshot_is_noop(tmp_path, monkeypatch):
    sk = _load()
    monkeypatch.setattr(sk, "SESSION_DIR", str(tmp_path))
    monkeypatch.setattr(sk, "SNAPSHOT_PATH", str(tmp_path / "missing.json"))
    assert sk.restore() == 0


def test_status_reports_saved_session(tmp_path, monkeypatch, capsys):
    sk = _load()
    p = tmp_path / "session.json"
    p.write_text(json.dumps({
        "version": 1, "saved_at": 123,
        "windows": [{"cmdline": ["xfce4-terminal"], "cwd": "/root", "x": 0, "y": 0, "w": 800, "h": 600, "desktop": 0}],
        "units": [{"unit": "mybot.service", "user": False}],
    }))
    monkeypatch.setattr(sk, "SNAPSHOT_PATH", str(p))
    assert sk.status() == 0
    out = capsys.readouterr().out
    assert "xfce4-terminal" in out
    assert "mybot.service" in out


def test_snapshot_keeps_previous_when_wm_unavailable(tmp_path, monkeypatch):
    sk = _load()
    session = tmp_path / "session"
    session.mkdir()
    prev = {"version": 1, "saved_at": 1, "windows": [{"cmdline": ["xfce4-terminal"]}], "units": []}
    (session / "session.json").write_text(json.dumps(prev))
    fake = tmp_path / "wmctrl_fail"
    fake.write_text("#!/bin/sh\nexit 1\n")
    fake.chmod(0o755)
    monkeypatch.setattr(sk, "WMCTRL", str(fake))
    monkeypatch.setattr(sk, "SESSION_DIR", str(session))
    monkeypatch.setattr(sk, "SNAPSHOT_PATH", str(session / "session.json"))

    out = sk.snapshot()
    assert out["windows"] == [{"cmdline": ["xfce4-terminal"]}]
    assert json.loads((session / "session.json").read_text())["windows"] == [{"cmdline": ["xfce4-terminal"]}]
