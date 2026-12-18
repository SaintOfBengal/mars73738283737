import asyncio
import html
import io
import json
import re
import copy
import secrets
import tempfile
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes, MessageHandler, filters)

from extensions.ai import _groq_key, ask_groq_models
from extensions.common import (Progress, backup_corrupt_state,
                               load_json_state, missed_during_offline,
                               offline_label, queue_catchup,
                               render_card, save_json_state)

DH = ZoneInfo("Asia/Dhaka")
WHISPER_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
WHISPER_MODEL = "whisper-large-v3-turbo"
EXTRACT_MODELS = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
MAX_VOICE_MB = 20

_STATE_FILE = Path(__file__).resolve().parent.parent / "reminders.json"
MAX_ITEMS = 200

_APP = None
_TASKS = {}

_PENDING: dict = {}


_STATE_CACHE = {"key": None, "data": None}
_STATE_LOCK = threading.RLock()


def _state():
    with _STATE_LOCK:
        try:
            st = _STATE_FILE.stat()
            cache_key = (st.st_mtime_ns, st.st_size)
        except OSError:
            cache_key = None
        if cache_key is not None \
                and _STATE_CACHE["key"] == cache_key:
            return copy.deepcopy(_STATE_CACHE["data"])
        data = load_json_state(_STATE_FILE)
        if data is None:
            return {"items": [], "pending": {}}
        if not isinstance(data.get("items"), list):
            backup_corrupt_state(_STATE_FILE)
            return {"items": [], "pending": {}}
        data["items"] = [x for x in data["items"]
                         if isinstance(x, dict)]
        if not isinstance(data.get("pending"), dict):
            data["pending"] = {}
        if cache_key is not None:
            _STATE_CACHE.update(key=cache_key,
                                data=copy.deepcopy(data))
        return data


def _save_state(state):
    with _STATE_LOCK:
        state["pending"] = dict(_PENDING)
        if not save_json_state(_STATE_FILE, state, indent=1):
            _log("save FAILED")
        _STATE_CACHE.update(key=None, data=None)


def _load_pending():
    now = time.time()
    for pid, pend in _state()["pending"].items():
        if not isinstance(pend, dict) or not pend.get("text"):
            continue
        at = pend.get("at")
        if not isinstance(at, (int, float)):
            at = now
        if now - at < 7 * 86400:
            _PENDING[str(pid)] = pend


_load_pending()


def _new_id() -> str:
    # Collision-checked id: reuse would overwrite/cancel another reminder.
    taken = set(_PENDING) | set(_TASKS)
    try:
        taken |= {x.get("id") for x in _state()["items"]}
    except Exception:
        pass
    while True:
        rid = secrets.token_hex(4)
        if rid not in taken:
            return rid


def _parse_due(s):
    if not s:
        return None
    s = str(s).strip()
    try:
        dt = datetime.fromisoformat(s)
    except ValueError:
        try:
            dt = datetime.strptime(s, "%Y-%m-%d %H:%M")
        except ValueError:
            return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=DH)
    return dt.astimezone(DH)


def _fmt_due(dt):
    return dt.strftime("%a %d %b, %I:%M %p")


_DUR_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "ghonta": 3600,
    "d": 86400, "day": 86400, "days": 86400, "din": 86400,
    "w": 604800, "week": 604800, "weeks": 604800,
}
_DUR_TOKEN = (r"\d+(?:\.\d+)?\s*(?:seconds?|secs?|s|minutes?|mins?|m|"
              r"hours?|hrs?|h|ghonta|days?|din|d|weeks?|w)")
_DUR_SEQ = _DUR_TOKEN + r"(?:\s*(?:and|,)?\s*" + _DUR_TOKEN + r")*"
_CLOCK = r"(?:\d{1,2}(?::\d{2})?\s*(?:am|pm)|\d{1,2}:\d{2})"
_DAY_WORD = r"(?:today|tomorrow|ajke|aj|kalke|kal)"


def _duration_seconds(text):
    total = 0.0
    for num, unit in re.findall(
            r"(\d+(?:\.\d+)?)\s*([a-z]+)", text.lower()):
        total += float(num) * _DUR_SECONDS[unit]
    return total


def _clock_due(day_word, clock, now):
    m = re.fullmatch(r"(\d{1,2})(?::(\d{2}))?\s*(am|pm)?",
                     clock.strip().lower())
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2) or 0)
    if minute > 59:
        return None
    if m.group(3):
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if m.group(3) == "pm" else 0)
    elif hour > 23:
        return None
    due = now.replace(hour=hour, minute=minute, second=0,
                      microsecond=0)
    if (day_word or "").lower() in ("tomorrow", "kal", "kalke"):
        due += timedelta(days=1)
    elif due <= now:
        due += timedelta(days=1)
    return due


