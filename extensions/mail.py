import asyncio
import html
import json
import logging
import os
import re
import secrets
import string
import time
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes,
)

from extensions.common import (Progress, backup_corrupt_state, real_name,
                               load_json_state, save_json_state)

DAILY_LIMIT = 1000
MAX_BOXES = 1000
CREATE_COOLDOWN = 3  # seconds between creations, abuse guard only
PROVIDERS = {
    "mailtm": {"name": "Mail.tm", "base": "https://api.mail.tm"},
    "guerrilla": {"name": "Guerrilla Mail"},
    "tempmailplus": {"name": "TempMail.plus"},
    "mailgw": {"name": "Mail.gw", "base": "https://api.mail.gw"},
    "maildrop": {"name": "Maildrop"},
    "onesecmail": {"name": "1secMail"},
}
PROVIDER_ORDER = list(PROVIDERS)
PLUS_DOMAINS = ["mailto.plus", "fexpost.com", "fexbox.org",
                "mailbox.in.ua", "rover.info", "fextemp.com",
                "any.pink", "merepost.com"]
_PROVIDER_COOLDOWN = {}
_ROTATION = 0

# mailbox id -> dict(provider, address, password, account_id, token, owner_id, readers, created)
MAILBOXES = {}
ADDR_TO_ID = {}
USER_PROVIDER = {}          # user_id -> "mailtm" | "custom"
USER_CREATED = {}           # user_id -> [timestamps of creations]
_DOMAINS_CACHE = {}
_REQ_AT = {}
_CREATE_LOCK = asyncio.Lock()

USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}$")
logger = logging.getLogger(__name__)
_STATE_FILE = Path(__file__).resolve().parent.parent / "mail_state.json"


def _save_state():
    data = {
        "boxes": {mid: dict(b, readers=sorted(b.get("readers") or []))
                  for mid, b in MAILBOXES.items()},
        "provider": {str(k): v for k, v in USER_PROVIDER.items()},
        "created": {str(k): v for k, v in USER_CREATED.items()}}
    if not save_json_state(_STATE_FILE, data, mode=0o600):
        logger.error("mail_state save failed")


def _load_state():
    try:
        os.chmod(_STATE_FILE, 0o600)
    except OSError:
        pass
    data = load_json_state(_STATE_FILE)
    if data is None:
        return
    if not isinstance(data.get("boxes"), dict):
        backup_corrupt_state(_STATE_FILE)
        return
    for mid, b in data["boxes"].items():
        if not isinstance(b, dict) or not b.get("address") \
                or type(b.get("owner_id")) is not int:
            continue
        addr = str(b["address"]).lower()
        if addr in ADDR_TO_ID:
            continue
        b["readers"] = {x for x in b.get("readers") or []
                        if type(x) is int}
        MAILBOXES[str(mid)] = b
        ADDR_TO_ID[addr] = str(mid)
    provider = data.get("provider")
    for k, v in (provider.items()
                 if isinstance(provider, dict) else []):
        if str(k).lstrip("-").isdigit() and v in ("auto", "mailtm", "custom"):
            USER_PROVIDER[int(k)] = v
    now = time.time()
    created = data.get("created")
    for k, v in (created.items()
                 if isinstance(created, dict) else []):
        if str(k).lstrip("-").isdigit() and isinstance(v, list):
            stamps = [float(x) for x in v
                      if type(x) in (int, float)
                      and now - float(x) < 86400]
            if stamps:
                USER_CREATED[int(k)] = stamps


def set_provider(user_id, provider="auto"):
    USER_PROVIDER[user_id] = provider
    while len(USER_PROVIDER) > 5000:
        USER_PROVIDER.pop(next(iter(USER_PROVIDER)), None)
    _save_state()


_load_state()


def _requests():
    import requests
    return requests


def _http(method, url, **kw):
    kw.setdefault("timeout", 10)
    headers = {"User-Agent": "MarsAi/1.0", **kw.pop("headers", {})}
    try:
        return _requests().request(method, url, headers=headers, **kw)
    except Exception:
        raise RuntimeError("provider unreachable")


