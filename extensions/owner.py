import asyncio
import html
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import Forbidden, RetryAfter, TelegramError
from telegram.ext import (ApplicationHandlerStop, CallbackQueryHandler,
                          ChatMemberHandler, CommandHandler, ContextTypes,
                          TypeHandler)

OWNER_ID = 5371579102
OWNER_USERNAME = "zevax"
ROOT = Path(__file__).resolve().parent.parent
OTHERS = ROOT / "others"
KNOWN_GROUPS = {-1003872258356: ("", "w stuff")}
PAGE_SIZE = 10
USERS_FILE = OTHERS / "user.txt"
GROUPS_FILE = OTHERS / "groups.txt"
APPROVED_FILE = OTHERS / "approved_users.txt"
AUDIT_FILE = OTHERS / "audit.log"
_LOCK = threading.Lock()
_SYNC = {"at": 0.0, "ok": None, "error": ""}
_ENSURED = False
_ID_RE = re.compile(r"-?\d+")


OWNER_NAME = "⏤͟͞🇧🇩⌁𝙒𝙞𝙣𝙩𝙚𝙧𝙜𝙧𝙚𝙚𝙣 𝙈𝙖𝙧𝙨ヤ"


def _clean(value):
    return re.sub(r"[|\r\n]+", " ", str(value or "")).strip()


def _real_name(user):
    from extensions.common import real_name
    return _clean(real_name(user))


def _read_records(path):
    records = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except Exception:
        return records
    for line in lines:
        parts = [x.strip() for x in line.split("|")]
        if parts and _ID_RE.fullmatch(parts[0]):
            records[int(parts[0])] = (
                parts[1] if len(parts) > 1 else "",
                parts[2] if len(parts) > 2 else "",
                parts[3] if len(parts) > 3 else "")
    return records


def _read_ids(path):
    return set(_read_records(path))


