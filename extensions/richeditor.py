import html
import re
import time
from html.parser import HTMLParser

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from extensions.common import PersistedDict
from extensions.style import STYLES as FANCY_STYLES, _label as _fancy_label

# (chat_id, user_id) -> {"segments", "awaiting_url", "editor_msg_id"}; segment = {"text", "styles", "url"}
SESSIONS = PersistedDict("richeditor_sessions.json")
SESSION_TTL = 2 * 3600  # abandoned editors expire
MAX_SESSIONS = 200

MAX_TOTAL_CHARS = 3500  # keep the rendered message under Telegram's cap


def _prune_sessions(now=None):
    now = time.time() if now is None else now
    for k in [k for k, v in SESSIONS.items()
              if now - v.get("at", 0) > SESSION_TTL]:
        SESSIONS.pop(k, None)
    while len(SESSIONS) > MAX_SESSIONS:
        SESSIONS.pop(next(iter(SESSIONS)), None)


def _get_session(key):
    _prune_sessions()
    session = SESSIONS.get(key)
    if session is not None:
        session["at"] = time.time()
    return session

_STYLE_ACTIONS = {
    "rich:bold": "bold",
    "rich:italic": "italic",
    "rich:underline": "underline",
    "rich:strike": "strike",
    "rich:code": "code",
    "rich:spoiler": "spoiler",
    "rich:quote": "quote",
}


def _normalize_url(url):
    url = (url or "").strip()
    if url and not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _render_segment(seg):
    text = html.escape(seg["text"])
    styles = seg["styles"]
    if "spoiler" in styles:
        text = f"<tg-spoiler>{text}</tg-spoiler>"
    if "code" in styles:
        text = f"<code>{text}</code>"
    if "strike" in styles:
        text = f"<s>{text}</s>"
    if "underline" in styles:
        text = f"<u>{text}</u>"
    if "italic" in styles:
        text = f"<i>{text}</i>"
    if "bold" in styles:
        text = f"<b>{text}</b>"
    if seg.get("url"):
        url = html.escape(_normalize_url(seg["url"]), quote=True)
        text = f'<a href="{url}">{text}</a>'
    if "quote" in styles:
        text = f"<blockquote>{text}</blockquote>"
    return text


def _render(segments):
    # One segment per line.
    return "\n".join(_render_segment(s) for s in segments)


def _editor_kb(session):
    segs = session["segments"]
    last_styles = segs[-1]["styles"] if segs else set()

    def lbl(key, label):
        return ("✓ " if key in last_styles else "") + label

    return InlineKeyboardMarkup([
        [InlineKeyboardButton(lbl("bold", "Bold"), callback_data="rich:bold"),
         InlineKeyboardButton(lbl("italic", "Italic"), callback_data="rich:italic"),
         InlineKeyboardButton(lbl("underline", "Underline"),
                              callback_data="rich:underline")],
        [InlineKeyboardButton(lbl("strike", "Strike"), callback_data="rich:strike"),
         InlineKeyboardButton(lbl("code", "Code"), callback_data="rich:code"),
         InlineKeyboardButton(lbl("spoiler", "Spoiler"), callback_data="rich:spoiler")],
        [InlineKeyboardButton(lbl("quote", "❝ Quote"),
                              callback_data="rich:quote"),
         InlineKeyboardButton("🔗 Link", callback_data="rich:link"),
         InlineKeyboardButton("📤 Send", callback_data="rich:send")],
        [InlineKeyboardButton("🔠 Fancy styles", callback_data="rich:fancy:0")],
        [InlineKeyboardButton("🗑 Clear", callback_data="rich:clear"),
         InlineKeyboardButton("❌ Close", callback_data="rich:close")],
    ])


FANCY_PER_PAGE = 12


def _fancy_kb(page):
    total = (len(FANCY_STYLES) + FANCY_PER_PAGE - 1) // FANCY_PER_PAGE
    page = page % total
    chunk = FANCY_STYLES[page * FANCY_PER_PAGE:(page + 1) * FANCY_PER_PAGE]
    rows = []
    for i in range(0, len(chunk), 3):
        rows.append([InlineKeyboardButton(
            _fancy_label(name, fn),
            callback_data=f"rich:fapply:{page * FANCY_PER_PAGE + i + j}")
            for j, (_k, name, fn) in enumerate(chunk[i:i + 3])])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"rich:fancy:{page - 1}"))
    if page < total - 1:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"rich:fancy:{page + 1}"))
    nav.append(InlineKeyboardButton("« Back", callback_data="rich:fback"))
    rows.append(nav)
    return InlineKeyboardMarkup(rows)


def _fancy_text(session):
    last = session["segments"][-1]["text"] if session["segments"] else ""
    return ("🔠 <b>Fancy styles</b> — tap one to apply it to the "
            f"last line:\n\n{html.escape(last)}\n\n"
            f"{len(FANCY_STYLES)} Unicode styles, same as Fancy Text.")