def _parse_local_reminder(raw):
    """Exact local parse for explicit times; (None, None) if unsure.

    Handles "2h study", "in 30 min call", "1h30m x", "drink water
    in 2h", "tomorrow 9pm study", "study at 21:30" — no API key,
    no guessing. Anything fuzzier falls through to the LLM path.
    """
    text = " ".join(str(raw or "").split())
    if not text:
        return None, None
    now = datetime.now(DH)
    patterns = (
        (r"(?:in\s+|after\s+)?(" + _DUR_SEQ
         + r")\s+(?:pore?\s+|later\s+)?(.+)", "dur"),
        (r"(.+?)\s+(?:in|after)\s+(" + _DUR_SEQ + r")", "dur_tail"),
        (r"(?:(" + _DAY_WORD + r")\s+)?(?:at\s+)?(" + _CLOCK
         + r")\s+(.+)", "clock"),
        (r"(.+?)\s+(?:(" + _DAY_WORD + r")\s+)?(?:at\s+)?("
         + _CLOCK + r")", "clock_tail"),
    )
    for pattern, kind in patterns:
        m = re.fullmatch(pattern, text, re.IGNORECASE)
        if not m:
            continue
        if kind == "dur":
            dur_text, task = m.group(1), m.group(2)
        elif kind == "dur_tail":
            task, dur_text = m.group(1), m.group(2)
        elif kind == "clock":
            day_word, clock, task = m.groups()
            due = _clock_due(day_word, clock, now)
            if due and task.strip():
                return task.strip()[:500], due
            continue
        else:
            task, day_word, clock = m.groups()
            due = _clock_due(day_word, clock, now)
            if due and task.strip():
                return task.strip()[:500], due
            continue
        seconds = _duration_seconds(dur_text)
        task = task.strip(" ,")
        if task and 0 < seconds <= 1825 * 86400:
            return task[:500], now + timedelta(seconds=seconds)
    return None, None


REPEATS = ("once", "daily", "weekly")


def _repeat_label(repeat):
    return {"daily": "🔁 Daily", "weekly": "🔁 Weekly"}.get(repeat, "")


def _next_repeat(due, repeat, after=None):
    step = timedelta(days=1 if repeat == "daily" else 7)
    after = after or datetime.now(DH)
    nxt = due + step
    while nxt <= after:
        nxt += step
    return nxt


def _transcribe(path: str, api_key: str) -> str:
    with open(path, "rb") as f:
        files = {"file": (Path(path).name, f, "audio/ogg")}
        data = {"model": WHISPER_MODEL, "response_format": "json",
                "prompt": "Bangla, Banglish and English mixed speech from Bangladesh."}
        r = requests.post(
            WHISPER_URL, files=files, data=data,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=120)
    if r.status_code != 200:
        raise RuntimeError(f"transcription failed ({r.status_code})")
    data = r.json()
    return str(data.get("text") or "").strip() \
        if isinstance(data, dict) else ""


EXTRACT_SYSTEM = (
    "You extract a task and its deadline from a message. The user "
    "speaks English, Banglish (Bangla in Latin letters), or Bangla "
    "script. Reply with ONLY a JSON object, no other text:\n"
    '{"task": "<the thing to do, in the user\'s language>", '
    '"due": "YYYY-MM-DD HH:MM" or null}\n'
    "Rules:\n"
    "- \"due\" is in Asia/Dhaka time, 24-hour format.\n"
    "- Resolve relative dates from the current time given. "
    "\"tomorrow\" = next day, \"Friday\" = the coming Friday, "
    "\"kal\" = tomorrow, \"raat 9ta\" = 21:00, \"shokal\" = morning, "
    "\"porer soptaho\" = next week, etc.\n"
    "- If the time is in the past, assume the NEXT occurrence.\n"
    "- If no time or deadline is mentioned, \"due\" is null.\n"
    "- Keep \"task\" short and clear, in the user's language.\n"
    "- If the message is not a task at all, both are null."
)


