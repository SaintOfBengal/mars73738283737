import asyncio
import atexit
import importlib
import logging
import os
import pkgutil
import re
import signal
import threading
import time
from pathlib import Path

from telegram import BotCommand, Update
from telegram.ext import ApplicationBuilder, TypeHandler
from telegram.request import HTTPXRequest

import extensions
from extensions.common import (close_http_pool, format_health,
                               get_ffmpeg_path, global_error_handler,
                               health_snapshot, low_resource, notify_owner,
                               rate_limit_guard, record_heartbeat,
                               run_shutdown_hooks, set_owner_id,
                               setup_logging, startup_diagnostics)

BOT_COMMANDS = [
    BotCommand("start", "Start the bot"),
    BotCommand("help", "AI-powered help assistant"),
    BotCommand("app", "Open MarsAi Mini App"),
    BotCommand("law", "Any section of any BD law — /law pc 302"),
    BotCommand("id", "Show telegram id"),
    BotCommand("info", "Telegram information lookup"),
    BotCommand("settings", "Manage your preferences"),
    BotCommand("ai", "Chat with AI + web search"),
    BotCommand("aipro", "Ask the Pro AI model"),
    BotCommand("imagine", "🎨 AI image generation"),
    BotCommand("memory", "🧠 What MarsAI remembers about you"),
    BotCommand("forget", "🧹 Erase your AI memory"),
    BotCommand("menu", "⚙️ Open the main menu"),
    BotCommand("song", "Download any music from youtube"),
    BotCommand("yt", "Download any video from youtube"),
    BotCommand("fake", "Generate a fake identity"),
    BotCommand("ocr", "Extract text from images"),
    BotCommand("tr", "Translate text"),
    BotCommand("pdf", "PDF tools"),
    BotCommand("scan", "Scan documents to PDF"),
    BotCommand("coupon", "Find store coupons"),
    BotCommand("p2p", "Binance P2P USDT rates"),
    BotCommand("swap", "Convert crypto at live rates"),
    BotCommand("mkt", "Crypto market overview"),
    BotCommand("price", "Crypto price ticker"),
    BotCommand("style", "Fancy text styles"),
    BotCommand("git", "Download GitHub repository"),
    BotCommand("github", "GitHub user & repo lookup"),
    BotCommand("ip", "IP address lookup"),
    BotCommand("pron", "English pronunciation"),
    BotCommand("con", "Universal file converter"),
    BotCommand("convert", "Convert currency & units"),
    BotCommand("qr", "QR Code Generator"),
    BotCommand("q", "Quote Sticker Generator"),
    BotCommand("kang", "Kang stickers to your own pack"),
    BotCommand("tik", "Download TikTok videos"),
    BotCommand("ig", "Download Instagram media"),
    BotCommand("de", "Encode & Decode text"),
    BotCommand("fb", "Download Facebook videos"),
    BotCommand("time", "World time & calendar"),
    BotCommand("img", "Image toolkit"),
    BotCommand("mail", "Temporary email"),
    BotCommand("zakat", "Calculate your Zakat in Taka"),
    BotCommand("prayer", "Daily prayer times for any city"),
    BotCommand("weather", "Current weather & forecast for any city"),
    BotCommand("remind", "Set a reminder (voice or text)"),
    BotCommand("task", "Save a task"),
    BotCommand("tasks", "List your open tasks"),
    BotCommand("reminders", "List your upcoming reminders"),
    BotCommand("sports", "Live sports scores & fixtures"),
    BotCommand("live", "Live sports menu"),
    BotCommand("fun", "Jokes, facts, dice, 8-ball & more"),
    BotCommand("games", "Play 18 games in Mini App"),
    BotCommand("deals", "Game deals, Epic freebies & alerts"),
    BotCommand("story", "Bengali story books — free PDFs"),
    BotCommand("space", "Live ISS, people in space & space facts"),
    BotCommand("gen", "Password, username, UUID & more generators"),
    BotCommand("mfs", "bKash, Nagad & Rocket cash-out fees"),
    BotCommand("cashout", "Compare all cash-out routes"),
    BotCommand("dl", "Download any media from a link"),
    BotCommand("x", "✖️ X AI · X link = download"),
    BotCommand("short", "Shorten a URL"),
    BotCommand("ban", "Ban a user from the group"),
    BotCommand("kick", "Kick a user from the group"),
    BotCommand("mute", "Mute a user"),
    BotCommand("unmute", "Unmute a user"),
    BotCommand("warn", "Warn a user"),
    BotCommand("purge", "Delete messages in bulk"),
    BotCommand("pin", "Pin a message"),
    BotCommand("rules", "Show group rules"),
    BotCommand("save", "Save a note"),
    BotCommand("notes", "List saved notes"),
    BotCommand("filter", "Add a keyword filter"),
    BotCommand("lock", "Lock a content type"),
    BotCommand("setwelcome", "Set the welcome message"),
    BotCommand("report", "Report a message to admins"),
    BotCommand("afk", "Mark yourself away"),
    BotCommand("approve", "Approve a user"),
    BotCommand("msettings", "Group management settings"),
    BotCommand("admins", "List group admins"),
    BotCommand("aiclear", "Forget this chat's AI history"),
    BotCommand("audio", "Audio from a video link"),
    BotCommand("bkash", "bKash cash-out fees"),
    BotCommand("nagad", "Nagad cash-out fees"),
    BotCommand("mmg", "🎵 Mars Music Galaxy library backup"),
    BotCommand("deal", "Search game deals"),
    BotCommand("dealswatch", "Free game alerts on/off"),
    BotCommand("dmn", "Domain WHOIS lookup"),
    BotCommand("fbp", "Facebook profile photo download"),
    BotCommand("flac", "Song in FLAC quality"),
    BotCommand("li", "Download LinkedIn media"),
    BotCommand("mails", "Manage temporary mailboxes"),
    BotCommand("matchalerts", "Big Match Alerts on/off"),
    BotCommand("minfo", "Media information & hashes"),
    BotCommand("mp3", "Video to MP3"),
    BotCommand("pn", "Download Pinterest media"),
    BotCommand("rich", "Rich message editor"),
    BotCommand("summary", "Summarise recent group chat"),
    BotCommand("tdl", "Download Threads media"),
    BotCommand("thumb", "Video thumbnail download"),
]


