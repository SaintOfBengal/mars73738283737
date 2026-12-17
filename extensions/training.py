"""Mars AI Training Grounds.

Learning pipeline: verified answers actually delivered to users
become candidates; stable, evidence-backed ones are promoted into
the Instant Answers bank (data/learned_answers.jsonl) so future
eligible matches answer locally with zero provider calls.

Privacy: no user ids, chat ids or raw transcripts are stored.
Candidates keep only the standalone public question, the concise
answer, and the evidence (source title/url/passage) that verified
it. A delivered sentence is never evidence by itself: promotion
requires the same source support the live flow validated.
"""
import hashlib
import html
import json
import os
import queue
import re
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo
try:
    from extensions import privacy as _privacy
except ImportError:
    import privacy as _privacy

__all__ = ["capture_async", "capture_sync", "evaluate", "stats",
           "list_candidates", "approve", "reject", "disable",
           "restore", "edit_answer", "report", "note_hit",
           "export_jsonl", "set_paths", "register"]

_ROOT = Path(__file__).resolve().parent.parent
_db_override = None
_export_override = None
_lock = threading.Lock()
_queue = queue.Queue(maxsize=200)
_worker_started = False

_PERSONAL = re.compile(
    r"\b(my|mine|amar|amr|আমার|আমাকে|আমি)\b|@\w{3,}|"
    r"[\w.+-]+@[\w-]+\.[\w.]+|\b01[3-9]\d{8}\b|\b\d{10,}\b",
    re.IGNORECASE)
_FORCE_SAVE = (
    "remember this", "save this as fact", "memorize this",
    "মনে রাখো", "মনে রাখ", "সেভ করে রাখো", "mone rakho",
    "training e dao", "bank e dao")
_CREATIVE = (
    "write a poem", "write a story", "কবিতা লেখো", "গল্প লেখো",
    "compose", "draft my", "আমার জন্য লেখো")
_OFFICIAL_SUFFIX = (".gov.bd", ".gov", ".edu.bd", ".edu",
                    ".ac.bd", ".mil.bd")
_LOW_QUALITY = ("youtube.com", "youtu.be", "facebook.com",
                "tiktok.com", "instagram.com", "x.com",
                "twitter.com", "blogspot.", "wordpress.com")


def _db_path():
    if _db_override:
        return Path(_db_override)
    env = os.environ.get("MARS_TRAINING_DB")
    return Path(env) if env else _ROOT / "data" / "training.db"


def _export_path():
    if _export_override:
        return Path(_export_override)
    env = os.environ.get("MARS_LEARNED_DATA")
    return Path(env) if env else _ROOT / "data" / "learned_answers.jsonl"


def set_paths(db_path=None, export_path=None):
    """Test hook: point storage at temp files."""
    global _db_override, _export_override
    with _lock:
        _db_override = str(db_path) if db_path else None
        _export_override = str(export_path) if export_path else None


def _conn():
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=10)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA journal_mode=WAL")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS candidates(
            id TEXT PRIMARY KEY, event_id TEXT UNIQUE,
            question TEXT, answer TEXT, language TEXT,
            category TEXT, scope TEXT, sources TEXT,
            status TEXT, reason TEXT, reports INTEGER DEFAULT 0,
            hits INTEGER DEFAULT 0, created REAL, updated REAL);
        CREATE TABLE IF NOT EXISTS revisions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            candidate_id TEXT, action TEXT, snapshot TEXT, ts REAL);
        CREATE TABLE IF NOT EXISTS counters(
            key TEXT PRIMARY KEY, value INTEGER DEFAULT 0);
    """)
    return db


def _now():
    return time.time()


def _today():
    return datetime.now(ZoneInfo("Asia/Dhaka")).date().isoformat()


def _norm(text):
    try:
        from extensions import instant
        return instant._normalize(text)
    except Exception:
        return re.sub(r"\s+", " ", str(text or "").casefold()).strip()


def _is_fresh(question):
    try:
        from extensions import instant
        return instant._is_fresh(instant._normalize(question))
    except Exception:
        return bool(re.search(
            r"\b(today|now|latest|current|আজ|এখন|বর্তমান)\b",
            question or "", re.IGNORECASE))


def _domain(url):
    try:
        return (urlparse(url).hostname or "").casefold()
    except Exception:
        return ""


def _clean_sources(sources):
    out = []
    for s in sources or []:
        if not isinstance(s, dict):
            continue
        url = str(s.get("url") or "").strip()
        if not url.startswith(("http://", "https://")):
            continue
        passage = str(s.get("support") or s.get("content")
                      or "").strip()[:1200]
        out.append({
            "title": str(s.get("title") or _domain(url))[:200],
            "url": url,
            "evidence": passage,
            "published_date": s.get("published_date"),
        })
    return out[:6]


def _numbers(text):
    return set(re.findall(r"\d+(?:\.\d+)?[a-z]?", _norm(text)))


def _support_ok(answer, sources):
    """Every number in the answer must appear in cited evidence,
    and evidence must actually overlap the answer's content."""
    evidence = " ".join(
        f"{s['title']} {s['evidence']}" for s in sources)
    if len(evidence.strip()) < 40:
        return False, "evidence passage too thin"
    missing = _numbers(answer) - _numbers(evidence)
    if missing:
        return False, f"numbers not in evidence: {sorted(missing)}"
    stop = set("the a an of in on is are was were and or to for "
               "এবং হয় হলো এর এ তে ও".split())
    ans_tokens = {t for t in _norm(answer).split()
                  if len(t) > 2 and t not in stop}
    ev_tokens = set(_norm(evidence).split())
    if ans_tokens and len(ans_tokens & ev_tokens) / len(ans_tokens) < 0.25:
        return False, "evidence does not support answer content"
    return True, ""