def _extract_task_time(text: str, api_key: str):
    now = datetime.now(DH)
    prompt = (
        f"Current time in Dhaka: {now.strftime('%Y-%m-%d %H:%M')} "
        f"({now.strftime('%A')}).\n"
        f"Message: \"{text}\""
    )
    answer, _model = ask_groq_models(
        prompt, EXTRACT_MODELS, api_key,
        system_instruction=EXTRACT_SYSTEM)
    m = re.search(r"\{.*\}", answer, re.DOTALL)
    if not m:
        return text.strip() or None, None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return text.strip() or None, None
    task = obj.get("task")
    task = task.strip()[:500] if isinstance(task, str) else None
    task = task or None
    due = _parse_due(obj.get("due"))
    _guard = 0
    while due is not None and due <= now and _guard < 370:
        due = due + timedelta(days=1)
        _guard += 1
    if due is not None and due <= now:
        due = None
    return task, due


# Application.create_task (asyncio tasks did not fire on phone); sweep is backup.
# Never schedule in register(): no event loop yet, crash kills the bot.

def _log(msg):
    print(f"[reminders] {msg}", flush=True)


def _create_task(coro):
    if _APP is not None:
        return _APP.create_task(coro)
    return asyncio.create_task(coro)


def _schedule(item):
    rid = item.get("id")
    if not rid:
        return
    old = _TASKS.pop(rid, None)
    if old is not None:
        old.cancel()
    if item.get("done") or item.get("fired"):
        return
    due = _parse_due(item.get("due"))
    if due is None:
        return
    now = datetime.now(DH)
    delay = max(0.0, (due - now).total_seconds())
    _log(f"schedule {rid} '{str(item.get('text', ''))[:30]}' "
         f"in {delay:.0f}s (due {_fmt_due(due)})")
    try:
        _TASKS[rid] = _create_task(_wait_and_deliver(item, delay))
    except RuntimeError as e:
        _log(f"schedule FAILED for {rid} ({e}) — sweep will cover it")


async def _wait_and_deliver(item, delay):
    try:
        await asyncio.sleep(delay)
    except asyncio.CancelledError:
        _log(f"cancelled {item['id']}")
        return
    finally:
        rid = item.get("id")
        if _TASKS.get(rid) is asyncio.current_task():
            _TASKS.pop(rid, None)
    await _deliver(item, missed=False)


# Guard double-send: scheduled task and sweep can fire together.
_DELIVERING = set()


async def _deliver(item, missed=False):
    if _APP is None:
        _log("deliver: no app")
        return
    rid = item.get("id")
    if not rid or rid in _DELIVERING:
        return
    _DELIVERING.add(rid)
    try:
        await _deliver_inner(item, missed)
    finally:
        _DELIVERING.discard(rid)


def _after_fire(state, cur, item, due):
    if cur.get("repeat") in ("daily", "weekly") \
            and not cur.get("done"):
        nxt = _next_repeat(due, cur["repeat"])
        cur["due"] = nxt.isoformat()
        cur["fired"] = False
        _save_state(state)
        item["due"] = cur["due"]
        item["fired"] = False
        _schedule(cur)
        _log(f"repeat {cur.get('id')} next {_fmt_due(nxt)}")
        return
    cur["fired"] = True
    _save_state(state)
    item["fired"] = True