def _editor_text(session, note=""):
    if session["segments"]:
        body = _render(session["segments"])
        text = f"✏️ <b>Rich Message Editor</b>\n\n{body}"
    else:
        text = ("✏️ <b>Rich Message Editor</b>\n\n"
                "<i>Send text to add it as a new line, then style the last "
                "line with the buttons below.</i>")
    if session.get("awaiting_url"):
        text += "\n\n🔗 <i>Send the URL for the last line.</i>"
    note = note or session.get("note", "")
    if note:
        text += f"\n\n{note}"
    return text


async def _safe_edit(query, text, reply_markup=None):
    # CallbackQuery has edit_message_text, not edit_text.
    try:
        await query.edit_message_text(text, reply_markup=reply_markup,
                                      parse_mode="HTML",
                                      disable_web_page_preview=True)
        return True
    except Exception:
        return False


async def _refresh_editor(context, chat_id, session):
    msg_id = session.get("editor_msg_id")
    if not msg_id:
        return
    try:
        await context.bot.edit_message_text(
            _editor_text(session), chat_id=chat_id, message_id=msg_id,
            reply_markup=_editor_kb(session), parse_mode="HTML",
            disable_web_page_preview=True)
    except Exception:
        pass


class _RichSessionFilter(filters.MessageFilter):
    def filter(self, message):
        if not message or not message.text:
            return False
        if message.text.startswith("/"):
            return False
        user = message.from_user
        if not user:
            return False
        session = SESSIONS.get((message.chat.id, user.id))
        return bool(session
                    and time.time() - session.get("at", 0)
                    <= SESSION_TTL)


async def _collect_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not msg.text:
        return
    key = (msg.chat.id, msg.from_user.id)
    session = _get_session(key)
    if session is None:
        return
    text = msg.text
    if session.get("awaiting_url"):
        session["awaiting_url"] = False
        url = text.strip()
        if session["segments"] and " " not in url and "." in url:
            session["segments"][-1]["url"] = url
            session.pop("note", None)
        else:
            session["note"] = ("⚠️ That doesn't look like a link — "
                               "tap 🔗 Link and send one like "
                               "example.com/page")
    else:
        total = sum(len(s["text"]) for s in session["segments"])
        if total + len(text) > MAX_TOTAL_CHARS or len(
                _editor_text(session)) + len(html.escape(text)) > 4000:
            session["note"] = ("⚠️ Editor is full "
                               f"({MAX_TOTAL_CHARS} characters max) — "
                               "send or clear some text first.")
        else:
            session["segments"].append(
                {"text": text, "styles": set(), "url": None})
            session.pop("note", None)
    await _refresh_editor(context, key[0], session)
    # Consume the text: it must never reach downloaders or AI direct chat.
    raise ApplicationHandlerStop


async def rich_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if (not update.message or not update.effective_chat
            or not update.effective_user):
        return
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    key = (chat_id, user_id)
    _prune_sessions()
    session = _get_session(key)
    if session is None:
        SESSIONS[key] = {"segments": [], "awaiting_url": False,
                         "editor_msg_id": None, "at": time.time()}
        # PersistedDict stores a tracked copy: mutate that one.
        session = SESSIONS[key]
    if context.args:
        # Seed respects the TOTAL cap, not just its own length.
        total = sum(len(s["text"]) for s in session["segments"])
        room = MAX_TOTAL_CHARS - total
        if room > 0:
            seed = " ".join(context.args)[:room]
            session["segments"].append(
                {"text": seed, "styles": set(), "url": None})
        session["awaiting_url"] = False
    if session.get("editor_msg_id"):
        try:
            await context.bot.edit_message_text(
                _editor_text(session), chat_id=chat_id,
                message_id=session["editor_msg_id"],
                reply_markup=_editor_kb(session), parse_mode="HTML",
                disable_web_page_preview=True)
            return
        except Exception:
            pass
    msg = await update.message.reply_text(
        _editor_text(session), reply_markup=_editor_kb(session),
        parse_mode="HTML", disable_web_page_preview=True)
    session["editor_msg_id"] = msg.message_id