def evaluate(question, answer, sources, intent="factual",
             quality=None, provider=""):
    """Return (status, reason). status: approved|held|skip."""
    q = (question or "").strip()
    a = (answer or "").strip()
    if _privacy.contains_confidential(q) or \
            _privacy.contains_confidential(a):
        return "skip", "confidential information strictly forbidden"
    if provider in ("instant", "marsai"):
        return "skip", "local/identity answer is not fresh evidence"
    if intent not in ("factual", "law"):
        return "skip", f"intent {intent} not reusable"
    if quality and quality.get("severe"):
        return "skip", "answer failed quality validation"
    if len(q) < 8 or len(a) < 12:
        return "skip", "too short to reuse"
    if len(a) > 1200:
        return "skip", "answer too long for instant bank"
    lower = q.casefold()
    if any(p in lower for p in _FORCE_SAVE):
        return "skip", "user cannot force-save facts"
    if any(p in lower for p in _CREATIVE):
        return "skip", "creative/personalized output"
    if _PERSONAL.search(q) or _PERSONAL.search(a):
        return "skip", "personal details present"
    if _is_fresh(q):
        return "skip", "time-sensitive: live evidence required"
    clean = _clean_sources(sources)
    if not clean:
        return "held", "no source evidence attached"
    ok, why = _support_ok(a, clean)
    if not ok:
        return "held", why
    domains = {_domain(s["url"]) for s in clean}
    official = any(d.endswith(_OFFICIAL_SUFFIX) for d in domains)
    low_only = all(any(x in d for x in _LOW_QUALITY)
                   for d in domains)
    if low_only:
        return "held", "only low-quality sources"
    if official or len(domains) >= 2:
        return "approved", "evidence-backed stable answer"
    return "held", "single non-official source: owner review"


def _record_id(question):
    return "learned-" + hashlib.sha256(
        _norm(question).encode()).hexdigest()[:16]


def _language_of(text):
    if re.search(r"[\u0980-\u09ff]", text or ""):
        return "bn"
    try:
        from extensions import instant
        return instant._detect_language(instant._normalize(text))
    except Exception:
        return "en"


def _snapshot(db, cand_id, action):
    row = db.execute("SELECT * FROM candidates WHERE id=?",
                     (cand_id,)).fetchone()
    if row:
        db.execute(
            "INSERT INTO revisions(candidate_id,action,snapshot,ts)"
            " VALUES(?,?,?,?)",
            (cand_id, action, json.dumps(dict(row)), _now()))


def _export_locked(db):
    rows = db.execute(
        "SELECT * FROM candidates WHERE status='approved'"
        " ORDER BY created").fetchall()
    lines = []
    for r in rows:
        sources = json.loads(r["sources"] or "[]")
        src = sources[0] if sources else {}
        lines.append(json.dumps({
            "id": r["id"], "category": r["category"] or "learned",
            "question": r["question"], "aliases": [],
            "answers": {r["language"] or "en": r["answer"]},
            "type": "stable",
            "scope": json.loads(r["scope"] or "{}"),
            "source": {"title": src.get("title", ""),
                       "url": src.get("url", ""),
                       "evidence": (src.get("evidence") or "")[:400]},
            "verified": _today(), "status": "verified",
            "expires": None,
        }, ensure_ascii=False))
    path = _export_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text("\n".join(lines) + ("\n" if lines else ""),
                   encoding="utf-8")
    tmp.replace(path)
    try:
        from extensions import instant
        instant.reload()
    except Exception:
        pass
    return len(lines)