async def _deliver_inner(item, missed=False):
    rid = item["id"]
    state = _state()
    cur = next((x for x in state["items"] if x.get("id") == rid), None)
    if cur is None:
        _log(f"deliver: {rid} not in state")
        return
    if cur.get("done") or cur.get("fired"):
        _log(f"deliver: {rid} already done/fired")
        return
    due = _parse_due(cur.get("due"))
    if due is None or not cur.get("chat_id") or not cur.get("text"):
        _log(f"deliver: {rid} is malformed, skipping")
        return
    if missed and missed_during_offline(due.timestamp()):
        head = offline_label(due.timestamp())
    elif missed:
        head = "⏰ <b>Missed reminder (bot was off)</b>"
    else:
        head = "⏰ <b>Reminder</b>"
    rep = _repeat_label(cur.get("repeat"))
    text = (f"{head}\n\n{html.escape(str(cur['text']))}\n\n"
            f"Due: <code>{_fmt_due(due)}</code>"
            + (f"\n{rep} — ✅ Done stops it" if rep else ""))
    kb = InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Done", callback_data=f"rem:done:{rid}"),
        InlineKeyboardButton("😴 Snooze 10m",
                             callback_data=f"rem:snooze:{rid}"),
        InlineKeyboardButton("😴 Snooze 1h",
                             callback_data=f"rem:snooze1h:{rid}"),
    ]])
    if missed and queue_catchup(
            _APP.bot, cur["chat_id"], text,
            buttons=[kb.inline_keyboard[0]],
            scheduled_ts=due.timestamp()):
        _after_fire(state, cur, item, due)
        _log(f"queued catch-up {rid}")
        return
    sent = False
    try:
        task = str(cur["text"]).strip()
        png = await asyncio.to_thread(
            lambda: render_card(
                "Missed Reminder" if missed else "Reminder",
                subtitle=task[:70],
                badge="DUE NOW",
                rows=[("Task", task[:44]),
                      ("Due", _fmt_due(due))]))
        if png and len(text) <= 1024:
            bio = io.BytesIO(png)
            bio.name = "reminder-card.png"
            await _APP.bot.send_photo(
                chat_id=cur["chat_id"], photo=bio, caption=text,
                parse_mode="HTML", reply_markup=kb)
            sent = True
    except Exception as e:
        _log(f"deliver: card failed for {rid}, text fallback: {e}")
    if not sent:
        try:
            await _APP.bot.send_message(
                chat_id=cur["chat_id"], text=text,
                parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            _log(f"deliver: send failed for {rid}: {e}")
            cur["fail_count"] = int(cur.get("fail_count") or 0) + 1
            if cur["fail_count"] >= 3:
                cur["fired"] = True
            _save_state(state)
            return
    _after_fire(state, cur, item, due)
    _log(f"delivered {rid} '{str(cur['text'])[:30]}'")


async def _sweep_overdue():
    state = _state()
    now = datetime.now(DH)
    for item in list(state["items"]):
        if item.get("done") or item.get("fired") or not item.get("due"):
            continue
        due = _parse_due(item.get("due"))
        if due is not None and due <= now:
            _log(f"sweep: delivering overdue {item.get('id')}")
            await _deliver(
                item, missed=(now - due).total_seconds() > 120)


def _reschedule_all():
    state = _state()
    now = datetime.now(DH)
    for item in state["items"]:
        if item.get("done") or item.get("fired") or not item.get("due"):
            continue
        due = _parse_due(item.get("due"))
        if due is None:
            continue
        try:
            if due <= now:
                _create_task(_deliver(item, missed=True))
            else:
                _schedule(item)
        except RuntimeError as e:
            _log(f"reschedule FAILED for {item.get('id')} ({e}) — "
                 "sweep will cover it")


def _ensure_scheduled():
    for rid in [r for r, t in _TASKS.items() if t.done()]:
        _TASKS.pop(rid, None)
    state = _state()
    for item in state["items"]:
        if item.get("done") or item.get("fired") or not item.get("due"):
            continue
        due = _parse_due(item.get("due"))
        if due is None or due <= datetime.now(DH):
            continue
        task = _TASKS.get(item.get("id"))
        if task is None or task.done():
            _schedule(item)


def _store_pending(user_id, chat_id, text, due, source) -> str:
    own = [k for k, v in _PENDING.items()
           if isinstance(v, dict) and v.get("user_id") == user_id]
    while len(own) >= 5:
        _PENDING.pop(own.pop(0), None)
    while len(_PENDING) >= 300:
        _PENDING.pop(next(iter(_PENDING)))
    pid = _new_id()
    _PENDING[pid] = {
        "user_id": user_id, "chat_id": chat_id, "text": text,
        "due": due.isoformat() if due else None, "source": source,
        "at": time.time()}
    _save_state(_state())
    return pid


def _confirm_text(text, due):
    t = f"📝 <b>Task</b>\n{html.escape(str(text))}"
    if due:
        t += f"\n\n⏰ When: <code>{_fmt_due(due)}</code>"
    else:
        t += ("\n\n⏰ When: <i>No time found</i>\n"
              "Tap 💾 Save to keep it as a task, or /remind to set a time.")
    return t


def _confirm_keyboard(pid, has_due):
    rows = []
    if has_due:
        rows.append([InlineKeyboardButton(
            "✅ Confirm & Set Reminder",
            callback_data=f"rem:confirm:{pid}")])
    rows.append([InlineKeyboardButton(
        "💾 Save as Task", callback_data=f"rem:save:{pid}")])
    rows.append([InlineKeyboardButton(
        "❌ Cancel", callback_data=f"rem:cancel:{pid}")])
    return InlineKeyboardMarkup(rows)


def _save_item(user_id, chat_id, text, due, source, repeat="once"):
    state = _state()
    if len(state["items"]) >= MAX_ITEMS:
        # Trim finished first: never drop a pending reminder for room.
        finished = [x for x in state["items"]
                    if x.get("done") or x.get("fired")]
        pending = [x for x in state["items"]
                   if not (x.get("done") or x.get("fired"))]
        overflow = len(state["items"]) - (MAX_ITEMS - 1)
        finished = finished[overflow:] if overflow > 0 else finished
        state["items"] = finished + pending
    item = {
        "id": _new_id(), "user_id": user_id, "chat_id": chat_id,
        "text": str(text)[:500], "due": due.isoformat() if due else None,
        "created": datetime.now(DH).isoformat(),
        "done": False, "fired": False, "snoozed": 0, "source": source,
        "repeat": repeat if repeat in REPEATS else "once"}
    state["items"].append(item)
    _save_state(state)
    return item


def create_exact(user_id, chat_id, text, ts, repeat="once",
                 source="app"):
    text = str(text or "").strip()[:500]
    if not text:
        return None, "⏰ Reminder-এর text টা লিখো আগে 🙂"
    if repeat not in REPEATS:
        return None, "⏰ Repeat option টা ঠিক নাই — আবার try করো 🙂"
    try:
        due = datetime.fromtimestamp(int(ts), DH)
    except (TypeError, ValueError, OverflowError, OSError):
        return None, "⏰ Time টা পড়তে পারলাম না — আবার select করো 🙂"
    now = datetime.now(DH)
    if due <= now:
        return None, (f"⏰ <code>{_fmt_due(due)}</code> তো পার হয়ে গেছে!\n"
                      "Future-এর একটা time select করো 🙂")
    if due > now + timedelta(days=1825):
        return None, "⏰ 5 বছরের বেশি দূরে reminder দেওয়া যায় না 🙂"
    item = _save_item(user_id, chat_id, text, due, source, repeat)
    _schedule(item)
    rep = _repeat_label(repeat)
    msg = (f"✅ <b>Reminder set!</b>\n\n"
           f"📝 {html.escape(text)}\n"
           f"⏰ When: <code>{_fmt_due(due)}</code>"
           + (f"\n{rep}" if rep else "")
           + "\n\n<i>Bot off থাকলেও memory থেকে on হলেই "
             "catch-up পেয়ে যাবে। /reminders-এ সব দেখা যাবে।</i>")
    return item, msg


def _exact_kb(item):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("✅ Done",
                             callback_data=f"rem:done:{item['id']}"),
        InlineKeyboardButton("🗑 Delete",
                             callback_data=f"rem:del:{item['id']}"),
    ]])


