import html

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes


def _fmt_size(n) -> str:
    if not n:
        return "—"
    if n >= 1024 * 1024 * 1024:
        return f"{n / (1024 * 1024 * 1024):.2f} GB"
    if n >= 1024 * 1024:
        return f"{n / (1024 * 1024):.2f} MB"
    if n >= 1024:
        return f"{max(1, round(n / 1024))} KB"
    return f"{n} B"


def _extra(message):
    lines = []
    obj = (message.document or message.video or message.animation
           or message.audio or message.voice)
    mime = getattr(obj, "mime_type", None) if obj else None
    if mime:
        lines.append(f"MIME: <code>{html.escape(mime)}</code>")
    media = (message.video or message.animation
             or (message.photo[-1] if message.photo else None)
             or message.sticker
             or getattr(message, "video_note", None))
    if media is not None and getattr(media, "width", None):
        lines.append(f"Dimensions: {media.width} × {media.height} px")
    dur = getattr(obj, "duration", None) if obj else None
    if dur:
        lines.append(f"Duration: {int(dur) // 60}:"
                     f"{int(dur) % 60:02d} min")
    return ("\n" + "\n".join(lines)) if lines else ""


def _file_info(message):
    if message.document:
        f = message.document
        return f.file_name or "file.bin", f.file_size or 0, "Document"
    if message.video:
        f = message.video
        return f.file_name or "video.mp4", f.file_size or 0, "Video"
    if message.animation:
        f = message.animation
        return f.file_name or "animation.mp4", f.file_size or 0, "GIF"
    if message.audio:
        f = message.audio
        return f.file_name or "audio.mp3", f.file_size or 0, "Audio"
    if message.voice:
        f = message.voice
        return "voice.ogg", f.file_size or 0, "Voice"
    if message.photo:
        f = message.photo[-1]
        return "photo.jpg", f.file_size or 0, "Photo"
    if message.sticker:
        f = message.sticker
        if getattr(f, "is_animated", False):
            return "sticker.tgs", f.file_size or 0, "Animated sticker"
        if getattr(f, "is_video", False):
            return "sticker.webm", f.file_size or 0, "Video sticker"
        return "sticker.webp", f.file_size or 0, "Sticker"
    if getattr(message, "video_note", None):
        f = message.video_note
        return "video_note.mp4", f.file_size or 0, "Video note"
    return None


async def fdl_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    reply = update.message.reply_to_message
    if not reply:
        await update.message.reply_text(
            "📎 <b>File Details</b>\n\n"
            "Reply to a document, video, audio, photo or "
            "animation with <code>/fdl</code> and I'll show "
            "its details.",
            parse_mode="HTML")
        return
    info = _file_info(reply)
    if not info:
        await update.message.reply_text(
            "❌ That message has no file — reply to a document, "
            "video, audio, photo, or animation with /fdl.")
        return
    name, size, kind = info
    await update.message.reply_text(
        "📎 <b>File Details</b>\n\n"
        f"Name: <code>{html.escape(name)}</code>\n"
        f"Size: <code>{_fmt_size(size)}</code>\n"
        f"Type: {kind}{_extra(reply)}\n\n"
        "To share it, forward the file in Telegram — it stays "
        "full quality there. 🔥",
        parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("fdl", fdl_cmd))
