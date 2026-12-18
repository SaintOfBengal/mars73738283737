import asyncio
import hashlib
import html
import io
import re
import subprocess
import tempfile
import time
import unicodedata
from pathlib import Path

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputSticker,
    Update)
from telegram.error import BadRequest, TimedOut
from telegram.ext import (
    ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters)

from extensions.common import (
    PIL_MISSING_MSG, Progress, real_name,
    get_ffmpeg_path, load_json_state, logger, low_resource,
    pil_missing_error,
    save_json_state)

VERSION = "3.1"
MAX_DOWNLOAD_MB = 20
SESSION_TTL = 10 * 60
PACK_LIMIT = {"static": 120, "animated": 50, "video": 50}
NAME_COLORS = ["#FF6B6B", "#E599F7", "#69DB7C", "#4DABF7",
               "#9775FA", "#F783AC", "#FFA94D", "#3BC9DB"]
# Mars id % 8 == 6; index 6 must stay orange.

# Button style (PTB 22.7+); degrade to plain on older PTB.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _btn(text: str, callback_data: str, style: str = None):
    if style and _BTN_STYLE:
        return InlineKeyboardButton(
            text, callback_data=callback_data, style=style)
    return InlineKeyboardButton(text, callback_data=callback_data)


def _state_path():
    return Path(__file__).resolve().parent.parent \
        / "sticker_state.json"


