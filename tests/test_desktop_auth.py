"""Tests for scripts/desktop_auth.py password verification + hot reload."""

from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import pathlib
import time

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "desktop_auth.py"


def _load(tmp_path, monkeypatch, payload):
    path = tmp_path / "auth.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    monkeypatch.setenv("VDESK_AUTH_JSON", str(path))
    spec = importlib.util.spec_from_file_location("desktop_auth_tested", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, path


def test_plaintext_login_and_hash_override(tmp_path, monkeypatch):
    mod, path = _load(tmp_path, monkeypatch, {"password": "1928", "cookie_secret": "00" * 32})
    assert mod.verify_password("1928")
    assert not mod.verify_password("wrong")

    salt = "abcd1234"
    iterations = 1000
    dk = hashlib.pbkdf2_hmac("sha256", b"new-secret", salt.encode(), iterations).hex()
    hashed = f"pbkdf2_sha256${iterations}${salt}${dk}"
    path.write_text(json.dumps({"password_hash": hashed, "cookie_secret": "00" * 32}), encoding="utf-8")
    os.utime(path, (time.time() + 5, time.time() + 5))

    # reloaded without a restart: the new password works, the old one does not
    assert mod.verify_password("new-secret")
    assert not mod.verify_password("1928")
    # tokens still verify with the preserved cookie secret
    token = mod._make_token()
    assert mod._valid_token(token)
