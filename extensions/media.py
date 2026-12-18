import asyncio
import html
import logging
import random
import re
import time

from telegram import Update
from telegram.error import NetworkError, TimedOut
from telegram.ext import ContextTypes, MessageHandler, filters

from extensions.common import Progress, is_collecting

logger = logging.getLogger(__name__)

MAX_PHOTO_MB = 20
_MAX_PER_USER = 2
_active = {}
_recent = {}  # file_unique_id -> finished-at (album/dup guard)


def _safe_error(exc, what="that"):
    logger.warning("media %s failed: %s", what, str(exc)[:200])
    if isinstance(exc, (TimedOut, NetworkError, TimeoutError)):
        return (f"❌ Telegram timed out fetching {what} — "
                "try again, or on WiFi.")
    return f"❌ Couldn't process {what} — try again in a bit."


def _acquire(user_id, key):
    mine = _active.setdefault(user_id, set())
    if key in mine:
        return "⏳ Already reading that photo for you."
    if len(mine) >= _MAX_PER_USER:
        return ("⏳ Already reading a couple of photos for you — "
                "give me a moment.")
    mine.add(key)
    return ""


def _release(user_id, key):
    mine = _active.get(user_id)
    if mine:
        mine.discard(key)
        if not mine:
            _active.pop(user_id, None)


def _seen_recently(unique_id):
    if not unique_id:
        return False
    now = time.time()
    for k in [k for k, t in _recent.items() if now - t > 120]:
        _recent.pop(k, None)
    return unique_id in _recent


def _mark_seen(unique_id):
    if unique_id:
        _recent[unique_id] = time.time()


def _clean_filename(name):
    name = re.sub(r"[\x00-\x1f/\\]+", " ", str(name or "")).strip()
    return (name[:120] or "unnamed file")


def _dedupe_lines(text):
    seen, out = set(), []
    for line in (text or "").splitlines():
        norm = re.sub(r"\s+", " ", line.strip().lower())
        if norm and norm in seen:
            continue
        if norm:
            seen.add(norm)
        out.append(line.rstrip())
    return "\n".join(out).strip()


def _size(n):
    if not n or n < 0:
        return "—"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{max(1, round(n / 1024))} KB"
    if n < 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    return f"{n / (1024 * 1024 * 1024):.2f} GB"


def _dur(seconds):
    if not seconds or seconds < 0:
        return "—"
    seconds = int(seconds)
    if seconds >= 3600:
        return (f"{seconds // 3600}:{(seconds % 3600) // 60:02d}:"
                f"{seconds % 60:02d} hr")
    return (f"{seconds // 60}:{seconds % 60:02d} min"
            if seconds >= 60 else f"{seconds} sec")


