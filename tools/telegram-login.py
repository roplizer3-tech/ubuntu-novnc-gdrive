#!/usr/bin/env python3
"""Generate a Telethon StringSession for Telegram persistence.

Two-step interactive login (works over non-interactive shells):

    python3 telegram-login.py send <api_id> <api_hash> <phone> [state_file]
    python3 telegram-login.py sign <code> [password] [state_file]
    python3 telegram-login.py export [state_file]

`send` requests a login code (delivered inside your Telegram app) and stores
the pending session in state_file (default: /tmp/telegram-login-state.json,
mode 600). `sign` completes the login and prints the StringSession to use as
TELEGRAM_SESSION. If the account has a cloud (2FA) password, pass it as the
optional password argument.

Keep the resulting session string secret: it grants full access to the account.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys

DEFAULT_STATE = "/tmp/telegram-login-state.json"


def save_state(path: str, data: dict) -> None:
    temp = f"{path}.tmp"
    with open(temp, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def load_state(path: str) -> dict:
    with open(path, "r", encoding="utf-8") as handle:
        return json.load(handle)


async def cmd_send(api_id: str, api_hash: str, phone: str, state_path: str) -> int:
    from telethon import TelegramClient
    from telethon.sessions import StringSession

    client = TelegramClient(StringSession(), int(api_id), api_hash)
    try:
        await client.connect()
        sent = await client.send_code_request(phone)
        state = {
            "api_id": str(api_id),
            "api_hash": api_hash,
            "phone": phone,
            "phone_code_hash": sent.phone_code_hash,
            "session": client.session.save(),
        }
        save_state(state_path, state)
        print(f"Login code requested for {phone}. Read the code from Telegram and run: sign <code>")
        return 0
    finally:
        await client.disconnect()


async def cmd_sign(code: str, password: str | None, state_path: str) -> int:
    from telethon import TelegramClient
    from telethon.errors import SessionPasswordNeededError
    from telethon.sessions import StringSession

    state = load_state(state_path)
    client = TelegramClient(StringSession(state["session"]), int(state["api_id"]), state["api_hash"])
    try:
        await client.connect()
        try:
            await client.sign_in(
                phone=state["phone"],
                code=code,
                phone_code_hash=state.get("phone_code_hash"),
            )
        except SessionPasswordNeededError:
            if not password:
                print("Two-step verification password is required. Re-run: sign <code> <password>", file=sys.stderr)
                return 4
            await client.sign_in(password=password)
        me = await client.get_me()
        state["session"] = client.session.save()
        state["user_id"] = getattr(me, "id", None)
        state["username"] = getattr(me, "username", None)
        state.pop("phone_code_hash", None)
        save_state(state_path, state)
        print(f"Signed in as id={state['user_id']} username={state['username']}")
        print(f"SESSION={state['session']}")
        return 0
    finally:
        await client.disconnect()


def cmd_export(state_path: str) -> int:
    state = load_state(state_path)
    if not state.get("user_id"):
        print("Login is not complete yet; run sign first.", file=sys.stderr)
        return 1
    print(f"SESSION={state['session']}")
    return 0


def usage() -> int:
    print(
        "Usage:\n"
        "  telegram-login.py send <api_id> <api_hash> <phone> [state_file]\n"
        "  telegram-login.py sign <code> [password] [state_file]\n"
        "  telegram-login.py export [state_file]",
        file=sys.stderr,
    )
    return 2


def main(argv: list[str]) -> int:
    if len(argv) < 2:
        return usage()
    command = argv[1]
    try:
        if command == "send" and len(argv) in (5, 6):
            return asyncio.run(cmd_send(argv[2], argv[3], argv[4], argv[5] if len(argv) == 6 else DEFAULT_STATE))
        if command == "sign" and len(argv) in (3, 4, 5):
            if len(argv) == 3:
                code, password, state = argv[2], None, DEFAULT_STATE
            elif len(argv) == 4:
                # Ambiguous: treat as code + state unless it is a password-only retry
                if argv[3].startswith("/") or argv[3].endswith(".json"):
                    code, password, state = argv[2], None, argv[3]
                else:
                    code, password, state = argv[2], argv[3], DEFAULT_STATE
            else:
                code, password, state = argv[2], argv[3], argv[4]
            return asyncio.run(cmd_sign(code, password, state))
        if command == "export" and len(argv) in (2, 3):
            return cmd_export(argv[2] if len(argv) == 3 else DEFAULT_STATE)
        return usage()
    except Exception as exc:  # keep state file for retry on bad codes
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))