setup_logging()
logger = logging.getLogger(__name__)


async def _post_init(app):
    tasks = app.bot_data.setdefault("_core_tasks", [])
    try:
        from extensions.owner import OWNER_ID
        set_owner_id(OWNER_ID)
    except Exception:
        pass
    try:
        from extensions.common import (flush_catchup, heartbeat_loop,
                                       init_offline_window,
                                       sweep_progress)
        offline = init_offline_window()
        if offline:
            logger.info("Bot was offline %.0fs; missed items will "
                        "be caught up per affected chat",
                        offline[1] - offline[0],
                        extra={"event": "offline_window"})
        tasks.append(app.create_task(heartbeat_loop()))
        tasks.append(app.create_task(sweep_progress(app.bot)))

        async def _flush_later():
            await asyncio.sleep(40)
            await flush_catchup(app.bot)

        tasks.append(app.create_task(_flush_later()))
    except Exception:
        logger.exception("heartbeat init failed")
    try:
        me = await app.bot.get_me()
        logger.info("Connected as @%s (id %s)", me.username, me.id,
                    extra={"event": "connected"})
    except Exception:
        logger.exception("get_me failed at startup")
    try:
        await asyncio.to_thread(get_ffmpeg_path)
    except Exception:
        pass
    warnings = startup_diagnostics(LOADED_EXTENSIONS,
                                   FAILED_EXTENSIONS)
    if warnings:
        await notify_owner(app.bot, "Startup warnings",
                           "\n".join(warnings),
                           fingerprint="startup", cooldown=3600)
    try:
        await app.bot.set_my_commands(BOT_COMMANDS)
        logger.info("Registered %d bot commands with Telegram",
                    len(BOT_COMMANDS), extra={"event": "commands"})
    except Exception:
        logger.exception("Failed to register bot commands (Menu button may be missing)")

# Token: paste here, or api/token.txt, or TELEGRAM_BOT_TOKEN env.
TOKEN = "PASTE_YOUR_BOT_TOKEN_HERE"
if TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE":
    TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "").strip() or TOKEN
    _token_file = Path(__file__).parent / "api" / "token.txt"
    if not _token_file.exists():
        _token_file = Path(__file__).parent / "token.txt"
    if TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE" and _token_file.exists():
        try:
            TOKEN = _token_file.read_text(encoding="utf-8").strip() or TOKEN
        except Exception:
            pass


LOADED_EXTENSIONS = []
FAILED_EXTENSIONS = []


def _proc_fields(pid):
    try:
        parts = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        return int(parts[1]), parts[19]  # ppid, starttime
    except Exception:
        return None, None


def _parent_pid(pid):
    return _proc_fields(pid)[0]


def _is_orphan(pid):
    return _parent_pid(pid) == 1


