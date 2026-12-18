import asyncio
import html
import os
import re
import shutil
import subprocess
import tempfile

from telegram import Update
from telegram.error import TimedOut
from telegram.ext import CommandHandler, ContextTypes

from extensions import jiosaavn
from extensions.common import (MAX_SIZE_MB, URL_RE, Progress,
                               download_media, get_ffmpeg_path,
                               low_resource)

IMAGE_FORMATS = {"png", "jpg", "jpeg", "webp"}
AUDIO_FORMATS = {"mp3", "wav", "ogg", "m4a", "flac"}
VIDEO_FORMATS = {"mp4", "webm", "mov", "mkv", "gif"}
ALL_FORMATS = IMAGE_FORMATS | AUDIO_FORMATS | VIDEO_FORMATS
# Bots can download only up to 20 MB.
DOWNLOAD_LIMIT_MB = 20

DEFAULT_TARGET = {"image": "png", "audio": "mp3", "video": "mp4"}

FFMPEG_ARGS = {
    "mp3": ["-vn", "-c:a", "libmp3lame", "-q:a", "4"],
    "wav": ["-vn", "-c:a", "pcm_s16le"],
    "ogg": ["-vn", "-c:a", "libopus"],
    "m4a": ["-vn", "-c:a", "aac"],
    "flac": ["-vn", "-c:a", "flac"],
    "mp4": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
    "webm": ["-c:v", "libvpx-vp9", "-deadline", "realtime",
             "-cpu-used", "6", "-c:a", "libopus"],
    "mov": ["-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac"],
    "mkv": ["-c:v", "libx264", "-c:a", "aac"],
    "gif": ["-vf", "fps=12,scale=480:-1:flags=lanczos", "-an"],
}


def _safe_name(name: str) -> str:
    name = re.sub(r"[^\w\s.-]", "", name).strip()
    name = re.sub(r"\s+", " ", name)
    return name[:60] or "converted"


def _find_media(update: Update):
    if not update.message:
        return None
    candidates = [update.message.reply_to_message, update.message]
    for msg in candidates:
        if msg is not None:
            found = _media_of(msg)
            if found:
                return found
    return None


def _media_of(msg):
    def _doc_info(doc):
        mime = (doc.mime_type or "").lower()
        ext = ""
        if doc.file_name and "." in doc.file_name:
            # Ext goes into temp filename; block '/'/'..' smuggling.
            ext = re.sub(r"[^a-z0-9]", "",
                         doc.file_name.rsplit(".", 1)[-1].lower())[:8]
        if mime.startswith("image/"):
            return "image", "jpg" if ext in ("", "jpeg") else ext
        if mime.startswith("audio/"):
            return "audio", ext or "mp3"
        if mime.startswith("video/"):
            return "video", ext or "mp4"
        return None, None

    if msg.photo:
        photo = msg.photo[-1]
        return "image", photo, "jpg", "photo"
    if msg.sticker:
        s = msg.sticker
        if getattr(s, "is_animated", False):
            # .tgs is Lottie JSON; ffmpeg can't read it.
            return "animated", s, "tgs", "sticker"
        if getattr(s, "is_video", False):
            return "video", s, "webm", "sticker"
        return "image", s, "webp", "sticker"
    if msg.video:
        ext = "mp4"
        if msg.video.mime_type and "/" in msg.video.mime_type:
            ext = re.sub(r"[^a-z0-9]", "",
                         msg.video.mime_type.rsplit("/", 1)[-1]
                         .lower())[:8] or "mp4"
        return "video", msg.video, ext, msg.video.file_name or "video"
    if msg.animation:
        return "video", msg.animation, "mp4", "animation"
    if msg.audio:
        ext = "mp3"
        if msg.audio.file_name and "." in msg.audio.file_name:
            ext = re.sub(r"[^a-z0-9]", "",
                         msg.audio.file_name.rsplit(".", 1)[-1]
                         .lower())[:8] or "mp3"
            if ext == "jpeg":
                ext = "jpg"
        return "audio", msg.audio, ext, msg.audio.file_name or "audio"
    if msg.voice:
        return "audio", msg.voice, "ogg", "voice"
    if getattr(msg, "video_note", None):
        return "video", msg.video_note, "mp4", "video_note"
    if msg.document:
        kind, ext = _doc_info(msg.document)
        if kind:
            base = msg.document.file_name or "file"
            return kind, msg.document, ext, base
    return None


