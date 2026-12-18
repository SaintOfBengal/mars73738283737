import asyncio
import html
import io
import json
import logging
import re
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urljoin, urlparse

from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      KeyboardButton, MenuButtonDefault,
                      ReplyKeyboardMarkup, Update, WebAppInfo)
from telegram.ext import (ApplicationHandlerStop, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from extensions.common import Progress, load_json_state, save_json_state

logger = logging.getLogger(__name__)

MAX_PAYLOAD = 4096  # Telegram sendData limit (bytes)
ACTIONS = {"ai", "download", "mail_new", "mail_inbox",
           "mail_read", "transcribe", "send_file", "law", "story",
           "sports_sub", "sports_unsub", "weather_sub", "reminder",
           "rich", "fake", "info", "coupon"}
DOWNLOAD_TOOLS = {"yt", "ytmusic", "x", "tiktok", "instagram",
                  "facebook", "linkedin", "pinterest", "threads",
                  "thumb", "gitrepo"}
QUALITIES = {144, 240, 360, 480, 720, 1080, 1440, 2160}
AUDIO_FORMATS = {"mp3-128", "mp3-192", "mp3-320", "opus",
                 "m4a", "flac", "wav"}
ADDR_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
MSG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
MAIL_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}$")
LAW_ALIAS_RE = re.compile(r"^[a-z][a-z0-9]{1,31}$")
LAW_SECTION_RE = re.compile(r"^s?[0-9\u09e6-\u09ef]{1,6}[a-zA-Z\u0995-\u09a8]?$")
LAW_LANGS = {"orig", "bn", "en"}
STORY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")


def _webapp_url():
    from extensions.menu import _webapp_url as _url
    return _url()


# Big full-width bottom bar, like the old 🌐 Open MarsAi bar, with
# bold text. A reply-keyboard WebApp button gets no account
# initData from Telegram (guest), so the bar is a plain text
# button: tapping it makes the bot send the inline Open WebApp
# button, and that inline button opens the Mini App with the
# Telegram account, exactly like the one in /start. The previous
# small chat-menu WebApp button is removed (reset to default).
# KB_VERSION 4 installs the big bar once per chat.
KB_VERSION = 4
OPEN_LABEL = "🌐 Open MarsAi"  # legacy bar text, still handled
BIG_LABEL = "𝗔𝗶 & 𝗠𝘂𝘀𝗶𝗰 𝗚𝗮𝗹𝗮𝘅𝘆 🔥"


def app_bar_keyboard():
    try:
        return ReplyKeyboardMarkup(
            [[KeyboardButton(BIG_LABEL)]],
            resize_keyboard=True, is_persistent=True)
    except TypeError:  # older python-telegram-bot
        return ReplyKeyboardMarkup(
            [[KeyboardButton(BIG_LABEL)]], resize_keyboard=True)


async def remove_menu_button(bot, chat_id=None):
    try:
        if chat_id is None:
            await bot.set_chat_menu_button(
                menu_button=MenuButtonDefault())
        else:
            await bot.set_chat_menu_button(
                chat_id=int(chat_id),
                menu_button=MenuButtonDefault())
        return True
    except Exception:
        logger.warning("remove menu button failed", exc_info=True)
        return False


def open_app_keyboard():
    base = _webapp_url()
    if not base:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(
        "🚀 Open WebApp (Ai+Music)", web_app=WebAppInfo(url=base))]])


_ROOT = Path(__file__).resolve().parent.parent
_STATE_FILE = _ROOT / "webapp_state.json"
# Append-only marker log beside the JSON state. Atomic JSON saves can
# fail on Android shared storage (Termux /storage/emulated/0), which
# made the bot forget the bar was installed and resend the 🌐 carrier
# on every restart. Appends survive there, so markers are the backup
# memory for installed bars and leftover carriers.
_MARKER_FILE = _ROOT / "kb_markers.txt"
_KB_MAX = 20000
_kb_installed = None
_loc_kb = None
_pending_carriers = {}


