import asyncio
import hashlib
import json
import random
import re
import secrets
import time
import unicodedata
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import BadRequest, Forbidden
from telegram.ext import (
    ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
    MessageHandler, filters,
)

from extensions.common import load_json_state, save_json_state

_STATE_FILE = Path(__file__).resolve().parent.parent / "management_state.json"
OWNER_ID = 5371579102


_STATE = {"chats": {}, "feds": {}, "afk": {},
          "captcha_pending": {}}


def _load_state():
    data = load_json_state(_STATE_FILE)
    if data is None:
        return
    for key in ("chats", "feds", "afk", "captcha_pending"):
        if isinstance(data.get(key), dict):
            _STATE[key] = data[key]


def _save_state():
    _STATE["captcha_pending"] = {
        f"{chat}:{user}": entry
        for (chat, user), entry in _CAPTCHA_PENDING.items()}
    save_json_state(_STATE_FILE, _STATE)


def _chat_defaults():
    return {
        "rules": "",
        "welcome": {"enabled": True, "text": ""},
        "goodbye": {"enabled": True, "text": ""},
        "notes": {}, "filters": {}, "locks": {},
        "flood": {"limit": 0, "mode": "mute"},
        "blacklist": {"words": [], "mode": "delete"},
        "warn_limit": 3, "warn_mode": "ban",
        "warns": {}, "approved": [],
        "captcha": {"enabled": False, "kick_time": 300},
        "report": True, "log_channel": None, "fed_id": None,
    }


def _chat(cid):
    cid = str(cid)
    chats = _STATE.setdefault("chats", {})
    if not isinstance(chats.get(cid), dict):
        chats[cid] = _chat_defaults()
    for k, v in _chat_defaults().items():
        if v is not None and not isinstance(chats[cid].get(k), type(v)):
            chats[cid][k] = v
        elif isinstance(v, dict):
            for sub_k, sub_v in v.items():
                chats[cid][k].setdefault(sub_k, sub_v)
    _sanitize_chat(chats[cid])
    return chats[cid]


def _sanitize_chat(ch):
    def _int(v, default, lo, hi):
        return (max(lo, min(hi, v)) if type(v) is int else default)
    if not isinstance(ch.get("rules"), str):
        ch["rules"] = ""
    ch["rules"] = ch["rules"][:4000]
    for key in ("welcome", "goodbye"):
        w = ch[key]
        w["enabled"] = bool(w.get("enabled", True))
        w["text"] = (w["text"][:3000]
                     if isinstance(w.get("text"), str) else "")
    ch["notes"] = {
        str(k)[:64]: {"text": v["text"][:4000]}
        for k, v in list(ch["notes"].items())[:200]
        if isinstance(v, dict) and isinstance(v.get("text"), str)}
    ch["filters"] = {
        str(k)[:64].lower(): v[:2000]
        for k, v in list(ch["filters"].items())[:200]
        if isinstance(v, str) and str(k).strip()}
    ch["locks"] = {k: True for k, v in ch["locks"].items()
                   if k in LOCK_TYPES and v}
    ch["flood"]["limit"] = _int(ch["flood"].get("limit"), 0, 0, 50)
    if ch["flood"].get("mode") not in ("ban", "kick", "mute",
                                       "delete"):
        ch["flood"]["mode"] = "mute"
    words = ch["blacklist"].get("words")
    ch["blacklist"]["words"] = [
        w.lower()[:100] for w in words
        if isinstance(w, str) and w.strip()][:500] \
        if isinstance(words, list) else []
    if ch["blacklist"].get("mode") not in (
            "delete", "warn", "mute", "kick", "ban"):
        ch["blacklist"]["mode"] = "delete"
    ch["warn_limit"] = _int(ch.get("warn_limit"), 3, 1, 20)
    if ch.get("warn_mode") not in ("ban", "kick", "mute"):
        ch["warn_mode"] = "ban"
    warns = {}
    for uid, entry in ch["warns"].items():
        if not isinstance(entry, dict):
            continue
        reasons = entry.get("reasons")
        warns[str(uid)] = {
            "count": _int(entry.get("count"), 0, 0, 1000),
            "reasons": [str(r)[:300] for r in reasons][-20:]
            if isinstance(reasons, list) else []}
    ch["warns"] = warns
    ch["approved"] = [str(u) for u in ch["approved"]
                      if type(u) is int
                      or (isinstance(u, str) and u.lstrip("-")
                          .isdigit())][:500]
    ch["captcha"]["enabled"] = bool(ch["captcha"].get("enabled"))
    ch["captcha"]["kick_time"] = _int(
        ch["captcha"].get("kick_time"), 300, 30, 86400)
    ch["report"] = bool(ch.get("report", True))
    if type(ch.get("log_channel")) is not int:
        ch["log_channel"] = None
    if not isinstance(ch.get("fed_id"), str):
        ch["fed_id"] = None


_load_state()


_ADMIN_CACHE = {}
_ADMIN_TTL = 60


async def _admin_ids(context, chat_id):
    now = time.time()
    cached = _ADMIN_CACHE.get(chat_id)
    if cached and now - cached[0] < _ADMIN_TTL:
        return cached[1]
    try:
        members = await context.bot.get_chat_administrators(chat_id)
        ids = {m.user.id for m in members}
    except (BadRequest, Forbidden):
        return set()
    _ADMIN_CACHE[chat_id] = (now, ids)
    if len(_ADMIN_CACHE) > 500:
        for cid in [c for c, (ts, _i) in _ADMIN_CACHE.items()
                    if now - ts >= _ADMIN_TTL]:
            _ADMIN_CACHE.pop(cid, None)
    return ids


async def _is_admin(update, context, user_id=None):
    if user_id is None:
        msg = update.effective_message
        sender_chat = getattr(msg, "sender_chat", None)
        if sender_chat is not None and update.effective_chat \
                and sender_chat.id == update.effective_chat.id:
            return True  # anonymous group admin (Telegram-verified)
        if not update.effective_user:
            return False
        user_id = update.effective_user.id
    if user_id == OWNER_ID:
        return True
    return user_id in await _admin_ids(context, update.effective_chat.id)


_MEMBER_CACHE = {}
_RIGHT_LABEL = {
    "can_restrict_members": "Ban users",
    "can_delete_messages": "Delete messages",
    "can_pin_messages": "Pin messages",
    "can_promote_members": "Add new admins",
    "can_change_info": "Change group info",
    "can_manage_chat": "Manage group",
}


async def _chat_member(context, chat_id, user_id):
    now = time.time()
    cached = _MEMBER_CACHE.get((chat_id, user_id))
    if cached and now - cached[0] < 60:
        return cached[1]
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
    except (BadRequest, Forbidden):
        return None
    _MEMBER_CACHE[(chat_id, user_id)] = (now, member)
    if len(_MEMBER_CACHE) > 1000:
        for k in [k for k, (ts, _m) in _MEMBER_CACHE.items()
                  if now - ts >= 60]:
            _MEMBER_CACHE.pop(k, None)
    return member


_BOT_MEMBER_CACHE = {}
_BOT_MEMBER_TTL = 60


async def _bot_member(context, chat_id):
    now = time.time()
    cached = _BOT_MEMBER_CACHE.get(chat_id)
    if cached and now - cached[0] < _BOT_MEMBER_TTL:
        return cached[1]
    try:
        member = await context.bot.get_chat_member(chat_id, context.bot.id)
    except (BadRequest, Forbidden):
        return None
    _BOT_MEMBER_CACHE[chat_id] = (now, member)
    if len(_BOT_MEMBER_CACHE) > 500:
        for cid in [c for c, (ts, _m)
                    in _BOT_MEMBER_CACHE.items()
                    if now - ts >= _BOT_MEMBER_TTL]:
            _BOT_MEMBER_CACHE.pop(cid, None)
    return member


def _bot_can(member, attr):
    return bool(member and getattr(member, attr, False))


async def _require_admin(update, context, right="can_manage_chat"):
    if not update.message or not update.effective_user:
        return False
    if update.effective_chat.type == ChatType.PRIVATE:
        await update.message.reply_text(
            "This command only works in a group.")
        return False
    user = update.effective_user
    if user.id == OWNER_ID:
        return True
    msg = update.effective_message
    sender_chat = getattr(msg, "sender_chat", None)
    if sender_chat is not None \
            and sender_chat.id == update.effective_chat.id:
        if right in ("can_promote_members", "can_change_info"):
            await update.message.reply_text(
                "Anonymous admins can't use this command — "
                "post as yourself so the action is attributable.")
            return False
        return True
    member = await _chat_member(
        context, update.effective_chat.id, user.id)
    if member is not None and member.status == ChatMemberStatus.OWNER:
        return True
    if member is None or member.status != ChatMemberStatus.ADMINISTRATOR \
            or not getattr(member, right, False):
        await update.message.reply_text(
            "Only group admins with the "
            f"'{_RIGHT_LABEL.get(right, right)}' right can use "
            "this command.")
        return False
    return True


async def _get_target(update, context):
    msg = update.message
    if msg.reply_to_message and msg.reply_to_message.from_user:
        return msg.reply_to_message.from_user, None
    if not context.args:
        return None, ("Reply to the user's message, or give a username "
                      "(@user) or user ID.")
    raw = context.args[0].lstrip("@")
    if not (raw.isdigit() and int(raw) > 0) and not re.fullmatch(
            r"[A-Za-z]\w{4,31}", raw):
        return None, ("Reply to the user's message, or give a username "
                      "(@user) or user ID.")
    try:
        if raw.isdigit():
            user_id = int(raw)
        else:
            # get_chat_member needs a numeric id: resolve @username first.
            user_id = (await context.bot.get_chat(
                f"@{raw}")).id
        member = await context.bot.get_chat_member(
            update.effective_chat.id, user_id)
        return member.user, None
    except (BadRequest, Forbidden):
        return None, ("Couldn't find that user in this group. Reply to "
                      "one of their messages instead.")


def _mention(user):
    return (f'<a href="tg://user?id={user.id}">'
            f'{_html(user.full_name or "user")}</a>')


_DURATION_RE = re.compile(r"^(\d+)([mhdw])$")
_DURATION_UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 604800}


