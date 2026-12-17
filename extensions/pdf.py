import asyncio
import html
import io
import os
import re
import time
from urllib.parse import quote

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, Update)
from telegram.error import TimedOut
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
    MessageHandler, filters)

from extensions.common import (PersistedDict, Progress,
                               key_file_path, set_collecting)

ILOVE_BASE = "https://api.ilovepdf.com/v1"
ILOVE_HOST = "api.ilovepdf.com"
MAX_FILES = 10
MAX_DOWNLOAD_MB = 20
MAX_SEND = 49 * 1024 * 1024
SESSION_TTL = 10 * 60

# (chat_id, user_id) -> {mode, files, at, msg_id, stage}
_SESSIONS = PersistedDict("pdf_sessions.json")
# menu msg id -> replied PDF, pre-added on Merge/Compress.
_MENU_CONTEXT = PersistedDict("pdf_menu.json")


ILOVE_SETUP = (
    "This needs the free iLoveAPI keys — 2,500 credits/month, no "
    "card. Create a free project at developer.iloveimg.com, then "
    "save TWO files in the bot's api/ folder:\n\n"
    "SECRET key: private owner setup\n"
    "PUBLIC key: private owner setup\n\n"
    "Both from the SAME project. Then restart the bot."
)


def _read_key_file(filename: str) -> str:
    path = key_file_path(filename)
    if not path.exists():
        return ""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except Exception:
        return ""
    tokens = [t for t in re.split(r"\s+", text) if t]
    keyish = [t for t in tokens
              if len(t) >= 20 and re.fullmatch(r"[A-Za-z0-9_.\-]+", t)]
    if keyish:
        return max(keyish, key=len)
    return tokens[0] if tokens else ""


def _ilove_key() -> str:
    key = os.getenv("ILOVEIMG_SECRET_KEY", "").strip()
    if key:
        return key
    return _read_key_file("iloveimg_key.txt")


def _ilove_public_key() -> str:
    key = os.getenv("ILOVEIMG_PUBLIC_KEY", "").strip()
    if key:
        return key
    return _read_key_file("iloveimg_public.txt")


def _key_status() -> str:
    secret = bool(_ilove_key())
    public = bool(_ilove_public_key())
    if secret and public:
        return "both keys found"
    if secret:
        return "secret key found, PUBLIC key missing (private owner setup)"
    if public:
        return "public key found, SECRET key missing (private owner setup)"
    return "no iLoveAPI keys found"