async def remindat_cmd(update: Update,
                       context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if len(args) < 3 or not str(args[0]).isdigit():
        await update.message.reply_text(
            "⏰ App থেকে date + time select করে Set চাপো 🙂")
        return
    item, msg = create_exact(
        update.effective_user.id, update.effective_chat.id,
        " ".join(args[2:]), int(args[0]), args[1], "app")
    await update.message.reply_text(
        msg, parse_mode="HTML",
        reply_markup=_exact_kb(item) if item else None)


async def handle_start_payload(update, context, payload):
    m = re.fullmatch(r"rem_(\d{9,11})_([odw])_([A-Za-z0-9_-]{1,48})",
                     payload or "")
    if not m:
        await update.message.reply_text(
            "⏰ That reminder link didn't look right — "
            "app থেকে আবার Set চাপো 🙂")
        return
    import base64
    try:
        raw = base64.urlsafe_b64decode(
            m.group(3) + "=" * (-len(m.group(3)) % 4))
        text = raw.decode("utf-8")
    except Exception:
        await update.message.reply_text(
            "⏰ That reminder link didn't look right — "
            "app থেকে আবার Set চাপো 🙂")
        return
    repeat = {"o": "once", "d": "daily", "w": "weekly"}[m.group(2)]
    item, msg = create_exact(
        update.effective_user.id, update.effective_chat.id,
        text, int(m.group(1)), repeat, "app")
    await update.message.reply_text(
        msg, parse_mode="HTML",
        reply_markup=_exact_kb(item) if item else None)


_VOICE_AT = {}


async def voice_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.effective_message
    if msg is None or update.effective_user is None:
        return
    if not update.effective_chat \
            or update.effective_chat.type != "private":
        return  # voice auto-trigger is inbox-only, never groups
    _uid = update.effective_user.id
    if time.time() - _VOICE_AT.get(_uid, 0) < 5:
        return
    _VOICE_AT[_uid] = time.time()
    if len(_VOICE_AT) > 1000:
        _VOICE_AT.clear()
    voice = msg.voice
    if voice is None:
        return
    api_key = _groq_key()
    if not api_key:
        await msg.reply_text(
            "❌ Voice reminders need a Groq key.\n\n"
            "Get one free at https://console.groq.com/keys and save it "
            "in private owner setup (just the key, nothing else), "
            "then restart the bot.")
        return
    size = getattr(voice, "file_size", 0) or 0
    if size > MAX_VOICE_MB * 1024 * 1024:
        await msg.reply_text(
            f"❌ That voice note is over {MAX_VOICE_MB} MB — "
            "Telegram won't let the bot download it. "
            "Send a shorter voice note.")
        return
    status = await Progress.send(msg, "🎙️ <b>Listening…</b>",
                                 "Transcribing your voice note")
    tmp = None
    mp3 = None
    try:
        f = await voice.get_file(
            read_timeout=120, write_timeout=60,
            connect_timeout=30, pool_timeout=30)
        suffix = ".ogg"
        with tempfile.NamedTemporaryFile(
                suffix=suffix, delete=False) as tf:
            tmp = tf.name
        await f.download_to_drive(
            tmp, read_timeout=300, write_timeout=60,
            connect_timeout=30, pool_timeout=30)
        try:
            text = await asyncio.to_thread(_transcribe, tmp, api_key)
        except RuntimeError as e:
            # Retry via ffmpeg only on container rejection; auth/quota would fail again.
            import shutil
            import subprocess
            if "(400)" not in str(e) or not shutil.which("ffmpeg"):
                raise
            mp3 = tmp + ".mp3"
            # ffmpeg off the event loop or the bot freezes while converting.
            conv = await asyncio.to_thread(
                subprocess.run,
                ["ffmpeg", "-y", "-i", tmp, "-codec:a", "libmp3lame",
                 "-q:a", "4", mp3],
                capture_output=True, timeout=60)
            if conv.returncode != 0:
                tail = conv.stderr.decode("utf-8", "replace")[-200:]
                raise RuntimeError(
                    f"ffmpeg couldn't convert the audio: {tail}")
            text = await asyncio.to_thread(_transcribe, mp3, api_key)
        if not text:
            await status.fail(
                "❌ I couldn't hear anything in that voice note. "
                "Try again, a bit louder.")
            return
        heard = text if len(text) <= 600 else text[:597] + "…"
        task, due = await asyncio.to_thread(
            _extract_task_time, text, api_key)
        if not task:
            await status.fail(
                f"🎙️ I heard: <i>{html.escape(heard)}</i>\n\n"
                "That doesn't sound like a task. Try a voice note like "
                "\"Friday 8pm submit assignment\".")
            return
        pid = _store_pending(
            update.effective_user.id, update.effective_chat.id,
            task, due, "voice")
        await status.finish()
        await msg.reply_text(
            f"🎙️ I heard: <i>{html.escape(heard)}</i>\n\n"
            + _confirm_text(task, due),
            parse_mode="HTML",
            reply_markup=_confirm_keyboard(pid, due is not None))
    except Exception as e:
        await status.fail(
            f"❌ Voice reminder failed: {html.escape(str(e))}")
    finally:
        for p in (tmp, mp3):
            if p:
                try:
                    Path(p).unlink(missing_ok=True)
                except Exception:
                    pass


async def remind_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "⏰ <b>Set a reminder</b>\n\n"
            "Usage: <code>/remind &lt;when&gt; &lt;task&gt;</code>\n"
            "Example: <code>/remind 2h study CPC</code>\n"
            "Example: <code>/remind tomorrow 9pm study CPC</code>\n"
            "Example: <code>/remind friday 8pm submit assignment</code>"
            "\n\nOr just send a voice note — I'll figure out the task "
            "and time from it.", parse_mode="HTML")
        return
    raw = " ".join(context.args).strip()
    task, due = _parse_local_reminder(raw)
    status = None
    if not task:
        api_key = _groq_key()
        if not api_key:
            await update.message.reply_text(
                "❌ I couldn't read that time.\n\n"
                "Try <code>/remind 2h study CPC</code> or "
                "<code>/remind tomorrow 9pm study CPC</code>.\n"
                "Free-form times also work with a Groq key in "
                "private owner setup (free at console.groq.com/keys).")
            return
        status = await Progress.send(
            update.message, "⏰ <b>Reading the time…</b>")
        try:
            task, due = await asyncio.to_thread(
                _extract_task_time, raw, api_key)
        except Exception as e:
            await status.fail(
                f"❌ Couldn't read that: {html.escape(str(e))}")
            return
    if not task:
        await status.fail(
            "❌ That doesn't sound like a task. Try:\n"
            "/remind tomorrow 9pm study CPC")
        return
    pid = _store_pending(
        update.effective_user.id, update.effective_chat.id,
        task, due, "text")
    if status is not None:
        await status.finish()
    await update.message.reply_text(
        _confirm_text(task, due), parse_mode="HTML",
        reply_markup=_confirm_keyboard(pid, due is not None))


