import asyncio
import html
import io
import logging
import re
import time

from telegram.error import BadRequest, TimedOut
from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto,
    Update)
from telegram.ext import (
    ApplicationHandlerStop, CallbackQueryHandler, CommandHandler,
    ContextTypes, MessageHandler, filters)

from extensions.common import PersistedDict

MAX_CONTENT = 2000
MAX_DOWNLOAD_MB = 20
SESSION_TTL = 10 * 60
SIZES = ["S", "M", "L"]
SIZE_PX = {"S": 512, "M": 1024, "L": 2048}
STYLES = ["square", "rounded", "dots"]
STYLE_LABEL = {"square": "Square", "rounded": "Rounded",
               "dots": "Dots"}

_SESSIONS = PersistedDict("qrcode_sessions.json")
logger = logging.getLogger(__name__)


def _escape_wifi(text: str) -> str:
    return re.sub(r"([;,:\"\\])", r"\\\1", text)


def _wifi_content(args: list):
    if len(args) < 2:
        return None
    ssid, password = args[1], args[2] if len(args) > 2 else ""
    auth = args[3].upper() if len(args) > 3 else (
        "WPA" if password else "NOPASS")
    if auth not in ("WPA", "WEP", "NOPASS"):
        auth = "WPA" if password else "NOPASS"
    if auth == "NOPASS":
        # Standard form: lowercase 'nopass', no password field.
        return f"WIFI:T:nopass;S:{_escape_wifi(ssid)};;"
    return (f"WIFI:T:{auth};S:{_escape_wifi(ssid)};"
            f"P:{_escape_wifi(password)};;")


def _caption(content: str) -> str:
    if content.startswith("WIFI:T:"):
        m = re.search(r"S:((?:\\.|[^;])*)", content)
        ssid = m.group(1).replace("\\;", ";") if m else ""
        if ssid:
            return ("📷 <b>WiFi QR Code</b>\n\n"
                    f"Network: <code>{html.escape(ssid)}</code>")
        return "📷 <b>WiFi QR Code</b>"
    shown = content[:200] + ("…" if len(content) > 200 else "")
    return ("📷 <b>QR Code</b>\n\n"
            f"Content: <code>{html.escape(shown)}</code>")


def _keyboard(sess: dict):
    size = sess.get("size", "M")
    style = sess.get("style", "square")
    if style not in STYLE_LABEL:
        style = "square"
    logo = "🖼️ Logo ✓" if sess.get("logo_file_id") else "🖼️ Logo"
    label = "🏷️ Label ✓" if sess.get("label") else "🏷️ Label"
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(f"📏 Size: {size}",
                              callback_data="qr:size"),
         InlineKeyboardButton(
             f"🎨 Style: {STYLE_LABEL[style]}",
             callback_data="qr:style")],
        [InlineKeyboardButton(logo, callback_data="qr:logo"),
         InlineKeyboardButton(label, callback_data="qr:label")],
    ])