def _ilove_jwt(public_key: str, secret_key: str) -> str:
    import base64
    import hashlib
    import hmac
    import json
    import time

    def b64url(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    now = int(time.time())
    delay = 5400
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {
        "iss": ILOVE_HOST,
        "aud": ILOVE_HOST,
        "iat": now - delay,
        "nbf": now - delay,
        "exp": now + 3600 + delay,
        "jti": public_key,
    }
    h = b64url(json.dumps(header, separators=(",", ":")).encode())
    p = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{h}.{p}".encode()
    sig = hmac.new(secret_key.encode(), signing_input,
                   hashlib.sha256).digest()
    return f"{h}.{p}.{b64url(sig)}"


def _ilove_auth_headers() -> dict:
    secret = _ilove_key()
    public = _ilove_public_key()
    if secret and public:
        return {"Authorization": "Bearer " + _ilove_jwt(public, secret),
                "Accept": "application/json"}
    return {"X-Api-Key": secret}


def _ilovepdf_process(tool: str, files, extra: dict = None) -> bytes:
    import requests
    headers = _ilove_auth_headers()
    key_note = f"({_key_status()}.)"
    try:
        r = requests.get(f"{ILOVE_BASE}/start/{tool}",
                         headers=headers, timeout=30)
    except Exception as e:
        raise RuntimeError(
            "iLovePDF didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 401:
        raise RuntimeError(
            "iLovePDF rejected the API keys at the start step (401). "
            f"{key_note} It needs the SECRET key in "
            "private owner setup AND the PUBLIC key in "
            "private owner setup, both from the SAME project at "
            "developer.iloveimg.com.")
    if r.status_code != 200:
        raise RuntimeError(
            f"iLovePDF returned an error at the start step "
            f"({r.status_code}). Try again.")
    try:
        start = r.json()
        server, task = start["server"], start["task"]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(
            "iLovePDF sent an unexpected reply. Try again.") from e
    if not re.fullmatch(r"[a-z0-9.-]+\.(ilovepdf|iloveimg)\.com",
                        str(server)):
        raise RuntimeError("iLovePDF sent an unexpected reply. Try again.")
    try:
        uploaded = []
        for data, filename in files:
            filename = re.sub(
                r"[^A-Za-z0-9_.-]", "_",
                os.path.basename(str(filename or "file")))[:100] or "file"
            r = requests.post(
                f"https://{server}/v1/upload",
                headers=headers, data={"task": task},
                files={"file": (filename, io.BytesIO(data))}, timeout=300)
            if r.status_code == 401:
                raise RuntimeError(
                    "iLovePDF rejected the API key at the upload step "
                    f"(401). {key_note}")
            r.raise_for_status()
            uploaded.append({
                "server_filename": r.json()["server_filename"],
                "filename": filename})
        body = {"task": task, "tool": tool, "files": uploaded}
        if extra:
            body.update(extra)
        r = requests.post(f"https://{server}/v1/process",
                          headers=headers, json=body, timeout=300)
        if r.status_code == 401:
            raise RuntimeError(
                "iLovePDF rejected the API key at the process step "
                f"(401). {key_note}")
        if r.status_code != 200:
            raise RuntimeError(_ilovepdf_error(r))
        status = r.json().get("status", "")
        if status not in ("TaskSuccess", "TaskSuccessWithWarnings"):
            raise RuntimeError(
                f"iLovePDF couldn't process that file ({status}).")
        with requests.get(
                f"https://{server}/v1/download/{quote(str(task), safe='')}",
                          headers=headers, timeout=300,
                          stream=True) as dl:
            if dl.status_code == 401:
                raise RuntimeError(
                    "iLovePDF rejected the API key at the download "
                    f"step (401). {key_note}")
            dl.raise_for_status()
            chunks, total = [], 0
            for chunk in dl.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_SEND:
                    raise RuntimeError(
                        "The result is over 50 MB — Telegram bots "
                        "can't send files that big.")
                chunks.append(chunk)
            return b"".join(chunks)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"iLovePDF failed: {e}") from e


def _ilovepdf_error(r) -> str:
    try:
        msg = r.json().get("message", "")
    except ValueError:
        msg = ""
    if r.status_code == 402:
        return ("iLovePDF credits ran out — the free plan gives "
                "2,500 credits a month.")
    if r.status_code == 429:
        return "iLovePDF rate limit — wait a bit and try again."
    if r.status_code == 401:
        return ("iLovePDF rejected the API keys (401). Make sure "
                "private owner setup holds the SECRET key and "
                "private owner setup holds the PUBLIC key, both "
                "from the SAME project at developer.iloveimg.com — "
                "not keys from different projects, and not a "
                "regenerated key saved in only one file.")
    return (f"iLovePDF returned an error ({r.status_code}). "
            f"{msg}".strip())


def _pillow_images_to_pdf(datas: list) -> bytes:
    from PIL import Image
    imgs = []
    for d in datas:
        im = Image.open(io.BytesIO(d))
        if max(im.size) > 3500:
            im.thumbnail((3500, 3500))
        page = im.convert("RGB")
        if max(page.size) > 4000:
            page.thumbnail((4000, 4000))
        imgs.append(page)
    out = io.BytesIO()
    imgs[0].save(out, format="PDF", save_all=True,
                 append_images=imgs[1:])
    return out.getvalue()


def _pypdf_merge(datas: list) -> bytes:
    from pypdf import PdfWriter
    writer = PdfWriter()
    for d in datas:
        writer.append(io.BytesIO(d))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _imagepdf_extra() -> dict:
    return {"orientation": "portrait", "pagesize": "fit",
            "margin": 0, "merge_after": True}


def _images_to_pdf(datas: list, names: list):
    warning = None
    if _ilove_key():
        try:
            return _ilovepdf_process(
                "imagepdf", list(zip(datas, names)),
                _imagepdf_extra()), "iLovePDF", None
        except RuntimeError as e:
            warning = str(e)
    try:
        return _pillow_images_to_pdf(datas), \
            "Pillow (local)", warning
    except ImportError:
        if warning:
            raise RuntimeError(warning)
        raise RuntimeError(
            "No iLovePDF key and Pillow isn't installed, so I can't "
            "make a PDF from images.\n\n" + ILOVE_SETUP +
            "\nOr in Termux: pkg install python-pillow")
    except Exception as e:
        raise RuntimeError(
            "One of those images couldn't be read — it may be "
            f"corrupt or an unsupported format. ({e})")


def _merge_pdfs(datas: list, names: list):
    warning = None
    if _ilove_key():
        try:
            return _ilovepdf_process(
                "merge", list(zip(datas, names))), "iLovePDF", None
        except RuntimeError as e:
            warning = str(e)
    try:
        return _pypdf_merge(datas), "pypdf (local)", warning
    except ImportError:
        if warning:
            raise RuntimeError(warning)
        raise RuntimeError(
            "No iLovePDF key and pypdf isn't installed, so I can't "
            "merge PDFs.\n\n" + ILOVE_SETUP +
            "\nOr in Termux: pip install pypdf")
    except Exception as e:
        raise RuntimeError(
            "One of those PDFs couldn't be merged — it may be "
            f"corrupt or password-protected. ({e})")


def _pypdf_compress(data: bytes) -> bytes:
    from pypdf import PdfWriter
    writer = PdfWriter(clone_from=io.BytesIO(data))
    for page in writer.pages:
        page.compress_content_streams()
    try:
        writer.compress_identical_objects(
            remove_duplicates=True, remove_orphans=True)
    except Exception:
        try:
            writer.compress_identical_objects(
                remove_identicals=True, remove_orphans=True)
        except Exception:
            pass
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def _compress_pdf(data: bytes, name: str):
    warning = None
    if _ilove_key():
        try:
            return _ilovepdf_process(
                "compress", [(data, name)],
                {"compression_level": "recommended"}), "iLovePDF"
        except RuntimeError as e:
            warning = str(e)
    try:
        return _pypdf_compress(data), "pypdf (local)"
    except ImportError:
        if warning:
            raise RuntimeError(warning)
        raise RuntimeError(
            "No iLovePDF key and pypdf isn't installed, so I can't "
            "compress PDFs.\n\n" + ILOVE_SETUP +
            "\nOr in Termux: pip install pypdf")
    except Exception as e:
        raise RuntimeError(
            "That PDF couldn't be compressed — it may be corrupt "
            f"or password-protected. ({e})")


def _menu_text() -> str:
    return (
        "📄 <b>PDF Tools</b>\n\n"
        "Pick a tool — or just send images.\n\n"
        "🖼️ Image to PDF: combine images into one PDF\n"
        "📑 Merge PDF: join PDFs into one\n"
        "🗜️ Compress PDF: shrink a PDF's file size"
    )


def _menu_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Image to PDF", callback_data="pdf:img"),
         InlineKeyboardButton("Merge PDF", callback_data="pdf:merge")],
        [InlineKeyboardButton("Compress PDF",
                              callback_data="pdf:compress")],
        [InlineKeyboardButton("🗑️ Cancel", callback_data="pdf:cancel")],
    ])


