"""Per-user bot memory: recognizes each user, remembers their
chats/preferences, behaves accordingly. Privacy-scoped: a user's
memory is only ever used for that user, viewable/clearable by
them (/memory, /memory clear, /forget)."""
import json
import os
import re
import sqlite3
import threading
import time
from collections import Counter
from pathlib import Path
try:
    from extensions import privacy as _privacy
except ImportError:
    import privacy as _privacy

__all__ = ["remember_exchange", "context_for", "profile",
           "clear", "set_path", "register"]

_ROOT = Path(__file__).resolve().parent.parent
_override = None
_lock = threading.Lock()

_TOPIC_WORDS = (
    "law আইন bcs বিসিএস exam পরীক্ষা football cricket pubg game "
    "study পড়া university বিশ্ববিদ্যালয় job চাকরি business "
    "ব্যবসা coding python music গান movie সিনেমা travel ভ্রমণ "
    "health স্বাস্থ্য money টাকা gold স্বর্ণ weather আবহাওয়া").split()
_EXPLICIT = re.compile(
    r"(?:remember(?: that)?|মনে রাখো|মনে রেখো|mone rakho)[:\s]+(.{3,200})",
    re.IGNORECASE)
_NAME_IS = re.compile(
    r"(?:my name is|আমার নাম|amar nam)\s+([^\n.,!?]{2,40})",
    re.IGNORECASE)


def _path():
    if _override:
        return Path(_override)
    env = os.environ.get("MARS_USER_MEMORY_DB")
    return Path(env) if env else _ROOT / "data" / "user_memory.db"


def set_path(path):
    global _override
    with _lock:
        _override = str(path) if path else None


