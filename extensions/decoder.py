import base64
import codecs
import html
from urllib.parse import quote, unquote

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

MAX_INPUT = 500
MAX_FIELD = 200


def _truncate(value: str) -> str:
    if len(value) > MAX_FIELD:
        return value[:MAX_FIELD] + "…"
    return value


def _encodings(text: str):
    b = text.encode("utf-8")
    return [
        ("Base64", base64.b64encode(b).decode()),
        ("Base32", base64.b32encode(b).decode()),
        ("Base85", base64.b85encode(b).decode()),
        ("ASCII85", base64.a85encode(b).decode()),
        ("Hex", b.hex()),
        ("Octal", " ".join(format(c, "03o") for c in b)),
        ("Binary", " ".join(format(c, "08b") for c in b)),
        # Astral chars (emoji) need the 8-digit \U form.
        ("Unicode", "".join(
            f"\\u{ord(ch):04x}" if ord(ch) <= 0xFFFF
            else f"\\U{ord(ch):08x}" for ch in text)),
        ("ROT13", codecs.encode(text, "rot_13")),
        ("URL", quote(text)),
    ]


def _printable(s: str) -> bool:
    # Unicode-aware: decoded Bangla text is printable too.
    return bool(s) and all(
        c.isprintable() or c in "\n\r\t" for c in s)


def _try_decodes(text: str):
    s = text.strip()
    found = []
    try:
        raw = base64.b64decode(s + "=" * (-len(s) % 4),
                               validate=True)
        dec = raw.decode("utf-8")
        # Canonical re-encode: plain words that merely parse as
        # Base64 must not be reported as decoded text.
        if base64.b64encode(raw).decode().rstrip("=") != s.rstrip("="):
            raise ValueError
        if dec != s and _printable(dec):
            found.append(("Base64", dec))
    except Exception:
        pass
    try:
        if len(s) >= 4 and len(s) % 2 == 0 and all(
                c in "0123456789abcdefABCDEF" for c in s):
            dec = bytes.fromhex(s).decode("utf-8")
            if dec != s and _printable(dec):
                found.append(("Hex", dec))
    except Exception:
        pass
    try:
        raw = base64.b32decode(s.upper() + "=" * (-len(s) % 8))
        dec = raw.decode("utf-8")
        if base64.b32encode(raw).decode().rstrip("=") != \
                s.upper().rstrip("="):
            raise ValueError
        if dec != s and _printable(dec):
            found.append(("Base32", dec))
    except Exception:
        pass
    try:
        dec = unquote(s)
        if dec != s:
            found.append(("URL", dec))
    except Exception:
        pass
    return found


def _render(text: str) -> str:
    shown = text if len(text) <= 60 else text[:60] + "…"
    lines = [f"🔐 <b>Encode / Decode</b>", "",
             f"Input: <code>{html.escape(shown)}</code>", ""]
    for name, value in _encodings(text):
        lines.append(
            f"{name}: <code>{html.escape(_truncate(value))}</code>")
    decoded = _try_decodes(text)
    if decoded:
        lines.append("")
        lines.append("🔓 <b>Looks encoded — decoded</b>")
        lines.append("")
        for name, value in decoded:
            lines.append(
                f"{name}: <code>{html.escape(_truncate(value))}</code>")
    lines.append("")
    lines.append("<i>Tap any value to copy it.</i>")
    return "\n".join(lines)


async def de_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message:
        return
    text = " ".join(context.args or []).strip()
    if not text and update.message.reply_to_message:
        _rep = update.message.reply_to_message
        text = (_rep.text or _rep.caption or "").strip()
    if not text:
        await update.message.reply_text(
            "🔐 <b>Encode / Decode</b>\n\n"
            "Usage: <code>/de Hello World</code>\n"
            "Or reply to a message with <code>/de</code>.\n\n"
            "Shows Base32, Base64, Base85, ASCII85, Binary, Hex, "
            "Octal, Unicode, ROT13 and URL forms — and decodes "
            "the text too if it looks encoded.",
            parse_mode="HTML")
        return
    if len(text) > MAX_INPUT:
        await update.message.reply_text(
            "❌ That text is too long — keep it under "
            f"{MAX_INPUT} characters."
        )
        return
    await update.message.reply_text(_render(text), parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("de", de_cmd))
