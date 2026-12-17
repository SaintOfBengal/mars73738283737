import asyncio
import html
import io
import logging
import random
import re
from urllib.parse import urljoin, urlparse

from telegram.error import NetworkError, TimedOut
from telegram.ext import CommandHandler

logger = logging.getLogger(__name__)

from .common import (
    Progress,
    URL_RE,
    clean_error,
    get_info,
    pil_missing_error,
    PIL_MISSING_MSG,
)

YT_URL_RE = re.compile(
    r"(?:https?://)?(?:www\.|m\.|music\.)?"
    r"(?:youtube\.com/(?:watch\?(?:[^#\s]*&)?v=|embed/|shorts/|live/|v/)"
    r"|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])"
)
VIDEO_ID_RE = re.compile(r"^[A-Za-z0-9_-]{11}$")


def _extract_yt_url(text):
    if not text:
        return None
    m = YT_URL_RE.search(text)
    if m:
        return f"https://www.youtube.com/watch?v={m.group(1)}"
    token = text.strip().split()[0] if text.strip() else ""
    if VIDEO_ID_RE.match(token):
        return f"https://www.youtube.com/watch?v={token}"
    for url in URL_RE.findall(text):
        host = (urlparse(url).hostname or "").lower()
        if host == "youtu.be" or host.endswith(".youtu.be") or \
                host == "youtube.com" or host.endswith(".youtube.com"):
            return url
    return None


def _url_from_update(update, context):
    if context.args:
        url = _extract_yt_url(" ".join(context.args))
        if url:
            return url
    msg = update.message
    if msg and msg.reply_to_message:
        src = msg.reply_to_message
        url = _extract_yt_url(src.text or src.caption or "")
        if url:
            return url
    return None


def _best_thumbnail(info):
    if not isinstance(info, dict):
        return None, 0, 0
    cands = [t for t in (info.get("thumbnails") or [])
             if isinstance(t, dict) and t.get("url")]
    best = None
    best_key = (-1, -1)
    for t in cands:
        def _n(v):
            try:
                return int(float(v or 0))
            except (TypeError, ValueError):
                return 0
        key = (_n(t.get("width")), _n(t.get("height")))
        if key >= best_key:  # >= keeps the last (highest-res) on ties
            best_key = key
            best = t
    if best is not None:
        return best["url"], best_key[0], best_key[1]
    thumb = info.get("thumbnail")
    return (thumb, 0, 0) if thumb else (None, 0, 0)


_THUMB_HOSTS = (".ytimg.com", ".ggpht.com",
                ".googleusercontent.com")


def _thumb_host_ok(url):
    host = (urlparse(url or "").hostname or "").lower()
    return host == "ytimg.com" or host.endswith(_THUMB_HOSTS)


def _download_png_once(url):
    if not _thumb_host_ok(url) \
            or urlparse(url).scheme not in ("http", "https"):
        raise RuntimeError("Thumbnail host isn't a YouTube image host.")
    import requests
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
               "AppleWebKit/537.36 (KHTML, like Gecko) "
               "Chrome/120.0.0.0 Safari/537.36"}
    for _hop in range(4):
        if not _thumb_host_ok(url):
            raise RuntimeError("Thumbnail host isn't a YouTube image host.")
        with requests.get(url, timeout=30, stream=True,
                          allow_redirects=False,
                          headers=headers) as r:
            if r.status_code in (301, 302, 303, 307, 308) \
                    and r.headers.get("Location"):
                url = urljoin(url, r.headers["Location"])
                continue
            r.raise_for_status()
            ctype = (r.headers.get("Content-Type") or "").lower()
            if ctype and not ctype.startswith("image/"):
                raise RuntimeError("Thumbnail response wasn't an image.")
            chunks, total = [], 0
            for chunk in r.iter_content(chunk_size=65536):
                total += len(chunk)
                if total > 20 * 1024 * 1024:
                    raise RuntimeError("Thumbnail file is over 20 MB.")
                chunks.append(chunk)
        break
    else:
        raise RuntimeError("Thumbnail redirects too many times.")
    from PIL import Image
    img = Image.open(io.BytesIO(b"".join(chunks)))
    img.load()
    if img.width * img.height > 40_000_000:
        raise RuntimeError("Thumbnail image is too large to process.")
    if img.mode not in ("RGB", "RGBA"):
        img = img.convert("RGB")
    w, h = img.size
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf, w, h