def _write_records(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("".join(
        f"{i} | {u} | {n}" + (f" | {x}" if x else "") + "\n"
        if (u or n or x) else f"{i}\n"
        for i, (u, n, x) in records.items()), encoding="utf-8")
    os.replace(tmp, path)


def _write_ids(path, ids):
    old = _read_records(path)
    keep = [i for i in old if i in ids]
    keep += [i for i in ids if i not in old]
    _write_records(path, {i: old.get(i, ("", "", "")) for i in keep})


def _ensure_files():
    # Once per process: track() runs on EVERY update, and this used
    # to read+rewrite 3 files each time (CPU/IO on a capped host).
    global _ENSURED
    if _ENSURED:
        return
    with _LOCK:
        if _ENSURED:
            return
        _ENSURED = True
        for path in (USERS_FILE, APPROVED_FILE):
            records = _read_records(path)
            username, name, _x = records.get(OWNER_ID, ("", "", ""))
            if name in ("", "Wintergreen Mars"):
                name = OWNER_NAME
            records[OWNER_ID] = (username or f"@{OWNER_USERNAME}", name, "")
            _write_records(path, records)
        groups = _read_records(GROUPS_FILE)
        for gid, (username, title) in KNOWN_GROUPS.items():
            old_u, old_n, old_x = groups.get(gid, ("", "", ""))
            groups[gid] = (username or old_u, title or old_n, old_x)
        _write_records(GROUPS_FILE, groups)


def _add_id(path, value, username="", name="", expiry=None):
    if not isinstance(value, int) or not value:
        return False
    username = _clean(username)
    if username and not username.startswith("@"):
        username = "@" + username
    name = _clean(name)
    with _LOCK:
        records = _read_records(path)
        existed = value in records
        old_u, old_n, old_x = records.get(value, ("", "", ""))
        extra = old_x if expiry is None else (
            f"exp:{int(expiry)}" if expiry else "")
        new_rec = (username or old_u, name or old_n, extra)
        if existed and new_rec == (old_u, old_n, old_x):
            return False
        records[value] = new_rec
        _write_records(path, records)
        return not existed


def _as_id(value):
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        ident = value
    elif isinstance(value, str) and _ID_RE.fullmatch(value.strip()):
        ident = int(value)
    else:
        return None
    if ident > 0:
        return ident if ident >= 10000 else None
    return ident if ident <= -10000 else None


def _harvest_ids():
    found = set()

    def add(value):
        ident = _as_id(value)
        if ident:
            found.add(ident)

    def add_key(value):
        if isinstance(value, str) and ":" in value:
            add(value.split(":", 1)[0])
        elif isinstance(value, dict) and isinstance(
                value.get("__t"), list) and value["__t"]:
            add(value["__t"][0])
        else:
            add(value)

    def walk(value, depth=0):
        if depth > 7:
            return
        if isinstance(value, dict):
            for key, item in value.items():
                if key in ("chat_id", "user_id", "owner_id", "chat",
                           "owner"):
                    add(item)
                elif key in ("chats", "subs", "last", "provider",
                             "created", "packs", "afk") \
                        and isinstance(item, dict):
                    for ident in item:
                        add(ident)
                elif key in ("readers", "kb_installed") \
                        and isinstance(item, list):
                    for ident in item:
                        add(ident)
                elif key == "captcha_pending" \
                        and isinstance(item, dict):
                    for ident in item:
                        add_key(ident)
                elif key == "feds" and isinstance(item, dict):
                    for fed in item.values():
                        if isinstance(fed, dict):
                            add(fed.get("owner"))
                            for ident in fed.get("chats") or []:
                                add(ident)
                walk(item, depth + 1)
        elif isinstance(value, list):
            for item in value:
                walk(item, depth + 1)

    top_key_files = {"catchup.json"}
    for path in ROOT.glob("*.json"):
        if path.name == "bot_heartbeat.json":
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if path.name in top_key_files and isinstance(data, dict):
            for ident in data:
                add(ident)
        if isinstance(data, dict) \
                and isinstance(data.get("entries"), list):
            for pair in data["entries"]:
                if isinstance(pair, list) and len(pair) == 2:
                    add_key(pair[0])
                    walk(pair[1])
            continue
        walk(data)
    return found


def harvest_state():
    _ensure_files()
    found = _harvest_ids()
    with _LOCK:
        users = _read_records(USERS_FILE)
        groups = _read_records(GROUPS_FILE)
        for ident in sorted(found):
            if ident > 0:
                users.setdefault(ident, ("", "", ""))
            else:
                groups.setdefault(ident, ("", "", ""))
        _write_records(USERS_FILE, users)
        _write_records(GROUPS_FILE, groups)
    return users, groups


def _merge_records(records):
    _ensure_files()
    with _LOCK:
        for kind, path in (("users", USERS_FILE),
                           ("groups", GROUPS_FILE)):
            current = _read_records(path)
            for ident, rec in records.get(kind, {}).items():
                if not isinstance(ident, int) or isinstance(ident, bool):
                    continue
                if (kind == "users") != (ident > 0):
                    continue
                username, name = (list(rec) + ["", ""])[:2]
                old_u, old_n, old_x = current.get(ident, ("", "", ""))
                current[ident] = (username or old_u, name or old_n, old_x)
            _write_records(path, current)


async def sync_dialogs(force=False, bot=None):
    """Best real route: state harvest + dialog attempt.

    Telegram restricts GetDialogs for bots, so past private users who
    never touched a state file cannot be listed by any API. Group
    members are NOT bot users and are never added to user.txt.
    Every private interaction is tracked from now on (track()).
    """
    if not force and time.time() - _SYNC["at"] < 300:
        return _SYNC["ok"]
    _SYNC["at"] = time.time()
    harvest_state()
    ok = False
    try:
        from extensions import mtproto
        records = await asyncio.wait_for(
            mtproto.harvest_dialogs(), timeout=60)
        if records is not None:
            _merge_records(records)
            ok = True
        _SYNC["error"] = "" if ok else mtproto._LAST_ERROR
    except Exception as e:
        _SYNC["error"] = str(e)
    _SYNC["ok"] = ok
    return ok



def _audit(action, actor=None, target="", detail=""):
    """Append-only owner-action log; never log message text/secrets."""
    try:
        OTHERS.mkdir(parents=True, exist_ok=True)
        if AUDIT_FILE.exists() and AUDIT_FILE.stat().st_size > 1_000_000:
            lines = AUDIT_FILE.read_text(
                encoding="utf-8", errors="ignore").splitlines()[-2000:]
            AUDIT_FILE.write_text("\n".join(lines) + "\n",
                                  encoding="utf-8")
        entry = {"ts": int(time.time()), "action": _clean(action)[:60],
                 "actor": actor, "target": _clean(target)[:80],
                 "detail": _clean(detail)[:200]}
        with _LOCK:
            with AUDIT_FILE.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except Exception:
        pass


def _expiry_of(extra):
    m = re.fullmatch(r"exp:(\d{1,12})", (extra or "").strip())
    return int(m.group(1)) if m else None


_APPROVED_CACHE = {"mtime": None, "map": {}}


def _approved_map():
    try:
        mtime = APPROVED_FILE.stat().st_mtime_ns
    except Exception:
        mtime = None
    if _APPROVED_CACHE["mtime"] != mtime:
        _APPROVED_CACHE["map"] = {
            i: _expiry_of(x)
            for i, (_u, _n, x) in _read_records(APPROVED_FILE).items()
            if i > 0}
        _APPROVED_CACHE["mtime"] = mtime
    return _APPROVED_CACHE["map"]


def premium_expiry(user_id):
    return _approved_map().get(user_id)


def is_owner(user_id):
    return user_id == OWNER_ID


def is_approved(user_id):
    if user_id == OWNER_ID:
        return True
    if not isinstance(user_id, int) or user_id <= 0:
        return False
    approved = _approved_map()
    if user_id not in approved:
        return False
    exp = approved[user_id]
    return exp is None or exp > time.time()


def badge(user_id):
    if user_id == OWNER_ID:
        return "👑 Owner"
    if is_approved(user_id):
        return "💎 Premium"
    return ""


def record_start(user):
    _ensure_files()
    if user is None:
        return
    if isinstance(user, int):
        if user > 0:
            _add_id(USERS_FILE, user)
        return
    if getattr(user, "is_bot", False) or not getattr(user, "id", 0) \
            or user.id <= 0:
        return
    username = getattr(user, "username", "") or ""
    name = _real_name(user)
    _add_id(USERS_FILE, user.id, username, name)
    if user.id == OWNER_ID:
        _add_id(APPROVED_FILE, user.id, username, name)


def track(user=None, chat=None):
    _ensure_files()
    chat_type = getattr(chat, "type", "") if chat is not None else ""
    if chat_type in ("group", "supergroup", "channel"):
        _add_id(GROUPS_FILE, chat.id,
                getattr(chat, "username", "") or "",
                getattr(chat, "title", "") or "")
    elif chat_type == "private" and user is not None \
            and not getattr(user, "is_bot", False):
        record_start(user)


async def _track_update(update: Update, context):
    try:
        track(update.effective_user, update.effective_chat)
    except Exception:
        pass


async def _track_member(update: Update, context):
    chat = update.effective_chat
    member = update.my_chat_member
    if chat is None or member is None:
        return
    status = member.new_chat_member.status
    if status in ("member", "administrator", "creator"):
        track(None, chat)
    elif status in ("left", "kicked"):
        with _LOCK:
            ids = _read_ids(GROUPS_FILE)
            ids.discard(chat.id)
            _write_ids(GROUPS_FILE, ids)


def _target_id(update, context):
    msg = update.message
    if msg and msg.reply_to_message and msg.reply_to_message.from_user:
        return msg.reply_to_message.from_user.id
    for arg in (context.args or []):
        if _ID_RE.fullmatch(arg.strip()):
            return int(arg)
    return None


def _owner_private(update):
    chat = update.effective_chat
    user = update.effective_user
    return bool(user and user.id == OWNER_ID and chat
                and chat.type == "private")


async def _owner_gate(update, action):
    """True only for Mars in private chat; deny everyone else.

    Non-owner in private gets one owner-only reply, group stays
    silent (no spam, no data), Mars in a group is told to use
    private chat. Premium approval never grants owner access.
    """
    if _owner_private(update):
        return True
    user = update.effective_user
    chat = update.effective_chat
    _audit(f"denied_{action}", getattr(user, "id", None))
    msg = getattr(update, "message", None)
    if msg is not None and chat is not None:
        if user is not None and user.id == OWNER_ID:
            await msg.reply_text(
                "👑 এই command শুধু private chat-এ চলবে 🙂")
        elif chat.type == "private":
            await msg.reply_text(
                "👑 This command is only for the bot owner 🙂")
    return False



_BCAST_PENDING = {}
_BCAST_RUN = {"active": False, "cancel": False}


def _broadcast_targets(users, groups):
    seen, targets = set(), []
    for kind, records in (("users", users), ("groups", groups)):
        for ident in records:
            if not isinstance(ident, int) or ident in seen:
                continue
            if ident == OWNER_ID:
                continue
            if (kind == "users") != (ident > 0) or abs(ident) < 10000:
                continue
            seen.add(ident)
            targets.append((ident, kind))
    return targets


async def _run_broadcast(update, context, payload):
    if _BCAST_RUN["active"]:
        await update.effective_message.reply_text(
            "📣 A broadcast is already running.")
        return
    _BCAST_RUN.update(active=True, cancel=False)
    targets = payload["targets"]
    stats = {"users": [0, 0], "groups": [0, 0]}
    failed_ids = []
    try:
        for chat_id, kind in targets:
            if _BCAST_RUN["cancel"]:
                break
            sent = False
            for _attempt in range(4):
                try:
                    if payload.get("copy"):
                        await context.bot.copy_message(
                            chat_id, payload["copy"][0],
                            payload["copy"][1])
                    else:
                        await context.bot.send_message(
                            chat_id,
                            "📣 <b>Announcement</b>\n\n"
                            + html.escape(payload["text"])
                            + "\n\n— <b>Mars Ai Assistant</b> 🔥",
                            parse_mode="HTML")
                    sent = True
                    break
                except RetryAfter as e:
                    await asyncio.sleep(
                        min(float(e.retry_after) + 1, 65))
                except (Forbidden, TelegramError):
                    break
            stats[kind][0 if sent else 1] += 1
            if not sent:
                failed_ids.append(chat_id)
            await asyncio.sleep(0.05)
    finally:
        _BCAST_RUN["active"] = False
    sent_n = stats["users"][0] + stats["groups"][0]
    failed_n = stats["users"][1] + stats["groups"][1]
    _audit("broadcast_cancelled" if _BCAST_RUN["cancel"]
           else "broadcast_done", OWNER_ID,
           detail=f"sent={sent_n} failed={failed_n} "
                  f"total={len(targets)} failed_ids={failed_ids[:50]}")
    await context.bot.send_message(
        OWNER_ID,
        "📣 <b>Broadcast " + ("cancelled" if _BCAST_RUN["cancel"]
                              else "done") + "</b>\n\n"
        f"👤 Users: <code>{stats['users'][0]}</code> sent · "
        f"<code>{stats['users'][1]}</code> failed\n"
        f"👥 Groups: <code>{stats['groups'][0]}</code> sent · "
        f"<code>{stats['groups'][1]}</code> failed\n"
        f"✅ Sent: <code>{sent_n}</code> · "
        f"❌ Failed: <code>{failed_n}</code> · "
        f"📬 Total: <code>{len(targets)}</code>",
        parse_mode="HTML")


async def forward_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_gate(update, "forward"):
        return
    msg = update.message
    args = list(context.args or [])
    dry = bool(args and args[0].lower() == "dry")
    if dry:
        args = args[1:]
    text = " ".join(args).strip()[:3500]
    reply = msg.reply_to_message if msg else None
    if not text and reply is None:
        await msg.reply_html(
            "📣 <b>Broadcast</b>\n\n"
            "Usage: <code>/forward your message</code> — shows a "
            "dry-run count first, sends only after you tap Send.\n"
            "<code>/forward dry your message</code> — count only.\n"
            "Or reply to any message with <code>/forward</code>.")
        return
    await sync_dialogs(bot=context.bot)
    users, groups = harvest_state()
    targets = _broadcast_targets(users, groups)
    n_users = sum(1 for _i, k in targets if k == "users")
    n_groups = len(targets) - n_users
    preview = html.escape(text[:500]) if text else "(replied message)"
    head = ("📣 <b>Broadcast dry-run</b>\n\n" if dry else
            "📣 <b>Broadcast preview — not sent yet</b>\n\n")
    body = (head
            + f"👤 Users: <code>{n_users}</code> · "
            f"👥 Groups: <code>{n_groups}</code> · "
            f"📬 Total: <code>{len(targets)}</code> "
            "(deduped, you excluded)\n\n"
            f"<blockquote expandable>{preview}</blockquote>")
    _audit("broadcast_dry_run" if dry else "broadcast_preview",
           OWNER_ID, detail=f"users={n_users} groups={n_groups} "
                            f"chars={len(text)}")
    if dry or not targets:
        await msg.reply_html(body + ("\n\nNothing sent."
                                     if dry else
                                     "\n\nNo targets."))
        return
    now = time.time()
    for tok in [t for t, v in _BCAST_PENDING.items()
                if v["exp"] < now]:
        _BCAST_PENDING.pop(tok, None)
    token = secrets.token_urlsafe(9)
    _BCAST_PENDING[token] = {
        "exp": now + 300, "targets": targets, "text": text,
        "copy": (reply.chat_id, reply.message_id)
        if reply is not None and not text else None}
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton(
            f"📣 Send to {len(targets)}",
            callback_data=f"owner:bcast:{token}:send"),
        InlineKeyboardButton(
            "✖️ Cancel",
            callback_data=f"owner:bcast:{token}:cancel")]])
    await msg.reply_html(body, reply_markup=kb)


