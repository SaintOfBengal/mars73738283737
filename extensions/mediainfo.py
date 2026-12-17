import asyncio
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import wave

from telegram import Update
from telegram.error import TimedOut
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress

MAX_SIZE = 20 * 1024 * 1024  # Telegram bot download limit
EXIF_TAGS = {271: "Make", 272: "Model", 306: "DateTime",
             274: "Orientation", 282: "XResolution", 283: "YResolution",
             33434: "ExposureTime", 33437: "FNumber",
             34855: "ISOSpeed", 37386: "FocalLength"}


def _find_binary(name):
    path = shutil.which(name)
    if path:
        return path
    here = os.getcwd()
    for cand in (os.path.join(here, name),
                 os.path.join(here, name, name),
                 os.path.join(here, "ffmpeg", name),
                 f"/data/data/com.termux/files/usr/bin/{name}"):
        if os.path.isfile(cand) and os.access(cand, os.X_OK):
            return cand
    return None


def _find_ffprobe():
    probe = _find_binary("ffprobe")
    if probe:
        return probe
    ff = _find_binary("ffmpeg")
    if ff:
        sibling = os.path.join(os.path.dirname(ff), "ffprobe")
        if os.path.isfile(sibling) and os.access(sibling, os.X_OK):
            return sibling
    return None