async def rich_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        pass
    data = query.data or ""
    if not query.message:
        return
    key = (query.message.chat.id, query.from_user.id)
    session = _get_session(key)
    if session is not None and session.get("editor_msg_id") \
            and session["editor_msg_id"] != query.message.message_id:
        await query.answer("That editor belongs to a newer /rich — "
                           "use its buttons 🙂", show_alert=True)
        return
    if session is None:
        try:
            await query.edit_message_text(
                "❌ This editor is closed. Send /rich to open a new one.",
                parse_mode="HTML")
        except Exception:
            pass
        return
    try:
        if data in _STYLE_ACTIONS:
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Add some text first, then style it."),
                    _editor_kb(session))
                return
            style = _STYLE_ACTIONS[data]
            styles = session["segments"][-1]["styles"]
            if style in styles:
                styles.discard(style)
            else:
                styles.add(style)
            session["awaiting_url"] = False
            await _safe_edit(query, _editor_text(session), _editor_kb(session))
        elif data.startswith("rich:fancy:"):
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Add some text first, then style it."),
                    _editor_kb(session))
                return
            try:
                page = int(data.rsplit(":", 1)[1])
            except Exception:
                page = 0
            session["awaiting_url"] = False
            await _safe_edit(query, _fancy_text(session), _fancy_kb(page))
        elif data.startswith("rich:fapply:"):
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Add some text first, then style it."),
                    _editor_kb(session))
                return
            try:
                idx = int(data.rsplit(":", 1)[1])
                if not 0 <= idx < len(FANCY_STYLES):
                    return
                _k, name, fn = FANCY_STYLES[idx]
            except Exception:
                return
            seg = session["segments"][-1]
            styled = fn(seg["text"])
            total = sum(len(x["text"]) for x in session["segments"]) \
                - len(seg["text"]) + len(styled)
            if total > MAX_TOTAL_CHARS:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ That style makes the text too long."),
                    _editor_kb(session))
                return
            seg["text"] = styled
            await _safe_edit(
                query,
                _editor_text(session, f"🔠 {html.escape(name)} applied to the last line."),
                _editor_kb(session))
        elif data == "rich:fback":
            await _safe_edit(query, _editor_text(session), _editor_kb(session))
        elif data == "rich:link":
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Add some text first, then add a link."),
                    _editor_kb(session))
                return
            session["awaiting_url"] = True
            await _safe_edit(query, _editor_text(session), _editor_kb(session))
        elif data == "rich:send":
            if not session["segments"]:
                await _safe_edit(
                    query,
                    _editor_text(session, "⚠️ Nothing to send yet — add some text first."),
                    _editor_kb(session))
                return
            rendered = _render(session["segments"])
            try:
                await context.bot.send_message(
                    chat_id=key[0], text=rendered, parse_mode="HTML",
                    disable_web_page_preview=True)
                note = "✅ Sent ✓"
            except Exception as exc:
                note = f"❌ Couldn't send: {html.escape(str(exc))}"
            await _safe_edit(query, _editor_text(session, note),
                             _editor_kb(session))
        elif data == "rich:clear":
            session["segments"] = []
            session["awaiting_url"] = False
            session.pop("note", None)
            await _safe_edit(query, _editor_text(session, "🗑 Cleared."),
                             _editor_kb(session))
        elif data == "rich:close":
            SESSIONS.pop(key, None)
            try:
                await query.edit_message_text(
                    "✏️ Editor closed. Send /rich to open a new one.",
                    parse_mode="HTML")
            except Exception:
                pass
    except Exception:
        try:
            await context.bot.send_message(
                chat_id=key[0],
                text="❌ Something went wrong. Send /rich to open a new editor.",
                parse_mode="HTML")
        except Exception:
            pass


_RICH_TAGS = {"b", "strong", "i", "em", "u", "s", "strike", "del",
              "code", "blockquote", "tg-spoiler", "a", "br"}
_RICH_CANON = {"strong": "b", "em": "i", "strike": "s", "del": "s"}


class _RichSanitizer(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out = []
        self.stack = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("script", "style"):
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "br":
            self.out.append("\n")
            return
        if tag not in _RICH_TAGS:
            return
        canon = _RICH_CANON.get(tag, tag)
        if tag == "a":
            href = dict(attrs).get("href") or ""
            if not re.match(r"https?://[^\s<>]+$", href) or '"' in href or "'" in href:
                return
            self.out.append(
                f'<a href="{html.escape(href, quote=True)}">')
        else:
            self.out.append(f"<{canon}>")
        self.stack.append(canon)

    def handle_endtag(self, tag):
        if tag.lower() in ("script", "style"):
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        canon = _RICH_CANON.get(tag.lower(), tag.lower())
        if canon in self.stack:
            while self.stack:
                top = self.stack.pop()
                self.out.append(f"</{top}>")
                if top == canon:
                    break

    def handle_data(self, data):
        if not self.skip:
            self.out.append(html.escape(data))

    def result(self):
        while self.stack:
            self.out.append(f"</{self.stack.pop()}>")
        return "".join(self.out).strip()


def sanitize_rich_html(raw):
    if not isinstance(raw, str) or not raw.strip() \
            or len(raw) > MAX_TOTAL_CHARS + 1500:
        return ""
    parser = _RichSanitizer()
    try:
        parser.feed(raw)
        parser.close()
    except Exception:
        return ""
    cleaned = parser.result()
    plain = re.sub(r"<[^>]+>", "", cleaned).strip()
    return cleaned if plain and len(cleaned) <= 4000 else ""


async def send_rich_html(message, raw):
    cleaned = sanitize_rich_html(raw)
    if not cleaned:
        await message.reply_text(
            "✨ That rich text didn't look right — open the "
            "editor in the app and tap Send once more 🙂")
        return False
    await message.reply_text(
        cleaned, parse_mode="HTML", disable_web_page_preview=True)
    return True


async def richsend_cmd(update, context):
    if not update.message:
        return
    await send_rich_html(
        update.message, " ".join(context.args or []))


def register(app):
    app.add_handler(CommandHandler("rich", rich_cmd))
    app.add_handler(CommandHandler("richsend", richsend_cmd))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _RichSessionFilter(),
        _collect_text), group=0)
    app.add_handler(CallbackQueryHandler(rich_callback, pattern="^rich:"))
