import asyncio
import html
import os
import re
import shutil
import subprocess
import time
from io import BytesIO
from pathlib import Path
from urllib.parse import quote

from extensions.common import Progress, key_file_path
from telegram.error import TimedOut
from telegram import Update
from telegram.ext import (
    CommandHandler, ContextTypes, MessageHandler, filters)

OCRSPACE_URL = "https://api.ocr.space/parse/image"
DATALAB_CONVERT_URL = "https://www.datalab.to/api/v1/convert"
DATALAB_POLL_URL = "https://www.datalab.to/api/v1/convert/{request_id}"
MAX_DOWNLOAD_MB = 20
MAX_ALBUM_PHOTOS = 10

_LANGS = {
    "eng": "eng", "en": "eng",
    "ben": "ben", "bn": "ben",
    "ara": "ara", "ar": "ara",
    "hin": "hin", "hi": "hin",
    "urd": "urd", "ur": "urd",
    "fra": "fra", "fr": "fra",
    "deu": "deu", "de": "deu",
    "spa": "spa", "es": "spa",
    "rus": "rus", "ru": "rus",
    "jpn": "jpn", "ja": "jpn",
    "kor": "kor", "ko": "kor",
    "chi_sim": "chi_sim", "zh": "chi_sim",
    "tam": "tam", "ta": "tam",
    "tel": "tel", "te": "tel",
    "por": "por", "pt": "por",
    "ita": "ita", "it": "ita",
    "tur": "tur", "tr": "tur",
    "vie": "vie", "vi": "vie",
    "tha": "tha", "th": "tha",
    "ind": "ind", "id": "ind",
}

# media_group_id -> file_ids, so /ocr reads whole album.
_ALBUMS: dict = {}
_ALBUM_MAX_AGE = 600


def _key_from_file(env_name: str, filename: str) -> str:
    key = os.getenv(env_name, "").strip()
    if key:
        return key
    path = key_file_path(filename)
    try:
        if path.exists():
            return path.read_text(encoding="utf-8").strip()
    except Exception:
        pass
    return ""


def _datalab_key() -> str:
    return _key_from_file("DATALAB_API_KEY", "datalab_key.txt")


def _ocrspace_key() -> str:
    return _key_from_file("OCRSPACE_API_KEY", "ocrspace_key.txt")


def _find_tesseract():
    found = shutil.which("tesseract")
    if found:
        return found
    base = Path(__file__).resolve().parent.parent
    for cand in (base / "tesseract", base / "tesseract" / "tesseract",
                 Path("/data/data/com.termux/files/usr/bin/tesseract")):
        if cand.is_file() and os.access(cand, os.X_OK):
            return str(cand)
    return None


def _lang_arg(args) -> str:
    if args:
        return _LANGS.get(args[0].lower(), "eng")
    return "eng"


def _downscale_for_ocrspace(data: bytes) -> bytes:
    if len(data) <= 900_000:
        return data
    try:
        from PIL import Image
    except Exception:
        return data
    try:
        img = Image.open(BytesIO(data))
        if img.width * img.height > 60_000_000:
            return data  # decompression-bomb guard; API will judge
        img.thumbnail((2000, 2000))
        out = BytesIO()
        img.convert("RGB").save(out, format="JPEG", quality=85)
        return out.getvalue()
    except Exception:
        return data


def _safe_filename(filename: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_.-]", "_",
                  Path(str(filename or "file")).name)[:100]
    return name or "file"


def _ocrspace(data: bytes, filename: str, lang: str, api_key: str) -> str:
    import requests

    files = {"file": (_safe_filename(filename), data)}
    resp = requests.post(
        OCRSPACE_URL,
        headers={"apikey": api_key},
        files=files,
        data={"language": lang, "OCREngine": "2",
              "isOverlayRequired": "false", "scale": "true"},
        timeout=60,
    )
    try:
        payload = resp.json()
    except ValueError:
        raise RuntimeError(
            f"OCR.space returned an unreadable response ({resp.status_code}).")
    if not isinstance(payload, dict):
        raise RuntimeError("OCR.space returned an unexpected response.")
    if payload.get("IsErroredOnProcessing"):
        err = payload.get("ErrorMessage") or \
            "OCR.space could not process the file."
        # ErrorMessage may be list or str; joining str spaces letters.
        msg = " ".join(err) if isinstance(err, list) else str(err)
        raise RuntimeError(f"OCR.space error: {msg}")
    results = payload.get("ParsedResults") or []
    if not isinstance(results, list):
        results = []
    return "\n".join((r.get("ParsedText") or "")
                     for r in results if isinstance(r, dict)).strip()


