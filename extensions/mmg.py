import asyncio
import html as _html
import json
import os
import re
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
import xml.etree.ElementTree as ET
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

_YTM = "https://ytm.vrma.dev"
_MAX = 2500
_SP_RE = re.compile(r"(?:open\.spotify\.com/(?:intl-[a-z-]+/)?(?:embed/)?|spotify:)(playlist|album)[:/]([A-Za-z0-9]{22})")
_YT_RE = re.compile(r"[?&]list=([A-Za-z0-9_-]{10,64})")


def _get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(3_000_000)


def _spotify(kind, pid):
    raw = _get(f"https://open.spotify.com/embed/{kind}/{pid}").decode("utf-8", "ignore")
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', raw, re.S)
    if not m:
        raise ValueError("Spotify playlist is private or unavailable.")
    state = json.loads(m.group(1))["props"]["pageProps"]["state"]
    ent = state["data"]["entity"]
    items = [{"title": t.get("title", ""), "artist": t.get("subtitle", "")}
             for t in ent.get("trackList") or [] if t.get("title")]
    # embed caps at 100 — paginate the public API with the embed session
    # token in 100-track pages up to _MAX
    token = ((state.get("settings") or {}).get("session") or {}).get("accessToken")
    total = None
    if token and len(items) >= 100:
        import time
        offset = 100
        while offset < _MAX:
            url = (f"https://api.spotify.com/v1/{kind}s/{pid}/tracks"
                   f"?limit=100&offset={offset}")
            page = None
            for attempt in range(3):
                try:
                    req = urllib.request.Request(url, headers={
                        "User-Agent": "Mozilla/5.0",
                        "Authorization": f"Bearer {token}"})
                    with urllib.request.urlopen(req, timeout=20) as r:
                        page = json.loads(r.read(3_000_000))
                    break
                except Exception:
                    if attempt < 2:
                        time.sleep(2 * (attempt + 1))
            if not page:
                break
            total = page.get("total") or total
            for entry in page.get("items") or []:
                t = entry.get("track") or {}
                if t.get("name"):
                    items.append({
                        "title": t["name"],
                        "artist": ", ".join(a.get("name", "")
                                            for a in t.get("artists") or [])})
            if not page.get("next") or len(items) >= (total or _MAX):
                break
            offset += 100
    return ent.get("name") or "Spotify Playlist", items[:_MAX], total


def _youtube(pid):
    url = f"https://www.youtube.com/playlist?list={pid}"
    try:
        import yt_dlp
        opts = {"quiet": True, "no_warnings": True, "extract_flat": True,
                "playlistend": _MAX, "socket_timeout": 15}
        with yt_dlp.YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        items = []
        for e in info.get("entries") or []:
            title = (e.get("title") or "").strip()
            if not title or title in ("[Private video]", "[Deleted video]"):
                continue
            title = re.sub(r"\s*[\(\[][^)\]]*(official|video|audio|lyrics|visualizer|mv|hd|4k)[^)\]]*[\)\]]", "", title, flags=re.I).strip()
            artist = e.get("uploader") or e.get("channel") or ""
            if " - " in title:
                artist, title = [x.strip() for x in title.split(" - ", 1)]
            items.append({"title": title, "artist": artist.replace(" - Topic", ""), "ytId": e.get("id") or ""})
        if items:
            return info.get("title") or "YouTube Playlist", items[:_MAX], len(items)
    except Exception:
        pass
    raw = _get(f"https://www.youtube.com/feeds/videos.xml?playlist_id={pid}")
    root = ET.fromstring(raw)
    ns = {"a": "http://www.w3.org/2005/Atom"}
    name = root.findtext("a:title", "YouTube Playlist", ns)
    items = []
    for e in root.findall("a:entry", ns):
        title = e.findtext("a:title", "", ns)
        artist = e.findtext("a:author/a:name", "", ns)
        if " - " in title:
            artist, title = [x.strip() for x in title.split(" - ", 1)]
        if title:
            items.append({"title": title, "artist": artist})
    return name, items[:_MAX], len(items)


def _dur(v):
    parts=[int(x) for x in str(v or "").split(":") if x.isdigit()]
    return parts[0]*3600+parts[1]*60+parts[2] if len(parts)==3 else \
        parts[0]*60+parts[1] if len(parts)==2 else 0


def _norm(r):
    th=r.get("thumbnails") or []
    img=th[-1]["url"] if th else ""
    vid=r.get("videoId") or ""
    return {"id": "yt"+vid, "ytId": vid,
            "title": _html.unescape(r.get("title") or "Unknown"),
            "artist": _html.unescape(r.get("artist") or "Unknown artist"),
            "album": _html.unescape(r.get("album") or ""),
            "dur": _dur(r.get("duration")),
            "img": re.sub(r"=w\d+-h\d+", "=w500-h500", img), "imgSm": img,
            "url": "", "url160": "", "url96": "", "lang": "", "year": "",
            "plays": 0, "source": "YouTube Music"}