def _load_font(size: int):
    from PIL import ImageFont
    for path in ("/usr/share/fonts/truetype/dejavu/"
                 "DejaVuSans-Bold.ttf",
                 "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                 "/system/fonts/Roboto-Bold.ttf",
                 "/system/fonts/DroidSans-Bold.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except Exception:
            continue
    return ImageFont.load_default()


def _make_qr(content: str, size: str = "M", style: str = "square",
             logo_bytes: bytes = None, label: str = None) -> bytes:
    import qrcode
    from qrcode.image.styledpil import StyledPilImage
    from qrcode.image.styles.moduledrawers import (
        CircleModuleDrawer, RoundedModuleDrawer, SquareModuleDrawer)
    from qrcode.image.styles.colormasks import SolidFillColorMask
    from PIL import Image, ImageDraw

    ec = (qrcode.constants.ERROR_CORRECT_H if logo_bytes else
          qrcode.constants.ERROR_CORRECT_M)
    drawers = {"square": SquareModuleDrawer(),
               "rounded": RoundedModuleDrawer(),
               "dots": CircleModuleDrawer()}
    # First pass box_size 1 just counts modules.
    probe = qrcode.QRCode(error_correction=ec, box_size=1, border=2)
    probe.add_data(content)
    probe.make(fit=True)
    modules = len(probe.modules)
    box = max(1, SIZE_PX.get(size, 1024) // (modules + 4))
    qr = qrcode.QRCode(error_correction=ec, box_size=box, border=2)
    qr.add_data(content)
    qr.make(fit=True)
    img = qr.make_image(
        image_factory=StyledPilImage,
        module_drawer=drawers.get(style, SquareModuleDrawer()),
        color_mask=SolidFillColorMask(
            back_color=(255, 255, 255), front_color=(0, 0, 0)),
    ).convert("RGB")

    if logo_bytes:
        logo = Image.open(io.BytesIO(logo_bytes))
        if logo.width * logo.height > 40_000_000:
            raise ValueError("logo image is too large")
        logo = logo.convert("RGBA")
        tile_w = img.width // 5
        logo.thumbnail((tile_w, tile_w))
        pad = max(6, tile_w // 12)
        tile = Image.new(
            "RGBA",
            (logo.width + 2 * pad, logo.height + 2 * pad),
            (255, 255, 255, 255))
        mask = Image.new(
            "L", tile.size, 0)
        ImageDraw.Draw(mask).rounded_rectangle(
            [0, 0, tile.width - 1, tile.height - 1],
            radius=pad * 2, fill=255)
        tile.paste(logo, (pad, pad), logo)
        img.paste(tile, ((img.width - tile.width) // 2,
                         (img.height - tile.height) // 2), mask)

    if label:
        strip = max(40, img.height // 9)
        canvas = Image.new(
            "RGB", (img.width, img.height + strip), "white")
        canvas.paste(img, (0, 0))
        draw = ImageDraw.Draw(canvas)
        font_size = int(strip * 0.55)
        font = _load_font(font_size)
        while font_size > 12:
            bbox = draw.textbbox((0, 0), label, font=font)
            if bbox[2] - bbox[0] <= img.width - 20:
                break
            font_size -= 2
            font = _load_font(font_size)
        bbox = draw.textbbox((0, 0), label, font=font)
        draw.text(((img.width - (bbox[2] - bbox[0])) // 2 - bbox[0],
                   img.height + (strip - (bbox[3] - bbox[1])) // 2
                   - bbox[1]),
                  label, font=font, fill=(0, 0, 0))
        img = canvas

    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _session_key(update: Update):
    chat, user = update.effective_chat, update.effective_user
    if not chat or not user:
        return None
    return (chat.id, user.id)


def _get_session(update: Update):
    key = _session_key(update)
    if key is None:
        return None
    sess = _SESSIONS.get(key)
    if sess and time.time() - sess.get("at", 0) > SESSION_TTL:
        _SESSIONS.pop(key, None)
        return None
    return sess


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
        buf, read_timeout=120, connect_timeout=30)
    return buf.getvalue()


async def _render(sess: dict, context) -> bytes:
    logo = None
    if sess.get("logo_file_id"):
        logo = await _download_file(context, sess["logo_file_id"])
    return await asyncio.to_thread(
        _make_qr, sess["content"], sess.get("size", "M"),
        sess.get("style", "square"), logo, sess.get("label"))


async def _edit_qr(update, context, sess: dict):
    png = await _render(sess, context)
    media = InputMediaPhoto(
        media=io.BytesIO(png), caption=_caption(sess["content"]),
        parse_mode="HTML")
    try:
        await context.bot.edit_message_media(
            chat_id=update.effective_chat.id,
            message_id=sess["msg_id"], media=media,
            reply_markup=_keyboard(sess),
            read_timeout=60, write_timeout=120,
            connect_timeout=30, pool_timeout=30)
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return  # double-tap: same QR already showing
        logger.warning("qr edit failed: %s", e)
        raise
    except TimedOut:
        # One retry; PNG already rendered.
        await context.bot.edit_message_media(
            chat_id=update.effective_chat.id,
            message_id=sess["msg_id"], media=InputMediaPhoto(
                media=io.BytesIO(png),
                caption=_caption(sess["content"]),
                parse_mode="HTML"),
            reply_markup=_keyboard(sess),
            read_timeout=60, write_timeout=120,
            connect_timeout=30, pool_timeout=30)


async def _send_qr(update, sess: dict, context):
    png = await _render(sess, context)
    for attempt in range(2):
        try:
            sent = await update.effective_message.reply_photo(
                photo=io.BytesIO(png), caption=_caption(sess["content"]),
                parse_mode="HTML", reply_markup=_keyboard(sess),
                read_timeout=60, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            break
        except TimedOut:
            if attempt == 1:
                raise
    sess["msg_id"] = sent.message_id
    return sent


async def qr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or _session_key(update) is None:
        return
    content = None
    if context.args and context.args[0].lower() == "wifi":
        content = _wifi_content(context.args)
        if content is None:
            await msg.reply_text(
                "📷 <b>WiFi QR Code</b>\n\n"
                "Usage: <code>/qr wifi &lt;ssid&gt; [password] "
                "[WPA|WEP|nopass]</code>\n"
                "Example: <code>/qr wifi MyWiFi secret123</code>",
                parse_mode="HTML")
            return
    elif context.args:
        content = " ".join(context.args)
    elif msg.reply_to_message and (
            msg.reply_to_message.text or msg.reply_to_message.caption):
        content = (msg.reply_to_message.text or
                   msg.reply_to_message.caption)
    if content is not None and len(content) > MAX_CONTENT:
        await msg.reply_text(
            "That text is too long for a QR code — keep it under "
            "2,000 characters 🙂")
        return
    _now = time.time()
    for _k in [k for k, v in _SESSIONS.items()
               if _now - v.get("at", 0) > SESSION_TTL]:
        _SESSIONS.pop(_k, None)
    # Cap abandoned sessions.
    while len(_SESSIONS) >= 200:
        _SESSIONS.pop(next(iter(_SESSIONS)), None)
    _SESSIONS[_session_key(update)] = {
        "content": content, "size": "M", "style": "square",
        "logo_file_id": None, "label": None, "msg_id": None,
        "awaiting": None, "at": time.time()}
    # PersistedDict stores a tracked copy: mutate that, not a local.
    sess = _SESSIONS[_session_key(update)]
    if content is None:
        sess["awaiting"] = "content"
        await msg.reply_text(
            "📷 <b>QR Code Maker</b>\n\n"
            "Send me the text, link, WiFi details or email to "
            "turn into a QR code.\n\n"
            "Tip: <code>/qr wifi MyWiFi password</code> makes a "
            "WiFi QR. Size, style, logo and label are adjustable "
            "under the code.",
            parse_mode="HTML")
        return
    try:
        await _send_qr(update, sess, context)
    except Exception as e:
        _SESSIONS.pop(_session_key(update), None)
        await msg.reply_text(
                "❌ Couldn't create that QR code — the text may be "
                "too long or dense for a QR. Try something shorter."
                if "too" in str(e).lower() or "overflow" in str(e).lower()
                else f"❌ Couldn't create QR code: {e}")


async def _collect_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sess = _get_session(update)
    if not sess:
        return
    msg = update.message
    if not msg or not msg.text or msg.text.startswith("/"):
        return
    waiting = sess.get("awaiting")
    if waiting == "content":
        content = msg.text.strip()
        if not content:
            await msg.reply_text("Send some text for the QR code 🙂")
            raise ApplicationHandlerStop
        if len(content) > MAX_CONTENT:
            await msg.reply_text(
                "That text is too long for a QR code — keep it "
                "under 2,000 characters 🙂")
            raise ApplicationHandlerStop
        sess["content"] = content
        sess["awaiting"] = None
        sess["at"] = time.time()
        try:
            await _send_qr(update, sess, context)
        except Exception as e:
            await msg.reply_text(
                "❌ Couldn't create that QR code — the text may be "
                "too long or dense for a QR. Try something shorter."
                if "too" in str(e).lower() or "overflow" in str(e).lower()
                else f"❌ Couldn't create QR code: {e}")
        raise ApplicationHandlerStop
    elif waiting == "label":
        label = re.sub(r"\s+", " ", msg.text.strip())[:60]
        if not label:
            await msg.reply_text("Send a valid label 🙂")
            raise ApplicationHandlerStop
        sess["label"] = label
        sess["awaiting"] = None
        sess["at"] = time.time()
        try:
            await _edit_qr(update, context, sess)
        except Exception as e:
            await msg.reply_text(
                f"❌ Couldn't update the QR: {e}")
        raise ApplicationHandlerStop


async def _collect_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sess = _get_session(update)
    if not sess or sess.get("awaiting") != "logo":
        return
    msg = update.message
    if not msg or not msg.photo:
        return
    sess["logo_file_id"] = msg.photo[-1].file_id
    sess["awaiting"] = None
    sess["at"] = time.time()
    try:
        await _edit_qr(update, context, sess)
    except Exception as e:
        await msg.reply_text(f"❌ Couldn't update the QR: {e}")
    # Photo was a logo; claim it from other photo handlers.
    raise ApplicationHandlerStop


async def qr_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    action = (q.data or "").split(":")[1] if ":" in (q.data or "") else ""
    try:
        await q.answer()
    except Exception:
        pass
    sess = _get_session(update)
    if sess and sess.get("msg_id") and q.message \
            and sess["msg_id"] != q.message.message_id:
        await q.answer("That QR belongs to a newer /qr — "
                       "use its buttons 🙂", show_alert=True)
        return
    if not sess or not sess.get("content"):
        try:
            await q.edit_message_caption("That QR expired — run "
                                         "/qr again 🙂")
        except Exception:
            pass
        return
    sess["at"] = time.time()
    if action in ("size", "style", "unlogo"):
        if action == "size":
            cur = SIZES.index(sess["size"]) \
                if sess.get("size") in SIZES else 1
            sess["size"] = SIZES[(cur + 1) % len(SIZES)]
        elif action == "style":
            cur = STYLES.index(sess["style"]) \
                if sess.get("style") in STYLES else 0
            sess["style"] = STYLES[(cur + 1) % len(STYLES)]
        else:
            sess["logo_file_id"] = None
            sess["awaiting"] = None
        try:
            await _edit_qr(update, context, sess)
        except Exception as e:
            logger.warning("qr %s update failed: %s", action, e)
            # Already answered; second answer rejected, message instead.
            try:
                await q.message.reply_text(
                    "Couldn't update the QR — try again.")
            except Exception:
                pass
    elif action == "logo":
        sess["awaiting"] = "logo"
        rows = []
        if sess.get("logo_file_id"):
            rows.append([InlineKeyboardButton(
                "🗑️ Remove logo", callback_data="qr:unlogo")])
        rows.append([InlineKeyboardButton(
            "« Back", callback_data="qr:back")])
        try:
            await q.edit_message_caption(
                "🖼️ Send me the logo image (PNG/JPG) — I'll place "
                "it in the centre of the QR.",
                reply_markup=InlineKeyboardMarkup(rows))
        except Exception:
            pass
    elif action == "label":
        sess["awaiting"] = "label"
        try:
            await q.edit_message_caption(
                "🏷️ Send the label text — I'll draw it under the "
                "QR.",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton(
                        "« Back", callback_data="qr:back")]]))
        except Exception:
            pass
    elif action == "back":
        sess["awaiting"] = None
        try:
            await q.edit_message_caption(
                _caption(sess["content"]), parse_mode="HTML",
                reply_markup=_keyboard(sess))
        except Exception:
            pass


class _AwaitingQrText(filters.MessageFilter):

    def filter(self, message):
        if not message or not message.text \
                or message.text.startswith("/"):
            return False
        chat = message.chat
        user = message.from_user
        if not chat or not user:
            return False
        sess = _SESSIONS.get((chat.id, user.id))
        if not sess or sess.get("awaiting") not in (
                "content", "label"):
            return False
        return time.time() - sess.get("at", 0) <= SESSION_TTL


def register(app):
    app.add_handler(CommandHandler("qr", qr_cmd))
    # Group 0, only when QR text awaited; else downloader catch-all.
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _AwaitingQrText(),
        _collect_text))
    app.add_handler(MessageHandler(filters.PHOTO, _collect_photo),
                    group=4)  # own group: collectors must not shadow each other
    app.add_handler(CallbackQueryHandler(qr_callback, pattern="^qr:"))
