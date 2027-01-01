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


def _post_json(port: int, path: str, payload: dict):
    return _req(port, "POST", path, json.dumps(payload).encode(), {"Content-Type": "application/json"})


def test_apps_listing_icon_and_launch(bridge, tmp_path, monkeypatch):
    import types

    mod, port, tmp = bridge
    apps_dir = tmp / "applications"
    apps_dir.mkdir()
    (apps_dir / "firefox.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Firefox\nName[ar]=فايرفوكس\n"
        "Comment=Web Browser\nExec=/usr/bin/firefox --new-window %u\nIcon=firefox\n"
        "Categories=Network;WebBrowser;\n",
        encoding="utf-8",
    )
    (apps_dir / "hidden.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Hidden\nExec=true\nNoDisplay=true\n",
        encoding="utf-8",
    )
    (apps_dir / "term.desktop").write_text(
        "[Desktop Entry]\nType=Application\nName=Terminal\nExec=xfce4-terminal\nTerminal=true\n",
        encoding="utf-8",
    )
    icons = tmp / "icons" / "hicolor" / "48x48" / "apps"
    icons.mkdir(parents=True)
    (icons / "firefox.png").write_bytes(b"\x89PNG\r\n\x1a\nfake")
    monkeypatch.setattr(mod, "APP_DIRS", [str(apps_dir)])
    monkeypatch.setattr(mod, "ICON_ROOTS", [str(tmp / "icons")])
    mod.ICON_INDEX["map"] = {}
    mod.ICON_INDEX["at"] = 0.0

    code, data = _req(port, "GET", "/apps")
    assert code == 200
    apps = {a["id"]: a for a in json.loads(data)["apps"]}
    assert set(apps) == {"firefox", "term"}
    assert apps["firefox"]["names"]["ar"] == "فايرفوكس"
    assert apps["term"]["terminal"] is True

    code, data = _req(port, "GET", "/apps/icon?name=firefox&size=48")
    assert code == 200 and data.startswith(b"\x89PNG")
    assert _req(port, "GET", "/apps/icon?name=missing")[0] == 404

    launched = {}

    class FakePopen:
        pid = 4242

        def __init__(self, cmd, **kw):
            launched["cmd"] = cmd
            launched["kw"] = kw

    monkeypatch.setattr(mod.subprocess, "Popen", FakePopen)
    monkeypatch.setattr(mod, "_desk_ids", lambda: None)

    code, data = _post_json(port, "/apps/launch", {"id": "firefox"})
    out = json.loads(data)
    assert code == 200 and out["ok"] and out["pid"] == 4242
    assert launched["cmd"] == ["/usr/bin/firefox", "--new-window"]

    code, data = _post_json(port, "/apps/launch", {"id": "term"})
    assert code == 200
    assert launched["cmd"][0] == "xfce4-terminal"
    assert launched["cmd"][1].startswith("--command=")
    assert _post_json(port, "/apps/launch", {"id": "nope"})[0] == 404


