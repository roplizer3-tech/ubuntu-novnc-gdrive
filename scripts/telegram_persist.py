#!/usr/bin/env python3
"""Telegram persistence backend for the ubuntu-novnc desktop.

Stores full-system backup archives (``<BACKUP_NAME>.tar.zst``) as documents in a
Telegram chat (private channel, group, or Saved Messages) through the MTProto
API using Telethon, and downloads the latest matching archive on restore.

Commands (all configuration comes from environment variables):

    telegram_persist.py upload   <local_file> <remote_name>
    telegram_persist.py download <remote_name> <dest_file>
    telegram_persist.py info     <remote_name>

Exit codes:
    0  success
    1  unexpected failure
    2  configuration / authorization problem
    3  backup not found (download/info only)

Environment:
    TELEGRAM_API_ID      my.telegram.org application api_id
    TELEGRAM_API_HASH    my.telegram.org application api_hash
    TELEGRAM_SESSION     Telethon StringSession for the account
    TELEGRAM_CHAT        chat id (-100...), @username, "me", or chat title
    BACKUP_NAME          logical backup name used in captions / file names
    BACKUP_KEEP          number of newest backups to keep per backup name (default 1)
    TELEGRAM_TEST_DIR    CI-only: use a local directory instead of Telegram
"""

from __future__ import annotations

import asyncio
import os
import re
import secrets
import shutil
import sys
from datetime import datetime, timezone

CAPTION_TOKEN = "tgbackup"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_NOT_FOUND = 3
MAX_ATTEMPTS = 3
# Telegram's regular document upload limit is 2 GB; keep each part comfortably
# below it so large Kali archives can be stored as ordered multi-part backups.
DEFAULT_PART_BYTES = 1800 * 1024 * 1024


class ConfigError(Exception):
    """Raised for missing/invalid configuration or authorization problems."""


def log(message: str) -> None:
    print(f"[telegram-persist] {message}", flush=True)


def env(name: str, default: str = "") -> str:
    return (os.environ.get(name) or default).strip()


def backup_name() -> str:
    return env("BACKUP_NAME", "default") or "default"


def backup_keep() -> int:
    try:
        return max(1, int(env("BACKUP_KEEP", "1") or "1"))
    except ValueError:
        return 1


def caption_marker(name: str) -> str:
    return f"{CAPTION_TOKEN} {name} "


def part_bytes() -> int:
    raw = env("BACKUP_PART_BYTES", "")
    if raw:
        try:
            value = int(raw)
            if value > 0:
                return value
        except ValueError:
            pass
    return DEFAULT_PART_BYTES


def caption_for(name: str, gid: str, part_index: int = 1, part_total: int = 1) -> str:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return f"{caption_marker(name)}| {stamp} | part {part_index}/{part_total} | gid={gid}"


def new_group_id() -> str:
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{stamp}-{secrets.token_hex(3)}"


GID_RE = re.compile(r"\bgid=([A-Za-z0-9_-]+)")
PART_RE = re.compile(r"\bpart (\d+)/(\d+)\b")


def caption_gid(message) -> str | None:
    caption = getattr(message, "message", None) or ""
    match = GID_RE.search(caption)
    return match.group(1) if match else None


def caption_part(message) -> tuple[int, int] | None:
    caption = getattr(message, "message", None) or ""
    match = PART_RE.search(caption)
    if not match:
        return None
    return int(match.group(1)), int(match.group(2))


def part_filename(remote_name: str, index: int, total: int) -> str:
    if total == 1:
        return remote_name
    return f"{remote_name}.part{index:03d}"


def split_into_parts(local_path: str, limit: int, work_dir: str) -> list[str]:
    """Split local_path into chunk files inside work_dir; returns ordered paths."""
    os.makedirs(work_dir, exist_ok=True)
    paths: list[str] = []
    with open(local_path, "rb") as src:
        index = 1
        while True:
            chunk = src.read(limit)
            if not chunk:
                break
            path = os.path.join(work_dir, f"part{index:03d}")
            with open(path, "wb") as dst:
                dst.write(chunk)
            paths.append(path)
            index += 1
    if not paths:
        path = os.path.join(work_dir, "part001")
        open(path, "wb").close()
        paths.append(path)
    return paths