async def task_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "📝 <b>Save a task</b>\n\n"
            "Usage: <code>/task &lt;text&gt;</code>\n"
            "Example: <code>/task buy Constitutional Law book</code>",
            parse_mode="HTML")
        return
    text = " ".join(context.args).strip()[:500]
    _save_item(
        update.effective_user.id, update.effective_chat.id,
        text, None, "text")
    await update.message.reply_text(
        f"💾 Task saved:\n{html.escape(text)}\n\n"
        "See them with /tasks. Set a time with /remind.",
        parse_mode="HTML")


async def tasks_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    items = [x for x in _state()["items"]
             if x.get("user_id") == uid and not x.get("done")]
    if not items:
        await update.message.reply_text(
            "📝 No open tasks.\n\nSend a voice note or use /remind "
            "or /task to add one.")
        return
    shown = items[-15:]
    lines = [f"📝 <b>Your tasks</b> ({len(items)} open)", ""]
    rows = []
    for i, x in enumerate(shown, 1):
        text = str(x.get("text") or "—")[:140]
        due = _parse_due(x.get("due"))
        when = f"\n   ⏰ <code>{_fmt_due(due)}</code>" if due else ""
        rep = _repeat_label(x.get("repeat"))
        lines.append(f"{i}. {html.escape(text)}{when}"
                     + (f" {rep}" if rep else ""))
        if x.get("id"):
            rows.append([
                InlineKeyboardButton(
                    f"✅ {text[:24]}",
                    callback_data=f"rem:done:{x['id']}"),
                InlineKeyboardButton(
                    "🗑 Delete", callback_data=f"rem:del:{x['id']}")])
    if len(items) > len(shown):
        lines.append(f"\n<i>Showing the latest {len(shown)} — "
                     "finish some to see older ones.</i>")
    await update.message.reply_text(
        "\n".join(lines), parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(rows) if rows else None)


