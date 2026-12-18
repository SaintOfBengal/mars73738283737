import json
import os
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent
_DIR = _ROOT / "data" / "mmg"


def _file(uid):
    return _DIR / f"{int(uid)}.json"


def _valid(raw):
    try:
        data = json.loads(raw)
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("app") != "Mars Music Galaxy":
        return None
    if not all(isinstance(data.get(k, []), list)
               for k in ("liked", "recent", "playlists")):
        return None
    return data


async def mmg_cmd(update, ctx):
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or update.effective_chat.type != "private":
        return
    arg = (ctx.args[0].lower() if ctx.args else "")
    if arg == "restore":
        path = _file(user.id)
        if not path.exists():
            await msg.reply_text(
                "🎵 No MMG backup stored for your account yet.\n"
                "Open MarsAi App → Music → Library → Backup / Sync, "
                "then send the mmg-library.json file here.")
            return
        with path.open("rb") as fh:
            await msg.reply_document(
                fh, filename="mmg-library.json",
                caption="🎵 Your Mars Music Galaxy library backup.\n"
                        "Import it in Music → Library → Import Playlist.")
        return
    path = _file(user.id)
    state = "✅ Backup stored for your Telegram account." if path.exists() \
        else "No backup stored yet."
    await msg.reply_text(
        "🎵 <b>Mars Music Galaxy</b>\n"
        f"{state}\n\n"
        "Send your <code>mmg-library.json</code> file here to store it "
        "under your Telegram account.\n"
        "/mmg restore — get your backup back on any phone.",
        parse_mode="HTML")


async def mmg_doc(update, ctx):
    msg = update.effective_message
    user = update.effective_user
    doc = msg.document if msg else None
    if (not doc or not user or update.effective_chat.type != "private"
            or (doc.file_name or "") != "mmg-library.json"):
        return
    if (doc.file_size or 0) > 2_000_000:
        await msg.reply_text("🎵 That backup is too large (max 2 MB).")
        return
    tg_file = await doc.get_file()
    raw = bytes(await tg_file.download_as_bytearray())
    data = _valid(raw)
    if data is None:
        await msg.reply_text("🎵 That is not a valid MMG library backup.")
        return
    _DIR.mkdir(parents=True, exist_ok=True)
    tmp = _file(user.id).with_suffix(".tmp")
    tmp.write_bytes(raw)
    os.replace(tmp, _file(user.id))
    await msg.reply_text(
        "✅ <b>MMG library stored</b> under your Telegram account.\n"
        f"♥ {len(data.get('liked', []))} liked · "
        f"🎧 {len(data.get('recent', []))} recent · "
        f"♪ {len(data.get('playlists', []))} playlists\n"
        "/mmg restore anytime, on any phone.",
        parse_mode="HTML")


def register(app):
    if app.bot_data.get("_mmg_registered"):
        return
    app.bot_data["_mmg_registered"] = True
    from telegram.ext import CommandHandler, MessageHandler, filters
    app.add_handler(CommandHandler("mmg", mmg_cmd))
    app.add_handler(MessageHandler(filters.Document.FileExtension("json"),
                                   mmg_doc), group=5)