def _parse_args(args):
    target = None
    name_parts = []
    for a in args:
        low = a.lower()
        if target is None and low in ALL_FORMATS:
            target = "jpg" if low == "jpeg" else low
        else:
            name_parts.append(a)
    name = _safe_name(" ".join(name_parts)) if name_parts else None
    return target, name


def _convert_image(src: str, dst: str, target: str):
    try:
        from PIL import Image
    except ImportError:
        if get_ffmpeg_path():
            _convert_ffmpeg(src, dst, target)
            return
        raise RuntimeError(
            "Pillow is not installed, so I can't convert images.\n\n"
            "Run the bot from Termux (Pillow can't be pip-installed "
            "in VSCodroid — no Android wheel):\n"
            "pkg install python-pillow\n\n"
            "Then restart the bot."
        )
    try:
        with Image.open(src) as img:
            if img.width * img.height > 40_000_000:
                raise RuntimeError(
                    "That image is too large to convert safely.")
            if target in ("jpg", "jpeg"):
                if img.mode in ("RGBA", "LA", "P"):
                    img = img.convert("RGBA")
                    bg = Image.new("RGB", img.size, "white")
                    bg.paste(img, mask=img.split()[-1])
                    img = bg
                else:
                    img = img.convert("RGB")
                img.save(dst, "JPEG", quality=92)
            elif target == "png":
                img.save(dst, "PNG")
            elif target == "webp":
                img.save(dst, "WEBP", quality=90)
            else:
                raise RuntimeError(f"Image conversion to {target} is not supported.")
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"Image conversion failed: {e}") from e


def _convert_ffmpeg(src: str, dst: str, target: str):
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not available to this bot, so I can't convert "
            "audio or video right now.\n\n"
            "Install it in Termux: pkg install ffmpeg — then restart "
            "the bot. Image conversion still works without it."
        )
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-y",
           *(["-threads", "1"] if low_resource() else []),
           "-i", src, *FFMPEG_ARGS.get(target, []),
           *(["-preset", "ultrafast"]
             if low_resource() and target in ("mp4", "mov", "mkv")
             else []), dst]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError("Conversion timed out (over 5 minutes).") from e
    if r.returncode != 0 or not os.path.exists(dst):
        err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        detail = err[-1][:200] if err else "unknown error"
        raise RuntimeError(f"ffmpeg failed: {detail}")


def _convert(src: str, target: str, kind: str) -> str:
    dst = os.path.splitext(src)[0] + f".{target}"
    if kind == "image":
        _convert_image(src, dst, target)
    else:
        _convert_ffmpeg(src, dst, target)
    if not os.path.exists(dst) or os.path.getsize(dst) == 0:
        raise RuntimeError("Conversion finished but produced no file.")
    if os.path.getsize(dst) > MAX_SIZE_MB * 1024 * 1024:
        raise RuntimeError(
            f"Converted file is over {MAX_SIZE_MB} MB — too big for Telegram bots to send.")
    return dst


async def _send_document(message, file_obj, filename, caption):
    for attempt in range(2):
        try:
            file_obj.seek(0)
            return await message.reply_document(
                document=file_obj, filename=filename, caption=caption,
                write_timeout=300, read_timeout=120,
                connect_timeout=30, pool_timeout=30)
        except TimedOut:
            if attempt == 1:
                raise