async def _broadcast_callback(update: Update, context):
    query = update.callback_query
    if not query:
        return
    if not _owner_private(update):
        _audit("denied_broadcast_callback",
               getattr(query.from_user, "id", None))
        await query.answer("👑 Owner only", show_alert=True)
        return
    parts = (query.data or "").split(":")
    if len(parts) != 4 or parts[1] != "bcast":
        await query.answer()
        return
    token, action = parts[2], parts[3]
    if token == "run" and action == "cancel":
        _BCAST_RUN["cancel"] = True
        await query.answer("Stopping after current send…")
        return
    payload = _BCAST_PENDING.pop(token, None)
    if payload is None or payload["exp"] < time.time():
        await query.answer("Expired — run /forward again.",
                           show_alert=True)
        return
    if action == "cancel":
        _audit("broadcast_cancelled_preview", OWNER_ID)
        await query.answer("Cancelled")
        try:
            await query.edit_message_text("📣 Broadcast cancelled.")
        except TelegramError:
            pass
        return
    if action != "send":
        await query.answer()
        return
    if _BCAST_RUN["active"]:
        await query.answer("A broadcast is already running.",
                           show_alert=True)
        return
    await query.answer("Sending…")
    kb = InlineKeyboardMarkup([[InlineKeyboardButton(
        "🛑 Stop broadcast", callback_data="owner:bcast:run:cancel")]])
    try:
        await query.edit_message_text(
            f"📣 Sending to {len(payload['targets'])} chats…",
            reply_markup=kb)
    except TelegramError:
        pass
    await _run_broadcast(update, context, payload)