def _api(provider, method, path, token=None, json=None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    try:
        return _http(method, PROVIDERS[provider]["base"] + path,
                     headers=headers, json=json, timeout=20)
    except RuntimeError:
        raise RuntimeError(
            f"Couldn't reach {PROVIDERS[provider]['name']}.")


def _api_err(resp):
    try:
        data = resp.json()
        return data.get("detail") or data.get("message") or data.get(
            "hydra:description") or f"HTTP {resp.status_code}"
    except Exception:
        return f"HTTP {resp.status_code}"


async def _get_domains(provider):
    now = time.time()
    cached = _DOMAINS_CACHE.get(provider)
    if cached and now - cached[0] < 600:
        return cached[1]
    resp = await asyncio.to_thread(_api, provider, "GET", "/domains")
    if resp.status_code != 200:
        raise RuntimeError(
            f"{PROVIDERS[provider]['name']} error: {_api_err(resp)}")
    data = resp.json()
    members = data.get("hydra:member") if isinstance(data, dict) else None
    domains = [d["domain"] for d in members
               if isinstance(d, dict) and d.get("isActive")
               and isinstance(d.get("domain"), str)] \
        if isinstance(members, list) else []
    if not domains:
        raise RuntimeError(
            f"{PROVIDERS[provider]['name']} has no active domains.")
    _DOMAINS_CACHE[provider] = (now, domains)
    return domains


async def _hydra_token(provider, address, password):
    resp = await asyncio.to_thread(
        _api, provider, "POST", "/token",
        json={"address": address, "password": password})
    if resp.status_code != 200:
        raise RuntimeError(_api_err(resp))
    data = resp.json()
    if isinstance(data, dict) and data.get("token"):
        return data["token"]
    raise RuntimeError("unexpected provider reply")


def _rand_user():
    return "".join(secrets.choice(
        string.ascii_lowercase + string.digits) for _ in range(12))


def _rand_pass():
    return "".join(secrets.choice(
        string.ascii_letters + string.digits) for _ in range(14))


async def _guerrilla(params):
    def call():
        resp = _http("GET", "https://api.guerrillamail.com/ajax.php",
                     params={"ip": "127.0.0.1", "agent": "MarsAi",
                             **params})
        if resp.status_code != 200:
            raise RuntimeError(f"Guerrilla Mail HTTP {resp.status_code}")
        data = resp.json()
        if not isinstance(data, dict):
            raise RuntimeError("unexpected Guerrilla Mail reply")
        return data
    return await asyncio.to_thread(call)


async def _plus(path, address, method="GET", data=None):
    def call():
        resp = _http(method, "https://tempmail.plus/api" + path,
                     params={"email": address}, data=data)
        if resp.status_code != 200:
            raise RuntimeError(f"TempMail.plus HTTP {resp.status_code}")
        out = resp.json()
        if not isinstance(out, dict) or out.get("result") is False:
            raise RuntimeError("TempMail.plus rejected the request")
        return out
    return await asyncio.to_thread(call)


async def _maildrop(query):
    def call():
        resp = _http("POST", "https://api.maildrop.cc/graphql",
                     json={"query": query})
        if resp.status_code != 200:
            raise RuntimeError(f"Maildrop HTTP {resp.status_code}")
        out = resp.json()
        if not isinstance(out, dict) or out.get("errors"):
            raise RuntimeError("Maildrop rejected the request")
        return out.get("data") or {}
    return await asyncio.to_thread(call)


async def _onesec(params):
    def call():
        resp = _http("GET", "https://www.1secmail.com/api/v1/",
                     params=params)
        if resp.status_code != 200:
            raise RuntimeError(f"1secMail HTTP {resp.status_code}")
        return resp.json()
    return await asyncio.to_thread(call)


async def _create_provider(provider, username, password):
    user = username or _rand_user()
    if provider in ("mailtm", "mailgw"):
        domains = await _get_domains(provider)
        address = f"{user}@{secrets.choice(domains)}".lower()
        password = password or _rand_pass()
        resp = await asyncio.to_thread(
            _api, provider, "POST", "/accounts",
            json={"address": address, "password": password})
        if resp.status_code != 201:
            raise RuntimeError(_api_err(resp))
        data = resp.json()
        account_id = data.get("id") if isinstance(data, dict) else None
        if not account_id:
            raise RuntimeError("unexpected provider reply")
        token = ""
        try:
            token = await _hydra_token(provider, address, password)
        except Exception:
            pass
        return {"address": address, "password": password,
                "account_id": account_id, "token": token}
    if provider == "guerrilla":
        data = await _guerrilla({"f": "get_email_address", "lang": "en"})
        token = str(data.get("sid_token") or "")
        if username:
            data = await _guerrilla({
                "f": "set_email_user", "email_user": user,
                "lang": "en", "sid_token": token})
            token = str(data.get("sid_token") or token)
        address = str(data.get("email_addr") or "").lower()
        if "@" not in address or not token:
            raise RuntimeError("unexpected Guerrilla Mail reply")
        if username and address.split("@")[0] != user.lower():
            raise RuntimeError("that name is unavailable on Guerrilla Mail")
        return {"address": address, "password": "",
                "account_id": "session", "token": token}
    if provider == "tempmailplus":
        address = f"{user}@{secrets.choice(PLUS_DOMAINS)}".lower()
        await _plus("/mails", address)
    elif provider == "maildrop":
        address = f"{user}@maildrop.cc".lower()
        await _maildrop(
            'query{inbox(mailbox:"%s"){id}}' % user.lower())
    elif provider == "onesecmail":
        domains = await _onesec({"action": "getDomainList"})
        if not isinstance(domains, list) or not domains:
            raise RuntimeError("1secMail has no active domains")
        address = f"{user}@{secrets.choice(domains)}".lower()
        login, domain = address.split("@", 1)
        msgs = await _onesec({"action": "getMessages", "login": login,
                              "domain": domain})
        if not isinstance(msgs, list):
            raise RuntimeError("unexpected 1secMail reply")
    else:
        raise RuntimeError("unknown provider")
    return {"address": address, "password": "",
            "account_id": "public", "token": ""}


def _norm(mid, sender, subject, seen=True, text="", html_body="",
          created="", attachments=None):
    return {"id": str(mid), "from": {"address": str(sender or "?")},
            "subject": str(subject or "(no subject)"),
            "seen": bool(seen), "text": text or "",
            "html": html_body or "", "createdAt": created or "",
            "attachments": attachments or []}


_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


async def _list_messages(box):
    provider = box.get("provider") or "mailtm"
    address = box["address"]
    if provider in ("mailtm", "mailgw"):
        for attempt in range(2):
            resp = await asyncio.to_thread(
                _api, provider, "GET", "/messages", token=box["token"])
            if resp.status_code == 401 and attempt == 0:
                box["token"] = await _hydra_token(
                    provider, address, box["password"])
                _save_state()
                continue
            if resp.status_code != 200:
                raise RuntimeError(
                    f"{PROVIDERS[provider]['name']} error: "
                    f"{_api_err(resp)}")
            data = resp.json()
            members = data.get("hydra:member") \
                if isinstance(data, dict) else None
            msgs = [m for m in members if isinstance(m, dict)] \
                if isinstance(members, list) else []
            return msgs, box["token"]
        raise RuntimeError("provider login failed")
    if provider == "guerrilla":
        data = await _guerrilla({"f": "get_email_list", "offset": 0,
                                 "sid_token": box["token"]})
        return [_norm(m.get("mail_id"), html.unescape(
                    str(m.get("mail_from") or "?")),
                html.unescape(str(m.get("mail_subject") or "")),
                str(m.get("mail_read")) == "1",
                created=m.get("mail_date") or "")
                for m in data.get("list") or []
                if isinstance(m, dict) and m.get("mail_id")], box["token"]
    if provider == "tempmailplus":
        data = await _plus("/mails", address)
        return [_norm(m.get("mail_id"), m.get("from_mail"),
                m.get("subject"), not m.get("is_new"),
                created=m.get("time") or "")
                for m in data.get("mail_list") or []
                if isinstance(m, dict) and m.get("mail_id")], ""
    if provider == "maildrop":
        user = address.split("@")[0]
        data = await _maildrop(
            'query{inbox(mailbox:"%s"){id mailfrom subject date}}' % user)
        return [_norm(m.get("id"), m.get("mailfrom"),
                m.get("subject"), created=m.get("date") or "")
                for m in data.get("inbox") or []
                if isinstance(m, dict) and m.get("id")], ""
    if provider == "onesecmail":
        login, domain = address.split("@", 1)
        data = await _onesec({"action": "getMessages", "login": login,
                              "domain": domain})
        if not isinstance(data, list):
            raise RuntimeError("unexpected 1secMail reply")
        return [_norm(m.get("id"), m.get("from"), m.get("subject"),
                created=m.get("date") or "")
                for m in data if isinstance(m, dict) and m.get("id")], ""
    raise RuntimeError("unknown mail provider")


async def _get_message(box, msg_id):
    if not _ID_RE.match(str(msg_id)):
        raise RuntimeError("Bad message id.")
    provider = box.get("provider") or "mailtm"
    address = box["address"]
    if provider in ("mailtm", "mailgw"):
        for attempt in range(2):
            resp = await asyncio.to_thread(
                _api, provider, "GET", f"/messages/{msg_id}",
                token=box["token"])
            if resp.status_code == 401 and attempt == 0:
                box["token"] = await _hydra_token(
                    provider, address, box["password"])
                _save_state()
                continue
            if resp.status_code != 200:
                raise RuntimeError(
                    f"{PROVIDERS[provider]['name']} error: "
                    f"{_api_err(resp)}")
            data = resp.json()
            if not isinstance(data, dict):
                raise RuntimeError("unexpected provider reply")
            return data
        raise RuntimeError("provider login failed")
    if provider == "guerrilla":
        m = await _guerrilla({"f": "fetch_email", "email_id": msg_id,
                              "sid_token": box["token"]})
        return _norm(msg_id, html.unescape(str(m.get("mail_from") or "?")),
                     html.unescape(str(m.get("mail_subject") or "")),
                     text=_strip_html(str(m.get("mail_body") or "")),
                     html_body=str(m.get("mail_body") or ""),
                     created=m.get("mail_date") or "")
    if provider == "tempmailplus":
        m = await _plus(f"/mails/{msg_id}", address)
        atts = [{"filename": a.get("name"), "size": a.get("size")}
                for a in m.get("attachments") or []
                if isinstance(a, dict)]
        return _norm(msg_id, m.get("from_mail") or m.get("from"),
                     m.get("subject"), text=m.get("text") or "",
                     html_body=m.get("html") or "",
                     created=m.get("date") or "", attachments=atts)
    if provider == "maildrop":
        user = address.split("@")[0]
        data = await _maildrop(
            'query{inbox(mailbox:"%s"){id mailfrom subject date data html}}'
            % user)
        for m in data.get("inbox") or []:
            if isinstance(m, dict) and str(m.get("id")) == str(msg_id):
                return _norm(msg_id, m.get("mailfrom"), m.get("subject"),
                             text=_strip_html(str(m.get("html") or "")),
                             html_body=m.get("html") or "",
                             created=m.get("date") or "")
        raise RuntimeError("message not found")
    if provider == "onesecmail":
        login, domain = address.split("@", 1)
        m = await _onesec({"action": "readMessage", "login": login,
                           "domain": domain, "id": msg_id})
        if not isinstance(m, dict):
            raise RuntimeError("unexpected 1secMail reply")
        atts = [{"filename": a.get("filename"), "size": a.get("size")}
                for a in m.get("attachments") or []
                if isinstance(a, dict)]
        return _norm(msg_id, m.get("from"), m.get("subject"),
                     text=m.get("textBody") or m.get("body") or "",
                     html_body=m.get("htmlBody") or "",
                     created=m.get("date") or "", attachments=atts)
    raise RuntimeError("unknown mail provider")


async def _delete_message(box, msg_id):
    if not _ID_RE.match(str(msg_id)):
        return False
    provider = box.get("provider") or "mailtm"
    try:
        if provider in ("mailtm", "mailgw"):
            resp = await asyncio.to_thread(
                _api, provider, "DELETE", f"/messages/{msg_id}",
                token=box["token"])
            if resp.status_code == 401:
                box["token"] = await _hydra_token(
                    provider, box["address"], box["password"])
                _save_state()
                resp = await asyncio.to_thread(
                    _api, provider, "DELETE", f"/messages/{msg_id}",
                    token=box["token"])
            return resp.status_code in (200, 204)
        if provider == "guerrilla":
            data = await _guerrilla({
                "f": "del_email", "email_ids[]": msg_id,
                "sid_token": box["token"]})
            return bool(data)
        if provider == "tempmailplus":
            data = await _plus(f"/mails/{msg_id}", box["address"],
                               method="DELETE", data={"epin": ""})
            return bool(data.get("result"))
    except Exception:
        return False
    return False


async def _delete_account(box):
    provider = box.get("provider") or "mailtm"
    if provider not in ("mailtm", "mailgw"):
        return True
    if not _ID_RE.match(str(box.get("account_id") or "")):
        return False
    try:
        resp = await asyncio.to_thread(
            _api, provider, "DELETE",
            f"/accounts/{box['account_id']}", token=box["token"])
        if resp.status_code == 401:
            box["token"] = await _hydra_token(
                provider, box["address"], box["password"])
            _save_state()
            resp = await asyncio.to_thread(
                _api, provider, "DELETE",
                f"/accounts/{box['account_id']}", token=box["token"])
        return resp.status_code in (200, 204)
    except Exception:
        return False


async def _with_progress(message, title, coro, info=""):
    task = asyncio.ensure_future(coro)
    done, _ = await asyncio.wait({task}, timeout=1)
    if done:
        return await task
    try:
        p = await Progress.send(message, title, info)
    except Exception:
        return await task
    try:
        return await task
    finally:
        await p.finish()


def _private(update):
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        return False
    return True


def _user_boxes(user_id):
    return [(mid, b) for mid, b in MAILBOXES.items()
            if b["owner_id"] == user_id or user_id in b["readers"]]


def _daily_left(user_id):
    now = time.time()
    stamps = [t for t in USER_CREATED.get(user_id, [])
              if now - t < 86400]
    # Don't create an entry just for checking (settings calls this per viewer).
    if stamps:
        USER_CREATED[user_id] = stamps
    else:
        USER_CREATED.pop(user_id, None)
    if len(USER_CREATED) > 1000:
        for uid in [u for u, ts in USER_CREATED.items()
                    if not ts or now - max(ts) >= 86400]:
            USER_CREATED.pop(uid, None)
    return DAILY_LIMIT - len(stamps)


def _new_mid() -> str:
    while True:
        mid = secrets.token_hex(4)
        if mid not in MAILBOXES:
            return mid


def _fmt_date(iso):
    if not iso:
        return "—"
    return str(iso).replace("T", " ")[:16]


def _strip_html(text):
    text = re.sub(r"<[^>]+>", " ", text or "")
    return html.unescape(re.sub(r"\s+", " ", text)).strip()


def _provider_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(
            "🔄 Auto — 6 providers, fallback rotation",
            callback_data="mail:provider:auto")],
        [InlineKeyboardButton("🌐 Custom domain (Cloudflare)",
                              callback_data="mail:provider:custom")],
    ])


