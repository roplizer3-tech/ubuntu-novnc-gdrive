"""Tests for scripts/etc-persist.py (the /etc persistence helper)."""

from __future__ import annotations

import importlib.util
import os
import pathlib
import stat
import subprocess
import sys
import time

import pytest

REPO = pathlib.Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "etc-persist.py"


def _load_module():
    spec = importlib.util.spec_from_file_location("etc_persist", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _run(mode: str, src: pathlib.Path, dst: pathlib.Path):
    env = dict(os.environ, ETC_SRC=str(src), ETC_DST=str(dst))
    return subprocess.run(
        [sys.executable, str(SCRIPT), mode],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )


def _wait(predicate, timeout=5.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def _make_tree(root: pathlib.Path):
    (root / "nginx" / "conf.d").mkdir(parents=True)
    (root / "nginx" / "nginx.conf").write_text("user www-data;\n")
    (root / "issue").write_text("welcome\n")
    (root / "hosts").write_text("127.0.0.1 localhost\n")
    (root / "resolv.conf").write_text("nameserver 127.0.0.11\n")
    os.symlink("/usr/share/zoneinfo/UTC", root / "localtime")
    os.chmod(root / "issue", 0o644)


def test_overlay_seeds_from_image(tmp_path):
    src = tmp_path / "etc"
    dst = tmp_path / "persist-etc"
    src.mkdir()
    _make_tree(src)

    res = _run("--overlay", src, dst)
    assert res.returncode == 0, res.stderr

    assert (dst / "nginx" / "nginx.conf").read_text() == "user www-data;\n"
    assert (dst / "nginx" / "conf.d").is_dir()
    assert os.readlink(dst / "localtime") == "/usr/share/zoneinfo/UTC"
    assert not (dst / "hosts").exists()
    assert not (dst / "resolv.conf").exists()


def test_overlay_restores_persisted_values_and_tombstones(tmp_path):
    src = tmp_path / "etc"
    dst = tmp_path / "persist-etc"
    src.mkdir()
    _make_tree(src)

    assert _run("--overlay", src, dst).returncode == 0

    # User changed a config in the persisted tree; image keeps its default.
    (dst / "nginx" / "nginx.conf").write_text("user www-data; worker_processes 2;\n")
    (dst / "new-service.conf").write_text("persisted=1\n")

    # Simulate a fresh image where a config changed and a new default appeared.
    (src / "nginx" / "nginx.conf").write_text("user www-data; # image default\n")
    (src / "image-new.conf").write_text("from-image\n")
    # User deleted /etc/issue in the previous session (tombstone recorded).
    (dst / "issue").unlink()
    (dst / ".persist-deleted").write_text("issue\n")

    res = _run("--overlay", src, dst)
    assert res.returncode == 0, res.stderr

    assert "worker_processes 2" in (src / "nginx" / "nginx.conf").read_text()
    assert (src / "new-service.conf").read_text() == "persisted=1\n"
    assert (src / "image-new.conf").read_text() == "from-image\n"
    assert not (src / "issue").exists()
    # Runtime-owned files are untouched by the overlay.
    assert (src / "hosts").read_text() == "127.0.0.1 localhost\n"


def test_sync_mirrors_and_prunes(tmp_path):
    src = tmp_path / "etc"
    dst = tmp_path / "persist-etc"
    src.mkdir()
    dst.mkdir()
    (src / "a.conf").write_text("a\n")
    (src / "sub").mkdir()
    (src / "sub" / "b.conf").write_text("b\n")
    (src / "hosts").write_text("runtime\n")
    (dst / "stale.conf").write_text("stale\n")
    (dst / "sub").mkdir()
    (dst / "sub" / "gone.conf").write_text("gone\n")
    (dst / ".persist-deleted").write_text("old\n")

    res = _run("--sync", src, dst)
    assert res.returncode == 0, res.stderr

    assert (dst / "a.conf").read_text() == "a\n"
    assert (dst / "sub" / "b.conf").read_text() == "b\n"
    assert not (dst / "stale.conf").exists()
    assert not (dst / "sub" / "gone.conf").exists()
    assert not (dst / "hosts").exists()
    assert (dst / ".persist-deleted").exists()


@pytest.fixture()
def daemon(tmp_path):
    src = tmp_path / "etc"
    dst = tmp_path / "persist-etc"
    src.mkdir()
    dst.mkdir()
    (src / "base.conf").write_text("base\n")
    env = dict(os.environ, ETC_SRC=str(src), ETC_DST=str(dst))
    proc = subprocess.Popen(
        [sys.executable, str(SCRIPT), "--daemon"],
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    # Wait until the watcher reports that its inotify watches are installed.
    import select as _select
    ready, _, _ = _select.select([proc.stdout], [], [], 5)
    line = proc.stdout.readline() if ready else ""
    assert "watching" in line, f"daemon did not start: {line!r}"
    assert proc.poll() is None, proc.stderr.read() if proc.stderr else ""
    try:
        yield src, dst
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)


def test_daemon_mirrors_create_modify_chmod(daemon):
    src, dst = daemon

    (src / "app.conf").write_text("v1\n")
    assert _wait(lambda: (dst / "app.conf").exists() and (dst / "app.conf").read_text() == "v1\n")

    (src / "app.conf").write_text("v2\n")
    assert _wait(lambda: (dst / "app.conf").read_text() == "v2\n")

    os.chmod(src / "app.conf", 0o600)
    assert _wait(lambda: stat.S_IMODE((dst / "app.conf").stat().st_mode) == 0o600)


def test_daemon_mirrors_directories_and_rename(daemon):
    src, dst = daemon

    (src / "conf.d").mkdir()
    (src / "conf.d" / "one.conf").write_text("one\n")
    assert _wait(lambda: (dst / "conf.d" / "one.conf").exists())

    # New files in a watched subdirectory are mirrored as well.
    (src / "conf.d" / "two.conf").write_text("two\n")
    assert _wait(lambda: (dst / "conf.d" / "two.conf").exists())

    os.replace(src / "conf.d" / "one.conf", src / "conf.d" / "renamed.conf")
    assert _wait(lambda: not (dst / "conf.d" / "one.conf").exists())
    assert _wait(lambda: (dst / "conf.d" / "renamed.conf").read_text() == "one\n")


def test_daemon_delete_records_tombstone_and_recreate_clears_it(daemon):
    src, dst = daemon

    (src / "gone.conf").write_text("x\n")
    assert _wait(lambda: (dst / "gone.conf").exists())

    (src / "gone.conf").unlink()
    assert _wait(lambda: not (dst / "gone.conf").exists())
    tomb = dst / ".persist-deleted"
    assert _wait(lambda: tomb.exists() and "gone.conf" in tomb.read_text().split())

    (src / "gone.conf").write_text("back\n")
    assert _wait(lambda: (dst / "gone.conf").exists())
    assert _wait(lambda: "gone.conf" not in tomb.read_text().split())


def test_daemon_ignores_runtime_owned_files(daemon):
    src, dst = daemon

    (src / "hosts").write_text("127.0.0.1 localhost\n")
    (src / "resolv.conf").write_text("nameserver 127.0.0.11\n")
    time.sleep(0.5)
    assert not (dst / "hosts").exists()
    assert not (dst / "resolv.conf").exists()
