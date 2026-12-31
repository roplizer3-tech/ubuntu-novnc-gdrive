"""Tests for gateway/desk_bridge.py (clipboard + file sharing bridge)."""

from __future__ import annotations

import http.client
import importlib.util
import json
import os
import pathlib
import threading
import urllib.parse

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = REPO / "gateway" / "desk_bridge.py"


def _load():
    spec = importlib.util.spec_from_file_location("desk_bridge", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def bridge(tmp_path, monkeypatch):
    mod = _load()
    monkeypatch.setattr(mod, "HOME", str(tmp_path))
    monkeypatch.setattr(mod, "DEFAULT_DIR", str(tmp_path / "Desktop"))
    (tmp_path / "Desktop").mkdir()
    server = mod.ThreadingHTTPServer(("127.0.0.1", 0), mod.BridgeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield mod, server.server_address[1], tmp_path
    server.shutdown()
    server.server_close()


def _req(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    conn.close()
    return res.status, data


def test_healthz(bridge):
    _mod, port, _tmp = bridge
    code, data = _req(port, "GET", "/healthz")
    assert code == 200
    assert json.loads(data) == {"ok": True}


def test_file_listing_upload_download_delete(bridge):
    _mod, port, tmp = bridge
    desktop = tmp / "Desktop"

    code, data = _req(port, "GET", "/files")
    assert code == 200
    listing = json.loads(data)
    assert listing["path"] == str(desktop)
    assert listing["entries"] == []

    code, data = _req(port, "POST", "/files/upload?path=" + urllib.parse.quote(str(desktop)) + "&name=hello.txt", b"hello world")
    assert code == 200
    up = json.loads(data)
    assert up["ok"] is True and up["size"] == 11
    assert (desktop / "hello.txt").read_bytes() == b"hello world"

    code, data = _req(port, "GET", "/files?path=" + urllib.parse.quote(str(desktop)))
    names = [e["name"] for e in json.loads(data)["entries"]]
    assert "hello.txt" in names

    code, data = _req(port, "GET", "/files/download?path=" + urllib.parse.quote(str(desktop / "hello.txt")))
    assert code == 200
    assert data == b"hello world"

    code, _ = _req(port, "POST", "/files/delete", json.dumps({"path": str(desktop / "hello.txt")}).encode(), {"Content-Type": "application/json"})
    assert code == 200
    assert not (desktop / "hello.txt").exists()


def test_mkdir_and_protected_delete(bridge):
    _mod, port, tmp = bridge
    target = tmp / "Desktop" / "new folder"
    code, data = _req(port, "POST", "/files/mkdir", json.dumps({"path": str(target)}).encode(), {"Content-Type": "application/json"})
    assert code == 200
    assert target.is_dir()

    code, data = _req(port, "POST", "/files/delete", json.dumps({"path": str(tmp)}).encode(), {"Content-Type": "application/json"})
    assert code == 403
    assert tmp.is_dir()


def test_clipboard_roundtrip_with_fake_xclip(bridge, tmp_path, monkeypatch):
    mod, port, _tmp = bridge
    clip_file = tmp_path / "clip.txt"
    args_file = tmp_path / "xclip.args"
    fake = tmp_path / "xclip"
    fake.write_text(
        "#!/bin/sh\n"
        "printf '%s\\n' \"$*\" >> \"$FAKE_XCLIP_ARGS\"\n"
        "case \"$*\" in\n"
        "  *-o*) cat \"$FAKE_CLIP_FILE\" 2>/dev/null ;;\n"
        "  *-i*) cat > \"$FAKE_CLIP_FILE\" ;;\n"
        "esac\n"
    )
    fake.chmod(0o755)
    monkeypatch.setenv("FAKE_CLIP_FILE", str(clip_file))
    monkeypatch.setenv("FAKE_XCLIP_ARGS", str(args_file))
    monkeypatch.setattr(mod, "XCLIP", str(fake))

    code, data = _req(
        port, "POST", "/clipboard",
        json.dumps({"text": "hello من الجهاز"}).encode(),
        {"Content-Type": "application/json"},
    )
    assert code == 200
    assert json.loads(data)["ok"] is True
    assert clip_file.read_text() == "hello من الجهاز"

    code, data = _req(port, "GET", "/clipboard")
    assert code == 200
    assert json.loads(data)["text"] == "hello من الجهاز"

    # X11 target must be UTF8_STRING: GTK/Qt apps never answer the MIME name
    # "UTF-8", which is what made the clipboard silently empty before.
    args = args_file.read_text()
    assert args.count("-t UTF8_STRING") == 2
    assert "-t UTF-8\n" not in args


def test_chunked_upload_out_of_order(bridge):
    _mod, port, tmp = bridge
    desktop = tmp / "Desktop"
    data = bytes((i * 7) & 0xFF for i in range(2 * 1024 * 1024 + 12345))
    code, resp = _req(
        port, "POST", "/files/upload/init",
        json.dumps({"dir": str(desktop), "name": "big.bin", "size": len(data)}).encode(),
        {"Content-Type": "application/json"},
    )
    assert code == 200
    info = json.loads(resp)
    uid, chunk = info["id"], info["chunk_size"]
    assert chunk == 1024 * 1024
    offsets = list(range(0, len(data), chunk))
    assert len(offsets) == 3
    for off in reversed(offsets):  # parallel chunks can finish in any order
        body = data[off:off + chunk]
        code, resp = _req(port, "PUT", f"/files/upload/chunk?id={uid}&offset={off}", body)
        assert code == 200
        assert json.loads(resp)["ok"] is True
    code, resp = _req(
        port, "POST", "/files/upload/finish",
        json.dumps({"id": uid}).encode(), {"Content-Type": "application/json"},
    )
    assert code == 200
    out = json.loads(resp)
    assert out["path"] == str(desktop / "big.bin")
    assert (desktop / "big.bin").read_bytes() == data


def test_chunked_upload_incomplete_and_abort(bridge):
    _mod, port, tmp = bridge
    desktop = tmp / "Desktop"
    code, resp = _req(
        port, "POST", "/files/upload/init",
        json.dumps({"dir": str(desktop), "name": "part.bin", "size": 100}).encode(),
        {"Content-Type": "application/json"},
    )
    uid = json.loads(resp)["id"]
    code, resp = _req(port, "PUT", f"/files/upload/chunk?id={uid}&offset=0", b"x" * 50)
    assert code == 200
    code, resp = _req(
        port, "POST", "/files/upload/finish",
        json.dumps({"id": uid}).encode(), {"Content-Type": "application/json"},
    )
    assert code == 400
    assert json.loads(resp)["error"] == "incomplete"
    code, resp = _req(
        port, "POST", "/files/upload/abort",
        json.dumps({"id": uid}).encode(), {"Content-Type": "application/json"},
    )
    assert code == 200
    assert not list(desktop.glob(".vdesk-*.part"))


def test_rename_and_bulk_delete(bridge):
    _mod, port, tmp = bridge
    desktop = tmp / "Desktop"
    (desktop / "a.txt").write_text("a")
    (desktop / "b.txt").write_text("b")
    code, resp = _req(
        port, "POST", "/files/rename",
        json.dumps({"path": str(desktop / "a.txt"), "name": "renamed.txt"}).encode(),
        {"Content-Type": "application/json"},
    )
    assert code == 200
    assert (desktop / "renamed.txt").read_text() == "a"
    assert not (desktop / "a.txt").exists()
    code, _ = _req(
        port, "POST", "/files/rename",
        json.dumps({"path": str(desktop / "renamed.txt"), "name": "b.txt"}).encode(),
        {"Content-Type": "application/json"},
    )
    assert code == 409
    code, resp = _req(
        port, "POST", "/files/delete",
        json.dumps({"paths": [str(desktop / "renamed.txt"), str(desktop / "b.txt")]}).encode(),
        {"Content-Type": "application/json"},
    )
    assert code == 200
    assert json.loads(resp)["deleted"] == 2
    assert list(desktop.iterdir()) == []


def test_download_x_accel_redirect(bridge, monkeypatch):
    mod, port, tmp = bridge
    desktop = tmp / "Desktop"
    (desktop / "my file.txt").write_text("hello")
    monkeypatch.setattr(mod, "ACCEL", True)
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request("GET", "/files/download?path=" + urllib.parse.quote(str(desktop / "my file.txt")))
    res = conn.getresponse()
    body = res.read()
    conn.close()
    assert res.status == 200
    assert body == b""
    assert res.getheader("X-Accel-Redirect") == "/_files_internal" + urllib.parse.quote(str(desktop / "my file.txt"), safe="/")
    assert "my%20file.txt" in res.getheader("Content-Disposition")