def export_jsonl():
    with _lock:
        db = _conn()
        try:
            return _export_locked(db)
        finally:
            db.close()


def capture_sync(question, answer, sources=None, intent="factual",
                 quality=None, provider="", event_id=None,
                 category="learned", scope=None):
    """Evaluate one delivered answer. Returns status string."""
    status, reason = evaluate(question, answer, sources, intent,
                              quality, provider)
    if status == "skip":
        return "skip"
    clean = _clean_sources(sources)
    cand_id = _record_id(question)
    event = event_id or hashlib.sha256(
        (_norm(question) + "|" + _norm(answer)).encode()
    ).hexdigest()
    with _lock:
        db = _conn()
        try:
            with db:
                dup = db.execute(
                    "SELECT id FROM candidates WHERE event_id=?",
                    (event,)).fetchone()
                if dup:
                    return "duplicate"
                existing = db.execute(
                    "SELECT * FROM candidates WHERE id=?",
                    (cand_id,)).fetchone()
                if existing:
                    if _norm(existing["answer"]) == _norm(answer):
                        return "duplicate"
                    # Conflict: keep published version, hold new one
                    # under a suffixed id for owner review.
                    cand_id = cand_id + "-" + event[:6]
                    status, reason = "held", "conflicts with existing record"
                db.execute(
                    "INSERT INTO candidates(id,event_id,question,"
                    "answer,language,category,scope,sources,status,"
                    "reason,created,updated) VALUES(?,?,?,?,?,?,?,?,"
                    "?,?,?,?)",
                    (cand_id, event, question.strip(),
                     answer.strip(), _language_of(answer), category,
                     json.dumps(scope or {}),
                     json.dumps(clean, ensure_ascii=False),
                     status, reason, _now(), _now()))
                _snapshot(db, cand_id, "captured:" + status)
                if status == "approved":
                    _export_locked(db)
            return status
        finally:
            db.close()


def _worker():
    while True:
        item = _queue.get()
        try:
            capture_sync(**item)
        except Exception:
            pass
        finally:
            _queue.task_done()


def capture_async(**kwargs):
    """Queue evaluation off the reply path; never blocks chat."""
    global _worker_started
    try:
        if not _worker_started:
            with _lock:
                if not _worker_started:
                    threading.Thread(target=_worker, daemon=True,
                                     name="mars-training").start()
                    _worker_started = True
        _queue.put_nowait(kwargs)
        return True
    except Exception:
        return False


def note_hit(record_id):
    if not str(record_id or "").startswith("learned-"):
        return
    try:
        with _lock:
            db = _conn()
            try:
                with db:
                    db.execute(
                        "UPDATE candidates SET hits=hits+1"
                        " WHERE id=?", (record_id,))
            finally:
                db.close()
    except Exception:
        pass


def stats():
    with _lock:
        db = _conn()
        try:
            counts = {r["status"]: r["n"] for r in db.execute(
                "SELECT status, COUNT(*) n FROM candidates"
                " GROUP BY status")}
            hits = db.execute(
                "SELECT COALESCE(SUM(hits),0) h FROM candidates"
            ).fetchone()["h"]
            return {"queued": counts.get("held", 0),
                    "held": counts.get("held", 0),
                    "approved": counts.get("approved", 0),
                    "rejected": counts.get("rejected", 0),
                    "revoked": counts.get("revoked", 0),
                    "expired": counts.get("expired", 0),
                    "learned_hits": hits}
        finally:
            db.close()


def list_candidates(status="held", limit=5):
    with _lock:
        db = _conn()
        try:
            rows = db.execute(
                "SELECT * FROM candidates WHERE status=?"
                " ORDER BY created LIMIT ?",
                (status, limit)).fetchall()
            return [dict(r) for r in rows]
        finally:
            db.close()


def _set_status(cand_id, status, action):
    with _lock:
        db = _conn()
        try:
            with db:
                row = db.execute(
                    "SELECT id FROM candidates WHERE id=?",
                    (cand_id,)).fetchone()
                if not row:
                    return False
                _snapshot(db, cand_id, action)
                db.execute(
                    "UPDATE candidates SET status=?,updated=?"
                    " WHERE id=?", (status, _now(), cand_id))
                _export_locked(db)
            return True
        finally:
            db.close()


def approve(cand_id):
    return _set_status(cand_id, "approved", "owner_approve")


def reject(cand_id):
    return _set_status(cand_id, "rejected", "owner_reject")


def disable(cand_id):
    return _set_status(cand_id, "revoked", "owner_disable")