async def con_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    found = _find_media(update)
    if not found:
        await update.message.reply_text(
            "🔄 <b>Convert media</b>\n\n"
            "Reply to any media with <code>/con</code> — or send "
            "media with <code>/con</code> as its caption.\n\n"
            "Photo / sticker → PNG, JPG, WEBP\n"
            "Audio / voice → MP3, WAV, OGG, M4A, FLAC\n"
            "Video / animation → MP4, WEBM, MOV, MKV, GIF\n\n"
            "Format: <code>/con mp3</code>\n"
            "Custom name: <code>/con My Song</code>\n"
            "Both: <code>/con mp3 My Song</code>",
            parse_mode="HTML")
        return
    kind, tg_file, src_ext, base_name = found
    if kind == "animated":
        await update.message.reply_text(
            "❌ That's an animated (.tgs) sticker — it can't be "
            "converted. Static and video stickers work 🙂")
        return
    target, custom_name = _parse_args(context.args or [])
    if target is None:
        target = DEFAULT_TARGET[kind]
    if kind == "image" and target not in IMAGE_FORMATS:
        await update.message.reply_text(
            f"❌ That's an image — convert it to PNG, JPG or WEBP.\nExample: /con png")
        return
    if kind == "audio" and target not in AUDIO_FORMATS:
        await update.message.reply_text(
            f"❌ That's audio — convert it to MP3, WAV, OGG, M4A or FLAC.\nExample: /con mp3")
        return
    if kind == "video" and target not in VIDEO_FORMATS:
        await update.message.reply_text(
            f"❌ That's a video — convert it to MP4, WEBM, MOV, MKV or GIF.\nExample: /con mp4")
        return
    if src_ext == target:
        await update.message.reply_text(f"It's already {target.upper()} 🙂")
        return
    file_size = getattr(tg_file, "file_size", None)
    if file_size and file_size > DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await update.message.reply_text(
            f"❌ That file is over {DOWNLOAD_LIMIT_MB} MB — Telegram only "
            "lets bots download files up to 20 MB.")
        return
    stem = custom_name or os.path.splitext(os.path.basename(str(base_name)))[0]
    stem = _safe_name(stem)
    status = await Progress.send(
        update.message, f"🔄 <b>Converting to {target.upper()}…</b>")
    workdir = tempfile.mkdtemp(prefix="con_")
    try:
        src_path = os.path.join(workdir, f"source.{src_ext}")
        tg = await tg_file.get_file()
        await tg.download_to_drive(
            src_path, read_timeout=120, write_timeout=120,
            connect_timeout=30, pool_timeout=30)
        out_path = await asyncio.to_thread(
            _convert, src_path, target, kind)
        out_name = f"{stem}.{target}"
        with open(out_path, "rb") as f:
            await _send_document(
                update.message, f, out_name,
                f"🔄 Converted to {target.upper()}")
        await status.finish()
    except Exception as e:
        await status.fail(f"❌ {html.escape(_friendly_error(e))}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _ffmpeg_audio(src: str, dst: str, args, what: str,
                  too_big: str):
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "ffmpeg is not available to this bot, so I can't "
            f"{what} right now.\n\n"
            "Install it in Termux: pkg install ffmpeg — then restart "
            "the bot.")
    cmd = [ffmpeg, "-nostdin", "-loglevel", "error", "-y",
           *(["-threads", "1"] if low_resource() else []),
           "-i", src, "-vn", *args, dst]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=300)
    except subprocess.TimeoutExpired as e:
        raise RuntimeError(
            "Audio conversion timed out (over 5 minutes).") from e
    if r.returncode != 0 or not os.path.exists(dst):
        err = (r.stderr or b"").decode("utf-8", "ignore").strip().splitlines()
        detail = err[-1][:200] if err else "unknown error"
        raise RuntimeError(f"ffmpeg failed: {detail}")
    if os.path.getsize(dst) == 0:
        raise RuntimeError("Conversion finished but produced no file.")
    if os.path.getsize(dst) > MAX_SIZE_MB * 1024 * 1024:
        raise RuntimeError(too_big)


def _extract_mp3(src: str, dst: str):
    _ffmpeg_audio(
        src, dst, ["-c:a", "libmp3lame", "-b:a", "64k", "-ac", "1"],
        "extract audio",
        f"The MP3 is over {MAX_SIZE_MB} MB — too big for Telegram bots "
        "to send. Try a shorter clip.")