def _collect_text(sess: dict) -> str:
    mode = sess["mode"]
    n = len(sess["files"])
    title = {"images": "🖼️ Image to PDF",
             "merge": "📑 Merge PDF",
             "compress": "🗜️ Compress PDF"}.get(mode, "📄 PDF")
    if n == 0:
        hint = {"images": "Send one or more images — single files "
                          "or an album.",
                "merge": "Send the PDFs to join — up to 10.",
                "compress": "Send the PDF to shrink."}.get(mode, "")
        return f"<b>{title}</b>\n\n{hint}"
    noun = {"images": "image" if n == 1 else "images",
            "merge": "PDF" if n == 1 else "PDFs",
            "compress": "PDF"}.get(mode, "files")
    return (f"<b>{title}</b>\n\n"
            f"📎 Collected: {n} {noun}\n\n"
            "Send more now — it will process automatically.")


def _collect_keyboard(sess: dict):
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        "🗑️ Cancel", callback_data="pdf:cancel")]])


def _session_key(update: Update):
    return (update.effective_chat.id, update.effective_user.id)


def _valid_session(sess):
    return (isinstance(sess, dict)
            and isinstance(sess.get("at"), (int, float))
            and sess.get("mode") in ("images", "merge", "compress")
            and isinstance(sess.get("files"), list)
            and all(isinstance(f, (list, tuple)) and len(f) == 2
                    for f in sess["files"]))