def _strip_markdown(md: str) -> str:
    text = re.sub(r"!\[.*?\]\(.*?\)", "", (md or "")[:200000])
    text = re.sub(r"\[(.*?)\]\(.*?\)", r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.MULTILINE)
    text = re.sub(r"(\*\*|__)(.*?)\1", r"\2", text)
    text = re.sub(r"(`{1,3})(.*?)(\1)", r"\2", text, flags=re.DOTALL)
    text = re.sub(r"^[-*_]{3,}\s*$", "", text, flags=re.MULTILINE)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _datalab(data: bytes, filename: str, api_key: str) -> str:
    import requests

    headers = {"X-API-Key": api_key}
    files = {"file": (_safe_filename(filename), data)}
    resp = requests.post(
        DATALAB_CONVERT_URL, headers=headers, files=files,
        data={"output_format": "markdown", "mode": "balanced"},
        timeout=60,
    )
    try:
        started = resp.json()
    except ValueError:
        raise RuntimeError(
            f"Datalab returned an unreadable response ({resp.status_code}).")
    if not isinstance(started, dict):
        raise RuntimeError("Datalab returned an unexpected response.")
    if resp.status_code == 401:
        raise RuntimeError(
            "Datalab rejected the API key (401). Check datalab_key.txt.")
    request_id = started.get("request_id") or started.get("id")
    if not request_id:
        raise RuntimeError(
            f"Datalab did not start the conversion: {started}")
    for _ in range(30):
        time.sleep(3)
        poll = requests.get(
            DATALAB_POLL_URL.format(
                request_id=quote(str(request_id), safe="")),
            headers=headers, timeout=30)
        try:
            result = poll.json()
        except ValueError:
            continue
        if not isinstance(result, dict):
            continue
        status = str(result.get("status", "")).lower()
        if status == "complete":
            return _strip_markdown(result.get("markdown") or "")
        if status in ("failed", "error"):
            raise RuntimeError(
                f"Datalab conversion failed: {result.get('error') or status}")
    raise RuntimeError(
        "Datalab is taking too long (over 90 seconds). Try again later.")


def _tesseract(data: bytes, lang: str, binary: str) -> str:
    proc = subprocess.run(
        [binary, "stdin", "stdout", "-l", lang, "--psm", "3"],
        input=data, capture_output=True, timeout=120)
    if proc.returncode != 0:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"Tesseract failed: {err or proc.returncode}")
    return proc.stdout.decode("utf-8", "replace").strip()


def _ocr_one(data: bytes, filename: str, lang: str, is_pdf: bool):
    errors = []
    datalab_key = _datalab_key()
    if datalab_key:
        try:
            return _datalab(data, filename, datalab_key), "Datalab OCR"
        except Exception as e:
            errors.append(f"Datalab: {e}")
    ocrspace_key = _ocrspace_key()
    if ocrspace_key:
        try:
            # Downscale images only; PDFs pass untouched.
            payload = data if is_pdf else _downscale_for_ocrspace(data)
            return _ocrspace(payload, filename, lang, ocrspace_key), \
                "OCR.space"
        except Exception as e:
            errors.append(f"OCR.space: {e}")
    binary = _find_tesseract()
    if binary and not is_pdf:
        try:
            return _tesseract(data, lang, binary), "Tesseract"
        except Exception as e:
            errors.append(f"Tesseract: {e}")
    if errors:
        raise RuntimeError("OCR failed — " + "; ".join(errors))
    if binary and is_pdf:
        raise RuntimeError(
            "PDFs need an API key — Tesseract only reads images. "
            "Add a free OCR.space key (private owner setup) or a "
            "Datalab key (private owner setup).")
    raise RuntimeError(
        "OCR isn't set up yet — no API key and no Tesseract found.\n\n"
        "Easiest (free): get an OCR.space key at "
        "https://ocr.space/ocrapi/freekey (email signup, the key "
        "arrives by email, 25,000 requests/month), save it in "
        "private owner setup, restart.\n"
        "Or a Datalab key at https://www.datalab.to (free "
        "$10–20/month) in private owner setup.\n"
        "Or install Tesseract for offline OCR (Termux: pkg install "
        "tesseract).")


async def _collect_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.photo or not msg.media_group_id:
        return
    now = time.time()
    stale = [g for g, (ts, _) in _ALBUMS.items()
             if now - ts > _ALBUM_MAX_AGE]
    for g in stale:
        _ALBUMS.pop(g, None)
    key = (msg.chat.id if msg.chat else 0, msg.media_group_id)
    if key not in _ALBUMS:
        while len(_ALBUMS) >= 200:
            _ALBUMS.pop(next(iter(_ALBUMS)), None)
    group = _ALBUMS.setdefault(key, (now, []))
    file_id = msg.photo[-1].file_id
    if file_id not in group[1] and len(group[1]) < MAX_ALBUM_PHOTOS:
        group[1].append(file_id)


