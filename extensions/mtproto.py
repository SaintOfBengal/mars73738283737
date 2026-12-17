import asyncio
import html
import os

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

OWNER_ID = 5371579102
# Session in project root: a relative path would create a second login.
_SESSION_PATH = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "telethon")

_client = None
_lock = asyncio.Lock()
_LAST_ERROR = "not tried yet"


def _find_file(name):
    for base in (os.getcwd(),
                 os.path.dirname(os.path.dirname(
                     os.path.abspath(__file__)))):
        for candidate in (os.path.join(base, "api", name),
                          os.path.join(base, name)):
            if os.path.isfile(candidate):
                return candidate
    return None


def _api_credentials():
    api_id = os.environ.get("TELEGRAM_API_ID")
    api_hash = os.environ.get("TELEGRAM_API_HASH")
    if api_id and api_hash:
        try:
            return int(api_id), api_hash
        except ValueError:
            return None, None
    path = _find_file("telegram_api.txt")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                lines = [l.strip() for l in f if l.strip()]
            if len(lines) >= 2:
                return int(lines[0]), lines[1]
        except Exception:
            pass
    return None, None


def _bot_token():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if token:
        return token
    path = _find_file("token.txt")
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                return f.read().strip()
        except Exception:
            return None
    return None


_TELETHON_INSTALLED = None


def _telethon_installed():
    # Cached: retrying a failed import per lookup wastes work.
    global _TELETHON_INSTALLED
    if _TELETHON_INSTALLED is None:
        try:
            import telethon  # noqa: F401
            _TELETHON_INSTALLED = True
        except Exception:
            _TELETHON_INSTALLED = False
    return _TELETHON_INSTALLED


def available():
    if not _telethon_installed():
        return False
    api_id, api_hash = _api_credentials()
    return bool(api_id and api_hash and _bot_token())


def status_text():
    global _LAST_ERROR
    lines = []
    lines.append(f"Telethon installed: "
                 f"{'Yes' if _telethon_installed() else 'No'}")
    api_id, api_hash = _api_credentials()
    lines.append(f"Credentials found: "
                 f"{'Yes' if api_id and api_hash else 'No'}")
    if api_id:
        lines.append(f"api_id: {api_id}")
    lines.append(f"Bot token found: "
                 f"{'Yes' if _bot_token() else 'No'}")
    lines.append(f"Client connected: "
                 f"{'Yes' if _client is not None else 'No'}")
    lines.append(f"Last error: {_LAST_ERROR}")
    return "\n".join(lines)


async def _ensure_client():
    global _client, _lock, _LAST_ERROR
    if _client is not None and _client.is_connected():
        return _client
    async with _lock:
        if _client is not None and _client.is_connected():
            return _client
        if _client is not None:
            try:
                await _client.disconnect()
            except Exception:
                pass
        _client = None
        if not _telethon_installed():
            _LAST_ERROR = ("Telethon is not installed in the bot's "
                           "Python — run: .venv/bin/pip install telethon")
            return None
        try:
            from telethon import TelegramClient
        except Exception as e:
            _LAST_ERROR = f"Telethon import failed: {e}"
            return None
        api_id, api_hash = _api_credentials()
        token = _bot_token()
        if not api_id or not api_hash:
            _LAST_ERROR = ("api/telegram_api.txt not found or invalid — "
                           "it needs two lines: api_id, then api_hash")
            return None
        if not token:
            _LAST_ERROR = "Bot token not found (token.txt / env)"
            return None
        client = None
        try:
            client = TelegramClient(_SESSION_PATH, api_id, api_hash)
            await asyncio.wait_for(
                client.start(bot_token=token), timeout=30)
            _client = client
            _LAST_ERROR = "none"
        except Exception as e:
            _LAST_ERROR = f"MTProto login failed: {e}"
            if client is not None:
                try:
                    await client.disconnect()
                except Exception:
                    pass
            return None
        # No get_dialogs warm-up: Telegram restricts it for bots.
        return _client