def _parse_duration(s):
    if not s:
        return None
    s = s.strip().lower()
    if len(s) > 12:
        return None
    if s.isdigit():
        secs = int(s) * 60
    else:
        m = _DURATION_RE.match(s)
        if not m:
            return None
        secs = int(m.group(1)) * _DURATION_UNITS[m.group(2)]
    # until_date <~30s away means forever to Telegram: 0 must not become permanent.
    if secs < 60:
        return None
    return min(secs, 366 * 86400)


def _fmt_duration(seconds):
    if seconds % 604800 == 0:
        return f"{seconds // 604800}w"
    if seconds % 86400 == 0:
        return f"{seconds // 86400}d"
    if seconds % 3600 == 0:
        return f"{seconds // 3600}h"
    return f"{seconds // 60}m"


def _reason_text(context, start=1):
    return " ".join(context.args[start:]).strip()[:500]


def _target_reason(update, context):
    msg = update.message
    replied = bool(msg and msg.reply_to_message
                   and msg.reply_to_message.from_user)
    return _reason_text(context, 0 if replied else 1)


async def _log(context, chat_id, text):
    ch = _STATE.get("chats", {}).get(str(chat_id), {})
    log_id = ch.get("log_channel")
    if not log_id:
        return
    try:
        await context.bot.send_message(
            log_id, text, parse_mode=ParseMode.HTML,
            disable_web_page_preview=True)
    except (BadRequest, Forbidden):
        pass


