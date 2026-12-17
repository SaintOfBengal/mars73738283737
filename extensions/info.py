import asyncio
from contextlib import asynccontextmanager, suppress
import base64
import html
import io
import ipaddress
import re
import time
import struct
from urllib.parse import urlparse

from telegram import Update
from telegram.error import BadRequest, Forbidden
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import (clean_error, get_info, real_name,
                               render_card)
try:
    from extensions import privacy as _privacy
except ImportError:
    import privacy as _privacy

TME_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?t\.me/([^/\s?]+)(?:/.*)?$", re.IGNORECASE)
USER_RE = re.compile(r"^@?([A-Za-z][A-Za-z0-9_]{3,30}[A-Za-z0-9])$")
OWNER_ID = 5371579102
_RATE = {}
_RATE_LIMIT = 6  # lookups per minute per user (MTProto is costly)
ID_RE = re.compile(r"^-?\d{5,20}$")


def _parse_target(arg: str):
    arg = arg.strip()
    m = TME_RE.match(arg)
    if m:
        name = m.group(1)
        if name == "s":
            # t.me/s/<channel> preview link: channel is next.
            rest = arg.split("t.me/s/", 1)[-1].split("/")[0]
            rest = rest.split("?")[0]
            if USER_RE.match(rest):
                return "username", rest
            return "bad", None
        if name == "c":
            rest = arg.split("t.me/c/", 1)[-1].split("/")[0]
            rest = rest.split("?")[0]
            if rest.isdigit():
                return "id", int("-100" + rest)
            return "private_link", None
        if name.startswith("+") or name == "joinchat":
            return "private_link", None
        if USER_RE.match(name):
            return "username", name
        return "bad", None
    if ID_RE.match(arg):
        return "id", int(arg)
    if arg.startswith(("http://", "https://")):
        return ("video", arg) if _safe_video_url(arg) else ("bad", None)
    m = USER_RE.match(arg)
    if m:
        return "username", m.group(1)
    return "bad", None