def restore(cand_id):
    return _set_status(cand_id, "approved", "owner_restore")


def edit_answer(cand_id, new_answer):
    """Owner edit + revalidate against stored evidence."""
    with _lock:
        db = _conn()
        try:
            row = db.execute(
                "SELECT * FROM candidates WHERE id=?",
                (cand_id,)).fetchone()
            if not row:
                return False, "not found"
            if _privacy.contains_confidential(new_answer):
                return False, "confidential information forbidden"
            sources = json.loads(row["sources"] or "[]")
            ok, why = _support_ok(new_answer, sources)
            if not ok:
                return False, why
            with db:
                _snapshot(db, cand_id, "owner_edit")
                db.execute(
                    "UPDATE candidates SET answer=?,status='approved',"
                    "updated=? WHERE id=?",
                    (new_answer.strip(), _now(), cand_id))
                _export_locked(db)
            return True, "edited and revalidated"
        finally:
            db.close()


def report(record_id):
    """User report flags for review; never changes answers alone."""
    with _lock:
        db = _conn()
        try:
            with db:
                cur = db.execute(
                    "UPDATE candidates SET reports=reports+1,"
                    "reason='user report: review requested'"
                    " WHERE id=?", (record_id,))
            return cur.rowcount > 0
        finally:
            db.close()


# ---------------------------------------------------------- owner UI

def _owner_private(update):
    try:
        from extensions.owner import OWNER_ID
        user = update.effective_user
        chat = update.effective_chat
        return bool(user and chat and user.id == OWNER_ID
                    and chat.type == "private")
    except Exception:
        return False


async def training_cmd(update, context):
    if not _owner_private(update):
        chat = update.effective_chat
        if update.message is not None and chat is not None \
                and chat.type == "private":
            await update.message.reply_text(
                "👑 This command is only for the bot owner 🙂")
        return
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    args = list(context.args or [])
    if len(args) >= 2 and args[0] in (
            "approve", "reject", "disable", "restore"):
        fn = {"approve": approve, "reject": reject,
              "disable": disable, "restore": restore}[args[0]]
        ok = fn(args[1])
        await update.message.reply_text(
            f"{'✅' if ok else '❌'} {args[0]} {args[1]}")
        return
    if args and args[0] == "export":
        n = export_jsonl()
        await update.message.reply_text(
            f"📦 Learned bank exported: {n} approved entries\n"
            f"data/learned_answers.jsonl")
        return
    s = stats()
    lines = [
        "🎓 <b>Training Grounds</b>", "",
        f"Queued/held: <code>{s['held']}</code>",
        f"Approved: <code>{s['approved']}</code>",
        f"Rejected: <code>{s['rejected']}</code>",
        f"Revoked: <code>{s['revoked']}</code>",
        f"Learned instant hits: <code>{s['learned_hits']}</code>",
    ]
    rows = []
    for cand in list_candidates("held", 5):
        lines += ["", f"❓ {html.escape(cand['question'][:300])}",
                  f"💬 {html.escape(cand['answer'][:400])}",
                  f"⚠️ {html.escape(cand['reason'] or '')}",
                  f"<code>{cand['id']}</code>"]
        rows.append([
            InlineKeyboardButton(
                "✅ Approve",
                callback_data=f"train:approve:{cand['id']}"),
            InlineKeyboardButton(
                "❌ Reject",
                callback_data=f"train:reject:{cand['id']}"),
        ])
    if not rows:
        lines += ["", "No held candidates. Approved entries "
                      "answer instantly with zero provider calls."]
    await update.message.reply_html(
        "\n".join(lines)[:4000],
        reply_markup=InlineKeyboardMarkup(rows) if rows else None)


async def _training_callback(update, context):
    query = update.callback_query
    if not query:
        return
    parts = (query.data or "").split(":", 2)
    if len(parts) != 3:
        return
    action, cand_id = parts[1], parts[2]
    if action == "report":
        report(cand_id)
        await query.answer("🚩 Reported — Mars will review it.")
        return
    if not _owner_private(update):
        await query.answer("👑 Owner only", show_alert=True)
        return
    fn = {"approve": approve, "reject": reject,
          "disable": disable, "restore": restore}.get(action)
    ok = bool(fn and fn(cand_id))
    await query.answer("✅ Done" if ok else "❌ Not found")


def register(app):
    if app.bot_data.get("_training_registered"):
        return
    app.bot_data["_training_registered"] = True
    from telegram.ext import CallbackQueryHandler, CommandHandler
    app.add_handler(CommandHandler("training", training_cmd))
    app.add_handler(CallbackQueryHandler(
        _training_callback, pattern=r"^train:"))