def _ids(data, key):
    if not isinstance(data, dict) or not isinstance(data.get(key), list):
        return set()
    return {int(x) for x in data[key]
            if isinstance(x, int)
            or (isinstance(x, str) and x.lstrip("-").isdigit())}


def _marker(line):
    try:
        with open(_MARKER_FILE, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        logger.warning("kb marker write failed: %s", line)


def _load_kb_state():
    global _kb_installed, _loc_kb, _pending_carriers
    if _kb_installed is not None:
        return _kb_installed
    data = load_json_state(_STATE_FILE)
    ids = _ids(data, "kb_installed") \
        if isinstance(data, dict) \
        and data.get("kb_version") == KB_VERSION else set()
    _loc_kb = _ids(data, "loc_kb")
    _pending_carriers = {}
    try:
        lines = _MARKER_FILE.read_text(
            encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        parts = line.split()
        try:
            if len(parts) == 2 and parts[0] == f"kb{KB_VERSION}":
                ids.add(int(parts[1]))
            elif len(parts) == 2 and parts[0] == "loc":
                _loc_kb.add(int(parts[1]))
            elif len(parts) == 2 and parts[0] == "noloc":
                _loc_kb.discard(int(parts[1]))
            elif len(parts) == 3 and parts[0] == "carrier":
                _pending_carriers[int(parts[1])] = int(parts[2])
            elif len(parts) == 2 and parts[0] == "carrier_done":
                _pending_carriers.pop(int(parts[1]), None)
        except ValueError:
            continue
    if len(ids) > _KB_MAX:
        ids = set(sorted(ids)[-_KB_MAX:])
    _kb_installed = ids
    return ids


def _save_kb_state():
    global _kb_installed, _loc_kb
    ids = sorted(_load_kb_state())[-_KB_MAX:]
    _kb_installed = set(ids)
    _loc_kb = set(sorted(_loc_kb or set())[-_KB_MAX:])
    payload = {"kb_version": KB_VERSION,
               "kb_installed": ids, "loc_kb": sorted(_loc_kb)}
    if save_json_state(_STATE_FILE, payload):
        return
    try:  # direct write fallback for shared-storage filesystems
        _STATE_FILE.write_text(
            json.dumps(payload), encoding="utf-8")
    except OSError:
        logger.warning("webapp_state save failed; markers kept")


def mark_location_keyboard(chat_id):
    _load_kb_state()
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return
    if cid not in _loc_kb:
        _loc_kb.add(cid)
        _marker(f"loc {cid}")
        _save_kb_state()


def location_keyboard_shown(chat_id):
    _load_kb_state()
    try:
        return int(chat_id) in (_loc_kb or set())
    except (TypeError, ValueError):
        return False


def keyboard_installed(chat_id):
    try:
        return int(chat_id) in _load_kb_state()
    except (TypeError, ValueError):
        return False


def mark_keyboard_installed(chat_id):
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return
    ids = _load_kb_state()
    if cid not in ids:
        ids.add(cid)
        _marker(f"kb{KB_VERSION} {cid}")
        if len(ids) > _KB_MAX:
            _kb_installed.difference_update(
                sorted(ids)[:len(ids) - _KB_MAX])
        _save_kb_state()


_KB_INSTALLING = set()


async def install_keyboard(bot, chat_id, force=False):
    if not force and keyboard_installed(chat_id):
        return False
    if chat_id in _KB_INSTALLING:
        return False
    if not _webapp_url():
        return False
    _KB_INSTALLING.add(chat_id)
    try:
        # Carrier installs the big bottom bar; delete the carrier
        # message right away (the reply keyboard itself stays) so
        # no spare message remains. It is recorded first, so a
        # failed delete is cleaned up on the next interaction
        # instead of leaving a weird leftover behind.
        carrier = await bot.send_message(
            chat_id, BIG_LABEL + " 👇",
            reply_markup=app_bar_keyboard())
        cid = int(chat_id)
        _load_kb_state()
        _pending_carriers[cid] = carrier.message_id
        _marker(f"carrier {cid} {carrier.message_id}")
        if cid in _loc_kb:
            _loc_kb.discard(cid)
            _marker(f"noloc {cid}")
        mark_keyboard_installed(cid)
        await _delete_carrier(bot, cid)
        return True
    finally:
        _KB_INSTALLING.discard(chat_id)


async def _delete_carrier(bot, cid):
    _load_kb_state()
    mid = _pending_carriers.get(cid)
    if not mid:
        return True
    for attempt in range(5):
        try:
            await bot.delete_message(cid, mid)
            _pending_carriers.pop(cid, None)
            _marker(f"carrier_done {cid}")
            return True
        except Exception:
            if attempt < 4:
                await asyncio.sleep(0.4 * (attempt + 1))
    # Delete keeps failing: turn the leftover into a useful button
    # message instead of a bare 🌐, and retry deletion next time.
    try:
        await bot.edit_message_text(
            "🚀 Open WebApp (Ai+Music) 👇", chat_id=cid,
            message_id=mid, reply_markup=open_app_keyboard())
    except Exception:
        logger.warning("carrier cleanup failed for chat %s", cid)
    return False


async def restore_app_bar(bot, chat_id, force=False):
    # Remove the previous small chat-menu WebApp button, and
    # (re)install the big bottom bar only when needed: a weather
    # location keyboard replaced it (persisted flag), or this chat
    # has not had the current-version bar yet. An installed chat
    # gets no carrier message on /start.
    try:
        cid = int(chat_id)
    except (TypeError, ValueError):
        return False
    if cid <= 0:
        return False
    await remove_menu_button(bot, cid)
    await _delete_carrier(bot, cid)
    if force or location_keyboard_shown(cid):
        return await install_keyboard(bot, cid, force=True)
    return await install_keyboard(bot, cid)


async def send_app_keyboard(bot, chat_id):
    kb = open_app_keyboard()
    if kb is None:
        return False
    await bot.send_message(
        chat_id, "🚀 Open WebApp (Ai+Music) 👇", reply_markup=kb)
    try:
        await _delete_carrier(bot, int(chat_id))
    except (TypeError, ValueError):
        pass
    await install_keyboard(bot, chat_id)
    return True


_OPEN_TAP_AT = {}


async def open_bar_tap(update: Update,
                       context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    chat = update.effective_chat
    if msg is None or chat is None or chat.type != "private":
        raise ApplicationHandlerStop
    now = time.monotonic()
    if now - _OPEN_TAP_AT.get(chat.id, 0) >= 2:
        _OPEN_TAP_AT[chat.id] = now
        await send_app_keyboard(context.bot, chat.id)
    try:
        await msg.delete()
    except Exception:
        pass
    raise ApplicationHandlerStop


async def app_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        await update.message.reply_text(
            "🌐 Open MarsAi in private chat — the app button "
            "lives there 🙂")
        return
    try:
        sent = await send_app_keyboard(context.bot, chat.id)
    except Exception:
        logger.exception("send_app_keyboard failed")
        await update.message.reply_text(
            "🌐 Couldn't open the app button right now — "
            "try /app again in a moment 🙂")
        return
    if not sent:
        await update.message.reply_text(
            "🌐 The Mini App isn't set up yet — please "
            "try again later 🙂")


_RATE = {}
_RATE_MAX_PER_MIN = 12


def _rate_ok(user_id):
    now = time.time()
    hits = [t for t in _RATE.get(user_id, []) if now - t < 60]
    if len(hits) >= _RATE_MAX_PER_MIN:
        _RATE[user_id] = hits
        return False
    hits.append(now)
    _RATE[user_id] = hits
    if len(_RATE) > 5000:
        for uid in [u for u, ts in list(_RATE.items())
                    if not ts or now - ts[-1] >= 60]:
            _RATE.pop(uid, None)
    return True


def _clean_str(value, limit):
    if not isinstance(value, str):
        return ""
    value = value.strip()
    return value if len(value) <= limit else None


# Validate every field; never silently truncate URLs/usernames.
def parse_payload(raw):
    if not raw or not isinstance(raw, str) \
            or len(raw.encode("utf-8", "ignore")) > MAX_PAYLOAD:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    action = data.get("action")
    if action not in ACTIONS:
        return None
    out = {"action": action}
    if action == "ai":
        question = _clean_str(data.get("question"), 2000)
        if not question:
            return None
        tier = data.get("tier", "fast")
        if tier not in ("fast", "pro"):
            return None
        out["question"] = question
        out["tier"] = tier
    elif action == "download":
        url = _clean_str(data.get("url"), 1000)
        if not url:
            return None
        tool = data.get("tool")
        if tool not in DOWNLOAD_TOOLS:
            return None
        if tool != "ytmusic" and not (
                re.fullmatch(r"https?://[^\s]+\.[^\s]+", url)
                or (tool == "gitrepo" and re.fullmatch(
                    r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+"
                    r"(@[\w./-]+)?", url)
                    and ".." not in url)):
            return None
        out["url"] = url
        out["tool"] = tool
        out["audio_only"] = out["tool"] == "ytmusic" or (
            out["tool"] == "yt" and bool(data.get("audio_only")))
        quality = data.get("quality", "orig")
        if quality in ("orig", "original"):
            out["quality"] = None
        elif isinstance(quality, int) \
                and not isinstance(quality, bool) \
                and quality in QUALITIES:
            out["quality"] = quality
        else:
            return None
        audio_format = data.get("audio_format", "mp3-192")
        if audio_format not in AUDIO_FORMATS:
            return None
        out["audio_format"] = audio_format
    elif action == "mail_new":
        username = _clean_str(data.get("username"), 64)
        if username is None:
            return None
        if username:
            if not MAIL_USER_RE.match(username):
                return None
            out["username"] = username
    elif action == "mail_inbox":
        address = _clean_str(data.get("address"), 320)
        if address is None:
            return None
        address = address.lower()
        if address:
            if not ADDR_RE.match(address):
                return None
            out["address"] = address
    elif action == "law":
        alias_raw = _clean_str(data.get("alias"), 40)
        section = _clean_str(data.get("section"), 16)
        if alias_raw is None or section is None:
            return None
        alias = alias_raw.lower().replace("-", "").replace("_", "")
        act = data.get("act")
        lang = data.get("lang", "orig")
        if lang not in LAW_LANGS:
            return None
        out["lang"] = lang
        if section:
            if not LAW_SECTION_RE.match(section):
                return None
            out["section"] = section
        if alias:
            if not LAW_ALIAS_RE.match(alias):
                return None
            out["alias"] = alias
        elif isinstance(act, int) and not isinstance(act, bool) \
                and 1 <= act <= 99999:
            out["act"] = act
        else:
            return None
    elif action == "story":
        ident = _clean_str(data.get("identifier"), 100)
        if not ident or not STORY_ID_RE.match(ident) \
                or ".." in ident:
            return None
        out["identifier"] = ident
    elif action in ("sports_sub", "sports_unsub"):
        from extensions.sports import _parse_sub_id
        ident = _clean_str(data.get("id"), 80)
        if not ident or not _parse_sub_id(ident):
            return None
        out["id"] = ident
    elif action == "weather_sub":
        if isinstance(data.get("lat"), bool) \
                or isinstance(data.get("lon"), bool):
            return None
        try:
            lat, lon = float(data.get("lat")), float(data.get("lon"))
        except (TypeError, ValueError):
            return None
        if not (-90 <= lat <= 90 and -180 <= lon <= 180):
            return None
        name = _clean_str(data.get("name"), 80)
        country = _clean_str(data.get("country"), 80)
        tz = _clean_str(data.get("tz"), 60)
        if name is None or country is None or tz is None:
            return None
        out.update(lat=lat, lon=lon, name=name or "Your location",
                   country=country, tz=tz or "auto")
    elif action == "reminder":
        text = _clean_str(data.get("text"), 500)
        ts = data.get("ts")
        repeat = data.get("repeat", "once")
        if not text or repeat not in ("once", "daily", "weekly") \
                or not isinstance(ts, int) \
                or isinstance(ts, bool) \
                or not 946684800 <= ts <= 4102444800:
            return None
        out.update(text=text, ts=ts, repeat=repeat)
    elif action == "rich":
        from extensions.richeditor import sanitize_rich_html
        cleaned = sanitize_rich_html(data.get("html"))
        if not cleaned:
            return None
        out["html"] = cleaned
    elif action == "fake":
        from extensions.address import COUNTRIES
        country = _clean_str(data.get("country"), 10)
        gender = data.get("gender", "any")
        if not country or country.lower() not in COUNTRIES \
                or gender not in ("any", "Male", "Female"):
            return None
        out.update(country=country.lower(),
                   gender=None if gender == "any" else gender)
    elif action == "info":
        query = _clean_str(data.get("query"), 120)
        if not query or not re.fullmatch(
                r"(@[A-Za-z][A-Za-z0-9_]{2,63}|-?\d{3,20}"
                r"|https?://t\.me/[^\s]{1,100}"
                r"|t\.me/[^\s]{1,100}"
                r"|[A-Za-z][A-Za-z0-9_]{2,63})", query):
            return None
        out["query"] = query
    elif action == "coupon":
        store = _clean_str(data.get("store"), 80)
        if not store or any(c in store for c in "\n\r\x00"):
            return None
        out["store"] = store
    elif action == "mail_read":
        address = _clean_str(data.get("address"), 320)
        message_id = _clean_str(data.get("message_id"), 128)
        if address is None or message_id is None:
            return None
        address = address.lower()
        if not ADDR_RE.match(address) \
                or not MSG_ID_RE.match(message_id):
            return None
        out["address"] = address
        out["message_id"] = message_id
    return out


def _ctx(context, args):
    return SimpleNamespace(
        args=args,
        bot=getattr(context, "bot", None),
        application=getattr(context, "application", None),
        user_data=getattr(context, "user_data", {}),
        chat_data=getattr(context, "chat_data", {}),
        bot_data=getattr(context, "bot_data", {}))


async def _do_ai(update, payload, context=None):
    from extensions.ai import (_ai_flow, _has_ai_key,
                               ai_cmd, aipro_cmd)
    question = payload["question"]
    if _has_ai_key():
        await _ai_flow(update, question, payload["tier"])
    elif payload["tier"] == "pro":
        await aipro_cmd(update, _ctx(context, question.split()))
    else:
        await ai_cmd(update, _ctx(context, question.split()))


async def _do_download(update, payload, context=None):
    tool, url = payload["tool"], payload["url"]
    if tool == "thumb":
        from extensions.downloaders import thumb_cmd
        await thumb_cmd(update, _ctx(context, [url]))
        return
    if tool == "gitrepo":
        from extensions.github import git_cmd
        await git_cmd(update, _ctx(context, [url]))
        return
    from extensions.downloaders import _run_download
    await _run_download(update, url, payload["audio_only"],
                        payload["quality"],
                        payload.get("audio_format", "mp3-192"))


async def _do_mail_new(update, payload, context=None):
    from extensions import mail
    mail.set_provider(update.effective_user.id)
    args = [payload["username"]] if payload.get("username") else []
    await mail.mail_cmd(update, _ctx(context, args))


async def _do_mail_inbox(update, payload, context=None):
    from extensions import mail
    args = [payload["address"]] if payload.get("address") else []
    await mail.mails_cmd(update, _ctx(context, args))


async def _do_mail_read(update, payload):
    from extensions import mail
    user_id = update.effective_user.id
    mid = mail.ADDR_TO_ID.get(payload["address"])
    box = mail.MAILBOXES.get(mid) if mid else None
    if box is None or (box["owner_id"] != user_id
                       and user_id not in box["readers"]):
        await update.message.reply_text(
            "📧 That mailbox isn't yours here — open your "
            "inbox with /mails 🙂")
        return
    try:
        m = await mail._get_message(box, payload["message_id"])
    except Exception as e:
        logger.warning("mail_read failed: %s", str(e)[:200])
        await update.message.reply_text(
            "❌ Couldn't open that message — try /mails again 🙂")
        return
    sender = (m.get("from") or {}).get("address", "?")
    subject = m.get("subject") or "(no subject)"
    body = (m.get("text") or "").strip() \
        or mail._strip_html(m.get("html") or "")
    from extensions.common import truncate_html
    text = truncate_html(
        f"📩 <b>{html.escape(str(subject)[:150])}</b>\n"
        f"From: <code>{html.escape(str(sender)[:150])}</code>\n\n"
        f"{html.escape(body[:3200])}", 4000)
    await update.message.reply_text(text, parse_mode="HTML")


async def _do_law(update, payload, context=None):
    from extensions import law
    msg = update.message
    lang = payload.get("lang") or "orig"
    if payload.get("alias"):
        aid = law.ALIASES.get(payload["alias"])
        if aid is None:
            await msg.reply_text(
                "⚖️ I don't know that Act shortcut — send "
                "<code>/law</code> for the guide, or "
                "<code>/law search &lt;name&gt;</code>.",
                parse_mode="HTML")
            return
    else:
        aid = payload["act"]
        if law._act(aid) is None:
            await msg.reply_text(
                "⚖️ That Act isn't in the official index I "
                "have — send <code>/law search &lt;name&gt;</code> "
                "to find it.", parse_mode="HTML")
            return
    section = payload.get("section")
    if not section:
        await law._send_act(msg, aid, lang=lang)
        return
    num = law._norm_num(section[1:] if section[:1] in "sS"
                        and len(section) > 1 else section)
    try:
        secs = await asyncio.to_thread(law._get_map, aid)
    except Exception:
        secs = []
    entry = next((x for x in secs if x[0] == num), None)
    if entry is None:
        alias = payload.get("alias") or next(
            (k for k, v in law.ALIASES.items() if v == aid), None)
        if alias:
            await law.law_cmd(update, _ctx(
                context, [alias, section, lang]))
        else:
            kind = "Article" if aid == 367 else "Section"
            await msg.reply_text(
                f"❌ {kind} <code>{html.escape(num.upper())}</code> "
                f"not found in <b>"
                f"{html.escape(law._act_name(aid))}</b>.\n"
                "Check the number, or send <code>/law</code> "
                "for the guide.", parse_mode="HTML")
        return
    await law._send_section(msg, aid, entry[1], lang=lang)


async def _do_story(update, context, payload):
    from extensions.story import send_book
    await send_book(update.message, payload["identifier"],
                    context.application)


async def _do_sports(update, context, payload):
    from extensions.sports import (_sub_kb, subscribe_chat,
                                   unsubscribe_chat)
    chat_id = update.effective_chat.id
    if payload["action"] == "sports_unsub":
        ok = unsubscribe_chat(chat_id, payload["id"])
        await update.message.reply_text(
            "🔕 Unsubscribed — no more alerts for that match."
            if ok else "📌 You weren't subscribed to that match.")
        return
    ok, msg, snap = await subscribe_chat(
        chat_id, payload["id"], context.application, context.bot)
    await update.message.reply_text(
        msg, parse_mode="HTML",
        reply_markup=_sub_kb(snap) if ok and snap else None)


async def _do_weather_sub(update, payload):
    from extensions.weather import subscribe_place
    await subscribe_place(update.message, update.effective_chat.id, {
        "name": payload["name"], "country": payload["country"],
        "latitude": payload["lat"], "longitude": payload["lon"],
        "timezone": payload["tz"]})


async def _do_reminder(update, payload):
    from extensions.reminders import _exact_kb, create_exact
    item, msg = create_exact(
        update.effective_user.id, update.effective_chat.id,
        payload["text"], payload["ts"], payload["repeat"], "app")
    await update.message.reply_text(
        msg, parse_mode="HTML",
        reply_markup=_exact_kb(item) if item else None)


async def web_app_data(update: Update,
                       context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg is None or not getattr(msg, "web_app_data", None):
        return
    chat = update.effective_chat
    if chat is None or chat.type != "private" \
            or update.effective_user is None:
        return
    if not _rate_ok(update.effective_user.id):
        await msg.reply_text(
            "⏳ One moment — too many app actions at once. "
            "Try again in a minute 🙂")
        return
    mark_keyboard_installed(chat.id)
    try:
        payload = parse_payload(msg.web_app_data.data or "")
    except Exception:
        logger.exception("web_app_data payload parse failed")
        payload = None
    if payload is None:
        await msg.reply_text(
            "🌐 I couldn't read that app request — open the app "
            "with the 🌐 button below and try again 🙂")
        return
    action = payload["action"]
    try:
        if action == "ai":
            await _do_ai(update, payload, context)
        elif action == "download":
            await _do_download(update, payload, context)
        elif action == "mail_new":
            await _do_mail_new(update, payload, context)
        elif action == "mail_inbox":
            await _do_mail_inbox(update, payload, context)
        elif action == "mail_read":
            await _do_mail_read(update, payload)
        elif action == "law":
            await _do_law(update, payload, context)
        elif action == "story":
            await _do_story(update, context, payload)
        elif action in ("sports_sub", "sports_unsub"):
            await _do_sports(update, context, payload)
        elif action == "weather_sub":
            await _do_weather_sub(update, payload)
        elif action == "reminder":
            await _do_reminder(update, payload)
        elif action == "fake":
            from extensions.address import send_identity_message
            await send_identity_message(
                msg, payload["country"], payload["gender"])
        elif action == "info":
            from extensions.info import info_cmd
            await info_cmd(update, _ctx(context, [payload["query"]]))
        elif action == "coupon":
            from extensions.coupon import coupon_cmd
            await coupon_cmd(update, _ctx(context, [payload["store"]]))
        elif action == "rich":
            from extensions.richeditor import send_rich_html
            await send_rich_html(msg, payload["html"])
        elif action == "transcribe":
            await msg.reply_text(
                "🎙️ <b>Speech to Text</b>\n\n"
                "Send a voice message right here in chat — "
                "I'll listen and reply with what I heard. "
                "Bangla works too 🇧🇩",
                parse_mode="HTML")
        elif action == "send_file":
            await msg.reply_text(
                "📁 <b>Send a file</b>\n\n"
                "Attach the file right here in chat and tell "
                "me what to do with it — convert, PDF, OCR, "
                "sticker and more all work from chat 🔥",
                parse_mode="HTML")
    except Exception:
        logger.exception("web_app_data action failed: %s", action)
        try:
            await msg.reply_text(
                "❌ Something went wrong with that app request — "
                "try again in a moment 🙂")
        except Exception:
            pass


# SSRF guard: fixed tmpfiles.org host, validated code/name, capped size.
_FILE_CODE_RE = re.compile(r"^[A-Za-z0-9]{6,32}$")
_FILE_NAME_RE = re.compile(
    r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}\.(pdf|png|jpg|jpeg|webp)$",
    re.I)
_FILE_MAX = 49 * 1024 * 1024
_FILE_MAGIC = {
    "pdf": (b"%PDF",),
    "png": (b"\x89PNG",),
    "jpg": (b"\xff\xd8",),
    "jpeg": (b"\xff\xd8",),
    "webp": (b"RIFF",),
}


def _tmpfiles_get(requests, url, timeout):
    for _ in range(4):
        host = (urlparse(url).hostname or "").lower()
        if host not in ("tmpfiles.org", "www.tmpfiles.org"):
            raise ValueError("unexpected host")
        r = requests.get(url, stream=True, timeout=timeout,
                         allow_redirects=False)
        if r.status_code in (301, 302, 303, 307, 308) \
                and r.headers.get("Location"):
            url = urljoin(url, r.headers["Location"])
            r.close()
            continue
        return r
    raise ValueError("too many redirects")


def _fetch_tmpfile(code, filename):
    import requests
    landing = _tmpfiles_get(
        requests, f"https://tmpfiles.org/{code}/{filename}", 30)
    try:
        if landing.status_code != 200:
            raise ValueError(f"host returned {landing.status_code}")
        chunks, total = [], 0
        for chunk in landing.iter_content(65536):
            chunks.append(chunk)
            total += len(chunk)
            if total >= 2 * 1024 * 1024:
                break
        page = b"".join(chunks).decode("utf-8", "ignore")
    finally:
        landing.close()
    m = re.search(r'href="(?:https://tmpfiles\.org)?'
                  r'(/dl/[A-Za-z0-9._-]+/'
                  + re.escape(code) + r'/[^"]+)"', page)
    if not m:
        raise ValueError("direct link not found (expired?)")
    url = "https://tmpfiles.org" + m.group(1)
    with _tmpfiles_get(requests, url, 60) as r:
        if r.status_code != 200:
            raise ValueError(f"host returned {r.status_code}")
        ctype = (r.headers.get("content-type") or "").lower()
        if ctype and not (ctype.startswith(("application/pdf",
                                            "application/octet-stream",
                                            "image/", "binary/"))):
            raise ValueError("unexpected content type")
        chunks, total = [], 0
        for chunk in r.iter_content(262144):
            if not chunk:
                continue
            total += len(chunk)
            if total > _FILE_MAX:
                raise ValueError("file over 50 MB")
            chunks.append(chunk)
    data = b"".join(chunks)
    ext = filename.rsplit(".", 1)[-1].lower()
    magic = _FILE_MAGIC.get(ext, ())
    if magic and not any(data.startswith(m) for m in magic):
        raise ValueError("file content doesn't match its type")
    if ext == "webp" and data[8:12] != b"WEBP":
        raise ValueError("file content doesn't match its type")
    if not data:
        raise ValueError("empty file")
    return data


async def fetch_file_cmd(update: Update,
                         context: ContextTypes.DEFAULT_TYPE):
    from telegram import InputFile
    msg = update.message
    if msg is None:
        return
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        await msg.reply_text(
            "📄 App files arrive in private chat — open the "
            "bot there 🙂")
        return
    args = context.args or []
    if len(args) != 2 or not _FILE_CODE_RE.match(args[0]) \
            or not _FILE_NAME_RE.match(args[1]):
        await msg.reply_text(
            "📄 That file link didn't look right — finish "
            "the tool in the app again and it will send "
            "itself here 🙂")
        return
    if update.effective_user is not None and not _rate_ok(
            update.effective_user.id):
        await msg.reply_text(
            "⏳ One moment — too many app actions at once. "
            "Try again in a minute 🙂")
        return
    code, filename = args
    status = await Progress.send(msg, "📄 <b>Fetching your file…</b>")
    try:
        data = await asyncio.to_thread(
            _fetch_tmpfile, code, filename)
    except Exception as e:
        logger.warning("fetch_file failed: %s", e)
        try:
            await status.fail(
                "❌ Couldn't fetch that file — the temporary "
                "link may have expired. Run the tool in the "
                "app once more, or use /pdf here in chat 🙂")
        except Exception:
            pass
        return
    try:
        await msg.reply_document(
            InputFile(io.BytesIO(data), filename=filename),
            caption=f"📄 <b>{html.escape(filename)}</b>\n"
                    "Made in MarsAi 🔥",
            parse_mode="HTML")
        try:
            await status.finish()
        except Exception:
            pass
    except Exception:
        logger.exception("fetch_file send failed")
        try:
            await status.fail(
                "❌ Fetched it but Telegram refused the "
                "send — try the tool again 🙂")
        except Exception:
            pass


def register(app):
    if app.bot_data.get("_webapp_registered"):
        return
    app.bot_data["_webapp_registered"] = True
    app.add_handler(CommandHandler("app", app_cmd))
    # Group -1, not -2: owner tracking is a TypeHandler in -2 and
    # PTB runs only the first matching handler per group, so in -2
    # this tap handler never ran and the text fell through to AI.
    # -1 still runs after tracking (-2) and rate guard (-3), and
    # ApplicationHandlerStop keeps it away from group 0.
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.Text([OPEN_LABEL, BIG_LABEL]),
        open_bar_tap), group=-1)
    app.add_handler(CommandHandler("file", fetch_file_cmd))
    app.add_handler(MessageHandler(
        filters.StatusUpdate.WEB_APP_DATA, web_app_data))