def _html(text):
    return (text or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _clip(text, limit=3800):
    text = text or ""
    return text if len(text) <= limit else text[:limit] + "…"


def _group_only(update):
    return update.effective_chat.type != ChatType.PRIVATE


async def _act_on_member(update, context, action, action_name):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id == context.bot.id:
        await update.message.reply_text("I can't do that to myself.")
        return
    if target.id == OWNER_ID:
        await update.message.reply_text(
            "I can't do that to the bot owner 👑")
        return
    if await _is_admin(update, context, target.id):
        await update.message.reply_text(
            "I can't do that to a group admin.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_restrict_members"):
        await update.message.reply_text(
            "I need the 'Ban users' admin right to do that. "
            "Promote me to admin with that permission first.")
        return
    reason = _target_reason(update, context)
    try:
        await action(update, context, target, reason)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't do that: {e}")
        return
    who = _mention(update.effective_user)
    tgt = _mention(target)
    extra = f"\nReason: {_html(reason)}" if reason else ""
    await update.message.reply_html(
        f"{action_name} {_html(target.full_name)} by {who}.{extra}")
    await _log(context, update.effective_chat.id,
               f"#{action_name.strip().lower().replace(' ', '_')} "
               f"{_html(target.full_name)} by "
               f"{_html(update.effective_user.full_name)}"
               f"{extra}")


async def _do_ban(update, context, target, reason, until=None):
    await context.bot.ban_chat_member(
        update.effective_chat.id, target.id, until_date=until,
        revoke_messages=False)


async def ban_cmd(update, context):
    await _act_on_member(update, context, _do_ban, "🔨 Banned")


async def _do_unban(update, context, target, reason):
    await context.bot.unban_chat_member(
        update.effective_chat.id, target.id, only_if_banned=True)


async def unban_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    try:
        await context.bot.unban_chat_member(
            update.effective_chat.id, target.id, only_if_banned=True)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't unban: {e}")
        return
    await update.message.reply_html(
        f"✅ Unbanned {_mention(target)}.")


async def _do_kick(update, context, target, reason):
    await context.bot.ban_chat_member(
        update.effective_chat.id, target.id, revoke_messages=False)
    await context.bot.unban_chat_member(
        update.effective_chat.id, target.id)


async def kick_cmd(update, context):
    await _act_on_member(update, context, _do_kick, "👢 Kicked")


async def _do_mute(update, context, target, reason, until=None):
    from telegram import ChatPermissions
    await context.bot.restrict_chat_member(
        update.effective_chat.id, target.id,
        ChatPermissions(can_send_messages=False),
        until_date=until)


async def mute_cmd(update, context):
    await _act_on_member(update, context,
                         lambda u, c, t, r: _do_mute(u, c, t, r), "🔇 Muted")


async def unmute_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    from telegram import ChatPermissions
    try:
        await context.bot.restrict_chat_member(
            update.effective_chat.id, target.id,
            ChatPermissions(can_send_messages=True,
                            can_send_audios=True, can_send_documents=True,
                            can_send_photos=True, can_send_videos=True,
                            can_send_video_notes=True,
                            can_send_voice_notes=True,
                            can_send_other_messages=True,
                            can_add_web_page_previews=True))
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't unmute: {e}")
        return
    await update.message.reply_html(f"🔊 Unmuted {_mention(target)}.")


async def tmute_cmd(update, context):
    if not context.args or len(context.args) < 1:
        await update.message.reply_text(
            "Usage: /tmute <time> (reply to a user)\n"
            "Example: /tmute 30m — time like 5m, 2h, 1d, 1w.")
        return
    dur = _parse_duration(context.args[-1])
    if dur is None:
        await update.message.reply_text(
            "Give a time like 5m, 2h, 1d or 1w.\nExample: /tmute 30m")
        return
    saved = context.args
    context.args = saved[:-1]
    try:
        await _act_on_member(
            update, context,
            lambda u, c, t, r: _do_mute(u, c, t, r,
                                       until=int(time.time()) + dur),
            f"🔇 Muted for {_fmt_duration(dur)}")
    finally:
        context.args = saved


async def tban_cmd(update, context):
    if not context.args:
        await update.message.reply_text(
            "Usage: /tban <time> (reply to a user)\n"
            "Example: /tban 1d — time like 5m, 2h, 1d, 1w.")
        return
    dur = _parse_duration(context.args[-1])
    if dur is None:
        await update.message.reply_text(
            "Give a time like 5m, 2h, 1d or 1w.\nExample: /tban 1d")
        return
    saved = context.args
    context.args = saved[:-1]
    try:
        await _act_on_member(
            update, context,
            lambda u, c, t, r: _do_ban(u, c, t, r,
                                      until=int(time.time()) + dur),
            f"🔨 Banned for {_fmt_duration(dur)}")
    finally:
        context.args = saved


_KICKME_AT = {}


async def kickme_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    user = update.effective_user
    if not user:
        return
    if await _is_admin(update, context):
        await update.message.reply_text("Admins can't kick themselves.")
        return
    _now = time.time()
    if _now - _KICKME_AT.get(user.id, 0) < 60:
        await update.message.reply_text("Give it a minute 🙂")
        return
    _KICKME_AT[user.id] = _now
    try:
        await context.bot.ban_chat_member(
            update.effective_chat.id, user.id, revoke_messages=False)
        await context.bot.unban_chat_member(
            update.effective_chat.id, user.id)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ {e}")
        return
    await update.message.reply_text("👋 Bye! You can rejoin with the invite link.")


async def promote_cmd(update, context):
    if not await _require_admin(update, context, "can_promote_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id in (context.bot.id, OWNER_ID):
        await update.message.reply_text("I can't change their admin rights.")
        return
    _tm = await _chat_member(context, update.effective_chat.id, target.id)
    if _tm is not None and _tm.status == ChatMemberStatus.OWNER:
        await update.message.reply_text("I can't change the group owner's rights.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_promote_members"):
        await update.message.reply_text(
            "I need the 'Add new admins' right to promote.")
        return
    try:
        await context.bot.promote_chat_member(
            update.effective_chat.id, target.id,
            can_change_info=True, can_delete_messages=True,
            can_invite_users=True, can_restrict_members=True,
            can_pin_messages=True, can_manage_chat=True)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't promote: {e}")
        return
    _ADMIN_CACHE.pop(update.effective_chat.id, None)
    _MEMBER_CACHE.pop((update.effective_chat.id, target.id), None)
    await _log(context, update.effective_chat.id,
               f"#promote {_html(target.full_name)} by "
               f"{_html(update.effective_user.full_name)}")
    await update.message.reply_html(f"⬆️ Promoted {_mention(target)} to admin.")


async def demote_cmd(update, context):
    if not await _require_admin(update, context, "can_promote_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id in (context.bot.id, OWNER_ID):
        await update.message.reply_text("I can't change their admin rights.")
        return
    _tm = await _chat_member(context, update.effective_chat.id, target.id)
    if _tm is not None and _tm.status == ChatMemberStatus.OWNER:
        await update.message.reply_text("I can't change the group owner's rights.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_promote_members"):
        await update.message.reply_text(
            "I need the 'Add new admins' right to demote.")
        return
    try:
        await context.bot.promote_chat_member(
            update.effective_chat.id, target.id,
            can_change_info=False, can_delete_messages=False,
            can_invite_users=False, can_restrict_members=False,
            can_pin_messages=False, can_manage_chat=False)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't demote: {e}")
        return
    _ADMIN_CACHE.pop(update.effective_chat.id, None)
    _MEMBER_CACHE.pop((update.effective_chat.id, target.id), None)
    await _log(context, update.effective_chat.id,
               f"#demote {_html(target.full_name)} by "
               f"{_html(update.effective_user.full_name)}")
    await update.message.reply_html(f"⬇️ Demoted {_mention(target)}.")


async def admins_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    try:
        members = await context.bot.get_chat_administrators(
            update.effective_chat.id)
    except (BadRequest, Forbidden):
        await update.message.reply_text("I can't read the admin list.")
        return
    lines = ["👮 <b>Admins</b>\n"]
    for m in members[:50]:
        tag = "👑" if m.status == ChatMemberStatus.OWNER else "🛡"
        lines.append(f"{tag} {_mention(m.user)} — <code>{m.user.id}</code>")
    if len(members) > 50:
        lines.append(f"…and {len(members) - 50} more")
    await update.message.reply_html("\n".join(lines))


def _warn_action_text(mode):
    return {"ban": "banned", "kick": "kicked", "mute": "muted"}.get(mode, "banned")


async def _apply_warn_action(update, context, target, mode):
    chat_id = update.effective_chat.id
    member = await _bot_member(context, chat_id)
    if not _bot_can(member, "can_restrict_members"):
        return " (couldn't apply the warn action — I need the 'Ban users' admin right)"
    try:
        if mode == "kick":
            await context.bot.ban_chat_member(chat_id, target.id)
            await context.bot.unban_chat_member(chat_id, target.id)
        elif mode == "mute":
            from telegram import ChatPermissions
            await context.bot.restrict_chat_member(
                chat_id, target.id,
                ChatPermissions(can_send_messages=False))
        else:
            await context.bot.ban_chat_member(chat_id, target.id)
    except (BadRequest, Forbidden) as e:
        return f" (warn action failed: {_html(str(e))})"
    return ""


async def warn_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id == context.bot.id:
        await update.message.reply_text("I can't warn myself.")
        return
    if target.id == OWNER_ID or await _is_admin(
            update, context, target.id):
        await update.message.reply_text("I can't warn a group admin.")
        return
    ch = _chat(update.effective_chat.id)
    reason = _target_reason(update, context) or "No reason given"
    entry = ch["warns"].setdefault(str(target.id), {"count": 0, "reasons": []})
    entry["count"] += 1
    entry["reasons"] = (entry["reasons"] + [reason[:300]])[-20:]
    limit = ch["warn_limit"]
    mode = ch["warn_mode"]
    _save_state()
    count = entry["count"]
    if count >= limit:
        ch["warns"].pop(str(target.id), None)
        _save_state()
        extra = await _apply_warn_action(update, context, target, mode)
        await update.message.reply_html(
            f"⚠️ {_mention(target)} reached {limit} warnings and was "
            f"{_warn_action_text(mode)}.{extra}")
        await _log(context, update.effective_chat.id,
                   f"#warnlimit {_html(target.full_name)} "
                   f"reached {limit} warns → {_warn_action_text(mode)}")
        return
    await update.message.reply_html(
        f"⚠️ Warned {_mention(target)} ({count}/{limit}).\n"
        f"Reason: {_html(reason)}")


async def unwarn_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    entry = ch["warns"].get(str(target.id))
    if not entry or entry["count"] <= 0:
        await update.message.reply_html(
            f"{_mention(target)} has no warnings.")
        return
    entry["count"] -= 1
    if entry["reasons"]:
        entry["reasons"].pop()
    if entry["count"] == 0:
        ch["warns"].pop(str(target.id), None)
    _save_state()
    await update.message.reply_html(
        f"✅ Removed one warning from {_mention(target)} "
        f"({entry['count']}/{ch['warn_limit']}).")


async def warns_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    target, err = await _get_target(update, context)
    if err:
        target = update.effective_user
    ch = _chat(update.effective_chat.id)
    entry = ch["warns"].get(str(target.id))
    if not entry:
        await update.message.reply_html(
            f"{_mention(target)} has no warnings.")
        return
    lines = [f"⚠️ {_mention(target)} — {entry['count']}/{ch['warn_limit']} warnings:"]
    for i, r in enumerate(entry["reasons"], 1):
        lines.append(f"{i}. {_html(r)}")
    await update.message.reply_html("\n".join(lines))


async def rmwarn_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    if ch["warns"].pop(str(target.id), None) is None:
        await update.message.reply_html(
            f"{_mention(target)} has no warnings.")
        return
    _save_state()
    await update.message.reply_html(
        f"✅ Cleared all warnings for {_mention(target)}.")


async def setwarnlimit_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text(
            "Usage: /setwarnlimit <number>\nExample: /setwarnlimit 3")
        return
    ch = _chat(update.effective_chat.id)
    ch["warn_limit"] = max(1, min(20, int(context.args[0][:6])))
    _save_state()
    await update.message.reply_text(
        f"Warn limit set to {ch['warn_limit']} — a user hitting it gets "
        f"{_warn_action_text(ch['warn_mode'])}.")


async def setwarnmode_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("ban", "kick", "mute"):
        await update.message.reply_text(
            "Usage: /setwarnmode <ban|kick|mute>\n"
            "What happens when a user hits the warn limit.")
        return
    ch = _chat(update.effective_chat.id)
    ch["warn_mode"] = context.args[0].lower()
    _save_state()
    await update.message.reply_text(
        f"Warn action set to {_warn_action_text(ch['warn_mode'])}.")


async def purge_cmd(update, context):
    if not await _require_admin(update, context, "can_delete_messages"):
        return
    msg = update.message
    if not msg.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /purge to delete everything from "
            "that message up to this one.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_delete_messages"):
        await update.message.reply_text(
            "I need the 'Delete messages' admin right to purge.")
        return
    start = msg.reply_to_message.message_id
    end = msg.message_id
    if end - start > 100:
        await update.message.reply_text(
            "That's more than 100 messages — reply to a closer one.")
        return
    deleted = 0
    ids = list(range(start, end + 1))
    try:
        await context.bot.delete_messages(update.effective_chat.id, ids)
        deleted = len(ids)
    except (BadRequest, Forbidden):
        for mid in ids:
            try:
                await context.bot.delete_message(
                    update.effective_chat.id, mid)
                deleted += 1
            except (BadRequest, Forbidden):
                pass
    note = await context.bot.send_message(
        update.effective_chat.id, f"🧹 Purged {deleted} message(s).")
    context.application.create_task(_delete_later(note, 3))


async def _delete_later(message, seconds):
    await asyncio.sleep(seconds)
    try:
        await message.delete()
    except (BadRequest, Forbidden):
        pass


async def del_cmd(update, context):
    if not await _require_admin(update, context, "can_delete_messages"):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /del to delete it.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_delete_messages"):
        await update.message.reply_text(
            "I need the 'Delete messages' admin right.")
        return
    try:
        await update.message.reply_to_message.delete()
        await update.message.delete()
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ {e}")


async def pin_cmd(update, context):
    if not await _require_admin(update, context, "can_pin_messages"):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /pin to pin it.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_pin_messages"):
        await update.message.reply_text(
            "I need the 'Pin messages' admin right.")
        return
    try:
        await update.message.reply_to_message.pin(
            disable_notification=len(context.args) > 0
            and context.args[0].lower() == "silent")
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't pin: {e}")
        return
    await update.message.reply_text("📌 Pinned.")


async def unpin_cmd(update, context):
    if not await _require_admin(update, context, "can_pin_messages"):
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /unpin to unpin it.")
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_pin_messages"):
        await update.message.reply_text(
            "I need the 'Pin messages' admin right.")
        return
    try:
        await update.message.reply_to_message.unpin()
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't unpin: {e}")
        return
    await update.message.reply_text("📌 Unpinned.")


async def unpinall_cmd(update, context):
    if not await _require_admin(update, context, "can_pin_messages"):
        return
    member = await _bot_member(context, update.effective_chat.id)
    if not _bot_can(member, "can_pin_messages"):
        await update.message.reply_text(
            "I need the 'Pin messages' admin right.")
        return
    try:
        await context.bot.unpin_all_chat_messages(update.effective_chat.id)
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ {e}")
        return
    await update.message.reply_text("📌 Unpinned all messages.")


async def rules_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    rules = _chat(update.effective_chat.id)["rules"]
    if not rules:
        await update.message.reply_text(
            "No rules set for this group yet.\n"
            "Admins can set them with /setrules <text>.")
        return
    await update.message.reply_html(
        f"📜 <b>Rules — {_html(update.effective_chat.title or 'this group')}</b>\n\n"
        f"{_html(_clip(rules, 3600))}")


async def setrules_cmd(update, context):
    if not await _require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setrules <text>\nOr reply to a message with /setrules.")
        return
    ch = _chat(update.effective_chat.id)
    ch["rules"] = text[:4000]
    _save_state()
    await update.message.reply_text("📜 Rules updated.")


async def clearrules_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["rules"] = ""
    _save_state()
    await update.message.reply_text("📜 Rules cleared.")


def _note_text(update, context, start=1):
    if update.message.reply_to_message and update.message.reply_to_message.text:
        return update.message.reply_to_message.text
    return " ".join(context.args[start:]).strip()


async def save_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /save <name> <text>\nOr reply to a message with /save <name>.")
        return
    name = context.args[0].lower().lstrip("#")[:64]
    text = _note_text(update, context, 1)
    if not text:
        await update.message.reply_text("Give the note some text.")
        return
    ch = _chat(update.effective_chat.id)
    if name not in ch["notes"] and len(ch["notes"]) >= 200:
        await update.message.reply_text(
            "Note limit reached (200) — delete one with "
            "/clear <name> first.")
        return
    ch["notes"][name] = {"text": text[:4000]}
    _save_state()
    await update.message.reply_text(f"📝 Saved note #{name}.")


async def get_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    if not context.args:
        await update.message.reply_text("Usage: /get <name>\nExample: /get rules")
        return
    name = context.args[0].lower().lstrip("#")
    note = _chat(update.effective_chat.id)["notes"].get(name)
    if not note:
        await update.message.reply_text(f"No note named #{name}.")
        return
    await update.message.reply_html(_html(_clip(note["text"])))


async def clear_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /clear <name>\nExample: /clear rules")
        return
    name = context.args[0].lower().lstrip("#")
    ch = _chat(update.effective_chat.id)
    if ch["notes"].pop(name, None) is None:
        await update.message.reply_text(f"No note named #{name}.")
        return
    _save_state()
    await update.message.reply_text(f"🗑 Deleted note #{name}.")


async def notes_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    notes = _chat(update.effective_chat.id)["notes"]
    if not notes:
        await update.message.reply_text(
            "No notes saved yet. Admins save one with /save <name> <text>.")
        return
    lines = ["📝 <b>Notes</b>\n"]
    names = sorted(notes)
    for name in names[:100]:
        lines.append(f"<code>#{_html(name)}</code>")
    if len(names) > 100:
        lines.append(f"…and {len(names) - 100} more")
    lines.append("\nUse /get &lt;name&gt; or send #name.")
    await update.message.reply_html("\n".join(lines))


async def clearall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    n = len(ch["notes"])
    ch["notes"] = {}
    _save_state()
    await update.message.reply_text(f"🗑 Deleted all {n} note(s).")


async def hashtag_note(update, context):
    msg = update.message
    if not msg or not msg.text or not _group_only(update):
        return
    text = msg.text.strip()
    if not text.startswith("#") or " " in text:
        return
    name = text[1:].lower()
    if not name:
        return
    note = _chat(update.effective_chat.id)["notes"].get(name)
    if note:
        await msg.reply_html(_html(_clip(note["text"])))


async def filter_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if len(context.args) < 2 and not update.message.reply_to_message:
        await update.message.reply_text(
            "Usage: /filter <keyword> <reply text>\n"
            "Or reply to a message with /filter <keyword>.")
        return
    keyword = context.args[0].lower().lstrip("#")[:64]
    text = _note_text(update, context, 1)
    if not text:
        await update.message.reply_text("Give the filter a reply.")
        return
    ch = _chat(update.effective_chat.id)
    if keyword not in ch["filters"] and len(ch["filters"]) >= 200:
        await update.message.reply_text(
            "Filter limit reached (200) — remove one with "
            "/stop <keyword> first.")
        return
    ch["filters"][keyword] = text[:2000]
    _save_state()
    await update.message.reply_text(
        f"🔎 Filter added: when someone says \"{keyword}\", I'll reply with that.")


async def stop_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /stop <keyword>\nExample: /stop hello")
        return
    keyword = context.args[0].lower().lstrip("#")[:64]
    ch = _chat(update.effective_chat.id)
    if ch["filters"].pop(keyword, None) is None:
        await update.message.reply_text(f"No filter for \"{keyword}\".")
        return
    _save_state()
    await update.message.reply_text(f"🗑 Removed filter \"{keyword}\".")


async def filters_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    flt = _chat(update.effective_chat.id)["filters"]
    if not flt:
        await update.message.reply_text(
            "No filters set. Admins add one with /filter <keyword> <reply>.")
        return
    lines = ["🔎 <b>Filters</b>\n"]
    keys = sorted(flt)
    for k in keys[:100]:
        lines.append(f"<code>{_html(k)}</code>")
    if len(keys) > 100:
        lines.append(f"…and {len(keys) - 100} more")
    await update.message.reply_html("\n".join(lines))


async def stopall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    n = len(ch["filters"])
    ch["filters"] = {}
    _save_state()
    await update.message.reply_text(f"🗑 Removed all {n} filter(s).")


async def filter_trigger(update, context):
    msg = update.message
    if not msg or not (msg.text or msg.caption) \
            or not _group_only(update):
        return
    if msg.text and msg.text.startswith("/"):
        return
    flt = _chat(update.effective_chat.id)["filters"]
    if not flt:
        return
    text = (msg.text or msg.caption).lower()
    for keyword, reply in flt.items():
        if keyword in text:
            await msg.reply_html(_html(_clip(reply)))
            return


LOCK_TYPES = {
    "sticker": "Stickers", "photo": "Photos", "video": "Videos",
    "audio": "Audio", "voice": "Voice messages", "document": "Documents",
    "url": "Links / URLs", "forward": "Forwarded messages",
    "contact": "Contacts", "location": "Locations",
    "game": "Games", "gif": "GIFs / animations",
    "video_note": "Video notes", "poll": "Polls",
    "rtl": "RTL text", "bot": "Bots joining",
    "all": "All messages",
}

_LOCK_CHECK = {
    "sticker": lambda m: bool(m.sticker),
    "photo": lambda m: bool(m.photo),
    "video": lambda m: bool(m.video),
    "audio": lambda m: bool(m.audio),
    "voice": lambda m: bool(m.voice),
    "document": lambda m: bool(m.document),
    "url": lambda m: bool(any(
        e.type in ("url", "text_link")
        for e in (m.entities or []) + (m.caption_entities or []))),
    # forward_origin is current PTB; forward_date is pre-20.x: accept either.
    "forward": lambda m: bool(
        getattr(m, "forward_origin", None)
        or getattr(m, "forward_date", None)),
    "contact": lambda m: bool(m.contact),
    "location": lambda m: bool(m.location),
    "game": lambda m: bool(m.game),
    "gif": lambda m: bool(m.animation),
    "video_note": lambda m: bool(m.video_note),
    "poll": lambda m: bool(m.poll),
    "rtl": lambda m: bool(m.text and m.text.startswith("\u202e")),
    "bot": lambda m: bool(m.new_chat_members and any(
        u.is_bot for u in m.new_chat_members)),
    "all": lambda m: True,
}


async def lock_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in LOCK_TYPES:
        await update.message.reply_text(
            "Usage: /lock <type>\nSee /locktypes for all types.")
        return
    kind = context.args[0].lower()
    ch = _chat(update.effective_chat.id)
    ch["locks"][kind] = True
    _save_state()
    await update.message.reply_text(
        f"🔒 Locked {LOCK_TYPES[kind]} — I'll delete those messages.")


async def unlock_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in LOCK_TYPES:
        await update.message.reply_text(
            "Usage: /unlock <type>\nSee /locktypes for all types.")
        return
    kind = context.args[0].lower()
    ch = _chat(update.effective_chat.id)
    if ch["locks"].pop(kind, None) is None:
        await update.message.reply_text(
            f"{LOCK_TYPES[kind]} wasn't locked.")
        return
    _save_state()
    await update.message.reply_text(f"🔓 Unlocked {LOCK_TYPES[kind]}.")


async def locks_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    locks = _chat(update.effective_chat.id)["locks"]
    lines = ["🔒 <b>Locks</b>\n"]
    for kind, label in LOCK_TYPES.items():
        state = "🔒" if locks.get(kind) else "🔓"
        lines.append(f"{state} {label}")
    await update.message.reply_html("\n".join(lines))


async def locktypes_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    lines = ["🔒 <b>Lock types</b> — /lock &lt;type&gt;\n"]
    for kind, label in LOCK_TYPES.items():
        lines.append(f"<code>{kind}</code> — {label}")
    await update.message.reply_html("\n".join(lines))


async def lock_check(update, context):
    msg = update.effective_message
    if not msg or not update.effective_user or not _group_only(update):
        return False
    ch = _chat(update.effective_chat.id)
    locks = ch["locks"]
    if not locks:
        return False
    if await _is_admin(update, context):
        return False
    if str(update.effective_user.id) in ch["approved"]:
        return False
    for kind in locks:
        check = _LOCK_CHECK.get(kind)
        if check and check(msg):
            member = await _bot_member(context, update.effective_chat.id)
            if _bot_can(member, "can_delete_messages"):
                try:
                    await msg.delete()
                except (BadRequest, Forbidden):
                    pass
            return True
    return False


_CAPTCHA_PENDING = {}
for _k, _exp in (_STATE.get("captcha_pending") or {}).items():
    try:
        _c, _u = str(_k).split(":")
        if isinstance(_exp, (int, float)):  # legacy format
            _CAPTCHA_PENDING[(int(_c), int(_u))] = {
                "exp": float(_exp), "token": "", "answer": None,
                "tries": 0}
        elif isinstance(_exp, dict) and isinstance(
                _exp.get("exp"), (int, float)):
            _CAPTCHA_PENDING[(int(_c), int(_u))] = {
                "exp": float(_exp["exp"]),
                "token": str(_exp.get("token") or ""),
                "answer": _exp.get("answer")
                if type(_exp.get("answer")) is int else None,
                "tries": _exp.get("tries")
                if type(_exp.get("tries")) is int else 0}
    except (ValueError, TypeError):
        pass

_WELCOME_DEFAULT = (
    "👋 Hey {first}, welcome to {chatname}!\n"
    "Please read the rules with /rules and enjoy your stay. 🌹")


def _fill_placeholders(text, user, chat):
    values = {
        "first": _html(user.first_name or "friend"),
        "last": _html(user.last_name or ""),
        "fullname": _html(user.full_name or "friend"),
        "username": _html(("@" + user.username) if user.username
                          else user.full_name or "friend"),
        "id": f"<code>{user.id}</code>",
        "chatname": _html(chat.title or "this group"),
        "mention": _mention(user),
    }
    # Single pass: a name containing "{mention}" stays literal.
    filled = re.sub(
        r"\{(first|last|fullname|username|id|chatname|mention)\}",
        lambda m: values[m.group(1)], _html(text))
    if len(filled) > 4000:
        # Placeholder expansion can pass 4096: cut without leaving a partial tag/entity.
        filled = filled[:4000]
        if filled.rfind("<") > filled.rfind(">"):
            filled = filled[:filled.rfind("<")]
        if filled.rfind("&") > filled.rfind(";"):
            filled = filled[:filled.rfind("&")]
        filled = filled.rstrip() + "…"
    return filled


async def setwelcome_cmd(update, context):
    if not await _require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setwelcome <text>\n"
            "Placeholders: {first} {last} {fullname} {username} {id} "
            "{chatname} {mention}\nOr reply to a message with /setwelcome.")
        return
    ch = _chat(update.effective_chat.id)
    ch["welcome"]["text"] = text[:3000]
    ch["welcome"]["enabled"] = True
    _save_state()
    await update.message.reply_text("👋 Welcome message set and enabled.")


async def setgoodbye_cmd(update, context):
    if not await _require_admin(update, context):
        return
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or "").strip()
    if not text:
        await update.message.reply_text(
            "Usage: /setgoodbye <text>\n"
            "Placeholders: {first} {last} {fullname} {username} {id} "
            "{chatname} {mention}\nOr reply to a message with /setgoodbye.")
        return
    ch = _chat(update.effective_chat.id)
    ch["goodbye"]["text"] = text[:3000]
    ch["goodbye"]["enabled"] = True
    _save_state()
    await update.message.reply_text("👋 Goodbye message set and enabled.")