async def mp3_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    found = _find_media(update)
    if not found:
        await update.message.reply_text(
            "🎵 <b>Video → MP3</b>\n\n"
            "Reply to a video (or audio/voice) with <code>/mp3</code> "
            "and I'll send back the audio as an MP3 — perfect for "
            "lectures, meetings and clips.\n\n"
            "Custom name: <code>/mp3 My Lecture</code>\n"
            "Or send a video with <code>/mp3</code> as its caption.\n"
            "For a video link (YouTube etc.), use <code>/audio</code>.\n\n"
            "Limits: video under 20 MB, MP3 under 50 MB.",
            parse_mode="HTML")
        return
    kind, tg_file, src_ext, base_name = found
    if kind == "animated":
        await update.message.reply_text(
            "❌ That's an animated (.tgs) sticker — it can't be "
            "converted. Static and video stickers work 🙂")
        return
    if kind == "image":
        await update.message.reply_text(
            "❌ That's an image — /mp3 needs a video or audio file.\n"
            "Reply to a video and send /mp3.")
        return
    if kind == "audio" and src_ext == "mp3":
        await update.message.reply_text("It's already MP3 🙂")
        return
    file_size = getattr(tg_file, "file_size", None)
    if file_size and file_size > DOWNLOAD_LIMIT_MB * 1024 * 1024:
        await update.message.reply_text(
            f"❌ That file is over {DOWNLOAD_LIMIT_MB} MB — Telegram only "
            "lets bots download files up to 20 MB.")
        return
    custom_name = _safe_name(" ".join(context.args or [])) if context.args else None
    stem = custom_name or os.path.splitext(os.path.basename(str(base_name)))[0]
    stem = _safe_name(stem)
    status = await Progress.send(
        update.message, "🎵 <b>Extracting audio…</b>")
    workdir = tempfile.mkdtemp(prefix="mp3_")
    try:
        src_path = os.path.join(workdir, f"source.{src_ext}")
        tg = await tg_file.get_file()
        await tg.download_to_drive(
            src_path, read_timeout=120, write_timeout=120,
            connect_timeout=30, pool_timeout=30)
        out_path = os.path.join(workdir, "audio.mp3")
        await asyncio.to_thread(_extract_mp3, src_path, out_path)
        out_name = f"{stem}.mp3"
        with open(out_path, "rb") as f:
            await _send_audio(update.message, f, out_name, stem,
                              f"🎵 {stem}.mp3")
        await status.finish()
    except Exception as e:
        await status.fail(f"❌ {html.escape(_friendly_error(e))}")
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


def _extract_flac(src: str, dst: str):
    _ffmpeg_audio(
        src, dst, ["-c:a", "flac"], "extract audio",
        f"The FLAC is over {MAX_SIZE_MB} MB — too big for Telegram bots "
        "to send. FLAC is ~7 MB per minute, so try a shorter clip, "
        "or use /mp3 instead (much smaller).")


def _extract_mp3_hq(src: str, dst: str):
    _ffmpeg_audio(
        src, dst, ["-c:a", "libmp3lame", "-b:a", "192k"],
        "convert audio",
        f"Even the MP3 is over {MAX_SIZE_MB} MB — that audio is "
        "far too long for Telegram bots to send.")


def _friendly_error(e: Exception) -> str:
    if isinstance(e, TimedOut):
        return ("Timed out — the connection is too slow for this file "
                "right now. Check your internet and try again.")
    return str(e)


async def _send_audio(message, audio_file, filename, title, caption):
    for attempt in range(2):
        try:
            audio_file.seek(0)
            return await message.reply_audio(
                audio=audio_file, filename=filename, title=title,
                caption=caption, write_timeout=300, read_timeout=120,
                connect_timeout=30, pool_timeout=30)
        except TimedOut:
            if attempt == 1:
                raise
            continue