async def approve_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _owner_private(update):
        chat = update.effective_chat
        if chat is not None and chat.type == "private":
            await _owner_gate(update, "approve")
            raise ApplicationHandlerStop
        return  # group: management /approve (group admins) handles it
    target = _target_id(update, context)
    if not target or target <= 0:
        await update.message.reply_html(
            "💎 <b>Approve premium</b>\n\n"
            "Usage: <code>/approve 123456789</code> "
            "or reply to their message with <code>/approve</code>\n"
            "Optional expiry: <code>/approve 123456789 30d</code> "
            "(7d / 30d / 1y / forever)")
        raise ApplicationHandlerStop
    expiry = 0
    for arg in (context.args or []):
        m = re.fullmatch(r"(\d{1,4})([dwy])", arg.strip().lower())
        if m:
            days = int(m.group(1)) * {"d": 1, "w": 7, "y": 365}[m.group(2)]
            expiry = int(time.time()) + min(days, 3650) * 86400
        elif arg.strip().lower() == "forever":
            expiry = 0
    _ensure_files()
    username = name = ""
    reply = update.message.reply_to_message if update.message else None
    src = reply.from_user if reply else None
    if src is not None and src.id == target:
        username = src.username or ""
        name = _real_name(src)
    if not username:
        username, name, _x = _read_records(USERS_FILE).get(target, ("", "", ""))
    if not username:
        try:
            chat = await context.bot.get_chat(target)
            username = getattr(chat, "username", "") or ""
            name = getattr(chat, "full_name", "") or name
        except Exception:
            pass
    added = _add_id(APPROVED_FILE, target, username, name,
                    expiry=expiry)
    _audit("approve", OWNER_ID, target,
           f"expiry={expiry or 'forever'} new={added}")
    await update.message.reply_html(
        f"💎 <code>{target}</code> "
        + ("is now <b>Premium approved</b> ✅" if added
           else "Premium updated ✅")
        + (f"\n⏳ Expires: <code>"
           f"{time.strftime('%Y-%m-%d', time.gmtime(expiry))} UTC</code>"
           if expiry else "\n♾️ No expiry"))
    try:
        await context.bot.send_message(
            target,
            "💎 <b>Premium unlocked!</b>\n\n"
            "Mars approved you — /aipro and premium features "
            "are now yours 🔥",
            parse_mode="HTML")
    except Exception:
        pass
    raise ApplicationHandlerStop