async def welcome_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    text = ch["welcome"]["text"] or _WELCOME_DEFAULT
    await update.message.reply_html(
        _fill_placeholders(text, update.effective_user,
                           update.effective_chat))


async def goodbye_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    text = ch["goodbye"]["text"] or "👋 Goodbye {first}, hope to see you again!"
    await update.message.reply_html(
        _fill_placeholders(text, update.effective_user,
                           update.effective_chat))


async def resetwelcome_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["welcome"] = {"enabled": True, "text": ""}
    _save_state()
    await update.message.reply_text("👋 Welcome reset to the default.")


async def resetgoodbye_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    ch["goodbye"] = {"enabled": True, "text": ""}
    _save_state()
    await update.message.reply_text("👋 Goodbye reset to the default.")


async def new_member_handler(update, context):
    msg = update.message
    if not msg or not msg.new_chat_members:
        return
    ch = _chat(update.effective_chat.id)
    fed = _fed(ch["fed_id"]) if ch["fed_id"] else None
    for user in msg.new_chat_members:
        if user.id == context.bot.id:
            await msg.reply_text(
                "🌹 Thanks for adding me! Make me an admin (Delete "
                "messages + Ban users + Pin messages) and I'll manage "
                "this group. Admins: see /msettings for the setup.")
            continue
        if fed and str(user.id) in fed["bans"]:
            try:
                await context.bot.ban_chat_member(
                    update.effective_chat.id, user.id)
                await msg.reply_html(
                    f"🌹 {_mention(user)} is fed-banned from "
                    f"\"{_html(fed['name'])}\" and was removed.")
            except (BadRequest, Forbidden):
                pass
            continue
        if user.is_bot and ch["locks"].get("bot"):
            try:
                await context.bot.ban_chat_member(
                    update.effective_chat.id, user.id)
                await context.bot.unban_chat_member(
                    update.effective_chat.id, user.id)
            except (BadRequest, Forbidden):
                pass
            continue
        if ch["captcha"]["enabled"] and user.id != OWNER_ID \
                and str(user.id) not in ch["approved"] \
                and user.id not in await _admin_ids(
                    context, update.effective_chat.id):
            member = await _bot_member(context, update.effective_chat.id)
            restricted = False
            if _bot_can(member, "can_restrict_members"):
                from telegram import ChatPermissions
                try:
                    await context.bot.restrict_chat_member(
                        update.effective_chat.id, user.id,
                        ChatPermissions(can_send_messages=False))
                    restricted = True
                except (BadRequest, Forbidden):
                    restricted = False
            if restricted:
                a, b = 2 + secrets.randbelow(8), 2 + secrets.randbelow(8)
                answer = a + b
                options = {answer}
                while len(options) < 4:
                    options.add(answer + random.choice(
                        (-3, -2, -1, 1, 2, 3, 10)))
                options = sorted(options)
                random.shuffle(options)
                token = secrets.token_urlsafe(8)
                kb = InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        str(opt),
                        callback_data=(
                            f"mg:captcha:{user.id}:{token}:{opt}"))
                    for opt in options]])
                await msg.reply_html(
                    f"👋 Welcome {_mention(user)}! Prove you're human: "
                    f"what is <b>{a} + {b}</b>? Tap the right answer "
                    f"within {_fmt_duration(ch['captcha']['kick_time'])} "
                    "or you'll be removed.",
                    reply_markup=kb)
                _now = time.time()
                if len(_CAPTCHA_PENDING) > 500:
                    for _k in [k for k, e in _CAPTCHA_PENDING.items()
                               if e["exp"] < _now]:
                        _CAPTCHA_PENDING.pop(_k, None)
                _CAPTCHA_PENDING[(update.effective_chat.id, user.id)] = {
                    "exp": _now + ch["captcha"]["kick_time"],
                    "token": token, "answer": answer, "tries": 0}
                _save_state()
                context.application.create_task(_captcha_kick_timer(
                    context, update.effective_chat.id, user.id,
                    ch["captcha"]["kick_time"], token))
                continue
            await _log(context, update.effective_chat.id,
                       "#captcha could not restrict a new member — "
                       "bot needs the 'Ban users' right")
        if ch["welcome"]["enabled"]:
            text = ch["welcome"]["text"] or _WELCOME_DEFAULT
            await msg.reply_html(
                _fill_placeholders(text, user, update.effective_chat))