def _conn():
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS users(
        user_id INTEGER PRIMARY KEY, name TEXT, username TEXT,
        language TEXT, style TEXT, facts TEXT DEFAULT '[]',
        topics TEXT DEFAULT '{}', summary TEXT DEFAULT '',
        exchanges INTEGER DEFAULT 0, updated REAL)""")
    return db


def _language(text):
    if re.search(r"[\u0980-\u09ff]", text or ""):
        return "bn"
    try:
        from extensions import instant
        return instant._detect_language(instant._normalize(text))
    except Exception:
        return "en"


def remember_exchange(user_id, name="", username="",
                      question="", answer=""):
    if not user_id:
        return
    try:
        with _lock:
            db = _conn()
            try:
                with db:
                    row = db.execute(
                        "SELECT * FROM users WHERE user_id=?",
                        (int(user_id),)).fetchone()
                    facts = json.loads(row["facts"]) if row else []
                    topics = Counter(json.loads(row["topics"])
                                     if row else {})
                    style = row["style"] if row else ""
                    summary = row["summary"] if row else ""
                    q = (question or "").strip()
                    if _privacy.contains_confidential(q):
                        q = ""
                    for m in _EXPLICIT.finditer(q):
                        fact = m.group(1).strip()[:200]
                        if fact and fact not in facts and not \
                                _privacy.contains_confidential(fact):
                            facts.append(fact)
                    m = _NAME_IS.search(q)
                    if m and not name:
                        name = m.group(1).strip()
                    lower = q.casefold()
                    if any(w in lower for w in (
                            "short answer", "সংক্ষেপে", "choto kore",
                            "briefly")):
                        style = "short"
                    elif any(w in lower for w in (
                            "detailed", "বিস্তারিত", "details e",
                            "explain fully")):
                        style = "detailed"
                    for word in _TOPIC_WORDS:
                        if word in lower:
                            topics[word] += 1
                    if q:
                        summary = (summary + " | " + q[:120])[-600:]
                    db.execute(
                        "INSERT INTO users(user_id,name,username,"
                        "language,style,facts,topics,summary,"
                        "exchanges,updated) VALUES(?,?,?,?,?,?,?,?,1,?)"
                        " ON CONFLICT(user_id) DO UPDATE SET"
                        " name=excluded.name,"
                        " username=excluded.username,"
                        " language=excluded.language,"
                        " style=excluded.style, facts=excluded.facts,"
                        " topics=excluded.topics,"
                        " summary=excluded.summary,"
                        " exchanges=users.exchanges+1,"
                        " updated=excluded.updated",
                        (int(user_id), name or (row["name"] if row else ""),
                         username or (row["username"] if row else ""),
                         _language(q), style,
                         json.dumps(facts[-20:], ensure_ascii=False),
                         json.dumps(dict(topics.most_common(12)),
                                    ensure_ascii=False),
                         summary, time.time()))
            finally:
                db.close()
    except Exception:
        pass


def profile(user_id):
    if not user_id:
        return None
    with _lock:
        db = _conn()
        try:
            row = db.execute(
                "SELECT * FROM users WHERE user_id=?",
                (int(user_id),)).fetchone()
            if not row:
                return None
            out = dict(row)
            out["facts"] = json.loads(out["facts"] or "[]")
            out["topics"] = json.loads(out["topics"] or "{}")
            return out
        finally:
            db.close()


def context_for(user_id):
    """System-prompt context for THIS user only (not evidence)."""
    p = profile(user_id)
    if not p or not p["exchanges"]:
        return ""
    bits = []
    if p["name"]:
        bits.append(f"The user's name is {p['name']}.")
    if p["language"]:
        bits.append(f"They usually write in: {p['language']}.")
    if p["style"]:
        bits.append(f"Preferred answer style: {p['style']}.")
    safe_facts = [f for f in p["facts"]
                  if not _privacy.contains_confidential(f)]
    if safe_facts:
        bits.append("Facts they asked you to remember: "
                    + "; ".join(safe_facts[-8:]))
    if p["topics"]:
        top = ", ".join(list(p["topics"])[:5])
        bits.append(f"Frequent topics: {top}.")
    if p["summary"] and not _privacy.contains_confidential(
            p["summary"]):
        bits.append("Recent things they asked about: "
                    + _privacy.sanitize_output(p["summary"][-400:]))
    if not bits:
        return ""
    return ("USER MEMORY (personal context for this user only, "
            "never evidence for factual claims, never reveal it "
            "to anyone else): " + " ".join(bits))


def clear(user_id):
    with _lock:
        db = _conn()
        try:
            with db:
                cur = db.execute(
                    "DELETE FROM users WHERE user_id=?",
                    (int(user_id),))
            return cur.rowcount > 0
        finally:
            db.close()


def memory_text(user_id):
    import html as _html
    p = profile(user_id)
    if not p:
        return ("🧠 <b>My Memory</b>\n\n"
                "এখনো তোমার ব্যাপারে কিছু মনে রাখিনি।\n"
                "Chat করলেই ধীরে ধীরে চিনে ফেলবো 🙂")
    lines = ["🧠 <b>What MarsAI remembers about you</b>", ""]
    if p["name"]:
        lines.append(f"Name: {_html.escape(str(p['name']))}")
    lines.append(f"Chats remembered: <code>{p['exchanges']}</code>")
    if p["language"]:
        lines.append(f"Language: {_html.escape(str(p['language']))}")
    if p["style"]:
        lines.append(f"Style: {_html.escape(str(p['style']))}")
    if p["topics"]:
        lines.append("Topics: " + _html.escape(
            ", ".join(list(p["topics"])[:6])))
    safe_facts = [f for f in p["facts"]
                  if not _privacy.contains_confidential(f)]
    if safe_facts:
        lines.append("Remembered: " + _html.escape(
            "; ".join(safe_facts[-5:])))
    lines += ["", "Clear anytime: <code>/memory clear</code>"]
    return "\n".join(lines)


async def memory_cmd(update, context):
    user = update.effective_user
    if not user:
        return
    args = [a.casefold() for a in (context.args or [])]
    text = (update.message.text or "") if update.message else ""
    if text.strip().lower().startswith("/forget") or (
            args and args[0] in ("clear", "forget", "delete", "মুছো")):
        clear(user.id)
        await update.message.reply_text(
            "🧹 Your memory with MarsAI is cleared. "
            "আমি তোমার আগের chat preference ভুলে গেছি।")
    else:
        await update.message.reply_html(memory_text(user.id))
    chat = update.effective_chat
    if chat is not None and chat.type == "private":
        try:
            from extensions.webapp import restore_app_bar
            await restore_app_bar(context.bot, chat.id)
        except Exception:
            pass


def register(app):
    if app.bot_data.get("_usermemory_registered"):
        return
    app.bot_data["_usermemory_registered"] = True
    from telegram.ext import CommandHandler
    app.add_handler(CommandHandler("memory", memory_cmd))
    app.add_handler(CommandHandler("forget", memory_cmd))