async def unapprove_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _owner_private(update):
        chat = update.effective_chat
        if chat is not None and chat.type == "private":
            await _owner_gate(update, "unapprove")
            raise ApplicationHandlerStop
        return  # group: management /unapprove (group admins) handles it
    target = _target_id(update, context)
    if not target:
        await update.message.reply_html(
            "Usage: <code>/unapprove 123456789</code> "
            "or reply with <code>/unapprove</code>")
        raise ApplicationHandlerStop
    if target == OWNER_ID:
        await update.message.reply_text("👑 The owner stays approved.")
        raise ApplicationHandlerStop
    with _LOCK:
        ids = _read_ids(APPROVED_FILE)
        existed = target in ids
        ids.discard(target)
        _write_ids(APPROVED_FILE, ids)
    _audit("unapprove", OWNER_ID, target, f"existed={existed}")
    await update.message.reply_html(
        f"💎 <code>{target}</code> "
        + ("premium removed." if existed else "was not approved."))
    raise ApplicationHandlerStop


async def approved_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _owner_private(update):
        chat = update.effective_chat
        if chat is not None and chat.type == "private":
            await _owner_gate(update, "approved")
            raise ApplicationHandlerStop
        return  # group: management /approved (group admins) handles it
    _ensure_files()
    records = _read_records(APPROVED_FILE)
    expired = [i for i, (_u, _n, x) in records.items()
               if i != OWNER_ID and _expiry_of(x)
               and _expiry_of(x) <= time.time()]
    if expired:
        with _LOCK:
            ids_now = _read_ids(APPROVED_FILE) - set(expired)
            _write_ids(APPROVED_FILE, ids_now)
        _audit("premium_expired_pruned", OWNER_ID,
               detail=f"ids={expired[:50]}")
        records = _read_records(APPROVED_FILE)
    ids = sorted(records)
    lines = ["💎 <b>Premium approved users</b>\n"]
    for i in ids:
        u, n, x = records[i]
        who = " ".join(x for x in (html.escape(u), html.escape(n)) if x)
        icon = "👑" if i == OWNER_ID else "💎"
        exp = _expiry_of(x)
        when = (f" · ⏳ {time.strftime('%Y-%m-%d', time.gmtime(exp))}"
                if exp else "")
        lines.append(f"{icon} <code>{i}</code>"
                     + (f" — {who}" if who else "") + when)
    lines.append(f"\nTotal: <code>{len(ids)}</code>")
    await update.message.reply_html("\n".join(lines))
    raise ApplicationHandlerStop


