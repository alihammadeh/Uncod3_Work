import os, json, time, urllib.parse, urllib.request
import boto3

BOT_TOKEN    = os.environ["BOT_TOKEN"]        # Telegram bot token
SECRET_TOKEN = os.environ["SECRET_TOKEN"]     # must match setWebhook secret_token
ADMIN_IDS    = {int(x) for x in os.environ.get("ADMIN_IDS","").split(",") if x.strip().isdigit()}
TABLE_TRACKED = os.environ.get("TABLE_TRACKED", "TrackedAccounts")
TABLE_MESSAGES = os.environ.get("TABLE_MESSAGES", "Messages")

dynamodb = boto3.resource("dynamodb")
t_tracked = dynamodb.Table(TABLE_TRACKED)
t_messages = dynamodb.Table(TABLE_MESSAGES)

API_BASE = f"https://api.telegram.org/bot{BOT_TOKEN}/"

def tg_post(method: str, data: dict):
    body = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(API_BASE + method, data=body)
    with urllib.request.urlopen(req, timeout=20) as resp:
        js = json.loads(resp.read().decode("utf-8"))
    if not js.get("ok"):
        raise RuntimeError(f"Telegram {method} error: {js}")
    return js["result"]

def send_message(chat_id: int, text: str, reply_to_message_id: int | None = None):
    payload = {"chat_id": chat_id, "text": text, "disable_web_page_preview": True}
    if reply_to_message_id:
        payload["reply_to_message_id"] = reply_to_message_id
        payload["allow_sending_without_reply"] = True
    return tg_post("sendMessage", payload)

def extract_text(msg: dict) -> str | None:
    return msg.get("text") or msg.get("caption")

def normalize_command(text: str | None, bot_username: str | None) -> tuple[str | None, list[str]]:
    if not text or not text.startswith("/"):
        return None, []
    head, *rest = text.split()
    if "@" in head:
        cmd, _, target = head.partition("@")
        # if you want to be strict, fetch @username via getMe and compare here
        return cmd, rest
    return head, rest

def is_admin(user_id: int | None) -> bool:
    return bool(user_id and (not ADMIN_IDS or user_id in ADMIN_IDS))

def add_target(chat_id: int, user_id: int, added_by: int | None) -> bool:
    now = int(time.time())
    t_tracked.put_item(
        Item={"chat_id": chat_id, "user_id": user_id, "added_at": now, "added_by": added_by},
        ConditionExpression="attribute_not_exists(chat_id) AND attribute_not_exists(user_id)"
    )
    return True

def remove_target(chat_id: int, user_id: int) -> bool:
    resp = t_tracked.delete_item(
        Key={"chat_id": chat_id, "user_id": user_id},
        ReturnValues="ALL_OLD"
    )
    return "Attributes" in resp

def is_tracked(chat_id: int, user_id: int) -> bool:
    resp = t_tracked.get_item(Key={"chat_id": chat_id, "user_id": user_id}, ConsistentRead=True)
    return "Item" in resp

def store_message(msg: dict, is_edited: bool):
    chat_id = int(msg["chat"]["id"])
    mid = int(msg["message_id"])
    uid = int(msg["from"]["id"])
    date_unix = int(msg.get("date", int(time.time())))
    text = extract_text(msg)
    item = {
        "chat_id": chat_id,
        "message_id": mid,
        "user_id": uid,
        "date_unix": date_unix,
        "is_edited": bool(is_edited),
        "text": text or "",
        "raw_json": json.dumps(msg, ensure_ascii=False),
        "pair": f"{chat_id}#{uid}",  # for GSI gsi_pair_date
        # "ttl": date_unix + 30*24*3600,  # enable if TTL configured
    }
    # Upsert; if edited, we overwrite
    t_messages.put_item(Item=item)

def format_id_reply(msg: dict) -> str:
    chat = msg.get("chat", {})
    user = msg.get("from", {}) or {}
    title = chat.get("title")
    parts = [
        f"chat_id: {chat.get('id')}",
        f"chat_type: {chat.get('type')}" + (f" (title: {title})" if title else ""),
        f"user_id: {user.get('id')}",
        f"username: @{user.get('username')}" if user.get('username') else "username: (none)",
        f"name: {user.get('first_name','')} {user.get('last_name','')}".strip(),
    ]
    if chat.get("type") == "private" and chat.get("id") == user.get("id"):
        parts.append("(In private chats, chat_id == user_id)")
    return "\n".join(parts)

