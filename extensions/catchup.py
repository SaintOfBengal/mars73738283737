import asyncio
import atexit
import html
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram.ext import CommandHandler, MessageHandler, filters

from extensions.ai import GROQ_MODELS, ask_groq_models
from extensions.common import (Progress, RateLimiter, get_cache,
                               key_file_path, load_json_state,
                               real_name, register_shutdown_hook,
                               save_json_state, truncate_html)

logger = logging.getLogger(__name__)

_STATE_FILE = Path(__file__).resolve().parent.parent / "catchup.json"

MAX_MESSAGES = 200
MAX_CHATS = 300
MAX_TEXT = 300
MIN_MESSAGES = 5
PROMPT_BUDGET = 12000
KEY_SNIPPET = 60

_DHAKA = ZoneInfo("Asia/Dhaka")

SUMMARIZER_INSTRUCTION = (
    "You are a group-chat summarizer. Summarize ONLY what is in the "
    "messages below — do not invent, guess, or add anything not present "
    "in them.\n"
    "Write in the same language as the messages (Bangla if the messages "
    "are mostly Bangla, English if mostly English).\n"
    "Use exactly two sections, short plain lines, no bullet "
    "symbols (no Markdown, no bold/italic markup):\n"
    "What was discussed\n"
    "Decisions made (short lines; if there are no clear decisions, "
    "write 'No clear decisions')\n"
    "End with a LAST line exactly in this format:\n"
    "KEY MESSAGES: <comma-separated numbers of the 3-5 most important "
    "messages, e.g. 12, 45, 78>"
)

_KEY_RE = re.compile(r"KEY MESSAGES:\s*([0-9,\s]+)", re.IGNORECASE)


def _load_store() -> dict:
    raw = load_json_state(_STATE_FILE) or {}
    store = {}
    cutoff = time.time() - 7 * 86400
    for key, entry in list(raw.items())[-MAX_CHATS:]:
        if not isinstance(entry, dict):
            continue
        msgs = []
        for m in entry.get("messages") or []:
            if not isinstance(m, dict) \
                    or not isinstance(m.get("text"), str):
                continue
            try:
                ts = datetime.fromisoformat(
                    m.get("time") or "").timestamp()
            except Exception:
                ts = None
            if ts is not None and ts < cutoff:
                continue
            msgs.append({
                "id": m.get("id"),
                "user": str(m.get("user") or "?")[:64],
                "text": m["text"][:MAX_TEXT],
                "time": m.get("time") or "",
            })
        summary = entry.get("summary")
        store[str(key)] = {
            "messages": msgs[-MAX_MESSAGES:],
            "summary": summary if isinstance(summary, dict) else None,
        }
    return store


_SAVE_LOCK = threading.Lock()
_SAVE_TASK = None
_SAVE_DIRTY = False
_LAST_SAVE = 0.0


def _save_store(store: dict) -> None:
    with _SAVE_LOCK:
        snapshot = {
            k: {"messages": list(v.get("messages") or []),
                "summary": (dict(v["summary"])
                            if isinstance(v.get("summary"), dict)
                            else None)}
            for k, v in list(store.items())
            if isinstance(v, dict)}
        save_json_state(_STATE_FILE, snapshot, indent=1)


def _schedule_save():
    global _SAVE_TASK, _SAVE_DIRTY
    _SAVE_DIRTY = True
    if _SAVE_TASK is not None and not _SAVE_TASK.done():
        return

    async def _later():
        global _SAVE_DIRTY, _LAST_SAVE
        failures = 0
        while _SAVE_DIRTY:
            wait = max(0.0, 5.0 - (time.time() - _LAST_SAVE))
            if wait:
                await asyncio.sleep(wait)
            _SAVE_DIRTY = False
            _LAST_SAVE = time.time()
            try:
                await asyncio.to_thread(_save_store, _STORE)
                failures = 0
            except Exception:
                failures += 1
                logger.warning("catchup save failed (attempt %d)",
                               failures, exc_info=True,
                               extra={"event": "catchup_save_failed"})
                if failures >= 5:
                    break
                _SAVE_DIRTY = True
                await asyncio.sleep(min(30, 2 ** failures))

    try:
        _SAVE_TASK = asyncio.create_task(_later())
    except RuntimeError:
        pass


_STORE: dict = _load_store()
_RENDER_CACHE = get_cache("catchup-render", maxsize=128, default_ttl=600)
_SUMMARY_LIMITER = RateLimiter(max_keys=2000)
# Fresh AI summaries are the expensive path: one per chat per 20s,
# cached replays stay free. Global command flood limits still apply.
_SUMMARY_LIMITS = ((1, 20.0), (6, 300.0))