def _get_session(update: Update):
    sess = _SESSIONS.get(_session_key(update))
    if sess is not None and (not _valid_session(sess)
                             or time.time() - sess["at"] > SESSION_TTL):
        _drop_session(update)
        return None
    if sess is not None and sess.get("stage") == "options":
        sess["stage"] = "collect"
    return sess


def _drop_session(update: Update):
    key = _session_key(update)
    _SESSIONS.pop(key, None)
    set_collecting(key, False)


def _new_session(update, mode: str, initial=None):
    sess = {"mode": mode, "files": [initial] if initial else [],
            "at": time.time(), "msg_id": None, "stage": "collect"}
    for k in [k for k, v in list(_SESSIONS.items())
              if not _valid_session(v)
              or time.time() - v["at"] > SESSION_TTL]:
        _SESSIONS.pop(k, None)
        set_collecting(k, False)
    while len(_SESSIONS) >= 500:
        old = next(iter(_SESSIONS))
        _SESSIONS.pop(old, None)
        set_collecting(old, False)
    _SESSIONS[_session_key(update)] = sess
    set_collecting(_session_key(update), True)
    # PersistedDict stores a tracked copy; return that copy so
    # stage/msg_id mutations actually persist. Returning the
    # original lost them: every tap sent a new message and
    # stale menus kept live Cancel buttons.
    return _SESSIONS[_session_key(update)]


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
        buf, read_timeout=300, write_timeout=60,
        connect_timeout=30, pool_timeout=30)
    return buf.getvalue()


async def _show_collect(update, context, sess: dict, query=None):
    text = _collect_text(sess)
    kb = _collect_keyboard(sess)
    msg_id = sess.get("msg_id")
    if query is not None:
        try:
            await query.edit_message_text(
                text, reply_markup=kb, parse_mode="HTML")
            sess["msg_id"] = query.message.message_id
            return
        except Exception as e:
            if "not modified" in str(e).lower():
                return
    elif msg_id:
        try:
            await context.bot.edit_message_text(
                text, chat_id=update.effective_chat.id,
                message_id=msg_id, reply_markup=kb,
                parse_mode="HTML")
            return
        except Exception as e:
            if "not modified" in str(e).lower():
                return
    # Edit truly failed: delete the old menu first so a fresh
    # message never duplicates it, then send.
    if msg_id:
        try:
            await context.bot.delete_message(
                chat_id=update.effective_chat.id, message_id=msg_id)
        except Exception:
            pass
    sent = await update.effective_message.reply_text(
        text, reply_markup=kb, parse_mode="HTML")
    sess["msg_id"] = sent.message_id