def test_dir() -> str:
    return env("TELEGRAM_TEST_DIR")


# ---------------------------------------------------------------------------
# Telethon helpers
# ---------------------------------------------------------------------------

def make_client():
    try:
        from telethon import TelegramClient
        from telethon.sessions import StringSession
    except Exception as exc:  # pragma: no cover - import failure is fatal
        raise ConfigError(f"Telethon is not available: {exc}") from exc

    api_id_raw = env("TELEGRAM_API_ID")
    api_hash = env("TELEGRAM_API_HASH")
    session = env("TELEGRAM_SESSION")
    missing = [
        name
        for name, value in (
            ("TELEGRAM_API_ID", api_id_raw),
            ("TELEGRAM_API_HASH", api_hash),
            ("TELEGRAM_SESSION", session),
        )
        if not value
    ]
    if missing:
        raise ConfigError("Missing Telegram configuration: " + ", ".join(missing))
    try:
        api_id = int(api_id_raw)
    except ValueError as exc:
        raise ConfigError("TELEGRAM_API_ID must be an integer") from exc

    return TelegramClient(
        StringSession(session),
        api_id,
        api_hash,
        connection_retries=3,
        retry_delay=2,
        timeout=60,
        auto_reconnect=True,
    )


async def ensure_authorized(client) -> None:
    await client.connect()
    if not await client.is_user_authorized():
        raise ConfigError(
            "Telegram session is not authorized (expired or invalid). "
            "Generate a new TELEGRAM_SESSION with tools/telegram-login.py."
        )


def entity_label(entity, fallback: str) -> str:
    for attr in ("title", "username", "first_name"):
        value = getattr(entity, attr, None)
        if value:
            return str(value)
    return fallback


async def resolve_chat(client, chat_value: str):
    """Resolve TELEGRAM_CHAT (id, @username, "me", or dialog title)."""
    chat = (chat_value or "me").strip() or "me"
    if chat.lower() in ("me", "self", "saved", "saved messages", "savedmessages", "saved_messages"):
        return await client.get_me()

    entity = None
    if re.fullmatch(r"-?\d+", chat):
        try:
            entity = await client.get_entity(int(chat))
        except Exception:
            entity = None
        if entity is None:
            wanted = abs(int(chat))
            # Channel/supergroup marked ids look like -100<channel_id>.
            raw_id = wanted - 1_000_000_000_000 if wanted >= 1_000_000_000_000 else wanted
            async for dialog in client.iter_dialogs():
                ent = dialog.entity
                if ent is None:
                    continue
                if abs(ent.id) in (wanted, raw_id) or getattr(ent, "channel_id", None) in (wanted, raw_id):
                    entity = ent
                    break
    else:
        for candidate in (chat, chat.lstrip("@") if chat.startswith("@") else None):
            if not candidate:
                continue
            try:
                entity = await client.get_entity(candidate)
            except Exception:
                entity = None
            if entity is not None:
                break
        if entity is None:
            exact, partial = [], []
            async for dialog in client.iter_dialogs():
                ent = dialog.entity
                if ent is None:
                    continue
                name = dialog.name or getattr(ent, "title", "") or ""
                username = getattr(ent, "username", None) or ""
                if name.casefold() == chat.casefold() or (username and username.casefold() == chat.lstrip("@").casefold()):
                    exact.append((ent, name))
                elif chat.casefold() in name.casefold():
                    partial.append((ent, name))
            if len(exact) == 1:
                entity = exact[0][0]
            elif len(exact) > 1:
                names = ", ".join(repr(n) for _, n in exact)
                raise ConfigError(f"Multiple Telegram chats exactly named {chat!r}: {names}; use the numeric chat id instead")
            elif len(partial) == 1:
                entity = partial[0][0]
            elif len(partial) > 1:
                names = ", ".join(repr(n) for _, n in partial)
                raise ConfigError(f"Multiple Telegram chats match {chat!r}: {names}; use the numeric chat id instead")

    if entity is None:
        raise ConfigError(f"Telegram chat {chat!r} was not found (not a dialog of this account?)")
    return entity


