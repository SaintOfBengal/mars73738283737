import asyncio
import base64
import html
import re

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress


async def short_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🔗 <b>Short Link</b>\n\n"
            "Usage: <code>/short https://example.com/long-link</code>",
            parse_mode="HTML")
        return
    url = context.args[0].strip()
    if not url.lower().startswith(("http://", "https://")):
        url = "https://" + url
    host = url.split("://", 1)[1].split("/")[0]
    if len(url) > 2000 or "." not in host or " " in url:
        await update.message.reply_text(
            "❌ That doesn't look like a link — example: "
            "<code>/short https://example.com/page</code>",
            parse_mode="HTML")
        return
    p = await Progress.send(update.message, "🔗 <b>Short Link</b>",
                            "Shortening your link…")
    try:
        import requests
        # Blocking HTTP: run off the event loop or the bot freezes.
        r = await asyncio.to_thread(
            requests.get, "https://is.gd/create.php",
            params={"format": "simple", "url": url}, timeout=15)
        short = r.text.strip()
        if short.startswith("http"):
            await p.finish()
            await update.message.reply_text(
                "🔗 <b>Short Link</b>\n\n"
                f"<code>{html.escape(short)}</code>\n\n"
                "<i>Tap to copy.</i>",
                parse_mode="HTML", disable_web_page_preview=True)
        else:
            await p.fail(
                f"❌ Couldn't shorten it: "
                f"{html.escape(short[:200])}")
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")


async def tr_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 2:
        await update.message.reply_text(
            "🌍 <b>Translator</b>\n\n"
            "Usage: <code>/tr en|bn Hello, how are you?</code>\n"
            "Reverse: <code>/tr bn|en তুমি কেমন আছো?</code>",
            parse_mode="HTML")
        return
    pair = context.args[0].lower()
    if not re.fullmatch(r"[a-z]{2,3}\|[a-z]{2,3}", pair):
        await update.message.reply_text(
            "❌ Use a language pair like <code>en|bn</code> — "
            "example: <code>/tr en|bn Hello</code>",
            parse_mode="HTML")
        return
    text = " ".join(context.args[1:])[:500]
    p = await Progress.send(update.message, "🌍 <b>Translator</b>",
                            "Translating…")
    try:
        import requests
        # .json() runs on the Response after the await, not on the coroutine.
        resp = await asyncio.to_thread(
            requests.get,
            "https://api.mymemory.translated.net/get",
            params={"q": text, "langpair": pair},
            timeout=15,
        )
        r = resp.json()
        status = r.get("responseStatus")
        out = (r.get("responseData") or {}).get("translatedText", "")
        # MyMemory returns quota errors as the "translation"; surface them.
        if str(status) != "200" or not out:
            detail = out or r.get("responseDetails") or "unknown error"
            await p.fail(
                f"❌ Couldn't translate that: "
                f"{html.escape(str(detail)[:200])}")
            return
        src, dst = pair.split("|")
        await p.finish()
        await update.message.reply_text(
            f"🌍 <b>Translation</b>  <i>{src} → {dst}</i>\n\n"
            f"<pre>{html.escape(out)}</pre>\n\n"
            "<i>Tap to copy.</i>",
            parse_mode="HTML")
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")


async def b64e_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🔐 <b>Base64 Encode</b>\n\n"
            "Usage: <code>/b64e Hello Mars</code>",
            parse_mode="HTML")
        return
    text = " ".join(context.args)[:2000]
    encoded = base64.b64encode(text.encode()).decode()
    await update.message.reply_text(
        "🔐 <b>Base64 Encode</b>\n\n"
        f"<pre>{html.escape(encoded)}</pre>\n\n"
        "<i>Tap to copy.</i>",
        parse_mode="HTML")


async def b64d_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🔓 <b>Base64 Decode</b>\n\n"
            "Usage: <code>/b64d SGVsbG8gTWFycw==</code>",
            parse_mode="HTML")
        return
    raw = "".join(context.args).strip()[:4000]
    try:
        decoded = base64.b64decode(
            raw + "=" * (-len(raw) % 4), validate=True).decode("utf-8")
    except Exception:
        await update.message.reply_text(
            "❌ That's not valid Base64 text. "
            "Example: <code>/b64d SGVsbG8gTWFycw==</code>",
            parse_mode="HTML")
        return
    await update.message.reply_text(
        "🔓 <b>Base64 Decode</b>\n\n"
        f"<pre>{html.escape(decoded[:3000])}</pre>\n\n"
        "<i>Tap to copy.</i>",
        parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("short", short_cmd))
    app.add_handler(CommandHandler("tr", tr_cmd))
    app.add_handler(CommandHandler("b64e", b64e_cmd))
    app.add_handler(CommandHandler("b64d", b64d_cmd))