def _flush_store_sync():
    try:
        _save_store(_STORE)
    except Exception:
        logger.warning("catchup shutdown flush failed", exc_info=True)


register_shutdown_hook(_flush_store_sync)
atexit.register(_flush_store_sync)


def _chat_data(chat_id: int) -> dict:
    key = str(chat_id)
    entry = _STORE.pop(key, None)
    if not isinstance(entry, dict):
        entry = {"messages": [], "summary": None}
    _STORE[key] = entry
    while len(_STORE) > MAX_CHATS:
        _STORE.pop(next(iter(_STORE)), None)
    msgs = entry.get("messages")
    if not isinstance(msgs, list):
        msgs = []
    entry["messages"] = [
        m for m in msgs
        if isinstance(m, dict) and isinstance(m.get("text"), str)
    ][-MAX_MESSAGES:]
    if not isinstance(entry.get("summary"), dict):
        entry["summary"] = None
    return entry


def _get_groq_key():
    key = (os.getenv("GROQ_API_KEY") or "").strip()
    if key:
        return key
    try:
        key = key_file_path("groq_key.txt").read_text(
            encoding="utf-8").strip()
    except Exception:
        key = ""
    return key or None


def _hhmm(iso_time: str) -> str:
    try:
        dt = datetime.fromisoformat(iso_time)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(_DHAKA).strftime("%H:%M")
    except Exception:
        return "??:??"


def _build_prompt(messages):
    budget = PROMPT_BUDGET
    chosen = []
    for idx in range(len(messages) - 1, -1, -1):
        text = messages[idx].get("text", "")
        cost = len(text) + len(str(messages[idx].get("user", ""))) + 24
        if chosen and budget - cost < 0:
            break
        budget -= cost
        chosen.append(idx)
    chosen.reverse()
    lines = [
        "Here are the recent messages from a group chat, numbered by "
        "their position in the list. Summarize them.\n"
    ]
    for idx in chosen:
        m = messages[idx]
        lines.append(
            f"[{idx + 1}] {m.get('user', '?')} "
            f"({_hhmm(m.get('time', ''))}): {m.get('text', '')}")
    return "\n".join(lines)


def _parse_key_messages(reply: str, count: int):
    m = _KEY_RE.search(reply)
    keys = []
    body = reply
    if m:
        body = _KEY_RE.sub("", reply).strip()
        for part in m.group(1).replace(",", " ").split():
            try:
                n = int(part)
            except ValueError:
                continue
            if 1 <= n <= count and n not in keys:
                keys.append(n)
        keys = keys[:5]
    return body, keys


def _render_output(messages, body, keys, chat_id, cached: bool) -> str:
    cache_key = (chat_id, len(messages),
                 messages[-1].get("id") if messages else None,
                 tuple(keys or ()), cached, hash(body or ""))
    hit = _RENDER_CACHE.get(cache_key)
    if hit is not None:
        return hit
    rendered = _render_output_uncached(messages, body, keys,
                                       chat_id, cached)
    return _RENDER_CACHE.set(cache_key, rendered)


def _render_output_uncached(messages, body, keys, chat_id,
                            cached: bool) -> str:
    n = len(messages)
    body = (body or "").strip()
    if len(body) > 3200:
        body = body[:3200].rsplit(" ", 1)[0] + "…"
    out = [f"🔥 <b>Summary — last {n} messages</b>\n\n"]
    out.append(html.escape(body))
    if keys:
        out.append("\n\n📌 <b>Key messages</b>")
        is_super = str(chat_id).startswith("-100")
        for num in keys:
            m = messages[num - 1]
            snippet = (m.get("text", "") or "")[:KEY_SNIPPET]
            if len(m.get("text", "")) > KEY_SNIPPET:
                snippet += "…"
            name = html.escape(str(m.get("user", "?"))[:64])
            snippet = html.escape(snippet)
            if is_super and isinstance(m.get("id"), int):
                link = (f"https://t.me/c/{str(chat_id)[4:]}/"
                        f"{m.get('id')}")
                out.append(f"\n<a href=\"{link}\">{name}</a>: {snippet}")
            else:
                out.append(f"\n<b>{name}</b>: {snippet}")
    if cached:
        out.append("\n\n<i>Cached summary — nothing new since "
                   "last time</i>")
    else:
        out.append("\n\n<i>Fresh summary</i>")
    return truncate_html("".join(out), 4000)