def _target_message(update: Update):
    msg = update.message
    if msg.photo or msg.document:
        return msg
    if msg.reply_to_message and (msg.reply_to_message.photo or
                                 msg.reply_to_message.document):
        return msg.reply_to_message
    return None


async def ocr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    lang = _lang_arg(context.args)
    target = _target_message(update)
    if not target:
        await update.message.reply_text(
            "🔎 <b>OCR — Image to Text</b>\n\n"
            "Reply to an image or PDF with <code>/ocr</code>, or "
            "send a photo with /ocr as the caption — an album "
            "works too.\n\n"
            "Languages: <code>/ocr ben</code> for Bengali, "
            "<code>/ocr eng</code> for English (default).",
            parse_mode="HTML")
        return
    # Album: wait for rest, OCR whole group (max 10).
    file_ids = []
    group_id = getattr(target, "media_group_id", None)
    if group_id:
        await asyncio.sleep(1.5)
        chat_id = target.chat.id if getattr(target, "chat", None) else 0
        _group = _ALBUMS.get((chat_id, group_id))
        if _group:
            file_ids = list(_group[1][:MAX_ALBUM_PHOTOS])
    if target.photo:
        own = target.photo[-1].file_id
        if own not in file_ids:
            file_ids.insert(0, own)
    elif target.document:
        doc = target.document
        mime = (doc.mime_type or "").lower()
        name = (doc.file_name or "").lower()
        if not (mime.startswith("image/") or mime == "application/pdf"
                or name.endswith((".pdf", ".jpg", ".jpeg", ".png",
                                  ".webp", ".bmp", ".tiff"))):
            await update.message.reply_text(
                "❌ OCR works on images and PDFs — that file is "
                "neither. Send a photo or a PDF instead.")
            return
        file_ids = [doc.file_id]
    if not file_ids:
        await update.message.reply_text("❌ I couldn't read that file.")
        return
    p = await Progress.send(
        update.message,
        f"🔎 <b>Reading {len(file_ids)} "
        f"image{'s' if len(file_ids) > 1 else ''}…</b>")
    engine = "OCR"
    try:
        texts = []
        for i, fid in enumerate(file_ids):
            if len(file_ids) > 1:
                p.stage(f"📄 Image {i + 1}/{len(file_ids)}")
            tg_file = await context.bot.get_file(
                fid, read_timeout=60, connect_timeout=30)
            if tg_file.file_size and tg_file.file_size > \
                    MAX_DOWNLOAD_MB * 1024 * 1024:
                texts.append(f"[Photo {i + 1}: over the 20 MB limit, skipped]")
                continue
            buf = BytesIO()
            await tg_file.download_to_memory(
                buf, read_timeout=120, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            data = buf.getvalue()
            name = getattr(target.document, "file_name", None) \
                if target.document else f"photo_{i + 1}.jpg"
            is_pdf = (name or "").lower().endswith(".pdf") or (
                target.document is not None and
                (target.document.mime_type or "").lower()
                == "application/pdf")
            text, engine = await asyncio.to_thread(
                _ocr_one, data, name or f"photo_{i + 1}.jpg", lang, is_pdf)
            if len(file_ids) > 1:
                texts.append(f"📄 Photo {i + 1}:\n{text}" if text else
                             f"📄 Photo {i + 1}: (no text found)")
            else:
                texts.append(text)
        combined = "\n\n".join(t for t in texts if t).strip()
        if not combined:
            await update.message.reply_text(
                "🔎 No text found in the image 🙂")
            await p.finish()
            return
        header = f"🔎 <b>OCR Text</b> ({engine})\n\n"
        block = f"<pre>{html.escape(combined)}</pre>"
        if len(header) + len(block) <= 3900:
            await update.message.reply_text(
                header + block, parse_mode="HTML")
            await p.finish()
            return
        await update.message.reply_text(
            header + f"<pre>{html.escape(combined[:500])}…</pre>"
            "\n\nFull text attached as a file below.",
            parse_mode="HTML")
        for attempt in range(2):
            try:
                await update.message.reply_document(
                    document=BytesIO(combined.encode("utf-8")),
                    filename="ocr.txt",
                    caption="🔎 Full OCR text",
                    read_timeout=60, write_timeout=120,
                    connect_timeout=30, pool_timeout=30)
                break
            except TimedOut:
                if attempt == 1:
                    raise
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")


def register(app):
    app.add_handler(CommandHandler("ocr", ocr_cmd))
    app.add_handler(MessageHandler(filters.PHOTO, _collect_photo),
                    group=1)