def _is_bot_process(pid):
    # Strict argv match: a container startup shell whose -c string merely
    # mentions main.py (PID reused after restart) is NOT the bot.
    try:
        argv = [a.decode(errors="ignore") for a in
                Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0") if a]
    except Exception:
        return False
    if len(argv) < 2 or "-c" in argv[:2]:
        return False
    exe = Path(argv[0]).name.lower()
    return exe.startswith("python") and Path(argv[1]).name == "main.py"


def _is_ancestor(pid):
    cur = os.getpid()
    for _ in range(32):
        cur = _parent_pid(cur)
        if not cur or cur <= 1:
            return False
        if cur == pid:
            return True
    return False


def _acquire_lock(lock=None):
    lock = Path(lock) if lock else Path(__file__).parent / "bot.lock"
    if lock.exists():
        raw = ""
        try:
            raw = lock.read_text().strip()
        except Exception:
            pass
        pid_s, _, start_s = raw.partition(":")
        try:
            pid = int(pid_s)
        except Exception:
            pid = None
        if pid and pid != os.getpid() and not _is_ancestor(pid):
            alive = True
            try:
                os.kill(pid, 0)
            except Exception:
                alive = False
            # Stale if dead, PID reused (starttime differs), or the PID now
            # belongs to a non-bot process (e.g. Wispbyte startup shell).
            if alive and _is_bot_process(pid) and (
                    not start_s or _proc_fields(pid)[1] == start_s):
                if _is_orphan(pid):
                    print(f"🧹 Old bot (PID {pid}) is orphaned — stopping "
                          f"it and taking over...")
                    try:
                        os.kill(pid, signal.SIGTERM)
                    except Exception:
                        pass
                    for _ in range(20):
                        try:
                            os.kill(pid, 0)
                        except Exception:
                            break
                        time.sleep(0.1)
                    else:
                        try:
                            os.kill(pid, signal.SIGKILL)
                        except Exception:
                            pass
                else:
                    print(f"❌ Another bot is already running (PID {pid}).")
                    print("   Stop it first, or kill it with: "
                          "pkill -f 'python main.py'")
                    print("   Only ONE bot can run with this token.")
                    raise SystemExit(1)
        try:
            lock.unlink()
        except Exception:
            pass
    token = f"{os.getpid()}:{_proc_fields(os.getpid())[1] or ''}"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        with os.fdopen(fd, "w") as fh:
            fh.write(token)
    except FileExistsError:
        print("❌ Another bot just started (lock race). "
              "Only ONE bot can run with this token at a time.")
        raise SystemExit(1)
    except Exception:
        pass

    def _release_lock():
        try:
            if lock.read_text().strip() == token:
                lock.unlink(missing_ok=True)
        except Exception:
            pass

    atexit.register(_release_lock)
    return lock


def _watch_parent():
    parent = os.getppid()
    if parent <= 1:
        return
    while True:
        time.sleep(5)
        ppid = os.getppid()
        if ppid != parent or ppid == 1:
            # Parent session is gone: ask PTB to shut down gracefully
            # (heartbeat, state flush, pool close), hard-exit only if
            # that stalls, so no orphan keeps polling the token.
            logger.warning("parent process gone; graceful shutdown",
                           extra={"event": "parent_gone"})
            threading.Timer(15, os._exit, args=(0,)).start()
            os.kill(os.getpid(), signal.SIGTERM)
            return


_PING_LAST = {}


async def ping_cmd(update, context):
    if update.message is None:
        return
    user = update.effective_user
    chat = update.effective_chat
    try:
        from extensions.owner import OWNER_ID as _oid
    except Exception:
        _oid = 5371579102
    if not user or user.id != _oid or chat is None \
            or chat.type != "private":
        if chat is not None and chat.type == "private":
            await update.message.reply_text(
                "👑 This command is only for the bot owner 🙂")
        return
    key = user.id if user else update.message.chat_id
    now = time.time()
    if now - _PING_LAST.get(key, 0) < 10:
        return
    _PING_LAST[key] = now
    if len(_PING_LAST) > 5000:
        for k in [k for k, t in list(_PING_LAST.items())
                  if now - t >= 60]:
            _PING_LAST.pop(k, None)
    try:
        await asyncio.to_thread(get_ffmpeg_path)
    except Exception:
        pass
    text = format_health(
        health_snapshot(LOADED_EXTENSIONS, FAILED_EXTENSIONS),
        detailed=True)
    if FAILED_EXTENSIONS:
        text += ("\n\nFix: <code>pip install -r requirements.txt</code>"
                 " then restart with <code>python main.py</code>")
    await update.message.reply_text(text, parse_mode="HTML",
                                    disable_web_page_preview=True)


def load_extensions(app):
    global LOADED_EXTENSIONS, FAILED_EXTENSIONS
    if LOADED_EXTENSIONS:
        return LOADED_EXTENSIONS
    LOADED_EXTENSIONS = []
    FAILED_EXTENSIONS = []
    modules = {}
    for info in pkgutil.iter_modules(extensions.__path__):
        name = info.name
        try:
            mod = importlib.import_module(f"extensions.{name}")
        except Exception:
            logger.exception("Failed to import extensions.%s", name)
            FAILED_EXTENSIONS.append(name)
            continue
        register = getattr(mod, "register", None)
        if callable(register):
            modules[name] = mod

    order = []
    if "menu" in modules:
        order.append("menu")
    order.extend(sorted(n for n in modules if n not in ("menu", "downloaders")))
    if "downloaders" in modules:
        order.append("downloaders")

    loaded = []
    started = time.monotonic()
    for name in order:
        ext_started = time.monotonic()
        try:
            modules[name].register(app)
        except Exception:
            logger.exception("Failed to register extensions.%s", name,
                             extra={"event": "extension_failed",
                                    "extension": name})
            FAILED_EXTENSIONS.append(name)
            continue
        loaded.append(name)
        elapsed_ms = int((time.monotonic() - ext_started) * 1000)
        logger.info("Loaded extension: %s (%d ms)", name, elapsed_ms,
                    extra={"event": "extension_loaded",
                           "extension": name,
                           "duration_ms": elapsed_ms})
    handlers = sum(len(group) for group in app.handlers.values())
    logger.info("Extensions ready: %d loaded, %d failed, %d handlers "
                "in %.1fs", len(loaded), len(FAILED_EXTENSIONS),
                handlers, time.monotonic() - started,
                extra={"event": "extensions_ready"})
    order = loaded
    LOADED_EXTENSIONS = order
    from telegram.ext import CommandHandler
    app.add_handler(CommandHandler("ping", ping_cmd))
    print(f"✅ Loaded extensions: {', '.join(order) or 'none'}")
    if FAILED_EXTENSIONS:
        print(f"⚠️ FAILED extensions (not loaded): {', '.join(FAILED_EXTENSIONS)}")
        print("   Fix: pip install -r requirements.txt, then restart: python main.py")
    return order


def main():
    if not TOKEN or TOKEN == "PASTE_YOUR_BOT_TOKEN_HERE":
        raise SystemExit("BOT TOKEN is not set!\nPaste your token in the TOKEN line at the top of main.py")
    if not re.fullmatch(r"\d{6,}:[A-Za-z0-9_-]{30,}", TOKEN):
        raise SystemExit("BOT TOKEN looks malformed (expected "
                         "123456:ABC-DEF...). Check api/token.txt "
                         "or the TOKEN line in main.py")
    # Long timeouts: slow phone uploads exceed PTB's 5s defaults.
    request = HTTPXRequest(
        connection_pool_size=4 if low_resource() else 8,
        connect_timeout=30.0,
        read_timeout=300.0,
        write_timeout=300.0,
        pool_timeout=60.0,
    )
    _acquire_lock()  # before extensions: refuse a 2nd instance early

    async def _post_shutdown(_app):
        logger.info("Shutting down gracefully",
                    extra={"event": "shutdown"})
        for task in _app.bot_data.pop("_core_tasks", []):
            task.cancel()
        await run_shutdown_hooks()
        try:
            await asyncio.to_thread(record_heartbeat, True)
        except Exception:
            pass
        close_http_pool()
        logger.info("Shutdown complete", extra={"event": "shutdown"})

    app = (ApplicationBuilder().token(TOKEN).request(request)
           .post_init(_post_init).post_shutdown(_post_shutdown)
           .build())
    app.add_error_handler(global_error_handler)
    # Flood guard first (group -3, before owner tracking at -2 and
    # every extension): blocked commands/callbacks stop here.
    app.add_handler(TypeHandler(Update, rate_limit_guard), group=-3)
    load_extensions(app)
    threading.Thread(target=_watch_parent, daemon=True).start()
    try:
        from extensions import sticker as _sticker
        _sver = f"Sticker v{_sticker.VERSION}"
    except Exception:
        _sver = "Sticker version unknown"
    print(f"🤖 Mars Ai Assistant 🔥 is running... Ctrl+C to stop")
    print(f"   {_sver} | {len(LOADED_EXTENSIONS)} extensions loaded")
    if FAILED_EXTENSIONS:
        print(f"   ⚠️ Failed: {', '.join(FAILED_EXTENSIONS)}")
    app.run_polling(
        drop_pending_updates=False,
        # 30s long-poll + only update types handlers use: idle
        # polling cost near zero on CPU-capped hosts.
        timeout=30,
        poll_interval=0.5,
        allowed_updates=["message", "callback_query",
                         "my_chat_member", "chat_member"],
        stop_signals=(signal.SIGINT, signal.SIGTERM))


if __name__ == "__main__":
    main()