async def _enrich_page(bot, kind, page_records):
    path = USERS_FILE if kind == "users" else GROUPS_FILE
    enriched = {}
    for ident, (username, name, _x) in page_records:
        members = None
        if not username or not name or kind == "groups":
            try:
                chat = await bot.get_chat(ident)
                username = getattr(chat, "username", "") or username
                if username and not username.startswith("@"):
                    username = "@" + username
                name = (getattr(chat, "full_name", "")
                        or getattr(chat, "title", "") or name)
                members = getattr(chat, "member_count", None)
                if members is None and kind == "groups":
                    try:
                        members = await bot.get_chat_member_count(ident)
                    except Exception:
                        members = None
                _add_id(path, ident, username, name)
            except Exception:
                pass
        enriched[ident] = (username, _clean(name), members)
    return enriched


async def _list_page(bot, kind, page):
    await sync_dialogs(bot=bot)
    users, groups = harvest_state()
    records = users if kind == "users" else groups
    items = list(records.items())
    pages = max(1, (len(items) + PAGE_SIZE - 1) // PAGE_SIZE)
    page = min(max(0, page), pages - 1)
    chunk = items[page * PAGE_SIZE:(page + 1) * PAGE_SIZE]
    enriched = await _enrich_page(bot, kind, chunk)
    approved = {i for i in _approved_map() if is_approved(i)}
    icon = "👤" if kind == "users" else "👥"
    title = "All users" if kind == "users" else "All groups"
    lines = [f"{icon} <b>{title}</b> — "
             f"<code>{len(items)}</code> total\n"]
    for pos, (ident, _old) in enumerate(
            chunk, start=page * PAGE_SIZE + 1):
        username, name, members = enriched[ident]
        badge_icon = ""
        if kind == "users":
            badge_icon = (" 👑" if ident == OWNER_ID else
                          " 💎" if ident in approved else "")
        who = " · ".join(x for x in (
            html.escape(name), html.escape(username)) if x)
        lines.append(
            f"{pos}. <code>{ident}</code>{badge_icon}"
            + (f"\n{who}" if who else "")
            + (f"\nMembers: <code>{members}</code>"
               if members is not None else ""))
    if not chunk:
        lines.append("No records yet.")
    lines.append(f"\nPage <code>{page + 1}/{pages}</code>")
    if kind == "users":
        lines.append(
            f"👥 Groups: <code>{len(groups)}</code> · "
            f"💎 Premium: <code>{len(approved)}</code>")
        if _SYNC["ok"]:
            lines.append("🔌 Synced from Telegram dialogs ✅")
        elif _SYNC["ok"] is False:
            lines.append(
                "\nℹ️ Telegram restricts bot dialog lists, so past "
                "private users can't be fetched by any API. Everyone "
                "who interacts privately from now is tracked "
                "automatically. Add old friends manually:\n"
                "<code>/adduser @username</code>")
    buttons = []
    if page > 0:
        buttons.append(InlineKeyboardButton(
            "⬅️ Back", callback_data=f"owner:{kind}:{page - 1}"))
    buttons.append(InlineKeyboardButton(
        f"{page + 1}/{pages}", callback_data="owner:noop"))
    if page < pages - 1:
        buttons.append(InlineKeyboardButton(
            "Next ➡️", callback_data=f"owner:{kind}:{page + 1}"))
    return "\n".join(lines), InlineKeyboardMarkup([buttons])


async def _list_cmd(update, context, kind):
    if not await _owner_gate(update, kind):
        return
    page = 0
    for arg in context.args or []:
        if arg.isdigit():
            page = int(arg) - 1
            break
    text, kb = await _list_page(context.bot, kind, page)
    await update.message.reply_html(text, reply_markup=kb)


async def sync_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_gate(update, "sync"):
        return
    ok = await sync_dialogs(force=True, bot=context.bot)
    _audit("syncusers", OWNER_ID, detail=f"ok={ok}")
    users, groups = harvest_state()
    head = ("🔌 <b>Sync done</b> ✅" if ok else
            "ℹ️ <b>Sync status</b>")
    note = "" if ok else (
        "\n\nTelegram restricts bot dialog lists "
        "(GetDialogsRequest), so past private users can't be "
        "fetched by any API — credentials/telethon are fine. "
        "State files were harvested, and every private "
        "interaction from now is tracked automatically. "
        "Group members are not bot users, so they are not added. "
        "Add old friends manually:\n"
        "<code>/adduser @username</code>")
    await update.message.reply_html(
        head
        + f"\n👤 Known users: <code>{len(users)}</code>"
        + f"\n👥 Known groups: <code>{len(groups)}</code>"
        + note)


_USERNAME_RE = re.compile(
    r"^(?:@|(?:https?://)?t\.me/)([A-Za-z]\w{3,31})/?$")


async def _add_by_username(username, name_override=""):
    try:
        from extensions import mtproto
        resolved = await mtproto.resolve_user(
            username, username=username)
    except Exception:
        resolved = None
    if not resolved or not resolved.get("id") or resolved.get("bot"):
        return f"❌ <code>@{html.escape(username)}</code> — not found"
    name = name_override or " ".join(x for x in (
        resolved.get("first_name") or "",
        resolved.get("last_name") or "") if x)
    uname = resolved.get("username") or username
    added = _add_id(USERS_FILE, int(resolved["id"]), uname, name)
    who = " · ".join(x for x in (
        html.escape(_clean(name)),
        html.escape("@" + uname.lstrip("@"))) if x)
    return (f"{'✅' if added else '✔️'} <code>{resolved['id']}</code>"
            + (f" {who}" if who else "")
            + ("" if added else " — already in users"))


async def adduser_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_gate(update, "adduser"):
        return
    args = list(context.args or [])
    reply = update.message.reply_to_message if update.message else None
    names = [m.group(1) if (m := _USERNAME_RE.match(a)) else None
             for a in args]
    if args and all(names):
        lines = [await _add_by_username(u) for u in names[:50]]
        _audit("adduser_bulk", OWNER_ID, detail=f"count={len(lines)}")
        head = "👤 <b>Add users</b>\n\n" if len(lines) > 1 else ""
        await update.message.reply_html(head + "\n".join(lines))
        return
    if names and names[0] and len(args) > 1:
        await update.message.reply_html(
            await _add_by_username(names[0], " ".join(args[1:])))
        return
    target = username = name = None
    if reply is not None and reply.from_user is not None \
            and not reply.from_user.is_bot:
        target = reply.from_user.id
        username = reply.from_user.username or ""
        name = _real_name(reply.from_user)
    if args and _ID_RE.fullmatch(args[0].strip()):
        target = int(args.pop(0))
    if target is None or target <= 0:
        await update.message.reply_html(
            "👤 <b>Add user manually</b>\n\n"
            "Usage: <code>/adduser @username</code>\n"
            "Bulk: <code>/adduser @one @two @three</code>\n"
            "Or <code>/adduser 123456789 @username Their Name</code>\n"
            "Or reply to their message with <code>/adduser</code>.")
        return
    if args and args[0].startswith("@"):
        username = args.pop(0)
    if args:
        name = " ".join(args)
    if not username or not name:
        old_u, old_n, _x = _read_records(USERS_FILE).get(target, ("", "", ""))
        username = username or old_u
        name = name or old_n
    if not username or not name:
        try:
            chat = await context.bot.get_chat(target)
            username = username or (getattr(chat, "username", "") or "")
            name = name or (getattr(chat, "full_name", "") or "")
        except Exception:
            pass
    added = _add_id(USERS_FILE, target, username or "", name or "")
    _audit("adduser", OWNER_ID, target, f"new={added}")
    who = " · ".join(x for x in (
        html.escape(_clean(name)), html.escape(_clean(username))) if x)
    await update.message.reply_html(
        f"👤 <code>{target}</code> "
        + ("added to users ✅" if added else "already in users ✅")
        + (f"\n{who}" if who else ""))


async def users_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _list_cmd(update, context, "users")


async def groups_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await _list_cmd(update, context, "groups")


async def _list_callback(update: Update, context):
    query = update.callback_query
    if not query:
        return
    if not _owner_private(update):
        _audit("denied_list_callback",
               getattr(query.from_user, "id", None))
        await query.answer("👑 Owner only", show_alert=True)
        return
    await query.answer()
    parts = (query.data or "").split(":")
    if len(parts) != 3 or parts[1] not in ("users", "groups") \
            or not parts[2].isdigit():
        return
    text, kb = await _list_page(
        context.bot, parts[1], int(parts[2]))
    try:
        await query.edit_message_text(
            text, parse_mode="HTML", reply_markup=kb)
    except TelegramError:
        pass



async def audit_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not await _owner_gate(update, "audit"):
        return
    n = 20
    for arg in (context.args or []):
        if arg.isdigit():
            n = max(1, min(50, int(arg)))
    try:
        lines = AUDIT_FILE.read_text(
            encoding="utf-8", errors="ignore").splitlines()[-n:]
    except Exception:
        lines = []
    out = ["🧾 <b>Owner audit log</b>\n"]
    for line in lines:
        try:
            e = json.loads(line)
            when = time.strftime("%m-%d %H:%M",
                                 time.gmtime(e.get("ts", 0)))
            out.append(
                f"<code>{when}</code> {html.escape(str(e.get('action')))}"
                f" · actor <code>{e.get('actor')}</code>"
                + (f" · target <code>{html.escape(str(e['target']))}</code>"
                   if e.get("target") else "")
                + (f"\n{html.escape(str(e['detail']))}"
                   if e.get("detail") else ""))
        except Exception:
            continue
    if len(out) == 1:
        out.append("No entries yet.")
    await update.message.reply_html("\n".join(out)[:4000])


def register(app):
    if app.bot_data.get("_owner_registered"):
        return
    app.bot_data["_owner_registered"] = True
    harvest_state()
    app.add_handler(TypeHandler(Update, _track_update), group=-2)
    app.add_handler(ChatMemberHandler(
        _track_member, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(CommandHandler("forward", forward_cmd))
    app.add_handler(CommandHandler("approve", approve_cmd), group=-1)
    app.add_handler(CommandHandler("unapprove", unapprove_cmd), group=-1)
    app.add_handler(CommandHandler("approved", approved_cmd), group=-1)
    app.add_handler(CommandHandler("users", users_cmd))
    app.add_handler(CommandHandler("syncusers", sync_cmd))
    app.add_handler(CommandHandler("adduser", adduser_cmd))
    app.add_handler(CommandHandler("groups", groups_cmd))
    app.add_handler(CommandHandler("audit", audit_cmd))
    app.add_handler(CallbackQueryHandler(
        _list_callback, pattern=r"^owner:(users|groups|noop)(:\d+)?$"))
    app.add_handler(CallbackQueryHandler(
        _broadcast_callback, pattern=r"^owner:bcast:"))