def _download_png(url):
    import time as _time
    last = None
    for attempt in range(3):
        try:
            return _download_png_once(url)
        except Exception as e:
            last = e
            if not _is_transient(e) or attempt == 2:
                raise
            _time.sleep(min(8, 2 * (2 ** attempt))
                        + random.uniform(0, 1))
    raise last


def _video_link(url):
    return (f'<a href="{html.escape(url, quote=True)}">Video Link</a>'
            if url.startswith("http") else "")


def _safe_error(exc) -> str:
    msg = clean_error(exc).lower()
    if any(w in msg for w in ("private", "login", "sign in", "cookies")):
        return ("❌ This video is private or needs a signed-in "
                "account — the bot does not use logins or cookies.")
    if "age" in msg and ("restrict" in msg or "confirm" in msg):
        return ("❌ YouTube age-restricted this video — it needs a "
                "signed-in account, and the bot does not use logins.")
    if any(w in msg for w in ("in your country", "geo", "copyright",
                              "blocked it")):
        return "❌ YouTube blocked this video in this region."
    if any(w in msg for w in ("live", "premiere", "members-only",
                              "members only")):
        return ("❌ This is live, a premiere, or members-only — "
                "try again after it ends / goes public.")
    if any(w in msg for w in ("not found", "404", "unavailable",
                              "removed", "deleted", "does not exist")):
        return ("❌ YouTube says this video is unavailable — it may "
                "be removed, private, or the link is wrong.")
    if any(w in msg for w in ("429", "too many requests", "rate")):
        return "❌ YouTube is rate-limiting right now — try again in a minute."
    if any(w in msg for w in ("timed out", "timeout")):
        return "❌ YouTube timed out — try again, or on WiFi."
    if "thumbnail" in msg:
        return "❌ Couldn't get that thumbnail — try again in a bit."
    return "❌ Couldn't fetch that from YouTube — check the link is public and try again."


_TRANSIENT = ("timed out", "timeout", "connection", "temporarily",
              "429", "too many requests", "http error 5", "502",
              "503", "504", "eof occurred", "remote end closed")


def _is_transient(exc):
    return isinstance(exc, (TimeoutError, ConnectionError)) or \
        any(w in clean_error(exc).lower() for w in _TRANSIENT)


async def _backoff(attempt):
    await asyncio.sleep(min(10, 2 * (2 ** attempt))
                        + random.uniform(0, 1))


def _acquire(update, key):
    """Share the downloaders job pool (per-user + global caps)."""
    try:
        from .downloaders import acquire_job, _job_limit_text
    except Exception:
        return "", None, None
    user_id = (update.effective_user.id if update.effective_user
               else update.effective_chat.id)
    why = acquire_job(user_id, key)
    if why:
        return _job_limit_text(why), None, None

    def _release():
        try:
            from .downloaders import release_job
            release_job(user_id, key)
        except Exception:
            pass
    return "", user_id, _release


async def _fetch_info(url):
    for attempt in range(3):
        try:
            info = await asyncio.to_thread(get_info, url)
            return info if isinstance(info, dict) else {}
        except Exception as e:
            if not _is_transient(e) or attempt == 2:
                raise
            logger.warning("YT info retry %s", attempt + 1)
            await _backoff(attempt)