def _safe_video_url(url):
    """Block SSRF-ish targets: credentials, localhost, private IPs."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False
    if parsed.scheme not in ("http", "https") or parsed.username \
            or parsed.password or not parsed.hostname:
        return False
    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost",) or host.endswith(
            (".local", ".internal", ".lan", ".home")):
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return True
    return not (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast
                or ip.is_unspecified)


def _rate_limited(user_id):
    if user_id == OWNER_ID:
        return False
    now = time.time()
    stamps = [t for t in _RATE.get(user_id, []) if now - t < 60]
    stamps.append(now)
    _RATE[user_id] = stamps
    if len(_RATE) > 1000:
        for uid in [u for u, ts in _RATE.items()
                    if not ts or now - ts[-1] >= 60]:
            _RATE.pop(uid, None)
    return len(stamps) > _RATE_LIMIT


def _rle_decode(s: bytes) -> bytes:
    r, z = [], False
    for b in s:
        if not b:
            z = True
            continue
        if z:
            r.extend((0,) * b)
            z = False
        else:
            r.append(b)
    return bytes(r)


def _dc_from_file_id(file_id: str):
    try:
        raw = base64.urlsafe_b64decode(
            file_id + "=" * (-len(file_id) % 4))
        decoded = _rle_decode(raw)
        if len(decoded) < 8:
            return None
        _, dc_id = struct.unpack("<ii", decoded[:8])
        return dc_id if 1 <= dc_id <= 5 else None
    except Exception:
        return None


def _yn(value):
    return "Yes" if value is True else ("No" if value is False else "—")


def _esc(text):
    return html.escape(str(text)) if text is not None else ""


def _user_card(name, user_id, username, bio, dc, chat_id, flags=None):
    flags = flags or {}
    lines = ["👤 <b>User Information</b>", "",
             f"Full Name: {_esc(name)}",
             f"User ID: <code>{user_id}</code>"]
    if username:
        lines.append(f"Username: <code>@{_esc(username)}</code>")
        lines.append(
            f"Link: <a href=\"https://t.me/{_esc(username)}\">"
            f"t.me/{_esc(username)}</a>")
    if dc:
        lines.append(f"Data Center: <code>{dc}</code>")
    lines.append(f"Chat ID: <code>{chat_id}</code>")
    if bio:
        lines.append(f"Bio: {_esc(str(bio)[:500])}")
    lines.append("")
    lines.append("<blockquote expandable>📊 More Info")
    lines.append(f"Premium: {_yn(flags.get('premium'))}")
    lines.append(f"Verified: {_yn(flags.get('verified'))}")
    lines.append(f"Bot: {_yn(flags.get('bot'))}")
    lines.append(f"Scam: {_yn(flags.get('scam'))}")
    lines.append(f"Fake: {_yn(flags.get('fake'))}")
    lines.append(f"Language: "
                 f"{_esc(flags.get('lang')) if flags.get('lang') else '—'}")
    lines.append("</blockquote>")
    return "\n".join(lines)


def _user_card_png(name, user_id, username, dc, flags=None):
    flags = flags or {}
    rows = [("User ID", str(user_id))]
    if dc:
        rows.append(("Data Center", str(dc)))
    rows.append(("Premium", _yn(flags.get("premium"))))
    rows.append(("Bot", _yn(flags.get("bot"))))
    if flags.get("verified") is not None:
        rows.append(("Verified", _yn(flags.get("verified"))))
    if flags.get("lang"):
        rows.append(("Language", str(flags["lang"])))
    return render_card(
        str(name), subtitle=f"@{username}" if username
        else "Telegram User", rows=rows, badge="USER INFO",
        accent=(59, 130, 246))



def _public_user_card(name, username):
    # Strict privacy: other users (and the owner) expose only
    # name + Telegram username. No ID/DC/bio/flags/photo.
    if (username or "").casefold() == _privacy.OWNER_USERNAME:
        name, username = _privacy.OWNER_NAME, _privacy.OWNER_USERNAME
    lines = ["👤 <b>User Information</b>", "",
             f"Full Name: {_esc(name)}"]
    if username:
        lines.append(f"Username: <code>@{_esc(username)}</code>")
        lines.append(
            f"Link: <a href=\"https://t.me/{_esc(username)}\">"
            f"t.me/{_esc(username)}</a>")
    lines += ["", "🔒 বাকি info strictly private."]
    return "\n".join(lines)


def _public_user_png(name, username):
    if (username or "").casefold() == _privacy.OWNER_USERNAME:
        name, username = _privacy.OWNER_NAME, _privacy.OWNER_USERNAME
    rows = [("Username", f"@{username}")] if username else []
    return render_card(
        str(name), subtitle=f"@{username}" if username
        else "Telegram User", rows=rows, badge="USER INFO",
        accent=(59, 130, 246))


def _can_full(viewer_id, target_id, chat_type):
    return chat_type == "private" and (
        viewer_id == target_id or _privacy.is_owner(viewer_id))


async def _user_card_png_async(*args):
    try:
        return await asyncio.to_thread(_user_card_png, *args)
    except Exception:
        return None


async def _chat_card_png_async(*args):
    try:
        return await asyncio.to_thread(_chat_card_png, *args)
    except Exception:
        return None


@asynccontextmanager
async def _typing(msg):
    async def loop():
        while True:
            await asyncio.sleep(4.5)
            try:
                await msg.reply_chat_action("typing")
            except Exception:
                return
    try:
        await msg.reply_chat_action("typing")
    except Exception:
        pass
    task = asyncio.create_task(loop())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def _deliver(msg, text, png, photo=None):
    caption = text
    if len(caption) > 1024:
        # Line-boundary cut; an unclosed <blockquote> loses the card.
        caption = caption[:1000].rsplit("\n", 1)[0]
        if ("<blockquote" in caption
                and "</blockquote>" not in caption):
            caption = caption.split("<blockquote")[0].rstrip()
        caption += "…"
    for media in (photo, io.BytesIO(png) if png else None):
        if not media:
            continue
        try:
            await msg.reply_photo(media, caption=caption,
                                  parse_mode="HTML")
            return
        except Exception:
            continue
    await msg.reply_text(text, parse_mode="HTML")


def _chat_card_png(chat, member_count=None):
    is_channel = chat.type == "channel"
    rows = [("Chat ID", str(chat.id)),
            ("Type", "Channel" if is_channel
             else str(chat.type or "group").capitalize())]
    if member_count is not None:
        rows.append(("Members", f"{member_count:,}"))
    return render_card(
        str(getattr(chat, "title", None) or "—"),
        subtitle=(f"@{chat.username}"
                  if getattr(chat, "username", None)
                  else "Telegram Channel" if is_channel
                  else "Telegram Group"),
        rows=rows, badge="CHANNEL" if is_channel else "GROUP",
        accent=(59, 130, 246))


def _chat_card(chat, chat_id, member_count=None):
    is_channel = chat.type == "channel"
    title = getattr(chat, "title", None) or "—"
    head = ("📢 <b>Channel Information</b>" if is_channel
            else "👥 <b>Group Information</b>")
    lines = [head, "",
             f"Title: <b><i>{_esc(title)}</i></b>",
             f"Chat ID: <code>{chat.id}</code>"]
    if getattr(chat, "username", None):
        lines.append(
            f"Username: <code>@{_esc(chat.username)}</code>")
        lines.append(
            f"Link: <a href=\"https://t.me/{_esc(chat.username)}\">"
            f"t.me/{_esc(chat.username)}</a>")
    if member_count is not None:
        lines.append(f"Members: <code>{member_count:,}</code>")
    desc = getattr(chat, "description", None)
    if desc:
        lines.append(f"Description: {_esc(str(desc)[:500])}")
    lines.append("")
    lines.append("<blockquote expandable>📊 More Info")
    lines.append(f"Type: "
                 f"{'Channel' if is_channel else str(chat.type or 'group').capitalize()}")
    if getattr(chat, "slow_mode_delay", None):
        lines.append(f"Slow mode: {chat.slow_mode_delay}s")
    lines.append("</blockquote>")
    return "\n".join(lines)


async def _user_extras(context, user_id, user_obj=None, username=None):
    # MTProto wins; Bot API omits is_premium when false. Never guess Verified/Scam/Fake.
    flags = {}
    if user_obj is not None:
        premium = getattr(user_obj, "is_premium", None)
        flags = {
            "premium": False if premium is None else bool(premium),
            "verified": None,
            "bot": bool(getattr(user_obj, "is_bot", False)),
            "scam": None, "fake": None,
            "lang": getattr(user_obj, "language_code", None),
        }
    dc = None
    try:
        from extensions import mtproto as _mt
        uname = username or getattr(user_obj, "username", None)
        mt = await _mt.fetch_user_flags(user_id, username=uname)
    except Exception:
        mt = None
    if mt:
        flags.update({k: mt.get(k) for k in
                      ("premium", "verified", "bot", "scam", "fake",
                       "lang")})
        dc = mt.get("dc")
    bio = None
    try:
        chat = await context.bot.get_chat(user_id)
        bio = getattr(chat, "bio", None)
    except Exception:
        pass
    if dc is None:
        try:
            photos = await context.bot.get_user_profile_photos(
                user_id, limit=1)
            if photos.photos:
                dc = _dc_from_file_id(photos.photos[0][-1].file_id)
        except Exception:
            pass
    return {"bio": bio, "dc": dc, "flags": flags}


async def _lookup_text(context, kind, value, chat_id,
                       viewer_id=None, chat_type="private"):
    text, png, full = await _lookup_inner(
        context, kind, value, chat_id, viewer_id, chat_type)
    photo = None
    if not full:
        return text, png, None
    try:
        chat = await context.bot.get_chat(
            f"@{value}" if kind == "username" else value)
        photo = getattr(getattr(chat, "photo", None),
                        "big_file_id", None)
        if not photo and chat.type == "private":
            photos = await context.bot.get_user_profile_photos(
                chat.id, limit=1)
            if photos.photos:
                photo = photos.photos[0][-1].file_id
    except Exception:
        photo = None
    return text, png, photo


async def _lookup_inner(context, kind, value, chat_id,
                        viewer_id=None, chat_type="private"):
    # Owner target: never resolve/echo anything beyond name+username.
    if (kind == "username"
            and str(value).casefold() == _privacy.OWNER_USERNAME) or (
            kind == "id" and _privacy.is_owner(value)):
        if not _can_full(viewer_id, _privacy.OWNER_ID, chat_type):
            return (_public_user_card(_privacy.OWNER_NAME,
                                      _privacy.OWNER_USERNAME),
                    await asyncio.to_thread(
                        _public_user_png, _privacy.OWNER_NAME,
                        _privacy.OWNER_USERNAME), False)
    try:
        # Bot API getChat wants "@username" for usernames, not bare.
        chat = await context.bot.get_chat(
            f"@{value}" if kind == "username" else value)
    except (BadRequest, Forbidden) as e:
        # Bot API can't see this user; MTProto resolves any public @username.
        resolved = None
        mt_available = False
        try:
            from extensions import mtproto as _mt
            mt_available = _mt.available()
            if mt_available:
                uname = value if kind == "username" else None
                resolved = await _mt.resolve_user(value, username=uname)
        except Exception:
            resolved = None
        if resolved is not None:
            name = real_name(resolved, "—")
            if not _can_full(viewer_id, resolved["id"], chat_type):
                return (_public_user_card(
                            name, resolved["username"]),
                        await asyncio.to_thread(
                            _public_user_png, name,
                            resolved["username"]), False)
            flags = {k: resolved.get(k) for k in
                     ("premium", "verified", "bot", "scam", "fake",
                      "lang")}
            return (_user_card(name, resolved["id"],
                               resolved["username"],
                               None, resolved["dc"], chat_id,
                               flags=flags),
                    await _user_card_png_async(name, resolved["id"],
                                   resolved["username"],
                                   resolved["dc"], flags), True)
        if kind in ("username", "id") and not mt_available:
            raise RuntimeError(
                "Couldn't find that user — check the username/ID, "
                "or the chat may be private.") from e
        raise RuntimeError(
            "Couldn't find that — check the username/ID, or the "
            "chat may be private.") from e
    if chat.type == "private":
        if not _can_full(viewer_id, chat.id, chat_type):
            name = real_name(chat, "—")
            uname = getattr(chat, "username", None)
            return (_public_user_card(name, uname),
                    await asyncio.to_thread(
                        _public_user_png, name, uname), False)
        ex = await _user_extras(
            context, chat.id,
            username=getattr(chat, "username", None))
        name = real_name(chat, "—")
        return (_user_card(name, chat.id,
                           getattr(chat, "username", None),
                           ex["bio"], ex["dc"], chat_id,
                           flags=ex["flags"]),
                await _user_card_png_async(name, chat.id,
                               getattr(chat, "username", None),
                               ex["dc"], ex["flags"]), True)
    member_count = None
    try:
        member_count = await context.bot.get_chat_member_count(chat.id)
    except Exception:
        member_count = None
    return (_chat_card(chat, chat_id, member_count),
            await _chat_card_png_async(chat, member_count), True)


async def _video_info_text(url: str):
    info = await asyncio.to_thread(get_info, url)
    if not isinstance(info, dict):
        info = {}
    dur = info.get("duration")
    if isinstance(dur, (int, float)) and dur == dur \
            and abs(dur) != float("inf") and dur > 0:
        dur = int(dur)
        dur_s = f"{dur // 60}:{dur % 60:02d} min"
    else:
        dur_s = "—"

    def _num(v):
        return (f"{v:,}" if type(v) in (int, float)
                and v == v and abs(v) != float("inf") else "—")

    text = (
        "🎬 <b>Video Information</b>\n\n"
        f"Title: {_esc(str(info.get('title') or '—')[:300])}\n"
        f"Uploader: {_esc(str(info.get('uploader') or '—')[:120])}\n"
        f"Duration: <code>{dur_s}</code>\n"
        f"Views: <code>{_num(info.get('view_count'))}</code>\n"
        f"Likes: <code>{_num(info.get('like_count'))}</code>"
    )
    try:
        png = await asyncio.to_thread(
            _video_card_png, info, dur_s, _num)
    except Exception:
        png = None
    return text, png


def _video_card_png(info, dur_s, _num):
    return render_card(
        str(info.get("title") or "Video"),
        subtitle=str(info.get("uploader") or "Video"),
        rows=[("Duration", dur_s),
              ("Views", _num(info.get("view_count"))),
              ("Likes", _num(info.get("like_count")))],
        badge="VIDEO INFO", accent=(239, 68, 68))


async def _reply_user_text(context, rep, chat_id,
                           viewer_id=None, chat_type="private"):
    origin = getattr(rep, "forward_origin", None)
    if origin is not None:
        sender = getattr(origin, "sender_user", None)
        sender_chat = getattr(origin, "sender_chat", None)
        if sender is not None:
            if not _can_full(viewer_id, sender.id, chat_type):
                name = real_name(sender, "—")
                uname = getattr(sender, "username", None)
                return (_public_user_card(name, uname),
                        await asyncio.to_thread(
                            _public_user_png, name, uname))
            ex = await _user_extras(context, sender.id, sender)
            name = real_name(sender, "—")
            return (_user_card(
                        name, sender.id,
                        getattr(sender, "username", None),
                        ex["bio"], ex["dc"], chat_id,
                        flags=ex["flags"]),
                    await _user_card_png_async(
                        name, sender.id,
                        getattr(sender, "username", None),
                        ex["dc"], ex["flags"]))
        if sender_chat is not None:
            return (_chat_card(sender_chat, chat_id),
                    await _chat_card_png_async(sender_chat))
        return ("That message was forwarded from a hidden sender — "
                "Telegram doesn't share their info.", None)
    sender = rep.from_user or rep.sender_chat
    if sender is None:
        return "Couldn't tell who sent that message.", None
    if hasattr(sender, "is_bot"):
        if not _can_full(viewer_id, sender.id, chat_type):
            name = real_name(sender, "—")
            uname = getattr(sender, "username", None)
            return (_public_user_card(name, uname),
                    await asyncio.to_thread(
                        _public_user_png, name, uname))
        ex = await _user_extras(context, sender.id, sender)
        name = real_name(sender, "—")
        return (_user_card(
                    name, sender.id,
                    getattr(sender, "username", None),
                    ex["bio"], ex["dc"], chat_id,
                    flags=ex["flags"]),
                await _user_card_png_async(
                    name, sender.id,
                    getattr(sender, "username", None),
                    ex["dc"], ex["flags"]))
    return _chat_card(sender, chat_id), await _chat_card_png_async(sender)


async def info_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg is None or update.effective_chat is None:
        return
    if update.effective_user and _rate_limited(
            update.effective_user.id):
        await msg.reply_text(
            "⏳ Too many /info lookups — give it a minute 🙂")
        return
    chat_id = update.effective_chat.id
    rep = msg.reply_to_message
    if rep is not None and not context.args:
        async with _typing(msg):
            text, png = await _reply_user_text(
                context, rep, chat_id,
                update.effective_user.id
                if update.effective_user else None,
                update.effective_chat.type)
            await _deliver(msg, text, png)
        return
    if not context.args:
        me = update.effective_user
        if me is None:
            await msg.reply_text(
                "I can't tell who sent that — try "
                "<code>/info @username</code>.", parse_mode="HTML")
            return
        async with _typing(msg):
            name = real_name(me, "—")
            if not _can_full(me.id, me.id,
                             update.effective_chat.type):
                uname = getattr(me, "username", None)
                await _deliver(
                    msg, _public_user_card(name, uname),
                    await asyncio.to_thread(
                        _public_user_png, name, uname))
                return
            ex = await _user_extras(context, me.id, me)
            await _deliver(
                msg,
                _user_card(name, me.id, getattr(me, "username", None),
                           ex["bio"], ex["dc"], chat_id,
                           flags=ex["flags"]),
                await _user_card_png_async(name, me.id,
                               getattr(me, "username", None),
                               ex["dc"], ex["flags"]))
        return
    arg = context.args[0]
    kind, value = _parse_target(arg)
    if kind == "bad":
        await msg.reply_text(
            "👤 <b>User Information</b>\n\n"
            "Usage: <code>/info @username</code> or "
            "<code>/info 123456789</code>\n"
            "Reply to a message with /info to see its sender. "
            "With no argument it shows your own info. "
            "A video link shows video info instead.",
            parse_mode="HTML")
        return
    if kind == "private_link":
        await msg.reply_text(
            "I can't look up private invite links (t.me/+...) or "
            "private group links (t.me/c/...) — Telegram only lets "
            "bots see public chats. Send a public @username or an ID.")
        return
    if kind == "video":
        try:
            async with _typing(msg):
                text, png = await _video_info_text(value)
                await _deliver(msg, text, png)
        except Exception as e:
            await msg.reply_text(
                f"❌ Couldn't get info: "
                f"{html.escape(clean_error(e))}", parse_mode="HTML")
        return
    try:
        async with _typing(msg):
            text, png, photo = await _lookup_text(
                context, kind, value, chat_id,
                update.effective_user.id
                if update.effective_user else None,
                update.effective_chat.type)
            await _deliver(msg, text, png, photo=photo)
    except RuntimeError as e:
        await msg.reply_text(
            f"❌ {html.escape(str(e))}", parse_mode="HTML")
    except Exception as e:
        await msg.reply_text(
            f"❌ Couldn't get info: "
            f"{html.escape(clean_error(e))}", parse_mode="HTML")

def register(app):
    app.add_handler(CommandHandler("info", info_cmd))
