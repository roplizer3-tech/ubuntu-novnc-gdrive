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
import shutil
import sys
from datetime import datetime, timezone

CAPTION_TOKEN = "tgbackup"
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_CONFIG = 2
EXIT_NOT_FOUND = 3
MAX_ATTEMPTS = 3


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


def caption_for(name: str) -> str:
    stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    return f"{caption_marker(name)}| {stamp}"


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
    return document_filename(message) == remote_name or caption_marker(name) in caption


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


# ---------------------------------------------------------------------------
# Local test-directory backend (CI only)
# ---------------------------------------------------------------------------

def test_upload(local_path: str, remote_name: str) -> int:
    directory = test_dir()
    os.makedirs(directory, exist_ok=True)
    destination = os.path.join(directory, remote_name)
    temp_path = f"{destination}.tmp.{os.getpid()}"
    shutil.copyfile(local_path, temp_path)
    os.replace(temp_path, destination)
    size = os.path.getsize(destination)
    log(f"uploaded {remote_name} ({size} bytes) to local test dir {directory}")
    return EXIT_OK


def test_download(remote_name: str, dest_path: str) -> int:
    source = os.path.join(test_dir(), remote_name)
    if not os.path.isfile(source):
        log(f"no backup {remote_name!r} found in local test dir {test_dir()}")
        return EXIT_NOT_FOUND
    temp_path = f"{dest_path}.part.{os.getpid()}"
    shutil.copyfile(source, temp_path)
    os.replace(temp_path, dest_path)
    log(f"downloaded {remote_name} ({os.path.getsize(dest_path)} bytes) from local test dir")
    return EXIT_OK


def test_info(remote_name: str) -> int:
    source = os.path.join(test_dir(), remote_name)
    if not os.path.isfile(source):
        print(f"chat=local-test-dir archive={remote_name} status=missing")
        return EXIT_NOT_FOUND
    print(
        f"chat=local-test-dir archive={remote_name} status=present "
        f"size={os.path.getsize(source)}"
    )
    return EXIT_OK


# ---------------------------------------------------------------------------
# Telegram operations
# ---------------------------------------------------------------------------

async def _upload_once(local_path: str, remote_name: str) -> int:
    from telethon.tl.types import DocumentAttributeFilename

    name = backup_name()
    chat_value = env("TELEGRAM_CHAT", "me")
    client = make_client()
    try:
        await ensure_authorized(client)
        entity = await resolve_chat(client, chat_value)
        label = entity_label(entity, chat_value)
        size = os.path.getsize(local_path)
        log(f"uploading {remote_name} ({size} bytes) to chat {label!r}...")
        message = await client.send_file(
            entity,
            local_path,
            caption=caption_for(name),
            force_document=True,
            attributes=[DocumentAttributeFilename(remote_name)],
            supports_streaming=True,
            workers=1,
        )
        log(f"uploaded message id {message.id} to chat {label!r}")
        await delete_old_backups(client, entity, message.id, remote_name, name)
        return EXIT_OK
    finally:
        await client.disconnect()


async def delete_old_backups(client, entity, keep_id: int, remote_name: str, name: str) -> None:
    stale = []

    async def collect(**kwargs):
        found = []
        async for message in client.iter_messages(entity, **kwargs):
            if message.id == keep_id:
                continue
            if is_backup_message(message, remote_name, name):
                found.append(message.id)
        return found

    keep = backup_keep()
    try:
        stale = await collect(search=CAPTION_TOKEN, limit=100)
        if not stale:
            stale = await collect(limit=300)
        # Messages arrive newest-first; retain the newest (keep - 1) older copies.
        drop = stale[max(0, keep - 1):]
        if not drop:
            return
        for start in range(0, len(drop), 100):
            await client.delete_messages(entity, drop[start:start + 100])
        log(f"removed {len(drop)} older backup message(s) for {name!r} (keeping latest {keep})")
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
        message = await find_backup_message(client, entity, remote_name, name)
        if message is None:
            log(f"no backup named {remote_name!r} found in chat {label!r}")
            return EXIT_NOT_FOUND
        # Re-fetch so the file reference is fresh before downloading.
        fresh = await client.get_messages(entity, ids=message.id)
        if fresh is not None and getattr(fresh, "media", None) is not None:
            message = fresh
        expected = getattr(getattr(message, "document", None), "size", None)
        log(f"downloading message id {message.id} from chat {label!r}...")
        temp_path = f"{dest_path}.part"
        if os.path.exists(temp_path):
            os.remove(temp_path)
        received = 0
        with open(temp_path, "wb") as handle:
            async for chunk in client.iter_download(message.media, request_size=1024 * 1024):
                handle.write(chunk)
                received += len(chunk)
        if expected is not None and received != expected:
            os.remove(temp_path)
            raise RuntimeError(f"size mismatch: expected {expected} bytes, received {received}")
        os.replace(temp_path, dest_path)
        log(f"downloaded {remote_name} ({received} bytes) to {dest_path}")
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
        message = await find_backup_message(client, entity, remote_name, name)
        if message is None:
            print(f"chat={entity_label(entity, chat_value)} id={marked_id} archive={remote_name} status=missing")
            return EXIT_NOT_FOUND
        doc = getattr(message, "document", None)
        print(
            f"chat={entity_label(entity, chat_value)} id={marked_id} archive={remote_name} "
            f"status=present message_id={message.id} size={getattr(doc, 'size', '?')} "
            f"date={getattr(message, 'date', '?')}"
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