def _boxes_kb(user_id):
    rows = []
    for mid, b in _user_boxes(user_id)[-50:]:
        rows.append([InlineKeyboardButton(
            f"📧 {b['address']}", callback_data=f"mail:open:{mid}")])
    return InlineKeyboardMarkup(rows) if rows else None


async def _send_boxes(update, user_id, intro):
    kb = _boxes_kb(user_id)
    if kb is None:
        await update.message.reply_text(
            "You have no mailboxes yet. Create one with /mail 🙂")
        return
    await update.message.reply_text(intro, reply_markup=kb)


async def _show_inbox(target, box, mid, edit=False):
    # edit=True for callbacks, False for commands; never guess via hasattr (Message has edit_text too).
    try:
        messages, _ = await _with_progress(
            target, "📥 <b>Fetching your inbox…</b>",
            _list_messages(box),
            f"<code>{html.escape(box['address'])}</code>")
    except Exception as e:
        text = f"❌ Couldn't open inbox: {e}"
        if edit:
            await target.edit_text(text)
        else:
            await target.reply_text(text)
        return
    lines = [f"📥 <code>{html.escape(box['address'])}</code>",
             f"{len(messages)} message(s)", ""]
    kb_rows = []
    for m in messages[:10]:
        if not m.get("id"):
            continue
        frm = m.get("from")
        sender = str((frm.get("address") if isinstance(frm, dict)
                      else None) or "?")
        subject = str(m.get("subject") or "(no subject)")
        seen = "📩" if m.get("seen") else "✉️"
        lines.append(f"{seen} {html.escape(sender[:40])} — "
                     f"{html.escape(subject[:60])}")
        kb_rows.append([InlineKeyboardButton(
            f"{seen} {subject[:40]}",
            callback_data=f"mail:msg:{mid}:{m['id']}")])
    kb_rows += [[InlineKeyboardButton(
        "🔄 Refresh", callback_data=f"mail:open:{mid}")],
        [InlineKeyboardButton(
            "🗑 Delete mailbox", callback_data=f"mail:del:{mid}")],
        [InlineKeyboardButton(
            "« All mailboxes", callback_data="mail:list")]]
    text = "\n".join(lines).rstrip()
    kb = InlineKeyboardMarkup(kb_rows)
    if edit:
        try:
            await target.edit_text(text, parse_mode="HTML",
                                   reply_markup=kb)
        except Exception as e:
            # Refresh double-tap, no new mail: swallow, don't duplicate.
            if "not modified" not in str(e).lower():
                await target.reply_text(text, parse_mode="HTML",
                                        reply_markup=kb)
    else:
        await target.reply_text(text, parse_mode="HTML",
                                reply_markup=kb)