async def _analyze_image_bytes(update, data: bytes, filename: str,
                               caption: str, p=None):
    # Lazy imports: ai/ocr are heavy; load only when a photo arrives.
    try:
        from extensions.ai import (
            GROQ_MODELS, SYSTEM_INSTRUCTION, _date_instruction,
            _get_history, _groq_key, _on_cooldown, _push_history,
            ask_groq_models,
        )
        from extensions.ocr import _ocr_one
    except Exception as e:
        if p is not None:
            await p.fail(_safe_error(e, "that photo"))
            return
        raise

    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    chat_type = update.effective_chat.type or "private"
    caption = (caption or "").strip()[:1000]

    if _on_cooldown(user_id, chat_type):
        if p is not None:
            await p.finish()
        await update.message.reply_text(
            "⏳ One sec — give me a moment between questions.")
        return

    if p is None:
        p = await Progress.send(
            update.message, "🔍 <b>Reading the photo…</b>")
    try:
        ocr_error, ocr_text = None, ""
        for attempt in range(2):
            try:
                ocr_text, _engine = await asyncio.to_thread(
                    _ocr_one, data, filename, "eng", False)
                ocr_error = None
                break
            except Exception as e:
                ocr_text, ocr_error = "", e
                if attempt == 0 and isinstance(
                        e, (TimeoutError, ConnectionError)):
                    await asyncio.sleep(1.5 + random.uniform(0, 0.5))
                    continue
                break
        ocr_text = _dedupe_lines((ocr_text or "").strip())
        if not ocr_text and ocr_error is not None:
            logger.warning("OCR failed: %s", str(ocr_error)[:200])
            await p.fail(
                "❌ I couldn't read that photo — try /ocr, or "
                "send a clearer screenshot.")
            return
        if not ocr_text:
            # No readable text: stay silent, no unsolicited noise on every photo.
            await p.finish()
            return
        groq_key = _groq_key()
        if not groq_key:
            shown = ocr_text
            while len(html.escape(shown)) > 3000 and shown:
                shown = shown[:len(shown) * 3 // 4]
            await update.message.reply_text(
                "🔍 <b>Text in the photo</b>\n\n"
                f"<pre>{html.escape(shown)}</pre>\n\n"
                "💡 For AI analysis, add the AI key to "
                "private owner setup and restart the bot.",
                parse_mode="HTML")
            await p.finish()
            return
        prompt = (
            "The user sent a photo. I read the text in it with OCR — "
            "here's what the image says:\n\n"
            f"{ocr_text[:3000]}\n\n"
            + (f"The user's message with the photo: \"{caption}\"\n\n"
               if caption else "The user sent the photo with no message.\n\n")
            + "Dates in the photo may be old: never present an old "
              "screenshot/news as today. State its date if shown. "
            + "Look at what the image contains and what the user is asking "
              "about. Give a helpful analysis and practical suggestions "
              "based on the image content and our conversation. If the user "
              "is asking a question about the image, answer it. If they "
              "shared something (a bot reply, a result, an error, a "
              "screenshot), react to it and suggest what to do next. "
              "Keep it focused and concise.")
        p.stage("🤖 Analyzing…")
        hist_key = f"{chat_id}:{user_id}"
        answer, _model = await asyncio.to_thread(
            ask_groq_models, prompt, GROQ_MODELS, groq_key,
            _get_history(hist_key),
            _date_instruction() + "\n\n" + SYSTEM_INSTRUCTION)
        answer = (answer or "").strip()
        if answer:
            _push_history(hist_key,
                          f"[photo] {caption or ocr_text[:200]}", answer)
        if len(answer) > 3900:
            answer = answer[:3900].rsplit(" ", 1)[0] + "…"
        await update.message.reply_text(answer or "🤔 No analysis came back — try again.")
        await p.finish()
    except Exception as e:
        await p.fail(_safe_error(e, "that photo"))


async def _download_bytes(file_obj):
    last = None
    for attempt in range(3):
        try:
            tg_file = await file_obj.get_file(
                read_timeout=60, write_timeout=60,
                connect_timeout=30, pool_timeout=30)
            data = bytes(await tg_file.download_as_bytearray(
                read_timeout=120, write_timeout=120,
                connect_timeout=30, pool_timeout=30))
            if len(data) > MAX_PHOTO_MB * 1024 * 1024:
                raise ValueError("photo over size cap")
            return data
        except ValueError:
            raise
        except (TimedOut, NetworkError) as e:
            last = e
            if attempt == 2:
                raise
            await asyncio.sleep(min(8, 2 * (2 ** attempt))
                                + random.uniform(0, 1))
    raise last


async def _read_photo(update, file_obj, filename, caption,
                      unique_id=""):
    user_id = update.effective_user.id
    key = unique_id or f"photo:{update.message.message_id}"
    if _seen_recently(unique_id):
        return  # same photo again (album echo): stay silent
    why = _acquire(user_id, key)
    if why:
        await update.message.reply_text(why)
        return
    p = await Progress.send(
        update.message, "🔍 <b>Reading the photo…</b>")
    data = None
    try:
        try:
            data = await _download_bytes(file_obj)
        except Exception as e:
            await p.fail(_safe_error(e, "that photo"))
            return
        await _analyze_image_bytes(update, data, filename,
                                   caption or "", p)
        _mark_seen(unique_id)
    finally:
        data = None  # drop the bytes promptly
        _release(user_id, key)


async def photo_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.effective_user is None:
        return
    if not update.effective_chat \
            or update.effective_chat.type != "private":
        return
    if (update.message.caption or "").startswith("/"):
        return
    if is_collecting((update.effective_chat.id,
                      update.effective_user.id)):
        return
    photo = update.message.photo[-1]
    if (photo.file_size or 0) > MAX_PHOTO_MB * 1024 * 1024:
        await update.message.reply_text(
            f"❌ That photo is over {MAX_PHOTO_MB} MB — Telegram "
            "bots can't download it to read it.")
        return
    await _read_photo(update, photo, "photo.jpg",
                      update.message.caption or "",
                      getattr(photo, "file_unique_id", ""))


async def video_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.message.video is None:
        return
    v = update.message.video
    note = ""
    if (v.mime_type or "").lower() not in ("video/mp4", ""):
        note = ("\nℹ️ Non-MP4 container — some phones may not "
                "stream it in Telegram.")
    await update.message.reply_text(
        "🎬 <b>Video</b>\n\n"
        f"Dimensions: {v.width} × {v.height} px\n"
        f"Duration: {_dur(v.duration)}\n"
        f"Size: {_size(v.file_size)}\n"
        f"Type: {html.escape(v.mime_type or '—')}{note}",
        parse_mode="HTML")


async def animation_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.message.animation is None:
        return
    a = update.message.animation
    await update.message.reply_text(
        "🎞️ <b>GIF / Animation</b>\n\n"
        f"Dimensions: {a.width} × {a.height} px\n"
        f"Duration: {_dur(a.duration)}\n"
        f"Size: {_size(a.file_size)}",
        parse_mode="HTML")


async def document_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.message.document is None:
        return
    d = update.message.document
    name = _clean_filename(d.file_name)
    if update.effective_user is not None and is_collecting(
            (update.effective_chat.id, update.effective_user.id)):
        return
    mime = (d.mime_type or "").lower()
    if mime.startswith("image/"):
        if (update.message.caption or "").startswith("/"):
            return
        if (d.file_size or 0) > MAX_PHOTO_MB * 1024 * 1024:
            await update.message.reply_text(
                f"❌ That image is over {MAX_PHOTO_MB} MB — "
                "Telegram bots can't download it to read it.")
            return
        await _read_photo(update, d, name,
                          update.message.caption or "",
                          getattr(d, "file_unique_id", ""))
        return
    extra = ""
    if mime == "application/pdf":
        extra = ("\n\n📄 That's a PDF — use <code>/pdf</code> for "
                 "merge, compress and image-to-PDF tools.")
    elif mime.startswith("video/") and mime != "video/mp4":
        extra = ("\n\nℹ️ Non-MP4 video — sent as a file; some "
                 "phones won't stream it in Telegram.")
    elif mime in ("audio/flac", "audio/x-flac", "audio/wav",
                  "audio/x-wav"):
        extra = ("\n\nℹ️ Lossless audio — big file; "
                 "<code>/song</code> can fetch a smaller MP3.")
    await update.message.reply_text(
        "📁 <b>File</b>\n\n"
        f"Name: <code>{html.escape(name)}</code>\n"
        f"Size: {_size(d.file_size)}\n"
        f"Type: {html.escape(d.mime_type or '—')}"
        f"{extra}",
        parse_mode="HTML")


async def audio_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.message.audio is None:
        return
    a = update.message.audio
    parts = []
    for x in (a.performer, a.title):
        if x and x.strip().lower() not in [q.lower() for q in parts]:
            parts.append(x.strip())
    title = (" - ".join(parts)
             or (_clean_filename(a.file_name) if a.file_name
                 else "Audio"))
    await update.message.reply_text(
        "🎵 <b>Audio</b>\n\n"
        f"Title: {html.escape(title)}\n"
        f"Duration: {_dur(a.duration)}\n"
        f"Size: {_size(a.file_size)}\n"
        f"Type: {html.escape(a.mime_type or '—')}",
        parse_mode="HTML")


async def sticker_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.message.sticker is None:
        return
    s = update.message.sticker
    set_name = (f"<code>{html.escape(s.set_name)}</code>"
                if s.set_name else "—")
    await update.message.reply_text(
        "😀 <b>Sticker</b>\n\n"
        f"Emoji: {html.escape(s.emoji or '—')}\n"
        f"Set: {set_name}\n"
        f"Dimensions: {s.width} × {s.height} px\n"
        f"Size: {_size(s.file_size)}\n\n"
        "To save it to your pack, reply to it with <code>/kang</code>",
        parse_mode="HTML")

def register(app):
    # Auto media/AI replies are inbox-only. In groups the bot
    # stays silent on ordinary messages; AI there needs /ai.
    private = filters.ChatType.PRIVATE
    app.add_handler(MessageHandler(filters.PHOTO & private,
                                   photo_handler))
    app.add_handler(MessageHandler(filters.VIDEO & private,
                                   video_handler))
    app.add_handler(MessageHandler(filters.ANIMATION & private,
                                   animation_handler))
    app.add_handler(MessageHandler(filters.Document.ALL & private,
                                   document_handler))
    app.add_handler(MessageHandler(filters.AUDIO & private,
                                   audio_handler))
    app.add_handler(MessageHandler(filters.Sticker.ALL & private,
                                   sticker_handler))