def _ts(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _load_state():
    data = load_json_state(_state_path())
    if data is None:
        return {"packs": {}, "pending": {}}
    if not isinstance(data.get("packs"), dict):
        data["packs"] = {}
    if not isinstance(data.get("pending"), dict):
        data["pending"] = {}
    clean_packs = {}
    for uid, entry in data["packs"].items():
        if not isinstance(entry, dict):
            continue
        raw_packs = entry.get("packs")
        packs = [{"name": p["name"], "title": str(p["title"])[:64]}
                 for p in raw_packs
                 if isinstance(p, dict)
                 and isinstance(p.get("name"), str) and p["name"]
                 and p.get("title")] \
            if isinstance(raw_packs, list) else []
        default = entry.get("default")
        if not any(p["name"] == default for p in packs):
            default = packs[0]["name"] if packs else None
        clean_packs[str(uid)] = {"packs": packs, "default": default}
    data["packs"] = clean_packs
    now = time.time()
    pending = {}
    for k, v in data["pending"].items():
        if not isinstance(v, dict) \
                or now - _ts(v.get("at", 0)) >= SESSION_TTL \
                or not (v.get("file_id") is None
                        or isinstance(v.get("file_id"), str)) \
                or v.get("format") not in (None, "static",
                                           "animated", "video"):
            continue
        v.setdefault("emoji", "⭐")
        if not isinstance(v["emoji"], str) or not v["emoji"]:
            v["emoji"] = "⭐"
        v.setdefault("kind", "sticker")
        v.setdefault("awaiting", None)
        v["busy"] = False
        pending[k] = v
    data["pending"] = pending
    return data


_STATE = _load_state()


def _save_state():
    save_json_state(_state_path(), _STATE)


def _user_packs(user_id: int) -> dict:
    return _STATE["packs"].setdefault(
        str(user_id), {"packs": [], "default": None})


def _pending_key(chat_id: int, user_id: int) -> str:
    return f"{chat_id}:{user_id}"


def _pending_for(update: Update):
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return None
    key = _pending_key(chat.id, user.id)
    pend = _STATE["pending"].get(key)
    if not pend:
        return None
    if time.time() - _ts(pend.get("at", 0)) >= SESSION_TTL:
        _STATE["pending"].pop(key, None)
        _save_state()
        return None
    return pend


def _store_pending(update: Update, pend):
    chat = update.effective_chat
    user = update.effective_user
    if not chat or not user:
        return
    key = _pending_key(chat.id, user.id)
    if pend is None:
        _STATE["pending"].pop(key, None)
    else:
        # Prune/cap pendings so state can't grow unbounded.
        now = time.time()
        for k in [k for k, v in _STATE["pending"].items()
                  if now - _ts(v.get("at", 0)) >= SESSION_TTL]:
            _STATE["pending"].pop(k, None)
        while len(_STATE["pending"]) >= 500:
            _STATE["pending"].pop(
                next(iter(_STATE["pending"])), None)
        _STATE["pending"][key] = pend
    _save_state()


def _pack_base(user) -> str:
    base = (user.username or f"user{user.id}").lower()
    base = re.sub(r"[^a-z0-9_]", "", base) or f"user{user.id}"
    # Base cap 20: full pack name rides in 64-byte callback_data.
    return base[:20]


def _pack_name(user, bot_username: str, n: int) -> str:
    return (f"{_pack_base(user)}_pack{n}_by_"
            f"{(bot_username or 'bot').lower()}")


def _register_pack(state: dict, name: str, title: str):
    if not any(p["name"] == name for p in state["packs"]):
        state["packs"].append({"name": name, "title": title})
    if not state.get("default"):
        state["default"] = name
    _save_state()


_RECOVER_CHECKED: dict = {}


async def _recover_packs(user, context) -> dict:
    state = _user_packs(user.id)
    if state["packs"]:
        return state
    if time.time() - _RECOVER_CHECKED.get(user.id, 0) < 3600:
        return state
    _RECOVER_CHECKED[user.id] = time.time()
    while len(_RECOVER_CHECKED) > 500:
        _RECOVER_CHECKED.pop(next(iter(_RECOVER_CHECKED)), None)
    bot_username = (context.bot.username or "bot")
    for n in range(1, 21):
        name = _pack_name(user, bot_username, n)
        try:
            st = await context.bot.get_sticker_set(name)
            _register_pack(state, name, st.title)
        except Exception:
            continue
    return state


async def _pack_size(context, name: str):
    try:
        st = await context.bot.get_sticker_set(name)
        return len(st.stickers)
    except BadRequest as e:
        msg = str(e).lower()
        if "invalid" in msg or "not found" in msg:
            return None
        raise


async def _add_to_pack(context, user_id: int, name: str,
                       file_bytes: bytes, fmt: str, emoji: str):
    size = await _pack_size(context, name)
    if size is None:
        return "gone"
    if size >= PACK_LIMIT.get(fmt, 120):
        return "full"
    for attempt in range(2):
        try:
            await context.bot.add_sticker_to_set(
                user_id, name,
                sticker=InputSticker(sticker=file_bytes,
                                     emoji_list=[emoji], format=fmt),
                read_timeout=60, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            return "ok"
        except TimedOut:
            if attempt == 1:
                raise RuntimeError(
                    "Timed out uploading the sticker — the "
                    "connection is too slow right now. Try again "
                    "in a bit 🙂")


async def _create_pack(context, user, title: str,
                       file_bytes: bytes, fmt: str, emoji: str,
                       existing=()):
    bot_username = context.bot.username or "bot"
    for n in range(1, 21):
        name = _pack_name(user, bot_username, n)
        if name in existing:
            continue
        try:
            await context.bot.create_new_sticker_set(
                user.id, name, title[:64],
                stickers=[InputSticker(sticker=file_bytes,
                                      emoji_list=[emoji], format=fmt)],
                read_timeout=60, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            return name
        except TimedOut:
            # Create may have landed before timeout; check existence.
            try:
                st = await context.bot.get_sticker_set(name)
                if st.title == title[:64]:
                    return name
            except Exception:
                pass
            raise RuntimeError(
                "Timed out creating the pack — the connection is "
                "too slow right now. Try again in a bit 🙂")
        except Exception as e:
            if "occupied" in str(e).lower() or "taken" in str(e).lower():
                continue
            raise
    raise RuntimeError(
        "Couldn't create a new pack — all pack names are taken. "
        "Delete an old pack in /settings and try again 🙂")


def _photo_to_webp(data: bytes) -> bytes:
    from PIL import Image, ImageOps
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > 40_000_000:
        raise RuntimeError(
            "That image is too large to turn into a sticker 🙂")
    img = ImageOps.exif_transpose(img)
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGBA" if "A" in img.getbands() else "RGB")
    # Telegram needs one side exactly 512px; scale either way.
    w, h = img.size
    if max(w, h) != 512:
        scale = 512 / max(w, h)
        img = img.resize((max(1, round(w * scale)),
                          max(1, round(h * scale))), Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=90)
    return out.getvalue()


def _sticker_target_size(w: int, h: int):
    scale = 512 / max(w, h)
    return (min(512, max(1, round(w * scale))),
            min(512, max(1, round(h * scale))))


def _normalize_static_sticker(data: bytes) -> bytes:
    from PIL import Image, ImageOps
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception:
        raise RuntimeError(
            "That sticker file couldn't be read — try kanging "
            "a different sticker or a photo 🙂")
    if img.width * img.height > 40_000_000:
        raise RuntimeError(
            "That sticker is too large to add 🙂")
    fmt = (img.format or "").upper()
    if (max(img.size) == 512 and min(img.size) <= 512
            and fmt in ("PNG", "WEBP")
            and len(data) <= 512 * 1024
            and getattr(img, "n_frames", 1) == 1):
        return data
    try:
        img.seek(0)  # animated WEBP: kang its first frame
    except Exception:
        pass
    img = ImageOps.exif_transpose(img)
    img = img.convert("RGBA")
    target = _sticker_target_size(img.width, img.height)
    if img.size != target:
        img = img.resize(target, Image.LANCZOS)
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    png = out.getvalue()
    if len(png) <= 512 * 1024:
        return png
    # PNG can exceed 512 KB cap; WEBP fallback is far smaller.
    for quality in (90, 75, 60):
        out = io.BytesIO()
        img.save(out, format="WEBP", quality=quality)
        if out.tell() <= 512 * 1024:
            return out.getvalue()
    raise RuntimeError(
        "That sticker is too heavy for Telegram (max 512 KB) "
        "— try a simpler one 🙂")


def _friendly_kang_error(e: Exception,
                         action: str = "add that sticker") -> str:
    msg = str(e).lower()
    if "dimension" in msg:
        detail = ("Telegram didn't accept that sticker's size. "
                  "Static stickers and photos are resized "
                  "automatically, so this one is likely an "
                  "animated/video sticker with an unusual size "
                  "— try a static sticker or a photo instead 🙂")
    elif ("too big" in msg or "too large" in msg
            or "entity too large" in msg or "file is too" in msg):
        detail = ("That sticker is too heavy for Telegram "
                  "— try a smaller or simpler one 🙂")
    elif ("too many stickers" in msg or "stickers_too_much" in msg
            or "pack is full" in msg):
        detail = ("That pack is full — create a new pack and "
                  "kang it there 🙂")
    elif "emoji" in msg:
        detail = ("Telegram didn't accept that emoji — try "
                  "again with a normal one, e.g. /kang 😂")
    elif "occupied" in msg or "taken" in msg:
        detail = ("That pack name is already taken — try a "
                  "different pack name 🙂")
    elif ("invalid sticker" in msg or "sticker_invalid" in msg
            or "wrong file" in msg or "invalid file" in msg
            or "unsupported" in msg):
        detail = ("Telegram didn't accept that sticker's "
                  "format — try a static sticker, photo or "
                  "GIF instead 🙂")
    elif ("too many requests" in msg or "flood" in msg
            or "retry after" in msg):
        detail = ("Telegram is rate-limiting right now — "
                  "wait a bit and try again 🙂")
    elif isinstance(e, RuntimeError) and str(e).strip():
        detail = str(e).strip()
    else:
        detail = "Something went wrong — try again in a bit 🙂"
    return f"🎭 <b>Couldn't {action}</b>\n\n{html.escape(detail)}"


def _gif_to_webm(data: bytes) -> bytes:
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "Video stickers need ffmpeg, and the bot can't see "
            "one from here (Android sandboxing hides Termux's). "
            "Photos and static stickers work — or try again once "
            "the bot runs on a host with ffmpeg 🙂")
    with tempfile.TemporaryDirectory() as tmp:
        src = Path(tmp) / "in.gif"
        out = Path(tmp) / "out.webm"
        src.write_bytes(data)
        for crf in (32, 42):
            cmd = [ffmpeg, "-y",
                   *(["-threads", "1"] if low_resource() else []),
                   "-i", str(src),
                   "-vf", "fps=30,scale=512:512:"
                          "force_original_aspect_ratio=decrease",
                   "-c:v", "libvpx-vp9", "-b:v", "0", "-crf", str(crf),
                   *(["-deadline", "realtime", "-cpu-used", "8"]
                     if low_resource() else []),
                   "-an", "-t", "3", str(out)]
            try:
                r = subprocess.run(cmd, capture_output=True, timeout=90)
            except subprocess.TimeoutExpired:
                raise RuntimeError(
                    "That GIF took too long to convert — try a "
                    "shorter one 🙂")
            if r.returncode == 0 and out.exists() \
                    and out.stat().st_size <= 256 * 1024:
                return out.read_bytes()
        raise RuntimeError(
            "That GIF is too heavy for a video sticker (max 256 KB "
            "after conversion) — try a shorter one 🙂")


async def _download_file(context, file_id: str):
    tg_file = await context.bot.get_file(
        file_id, read_timeout=60, connect_timeout=30)
    if tg_file.file_size and tg_file.file_size > \
            MAX_DOWNLOAD_MB * 1024 * 1024:
        raise RuntimeError(
            "That file is over 20 MB — Telegram bots can't download "
            "files that big.")
    buf = io.BytesIO()
    await tg_file.download_to_memory(
        buf, read_timeout=120, write_timeout=120,
        connect_timeout=30, pool_timeout=30)
    return buf.getvalue()


async def _prepare_sticker(context, pend: dict):
    data = await _download_file(context, pend["file_id"])
    kind = pend.get("kind", "sticker")
    if kind == "photo":
        return (await asyncio.to_thread(_photo_to_webp, data),
                "static")
    if kind == "gif":
        return (await asyncio.to_thread(_gif_to_webm, data),
                "video")
    fmt = pend.get("format") or "static"
    if fmt == "static":
        # Static stickers need longest side exactly 512px.
        return (await asyncio.to_thread(
                    _normalize_static_sticker, data),
                "static")
    return data, fmt


def _kang_picker_text(has_sticker: bool) -> str:
    if has_sticker:
        return ("🎭 <b>Select Sticker Pack</b>\n\n"
                "Choose a pack to add your sticker to:")
    return ("🎭 <b>Select Sticker Pack</b>\n\n"
            "Choose a pack to set as your default:")


def _pack_cb(action, state, name):
    data = f"stk:{action}:{name}"
    if len(data.encode()) <= 64:
        return data
    idx = next((i for i, x in enumerate(state["packs"])
                if x["name"] == name), 0)
    digest = hashlib.sha1(name.encode()).hexdigest()[:8]
    return f"stk:{action}:#{idx}:{digest}"


def _resolve_pack(state, token):
    if token.startswith("#"):
        try:
            idx_s, digest = token[1:].split(":", 1)
            pack = state["packs"][int(idx_s)]
        except (ValueError, IndexError):
            return None
        if hashlib.sha1(pack["name"].encode()).hexdigest()[:8] != digest:
            return None
        return pack["name"]
    return token


def _pack_keyboard(state: dict):
    rows = []
    packs = state["packs"]
    for i in range(0, len(packs), 2):
        rows.append([
            _btn(p["title"], _pack_cb("pick", state, p["name"]), "primary")
            for p in packs[i:i + 2]])
    rows.append([
        _btn("Create New Pack", "stk:new", "success"),
        _btn("Quick Kang", "stk:quick", "primary")])
    rows.append([_btn("🗑️ Cancel", "stk:cancel", "danger")])
    return InlineKeyboardMarkup(rows)


def _packs_view_text(state: dict) -> str:
    if not state["packs"]:
        return ("🎭 <b>Sticker packs</b>\n\n"
                "You have no packs yet. Reply to a sticker, photo "
                "or GIF with /kang and pick “Create New Pack” 🙂"
                f"\n\nSticker v{VERSION}")
    lines = ["🎭 <b>Sticker packs</b>\n"]
    for p in state["packs"]:
        mark = " ✅ default" if p["name"] == state.get("default") else ""
        lines.append(f"<b>{html.escape(str(p['title']))}</b>{mark}")
        lines.append(
            f'<a href="https://t.me/addstickers/'
            f'{html.escape(str(p["name"]), quote=True)}">Pack Link</a>\n')
    lines.append("Tap a pack below to set it as the default — "
                 "Quick Kang then goes straight in.")
    lines.append(f"\nSticker v{VERSION}")
    return "\n".join(lines)


def _packs_view_keyboard(state: dict):
    rows = []
    for p in state["packs"]:
        mark = "✅ " if p["name"] == state.get("default") else ""
        rows.append([InlineKeyboardButton(
            f"{mark}{p['title']}",
            callback_data=_pack_cb("setdef", state, p["name"]))])
    rows.append([InlineKeyboardButton(
        "🗑️ Delete a pack", callback_data="stk:delmenu")])
    rows.append([InlineKeyboardButton(
        "« Back", callback_data="mail:hub")])
    return InlineKeyboardMarkup(rows)


def _capture_target(src):
    if not src:
        return None, None, None
    if src.sticker:
        fmt = ("animated" if src.sticker.is_animated else
               "video" if src.sticker.is_video else "static")
        return src.sticker.file_id, "sticker", fmt
    if src.photo:
        return src.photo[-1].file_id, "photo", "static"
    if src.animation:
        return src.animation.file_id, "gif", "video"
    doc = src.document
    if doc:
        mime = (doc.mime_type or "").lower()
        if mime.startswith("image/") and mime != "image/gif":
            # Photo-as-file: convert like a photo, not via ffmpeg.
            return doc.file_id, "photo", "static"
        if mime in ("image/gif",) or mime.startswith("video/"):
            return doc.file_id, "gif", "video"
        # Non-media documents can't be kanged; reject clearly.
    return None, None, None


async def kang_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not update.effective_user:
        return
    src = msg.reply_to_message
    emoji = (context.args[0] if context.args else None) or \
        (src.sticker.emoji if src and src.sticker else None) or "⭐"
    # Non-emoji arg would fail upload with a raw API error.
    if len(emoji) > 16 or any(c.isascii() and c.isalnum()
                              for c in emoji):
        emoji = "⭐"
    user = update.effective_user
    p = None
    if not _user_packs(user.id)["packs"]:
        p = await Progress.send(
            msg, "🎭 <b>Finding your sticker packs…</b>")
    try:
        state = await _recover_packs(user, context)
    finally:
        if p is not None:
            await p.finish()
    file_id, kind, fmt = _capture_target(src)
    _store_pending(update, {
        "file_id": file_id, "kind": kind, "format": fmt,
        "emoji": emoji, "awaiting": None, "at": time.time()})
    await msg.reply_text(
        _kang_picker_text(file_id is not None),
        parse_mode="HTML",
        reply_markup=_pack_keyboard(state))


async def _collect_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    pend = _pending_for(update)
    if not pend or pend.get("awaiting") != "packtitle":
        return
    msg = update.message
    if not msg or not msg.text or msg.text.startswith("/"):
        return
    title = re.sub(r"\s+", " ", msg.text.strip())[:64]
    if not title:
        await msg.reply_text("Send a valid pack name 🙂")
        raise ApplicationHandlerStop
    if not pend.get("file_id"):
        _store_pending(update, None)
        await msg.reply_text(
            "A pack needs its first sticker — reply to a sticker, "
            "photo or GIF with /kang and pick “New pack” 🙂")
        raise ApplicationHandlerStop
    pend["awaiting"] = None
    user = update.effective_user
    state = _user_packs(user.id)
    p = await Progress.send(msg, "🎭 <b>Creating your pack…</b>")
    try:
        file_bytes, fmt = await _prepare_sticker(context, pend)
        p.stage("📤 Uploading sticker…")
        name = await _create_pack(
            context, user, title, file_bytes, fmt, pend["emoji"],
            existing={x["name"] for x in state["packs"]})
    except Exception as e:
        _store_pending(update, None)
        if pil_missing_error(e):
            await p.fail(PIL_MISSING_MSG)
        else:
            await p.fail(_friendly_kang_error(e))
        raise ApplicationHandlerStop
    _register_pack(state, name, title)
    _store_pending(update, None)
    done_text = (
        f"✅ Created pack <b>{html.escape(title)}</b> and added "
        f"the sticker!\n\n"
        f'<a href="https://t.me/addstickers/{name}">Pack Link</a>')
    try:
        await msg.reply_text(done_text, parse_mode="HTML")
        await p.finish()
    except Exception:
        await p.fail(done_text)
    raise ApplicationHandlerStop


async def _kang_into(update: Update, context, q, name: str):
    pend = _pending_for(update)
    if not pend:
        try:
            await q.edit_message_text(
                "That sticker expired — /kang it again 🙂")
        except Exception:
            pass
        return False
    if pend.get("busy"):
        return False
    pend["busy"] = True
    _store_pending(update, pend)
    user = q.from_user
    state = _user_packs(user.id)
    if not pend.get("file_id"):
        if any(p["name"] == name for p in state["packs"]):
            state["default"] = name
            _save_state()
        title = next((p["title"] for p in state["packs"]
                      if p["name"] == name), name)
        _store_pending(update, None)
        try:
            await q.edit_message_text(
                f"✅ <b>{html.escape(str(title))}</b> is now your "
                "default pack.\n\n"
                "Reply to a sticker, photo or GIF with /kang "
                "to add it 🙂",
                parse_mode="HTML")
        except Exception:
            pass
        return False
    p = Progress(q.message, "🎭 <b>Stealing it…</b>")
    await p.start()
    try:
        file_bytes, fmt = await _prepare_sticker(context, pend)
        p.stage("📤 Uploading sticker…")
        result = await _add_to_pack(
            context, user.id, name, file_bytes, fmt, pend["emoji"])
    except Exception as e:
        _store_pending(update, None)
        if pil_missing_error(e):
            await p.fail(PIL_MISSING_MSG)
        else:
            await p.fail(_friendly_kang_error(e))
        return False
    _store_pending(update, None)
    if result == "ok":
        state["default"] = name
        _save_state()
        title = next((x["title"] for x in state["packs"]
                      if x["name"] == name), name)
        done_text = (
            f"✅ Added to <b>{html.escape(str(title))}</b>!\n\n"
            f'<a href="https://t.me/addstickers/{name}">Pack Link</a>')
        try:
            await q.message.reply_text(done_text, parse_mode="HTML")
            await p.finish()
        except Exception:
            await p.fail(done_text)
        return True
    if result == "gone":
        state["packs"] = [x for x in state["packs"]
                          if x["name"] != name]
        if state.get("default") == name:
            state["default"] = None
        _save_state()
        await p.fail(
            "That pack doesn't exist anymore — /kang it "
            "again and pick another 🙂")
        return False
    await p.fail(
        "That pack is full (120 static / 50 animated "
        "or video stickers). Make a new pack 🙂")
    return False


async def stk_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    # setdef answers itself; answering first breaks its toast.
    if action != "setdef":
        try:
            await q.answer()
        except Exception:
            pass
    user = q.from_user
    state = _user_packs(user.id)
    if action == "cancel":
        _store_pending(update, None)
        try:
            await q.edit_message_text("❌ Cancelled.")
        except Exception:
            pass
        return
    if action == "packs":
        state = await _recover_packs(user, context)
        try:
            await q.edit_message_text(
                _packs_view_text(state), parse_mode="HTML",
                reply_markup=_packs_view_keyboard(state))
        except Exception:
            pass
        return
    if action == "setdef" and len(parts) > 2:
        name = _resolve_pack(state, ":".join(parts[2:]))
        if any(p["name"] == name for p in state["packs"]):
            state["default"] = name
            _save_state()
            title = next(p["title"] for p in state["packs"]
                         if p["name"] == name)
            try:
                await q.answer(f"Default pack: {title} ✅")
            except Exception:
                pass
            try:
                await q.edit_message_text(
                    _packs_view_text(state), parse_mode="HTML",
                    reply_markup=_packs_view_keyboard(state))
            except Exception:
                pass
        else:
            try:
                await q.answer()
            except Exception:
                pass
        return
    if action == "delmenu":
        rows = []
        for p in state["packs"]:
            rows.append([InlineKeyboardButton(
                f"🗑️ {p['title']}",
                callback_data=_pack_cb("del", state, p["name"]))])
        rows.append([InlineKeyboardButton(
            "« Back", callback_data="stk:packs")])
        try:
            await q.edit_message_text(
                "🗑️ Which pack should I delete? This removes it "
                "for everyone.",
                reply_markup=InlineKeyboardMarkup(rows))
        except Exception:
            pass
        return
    if action == "del" and len(parts) > 2:
        name = _resolve_pack(state, ":".join(parts[2:]))
        if not any(p["name"] == name for p in state["packs"]):
            return
        title = next((p["title"] for p in state["packs"]
                      if p["name"] == name), name)
        try:
            await q.edit_message_text(
                f"🗑️ Delete pack <b>{html.escape(str(title))}</b>?\n\n"
                "This removes it for everyone.",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([
                    [InlineKeyboardButton(
                        "Yes, delete it",
                        callback_data=_pack_cb("delok", state, name))],
                    [InlineKeyboardButton(
                        "« Back", callback_data="stk:packs")]]))
        except Exception:
            pass
        return
    if action == "delok" and len(parts) > 2:
        name = _resolve_pack(state, ":".join(parts[2:]))
        # Ownership check: forged callback must not delete others' packs.
        if not any(p["name"] == name for p in state["packs"]):
            try:
                await q.edit_message_text(
                    "That pack isn't yours 🙂")
            except Exception:
                pass
            return
        try:
            await context.bot.delete_sticker_set(name)
        except Exception as e:
            try:
                await q.edit_message_text(
                    _friendly_kang_error(e, "delete that pack"),
                    parse_mode="HTML")
            except Exception:
                pass
            return
        state["packs"] = [p for p in state["packs"]
                          if p["name"] != name]
        if state.get("default") == name:
            state["default"] = (state["packs"][0]["name"]
                                if state["packs"] else None)
        _save_state()
        try:
            await q.edit_message_text(
                "👋 Pack deleted.\n\n" + _packs_view_text(state),
                parse_mode="HTML",
                reply_markup=_packs_view_keyboard(state))
        except Exception:
            pass
        return
    if action == "new":
        pend = _pending_for(update)
        if not pend or not pend.get("file_id"):
            try:
                await q.edit_message_text(
                    "To make a new pack, reply to a sticker, photo "
                    "or GIF with /kang and pick “New pack” — a pack "
                    "needs its first sticker to be created 🙂")
            except Exception:
                pass
            return
        pend["awaiting"] = "packtitle"
        _store_pending(update, pend)
        try:
            await q.edit_message_text(
                "🎭 <b>Create New Sticker Pack</b>\n\n"
                "Send a name for your new sticker pack below.\n"
                "Example: <code>My Pack</code>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    _btn("🗑️ Cancel", "stk:cancel", "danger")]]))
        except Exception:
            pass
        return
    if action == "quick":
        pend = _pending_for(update)
        if not pend:
            try:
                await q.edit_message_text(
                    "That sticker expired — /kang it again 🙂")
            except Exception:
                pass
            return
        if not pend.get("file_id"):
            try:
                await q.edit_message_text(
                    "Reply to a sticker, photo or GIF with /kang "
                    "to add it to your pack 🙂")
            except Exception:
                pass
            return
        default = state.get("default")
        if default and not any(p["name"] == default
                               for p in state["packs"]):
            default = None
        if not default and state["packs"]:
            default = state["packs"][0]["name"]
            state["default"] = default
            _save_state()
        if not default:
            if pend.get("busy"):
                return
            pend["busy"] = True
            _store_pending(update, pend)
            title = f"{real_name(user, 'My')}'s Pack"
            p = Progress(q.message, "🎭 <b>Stealing it…</b>")
            await p.start()
            try:
                file_bytes, fmt = await _prepare_sticker(context, pend)
                p.stage("📤 Uploading sticker…")
                name = await _create_pack(
                    context, user, title, file_bytes, fmt,
                    pend["emoji"],
                    existing={x["name"] for x in state["packs"]})
            except Exception as e:
                _store_pending(update, None)
                if pil_missing_error(e):
                    await p.fail(PIL_MISSING_MSG)
                else:
                    await p.fail(_friendly_kang_error(e))
                return
            _register_pack(state, name, title)
            _store_pending(update, None)
            done_text = (
                f"✅ Created pack <b>{html.escape(str(title))}</b> "
                f"and added the sticker!\n\n"
                f'<a href="https://t.me/addstickers/{name}">Pack Link</a>')
            try:
                await q.message.reply_text(done_text, parse_mode="HTML")
                await p.finish()
            except Exception:
                await p.fail(done_text)
            return
        await _kang_into(update, context, q, default)
        return
    if action == "pick" and len(parts) > 2:
        name = _resolve_pack(state, ":".join(parts[2:]))
        if not any(p["name"] == name for p in state["packs"]):
            try:
                await q.edit_message_text(
                    "That pack isn't in your list — /kang again "
                    "and pick one of yours 🙂")
            except Exception:
                pass
            return
        await _kang_into(update, context, q, name)
        return


# QuotLy API first, local fallback; avatar needs public URL.

QUOTLY_URL = "https://bot.lyo.su/quote/generate"
TELEGRAPH_UPLOAD_URL = "https://telegra.ph/upload"

_FONT_DIRS = (
    "/usr/share/fonts/truetype/dejavu/",
    "/usr/share/fonts/truetype/noto/",
    "/system/fonts/",
    "/product/fonts/",
    "/system_ext/fonts/",
    "/vendor/fonts/",
    "/data/data/com.termux/files/usr/share/fonts/truetype/dejavu/",
)
# Fonts downloaded once to fonts/ when missing on device.
_FONT_DL = {
    "NotoSansBengali-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosansbengali/NotoSansBengali%5Bwdth%2Cwght%5D.ttf",
    "NotoSansBengali-Bold.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosansbengali/NotoSansBengali%5Bwdth%2Cwght%5D.ttf",
    "NotoSansMath-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosansmath/NotoSansMath-Regular.ttf",
    "NotoSansSymbols2-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosanssymbols2/NotoSansSymbols2-Regular.ttf",
    "NotoSansSymbols-Regular.ttf":
        "https://github.com/google/fonts/raw/main/ofl/"
        "notosanssymbols/NotoSansSymbols-Regular.ttf",
}
_FONT_ZIP = {
    "DejaVuSans.ttf": (
        "https://github.com/dejavu-fonts/dejavu-fonts/releases/"
        "download/version_2_37/dejavu-fonts-ttf-2.37.zip"),
    "DejaVuSans-Bold.ttf": (
        "https://github.com/dejavu-fonts/dejavu-fonts/releases/"
        "download/version_2_37/dejavu-fonts-ttf-2.37.zip"),
}
# First candidate file that exists and has the glyph wins.
_FONT_CANDIDATES = {
    "latin": (["DejaVuSans.ttf", "Roboto-Regular.ttf",
               "NotoSans-Regular.ttf"],
              ["DejaVuSans-Bold.ttf", "Roboto-Bold.ttf",
               "NotoSans-Bold.ttf"]),
    "bengali": (["NotoSansBengali-Regular.ttf"],
                ["NotoSansBengali-Bold.ttf",
                 "NotoSansBengali-Regular.ttf"]),
    "math": (["NotoSansMath-Regular.ttf"],
             ["NotoSansMath-Regular.ttf"]),
    "symbol": (["DejaVuSans.ttf", "NotoSansSymbols2-Regular.ttf",
                "NotoSansSymbols-Regular.ttf", "Roboto-Regular.ttf"],
               ["DejaVuSans-Bold.ttf", "NotoSansSymbols2-Regular.ttf",
                "NotoSansSymbols-Regular.ttf", "Roboto-Bold.ttf"]),
    "cjk": (["NotoSansCJK-Regular.ttc", "DroidSansFallback.ttf"],
            ["NotoSansCJK-Bold.ttc", "DroidSansFallback.ttf"]),
    "emoji": (["NotoColorEmoji.ttf"], ["NotoColorEmoji.ttf"]),
}
_FONT_PATH_CACHE: dict = {}
_FONT_OBJ_CACHE: dict = {}
_GLYPH_CACHE: dict = {}
_MISS_SIG_CACHE: dict = {}
_FLAG_CACHE: dict = {}
_MEASURE_DRAW = None


def _project_fonts_dir():
    return Path(__file__).resolve().parent.parent / "fonts"


def _download_capped(url, max_mb, timeout):
    import requests
    with requests.get(url, timeout=timeout, stream=True) as r:
        if not r.ok:
            return None
        chunks, total = [], 0
        for chunk in r.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > max_mb * 1024 * 1024:
                return None
            chunks.append(chunk)
        return b"".join(chunks)


def _find_font_file(fname: str):
    if fname in _FONT_PATH_CACHE:
        return _FONT_PATH_CACHE[fname]
    path = None
    for d in _FONT_DIRS:
        p = Path(d) / fname
        if p.is_file():
            path = str(p)
            break
    if path is None:
        p = _project_fonts_dir() / fname
        if p.is_file():
            path = str(p)
    if path is None and fname in _FONT_DL:
        try:
            import requests
            _project_fonts_dir().mkdir(parents=True, exist_ok=True)
            content = _download_capped(_FONT_DL[fname], 20, 60)
            if (content and len(content) > 10_000
                    and content[:4] in (
                        b"\x00\x01\x00\x00", b"OTTO", b"true",
                        b"ttcf")):
                p.write_bytes(content)
                path = str(p)
        except Exception:
            path = None
    if path is None and fname in _FONT_ZIP:
        try:
            import zipfile
            _project_fonts_dir().mkdir(parents=True, exist_ok=True)
            content = _download_capped(_FONT_ZIP[fname], 30, 120)
            if content and content[:2] == b"PK":
                zf = zipfile.ZipFile(io.BytesIO(content))
                for info in zf.infolist():
                    member = info.filename
                    base = member.rsplit("/", 1)[-1]
                    if base in _FONT_ZIP and info.file_size <= 20 * 1024 * 1024:
                        data = zf.read(member)
                        if data[:4] in (
                                b"\x00\x01\x00\x00", b"OTTO",
                                b"true"):
                            (_project_fonts_dir() / base).write_bytes(
                                data)
                if p.is_file():
                    path = str(p)
        except Exception:
            path = None
    _FONT_PATH_CACHE[fname] = path
    return path


def _load_font_obj(path: str, size: int):
    from PIL import ImageFont
    key = (path, size)
    if key not in _FONT_OBJ_CACHE:
        try:
            _FONT_OBJ_CACHE[key] = ImageFont.truetype(path, size)
        except Exception:
            _FONT_OBJ_CACHE[key] = None
    return _FONT_OBJ_CACHE[key]


def _font_has_glyph(font, ch: str) -> bool:
    try:
        key = (id(font), ch)
        if key in _GLYPH_CACHE:
            return _GLYPH_CACHE[key]
        miss_key = id(font)
        if miss_key not in _MISS_SIG_CACHE:
            _MISS_SIG_CACHE[miss_key] = (
                font.getbbox("\ue000"), font.getlength("\ue000"))
        sig = (font.getbbox(ch), font.getlength(ch))
        has = sig != _MISS_SIG_CACHE[miss_key]
        if len(_GLYPH_CACHE) > 20000:
            _GLYPH_CACHE.clear()
        _GLYPH_CACHE[key] = has
        return has
    except Exception:
        return True


def _pick_font(kind: str, bold: bool, size: int, ch: str):
    names = _FONT_CANDIDATES[kind][1 if bold else 0]
    for fname in names:
        path = _find_font_file(fname)
        if not path:
            continue
        want = 109 if kind == "emoji" else size
        font = _load_font_obj(path, want)
        if font is None:
            continue
        if kind == "emoji" or _font_has_glyph(font, ch):
            return font
    return None


def _char_kind(ch: str) -> str:
    o = ord(ch)
    if (o in (0x200D, 0x200C, 0xFE0E, 0xFE0F, 0x20E3)
            or 0x300 <= o <= 0x36F):
        return "joiner"
    if 0x1F1E6 <= o <= 0x1F1FF or 0x1F000 <= o <= 0x1FAFF:
        return "emoji"
    if 0x980 <= o <= 0x9FF:
        return "bengali"
    if 0x1D400 <= o <= 0x1D7FF:
        return "math"
    if (0x4E00 <= o <= 0x9FFF or 0x3040 <= o <= 0x30FF
            or 0xAC00 <= o <= 0xD7AF):
        return "cjk"
    if 0x2200 <= o <= 0x2BFF:
        return "symbol"
    return "latin"


def _seg_append(runs: list, ch: str, bold: bool, size: int):
    kind = _char_kind(ch)
    if kind == "joiner":
        if runs:
            runs[-1]["text"] += ch
        return
    font = _pick_font(kind, bold, size, ch)
    if font is None:
        if kind == "math":
            # No math font: NFKD folds styled letters to plain.
            for pch in unicodedata.normalize("NFKD", ch):
                _seg_append(runs, pch, bold, size)
            return
        if kind == "symbol":
            font = _pick_font("latin", bold, size, ch)
            if font is None:
                return
            kind = "latin"
        else:
            # No font for char: drop it instead of tofu box.
            return
    if (runs and runs[-1]["kind"] == kind
            and runs[-1]["font"] is font):
        runs[-1]["text"] += ch
    else:
        runs.append({"kind": kind, "font": font, "text": ch,
                     "size": size})


def _flag_png(cc: str):
    cc = cc.lower()
    if cc in _FLAG_CACHE:
        return _FLAG_CACHE[cc]
    result = None
    try:
        from PIL import Image
        d = _project_fonts_dir() / "flags"
        p = d / f"{cc}.png"
        if not p.is_file():
            content = _download_capped(
                f"https://flagcdn.com/w160/{cc}.png", 2, 20)
            if content and content[:8] == b"\x89PNG\r\n\x1a\n":
                d.mkdir(parents=True, exist_ok=True)
                p.write_bytes(content)
        if p.is_file():
            with Image.open(p) as im:
                result = (str(p), im.size[0] / im.size[1])
    except Exception:
        result = None
    _FLAG_CACHE[cc] = result
    return result


def _segment(text: str, bold: bool, size: int) -> list:
    runs: list = []
    i = 0
    while i < len(text):
        ch = text[i]
        # Flag PNG run must survive even without colour-emoji font.
        if (0x1F1E6 <= ord(ch) <= 0x1F1FF
                and i + 1 < len(text)
                and 0x1F1E6 <= ord(text[i + 1]) <= 0x1F1FF):
            cc = "".join(chr(0x61 + ord(c) - 0x1F1E6)
                         for c in text[i:i + 2])
            got = _flag_png(cc)
            if got:
                runs.append({"kind": "emoji", "font": None,
                             "text": text[i:i + 2], "size": size,
                             "flag": (cc, got[0], got[1])})
                i += 2
                continue
        _seg_append(runs, ch, bold, size)
        i += 1
    return runs


def _measure_draw():
    global _MEASURE_DRAW
    if _MEASURE_DRAW is None:
        from PIL import Image, ImageDraw
        _MEASURE_DRAW = ImageDraw.Draw(Image.new("RGBA", (10, 10)))
    return _MEASURE_DRAW


def _emoji_glyph_count(s: str) -> int:
    n = 0
    prev_ri = False
    prev_zwj = False
    for ch in s:
        o = ord(ch)
        if o in (0xFE0F, 0x200D) or 0x300 <= o <= 0x36F \
                or o == 0x20E3:
            prev_zwj = (o == 0x200D)
            continue
        if prev_zwj:
            prev_zwj = False
            prev_ri = False
            continue
        if 0x1F1E6 <= o <= 0x1F1FF:
            if prev_ri:
                prev_ri = False
                continue
            prev_ri = True
            n += 1
            continue
        prev_ri = False
        n += 1
    return max(n, 1)


def _run_flag(run: dict):
    if "flag" not in run:
        run["flag"] = None
        t = run["text"]
        if len(t) == 2 and all(
                0x1F1E6 <= ord(c) <= 0x1F1FF for c in t):
            cc = "".join(chr(0x61 + ord(c) - 0x1F1E6) for c in t)
            got = _flag_png(cc)
            if got:
                run["flag"] = (cc, got[0], got[1])
    return run["flag"]


def _run_width(run: dict) -> float:
    if run["kind"] == "emoji":
        flag = _run_flag(run)
        if flag:
            return run["size"] * flag[2]
        return _emoji_glyph_count(run["text"]) * run["size"]
    return _measure_draw().textlength(run["text"], font=run["font"])


def _runs_width(runs: list) -> float:
    return sum(_run_width(r) for r in runs)


def _space_width(bold: bool, size: int) -> float:
    font = _pick_font("latin", bold, size, " ")
    if font is None:
        return size * 0.35
    return _measure_draw().textlength(" ", font=font)


def _wrap_text_runs(text: str, bold: bool, size: int,
                    max_w: float) -> list:
    lines: list = []
    for para in text.split("\n"):
        if not para.strip():
            lines.append([])
            continue
        words: list = []
        for w in para.split(" "):
            if not w:
                continue
            wruns = _segment(w, bold, size)
            if wruns:
                words.append(wruns)
        space_w = _space_width(bold, size)
        cur: list = []
        cur_w = 0.0
        for wruns in words:
            ww = sum(_run_width(r) for r in wruns)
            if ww > max_w:
                chars: list = []
                for r in wruns:
                    for ch in r["text"]:
                        chars.append(_segment(ch, bold, size))
                for cruns in chars:
                    cw = sum(_run_width(r) for r in cruns)
                    if cur and cur_w + space_w + cw > max_w:
                        lines.append(cur)
                        cur, cur_w = [cruns], cw
                    else:
                        if cur:
                            cur_w += space_w
                        cur.append(cruns)
                        cur_w += cw
                continue
            add = ww if not cur else ww + space_w
            if cur and cur_w + add > max_w:
                lines.append(cur)
                cur, cur_w = [wruns], ww
            else:
                cur.append(wruns)
                cur_w += add
        if cur:
            lines.append(cur)
    return lines


def _flatten_line(words: list, bold: bool, size: int) -> list:
    runs: list = []
    for i, wruns in enumerate(words):
        if i:
            _seg_append(runs, " ", bold, size)
        runs.extend(wruns)
    return runs


def _fit_text(text: str, bold: bool, sizes: tuple,
              max_w: float):
    for size in sizes:
        runs = _segment(text, bold, size)
        if runs and _runs_width(runs) <= max_w:
            return size, runs
    size = sizes[-1]
    t = text
    while len(t) > 1:
        runs = _segment(t + "…", bold, size)
        if runs and _runs_width(runs) <= max_w:
            return size, runs
        t = t[:-1]
    return size, _segment("…", bold, size)


def _initials(name: str) -> str:
    name = unicodedata.normalize("NFKD", name)
    letters = []
    for word in name.split():
        clean = "".join(c for c in word if c.isalnum())
        if clean:
            letters.append(clean[0])
        if len(letters) == 2:
            break
    return "".join(letters).upper() or "?"


def _draw_runs(draw, img, x: float, y: float, runs: list,
               fill: str):
    from PIL import Image, ImageDraw
    for run in runs:
        if run["kind"] == "emoji":
            flag = _run_flag(run)
            if flag:
                with Image.open(flag[1]) as fim:
                    fim = fim.convert("RGBA")
                    w = int(round(run["size"] * flag[2]))
                    fim = fim.resize((w, run["size"]), Image.LANCZOS)
                    img.paste(fim, (int(x), int(y)), fim)
                x += w
                continue
            if run["font"] is None:
                # No font/flag picture: gap instead of tofu.
                x += _run_width(run)
                continue
            n = _emoji_glyph_count(run["text"])
            w = n * run["size"]
            layer = Image.new("RGBA", (n * 109, 109), (0, 0, 0, 0))
            ImageDraw.Draw(layer).text(
                (0, 0), run["text"], font=run["font"],
                embedded_color=True)
            layer = layer.resize((w, run["size"]), Image.LANCZOS)
            img.paste(layer, (int(x), int(y)), layer)
            x += w
        else:
            draw.text((x, y), run["text"], font=run["font"],
                      fill=fill)
            x += _run_width(run)
    return x


def _render_quote(name: str, text: str, color: str,
                  avatar_bytes: bytes = None) -> bytes:
    from PIL import Image, ImageDraw
    name = (name or "").strip() or "Mars"
    text = (text or "").strip() or "[emoji]"
    W = 512
    P = 24
    D = 64
    tx = P + D + 14
    max_text_w = W - tx - P
    name_size, name_runs = _fit_text(
        name, True, (30, 26, 22, 18), max_text_w)
    lines = _wrap_text_runs(text, False, 28, max_text_w)
    lines = lines[:7]
    if len(lines) == 7:
        last = _flatten_line(lines[-1], False, 28)
        dot_font = _pick_font("latin", False, 28, "…")
        if dot_font is not None:
            last.append({"kind": "latin", "font": dot_font,
                         "text": "…", "size": 28})
        lines[-1] = [last]
    line_h = 40
    content_h = max(D, 34 + 6 + line_h * max(len(lines), 1))
    H = P + content_h + P
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([4, 4, W - 4, H - 4], radius=26,
                           fill=(27, 20, 41, 255))
    ax, ay = P, P
    if avatar_bytes:
        try:
            _av = Image.open(io.BytesIO(avatar_bytes))
            if _av.width * _av.height > 40_000_000:
                raise ValueError("avatar too large")
            av = _av.convert("RGBA")
            av.thumbnail((D, D))
            canvas = Image.new("RGBA", (D, D), (0, 0, 0, 0))
            mask = Image.new("L", (D, D), 0)
            ImageDraw.Draw(mask).ellipse([0, 0, D - 1, D - 1],
                                         fill=255)
            sq = Image.new("RGBA", (D, D), (0, 0, 0, 0))
            sq.paste(av, ((D - av.width) // 2,
                          (D - av.height) // 2))
            canvas.paste(sq, (0, 0), mask)
            img.paste(canvas, (ax, ay), canvas)
            avatar_bytes = True
        except Exception:
            avatar_bytes = None
    if not avatar_bytes:
        initials = _initials(name)
        mask = Image.new("L", (D, D), 0)
        ImageDraw.Draw(mask).ellipse([0, 0, D - 1, D - 1], fill=255)
        tile = Image.new("RGBA", (D, D), color + "FF")
        img.paste(tile, (ax, ay), mask)
        font = _pick_font("latin", True, 30, initials[0])
        if font is not None:
            bbox = draw.textbbox((0, 0), initials, font=font)
            draw.text((ax + (D - (bbox[2] - bbox[0])) // 2,
                       ay + (D - (bbox[3] - bbox[1])) // 2 - 2),
                      initials, font=font, fill="white")
    _draw_runs(draw, img, tx, ay + 2, name_runs, color)
    y = ay + 34 + 6
    for words in lines:
        if not words:
            y += line_h
            continue
        _draw_runs(draw, img, tx, y,
                   _flatten_line(words, False, 28), "white")
        y += line_h
    out = io.BytesIO()
    img.save(out, format="WEBP", quality=92)
    return out.getvalue()


def _quotly_quote(name: str, text: str, user_id: int,
                  username: str | None,
                  avatar_bytes: bytes | None):
    import base64
    import requests
    avatar_url = None
    if avatar_bytes:
        try:
            r = requests.post(
                TELEGRAPH_UPLOAD_URL,
                files={"file": ("avatar.jpg", io.BytesIO(avatar_bytes),
                                "image/jpeg")},
                timeout=20)
            src = r.json()[0].get("src")
            if isinstance(src, str) and src.startswith("/file/"):
                avatar_url = "https://telegra.ph" + src
        except Exception:
            avatar_url = None
    frm = {"id": user_id or 0, "name": name}
    if username:
        frm["username"] = username
    if avatar_url:
        frm["photo"] = {"url": avatar_url}
    payload = {
        "type": "quote", "format": "webp",
        "backgroundColor": "#1b1429", "width": 512,
        "height": 768, "scale": 2,
        "messages": [{"entities": [], "avatar": True, "from": frm,
                      "text": text, "replyMessage": {}}]}
    try:
        r = requests.post(QUOTLY_URL, json=payload, timeout=45)
        data = r.json()
        if not isinstance(data, dict):
            return None
        result = data.get("result")
        image = result.get("image", "") \
            if isinstance(result, dict) else ""
        if not isinstance(image, str) or len(image) > 2_000_000:
            return None
        raw = base64.b64decode(image)
        if data.get("ok") and raw[:4] == b"RIFF" \
                and b"WEBP" in raw[:16]:
            return raw
        # Log upstream reason; user still gets local renderer.
        logger.warning("quotly not ok: status=%s error=%r",
                       r.status_code, data.get("error"))
    except Exception as e:
        logger.warning("quotly failed: %s", e)
    return None


async def quote_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg:
        return
    text = None
    target = None
    if msg.reply_to_message and (
            msg.reply_to_message.text or msg.reply_to_message.caption):
        text = (msg.reply_to_message.text or
                msg.reply_to_message.caption)
        target = msg.reply_to_message.from_user
    elif context.args:
        text = " ".join(context.args)
        target = update.effective_user
    if not text:
        await msg.reply_text(
            "Reply to a message with /q to quote it, or use "
            "/q <text> for a custom quote 🙂\nExample: /q Hello World")
        return
    text = re.sub(r"\s+", " ", text.strip())[:400]
    name = real_name(target, "Mars")
    color = NAME_COLORS[(target.id if target else 0) % len(NAME_COLORS)]
    p = await Progress.send(msg, "💬 <b>Making your quote…</b>")
    avatar = None
    if target:
        try:
            photos = await context.bot.get_user_profile_photos(
                target.id, limit=1)
            if photos.photos:
                avatar = await _download_file(
                    context, photos.photos[0][-1].file_id)
        except Exception:
            avatar = None
    webp = None
    try:
        webp = await asyncio.to_thread(
            _quotly_quote, name, text, target.id if target else 0,
            target.username if target else None, avatar)
    except Exception:
        webp = None
    if webp is None:
        try:
            webp = await asyncio.to_thread(
                _render_quote, name, text, color, avatar)
        except Exception as e:
            if pil_missing_error(e):
                await p.fail(PIL_MISSING_MSG)
            else:
                await p.fail(
                    "❌ Couldn't make the quote: "
                    f"{html.escape(str(e))}")
            return
    bio = io.BytesIO(webp)
    p.stage("📤 Sending…")
    for attempt in range(2):
        try:
            bio.seek(0)
            await msg.reply_sticker(
                sticker=bio, read_timeout=60, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            await p.finish()
            return
        except TimedOut:
            if attempt == 1:
                await p.fail(
                    "❌ Timed out sending the quote sticker — the "
                    "connection is too slow right now. Try again "
                    "in a bit 🙂")
        except Exception as e:
            await p.fail(
                f"❌ Couldn't send the quote: {html.escape(str(e))}")
            return


class _AwaitingPackTitle(filters.MessageFilter):

    def filter(self, message):
        if not message or not message.text \
                or message.text.startswith("/"):
            return False
        chat = message.chat
        user = message.from_user
        if not chat or not user:
            return False
        pend = _STATE["pending"].get(_pending_key(chat.id, user.id))
        if not pend or pend.get("awaiting") != "packtitle":
            return False
        return time.time() - _ts(pend.get("at", 0)) < SESSION_TTL


def register(app):
    app.add_handler(CommandHandler("kang", kang_cmd))
    app.add_handler(CommandHandler("q", quote_cmd))
    # Group 0, only when pack title awaited; else downloader catch-all.
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _AwaitingPackTitle(),
        _collect_text))
    app.add_handler(CallbackQueryHandler(stk_callback, pattern="^stk:"))