async def _flac_from_link(update: Update, query: str):
    m = URL_RE.search(query)
    link = m.group(0).rstrip(").,") if m else ""
    info = "🎧 FLAC" + (
        f'\n<a href="{html.escape(link, quote=True)}">Video Link</a>'
        if link else f"\n🔎 {html.escape(query[:80])}")
    progress = await Progress.send(
        update.message, "📥 <b>Downloading…</b>", info)

    def _progress(done, total):
        progress.set(done, total)
        progress.stage("🔀 Merging / finishing…"
                       if total and done >= total else "")

    workdir = tempfile.mkdtemp(prefix="flac_")
    try:
        filepath, title, _fb = await asyncio.to_thread(
            download_media, query, True, workdir, 720, "flac",
            None, _progress)
        if not filepath or not os.path.exists(filepath):
            raise RuntimeError("Download finished but no file "
                               "was produced — try again 🙂")
        size_mb = os.path.getsize(filepath) / (1024 * 1024)
        stem = os.path.splitext(os.path.basename(filepath))[0][:60]
        if size_mb > MAX_SIZE_MB:
            mp3_path = os.path.join(workdir, "audio.mp3")
            progress.stage("🔄 Converting to MP3…")
            await asyncio.to_thread(_extract_mp3_hq, filepath, mp3_path)
            progress.stage("📤 Uploading…")
            with open(mp3_path, "rb") as f:
                await _send_audio(
                    update.message, f, f"{stem}.mp3", stem,
                    f"🎧 {stem}.mp3\n\n"
                    f"⚠️ The FLAC was {size_mb:.1f} MB — too big for "
                    "Telegram bots to send (50 MB limit), so here's "
                    "the MP3 instead. Same audio, much smaller.")
            await progress.finish()
            return
        progress.stage("📤 Uploading…")
        with open(filepath, "rb") as f:
            await _send_audio(update.message, f, f"{stem}.flac", stem,
                              f"🎧 {stem}.flac")
        await progress.finish()
    except Exception as e:
        await progress.fail(html.escape(f"❌ {_friendly_error(e)}"))
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def _flac_from_jiosaavn(update: Update, query: str) -> bool:
    progress = await Progress.send(
        update.message, "🎧 <b>Searching best quality…</b>",
        f"🔎 {html.escape(query[:80])}")
    workdir = tempfile.mkdtemp(prefix="flacjs_")
    sent = False
    try:
        found = await asyncio.to_thread(jiosaavn.best_song, query)
        if not found:
            await progress.finish()
            return False
        title, artist, url, quality, duration = found
        stem = _safe_name(f"{title} - {artist}" if artist else title)
        progress.title = "📥 <b>Downloading…</b>"
        progress.info = (
            f"🎧 {html.escape(title[:80])}"
            + (f" — {html.escape(artist[:60])}" if artist else "")
            + f"\nSource: JioSaavn ({html.escape(quality)})")

        def _progress(done, total):
            progress.set(done, total)
            if total:
                progress.stage("")

        src_path = os.path.join(workdir, "song.m4a")
        await asyncio.to_thread(
            jiosaavn.download_file, url, src_path, _progress)
        # Long song FLAC exceeds 50 MB; skip to MP3.
        if duration and duration > 360:
            out_path = os.path.join(workdir, "audio.mp3")
            progress.stage("🔄 Converting to MP3…")
            await asyncio.to_thread(_extract_mp3_hq, src_path, out_path)
            progress.stage("📤 Uploading…")
            with open(out_path, "rb") as f:
                await _send_audio(
                    update.message, f, f"{stem}.mp3", stem,
                    f"🎧 {stem}.mp3\n\n"
                    f"⚠️ This song is {duration // 60}m {duration % 60}s — "
                    "its FLAC would be over 50 MB, too big for "
                    "Telegram bots to send, so here's the MP3 "
                    "instead. Same audio, much smaller.\n"
                    f"Source: JioSaavn ({quality})")
            sent = True
            await progress.finish()
            return True
        out_path = os.path.join(workdir, "audio.flac")
        progress.stage("🔄 Converting to FLAC…")
        try:
            await asyncio.to_thread(_extract_flac, src_path, out_path)
        except RuntimeError as e:
            if "over 50 MB" in str(e):
                out_path = os.path.join(workdir, "audio.mp3")
                progress.stage("🔄 Converting to MP3…")
                await asyncio.to_thread(_extract_mp3_hq, src_path, out_path)
                progress.stage("📤 Uploading…")
                with open(out_path, "rb") as f:
                    await _send_audio(
                        update.message, f, f"{stem}.mp3", stem,
                        f"🎧 {stem}.mp3\n\n"
                        "⚠️ The FLAC was over 50 MB — too big for "
                        "Telegram bots to send, so here's the MP3 "
                        "instead. Same audio, much smaller.\n"
                        f"Source: JioSaavn ({quality})")
                sent = True
                await progress.finish()
                return True
            raise
        progress.stage("📤 Uploading…")
        with open(out_path, "rb") as f:
            await _send_audio(
                update.message, f, f"{stem}.flac", stem,
                f"🎧 {stem}.flac\n"
                f"Source: JioSaavn ({quality}) — best free quality")
        sent = True
        await progress.finish()
        return True
    except Exception:
        # JioSaavn failure -> YouTube fallback, unless already sent.
        await progress.finish()
        return sent
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