def _dialog_record(dialog):
    entity = getattr(dialog, "entity", None)
    if entity is None:
        return None
    raw_id = getattr(entity, "id", None)
    if not isinstance(raw_id, int) or not raw_id:
        return None
    username = getattr(entity, "username", "") or ""
    if username and not username.startswith("@"):
        username = "@" + username
    # Telethon entity classes: User has first_name, Chat/Channel title.
    if hasattr(entity, "first_name"):
        if getattr(entity, "bot", False) or getattr(entity, "deleted", False):
            return None
        name = " ".join(x for x in (
            getattr(entity, "first_name", "") or "",
            getattr(entity, "last_name", "") or "") if x)
        return ("users", raw_id, username, name)
    title = getattr(entity, "title", "") or getattr(dialog, "name", "") or ""
    dialog_id = getattr(dialog, "id", None)
    if isinstance(dialog_id, int) and dialog_id < 0:
        chat_id = dialog_id
    elif hasattr(entity, "megagroup") or hasattr(entity, "broadcast"):
        chat_id = int(f"-100{raw_id}")
    else:
        chat_id = -raw_id
    return ("groups", chat_id, username, title)


_DIALOGS_RESTRICTED = False


async def harvest_dialogs():
    """Every private/group dialog the bot account has ever had.

    Telegram restricts GetDialogs for bot accounts, so this normally
    fails and there is no API route to past private bot users.
    """
    global _LAST_ERROR, _DIALOGS_RESTRICTED
    if _DIALOGS_RESTRICTED:
        _LAST_ERROR = ("Bot dialogs restricted by Telegram "
                       "(GetDialogsRequest)")
        return None
    client = await _ensure_client()
    if client is None:
        return None
    records = {"users": {}, "groups": {}}
    try:
        async for dialog in client.iter_dialogs():
            rec = _dialog_record(dialog)
            if rec:
                kind, ident, username, name = rec
                old = records[kind].get(ident, ("", ""))
                records[kind][ident] = (username or old[0], name or old[1])
    except Exception as e:
        if "restricted" in str(e).lower() or "bot" in str(e).lower():
            _DIALOGS_RESTRICTED = True
        _LAST_ERROR = f"Dialog harvest failed: {e}"
        return None
    _LAST_ERROR = "none"
    return records



async def resolve_user(target, username=None):
    global _LAST_ERROR
    client = await _ensure_client()
    if client is None:
        return None
    attempts = []
    if username:
        attempts.append(username.lstrip("@"))
    # Numeric string must go as int, or Telethon treats it as username/phone.
    if isinstance(target, str) and target.lstrip("-").isdigit():
        target = int(target)
    if target not in attempts:
        attempts.append(target)
    entity = None
    last_exc = None
    for attempt in attempts:
        try:
            entity = await asyncio.wait_for(
                client.get_entity(attempt), timeout=20)
            break
        except Exception as e:
            last_exc = e
            continue
    if entity is None:
        _LAST_ERROR = (f"Could not resolve user {target!r}: "
                       f"{last_exc}")
        return None
    if not hasattr(entity, "premium"):
        _LAST_ERROR = f"Resolved {target!r}, but it is not a user"
        return None
    dc = None
    photo = getattr(entity, "photo", None)
    if photo is not None:
        dc = getattr(photo, "dc_id", None)
        if dc is not None and not 1 <= dc <= 5:
            dc = None
    return {
        "id": getattr(entity, "id", None),
        "first_name": getattr(entity, "first_name", "") or "",
        "last_name": getattr(entity, "last_name", "") or "",
        "username": getattr(entity, "username", None),
        "premium": bool(getattr(entity, "premium", False)),
        "verified": bool(getattr(entity, "verified", False)),
        "bot": bool(getattr(entity, "bot", False)),
        "scam": bool(getattr(entity, "scam", False)),
        "fake": bool(getattr(entity, "fake", False)),
        "lang": getattr(entity, "lang_code", None),
        "dc": dc,
    }


async def fetch_user_flags(target, username=None):
    # Try @username first: bare numeric ID fails on a fresh session (entity uncached).
    resolved = await resolve_user(target, username=username)
    if resolved is None:
        return None
    return {
        "premium": resolved["premium"],
        "verified": resolved["verified"],
        "bot": resolved["bot"],
        "scam": resolved["scam"],
        "fake": resolved["fake"],
        "lang": resolved["lang"],
        "dc": resolved["dc"],
    }


async def mtstatus_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if (not update.effective_user
            or update.effective_user.id != OWNER_ID
            or chat is None or chat.type != "private"):
        if chat is not None and chat.type == "private" \
                and update.message is not None:
            await update.message.reply_text(
                "👑 This command is only for the bot owner 🙂")
        return
    await update.message.reply_text(
        "🔌 <b>MTProto status</b>\n\n"
        + html.escape(status_text()),
        parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("mtstatus", mtstatus_cmd))