def document_filename(message) -> str | None:
    doc = getattr(message, "document", None)
    if doc is None:
        return None
    for attr in getattr(doc, "attributes", None) or []:
        name = getattr(attr, "file_name", None)
        if name:
            return name
    file_obj = getattr(message, "file", None)
    return getattr(file_obj, "name", None)


def is_backup_message(message, remote_name: str, name: str) -> bool:
    if getattr(message, "document", None) is None:
        return False
    caption = getattr(message, "message", None) or ""
    filename = document_filename(message) or ""
    is_part_file = filename == remote_name or filename.startswith(remote_name + ".part")
    return is_part_file or caption_marker(name) in caption


async def find_backup_message(client, entity, remote_name: str, name: str):
    """Return the newest backup message matching remote_name/caption marker."""
    async def scan(**kwargs):
        async for message in client.iter_messages(entity, **kwargs):
            if is_backup_message(message, remote_name, name):
                return message
        return None

    found = await scan(search=CAPTION_TOKEN, limit=100)
    if found is None:
        found = await scan(limit=300)
    return found


async def find_backup_group(client, entity, remote_name: str, name: str):
    """Return the newest backup group as an ordered list of Telegram messages.

    A single-file backup (legacy or new one-part upload) returns one message.
    A multi-part backup returns all parts belonging to the newest gid sorted by
    part number.
    """
    async def scan(**kwargs):
        found = []
        async for message in client.iter_messages(entity, **kwargs):
            if is_backup_message(message, remote_name, name):
                found.append(message)
        return found

    messages = await scan(search=CAPTION_TOKEN, limit=300)
    if not messages:
        messages = await scan(limit=300)
    if not messages:
        return []
    newest = messages[0]
    gid = caption_gid(newest)
    if gid is None:
        # Legacy single-file backup before multipart support.
        return [newest]
    group = [m for m in messages if caption_gid(m) == gid]

    def sort_key(message):
        meta = caption_part(message)
        return (meta[0] if meta else message.id, message.id)

    group.sort(key=sort_key)
    meta = caption_part(newest)
    if meta:
        total = meta[1]
        if len(group) != total:
            raise RuntimeError(
                f"incomplete multipart backup gid={gid}: found {len(group)} of {total} parts"
            )
    return group


# ---------------------------------------------------------------------------
# Local test-directory backend (CI only)
# ---------------------------------------------------------------------------

def test_backup_parts(directory: str, remote_name: str) -> list[str]:
    prefix = os.path.join(directory, remote_name + ".part")
    if not os.path.isdir(directory):
        return []
    return sorted(
        os.path.join(directory, name)
        for name in os.listdir(directory)
        if name.startswith(remote_name + ".part") and ".tmp." not in name
    )


def test_upload(local_path: str, remote_name: str) -> int:
    directory = test_dir()
    os.makedirs(directory, exist_ok=True)
    size = os.path.getsize(local_path)
    limit = part_bytes()
    if size <= limit:
        destination = os.path.join(directory, remote_name)
        temp_path = f"{destination}.tmp.{os.getpid()}"
        shutil.copyfile(local_path, temp_path)
        os.replace(temp_path, destination)
        for old_part in test_backup_parts(directory, remote_name):
            os.remove(old_part)
        log(f"uploaded {remote_name} ({size} bytes) to local test dir {directory}")
        return EXIT_OK

    part_paths = split_into_parts(local_path, limit, os.path.join(directory, f".parts-{remote_name}-{os.getpid()}"))
    total = len(part_paths)
    written: list[str] = []
    try:
        for index, source in enumerate(part_paths, 1):
            name = part_filename(remote_name, index, total)
            destination = os.path.join(directory, name)
            temp_path = f"{destination}.tmp.{os.getpid()}"
            shutil.copyfile(source, temp_path)
            os.replace(temp_path, destination)
            written.append(destination)
        single = os.path.join(directory, remote_name)
        if os.path.isfile(single):
            os.remove(single)
        keep_set = set(written)
        for old_part in test_backup_parts(directory, remote_name):
            if old_part not in keep_set and old_part not in written:
                os.remove(old_part)
        log(f"uploaded {remote_name} as {total} parts ({size} bytes) to local test dir {directory}")
        return EXIT_OK
    finally:
        shutil.rmtree(os.path.join(directory, f".parts-{remote_name}-{os.getpid()}"), ignore_errors=True)