async def _captcha_kick_timer(context, chat_id, user_id, seconds,
                              token=""):
    await asyncio.sleep(max(0, seconds))
    entry = _CAPTCHA_PENDING.get((chat_id, user_id))
    if entry is None or (token and entry.get("token") != token):
        return
    if entry["exp"] > time.time() + 5:
        return  # a newer captcha superseded this timer
    _CAPTCHA_PENDING.pop((chat_id, user_id), None)
    _save_state()
    try:
        member = await context.bot.get_chat_member(chat_id, user_id)
        if member.status == ChatMemberStatus.RESTRICTED and not member.can_send_messages:
            await context.bot.ban_chat_member(chat_id, user_id)
            await context.bot.unban_chat_member(chat_id, user_id)
            await _log(context, chat_id,
                       f"#captcha_kick {user_id} did not verify")
            await context.bot.send_message(
                chat_id,
                f"⏰ <a href=\"tg://user?id={user_id}\">A new member</a> "
                f"didn't complete the captcha in time and was removed.",
                parse_mode=ParseMode.HTML)
    except (BadRequest, Forbidden):
        pass


async def captcha_callback(update, context):
    q = update.callback_query
    parts = (q.data or "").split(":")
    if not q.message or len(parts) not in (3, 5) \
            or parts[1] != "captcha" or not parts[2].isdigit():
        if q:
            await q.answer()
        return
    user_id = int(parts[2])
    if q.from_user.id != user_id:
        await q.answer("That's not your button.", show_alert=True)
        return
    chat_id = q.message.chat.id
    entry = _CAPTCHA_PENDING.get((chat_id, user_id))
    if entry is None or entry["exp"] < time.time():
        _CAPTCHA_PENDING.pop((chat_id, user_id), None)
        _save_state()
        await q.answer("This captcha already expired — "
                       "ask an admin if you're muted.",
                       show_alert=True)
        return
    if len(parts) == 5:
        if not entry.get("token") or not secrets.compare_digest(
                parts[3], entry["token"]):
            await q.answer("This captcha already expired — "
                           "ask an admin if you're muted.",
                           show_alert=True)
            return
        choice = int(parts[4]) if parts[4].lstrip("-").isdigit() else None
        if entry.get("answer") is not None and choice != entry["answer"]:
            entry["tries"] = entry.get("tries", 0) + 1
            _save_state()
            if entry["tries"] >= 2:
                _CAPTCHA_PENDING.pop((chat_id, user_id), None)
                _save_state()
                try:
                    await context.bot.ban_chat_member(chat_id, user_id)
                    await context.bot.unban_chat_member(chat_id, user_id)
                    await q.edit_message_text(
                        "🚫 Wrong captcha answers — removed. "
                        "Rejoin and try again.")
                except (BadRequest, Forbidden):
                    pass
                await q.answer("Wrong answer.", show_alert=True)
                return
            await q.answer("Wrong answer — one more try.",
                           show_alert=True)
            return
    elif entry.get("token"):
        await q.answer("This captcha already expired — "
                       "ask an admin if you're muted.",
                       show_alert=True)
        return
    from telegram import ChatPermissions
    try:
        await context.bot.restrict_chat_member(
            chat_id, user_id,
            ChatPermissions(can_send_messages=True,
                            can_send_audios=True, can_send_documents=True,
                            can_send_photos=True, can_send_videos=True,
                            can_send_video_notes=True,
                            can_send_voice_notes=True,
                            can_send_other_messages=True,
                            can_add_web_page_previews=True))
    except (BadRequest, Forbidden):
        await q.answer("Couldn't unmute you — tap again or ask an admin.",
                       show_alert=True)
        return
    _CAPTCHA_PENDING.pop((chat_id, user_id), None)
    _save_state()
    await q.answer("Verified! Welcome to the group. 🌹")
    try:
        await q.edit_message_text(
            f"✅ {_mention(q.from_user)} verified — welcome to the group! 🌹",
            parse_mode=ParseMode.HTML)
    except (BadRequest, Forbidden):
        pass


async def left_member_handler(update, context):
    msg = update.message
    if not msg or not msg.left_chat_member:
        return
    user = msg.left_chat_member
    if user.id == context.bot.id:
        return
    ch = _chat(update.effective_chat.id)
    if not ch["goodbye"]["enabled"]:
        return
    text = ch["goodbye"]["text"] or "👋 Goodbye {first}, hope to see you again!"
    await msg.reply_html(
        _fill_placeholders(text, user, update.effective_chat))


async def setcaptcha_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        ch = _chat(update.effective_chat.id)
        await update.message.reply_text(
            f"Captcha is currently {'ON' if ch['captcha']['enabled'] else 'OFF'}.\n\n"
            "Usage: /setcaptcha <on|off> [kick time]\n"
            "Example: /setcaptcha on 5m — new members must tap the "
            "button within 5m or they're removed.")
        return
    ch = _chat(update.effective_chat.id)
    ch["captcha"]["enabled"] = context.args[0].lower() == "on"
    if len(context.args) > 1:
        secs = _parse_duration(context.args[1])
        if secs:
            ch["captcha"]["kick_time"] = secs
    _save_state()
    await update.message.reply_text(
        f"Captcha {'enabled' if ch['captcha']['enabled'] else 'disabled'}"
        f" (kick after {_fmt_duration(ch['captcha']['kick_time'])}).")


_FLOOD = {}


async def setflood_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or not context.args[0].isdigit():
        ch = _chat(update.effective_chat.id)
        await update.message.reply_text(
            f"Antiflood is currently {'ON' if ch['flood']['limit'] else 'OFF'}"
            f" (limit {ch['flood']['limit']} msgs/10s, action: {ch['flood']['mode']}).\n\n"
            "Usage: /setflood <number> (0 = off)\nExample: /setflood 5")
        return
    ch = _chat(update.effective_chat.id)
    ch["flood"]["limit"] = max(0, min(50, int(context.args[0][:6])))
    _save_state()
    if ch["flood"]["limit"]:
        await update.message.reply_text(
            f"Antiflood on: more than {ch['flood']['limit']} messages in "
            f"10 seconds → {ch['flood']['mode']}.")
    else:
        await update.message.reply_text("Antiflood off.")


async def setfloodmode_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("ban", "kick", "mute", "delete"):
        await update.message.reply_text(
            "Usage: /setfloodmode <ban|kick|mute|delete>\n"
            "What happens when someone floods.")
        return
    ch = _chat(update.effective_chat.id)
    ch["flood"]["mode"] = context.args[0].lower()
    _save_state()
    await update.message.reply_text(
        f"Flood action set to {ch['flood']['mode']}.")