def handle_command(cmd: str, args: list[str], msg: dict):
    chat_id = int(msg["chat"]["id"])
    from_id = int(msg.get("from", {}).get("id"))
    mid = int(msg.get("message_id"))
    if cmd in ("/id", "/help"):
        reply = format_id_reply(msg) if cmd == "/id" else (
            "Commands:\n"
            "/id — show IDs\n"
            "/track <user_id> [<chat_id>] — add a tracked pair (admin)\n"
            "/trackme — add (this chat, me) (admin)\n"
            "/untrack <user_id> [<chat_id>] — remove pair (admin)\n"
            "/untrackme — remove (this chat, me) (admin)\n"
            "/list [<chat_id>] — list tracked pairs (admin)"
        )
        send_message(chat_id, reply, mid)
        return

    if cmd in ("/track", "/trackme", "/untrack", "/untrackme", "/list"):
        if not is_admin(from_id):
            send_message(chat_id, "Not authorized.", mid)
            return
        try:
            if cmd == "/track":
                if not args:
                    send_message(chat_id, "Usage: /track <user_id> [<chat_id>]", mid); return
                uid = int(args[0]); cid = int(args[1]) if len(args) > 1 else chat_id
                try:
                    add_target(cid, uid, from_id)
                    send_message(chat_id, f"Now tracking (chat_id={cid}, user_id={uid})", mid)
                except Exception:
                    send_message(chat_id, f"Already tracking (chat_id={cid}, user_id={uid})", mid)

            elif cmd == "/trackme":
                try:
                    add_target(chat_id, from_id, from_id)
                    send_message(chat_id, f"Now tracking (chat_id={chat_id}, user_id={from_id})", mid)
                except Exception:
                    send_message(chat_id, f"Already tracking (chat_id={chat_id}, user_id={from_id})", mid)

            elif cmd == "/untrack":
                if not args:
                    send_message(chat_id, "Usage: /untrack <user_id> [<chat_id>]", mid); return
                uid = int(args[0]); cid = int(args[1]) if len(args) > 1 else chat_id
                removed = remove_target(cid, uid)
                send_message(chat_id, f"{'Removed' if removed else 'Not found'} (chat_id={cid}, user_id={uid})", mid)

            elif cmd == "/untrackme":
                removed = remove_target(chat_id, from_id)
                send_message(chat_id, f"{'Removed' if removed else 'Not found'} (chat_id={chat_id}, user_id={from_id})", mid)

            elif cmd == "/list":
                cid = int(args[0]) if args else None
                if cid is None:
                    # list for this chat
                    resp = t_tracked.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("chat_id").eq(chat_id))
                    items = resp.get("Items", [])
                else:
                    resp = t_tracked.query(KeyConditionExpression=boto3.dynamodb.conditions.Key("chat_id").eq(cid))
                    items = resp.get("Items", [])
                if not items:
                    send_message(chat_id, "No tracked pairs.", mid)
                else:
                    lines = [f"{len(items)} tracked pair(s):"]
                    for it in items:
                        lines.append(f"- chat_id={it['chat_id']}, user_id={it['user_id']} (by {it.get('added_by')}, at {it.get('added_at')})")
                    send_message(chat_id, "\n".join(lines), mid)

        except ValueError:
            send_message(chat_id, "IDs must be numeric.", mid)

def lambda_handler(event, context):
    # 1) Verify Telegram secret header
    headers = {k.lower(): v for k, v in (event.get("headers") or {}).items()}
    if headers.get("x-telegram-bot-api-secret-token") != SECRET_TOKEN:
        return {"statusCode": 401, "body": "unauthorized"}

    # 2) Parse Telegram update
    try:
        update = json.loads(event.get("body") or "{}")
    except Exception:
        return {"statusCode": 400, "body": "bad json"}

    msg = update.get("message") or update.get("edited_message")
    if not msg:
        return {"statusCode": 200, "body": "ok"}  # ignore other updates

    text = extract_text(msg)
    cmd, args = normalize_command(text, None)

    # 3) Commands
    if cmd:
        handle_command(cmd, args, msg)
        return {"statusCode": 200, "body": "ok"}

    # 4) Non-command: store if tracked
    chat_id = int(msg.get("chat", {}).get("id"))
    from_id = int(msg.get("from", {}).get("id"))
    try:
        if is_tracked(chat_id, from_id):
            store_message(msg, is_edited=("edited_message" in update))
    except Exception as e:
        # log only; always return 200 to avoid webhook retries
        print("[error]", e)

    return {"statusCode": 200, "body": "ok"}