def test_download(remote_name: str, dest_path: str) -> int:
    directory = test_dir()
    if not os.path.isdir(directory):
        log(f"no backup {remote_name!r} found in local test dir {directory}")
        return EXIT_NOT_FOUND
    parts = test_backup_parts(directory, remote_name)
    single = os.path.join(directory, remote_name)
    temp_path = f"{dest_path}.part.{os.getpid()}"
    if parts:
        with open(temp_path, "wb") as out:
            for part in parts:
                with open(part, "rb") as src:
                    shutil.copyfileobj(src, out, length=1024 * 1024)
        os.replace(temp_path, dest_path)
        log(f"downloaded {remote_name} ({os.path.getsize(dest_path)} bytes, {len(parts)} parts) from local test dir")
        return EXIT_OK
    if not os.path.isfile(single):
        log(f"no backup {remote_name!r} found in local test dir {directory}")
        return EXIT_NOT_FOUND
    shutil.copyfile(single, temp_path)
    os.replace(temp_path, dest_path)
    log(f"downloaded {remote_name} ({os.path.getsize(dest_path)} bytes) from local test dir")
    return EXIT_OK


def test_info(remote_name: str) -> int:
    directory = test_dir()
    parts = test_backup_parts(directory, remote_name)
    single = os.path.join(directory, remote_name)
    if parts:
        total = sum(os.path.getsize(p) for p in parts)
        print(f"chat=local-test-dir archive={remote_name} status=present parts={len(parts)} size={total}")
        return EXIT_OK
    if not os.path.isfile(single):
        print(f"chat=local-test-dir archive={remote_name} status=missing")
        return EXIT_NOT_FOUND
    print(
        f"chat=local-test-dir archive={remote_name} status=present parts=1 "
        f"size={os.path.getsize(single)}"
    )
    return EXIT_OK


# ---------------------------------------------------------------------------
# Telegram operations
# ---------------------------------------------------------------------------

async def _upload_once(local_path: str, remote_name: str) -> int:
    from telethon.tl.types import DocumentAttributeFilename

    name = backup_name()
    chat_value = env("TELEGRAM_CHAT", "me")
    size = os.path.getsize(local_path)
    limit = part_bytes()
    part_dir = f"{local_path}.parts.{os.getpid()}"
    total = 0
    sent_ids: list[int] = []
    client = None
    try:
        parts = split_into_parts(local_path, limit, part_dir) if size > limit else [local_path]
        total = len(parts)
        gid = new_group_id()
        client = make_client()
        await ensure_authorized(client)
        entity = await resolve_chat(client, chat_value)
        label = entity_label(entity, chat_value)
        log(f"uploading {remote_name} ({size} bytes) as {total} part(s) to chat {label!r}...")
        try:
            for index, part_path in enumerate(parts, 1):
                filename = part_filename(remote_name, index, total)
                part_size = os.path.getsize(part_path)
                if total > 1:
                    log(f"uploading part {index}/{total}: {filename} ({part_size} bytes)...")
                message = await client.send_file(
                    entity,
                    part_path,
                    caption=caption_for(name, gid, index, total),
                    force_document=True,
                    attributes=[DocumentAttributeFilename(filename)],
                    supports_streaming=True,
                    workers=1,
                )
                sent_ids.append(message.id)
                if total == 1:
                    log(f"uploaded message id {message.id} to chat {label!r}")
                else:
                    log(f"uploaded part {index}/{total} as message id {message.id}")
            await delete_old_backups(client, entity, gid, remote_name, name)
            return EXIT_OK
        except Exception:
            if sent_ids:
                try:
                    for start in range(0, len(sent_ids), 100):
                        await client.delete_messages(entity, sent_ids[start:start + 100])
                    log(f"cleaned up {len(sent_ids)} incomplete new backup part(s)")
                except Exception as cleanup_exc:
                    log(f"warning: could not clean up incomplete backup parts: {cleanup_exc}")
            raise
    finally:
        if client is not None:
            await client.disconnect()
        if total > 1:
            shutil.rmtree(part_dir, ignore_errors=True)