async def reminders_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    uid = update.effective_user.id
    now = datetime.now(DH)
    items = [x for x in _state()["items"]
             if x.get("user_id") == uid and not x.get("done")
             and not x.get("fired") and x.get("due")]
    items = [x for x in items if _parse_due(x.get("due")) is not None]
    if not items:
        await update.message.reply_text(
            "⏰ No upcoming reminders.\n\n"
            "Send a voice note or use /remind to set one.")
        return
    items.sort(key=lambda x: _parse_due(x["due"]))
    lines = [f"⏰ <b>Your reminders</b> ({len(items)})", ""]
    rows = []
    for i, x in enumerate(items[:15], 1):
        text = str(x.get("text") or "—")[:140]
        due = _parse_due(x["due"])
        tag = " (missed)" if due <= now and not x.get("fired") else ""
        rep = _repeat_label(x.get("repeat"))
        lines.append(
            f"{i}. {html.escape(text)}\n"
            f"   ⏰ <code>{_fmt_due(due)}</code>{tag}"
            + (f" {rep}" if rep else ""))
        if x.get("id"):
            rows.append([
                InlineKeyboardButton(
                    f"✅ {text[:20]}",
                    callback_data=f"rem:done:{x['id']}"),
                InlineKeyboardButton(
                    "😴 10m", callback_data=f"rem:snooze:{x['id']}"),
                InlineKeyboardButton(
                    "🗑", callback_data=f"rem:del:{x['id']}")])
    if len(items) > 15:
        lines.append(f"\n<i>Showing the next 15 of {len(items)}.</i>")
    await update.message.reply_text(
        "\n".join(lines), parse_mode="HTML",
        reply_markup=InlineKeyboardMarkup(rows) if rows else None)


async def _edit_result(q, text):
    try:
        if q.message is not None and getattr(q.message, "photo", None):
            await q.edit_message_caption(
                caption=text[:1024], parse_mode="HTML")
        else:
            await q.edit_message_text(text, parse_mode="HTML")
    except Exception:
        pass