def test_setup_status_apply_and_password(bridge, tmp_path, monkeypatch):
    import types

    mod, port, tmp = bridge
    state = tmp / "state"
    monkeypatch.setattr(mod, "STATE_DIR", str(state))
    zoneinfo = tmp / "zoneinfo"
    (zoneinfo / "Africa").mkdir(parents=True)
    (zoneinfo / "Africa" / "Cairo").write_text("")
    (zoneinfo / "zone.tab").write_text("EG\t+3003+03115\tAfrica/Cairo\n", encoding="utf-8")
    monkeypatch.setattr(mod, "ZONEINFO_DIR", str(zoneinfo))
    monkeypatch.setattr(mod, "ETC_TIMEZONE", str(tmp / "timezone"))
    monkeypatch.setattr(mod, "ETC_LOCALTIME", str(tmp / "localtime"))
    monkeypatch.setattr(mod, "ETC_KEYBOARD", str(tmp / "default-keyboard"))
    monkeypatch.setattr(mod, "ETC_HOSTNAME", str(tmp / "hostname"))
    monkeypatch.setattr(mod, "_run_as_desktop", lambda *a, **k: None)
    monkeypatch.setattr(mod, "list_apps", lambda: [])
    monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: types.SimpleNamespace(returncode=0))

    code, data = _req(port, "GET", "/setup/status")
    st = json.loads(data)
    assert code == 200
    assert st["configured"] is False
    assert "Africa/Cairo" in st["timezones"]
    assert "ar" in st["keyboards"]

    code, data = _post_json(port, "/setup/apply", {
        "language": "ar", "timezone": "Africa/Cairo", "keyboard": "ar", "hostname": "vdesk-box",
    })
    res = json.loads(data)
    assert code == 200 and res["ok"] is True
    assert (tmp / "timezone").read_text().strip() == "Africa/Cairo"
    assert os.path.islink(tmp / "localtime")
    assert 'XKBLAYOUT="ar"' in (tmp / "default-keyboard").read_text()
    assert (tmp / "hostname").read_text().strip() == "vdesk-box"
    st2 = json.loads(_req(port, "GET", "/setup/status")[1])
    assert st2["configured"] is True
    assert st2["settings"]["language"] == "ar"
    assert st2["settings"]["keyboard"] == "ar"

    # invalid values are ignored, never written
    code, data = _post_json(port, "/setup/apply", {
        "timezone": "../../etc/passwd", "keyboard": "us; rm -rf /", "hostname": "-bad name",
    })
    assert code == 200
    assert (tmp / "timezone").read_text().strip() == "Africa/Cairo"

    auth = tmp / "auth.json"
    auth.write_text(json.dumps({"password": "1928", "cookie_secret": "ab" * 32}), encoding="utf-8")
    monkeypatch.setattr(mod, "AUTH_JSON", str(auth))
    assert _post_json(port, "/setup/password", {"current": "bad", "new": "newpass"})[0] == 403
    assert _post_json(port, "/setup/password", {"current": "1928", "new": "x"})[0] == 400
    code, data = _post_json(port, "/setup/password", {"current": "1928", "new": "newpass"})
    assert code == 200
    saved = json.loads(auth.read_text())
    assert "password" not in saved
    assert saved["password_hash"].startswith("pbkdf2_sha256$")
    assert saved["cookie_secret"] == "ab" * 32
    override = state / "auth.json"
    assert json.loads(override.read_text())["password_hash"] == saved["password_hash"]
    assert (override.stat().st_mode & 0o777) == 0o600
    # the new password works for the next change (hash verification path)
    assert _post_json(port, "/setup/password", {"current": "newpass", "new": "thirdpass"})[0] == 200


def test_system_info(bridge, monkeypatch):
    mod, port, _tmp = bridge
    monkeypatch.setattr(mod, "list_apps", lambda: [])
    code, data = _req(port, "GET", "/system/info")
    info = json.loads(data)
    assert code == 200
    assert info["user"] == mod.DESK_USER
    assert info["kernel"] and info["os"]
    assert "disk" in info and "memory" in info and "sandbox" in info


def test_backup_list_create_rotate_delete(bridge, tmp_path, monkeypatch):
    import time
    import types

    mod, port, tmp = bridge
    bdir = tmp / "backups"
    bdir.mkdir()
    monkeypatch.setattr(mod, "BACKUP_DIR", str(bdir))
    monkeypatch.setattr(mod, "BACKUP_KEEP", 2)
    mod.BACKUP_STATE.update({"running": False, "last": None, "error": ""})
    for name in ("home-20260101-000000.tar.gz", "home-20260102-000000.tar.gz"):
        (bdir / name).write_bytes(b"x" * 10)

    def fake_run(cmd, **kw):
        out = cmd[cmd.index("-cf") + 1]
        with open(out, "wb") as fh:
            fh.write(b"backup-bytes")
        return types.SimpleNamespace(returncode=0, stderr=b"")

    monkeypatch.setattr(mod.subprocess, "run", fake_run)
    code, data = _post_json(port, "/backup", {"action": "create"})
    assert code == 200
    status = {}
    for _ in range(100):
        status = json.loads(_req(port, "GET", "/backup")[1])
        if not status["running"]:
            break
        time.sleep(0.05)
    assert status["running"] is False
    assert status["error"] == ""
    names = [i["name"] for i in status["items"]]
    assert len(names) == 2
    assert status["last"]["name"] in names
    assert names[0] == status["last"]["name"]

    code, data = _post_json(port, "/backup/delete", {"name": names[0]})
    assert code == 200 and not (bdir / names[0]).exists()
    assert _post_json(port, "/backup/delete", {"name": "../etc/passwd"})[0] == 400
    assert _post_json(port, "/backup", {"action": "nope"})[0] == 400
