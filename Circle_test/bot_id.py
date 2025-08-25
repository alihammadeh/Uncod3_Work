#!/usr/bin/env python3
import argparse
import json
import sys
import time
from typing import Optional
import requests

API_BASE = "https://api.telegram.org/bot{token}/{method}"

def tg_get(token: str, method: str, **params):
    url = API_BASE.format(token=token, method=method)
    r = requests.get(url, params=params, timeout=35)
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error for {method}: {data}")
    return data["result"]

def tg_post(token: str, method: str, **data):
    url = API_BASE.format(token=token, method=method)
    r = requests.post(url, data=data, timeout=35)
    r.raise_for_status()
    js = r.json()
    if not js.get("ok"):
        raise RuntimeError(f"Telegram API error for {method}: {js}")
    return js["result"]

def get_me(token: str):
    return tg_get(token, "getMe")

def get_updates(token: str, offset: Optional[int], timeout: int):
    params = {
        "timeout": timeout,
        "allowed_updates": json.dumps(["message"])  # commands come via 'message'
    }
    if offset is not None:
        params["offset"] = offset
    return tg_get(token, "getUpdates", **params)

def send_message(token: str, chat_id: int, text: str, reply_to_message_id: Optional[int] = None):
    payload = {
        "chat_id": chat_id,
        "text": text,
        "disable_web_page_preview": True
    }
    if reply_to_message_id:
        payload["reply_to_message_id"] = reply_to_message_id
        payload["allow_sending_without_reply"] = True
    return tg_post(token, "sendMessage", **payload)

def extract_text(msg: dict) -> Optional[str]:
    return msg.get("text")

def normalize_command(text: Optional[str], bot_username: Optional[str]) -> Optional[str]:
    """
    Return '/id' if text is '/id' or '/id@BotName' for this bot, else None.
    """
    if not text or not text.startswith("/"):
        return None
    head = text.split()[0]  # '/id' or '/id@BotName'
    if "@" in head:
        cmd, _, target = head.partition("@")
        if bot_username and target.lower() != bot_username.lower():
            return None
        return cmd
    return head

def format_id_reply(msg: dict) -> str:
    chat = msg.get("chat", {})
    user = msg.get("from", {}) or {}
    title = chat.get("title")
    parts = [
        f"chat_id: {chat.get('id')}",
        f"chat_type: {chat.get('type')}" + (f" (title: {title})" if title else ""),
        f"user_id: {user.get('id')}",
        f"username: @{user.get('username')}" if user.get("username") else "username: (none)",
        f"name: {user.get('first_name','')} {user.get('last_name','')}".strip()
    ]
    if chat.get("type") == "private" and chat.get("id") == user.get("id"):
        parts.append("(In private chats, chat_id == user_id)")
    return "\n".join(parts)

def main():
    ap = argparse.ArgumentParser(description="Minimal Telegram bot that replies to /id with chat_id and user_id.")
    ap.add_argument("bot_token", help="Telegram bot token")
    ap.add_argument("--timeout", type=int, default=30, help="getUpdates long-poll timeout (seconds)")
    args = ap.parse_args()

    try:
        me = get_me(args.bot_token)
        bot_username = me.get("username")
        print(f"Bot is @{bot_username}")
    except Exception as e:
        print(f"[warn] getMe failed: {e}; continuing without username filter", file=sys.stderr)
        bot_username = None

    print("Listening for /id … (Ctrl+C to stop)")
    offset = None
    while True:
        try:
            updates = get_updates(args.bot_token, offset, timeout=args.timeout)
            for upd in updates:
                offset = upd["update_id"] + 1  # advance immediately

                msg = upd.get("message")
                if not msg:
                    continue

                text = extract_text(msg)
                cmd = normalize_command(text, bot_username)
                if cmd == "/id":
                    try:
                        reply = format_id_reply(msg)
                        send_message(
                            args.bot_token,
                            chat_id=msg["chat"]["id"],
                            text=reply,
                            reply_to_message_id=msg.get("message_id"),
                        )
                        # Optional: log to console
                        print(f"Replied with IDs for chat {msg['chat']['id']}")
                    except Exception as e:
                        print(f"[warn] failed to reply to /id: {e}", file=sys.stderr)

        except requests.RequestException as e:
            print(f"[warn] network error: {e}; retrying in 2s", file=sys.stderr)
            time.sleep(2)
        except KeyboardInterrupt:
            print("\nExiting…")
            break
        except Exception as e:
            print(f"[error] {e}; retrying in 2s", file=sys.stderr)
            time.sleep(2)

if __name__ == "__main__":
    main()