async def mail_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Serialise creation: parallel /mail must not bypass the daily
    # limit or double-claim one address.
    async with _CREATE_LOCK:
        await _mail_cmd_locked(update, context)


async def _mail_cmd_locked(update, context):
    if not _private(update):
        await update.message.reply_text(
            "📧 Mail works in private chat only — open the bot and "
            "try /mail there 🙂")
        return
    user_id = update.effective_user.id
    provider = USER_PROVIDER.get(user_id)
    if provider == "custom":
        await update.message.reply_text(
            "🌐 Custom domain isn't set up yet — it needs your own "
            "Cloudflare Email Routing or a Worker on your domain. "
            "Tap Auto below to use temp mail now.",
            reply_markup=_provider_kb())
        return
    args = context.args
    username = password = None
    if args:
        raw = args[0]
        if ":" in raw:
            username, password = raw.split(":", 1)
        else:
            username = raw
        if not USER_RE.match(username or ""):
            await update.message.reply_text(
                "❌ Bad username — use letters, numbers, dots, "
                "underscores, max 64 characters.")
            return
        if password and len(password) < 4:
            await update.message.reply_text(
                "❌ Password must be at least 4 characters.")
            return
    stamps = USER_CREATED.get(user_id) or []
    if stamps and time.time() - max(stamps) < CREATE_COOLDOWN:
        await update.message.reply_text(
            "⏳ একটু wait করো — কয়েক সেকেন্ড পর আবার /mail দাও 🙂")
        return
    if _daily_left(user_id) <= 0:
        await update.message.reply_text(
            f"⏳ Daily limit reached — {DAILY_LIMIT} mailboxes per "
            "day. Try again tomorrow 🙂")
        return
    if len(_user_boxes(user_id)) >= MAX_BOXES:
        await update.message.reply_text(
            f"📦 You already have {MAX_BOXES} mailboxes — delete one "
            "with /mails first 🙂")
        return
    p = await Progress.send(
        update.message, "📧 <b>Creating your mailbox…</b>",
        f"<code>{html.escape(username)}</code>" if username else "")
    global _ROTATION
    order = [PROVIDER_ORDER[(_ROTATION + i) % len(PROVIDER_ORDER)]
             for i in range(len(PROVIDER_ORDER))]
    _ROTATION = (_ROTATION + 1) % len(PROVIDER_ORDER)
    now = time.time()
    order.sort(key=lambda name: _PROVIDER_COOLDOWN.get(name, 0) > now)
    created = None
    errors = []
    for name in order:
        try:
            candidate = await _create_provider(name, username, password)
        except Exception as e:
            _PROVIDER_COOLDOWN[name] = time.time() + 600
            errors.append(f"{PROVIDERS[name]['name']}: {e}")
            continue
        address = candidate["address"]
        existing = ADDR_TO_ID.get(address)
        if existing and existing in MAILBOXES:
            if username:
                errors.append(
                    f"{PROVIDERS[name]['name']}: name already claimed")
                continue
            continue
        _PROVIDER_COOLDOWN.pop(name, None)
        created = (name, candidate)
        break
    if created is None:
        await p.fail(
            "❌ All mail providers failed right now — try again in "
            "a few minutes 🙂")
        logger.warning("mail providers failed: %s", "; ".join(errors))
        return
    name, candidate = created
    address = candidate["address"]
    mid = _new_mid()
    MAILBOXES[mid] = {
        "provider": name, "address": address,
        "password": candidate["password"],
        "account_id": candidate["account_id"],
        "token": candidate["token"], "owner_id": user_id,
        "readers": set(), "created": time.time()}
    ADDR_TO_ID[address] = mid
    USER_CREATED.setdefault(user_id, []).append(time.time())
    if provider is None:
        USER_PROVIDER[user_id] = "auto"
    _save_state()
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📥 Open inbox",
                              callback_data=f"mail:open:{mid}")],
        [InlineKeyboardButton("🗑 Delete mailbox",
                              callback_data=f"mail:del:{mid}")]])
    await p.finish()
    secret = ""
    if candidate["password"]:
        secret = (f"🔑 Password: <code>"
                  f"{html.escape(candidate['password'])}</code>\n\n")
    elif name == "guerrilla":
        secret = "⏱ Guerrilla inbox lives about 1 hour.\n\n"
    else:
        secret = ("⚠️ Public inbox — anyone who knows this address "
                  "can read it. Don't use it for sensitive mail.\n\n")
    await update.message.reply_text(
        f"✅ Your temp mailbox is ready:\n\n"
        f"📧 <code>{html.escape(address)}</code>\n"
        f"Provider: <b>{PROVIDERS[name]['name']}</b>\n"
        f"{secret}"
        f"Daily limit: {_daily_left(user_id)}/{DAILY_LIMIT} left.",
        parse_mode="HTML", reply_markup=kb)