async def flac_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    args = context.args or []
    has_url = bool(args) and bool(URL_RE.search(" ".join(args)))
    found = _find_media(update)
    if found and not has_url:
        kind, tg_file, src_ext, base_name = found
        if kind == "animated":
            await update.message.reply_text(
                "❌ That's an animated (.tgs) sticker — it can't be "
                "converted. Static and video stickers work 🙂")
            return
        if kind == "image":
            await update.message.reply_text(
                "❌ That's an image — /flac needs a video or audio file.\n"
                "Reply to a video and send /flac.")
            return
        if kind == "audio" and src_ext == "flac":
            await update.message.reply_text("It's already FLAC 🙂")
            return
        file_size = getattr(tg_file, "file_size", None)
        if file_size and file_size > DOWNLOAD_LIMIT_MB * 1024 * 1024:
            await update.message.reply_text(
                f"❌ That file is over {DOWNLOAD_LIMIT_MB} MB — Telegram only "
                "lets bots download files up to 20 MB.")
            return
        custom_name = _safe_name(" ".join(args)) if args else None
        stem = custom_name or os.path.splitext(os.path.basename(str(base_name)))[0]
        stem = _safe_name(stem)
        status = await Progress.send(
            update.message, "🎧 <b>Extracting audio as FLAC…</b>")
        workdir = tempfile.mkdtemp(prefix="flac_")
        try:
            src_path = os.path.join(workdir, f"source.{src_ext}")
            tg = await tg_file.get_file()
            await tg.download_to_drive(
                src_path, read_timeout=120, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            out_path = os.path.join(workdir, "audio.flac")
            caption = f"🎧 {stem}.flac"
            try:
                await asyncio.to_thread(_extract_flac, src_path, out_path)
            except RuntimeError as e:
                if "over 50 MB" in str(e):
                    # FLAC too big for Telegram; fall back to MP3.
                    out_path = os.path.join(workdir, "audio.mp3")
                    await asyncio.to_thread(_extract_mp3_hq, src_path, out_path)
                    caption = (f"🎧 {stem}.mp3\n\n"
                               "⚠️ The FLAC was over 50 MB — too big for "
                               "Telegram bots to send, so here's the MP3 "
                               "instead. Same audio, much smaller.")
                else:
                    raise
            ext = os.path.splitext(out_path)[1].lstrip(".")
            out_name = f"{stem}.{ext}"
            with open(out_path, "rb") as f:
                await _send_audio(update.message, f, out_name, stem, caption)
            await status.finish()
        except Exception as e:
            await status.fail(f"❌ {html.escape(_friendly_error(e))}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
        return
    if args:
        if has_url:
            await _flac_from_link(update, " ".join(args))
        else:
            sent = await _flac_from_jiosaavn(update, " ".join(args))
            if not sent:
                await _flac_from_link(update, " ".join(args))
        return
    await update.message.reply_text(
        "🎧 <b>Audio → FLAC</b>\n\n"
        "Song: <code>/flac song title or artist</code> — best "
        "quality first (JioSaavn 320 kbps when it's there, else "
        "YouTube best audio), converted to FLAC.\n"
        "Link: <code>/flac https://youtube.com/...</code>\n"
        "Reply to a video/audio with <code>/flac</code> to extract "
        "its audio. Custom name: <code>/flac My Song</code>\n\n"
        "Honest note: the source is lossy (320 kbps at best), so "
        "the FLAC is bigger but sounds the same as the source — "
        "true lossless needs a lossless source, and no free API "
        "has mainstream songs in true lossless. FLAC is ~7 MB per "
        "minute, so a long song may pass Telegram's 50 MB send "
        "limit — then I'll send the MP3 instead (same audio, much "
        "smaller) so you still get it.",
        parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("con", con_cmd))
    app.add_handler(CommandHandler("mp3", mp3_cmd))
    # Handler-only; not in trimmed command menu.
    app.add_handler(CommandHandler("flac", flac_cmd))
