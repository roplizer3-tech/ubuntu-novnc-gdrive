"""Tests for scripts/journalctl (since/until filters, merge, -o cat)."""

from __future__ import annotations

import importlib.util
import pathlib
from importlib.machinery import SourceFileLoader
import sys
import time

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "journalctl"


@pytest.fixture()
def journal(shim, tmp_path, monkeypatch):
    sys.modules["systemd_shim"] = shim
    logdir = tmp_path / "logs"
    logdir.mkdir()
    monkeypatch.setenv("VDESK_JOURNAL_DIR", str(logdir))
    loader = SourceFileLoader("journalctl_script", str(SCRIPT))
    spec = importlib.util.spec_from_loader("journalctl_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    mod.LOG_DIR = str(logdir)
    return mod, logdir


def _log(logdir, unit, sections):
    """sections: [(timestamp_str, [lines...])]"""
    text = ""
    for ts, lines in sections:
        text += f"\n=== Starting {unit} at {ts} ===\n" + "".join(l + "\n" for l in lines)
    esc = sys.modules["systemd_shim"].escape_unit_name(unit)
    (logdir / f"{esc}.log").write_text(text, encoding="utf-8")


def _run(mod, monkeypatch, capsys, *argv):
    monkeypatch.setattr(sys, "argv", ["journalctl", *argv])
    rc = mod.main()
    return rc, capsys.readouterr().out


def test_unit_tail_and_headers(journal, monkeypatch, capsys):
    mod, logdir = journal
    _log(logdir, "alpha.service", [("2027-01-01 10:00:00", ["a1", "a2"]),
                                   ("2027-01-01 11:00:00", ["a3"])])
    rc, out = _run(mod, monkeypatch, capsys, "-u", "alpha.service", "-n", "2")
    assert rc == 0
    assert out.splitlines() == ["a2", "a3"]


def test_since_and_until_filter(journal, monkeypatch, capsys):
    mod, logdir = journal
    _log(logdir, "beta.service", [("2027-01-01 10:00:00", ["b1"]),
                                  ("2027-01-01 12:00:00", ["b2"]),
                                  ("2027-01-01 14:00:00", ["b3"])])
    rc, out = _run(mod, monkeypatch, capsys, "-u", "beta.service",
                   "--since", "2027-01-01 11:00:00", "--until", "2027-01-01 13:00:00", "-n", "100")
    lines = [l for l in out.splitlines() if l and not l.startswith("===")]
    assert lines == ["b2"]
    # relative since ("-1h") keeps recent lines only
    now = time.time()
    ts = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now - 600))
    _log(logdir, "rel.service", [(ts, ["old"])])
    rc, out = _run(mod, monkeypatch, capsys, "-u", "rel.service", "--since", "-5min", "-n", "100")
    assert "old" not in out


def test_cat_output_skips_headers(journal, monkeypatch, capsys):
    mod, logdir = journal
    _log(logdir, "gamma.service", [("2027-01-01 10:00:00", ["g1"])])
    rc, out = _run(mod, monkeypatch, capsys, "-u", "gamma.service", "-o", "cat", "-n", "100")
    assert out.strip() == "g1"


def test_multiple_units_merged_chronologically(journal, monkeypatch, capsys):
    mod, logdir = journal
    _log(logdir, "one.service", [("2027-01-01 10:00:00", ["one-early"])])
    _log(logdir, "two.service", [("2027-01-01 09:00:00", ["two-earlier"]),
                                 ("2027-01-01 11:00:00", ["two-late"])])
    rc, out = _run(mod, monkeypatch, capsys, "-u", "one.service", "-u", "two.service", "-n", "100")
    lines = [l for l in out.splitlines() if l and not l.startswith("===")]
    assert lines == ["two-earlier", "one-early", "two-late"]