async def mails_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _private(update):
        await update.message.reply_text(
            "📧 Mail works in private chat only — open the bot and "
            "try /mails there 🙂")
        return
    user_id = update.effective_user.id
    if context.args:
        address = context.args[0].lower()
        mid = ADDR_TO_ID.get(address)
        if mid is None or mid not in MAILBOXES:
            await update.message.reply_text(
                f"No mailbox <code>{html.escape(address)}</code> here — "
                "create it with /mail 🙂", parse_mode="HTML")
            return
        box = MAILBOXES[mid]
        if box["owner_id"] == user_id or user_id in box["readers"]:
            await _show_inbox(update.message, box, mid)
            return
        kb = InlineKeyboardMarkup([[InlineKeyboardButton(
            "🙏 Request read access",
            callback_data=f"mail:req:{mid}")]])
        await update.message.reply_text(
            f"🔒 <code>{html.escape(address)}</code> is claimed by "
            "someone else. You can request read access from its "
            "owner.", parse_mode="HTML", reply_markup=kb)
        return
    await _send_boxes(update, user_id, "📧 Your mailboxes:")


def _hub_kb():
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("📧 Mail", callback_data="mail:settings")],
        [InlineKeyboardButton("🎭 Sticker packs",
                              callback_data="stk:packs")],
    ])