async def pdf_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        me = context.bot.username or "Mars Ai Assistant"
        await update.message.reply_text(
            "📄 PDF tools work in private chat — "
            f'<a href="https://t.me/{html.escape(me, quote=True)}">'
            "message me here</a> and use /pdf 🙂",
            parse_mode="HTML")
        return
    # Fresh /pdf always starts clean; a leftover session would
    # otherwise swallow files sent for the new menu.
    _drop_session(update)
    msg = update.message
    target = msg.reply_to_message
    photo_src = msg if msg.photo else target
    if photo_src is not None and photo_src.photo:
        if photo_src.photo[-1].file_size and \
                photo_src.photo[-1].file_size > MAX_DOWNLOAD_MB * 1024 * 1024:
            await msg.reply_text(
                "❌ That image is over 20 MB — Telegram bots can't "
                "download files that big.")
            return
        sess = _new_session(
            update, "images",
            (photo_src.photo[-1].file_id, "image.jpg"))
        await _show_collect(update, context, sess)
        _schedule_auto(update, context)
        return
    doc_src = msg if msg.document else target
    if doc_src is not None and doc_src.document and \
            (doc_src.document.file_name or "").lower().endswith(".pdf"):
        if doc_src.document.file_size and \
                doc_src.document.file_size > MAX_DOWNLOAD_MB * 1024 * 1024:
            await msg.reply_text(
                "❌ That PDF is over 20 MB — Telegram bots can't "
                "download files that big.")
            return
        target = doc_src
        sent = await msg.reply_text(
            "📄 What should I do with this PDF?",
            reply_markup=_menu_keyboard())
        now = time.time()
        for k in [k for k, v in list(_MENU_CONTEXT.items())
                  if not isinstance(v, (list, tuple)) or len(v) != 3
                  or not isinstance(v[2], (int, float))
                  or now - v[2] > SESSION_TTL]:
            _MENU_CONTEXT.pop(k, None)
        while len(_MENU_CONTEXT) >= 100:
            _MENU_CONTEXT.pop(next(iter(_MENU_CONTEXT)), None)
        _MENU_CONTEXT[(update.effective_chat.id, sent.message_id)] = (
            target.document.file_id,
            target.document.file_name or "file.pdf", now)
        return
    sess = _new_session(update, "images")
    sent = await msg.reply_text(_menu_text(),
                                reply_markup=_menu_keyboard(),
                                parse_mode="HTML")
    sess["msg_id"] = sent.message_id