def _group_id_for(message) -> str:
    return caption_gid(message) or f"legacy-{message.id}"


async def delete_old_backups(client, entity, current_gid: str, remote_name: str, name: str) -> None:
    stale_ids: list[int] = []

    async def collect(**kwargs):
        groups: dict[str, list[int]] = {}
        order: list[str] = []
        async for message in client.iter_messages(entity, **kwargs):
            if not is_backup_message(message, remote_name, name):
                continue
            gid = _group_id_for(message)
            if gid not in groups:
                groups[gid] = []
                order.append(gid)
            groups[gid].append(message.id)
        return groups, order

    keep = backup_keep()
    try:
        groups, order = await collect(search=CAPTION_TOKEN, limit=300)
        if not groups:
            groups, order = await collect(limit=300)
        # Messages arrive newest-first, so `order` lists newest backup groups first.
        older_groups = [gid for gid in order if gid != current_gid]
        drop_groups = older_groups[max(0, keep - 1):]
        for gid in drop_groups:
            stale_ids.extend(groups.get(gid, []))
        if not stale_ids:
            return
        for start in range(0, len(stale_ids), 100):
            await client.delete_messages(entity, stale_ids[start:start + 100])
        log(f"removed {len(stale_ids)} old backup message(s) from {len(drop_groups)} group(s) for {name!r} (keeping latest {keep})")
    except Exception as exc:  # cleanup failure must not fail the backup
        log(f"warning: could not remove old backup messages: {type(exc).__name__}: {exc}")


def upload(local_path: str, remote_name: str) -> int:
    if test_dir():
        return test_upload(local_path, remote_name)

    async def run() -> int:
        last_exc = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return await _upload_once(local_path, remote_name)
            except ConfigError:
                raise
            except Exception as exc:
                last_exc = exc
                log(f"upload attempt {attempt}/{MAX_ATTEMPTS} failed: {type(exc).__name__}: {exc}")
                if attempt < MAX_ATTEMPTS:
                    await asyncio.sleep(5 * attempt)
        raise RuntimeError(f"upload failed after {MAX_ATTEMPTS} attempts: {last_exc}") from last_exc

    return asyncio.run(run())


async def _download_once(remote_name: str, dest_path: str) -> int:
    name = backup_name()
    chat_value = env("TELEGRAM_CHAT", "me")
    client = make_client()
    try:
        await ensure_authorized(client)
        entity = await resolve_chat(client, chat_value)
        label = entity_label(entity, chat_value)
        group = await find_backup_group(client, entity, remote_name, name)
        if not group:
            log(f"no backup named {remote_name!r} found in chat {label!r}")
            return EXIT_NOT_FOUND
        total_parts = len(group)
        log(f"downloading backup '{remote_name}' from chat {label!r} ({total_parts} part(s))...")
        temp_path = f"{dest_path}.part"
        if os.path.exists(temp_path):
            os.remove(temp_path)
        received_total = 0
        try:
            with open(temp_path, "wb") as handle:
                for index, message in enumerate(group, 1):
                    # Re-fetch so the file reference is fresh before downloading.
                    fresh = await client.get_messages(entity, ids=message.id)
                    if fresh is not None and getattr(fresh, "media", None) is not None:
                        message = fresh
                    expected = getattr(getattr(message, "document", None), "size", None)
                    log(f"downloading part {index}/{total_parts} (message id {message.id})...")
                    received = 0
                    async for chunk in client.iter_download(message.media, request_size=1024 * 1024):
                        handle.write(chunk)
                        received += len(chunk)
                    if expected is not None and received != expected:
                        raise RuntimeError(
                            f"part {index}/{total_parts} size mismatch: expected {expected} bytes, received {received}"
                        )
                    received_total += received
            os.replace(temp_path, dest_path)
        except Exception:
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass
            raise
        log(f"downloaded {remote_name} ({received_total} bytes, {total_parts} part(s)) to {dest_path}")
        return EXIT_OK
    finally:
        await client.disconnect()