async def flood_check(update, context):
    msg = update.effective_message
    if not msg or not update.effective_user \
            or not _group_only(update) \
            or msg.new_chat_members or msg.left_chat_member:
        return False
    ch = _chat(update.effective_chat.id)
    limit = ch["flood"]["limit"]
    if not limit:
        return False
    if await _is_admin(update, context):
        return False
    if str(update.effective_user.id) in ch["approved"]:
        return False
    key = (update.effective_chat.id, update.effective_user.id)
    now = time.time()
    text = (msg.text or msg.caption or "").strip().lower()
    digest = hashlib.sha1(text.encode("utf-8", "ignore")).hexdigest() \
        if len(text) >= 8 else ""
    stamps = [(t, h) for t, h in _FLOOD.get(key, [])
              if now - t < 10]
    stamps.append((now, digest))
    _FLOOD[key] = stamps
    if len(_FLOOD) > 1000:
        for k in [k for k, ts in _FLOOD.items()
                  if not ts or now - ts[-1][0] >= 10]:
            _FLOOD.pop(k, None)
    dupes = sum(1 for _t, h in stamps if digest and h == digest)
    if len(stamps) <= limit and dupes < 3:
        return False
    _FLOOD.pop(key, None)
    mode = ch["flood"]["mode"]
    member = await _bot_member(context, update.effective_chat.id)
    user = update.effective_user
    if mode == "delete":
        if _bot_can(member, "can_delete_messages"):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                pass
        return True
    if not _bot_can(member, "can_restrict_members"):
        return False
    try:
        if mode == "kick":
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            await context.bot.unban_chat_member(update.effective_chat.id, user.id)
            action = "kicked"
        elif mode == "mute":
            from telegram import ChatPermissions
            await context.bot.restrict_chat_member(
                update.effective_chat.id, user.id,
                ChatPermissions(can_send_messages=False))
            action = "muted"
        else:
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            action = "banned"
    except (BadRequest, Forbidden):
        return False
    await _log(context, update.effective_chat.id,
               f"#flood {_html(user.full_name)} {action}")
    try:
        await msg.reply_html(
            f"🌊 {_mention(user)} was {action} for flooding "
            f"(more than {limit} messages in 10s).")
    except (BadRequest, Forbidden):
        pass
    return True


async def addblacklist_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /addblacklist <word or phrase>\n"
            "Example: /addblacklist free money")
        return
    word = " ".join(context.args).strip().lower()[:100]
    ch = _chat(update.effective_chat.id)
    if word in ch["blacklist"]["words"]:
        await update.message.reply_text(f"\"{word}\" is already blacklisted.")
        return
    if len(ch["blacklist"]["words"]) >= 500:
        await update.message.reply_text(
            "Blacklist limit reached (500 words).")
        return
    ch["blacklist"]["words"].append(word)
    _save_state()
    action = {"delete": "deleted", "warn": "warned",
              "mute": "muted", "kick": "kicked",
              "ban": "banned"}[ch["blacklist"]["mode"]]
    await update.message.reply_text(
        f"🚫 Blacklisted \"{word}\" — messages containing it will "
        f"get the sender {action}.")


async def rmblacklist_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args:
        await update.message.reply_text("Usage: /rmblacklist <word>")
        return
    word = " ".join(context.args).strip().lower()
    ch = _chat(update.effective_chat.id)
    if word not in ch["blacklist"]["words"]:
        await update.message.reply_text(f"\"{word}\" isn't blacklisted.")
        return
    ch["blacklist"]["words"].remove(word)
    _save_state()
    await update.message.reply_text(f"✅ Removed \"{word}\" from the blacklist.")


async def blacklist_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    words = _chat(update.effective_chat.id)["blacklist"]["words"]
    if not words:
        await update.message.reply_text(
            "Blacklist is empty. Add one with /addblacklist <word>.")
        return
    lines = ["🚫 <b>Blacklisted words</b>\n"]
    for w in sorted(words)[:100]:
        lines.append(f"<code>{_html(w)}</code>")
    if len(words) > 100:
        lines.append(f"…and {len(words) - 100} more")
    await update.message.reply_html("\n".join(lines))


async def unblacklistall_cmd(update, context):
    if not await _require_admin(update, context):
        return
    ch = _chat(update.effective_chat.id)
    n = len(ch["blacklist"]["words"])
    ch["blacklist"]["words"] = []
    _save_state()
    await update.message.reply_text(f"🗑 Cleared all {n} blacklisted word(s).")


async def setblacklistmode_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("delete", "warn", "mute", "kick", "ban"):
        await update.message.reply_text(
            "Usage: /setblacklistmode <delete|warn|mute|kick|ban>\n"
            "What happens when someone uses a blacklisted word.")
        return
    ch = _chat(update.effective_chat.id)
    ch["blacklist"]["mode"] = context.args[0].lower()
    _save_state()
    await update.message.reply_text(
        f"Blacklist action set to {ch['blacklist']['mode']}.")


def _normalize_text(text):
    text = unicodedata.normalize("NFKC", text or "").lower()
    text = re.sub(r"[\u200b-\u200f\ufeff\u00ad]", "", text)
    return re.sub(r"[^\w]+", " ", text, flags=re.UNICODE).strip()


async def blacklist_check(update, context):
    msg = update.effective_message
    if not msg or not (msg.text or msg.caption) \
            or not update.effective_user \
            or not _group_only(update):
        return False
    ch = _chat(update.effective_chat.id)
    words = ch["blacklist"]["words"]
    if not words:
        return False
    if await _is_admin(update, context):
        return False
    if str(update.effective_user.id) in ch["approved"]:
        return False
    text = _normalize_text(msg.text or msg.caption)
    squashed = text.replace(" ", "")
    hit = next((w for w in words
                if w and (_normalize_text(w) in text
                          or (len(_normalize_text(w).replace(" ", "")) >= 4
                              and _normalize_text(w).replace(" ", "")
                              in squashed))), None)
    if not hit:
        return False
    mode = ch["blacklist"]["mode"]
    member = await _bot_member(context, update.effective_chat.id)
    user = update.effective_user
    if mode == "warn":
        entry = ch["warns"].setdefault(str(user.id), {"count": 0, "reasons": []})
        entry["count"] += 1
        entry["reasons"] = (
            entry["reasons"] + [f"Blacklisted word: {hit}"])[-20:]
        if _bot_can(member, "can_delete_messages"):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                pass
        if entry["count"] >= ch["warn_limit"]:
            ch["warns"].pop(str(user.id), None)
            _save_state()
            extra = await _apply_warn_action(update, context, user,
                                             ch["warn_mode"])
            try:
                await context.bot.send_message(
                    update.effective_chat.id,
                    f"⚠️ {_mention(user)} reached {ch['warn_limit']} "
                    f"warnings and was "
                    f"{_warn_action_text(ch['warn_mode'])}.{extra}",
                    parse_mode=ParseMode.HTML)
            except (BadRequest, Forbidden):
                pass
            return True
        _save_state()
        try:
            await context.bot.send_message(
                update.effective_chat.id,
                f"⚠️ {_mention(user)} used a blacklisted word "
                f"({entry['count']}/{ch['warn_limit']}).",
                parse_mode=ParseMode.HTML)
        except (BadRequest, Forbidden):
            pass
        return True
    if mode == "delete":
        if _bot_can(member, "can_delete_messages"):
            try:
                await msg.delete()
            except (BadRequest, Forbidden):
                pass
        return True
    if not _bot_can(member, "can_restrict_members"):
        return False
    try:
        if mode == "kick":
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            await context.bot.unban_chat_member(update.effective_chat.id, user.id)
            action = "kicked"
        elif mode == "mute":
            from telegram import ChatPermissions
            await context.bot.restrict_chat_member(
                update.effective_chat.id, user.id,
                ChatPermissions(can_send_messages=False))
            action = "muted"
        else:
            await context.bot.ban_chat_member(update.effective_chat.id, user.id)
            action = "banned"
    except (BadRequest, Forbidden):
        return False
    try:
        await msg.delete()
    except (BadRequest, Forbidden):
        pass
    try:
        await context.bot.send_message(
            update.effective_chat.id,
            f"🚫 {_mention(user)} was {action} for using a blacklisted word.",
            parse_mode=ParseMode.HTML)
    except (BadRequest, Forbidden):
        pass
    return True


_REPORT_AT = {}


async def report_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    if not update.message.reply_to_message:
        await update.message.reply_text(
            "Reply to a message with /report to alert the admins about it.")
        return
    ch = _chat(update.effective_chat.id)
    if not ch["report"]:
        await update.message.reply_text("Reports are off in this group.")
        return
    if update.effective_user:
        key = (update.effective_chat.id, update.effective_user.id)
        now = time.time()
        if now - _REPORT_AT.get(key, 0) < 60:
            await update.message.reply_text(
                "Report already sent — give the admins a minute 🙂")
            return
        _REPORT_AT[key] = now
        while len(_REPORT_AT) > 1000:
            _REPORT_AT.pop(next(iter(_REPORT_AT)), None)
    target = update.message.reply_to_message.from_user
    if target and (target.id == update.effective_user.id
                   or target.id == context.bot.id):
        await update.message.reply_text(
            "You can't report yourself or me 🙂")
        return
    reason = _reason_text(context, 0) or "No reason given"
    try:
        admins = await context.bot.get_chat_administrators(
            update.effective_chat.id)
    except (BadRequest, Forbidden):
        await update.message.reply_text("I can't read the admin list.")
        return
    tags = " ".join(_mention(m.user) for m in admins
                    if not m.user.is_bot)
    reported = _mention(target) if target else "a channel post"
    await update.message.reply_html(
        f"🚨 <b>Report</b>\n"
        f"Reported: {reported}\n"
        f"By: {_mention(update.effective_user)}\n"
        f"Reason: {_html(reason)}\n\n"
        f"Admins: {tags}")
    if ch["log_channel"]:
        try:
            await update.message.reply_to_message.forward(ch["log_channel"])
        except (BadRequest, Forbidden):
            pass


async def setreport_cmd(update, context):
    if not await _require_admin(update, context):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        ch = _chat(update.effective_chat.id)
        await update.message.reply_text(
            f"Reports are currently {'ON' if ch['report'] else 'OFF'}.\n"
            "Usage: /setreport <on|off>")
        return
    ch = _chat(update.effective_chat.id)
    ch["report"] = context.args[0].lower() == "on"
    _save_state()
    await update.message.reply_text(
        f"Reports {'enabled' if ch['report'] else 'disabled'}.")


