#!/usr/bin/env python3
import argparse
import json
import sqlite3
import time
from typing import Optional
import requests
import sys
import os

API_URL = "https://api.telegram.org/bot{token}/{method}"

def get_updates(token: str, offset: Optional[int], timeout: int = 30):
    url = API_URL.format(token=token, method="getUpdates")
    params = {
        "timeout": timeout,
        "allowed_updates": json.dumps(["message", "edited_message"])
    }
    if offset is not None:
        params["offset"] = offset
    r = requests.get(url, params=params, timeout=35)
    r.raise_for_status()
    data = r.json()
    if not data.get("ok"):
        raise RuntimeError(f"Telegram API error: {data}")
    return data["result"]

def extract_text(msg: dict) -> Optional[str]:
    if "text" in msg:
        return msg["text"]
    if "caption" in msg:
        return msg["caption"]
    return None

def ensure_schema(conn: sqlite3.Connection):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS messages (
            chat_id        INTEGER NOT NULL,
            message_id     INTEGER NOT NULL,
            user_id        INTEGER NOT NULL,
            username       TEXT,
            first_name     TEXT,
            is_edited      INTEGER NOT NULL DEFAULT 0,
            date_unix      INTEGER,
            text           TEXT,
            raw_json       TEXT NOT NULL,
            PRIMARY KEY (chat_id, message_id)
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_messages_user ON messages(user_id)")
    conn.commit()

def upsert_message(conn: sqlite3.Connection, msg: dict, is_edited: bool):
    chat_id = msg.get("chat", {}).get("id")
    message_id = msg.get("message_id")
    sender = msg.get("from") or {}
    user_id = sender.get("id")
    username = sender.get("username")
    first_name = sender.get("first_name")
    date_unix = msg.get("date")
    text = extract_text(msg)
    raw_json = json.dumps(msg, ensure_ascii=False)

    conn.execute("""
        INSERT INTO messages (chat_id, message_id, user_id, username, first_name,
                              is_edited, date_unix, text, raw_json)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(chat_id, message_id) DO UPDATE SET
            user_id   = excluded.user_id,
            username  = excluded.username,
            first_name= excluded.first_name,
            is_edited = CASE WHEN excluded.is_edited = 1 THEN 1 ELSE messages.is_edited END,
            date_unix = excluded.date_unix,
            text      = excluded.text,
            raw_json  = excluded.raw_json
    """, (chat_id, message_id, user_id, username, first_name,
          1 if is_edited else 0, date_unix, text, raw_json))
    conn.commit()

def main():
    parser = argparse.ArgumentParser(
        description="Watch a Telegram chat for messages from a specific user and store them in SQLite."
    )
    parser.add_argument("bot_token", help="Telegram bot token")
    parser.add_argument("user_id", type=int, help="Numeric Telegram user id to track")
    parser.add_argument("chat_id", type=int, help="Numeric chat id (groups often start with -100...)")
    parser.add_argument("--db-path", default="telegram_messages.db", help="SQLite DB file path")
    parser.add_argument("--timeout", type=int, default=30, help="getUpdates long-poll timeout (seconds)")
    args = parser.parse_args()

    # DB init
    conn = sqlite3.connect(args.db_path)
    ensure_schema(conn)

    print(f"DB: {os.path.abspath(args.db_path)}")
    print(f"Watching chat_id={args.chat_id} for user_id={args.user_id} ...", flush=True)

    offset = None
    while True:
        try:
            updates = get_updates(args.bot_token, offset, timeout=args.timeout)
            for upd in updates:
                # advance offset first to avoid dupes even if processing fails
                offset = upd["update_id"] + 1

                msg = upd.get("message") or upd.get("edited_message")
                if not msg:
                    continue

                if msg.get("chat", {}).get("id") != args.chat_id:
                    continue

                sender = msg.get("from")
                if not sender or sender.get("id") != args.user_id:
                    continue

                is_edited = "edited_message" in upd
                upsert_message(conn, msg, is_edited)

                # brief console log
                print(json.dumps({
                    "type": "edited" if is_edited else "new",
                    "chat_id": args.chat_id,
                    "message_id": msg.get("message_id"),
                    "date_unix": msg.get("date"),
                    "user_id": sender.get("id"),
                    "username": sender.get("username"),
                    "text": extract_text(msg)
                }, ensure_ascii=False), flush=True)

        except requests.RequestException as e:
            print(f"[warn] network error: {e}; retrying in 2s", file=sys.stderr)
            time.sleep(2)
        except sqlite3.Error as e:
            print(f"[error] sqlite: {e}; retrying in 2s", file=sys.stderr)
            time.sleep(2)
        except KeyboardInterrupt:
            print("\nExiting…")
            break
        except Exception as e:
            print(f"[error] {e}; retrying in 2s", file=sys.stderr)
            time.sleep(2)

if __name__ == "__main__":
    main()