def _match(item):
    if item.get("ytId"):
        vid=item["ytId"]
        return {"id": "yt"+vid, "ytId": vid, "title": item["title"],
                "artist": item.get("artist") or "YouTube", "album": "",
                "dur": 0, "img": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg",
                "imgSm": f"https://i.ytimg.com/vi/{vid}/mqdefault.jpg",
                "url": "", "url160": "", "url96": "", "lang": "", "year": "",
                "plays": 0, "source": "YouTube Music"}
    q = urllib.parse.quote(f"{item['title']} {item['artist']}".strip())
    def words(x):
        return set(re.findall(r"[a-z0-9]+", _html.unescape(x or "").lower()))
    tw, aw = words(item["title"]), words(item.get("artist"))
    best, best_score = None, -1
    try:
        data = json.loads(_get(f"{_YTM}/search?q={q}&type=songs", 15))
        for r in (data or {}).get("results") or []:
            song = _norm(r)
            if not song["ytId"] or not 40 < song["dur"] < 900:
                continue
            score = 3 * len(tw & words(song["title"])) + 2 * len(aw & words(song["artist"]))
            if re.search(r"remix|cover|live|karaoke|slowed|reverb", song["title"], re.I) \
                    and not re.search(r"remix|cover|live", item["title"], re.I):
                score -= 4
            if score > best_score:
                best, best_score = song, score
    except Exception:
        pass
    return best


def import_link(link):
    m = _SP_RE.search(link or "")
    if m:
        name, items, total = _spotify(m.group(1), m.group(2))
        source = "Spotify"
    else:
        m = _YT_RE.search(link or "")
        if not m or "youtu" not in (link or ""):
            raise ValueError("Send a public Spotify or YouTube playlist link.")
        name, items, total = _youtube(m.group(1))
        source = "YouTube"
    if not items:
        raise ValueError("No tracks found — playlist may be private.")
    matched, missing, seen, cache = [], [], set(), {}
    # chunked matching (100 at a time) so 2000+ track playlists stay
    # bounded in memory; identical title+artist matched once
    for start in range(0, len(items), 100):
        chunk = items[start:start + 100]
        todo, keys = [], []
        for item in chunk:
            key = (item["title"].lower(), (item.get("artist") or "").lower(),
                   item.get("ytId") or "")
            keys.append(key)
            if key not in cache and key not in {k for k in keys[:-1]}:
                todo.append(item)
        if todo:
            with ThreadPoolExecutor(max_workers=8) as pool:
                for item, song in zip(todo, pool.map(_match, todo)):
                    cache[(item["title"].lower(),
                           (item.get("artist") or "").lower(),
                           item.get("ytId") or "")] = song
        for item, key in zip(chunk, keys):
            song = cache.get(key)
            if not song:
                missing.append(item["title"])
            elif song["id"] not in seen:
                seen.add(song["id"])
                matched.append(song)
    partial = bool(total and total > len(items))
    return source, name, matched, missing, len(items), total if partial else None


def _store_playlist(uid, name, songs):
    _DIR.mkdir(parents=True, exist_ok=True)
    path = _file(uid)
    data = None
    if path.exists():
        data = _valid(path.read_bytes())
    if data is None:
        data = {"app": "Mars Music Galaxy", "version": 2,
                "liked": [], "recent": [], "playlists": []}
    playlists = data.setdefault("playlists", [])
    for pl in playlists:
        if pl.get("name") == name:
            have = {x.get("id") for x in pl.get("songs", [])}
            pl["songs"] = pl.get("songs", []) + [x for x in songs if x["id"] not in have]
            break
    else:
        playlists.append({"name": name, "songs": songs})
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data), encoding="utf-8")
    os.replace(tmp, path)
    return path


async def _import_cmd(msg, user, link):
    async def _typing():
        while True:
            try:
                await msg.chat.send_action("typing")
            except Exception:
                return
            await asyncio.sleep(4)
    task = asyncio.create_task(_typing())
    try:
        source, name, matched, missing, found, total = \
            await asyncio.to_thread(import_link, link)
    except Exception as exc:
        await msg.reply_text(f"🎵 {exc}\nMake sure the playlist is public, then try again.")
        return
    finally:
        task.cancel()
    if not matched:
        await msg.reply_text("🎵 No tracks could be matched in MMG yet.")
        return
    path = _store_playlist(user.id, name, matched)
    note = f"\n⚠️ {len(missing)} unavailable in MMG" if missing else ""
    if total:
        note += (f"\n⚠️ Spotify only gave {found} of {total} tracks this time "
                 "(rate limit) — run /mmg import again later to add the rest, "
                 "duplicates are skipped automatically.")
    with path.open("rb") as fh:
        await msg.reply_document(
            fh, filename="mmg-library.json",
            caption=(f"✅ <b>{_html.escape(name)}</b> imported from {source}\n"
                     f"🎵 {len(matched)} songs matched & saved under your Telegram account.{note}\n"
                     "Open Music → Library → Import Playlist → choose this file once — "
                     "then it auto-syncs to your account forever. ☁️"),
            parse_mode="HTML")


async def mmg_cmd(update, ctx):
    msg = update.effective_message
    user = update.effective_user
    if not msg or not user or update.effective_chat.type != "private":
        return
    arg = (ctx.args[0].lower() if ctx.args else "")
    link = " ".join(ctx.args[1:]) if arg == "import" else " ".join(ctx.args or [])
    if "spotify.com" in link or "spotify:" in link or "youtu" in link:
        await _import_cmd(msg, user, link)
        return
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
        "/mmg import <Spotify/YouTube Music playlist link> — import a public playlist\n"
        "/mmg restore — get your backup back on any phone.",
        parse_mode="HTML")


async def mmg_doc(update, ctx):
    msg = update.effective_message
    user = update.effective_user
    doc = msg.document if msg else None
    if (not doc or not user or update.effective_chat.type != "private"
            or (doc.file_name or "") != "mmg-library.json"):
        return
    if (doc.file_size or 0) > 10_000_000:
        await msg.reply_text("🎵 That backup is too large (max 10 MB).")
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