async def ytag_cmd(update, context):
    url = _url_from_update(update, context)
    if not url:
        await update.message.reply_text(
            "🏷️ <b>YouTube Tags</b>\n\n"
            "Usage: <code>/ytag &lt;YouTube link&gt;</code>\n"
            "Or reply to a message containing a link with "
            "<code>/ytag</code>.", parse_mode="HTML")
        return
    limit_msg, _uid, release = _acquire(update, f"ytag:{url}")
    if limit_msg:
        await update.message.reply_text(limit_msg)
        return
    progress = await Progress.send(
        update.message, "🏷️ <b>Fetching tags…</b>", _video_link(url))
    try:
        info = await _fetch_info(url)
    except Exception as e:
        logger.warning("ytag failed: %s", clean_error(e)[:200])
        await progress.fail(_safe_error(e))
        if release:
            release()
        return
    seen_tags, tags = set(), []
    for t in info.get("tags") or []:
        if isinstance(t, str) and t.strip() \
                and t.strip().lower() not in seen_tags:
            seen_tags.add(t.strip().lower())
            tags.append(t.strip())
    title = str(info.get("title") or "video").strip()
    if not tags:
        try:
            await update.message.reply_text(
                f"🏷️ <b>{html.escape(title[:120])}</b>\n\n"
                f"This video has no tags.", parse_mode="HTML")
        except Exception as e:
            await progress.fail(_safe_error(e))
            return
        finally:
            if release:
                release()
        await progress.finish()
        return
    # Truncate raw body before escaping; never slice an entity/tag.
    body = "\n".join(tags)
    truncated = False
    while len(html.escape(body)) > 3200 and body:
        truncated = True
        body = body[:len(body) * 3 // 4].rsplit("\n", 1)[0]
    if truncated:
        body += "\n…"
    text = (f"🏷️ <b>Video Tags</b>\n\n"
            f"{html.escape(title[:120])}\n"
            f"{len(tags)} tag{'s' if len(tags) != 1 else ''}"
            + (" (list trimmed)" if truncated else "")
            + f"\n\n<pre>{html.escape(body)}</pre>\n\n"
            "<i>Tap the block to copy all tags.</i>")
    try:
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await progress.fail(_safe_error(e))
        return
    finally:
        if release:
            release()
    await progress.finish()


async def yth_cmd(update, context):
    url = _url_from_update(update, context)
    if not url:
        await update.message.reply_text(
            "🖼️ <b>YouTube Thumbnail</b>\n\n"
            "Usage: <code>/yth &lt;YouTube link&gt;</code>\n"
            "Or reply to a message containing a link with "
            "<code>/yth</code>.", parse_mode="HTML")
        return
    limit_msg, _uid, release = _acquire(update, f"yth:{url}")
    if limit_msg:
        await update.message.reply_text(limit_msg)
        return
    progress = await Progress.send(
        update.message, "🖼️ <b>Fetching thumbnail…</b>",
        _video_link(url))
    try:
        return await _yth_inner(update, progress, url)
    finally:
        if release:
            release()


async def _yth_inner(update, progress, url):
    try:
        info = await _fetch_info(url)
    except Exception as e:
        logger.warning("yth info failed: %s", clean_error(e)[:200])
        await progress.fail(_safe_error(e))
        return
    thumb_url, w, h = _best_thumbnail(info)
    if not thumb_url:
        await progress.fail("❌ Thumbnail not found for this video.")
        return
    title = str(info.get("title") or "").strip()
    progress.stage("🖼️ Downloading thumbnail…")
    try:
        png, pw, ph = await asyncio.to_thread(_download_png, thumb_url)
    except Exception as e:
        if pil_missing_error(e):
            await progress.fail(html.escape(PIL_MISSING_MSG))
            return
        logger.warning("yth download failed: %s", clean_error(e)[:200])
        await progress.fail(_safe_error(e))
        return
    png.name = "thumbnail.png"
    res = f"{pw}×{ph}" if pw and ph else (f"{w}×{h}" if w and h else "")
    caption = "🖼️ <b>Thumbnail</b>"
    if title and title.lower() != "thumbnail":
        caption += f"\n\n{html.escape(title[:700])}"
    link = info.get("webpage_url") or url
    if link.startswith("http"):
        caption += (f'\n\n<a href="'
                    f'{html.escape(link, quote=True)}">Video Link</a>')
    size_kb = max(1, round(len(png.getvalue()) / 1024))
    caption += (f"\n\nResolution: <code>{res or '—'}</code> · PNG"
                f" · {size_kb} KB")
    progress.stage("📤 Uploading…")
    try:
        for attempt in range(3):
            try:
                png.seek(0)
                if len(png.getvalue()) > 10 * 1024 * 1024 \
                        or pw + ph > 10000:
                    await update.message.reply_document(
                        document=png, filename="thumbnail.png",
                        caption=caption, parse_mode="HTML",
                        read_timeout=60, write_timeout=300,
                        connect_timeout=30, pool_timeout=30)
                else:
                    await update.message.reply_photo(
                        photo=png, caption=caption, parse_mode="HTML",
                        read_timeout=60, write_timeout=120,
                        connect_timeout=30, pool_timeout=30)
                break
            except (TimedOut, NetworkError):
                if attempt == 2:
                    raise
                await _backoff(attempt)
    except Exception as e:
        await progress.fail(_safe_error(e))
        return
    finally:
        png.close()
    await progress.finish()


def register(app):
    app.add_handler(CommandHandler("ytag", ytag_cmd))
    app.add_handler(CommandHandler("yth", yth_cmd))