async def _collect(update, context):
    # Collector must never break other handlers in later groups.
    try:
        await _collect_inner(update)
    except Exception:
        logger.warning("catchup collect failed", exc_info=True,
                       extra={"event": "catchup_collect_failed"})


async def _collect_inner(update):
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    user = msg.from_user
    if user and user.is_bot:
        return
    text = msg.text or msg.caption
    if not text:
        return
    if text.startswith("/"):
        return
    entry = _chat_data(chat.id)
    if any(m.get("id") == msg.message_id
           for m in entry["messages"][-20:]):
        return  # replay/edit of an already-collected message
    entry["messages"].append({
        "id": msg.message_id,
        "user": real_name(user, "?")[:128],
        "text": text[:MAX_TEXT],
        "time": msg.date.isoformat() if msg.date else "",
    })
    entry["messages"] = entry["messages"][-MAX_MESSAGES:]
    _schedule_save()


_SUMMARY_LOCKS = {}


async def summary_cmd(update, context):
    msg = update.effective_message
    chat = update.effective_chat
    if not msg or not chat:
        return
    if chat.type not in ("group", "supergroup"):
        await msg.reply_text(
            "👥 <b>Group Summary</b>\n\n"
            "<code>/summary</code> works in groups — add me to a "
            "group and I'll keep track of the conversation, so you "
            "can catch up on what you missed anytime.",
            parse_mode="HTML")
        return
    lock = _SUMMARY_LOCKS.setdefault(chat.id, asyncio.Lock())
    if len(_SUMMARY_LOCKS) > 300:
        for cid in [c for c, lk in list(_SUMMARY_LOCKS.items())
                    if not lk.locked() and c != chat.id]:
            _SUMMARY_LOCKS.pop(cid, None)
    async with lock:
        await _summary_locked(update, msg, chat)


async def _summary_locked(update, msg, chat):
    entry = _chat_data(chat.id)
    messages = entry.get("messages", [])
    if len(messages) < MIN_MESSAGES:
        await msg.reply_text(
            "Not enough messages yet — I need a few more to catch you "
            f"up. ({len(messages)}/{MIN_MESSAGES} so far — keep "
            "chatting and try again in a bit. 💬)")
        return
    cached = entry.get("summary")
    if (isinstance(cached, dict)
            and isinstance(cached.get("body"), str)
            and cached.get("count") == len(messages)
            and cached.get("last_id") == messages[-1].get("id")):
        keys = [k for k in cached.get("keys", [])
                if isinstance(k, int) and not isinstance(k, bool)
                and 1 <= k <= len(messages)]
        await msg.reply_text(
            _render_output(messages, cached.get("body", ""),
                           keys, chat.id, cached=True),
            parse_mode="HTML", disable_web_page_preview=True)
        return
    ok, retry = _SUMMARY_LIMITER.check(f"summary:{chat.id}",
                                       _SUMMARY_LIMITS)
    if not ok:
        await msg.reply_text(
            "⏳ A fresh summary was just made — try again in "
            f"{max(1, int(retry + 0.999))}s.")
        return
    api_key = await asyncio.to_thread(_get_groq_key)
    if not api_key:
        await msg.reply_text(
            "❌ The AI key isn't set up yet, so I can't summarize. "
            "Add the key to private owner setup and try again.")
        return
    progress = await Progress.send(
        msg, "🔥 <b>Catching up on the conversation…</b>")
    try:
        answer, _model = await asyncio.to_thread(
            ask_groq_models, _build_prompt(messages), GROQ_MODELS,
            api_key, system_instruction=SUMMARIZER_INSTRUCTION)
    except Exception as e:
        logger.warning("summary AI failed: %s", str(e)[:200])
        await progress.fail(
            "❌ Couldn't summarize right now — try again in a bit.")
        return
    if not (answer or "").strip():
        await progress.fail(
            "❌ Got an empty summary. Try again in a bit.")
        return
    body, keys = _parse_key_messages(answer, len(messages))
    entry["summary"] = {
        "body": body,
        "keys": keys,
        "count": len(messages),
        "last_id": messages[-1].get("id"),
    }
    await asyncio.to_thread(_save_store, _STORE)
    await progress.finish()
    await msg.reply_text(
        _render_output(messages, body, keys, chat.id, cached=False),
        parse_mode="HTML", disable_web_page_preview=True)


def register(app):
    app.add_handler(CommandHandler("summary", summary_cmd))
    app.add_handler(CommandHandler("catchup", summary_cmd))
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & (filters.TEXT | filters.Caption()),
        _collect), group=1)