async def afk_cmd(update, context):
    user = update.effective_user
    if not user or not update.message or not update.effective_chat:
        return
    reason = " ".join(context.args).strip() or "AFK"
    afk = _STATE.setdefault("afk", {})
    if len(afk) > 1000:
        for uid in sorted(
                afk, key=lambda u: afk[u].get("since", 0)
                if isinstance(afk.get(u), dict) else 0)[:200]:
            afk.pop(uid, None)
    afk[str(user.id)] = {
        "reason": reason[:200], "since": int(time.time()),
        "chat": update.effective_chat.id}
    _save_state()
    await update.message.reply_html(
        f"💤 {_mention(user)} is now AFK: "
        f"{_html(reason[:200])}")


async def afk_check(update, context):
    msg = update.message
    if not msg or not msg.text or not update.effective_user \
            or not _group_only(update):
        return
    afk = _STATE.get("afk", {})
    uid = str(update.effective_user.id)
    if uid in afk:
        afk.pop(uid, None)
        _save_state()
        await msg.reply_html(
            f"👋 Welcome back {_mention(update.effective_user)}!")
        return
    target = None
    if msg.reply_to_message and msg.reply_to_message.from_user:
        target = msg.reply_to_message.from_user
    else:
        for ent in (msg.entities or []):
            if ent.type == "text_mention" and ent.user:
                target = ent.user
                break
    if target and isinstance(afk.get(str(target.id)), dict):
        entry = afk[str(target.id)]
        try:
            since = int(entry.get("since") or 0)
        except (TypeError, ValueError):
            since = int(time.time())
        mins = max(1, (int(time.time()) - since) // 60)
        await msg.reply_html(
            f"💤 {_mention(target)} is AFK ({mins}m): "
            f"{_html(str(entry.get('reason') or 'AFK')[:200])}")


async def approve_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    if len(ch["approved"]) >= 500 \
            and str(target.id) not in ch["approved"]:
        await update.message.reply_text(
            "Approved limit reached (500).")
        return
    if str(target.id) in ch["approved"]:
        await update.message.reply_html(
            f"{_mention(target)} is already approved.")
        return
    ch["approved"].append(str(target.id))
    _save_state()
    await update.message.reply_html(
        f"✅ Approved {_mention(target)} — locks, flood and blacklist "
        f"no longer apply to them.")


async def unapprove_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    ch = _chat(update.effective_chat.id)
    if str(target.id) not in ch["approved"]:
        await update.message.reply_html(
            f"{_mention(target)} isn't approved.")
        return
    ch["approved"].remove(str(target.id))
    _save_state()
    await update.message.reply_html(
        f"❌ Unapproved {_mention(target)}.")


async def approved_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    approved = _chat(update.effective_chat.id)["approved"]
    if not approved:
        await update.message.reply_text("No approved users in this group.")
        return
    lines = ["✅ <b>Approved users</b>\n"]
    for uid in approved[:50]:
        try:
            member = await context.bot.get_chat_member(
                update.effective_chat.id, int(uid))
            lines.append(f"{_mention(member.user)} — <code>{uid}</code>")
        except (BadRequest, Forbidden):
            lines.append(f"<code>{uid}</code>")
    if len(approved) > 50:
        lines.append(f"…and {len(approved) - 50} more")
    await update.message.reply_html("\n".join(lines))


def _fed(fid):
    fed = _STATE.setdefault("feds", {}).get(str(fid))
    if not isinstance(fed, dict):
        return None
    if not isinstance(fed.get("name"), str):
        fed["name"] = "Federation"
    chats = fed.get("chats")
    fed["chats"] = (list(dict.fromkeys(
        str(c) for c in chats
        if str(c).lstrip("-").isdigit()))[:500]
        if isinstance(chats, list) else [])
    bans = fed.get("bans")
    fed["bans"] = ({str(k): str(v)[:500]
                    for k, v in list(bans.items())[:5000]
                    if str(k).lstrip("-").isdigit()}
                   if isinstance(bans, dict) else {})
    if type(fed.get("owner")) is not int:
        fed["owner"] = None
    return fed


async def newfed_cmd(update, context):
    # Admin-only: creating a fed joins this group; no member hijack.
    if not await _require_admin(update, context, "can_change_info"):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /newfed <name>\nCreates a federation owned by you.")
        return
    if _chat(update.effective_chat.id)["fed_id"]:
        await update.message.reply_text(
            "This group is already in a federation — "
            "/leavefed first.")
        return
    feds = _STATE.setdefault("feds", {})
    fid = f"fed{secrets.token_hex(4)}"
    while fid in feds:
        fid = f"fed{secrets.token_hex(4)}"
    _STATE.setdefault("feds", {})[fid] = {
        "name": " ".join(context.args)[:100],
        "owner": update.effective_user.id,
        "chats": [str(update.effective_chat.id)],
        "bans": {}}
    ch = _chat(update.effective_chat.id)
    ch["fed_id"] = fid
    _save_state()
    await update.message.reply_html(
        f"🌹 Federation \"{_html(' '.join(context.args)[:100])}\" created.\n"
        f"ID: <code>{fid}</code>\nThis group joined it. Other groups "
        f"join with <code>/joinfed {fid}</code>.")


async def delfed_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    fed = _fed(fid)
    if fed["owner"] != update.effective_user.id \
            and update.effective_user.id != OWNER_ID:
        await update.message.reply_text(
            "Only the federation owner can delete it.")
        return
    for cid in fed["chats"]:
        c = _STATE.get("chats", {}).get(str(cid))
        if c:
            c["fed_id"] = None
    _STATE["feds"].pop(str(fid), None)
    _save_state()
    await update.message.reply_text(
        f"🌹 Federation \"{fed['name']}\" deleted.")


async def joinfed_cmd(update, context):
    if not await _require_admin(update, context, "can_change_info"):
        return
    if not context.args:
        await update.message.reply_text("Usage: /joinfed <fed id>")
        return
    fid = context.args[0]
    fed = _fed(fid)
    if not fed:
        await update.message.reply_text(f"No federation with ID {fid}.")
        return
    ch = _chat(update.effective_chat.id)
    if ch["fed_id"]:
        await update.message.reply_text(
            "This group is already in a federation — /leavefed first.")
        return
    fed["chats"].append(str(update.effective_chat.id))
    ch["fed_id"] = fid
    _save_state()
    member = await _bot_member(context, update.effective_chat.id)
    applied = 0
    if _bot_can(member, "can_restrict_members"):
        for uid in list(fed["bans"]):
            try:
                await context.bot.ban_chat_member(
                    update.effective_chat.id, int(uid))
                applied += 1
            except (BadRequest, Forbidden):
                pass
    await update.message.reply_text(
        f"🌹 This group joined federation \"{fed['name']}\"."
        + (f" Applied {applied} existing fed ban(s)." if applied else ""))


async def leavefed_cmd(update, context):
    if not await _require_admin(update, context, "can_change_info"):
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    fed = _fed(fid)
    if str(update.effective_chat.id) in fed["chats"]:
        fed["chats"].remove(str(update.effective_chat.id))
    ch["fed_id"] = None
    _save_state()
    await update.message.reply_text(
        f"🌹 This group left federation \"{fed['name']}\".")


async def fban_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text(
            "This group isn't in a federation. Create one with /newfed "
            "or join one with /joinfed.")
        return
    if _fed(fid)["owner"] not in (update.effective_user.id, OWNER_ID) \
            and update.effective_user.id != OWNER_ID:
        await update.message.reply_text(
            "Only the federation owner can fed-ban/unban.")
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    if target.id in (context.bot.id, OWNER_ID) or await _is_admin(update, context, target.id):
        await update.message.reply_text("I can't fban the bot or an admin.")
        return
    fed = _fed(fid)
    reason = _target_reason(update, context) or "No reason given"
    await _log(context, update.effective_chat.id,
               f"#fban {_html(target.full_name)} by "
               f"{_html(update.effective_user.full_name)}: "
               f"{_html(reason)}")
    fed["bans"][str(target.id)] = reason
    _save_state()
    done, failed = 0, 0
    for cid in fed["chats"]:
        try:
            await context.bot.ban_chat_member(int(cid), target.id)
            done += 1
        except (BadRequest, Forbidden):
            failed += 1
    await update.message.reply_html(
        f"🌹 Fed-banned {_mention(target)} from \"{_html(fed['name'])}\" "
        f"({done} group(s), {failed} failed — I need admin rights there).\n"
        f"Reason: {_html(reason)}")


async def unfban_cmd(update, context):
    if not await _require_admin(update, context, "can_restrict_members"):
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    if _fed(fid)["owner"] not in (update.effective_user.id, OWNER_ID) \
            and update.effective_user.id != OWNER_ID:
        await update.message.reply_text(
            "Only the federation owner can fed-ban/unban.")
        return
    target, err = await _get_target(update, context)
    if err:
        await update.message.reply_text(f"❌ {err}")
        return
    fed = _fed(fid)
    if str(target.id) not in fed["bans"]:
        await update.message.reply_html(
            f"{_mention(target)} isn't fed-banned.")
        return
    fed["bans"].pop(str(target.id), None)
    _save_state()
    done = 0
    for cid in fed["chats"]:
        try:
            await context.bot.unban_chat_member(int(cid), target.id,
                                                only_if_banned=True)
            done += 1
        except (BadRequest, Forbidden):
            pass
    await update.message.reply_html(
        f"🌹 Fed-unbanned {_mention(target)} in {done} group(s).")


async def fedinfo_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    ch = _chat(update.effective_chat.id)
    fid = ch["fed_id"]
    if not fid or not _fed(fid):
        await update.message.reply_text("This group isn't in a federation.")
        return
    fed = _fed(fid)
    await update.message.reply_html(
        f"🌹 <b>Federation: {_html(fed['name'])}</b>\n"
        f"ID: <code>{fid}</code>\n"
        f"Groups: {len(fed['chats'])}\n"
        f"Fed bans: {len(fed['bans'])}")


async def fedlist_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text("This only works in a group.")
        return
    feds = _STATE.get("feds", {})
    if not feds:
        await update.message.reply_text("No federations exist yet.")
        return
    lines = ["🌹 <b>Federations</b>\n"]
    for fid in list(feds)[:50]:
        fed = _fed(fid)
        if fed is None:
            continue
        # IDs are join keys: never list them publicly.
        lines.append(f"{_html(fed['name'])}\n"
                     f"Groups: {len(fed['chats'])} · Bans: {len(fed['bans'])}\n")
    if len(feds) > 50:
        lines.append(f"…and {len(feds) - 50} more")
    await update.message.reply_html("\n".join(lines))


async def export_cmd(update, context):
    if not await _require_admin(update, context, "can_change_info"):
        return
    import io
    ch = _chat(update.effective_chat.id)
    data = json.dumps(ch, ensure_ascii=False).encode("utf-8")
    try:
        await update.message.reply_document(
            document=io.BytesIO(data),
            filename=f"management_{update.effective_chat.id}.json",
            caption="🌹 Group management settings — import them in "
                    "another group with /import (reply to this file).")
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(f"❌ Couldn't export: {e}")


async def import_cmd(update, context):
    if not await _require_admin(update, context, "can_change_info"):
        return
    msg = update.message
    doc = msg.reply_to_message.document if msg.reply_to_message else None
    if not doc or not (doc.file_name or "").endswith(".json"):
        await update.message.reply_text(
            "Reply to a management JSON file (from /export) with /import.")
        return
    if (doc.file_size or 0) > 1024 * 1024:
        await update.message.reply_text(
            "❌ That file is too big to be a settings export (max 1 MB).")
        return
    try:
        tg_file = await doc.get_file()
        raw = bytes(await tg_file.download_as_bytearray())
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        await update.message.reply_text(f"❌ Couldn't read that file: {e}")
        return
    if not isinstance(data, dict):
        await update.message.reply_text("❌ That file isn't a settings export.")
        return
    ch = _chat(update.effective_chat.id)
    defaults = _chat_defaults()
    for k, v in data.items():
        # Import only known keys/types: junk must not poison state.
        if k in defaults and (defaults[k] is None
                              or isinstance(v, type(defaults[k]))):
            ch[k] = v
    ch["approved"] = [str(u) for u in ch["approved"]]
    ch["fed_id"] = None
    ch["log_channel"] = None
    _chat(update.effective_chat.id)
    _save_state()
    await _log(context, update.effective_chat.id,
               f"#import settings by "
               f"{_html(update.effective_user.full_name)}")
    await update.message.reply_text("🌹 Settings imported.")


async def msettings_cmd(update, context):
    if not _group_only(update):
        await update.message.reply_text(
            "🌹 Group management works in groups. Add me to a group as "
            "admin and use /msettings there.\n\n"
            "Core commands: /ban /kick /mute /warn /purge /pin /rules "
            "/save /filter /lock /setwelcome /setflood /addblacklist "
            "/report /afk /approve /newfed /export")
        return
    ch = _chat(update.effective_chat.id)
    locks_on = [LOCK_TYPES[k] for k in ch["locks"]
                if k in LOCK_TYPES]
    lines = [
        f"🌹 <b>Management settings — {_html(update.effective_chat.title or 'this group')}</b>\n",
        f"Chat ID: <code>{update.effective_chat.id}</code>",
        f"Rules: {'set' if ch['rules'] else 'not set'}",
        f"Welcome: {'on' if ch['welcome']['enabled'] else 'off'}",
        f"Goodbye: {'on' if ch['goodbye']['enabled'] else 'off'}",
        f"Captcha: {'on' if ch['captcha']['enabled'] else 'off'} "
        f"(kick after {_fmt_duration(ch['captcha']['kick_time'])})",
        f"Antiflood: {'on' if ch['flood']['limit'] else 'off'}"
        + (f" ({ch['flood']['limit']}/10s → {ch['flood']['mode']})" if ch['flood']['limit'] else ""),
        f"Warns: {ch['warn_limit']} → {_warn_action_text(ch['warn_mode'])}",
        f"Blacklist: {len(ch['blacklist']['words'])} word(s) → {ch['blacklist']['mode']}",
        f"Locks: {', '.join(locks_on) if locks_on else 'none'}",
        f"Notes: {len(ch['notes'])} · Filters: {len(ch['filters'])}",
        f"Approved: {len(ch['approved'])} user(s)",
        f"Reports: {'on' if ch['report'] else 'off'}",
        f"Federation: {_html(_fed(ch['fed_id'])['name']) if ch['fed_id'] and _fed(ch['fed_id']) else 'none'}",
        f"Log channel: {'set' if ch['log_channel'] else 'not set'}",
        "\nChange things with /setwelcome /setflood /setwarnlimit "
        "/setcaptcha /lock /addblacklist /setrules /setlog …",
    ]
    await update.message.reply_html("\n".join(lines))


async def setlog_cmd(update, context):
    if not await _require_admin(update, context, "can_change_info"):
        return
    if not context.args:
        await update.message.reply_text(
            "Usage: /setlog <channel id or @channel>\n"
            "The bot must be an admin in that channel. "
            "Use /unsetlog to stop logging.")
        return
    raw = context.args[0]
    try:
        chat_id = int(raw)
    except ValueError:
        chat_id = raw
    try:
        sent = await context.bot.send_message(
            chat_id, "🌹 Management log channel set — moderation actions "
                     "will be logged here.")
        if sent.chat.type not in ("channel", "supergroup", "group"):
            await update.message.reply_text(
                "❌ Log target must be a channel or group.")
            return
        chat_id = sent.chat.id
    except (BadRequest, Forbidden) as e:
        await update.message.reply_text(
            f"❌ I can't post there: {e}\nMake me an admin in that channel first.")
        return
    ch = _chat(update.effective_chat.id)
    ch["log_channel"] = chat_id
    _save_state()
    await update.message.reply_html(
        f"🌹 Log channel set: <code>{_html(str(chat_id))}</code>")


async def unsetlog_cmd(update, context):
    if not await _require_admin(update, context, "can_change_info"):
        return
    ch = _chat(update.effective_chat.id)
    ch["log_channel"] = None
    _save_state()
    await update.message.reply_text("🌹 Log channel removed.")


async def group_message(update, context):
    msg = update.effective_message
    if not msg or not _group_only(update):
        return
    if not msg.text and not msg.caption:
        if await flood_check(update, context):
            raise ApplicationHandlerStop
        if await lock_check(update, context):
            raise ApplicationHandlerStop
        return
    if msg.text and msg.text.startswith("/"):
        return
    if await flood_check(update, context):
        raise ApplicationHandlerStop
    if await blacklist_check(update, context):
        raise ApplicationHandlerStop
    if await lock_check(update, context):
        raise ApplicationHandlerStop
    await afk_check(update, context)
    await filter_trigger(update, context)
    await hashtag_note(update, context)


def register(app):
    prev_post_init = getattr(app, "post_init", None)

    async def _post_init(application):
        if prev_post_init is not None:
            await prev_post_init(application)
        now = time.time()
        for (chat_id, user_id), entry in list(
                _CAPTCHA_PENDING.items()):
            remain = entry["exp"] - now
            application.create_task(_captcha_kick_timer(
                application, chat_id, user_id, max(0, remain),
                entry.get("token", "")))

    app.post_init = _post_init
    cmds = [
        ("ban", ban_cmd), ("unban", unban_cmd), ("kick", kick_cmd),
        ("mute", mute_cmd), ("unmute", unmute_cmd),
        ("tmute", tmute_cmd), ("tban", tban_cmd), ("kickme", kickme_cmd),
        ("promote", promote_cmd), ("demote", demote_cmd),
        ("admins", admins_cmd),
        ("warn", warn_cmd), ("unwarn", unwarn_cmd), ("warns", warns_cmd),
        ("rmwarn", rmwarn_cmd), ("setwarnlimit", setwarnlimit_cmd),
        ("setwarnmode", setwarnmode_cmd),
        ("purge", purge_cmd), ("del", del_cmd),
        ("pin", pin_cmd), ("unpin", unpin_cmd), ("unpinall", unpinall_cmd),
        ("rules", rules_cmd), ("setrules", setrules_cmd),
        ("clearrules", clearrules_cmd),
        ("save", save_cmd), ("get", get_cmd), ("clear", clear_cmd),
        ("notes", notes_cmd), ("clearall", clearall_cmd),
        ("filter", filter_cmd), ("stop", stop_cmd),
        ("filters", filters_cmd), ("stopall", stopall_cmd),
        ("lock", lock_cmd), ("unlock", unlock_cmd),
        ("locks", locks_cmd), ("locktypes", locktypes_cmd),
        ("setwelcome", setwelcome_cmd), ("setgoodbye", setgoodbye_cmd),
        ("welcome", welcome_cmd), ("goodbye", goodbye_cmd),
        ("resetwelcome", resetwelcome_cmd),
        ("resetgoodbye", resetgoodbye_cmd),
        ("setcaptcha", setcaptcha_cmd),
        ("setflood", setflood_cmd), ("setfloodmode", setfloodmode_cmd),
        ("addblacklist", addblacklist_cmd),
        ("rmblacklist", rmblacklist_cmd), ("blacklist", blacklist_cmd),
        ("unblacklistall", unblacklistall_cmd),
        ("setblacklistmode", setblacklistmode_cmd),
        ("report", report_cmd), ("setreport", setreport_cmd),
        ("afk", afk_cmd),
        ("approve", approve_cmd), ("unapprove", unapprove_cmd),
        ("approved", approved_cmd),
        ("newfed", newfed_cmd), ("delfed", delfed_cmd),
        ("joinfed", joinfed_cmd), ("leavefed", leavefed_cmd),
        ("fban", fban_cmd), ("unfban", unfban_cmd),
        ("fedinfo", fedinfo_cmd), ("fedlist", fedlist_cmd),
        ("export", export_cmd), ("import", import_cmd),
        ("msettings", msettings_cmd),
        ("setlog", setlog_cmd), ("unsetlog", unsetlog_cmd),
    ]
    for name, fn in cmds:
        app.add_handler(CommandHandler(name, fn))
    app.add_handler(CallbackQueryHandler(captcha_callback, pattern="^mg:"))
    app.add_handler(MessageHandler(
        filters.StatusUpdate.NEW_CHAT_MEMBERS, new_member_handler))
    app.add_handler(MessageHandler(
        filters.StatusUpdate.LEFT_CHAT_MEMBER, left_member_handler))
    # Group -1: moderation runs first (flood/lock/blacklist can stop
    # the update), then group 0 still sees the message - in group 0
    # this handler shadowed the plain-link auto-downloader in groups.
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & ~filters.COMMAND, group_message),
        group=-1)
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & filters.UpdateType.EDITED_MESSAGE
        & ~filters.COMMAND, group_message), group=-1)