def _hashes(path):
    h = {"md5": hashlib.md5(), "sha1": hashlib.sha1(),
         "sha256": hashlib.sha256()}
    with open(path, "rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            for v in h.values():
                v.update(chunk)
    return {k: v.hexdigest() for k, v in h.items()}


def _human(n):
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{n} B"
        n /= 1024.0
    return f"{n:.1f} GB"


def _mediainfo_text(path):
    binary = _find_binary("mediainfo")
    if not binary:
        return None
    try:
        r = subprocess.run([binary, path], capture_output=True,
                           text=True, timeout=30)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return r.stdout.strip()


def _ffprobe_text(path):
    binary = _find_ffprobe()
    if not binary:
        return None
    try:
        r = subprocess.run(
            [binary, "-v", "quiet", "-print_format", "json",
             "-show_format", "-show_streams", path],
            capture_output=True, text=True, timeout=30)
    except Exception:
        return None
    if r.returncode != 0 or not r.stdout.strip():
        return None
    try:
        data = json.loads(r.stdout)
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    lines = []
    fmt = data.get("format")
    if isinstance(fmt, dict) and fmt:
        lines.append("Format: " + str(fmt.get("format_long_name")
                                      or fmt.get("format_name", "—")))
        try:
            if fmt.get("duration"):
                lines.append(
                    f"Duration: {float(fmt['duration']):.2f} s")
            if fmt.get("bit_rate"):
                lines.append(
                    f"Bit rate: {int(fmt['bit_rate']) // 1000} kb/s")
        except (TypeError, ValueError):
            pass
        for k in ("encoder",):
            if fmt.get(k):
                lines.append(f"{k.capitalize()}: {fmt[k]}")
    streams = data.get("streams")
    for s in streams if isinstance(streams, list) else []:
        if not isinstance(s, dict):
            continue
        kind = str(s.get("codec_type") or "?").capitalize()
        codec = s.get("codec_name", "?")
        detail = [f"{kind}: {codec}"]
        if s.get("width") and s.get("height"):
            detail.append(f"{s['width']}x{s['height']}")
        if s.get("r_frame_rate") and s["r_frame_rate"] != "0/0":
            try:
                num, den = s["r_frame_rate"].split("/")
                if int(den):
                    detail.append(f"{int(num) / int(den):.2f} fps")
            except Exception:
                pass
        if s.get("sample_rate"):
            detail.append(f"{s['sample_rate']} Hz")
        if s.get("channels"):
            detail.append(f"{s['channels']} ch")
        if s.get("duration"):
            try:
                detail.append(f"{float(s['duration']):.2f} s")
            except (TypeError, ValueError):
                pass
        if s.get("codec_long_name"):
            detail.append(str(s["codec_long_name"]))
        lines.append(" | ".join(detail))
    return "\n".join(lines) if lines else None


def _pillow_text(path):
    try:
        from PIL import Image
    except Exception:
        return None
    try:
        with Image.open(path) as img:
            lines = [f"Format: {img.format}",
                     f"Dimensions: {img.width}x{img.height}",
                     f"Mode: {img.mode}"]
            try:
                exif = img.getexif()
            except Exception:
                exif = {}
            for tag_id, name in EXIF_TAGS.items():
                if tag_id in exif:
                    lines.append(f"{name}: {str(exif[tag_id])[:200]}")
            return "\n".join(lines)
    except Exception:
        return None


def _wave_text(path):
    try:
        with wave.open(path, "rb") as w:
            dur = w.getnframes() / w.getframerate()
            return (f"Format: WAV\nChannels: {w.getnchannels()}\n"
                    f"Sample rate: {w.getframerate()} Hz\n"
                    f"Sample width: {w.getsampwidth() * 8} bit\n"
                    f"Duration: {dur:.2f} s")
    except Exception:
        return None


def _mutagen_text(path):
    try:
        from mutagen import File as MutagenFile
    except Exception:
        return None
    try:
        audio = MutagenFile(path)
        if audio is None:
            return None
        lines = []
        if getattr(audio, "info", None) and getattr(
                audio.info, "length", None):
            lines.append(f"Duration: {audio.info.length:.2f} s")
        tags = getattr(audio, "tags", None)
        if tags:
            for key in ("title", "artist", "album", "date", "genre",
                        "tracknumber"):
                val = None
                for k in tags.keys():
                    if k.lower().endswith(key):
                        val = tags[k]
                        break
                if val:
                    lines.append(f"{key.capitalize()}: {str(val)[:300]}")
        return "\n".join(lines) if lines else None
    except Exception:
        return None


def _extract(path):
    for engine, fn in (("MediaInfo", _mediainfo_text),
                       ("ffprobe", _ffprobe_text),
                       ("Pillow", _pillow_text),
                       ("WAV", _wave_text),
                       ("mutagen", _mutagen_text)):
        text = fn(path)
        if text:
            return engine, text[:100000]
    return None, ""


def _pick_media(message):
    if message is None:
        return None, None
    photo = message.photo
    if photo:
        f = photo[-1]
        return f, [f"Type: Photo",
                   f"Dimensions: {f.width}x{f.height}",
                   f"Size: {_human(f.file_size or 0)}"]
    for attr, label in (("video", "Video"), ("video_note", "Video note"),
                        ("audio", "Audio"),
                        ("voice", "Voice"), ("animation", "Animation"),
                        ("document", "Document"), ("sticker", "Sticker")):
        obj = getattr(message, attr, None)
        if obj is None:
            continue
        lines = [f"Type: {label}"]
        if getattr(obj, "file_name", None):
            lines.append(f"File name: {obj.file_name}")
        if getattr(obj, "mime_type", None):
            lines.append(f"MIME: {obj.mime_type}")
        lines.append(f"Size: {_human(obj.file_size or 0)}")
        if getattr(obj, "width", None) and getattr(obj, "height", None):
            lines.append(
                f"Dimensions: {obj.width}x{obj.height}")
        if getattr(obj, "duration", None):
            lines.append(f"Duration: {obj.duration} s")
        return obj, lines
    return None, None


async def minfo_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg is None:
        return
    target = msg.reply_to_message or msg
    file_obj, tg_lines = _pick_media(target)
    if file_obj is None:
        await msg.reply_text(
            "📊 <b>MediaInfo</b>\n\n"
            "Reply to a video, audio, photo, sticker, animation or "
            "document with <code>/minfo</code> — I'll show its "
            "metadata and hashes.",
            parse_mode="HTML")
        return
    if (file_obj.file_size or 0) > MAX_SIZE:
        await msg.reply_text(
            "❌ That file is over 20 MB — Telegram bots can't "
            "download it, so I can't read its metadata.")
        return
    p = await Progress.send(msg, "📊 <b>MediaInfo</b>",
                            "Downloading file…")
    tmp = tempfile.mkdtemp(prefix="minfo_")
    ext = re.sub(r"[^A-Za-z0-9]", "",
                 os.path.splitext(
                     getattr(file_obj, "file_name", "") or "")[1])[:10]
    path = os.path.join(tmp, "file" + (f".{ext}" if ext else ""))
    try:
        tg_file = await file_obj.get_file(
            read_timeout=60, write_timeout=60,
            connect_timeout=30, pool_timeout=30)
        for attempt in range(2):
            try:
                await tg_file.download_to_drive(
                    path, read_timeout=120, write_timeout=120,
                    connect_timeout=30, pool_timeout=30)
                break
            except TimedOut:
                if attempt == 1:
                    raise
        p.stage("Hashing file…")
        hashes = await asyncio.to_thread(_hashes, path)
        p.stage("Reading metadata…")
        engine, details = await asyncio.to_thread(_extract, path)
    except Exception as e:
        await p.fail(
            f"❌ Couldn't read it: {html.escape(str(e))}")
        return
    finally:
        try:
            if os.path.exists(path):
                os.remove(path)
            os.rmdir(tmp)
        except Exception:
            pass
    name = getattr(file_obj, "file_name", None) or "media"
    plain = [f"📊 MediaInfo — {name}"]
    plain.extend(tg_lines)
    plain.append(f"MD5: {hashes['md5']}")
    plain.append(f"SHA1: {hashes['sha1']}")
    plain.append(f"SHA256: {hashes['sha256']}")
    head = [f"📊 <b>MediaInfo — {html.escape(name)}</b>", ""]
    head.extend(html.escape(line) for line in tg_lines)
    head.append("")
    head.append(f"MD5: <code>{hashes['md5']}</code>")
    head.append(f"SHA1: <code>{hashes['sha1']}</code>")
    head.append(f"SHA256: <code>{hashes['sha256']}</code>")
    if engine:
        plain.append(f"\nEngine: {engine}")
        plain_body = "\n".join(plain) + "\n" + details
        body = ("\n".join(head) + f"\n\nEngine: {html.escape(engine)}\n"
                f"<pre>{html.escape(details)}</pre>")
    else:
        plain_body = "\n".join(plain) + (
            "\n\nNo detailed metadata engine was available — "
            "install mediainfo or ffmpeg to get the full report.")
        body = "\n".join(head) + (
            "\n\n<i>No detailed metadata engine was available — "
            "install mediainfo or ffmpeg to get the full report.</i>")
    try:
        if len(body) <= 3900:
            await msg.reply_text(body, parse_mode="HTML")
        else:
            await msg.reply_text(
                "\n".join(head) + "\n\n📎 Full report is in the attached "
                "file (too long for one message).",
                parse_mode="HTML")
            safe_name = re.sub(r"[^A-Za-z0-9_.\- ]", "_", name).strip() \
                or "media"
            await msg.reply_document(
                document=plain_body.encode("utf-8"),
                filename=f"{safe_name[:80]}_mediainfo.txt",
                caption="📊 Full MediaInfo report",
                read_timeout=60, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
    except Exception as e:
        await p.fail(f"❌ Couldn't send it: {html.escape(str(e))}")
        return
    await p.finish()


def register(app):
    app.add_handler(CommandHandler("minfo", minfo_cmd))