def _mail_settings_text(user_id: int) -> str:
    provider = USER_PROVIDER.get(user_id, "not chosen yet")
    provider = {"auto": "Auto (6 providers)",
                "mailtm": "Auto (6 providers)",
                "custom": "Custom domain "
                "(Cloudflare, not set up)"}.get(provider, provider)
    return (f"⚙️ <b>Settings — Mail</b>\n\n"
            f"Provider: <b>{provider}</b>\n"
            f"Mailboxes: {len(_user_boxes(user_id))} / {MAX_BOXES}\n"
            f"New mailboxes today: "
            f"{_daily_left(user_id)} / {DAILY_LIMIT} left\n\n"
            "Tap a provider to switch:")


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _private(update):
        await update.message.reply_text(
            "⚙️ Settings work in private chat only 🙂")
        return
    await update.message.reply_text(
        "⚙️ <b>Settings</b>\n\nPick a section:",
        parse_mode="HTML", reply_markup=_hub_kb())


async def _edit(q, text, **kw):
    try:
        await q.edit_message_text(text, **kw)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


async def mail_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    user_id = q.from_user.id
    parts = q.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    try:
        if action == "hub":
            await q.answer()
            await _edit(q,
                "⚙️ <b>Settings</b>\n\nPick a section:",
                parse_mode="HTML", reply_markup=_hub_kb())
            return
        if action == "settings":
            await q.answer()
            await _edit(q,
                _mail_settings_text(user_id),
                parse_mode="HTML", reply_markup=_provider_kb())
            return
        if action == "provider":
            choice = parts[2] if len(parts) > 2 else ""
            if choice == "custom":
                await q.answer()
                await _edit(q,
                    "🌐 <b>Custom domain (Cloudflare)</b>\n\n"
                    "To receive mail on your own domain the bot "
                    "needs one of these on your Cloudflare account:\n\n"
                    "1️⃣ <b>Email Routing</b> — in the Cloudflare "
                    "dashboard, route your domain's mail to a Mail.tm "
                    "inbox the bot owns (easiest, no code).\n"
                    "2️⃣ <b>Worker</b> — a small Worker that catches "
                    "mail and stores it for the bot to read.\n\n"
                    "I can't set either up from inside Telegram — "
                    "they live on your Cloudflare account. Send me "
                    "your domain when you're ready and I'll walk you "
                    "through it. Auto providers stay selected 🙂",
                    parse_mode="HTML", reply_markup=_provider_kb())
                return
            set_provider(user_id)
            await q.answer("Auto providers selected ✅")
            await _edit(q,
                "✅ Mail provider: <b>Auto</b> — Mail.tm, Guerrilla "
                "Mail, TempMail.plus, Mail.gw, Maildrop & 1secMail "
                "with fallback rotation.\n\n"
                "Use /mail to create a temp address 🙂",
                parse_mode="HTML")
            return
        if action == "list":
            await q.answer()
            kb = _boxes_kb(user_id)
            if kb is None:
                await _edit(q,
                    "You have no mailboxes yet. Create one with /mail 🙂")
            else:
                await _edit(q, "📧 Your mailboxes:",
                                          reply_markup=kb)
            return
        mid = parts[2] if len(parts) > 2 else None
        box = MAILBOXES.get(mid) if mid else None
        if box is None:
            await q.answer("That mailbox is gone 🙂", show_alert=True)
            return
        if action == "open":
            if box["owner_id"] != user_id and user_id not in box["readers"]:
                await q.answer("Not your mailbox 🔒", show_alert=True)
                return
            await q.answer()
            await _show_inbox(q.message, box, mid, edit=True)
            return
        if action == "msg":
            if box["owner_id"] != user_id and user_id not in box["readers"]:
                await q.answer("Not your mailbox 🔒", show_alert=True)
                return
            if len(parts) < 4:
                await q.answer("Bad request.", show_alert=True)
                return
            msg_id = parts[3]
            await q.answer()
            try:
                m = await _with_progress(
                    q.message, "📧 <b>Opening message…</b>",
                    _get_message(box, msg_id))
            except Exception as e:
                await _edit(q, f"❌ Couldn't open it: {e}")
                return
            frm = m.get("from")
            sender = str((frm.get("address")
                          if isinstance(frm, dict) else None) or "?")
            subject = str(m.get("subject") or "(no subject)")
            html_body = m.get("html")
            if isinstance(html_body, list):
                html_body = " ".join(str(x) for x in html_body)
            body = str(m.get("text") or "") or _strip_html(
                html_body if isinstance(html_body, str) else "")
            atts = [a for a in (m.get("attachments") or [])
                    if isinstance(a, dict)] \
                if isinstance(m.get("attachments"), list) else []
            text = (f"✉️ <b>{html.escape(subject[:200])}</b>\n\n"
                    f"From: <code>{html.escape(sender[:120])}</code>\n"
                    f"Date: {_fmt_date(m.get('createdAt'))}\n\n"
                    f"{html.escape(body[:3000])}")
            if atts:
                text += "\n\n📎 " + ", ".join(
                    f"{html.escape(str(a.get('filename', '?'))[:60])} "
                    f"({(a.get('size') if type(a.get('size')) in (int, float) else 0) // 1024} KB)"
                    for a in atts[:10])
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "« Back to inbox",
                    callback_data=f"mail:open:{mid}")],
                [InlineKeyboardButton(
                    "🗑 Delete message",
                    callback_data=f"mail:delmsg:{mid}:{msg_id}")]])
            await _edit(q, text, parse_mode="HTML",
                                      reply_markup=kb)
            return
        if action == "delmsg":
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can delete 🙂",
                               show_alert=True)
                return
            if len(parts) < 4:
                await q.answer("Bad request.", show_alert=True)
                return
            msg_id = parts[3]
            ok = await _delete_message(box, msg_id)
            await q.answer("Deleted 🗑" if ok else
                           "Couldn't delete it")
            await _show_inbox(q.message, box, mid, edit=True)
            return
        if action == "del":
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can delete 🙂",
                               show_alert=True)
                return
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ Yes, delete it",
                    callback_data=f"mail:delok:{mid}")],
                [InlineKeyboardButton(
                    "❌ Cancel", callback_data=f"mail:open:{mid}")]])
            await q.answer()
            await _edit(q,
                f"Delete <code>{html.escape(box['address'])}</code>?\n"
                "This removes it from the bot.",
                parse_mode="HTML", reply_markup=kb)
            return
        if action == "delok":
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can delete 🙂",
                               show_alert=True)
                return
            if box.get("account_id") == "adopted":
                # Adopted box has no account id: removable here, not deletable on Mail.tm.
                MAILBOXES.pop(mid, None)
                ADDR_TO_ID.pop(box["address"], None)
                _save_state()
                await q.answer("Removed from the bot 🗑")
                await _edit(q, "Removed from the bot 🗑")
                return
            ok = await _delete_account(box)
            MAILBOXES.pop(mid, None)
            ADDR_TO_ID.pop(box["address"], None)
            _save_state()
            await q.answer("Mailbox deleted 🗑" if ok else
                           "Removed here; provider delete failed")
            await _edit(q,
                "Mailbox deleted 🗑" if ok else
                "Removed from the bot 🗑\nProvider didn't confirm "
                "the delete — it may still exist there.")
            return
        if action == "req":
            owner_id = box["owner_id"]
            if owner_id == user_id:
                await q.answer("It's already yours 🙂")
                return
            if user_id in box["readers"]:
                await q.answer("You already have access 🙂")
                return
            now = time.time()
            last = _REQ_AT.get((mid, user_id), 0)
            if now - last < 3600:
                await q.answer(
                    "Request already sent — wait for the owner 🙂",
                    show_alert=True)
                return
            _REQ_AT[(mid, user_id)] = now
            while len(_REQ_AT) > 1000:
                _REQ_AT.pop(next(iter(_REQ_AT)), None)
            req_name = real_name(q.from_user, "Someone")
            req_user = f"@{q.from_user.username}" if q.from_user.username else str(user_id)
            kb = InlineKeyboardMarkup([
                [InlineKeyboardButton(
                    "✅ Allow read access",
                    callback_data=f"mail:acc:{mid}:{user_id}")],
                [InlineKeyboardButton(
                    "❌ Deny",
                    callback_data=f"mail:deny:{mid}:{user_id}")]])
            try:
                await context.bot.send_message(
                    owner_id,
                    f"🙏 {html.escape(req_name)} ({req_user}) "
                    "wants read access to your mailbox "
                    f"<code>{html.escape(box['address'])}</code>.",
                    parse_mode="HTML", reply_markup=kb)
                await q.answer("Request sent to the owner ✅")
                await _edit(q,
                    "✅ Read-access request sent to the owner.")
            except Exception:
                await q.answer(
                    "Couldn't reach the owner — they may have blocked "
                    "the bot.", show_alert=True)
            return
        if action in ("acc", "deny"):
            try:
                req_id = int(parts[3])
            except (IndexError, ValueError):
                await q.answer("Bad request.", show_alert=True)
                return
            if box["owner_id"] != user_id:
                await q.answer("Only the owner can decide 🙂",
                               show_alert=True)
                return
            if action == "acc":
                if len(box["readers"]) >= 50 \
                        and req_id not in box["readers"]:
                    await q.answer(
                        "Reader limit reached (50) 🙂",
                        show_alert=True)
                    return
                box["readers"].add(req_id)
                _save_state()
                await q.answer("Access granted ✅")
                await _edit(q,
                    f"✅ You gave read access to "
                    f"<code>{html.escape(box['address'])}</code>.",
                    parse_mode="HTML")
                try:
                    await context.bot.send_message(
                        req_id, "✅ Read access granted — open it with "
                        f"<code>/mails {html.escape(box['address'])}</code>",
                        parse_mode="HTML")
                except Exception:
                    pass
            else:
                await q.answer("Denied")
                await _edit(q,
                    "❌ You denied the read-access request.")
                try:
                    await context.bot.send_message(
                        req_id, "❌ Your read-access request for "
                        f"<code>{html.escape(box['address'])}</code> "
                        "was denied.", parse_mode="HTML")
                except Exception:
                    pass
            return
    except Exception as e:
        try:
            await q.answer(f"Error: {e}"[:190], show_alert=True)
        except Exception:
            pass


def register(app):
    app.add_handler(CommandHandler("mail", mail_cmd))
    app.add_handler(CommandHandler("mails", mails_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CallbackQueryHandler(mail_callback, pattern="^mail:"))