async def _collect_file(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.effective_chat.type != "private":
        return
    sess = _get_session(update)
    if not sess or sess.get("stage") != "collect":
        return
    msg = update.message
    if not msg or msg.text:
        return
    entry = None
    if sess["mode"] == "images" and msg.photo:
        entry = (msg.photo[-1].file_id, "image.jpg")
    elif sess["mode"] == "images" and msg.document and \
            (msg.document.mime_type or "").startswith("image/"):
        entry = (msg.document.file_id,
                 msg.document.file_name or "image.jpg")
    elif sess["mode"] in ("merge", "compress") and msg.document and \
            (msg.document.file_name or "").lower().endswith(".pdf"):
        entry = (msg.document.file_id,
                 msg.document.file_name or "file.pdf")
    if not entry:
        # Wrong type: tell user once, don't silently ignore.
        if not msg.media_group_id and (msg.photo or msg.document):
            want = "images" if sess["mode"] == "images" else "PDF files"
            await msg.reply_text(
                f"This tool collects {want} — send {want}, or tap "
                "Cancel to start over 🙂")
        return
    fsize = (msg.photo[-1].file_size if msg.photo
             else msg.document.file_size if msg.document else None)
    if fsize and fsize > MAX_DOWNLOAD_MB * 1024 * 1024:
        await msg.reply_text(
            "❌ That file is over 20 MB — Telegram bots can't "
            "download files that big, so I skipped it.")
        return
    if sess["mode"] == "compress" and sess["files"]:
        await msg.reply_text(
            "Compress takes one PDF — processing it now 🙂")
        return
    if len(sess["files"]) >= MAX_FILES:
        await msg.reply_text(
            f"That's {MAX_FILES} files — processing now 🙂")
        return
    sess["files"].append(entry)
    sess["at"] = time.time()
    if not msg.media_group_id:
        await _show_collect(update, context, sess)
    _schedule_auto(update, context)


_AUTO_TASKS = {}


def _schedule_auto(update, context, delay=2.0):
    key = _session_key(update)
    old = _AUTO_TASKS.pop(key, None)
    if old and not old.done():
        old.cancel()
    sess = _SESSIONS.get(key)
    if sess and len(sess.get("files", [])) >= MAX_FILES:
        delay = 0.2
    if sess and sess.get("mode") == "compress":
        delay = min(delay, 0.5)
    _AUTO_TASKS[key] = asyncio.create_task(
        _auto_process(update, context, key, delay))


async def _auto_process(update, context, key, delay):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        return
    _AUTO_TASKS.pop(key, None)
    sess = _SESSIONS.get(key)
    if sess and _valid_session(sess) \
            and sess.get("stage") == "collect" and sess["files"]:
        await _show_collect(update, context, sess)
        await _process(update, context, sess)


async def pdf_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    action = parts[1] if len(parts) > 1 else ""
    sess0 = _get_session(update)
    if sess0 and sess0.get("stage") == "processing":
        try:
            await q.answer("Already processing — one moment 🙂",
                           show_alert=True)
        except Exception:
            pass
        return
    try:
        await q.answer()
    except Exception:
        pass
    # Buttons on an old PDF message must not cancel/reset
    # the live session.
    if (sess0 and sess0.get("msg_id")
            and q.message is not None
            and q.message.message_id != sess0["msg_id"]):
        try:
            await q.edit_message_text(
                "That PDF menu expired — use the latest one, "
                "or run /pdf again 🙂")
        except Exception:
            pass
        return
    if action == "cancel":
        task = _AUTO_TASKS.pop(_session_key(update), None)
        if task and not task.done():
            task.cancel()
        _drop_session(update)
        try:
            await q.edit_message_text("❌ Cancelled.")
        except Exception:
            pass
        return
    if action in ("img", "merge", "compress"):
        mode = {"img": "images", "merge": "merge",
                "compress": "compress"}[action]
        initial = None
        ctx = _MENU_CONTEXT.pop(
            (update.effective_chat.id, q.message.message_id), None)
        if ctx and mode in ("merge", "compress"):
            initial = (ctx[0], ctx[1])
        sess = _new_session(update, mode, initial)
        sess["msg_id"] = q.message.message_id
        await _show_collect(update, context, sess, query=q)
        if initial:
            _schedule_auto(update, context,
                           delay=0.5 if mode == "compress" else 8.0)
        return
    if action != "done":
        return
    sess = _get_session(update)
    if not sess or not sess["files"]:
        try:
            await q.edit_message_text(
                "Nothing to process yet — send the files first, or "
                "run /pdf again 🙂")
        except Exception:
            pass
        return
    await _process(update, context, sess, query=q)


async def _process(update, context, sess, query=None):
    mode = sess["mode"]
    files = list(sess["files"])
    sess["stage"] = "processing"
    set_collecting(_session_key(update), False)
    anchor = query.message if query is not None else update.effective_message
    p = Progress(
        anchor,
        f"📄 <b>Processing {len(files)} "
        f"file{'s' if len(files) > 1 else ''}…</b>")
    await p.start()
    try:
        datas = []
        names = []
        total_in = 0
        for i, (fid, name) in enumerate(files):
            p.stage(f"⬇️ File {i + 1}/{len(files)}: "
                    f"<code>{html.escape(name)}</code>")
            data = await _download_file(context, fid)
            total_in += len(data)
            if total_in > 120 * 1024 * 1024:
                raise RuntimeError(
                    "Those files add up to over 120 MB — too much "
                    "for the bot to hold at once. Split them into "
                    "smaller batches.")
            datas.append(data)
            names.append(name)
        warning = None
        p.stage({"images": "🖼️ Building PDF…",
                 "merge": "📑 Merging PDFs…",
                 "compress": "🗜️ Compressing PDF…"}.get(
                     mode, "🔄 Working…"))
        if mode == "images":
            out, engine, warning = await asyncio.to_thread(
                _images_to_pdf, datas, names)
            out_name = "document.pdf"
            note = ("🖼️ <b>Image to PDF</b>\n\n"
                    f"Images: {len(files)}\n"
                    f"Engine: {engine}\n"
                    f"File: <code>{out_name}</code>")
            if warning:
                note += ("\n\n⚠️ iLovePDF didn't work — used the "
                         "local engine. Check both key files are "
                         "from the same project.")
        elif mode == "merge":
            out, engine, warning = await asyncio.to_thread(
                _merge_pdfs, datas, names)
            out_name = "merged.pdf"
            note = ("📑 <b>Merged PDF</b>\n\n"
                    f"PDFs: {len(files)}\n"
                    f"Engine: {engine}\n"
                    f"File: <code>{out_name}</code>")
            if warning:
                note += ("\n\n⚠️ iLovePDF didn't work — used the "
                         "local engine. Check both key files are "
                         "from the same project.")
        else:
            before = len(datas[0])
            out, engine = await asyncio.to_thread(
                _compress_pdf, datas[0], names[0])
            after = len(out)
            pct = max(0, round(100 * (1 - after / before))) if before else 0
            out_name = "compressed.pdf"
            if after >= before:
                # Compression grew it; send original.
                out, after = datas[0], before
                note = ("🗜️ <b>Compress PDF</b>\n\n"
                        f"Size: {before // 1024} KB\n"
                        "Already as small as it gets — sent the "
                        "original.\n"
                        f"File: <code>{out_name}</code>")
            else:
                note = ("🗜️ <b>Compressed PDF</b>\n\n"
                        f"Before: {before // 1024} KB\n"
                        f"After: {after // 1024} KB\n"
                        f"Saved: {pct}%\n"
                        f"Engine: {engine}\n"
                        f"File: <code>{out_name}</code>")
        if len(out) > MAX_SEND:
            raise RuntimeError(
                "The result is over 50 MB — Telegram bots can't "
                "send files that big. Split it into smaller batches.")
        p.stage("📤 Sending…")
        for attempt in range(2):
            try:
                await context.bot.send_document(
                    chat_id=update.effective_chat.id,
                    document=io.BytesIO(out), filename=out_name,
                    caption=note, parse_mode="HTML",
                    read_timeout=120, write_timeout=300,
                    connect_timeout=30, pool_timeout=30)
                break
            except TimedOut:
                if attempt == 1:
                    raise RuntimeError(
                        "Timed out sending the PDF — the connection "
                        "is too slow right now. Try again when your "
                        "data is faster.")
        await p.finish()
        if sess.get("msg_id"):
            try:
                await context.bot.delete_message(
                    chat_id=update.effective_chat.id,
                    message_id=sess["msg_id"])
            except Exception:
                pass
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")
    finally:
        _drop_session(update)


def register(app):
    app.add_handler(CommandHandler("pdf", pdf_cmd))
    # Own group: PTB runs only the first matching handler per
    # group, and ocr.py's album collector (group 1, registered
    # first alphabetically) silently swallowed every photo, so
    # album photos never reached this collector and no
    # Generate button appeared.
    app.add_handler(MessageHandler(
        filters.PHOTO | filters.Document.ALL, _collect_file), group=2)
    app.add_handler(CallbackQueryHandler(pdf_callback, pattern="^pdf:"))
