"""Tests for the Telegram backup test backend: manifest + sha256 verification."""

from __future__ import annotations

import json
import os


def test_single_file_roundtrip_writes_manifest(backup, tmp_path, monkeypatch):
    store = tmp_path / "store"
    monkeypatch.setenv("TELEGRAM_TEST_DIR", str(store))
    monkeypatch.setenv("BACKUP_NAME", "unit")
    monkeypatch.delenv("BACKUP_PART_BYTES", raising=False)

    src = tmp_path / "archive.bin"
    src.write_bytes(os.urandom(4096))

    assert backup.upload(str(src), "unit.tar.zst") == 0
    assert (store / "unit.tar.zst").is_file()

    manifest = json.loads((store / "unit.tar.zst.manifest.json").read_text())
    assert manifest["parts"] == 1
    assert manifest["size"] == 4096
    assert manifest["sha256"] == backup.sha256_file(str(src))

    out = tmp_path / "restored.bin"
    assert backup.download("unit.tar.zst", str(out)) == 0
    assert out.read_bytes() == src.read_bytes()


def test_multipart_roundtrip(backup, tmp_path, monkeypatch):
    store = tmp_path / "store"
    monkeypatch.setenv("TELEGRAM_TEST_DIR", str(store))
    monkeypatch.setenv("BACKUP_NAME", "unit")
    monkeypatch.setenv("BACKUP_PART_BYTES", "1024")

    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(3000))

    assert backup.upload(str(src), "unit.tar.zst") == 0
    parts = sorted(p.name for p in store.glob("unit.tar.zst.part*"))
    assert parts == ["unit.tar.zst.part001", "unit.tar.zst.part002", "unit.tar.zst.part003"]

    manifest = json.loads((store / "unit.tar.zst.manifest.json").read_text())
    assert manifest["parts"] == 3

    out = tmp_path / "restored.bin"
    assert backup.download("unit.tar.zst", str(out)) == 0
    assert out.read_bytes() == src.read_bytes()


def test_corrupted_part_fails_verification(backup, tmp_path, monkeypatch):
    store = tmp_path / "store"
    monkeypatch.setenv("TELEGRAM_TEST_DIR", str(store))
    monkeypatch.setenv("BACKUP_NAME", "unit")
    monkeypatch.setenv("BACKUP_PART_BYTES", "1024")

    src = tmp_path / "big.bin"
    src.write_bytes(os.urandom(3000))
    assert backup.upload(str(src), "unit.tar.zst") == 0

    part = store / "unit.tar.zst.part002"
    data = bytearray(part.read_bytes())
    data[10] ^= 0xFF
    part.write_bytes(bytes(data))

    out = tmp_path / "restored.bin"
    rc = backup.download("unit.tar.zst", str(out))
    assert rc == backup.EXIT_VERIFY
    assert not out.exists()