async def rem_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    if len(parts) < 3:
        await q.answer()
        return
    action, rid = parts[1], parts[2]
    tapper = q.from_user.id if q.from_user else None
    answered = False

    async def answer(text=None):
        # Answer each tap exactly once: Telegram rejects a second answer.
        nonlocal answered
        if answered:
            return
        answered = True
        try:
            await q.answer(text)
        except Exception:
            pass

    if action in ("confirm", "save", "cancel"):
        pend = _PENDING.get(rid)
        if not pend:
            await answer("This one expired — send it again.")
            return
        if pend.get("user_id") != tapper:
            await answer("This isn't your reminder 🙂")
            return
        if action == "cancel":
            _PENDING.pop(rid, None)
            _save_state(_state())
            await answer("Cancelled")
            try:
                await q.edit_message_text("❌ Cancelled.")
            except Exception:
                pass
            return
        due = _parse_due(pend.get("due")) if action == "confirm" else None
        if action == "confirm" and due is not None \
                and due <= datetime.now(DH):
            await answer("That time already passed — set it again 🙂",
                         )
            return
        item = _save_item(
            pend["user_id"], pend["chat_id"], pend["text"], due,
            pend["source"])
        _PENDING.pop(rid, None)
        _save_state(_state())
        if due:
            _schedule(item)
            msg = (f"✅ <b>Reminder set!</b>\n\n"
                   f"📝 {html.escape(str(item['text']))}\n"
                   f"⏰ When: <code>{_fmt_due(due)}</code>\n\n"
                   f"<i>I'll remind you here — even if I'm offline "
                   f"then, you'll get it as a catch-up when I'm "
                   f"back.</i>")
        else:
            msg = (f"💾 <b>Task saved</b>\n"
                   f"{html.escape(str(item['text']))}\n\n"
                   f"Set a time with /remind, or see /tasks.")
        await answer("Saved ✅")
        try:
            await q.edit_message_text(msg, parse_mode="HTML")
        except Exception:
            pass
        return

    state = _state()
    item = next((x for x in state["items"] if x.get("id") == rid), None)
    if not item:
        await answer("That reminder is gone.")
        return
    if item.get("user_id") != tapper:
        await answer("This isn't your reminder 🙂")
        return
    if action == "done":
        item["done"] = True
        _save_state(state)
        old = _TASKS.pop(rid, None)
        if old is not None:
            old.cancel()
        await answer("Done ✅")
        await _edit_result(
            q, f"✅ Done: {html.escape(str(item.get('text') or ''))}")
        return
    if action == "del":
        state["items"] = [x for x in state["items"]
                          if x.get("id") != rid]
        _save_state(state)
        old = _TASKS.pop(rid, None)
        if old is not None:
            old.cancel()
        await answer("Deleted 🗑")
        await _edit_result(
            q, f"🗑 Deleted: {html.escape(str(item.get('text') or ''))}")
        return
    if action in ("snooze", "snooze1h"):
        mins = 10 if action == "snooze" else 60
        new_due = datetime.now(DH) + timedelta(minutes=mins)
        item["due"] = new_due.isoformat()
        item["fired"] = False
        item["done"] = False
        item["fail_count"] = 0
        _sn = item.get("snoozed")
        item["snoozed"] = (_sn if isinstance(_sn, int) else 0) + 1
        _save_state(state)
        _schedule(item)
        await answer(f"Snoozed {mins}m 😴")
        await _edit_result(
            q,
            f"😴 Snoozed {mins}m: "
            f"{html.escape(str(item.get('text') or ''))}\n"
            f"⏰ New time: <code>{_fmt_due(new_due)}</code>")
        return
    await answer()


_LAST_SWEEP = [0.0]


async def sweep_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if time.time() - _LAST_SWEEP[0] < 30:
        return
    _LAST_SWEEP[0] = time.time()
    try:
        _ensure_scheduled()
        await _sweep_overdue()
    except Exception as e:
        _log(f"sweep error: {e}")


def register(app):
    global _APP
    _APP = app
    prev_post_init = getattr(app, "post_init", None)

    async def _post_init_with_reminders(application):
        if prev_post_init is not None:
            await prev_post_init(application)
        try:
            _reschedule_all()
        except Exception as e:
            _log(f"post_init reschedule error: {e}")

    app.post_init = _post_init_with_reminders
    app.add_handler(MessageHandler(
        filters.VOICE & filters.ChatType.PRIVATE, voice_handler), group=0)
    app.add_handler(CommandHandler("remind", remind_cmd))
    app.add_handler(CommandHandler("remindat", remindat_cmd))
    app.add_handler(CommandHandler("task", task_cmd))
    app.add_handler(CommandHandler("tasks", tasks_cmd))
    app.add_handler(CommandHandler("reminders", reminders_cmd))
    app.add_handler(CallbackQueryHandler(
        rem_callback, pattern="^rem:"))
    app.add_handler(MessageHandler(filters.ALL, sweep_handler),
                    group=1)