def download(remote_name: str, dest_path: str) -> int:
    if test_dir():
        return test_download(remote_name, dest_path)

    async def run() -> int:
        last_exc = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return await _download_once(remote_name, dest_path)
            except ConfigError:
                raise
            except Exception as exc:
                last_exc = exc
                log(f"download attempt {attempt}/{MAX_ATTEMPTS} failed: {type(exc).__name__}: {exc}")
                if attempt < MAX_ATTEMPTS:
                    await asyncio.sleep(5 * attempt)
        raise RuntimeError(f"download failed after {MAX_ATTEMPTS} attempts: {last_exc}") from last_exc

    return asyncio.run(run())


async def _info_once(remote_name: str) -> int:
    name = backup_name()
    chat_value = env("TELEGRAM_CHAT", "me")
    client = make_client()
    try:
        await ensure_authorized(client)
        entity = await resolve_chat(client, chat_value)
        from telethon import utils as tl_utils

        try:
            marked_id = tl_utils.get_peer_id(entity)
        except Exception:
            marked_id = getattr(entity, "id", None)
        group = await find_backup_group(client, entity, remote_name, name)
        if not group:
            print(f"chat={entity_label(entity, chat_value)} id={marked_id} archive={remote_name} status=missing")
            return EXIT_NOT_FOUND
        total_size = sum(
            int(getattr(getattr(m, "document", None), "size", 0) or 0) for m in group
        )
        newest = group[-1]
        print(
            f"chat={entity_label(entity, chat_value)} id={marked_id} archive={remote_name} "
            f"status=present parts={len(group)} size={total_size} "
            f"message_id={newest.id} date={getattr(newest, 'date', '?')}"
        )
        return EXIT_OK
    finally:
        await client.disconnect()


def info(remote_name: str) -> int:
    if test_dir():
        return test_info(remote_name)

    async def run() -> int:
        last_exc = None
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                return await _info_once(remote_name)
            except ConfigError:
                raise
            except Exception as exc:
                last_exc = exc
                log(f"info attempt {attempt}/{MAX_ATTEMPTS} failed: {type(exc).__name__}: {exc}")
                if attempt < MAX_ATTEMPTS:
                    await asyncio.sleep(5 * attempt)
        raise RuntimeError(f"info failed after {MAX_ATTEMPTS} attempts: {last_exc}") from last_exc

    return asyncio.run(run())


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def usage() -> int:
    print(
        "Usage: telegram_persist.py {upload <local_file> <remote_name> | "
        "download <remote_name> <dest_file> | info <remote_name>}",
        file=sys.stderr,
    )
    return EXIT_CONFIG


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return usage()
    command = argv[1]
    try:
        if command == "upload" and len(argv) == 4:
            return upload(argv[2], argv[3])
        if command == "download" and len(argv) == 4:
            return download(argv[2], argv[3])
        if command == "info" and len(argv) == 3:
            return info(argv[2])
        return usage()
    except ConfigError as exc:
        log(f"ERROR: {exc}")
        return EXIT_CONFIG
    except Exception as exc:
        log(f"ERROR: {type(exc).__name__}: {exc}")
        return EXIT_ERROR


if __name__ == "__main__":
    sys.exit(main(sys.argv))
