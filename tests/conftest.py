"""Shared pytest fixtures: load the repo modules without installing them."""

from __future__ import annotations

import importlib.util
import pathlib
import sys
from importlib.machinery import SourceFileLoader

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


def _load(name: str, path: pathlib.Path):
    loader = SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    loader.exec_module(module)
    return module


@pytest.fixture()
def shim(tmp_path, monkeypatch):
    """systemd_shim with its state/log dirs redirected into tmp_path."""
    module = _load("systemd_shim", ROOT / "systemd" / "systemd_shim.py")
    monkeypatch.setattr(module, "STATE_DIR", str(tmp_path / "state"))
    monkeypatch.setattr(module, "LOG_DIR", str(tmp_path / "logs"))
    return module


@pytest.fixture()
def timers(shim, tmp_path, monkeypatch):
    """systemd/timers.py bound to the patched shim with tmp state/unit roots."""
    sys.modules["systemd_shim"] = shim
    module = _load("timers", ROOT / "systemd" / "timers.py")
    monkeypatch.setattr(module, "STATE_FILE", str(tmp_path / "timers.json"))
    return module


@pytest.fixture()
def wrapper(shim, timers, monkeypatch):
    """systemctl-wrapper bound to the patched shim (module import is cached)."""
    sys.modules["systemd_shim"] = shim
    sys.modules["timers"] = timers
    module = _load("systemctl_wrapper", ROOT / "scripts" / "systemctl-wrapper")
    return module


@pytest.fixture()
def home(tmp_path):
    h = tmp_path / "home"
    (h / ".config" / "systemd" / "user").mkdir(parents=True)
    return str(h)


@pytest.fixture()
def backup(tmp_path):
    """telegram_persist module (no Telethon needed for the test backend)."""
    module = _load("telegram_persist", ROOT / "scripts" / "telegram_persist.py")
    return module
