import asyncio
import html
import ipaddress
import os
import random
import re
import secrets
import shutil
import tempfile
import time
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from telegram import InputMediaDocument, InputMediaPhoto
from telegram.error import NetworkError, TimedOut
from telegram.ext import CommandHandler, MessageHandler, filters

from .common import (
    AUDIO_FORMATS,
    PersistedDict,
    Progress,
    _download_bytes,
    _get_public,
    COMMON_OPTS,
    MAX_SIZE_MB,
    URL_RE,
    clean_error,
    download_media,
    get_info,
    logger,
    normalize_audio_format,
    resolve_url,
)

SITE_PRESETS = {
    "facebook": None,
    "instagram": None,
    "linkedin": None,
    "pinterest": None,
    "threads": None,
    "tiktok": None,
    "youtube": 720,
    "x": None,
}
SOCIAL_SITES = {"facebook", "instagram", "linkedin", "pinterest",
                "threads", "tiktok", "x"}

SITE_LABELS = {
    "facebook": "Facebook",
    "instagram": "Instagram",
    "linkedin": "LinkedIn",
    "pinterest": "Pinterest",
    "threads": "Threads",
    "tiktok": "TikTok",
    "youtube": "YouTube",
    "x": "X (Twitter)",
}


# Match hostname only, never substrings (x.com inside max.com etc.).
def detect_site(url: str) -> str:
    u = (url or "").strip()
    host = (urlparse(u if "://" in u else f"https://{u}").hostname
            or "").lower()
    def _is(*domains):
        return any(host == d or host.endswith("." + d) for d in domains)
    if _is("facebook.com", "fb.watch", "fb.gg", "fb.com"):
        return "facebook"
    if _is("instagram.com", "instagr.am"):
        return "instagram"
    if _is("tiktok.com"):
        return "tiktok"
    if "pinterest." in host or _is("pin.it"):
        return "pinterest"
    if _is("threads.net", "threads.com"):
        return "threads"
    if _is("linkedin.com"):
        return "linkedin"
    if _is("youtube.com", "youtu.be"):
        return "youtube"
    if _is("twitter.com", "x.com"):
        return "x"
    return ""


def parse_quality(args, default=720):
    if args and args[0].lower() in ("orig", "original"):
        return None, " ".join(args[1:])
    if args and re.fullmatch(r"(144|240|360|480|720|1080|1440|2160)[pP]?", args[0]):
        return int(args[0].rstrip("pP")), " ".join(args[1:])
    return default, " ".join(args)


# Deep-link post IDs: whitelist shapes only, never free text.
_ID_PATTERNS = {
    "linkedin": [
        (r"(\d{10,25})", "https://www.linkedin.com/feed/update/urn:li:activity:{}"),
        (r"u(\d{10,25})", "https://www.linkedin.com/feed/update/urn:li:ugcPost:{}"),
        (r"s(\d{10,25})", "https://www.linkedin.com/feed/update/urn:li:share:{}"),
    ],
    "x": [(r"(\d{5,25})", "https://x.com/i/status/{}")],
    "tiktok": [
        (r"v(\d{10,25})", "https://www.tiktok.com/@_/video/{}"),
        (r"p(\d{10,25})", "https://www.tiktok.com/@_/photo/{}"),
        (r"s([A-Za-z0-9]{5,16})", "https://vm.tiktok.com/{}/"),
    ],
    "instagram": [
        (r"r([A-Za-z0-9_-]{5,20})", "https://www.instagram.com/reel/{}/"),
        (r"p([A-Za-z0-9_-]{5,20})", "https://www.instagram.com/p/{}/"),
        (r"s([A-Za-z0-9_-]{5,20})", "https://www.instagram.com/share/{}/"),
    ],
    "facebook": [
        (r"v(\d{5,25})", "https://www.facebook.com/watch?v={}"),
        (r"r(\d{5,25})", "https://www.facebook.com/reel/{}"),
        (r"p(\d{5,25})", "https://www.facebook.com/photo/?fbid={}"),
        (r"w([A-Za-z0-9_-]{5,20})", "https://fb.watch/{}/"),
        (r"s([vrp])([A-Za-z0-9_-]{5,20})", "https://www.facebook.com/share/{}/{}/"),
    ],
    "pinterest": [
        (r"(\d{5,25})", "https://www.pinterest.com/pin/{}/"),
        (r"s([A-Za-z0-9]{5,16})", "https://pin.it/{}/"),
    ],
    "threads": [
        (r"([A-Za-z0-9_-]{5,20})", "https://www.threads.net/@_/post/{}/"),
    ],
}


def expand_social_id(site, token):
    for pattern, template in _ID_PATTERNS.get(site, []):
        m = re.fullmatch(pattern, token or "")
        if m:
            return template.format(*m.groups())
    return None


def parse_audio_format(args):
    if args and args[0].lower() in (
            set(AUDIO_FORMATS) | {"mp3", "aac"}):
        return normalize_audio_format(args[0]), " ".join(args[1:])
    return "mp3-192", " ".join(args)


_SECRET_RE = re.compile(
    r"(?i)\b(?:token|api[_-]?key|password|secret|authorization|cookie)"
    r"\s*[:=]\s*\S+")
_LONG_TOKEN_RE = re.compile(r"\b[A-Za-z0-9_\-]{32,}\b")
_PATH_RE = re.compile(
    r"(?:[A-Za-z]:\\|/(?:storage|data|home|tmp|usr|etc|root)/)\S*")


def safe_reason(exc, limit=220) -> str:
    """Short user-safe reason: no URLs, paths, tokens or internals."""
    text = clean_error(exc)
    if not text or "traceback" in text.lower():
        return ""
    text = re.sub(r"(?i)^error:\s*(\[[^\]]+\]\s*)?[\w-]{6,}:\s*",
                  "", text)
    text = re.sub(r"(?i)^error:\s*", "", text)
    text = re.sub(r"https?://\S+", "the link", text)
    text = _PATH_RE.sub("the file", text)
    text = _SECRET_RE.sub("credential", text)
    text = _LONG_TOKEN_RE.sub("…", text)
    text = re.sub(r"(?i)\bplease report this issue.*$", "", text)
    text = re.sub(r"\s+", " ", text).strip(" .")
    if any(w in text.lower() for w in (
            "keyerror", "attributeerror", "typeerror", "nameerror",
            "modulenotfound", "no module named", "errno",
            "ffmpeg version", "yt-dlp version")):
        return ""
    if len(text) > limit:
        text = text[:limit].rsplit(" ", 1)[0].rstrip() + "…"
    return text


def _reason_line(reason):
    return f"\nReason: {reason}" if reason else ""


def friendly_error(site: str, exc: Exception) -> str:
    label = SITE_LABELS.get(site, "This site") if site else "This site"
    msg = clean_error(exc).lower()
    reason = safe_reason(exc)
    if "ffmpeg is not installed" in msg or "ffmpeg not found" in msg \
            or "ffprobe" in msg and "not found" in msg:
        return (
            f"❌ {label} needs ffmpeg to merge video+audio, and ffmpeg isn't working on this phone.\n"
            f"Only single-file videos (or audio) can download without it.\n"
            "Try /song for the audio, or install a working ARM ffmpeg and restart the bot."
        )
    if "timed out" in msg or "timeout" in msg:
        return (
            f"❌ {label} timed out — the connection is too slow "
            "for this file right now.\n"
            "Try a lower quality, or again on WiFi."
        )
    if "unsupported url" in msg and site == "threads":
        return (
            "❌ Threads doesn't let bots read posts — there's no "
            "public download path and the bot does not use logins "
            "or cookies.\n"
            "If it's a video, the same clip is often on Instagram "
            "— send that link and I'll grab it."
        )
    if "no video could be found" in msg or "no video found" in msg:
        return (
            f"❌ No video or photo in that {label} post — "
            "it may be text only, or not public. Send a "
            "public post/reel link."
        )
    if "empty media response" in msg:
        return (
            f"❌ {label} sent an empty response — this post "
            "needs a login to view, and the bot does not use "
            "logins or cookies. Send a public reel/post link."
        )
    if "requested format is not available" in msg or "only images are available" in msg:
        hint = ("Try again in a bit, try /song for audio only, "
                "or try /yt 360.\n" if site == "youtube" else
                "Try again in a bit, or a lower quality.\n")
        return (
            f"❌ {label} couldn't give a video format for this "
            "link right now.\n" + hint.rstrip()
        )
    if "needs a login to view" in msg or "requires a login to view" in msg:
        return (f"❌ {label} needs a login to view this — the bot "
                "does not use logins or cookies. Send a public "
                "post, photo or reel link instead.")
    if "login.php" in msg or ("unsupported url" in msg and "facebook.com" in msg):
        story = "/stories/" in msg or "%2fstories%2f" in msg
        return (
            "❌ This Facebook " + ("story" if story else "link") +
            " needs a login to view.\n" +
            ("Stories are usually friends-only and disappear after 24 hours, "
             "so the bot can't open them without a Facebook login. "
             if story else
             "It may be private or removed. ") +
            "The bot does not use Facebook logins or cookies.\n"
            "Send a public post, photo or reel link instead."
        )
    if re.search(r"\bage\b", msg) and ("restrict" in msg or "confirm" in msg or "sign in" in msg):
        return (
            f"❌ {label} age-restricted this video — it needs a "
            "signed-in account to watch, and the bot does not use "
            "logins or cookies.\n"
        )
    if any(w in msg for w in ("in your country", "blocked it in your country",
                              "geo-restrict", "geographic",
                              "region", "copyright")):
        return (
            f"❌ {label} blocked this video in this region "
            "(copyright/geo restriction) — the bot can't fetch it "
            "from here.\n"
        )
    if any(w in msg for w in ("live stream", "is live", "premiere", "members-only",
                              "members only", "join this channel")):
        return (
            f"❌ {label} can't download this yet — it's live, a "
            "premiere, or members-only.\n"
        )
    if "over telegram" in msg or "bot limit" in msg or "over 50 mb" in msg:
        return ("❌ That file is over Telegram's 50 MB bot limit — "
                "try a lower quality, e.g. /yt 360.")
    if any(w in msg for w in ("private", "login", "log in", "sign in", "cookies", "cookie", "403", "401", "removed", "deleted")):
        return (
            f"❌ {label} blocked this link or it is private.\n"
            f"Make sure the link is public — this bot does not use cookies or logins.\n"
        )
    return (
        f"❌ Couldn't download it from {label}.\n"
        f"Check if the link is public, or try another link.\n"
    )


_UPLOAD_KW = dict(read_timeout=120, write_timeout=300,
                  connect_timeout=30, pool_timeout=30)


def _clean_name(title):
    t = title or ""
    t = re.sub(
        r"^\s*[\d.,]+\s*[KMB]?\s+"
        r"(reactions?|likes?|shares?|comments?|views?)\b"
        r"(\s*[·•|,-]\s*[\d.,]+\s*[KMB]?\s+"
        r"(reactions?|likes?|shares?|comments?|views?)\b)*"
        r"\s*[-–—:·|]\s*", "", t, flags=re.I)
    t = re.sub(r"\s*[|·-]\s*(facebook|instagram|tiktok)\s*$",
               "", t, flags=re.I)
    t = re.sub(r"#([\w]+)", lambda m: m.group(1).replace("_", " "), t)
    t = re.sub(r"[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F]", " ", t)
    parts = [p.strip() for p in t.split("|")]
    keep = [p for p in parts if p and not re.search(
        r"\b(prod\.?|official|lyrics?|status|whatsapp|full song|"
        r"music video|audio song|new song|latest)\b", p, re.I)]
    t = " - ".join(keep or parts[:1])
    t = re.sub(r"\b(OFFICIAL\s+)?(MUSIC\s+)?(VIDEO|AUDIO|SONG)\b",
               " ", t, flags=re.I)
    t = re.sub(r"\bprod\.?\s*(by|-)?\s*[\w ]*$", " ", t, flags=re.I)
    t = re.sub(r"\(\s*\)|\[\s*\]", " ", t)
    t = re.sub(r"[!]{2,}|[.]{3,}", " ", t)
    t = re.sub(r"\s+", " ", t).strip(" |-–—·")
    words, seen = [], set()
    for w in t.split():
        if w.lower() in seen and len(w) > 3:
            continue
        seen.add(w.lower())
        words.append(w)
    t = " ".join(words)
    if t and sum(c.isupper() for c in t if c.isalpha()) > \
            0.7 * max(1, sum(c.isalpha() for c in t)):
        t = " ".join(w if len(w) <= 3 and w.isupper()
                     else w.capitalize() for w in t.split())
    return t[:200] or "Downloaded file"


_TRACKING = {"fbclid", "igsh", "igshid", "mibextid", "si", "feature",
             "ref", "ref_src", "s", "t_"}


def _clean_link(url):
    try:
        p = urlparse(url.strip())
    except Exception:
        return url.strip()
    if p.scheme not in ("http", "https") or not p.netloc:
        return ""
    keep = [(k, v) for k, v in parse_qsl(p.query)
            if not k.startswith("utm_") and k not in _TRACKING]
    return urlunparse((p.scheme, p.netloc, p.path, "",
                       urlencode(keep), ""))


def _link_line(label, url):
    link = _clean_link(url or "")
    if not link:
        return ""
    return (f'<a href="{html.escape(link, quote=True)}">{label}</a>')


_URL_LIKE_RE = re.compile(
    r"^(?:https?://|www\.)\S+$|^[\w-]+(?:\.[\w-]+)+"
    r"(?:/\S*)?$", re.I)
_PRIVATE_SUFFIXES = (".localhost", ".local", ".internal", ".home",
                     ".lan", ".corp", ".intranet")


def validate_url(query):
    """(ok, cleaned, error). Search terms pass; URL-like input must be
    a public http(s) URL with no credentials or odd ports. DNS-level
    private-IP checks stay in common._assert_public_url."""
    q = (query or "").strip()
    if not q or len(q) > 2048 or any(ord(c) < 32 for c in q):
        return False, q, "That link is too long or invalid."
    if "://" in q and not q.lower().startswith(("http://", "https://")):
        return False, q, "Send a public post/video link."
    if not _URL_LIKE_RE.match(q) or " " in q:
        return True, q, ""  # plain search term
    url = q if "://" in q else "https://" + q
    try:
        parsed = urlparse(url)
        port = parsed.port
    except ValueError:
        return False, q, "That link doesn't look valid."
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in ("http", "https") or not host \
            or "." not in host or parsed.username or parsed.password \
            or port not in (None, 80, 443) \
            or host == "localhost" or host.endswith(_PRIVATE_SUFFIXES):
        return False, q, "Send a public post/video link."
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
        if re.fullmatch(r"\d+", host) or host.startswith("0x"):
            return False, q, "Send a public post/video link."
        try:
            host.encode("idna")
        except (UnicodeError, ValueError):
            return False, q, "That link doesn't look valid."
    if ip is not None and not ip.is_global:
        return False, q, "Send a public post/video link."
    return True, _clean_link(url) or url, ""


MAX_PER_USER = 2
MAX_GLOBAL_JOBS = 6
_active = {}          # user_id -> set of job keys
_active_total = 0


def acquire_job(user_id, key):
    """Non-blocking per-user + global cap, with in-flight dedupe."""
    global _active_total
    mine = _active.setdefault(user_id, set())
    if key in mine:
        return "duplicate"
    if len(mine) >= MAX_PER_USER:
        return "user_limit"
    if _active_total >= MAX_GLOBAL_JOBS:
        return "busy"
    mine.add(key)
    _active_total += 1
    return ""


def release_job(user_id, key):
    global _active_total
    mine = _active.get(user_id)
    if mine and key in mine:
        mine.discard(key)
        _active_total = max(0, _active_total - 1)
        if not mine:
            _active.pop(user_id, None)


def _job_limit_text(why):
    if why == "duplicate":
        return ("⏳ That one's already downloading for you — "
                "it'll land here when it's ready.")
    if why == "user_limit":
        return (f"⏳ {MAX_PER_USER} downloads already running for "
                "you — wait for one to finish, then send it again.")
    return "⏳ I'm handling a few downloads right now — try again in a minute."


_TRANSIENT = ("timed out", "timeout", "connection reset",
              "connection aborted", "temporarily", "429",
              "too many requests", "http error 5", "502", "503",
              "504", "fragment", "network is unreachable",
              "eof occurred", "remote end closed", "broken pipe",
              "name or service not known", "temporary failure")


def _is_transient(exc):
    if isinstance(exc, (TimeoutError, ConnectionError)):
        return True
    msg = clean_error(exc).lower()
    return any(w in msg for w in _TRANSIENT)


def _is_size_error(exc):
    msg = clean_error(exc).lower()
    return any(w in msg for w in ("over telegram", "bot limit",
                                  "over 50 mb", "too big to send"))


async def _backoff(attempt):
    await asyncio.sleep(min(12, 2 * (2 ** attempt))
                        + random.uniform(0, 1))


class _Oversize(Exception):
    def __init__(self, size_mb):
        super().__init__(f"{size_mb:.1f} MB over Telegram limit")
        self.size_mb = size_mb


def _fmt_size(size_mb):
    if size_mb < 1:
        return f"{max(1, round(size_mb * 1024))} KB"
    return f"{size_mb:.1f} MB"


def _int_or_none(value):
    try:
        return int(float(value)) or None
    except (TypeError, ValueError):
        return None


def _norm_line(text):
    return re.sub(r"[^\w#]+", " ", (text or "").lower()).strip()


def _dedupe_body(body, name, author, link):
    """Drop caption lines that repeat the title/author/link or each
    other (social captions routinely echo all three)."""
    drop = {_norm_line(x) for x in (name, author) if x}
    clean_link = _clean_link(link or "")
    seen, out = set(), []
    for raw in (body or "")[:8000].splitlines():
        line = raw.strip()
        if not line:
            if out and out[-1]:
                out.append("")
            continue
        norm = _norm_line(line)
        if norm in drop or norm in seen:
            continue
        if re.fullmatch(r"https?://\S+", line):
            if _clean_link(line) == clean_link or clean_link:
                continue
        if name and norm.startswith(_norm_line(name)) \
                and len(norm) <= len(_norm_line(name)) + 30:
            continue
        seen.add(norm)
        out.append(line)
    while out and not out[-1]:
        out.pop()
    return "\n".join(out).strip()


def _caption(title, meta, size_mb, audio):
    meta = meta or {}
    name = _clean_name(meta.get("track") or title)
    author = (meta.get("artist") or "").strip()
    link = (meta.get("webpage_url") or "").strip()
    photo = bool(meta.get("photo_post"))
    body = (meta.get("caption_text") or "").strip() if photo else ""
    if body:
        body = _dedupe_body(body, name, author, link)
    if photo:
        name = _clean_name(meta.get("photo_name") or name)[:120]
    icon = "🎧" if audio else "🖼️" if photo else "🎬"
    header = []
    if not photo:
        header.append(f"{icon} <b>Name:</b> {html.escape(name)}")
    if author and _norm_line(author) not in _norm_line(name):
        header.append(f"<b>Author:</b> {html.escape(author[:120])}")
    if link.startswith("http"):
        label = ("Song Link" if audio
                 else "Post Link" if photo
                 else "Photo Link" if meta.get("poster_only")
                 else "Video Link")
        header.append(_link_line(label, link))
    footer = []
    size = _fmt_size(size_mb)
    if audio:
        fmt_label = meta.get("audio_format") or "Audio"
        footer.append(f"🎧 {html.escape(fmt_label)} · {size}")
        if meta.get("audio_stepped_down"):
            footer.append("⚠️ " + html.escape(meta["audio_stepped_down"]))
    elif photo:
        count = len(meta.get("photos") or [1])
        footer.append(f"🖼️ Photo{'s' if count > 1 else ''}"
                      + (f" · {count}" if count > 1 else "")
                      + f" · {size}")
    elif meta.get("poster_only"):
        footer.append(f"🖼️ Photo · {size}")
        footer.append("ℹ️ No downloadable video at this link — "
                      "sent the photo/poster instead.")
    else:
        height = _int_or_none(meta.get("quality_height")
                              or meta.get("height"))
        if height:
            footer.append(f"🎬 {int(height)}p · {size}")
            requested = _int_or_none(meta.get("requested_height"))
            original = _int_or_none(meta.get("original_height"))
            if meta.get("step_reason") == "audio":
                footer.append(
                    "ℹ️ Sent this quality with sound — the "
                    "higher quality had no audio track.")
            elif not requested and original \
                    and meta.get("step_reason") == "size" \
                    and int(height) < int(original):
                footer.append(
                    f"⚠️ Original {int(original)}p was over "
                    "Telegram's 50 MB bot limit — sent the best "
                    "quality that fits.")
            elif requested and int(height) < int(requested):
                if meta.get("step_reason") == "size":
                    footer.append(
                        f"⚠️ {int(requested)}p was over Telegram's "
                        "50 MB bot limit — sent the best quality "
                        "that fits.")
                else:
                    footer.append(
                        f"ℹ️ {int(requested)}p isn't available for "
                        f"this video — {int(height)}p is its best.")
            elif requested and int(height) > int(requested):
                footer.append(
                    f"ℹ️ Only {int(height)}p is available for "
                    "this video.")
        else:
            footer.append(f"🎬 Video · {size}")
        if meta.get("no_audio"):
            footer.append("🔇 No audio in source")
    if not body:
        return "\n".join(header + footer), ""
    quote = (f"<blockquote expandable>{html.escape(body)}"
             "</blockquote>")
    main = "\n".join(header + [quote] + footer)
    plain = re.sub(r"<[^>]+>", "", main)
    if len(plain) <= 1024:
        return main, ""
    return "\n".join(header + footer), body


async def _send_file(update, filepath, title, audio_only, progress, audio_fallback=False, meta=None):
    meta = meta or {}
    photos = [x for x in (meta.get("photos") or [])
              if isinstance(x, str) and os.path.isfile(x)]
    if meta.get("photo_post") and photos:
        size_mb = sum(os.path.getsize(x) for x in photos) / (1024 * 1024)
    else:
        size_mb = os.path.getsize(filepath) / (1024 * 1024)
    # Each file must fit; a carousel total may exceed 50 MB.
    biggest = max([os.path.getsize(filepath)]
                  + [os.path.getsize(x) for x in photos]) / (1024 * 1024)
    if biggest > MAX_SIZE_MB:
        raise _Oversize(biggest)
    if not os.path.getsize(filepath):
        raise ValueError("The downloaded file was empty.")
    progress.stage("📤 Uploading…")
    caption, overflow = _caption(title, meta, size_mb,
                                  audio_only or audio_fallback)
    if filepath.lower().endswith((".mkv", ".avi", ".wmv", ".flv")) \
            and len(re.sub(r"<[^>]+>", "", caption)) <= 940:
        caption += ("\nℹ️ Sent as a file — this container "
                    "doesn't stream in Telegram.")
    if audio_fallback and \
            len(re.sub(r"<[^>]+>", "", caption)) <= 940:
        caption = ("🎧 <b>Audio only</b> — the video wouldn't "
                   "download, so here is the audio instead.\n\n"
                   + caption)

    batches_sent = [0]

    async def _send():
        if meta.get("photo_post") and len(photos) > 1:
            sent = None
            for start in range(0, len(photos), 10):
                batch = photos[start:start + 10]
                handles = []
                try:
                    media = []
                    for i, path in enumerate(batch):
                        handle = open(path, "rb")
                        handles.append(handle)
                        big = os.path.getsize(path) > 10 * 1024 * 1024
                        cls = (InputMediaDocument if big
                               else InputMediaPhoto)
                        kw = {"caption": caption,
                              "parse_mode": "HTML"} \
                            if start == 0 and i == 0 else {}
                        media.append(cls(media=handle, **kw))
                    sent = await update.message.reply_media_group(
                        media=media, **_UPLOAD_KW)
                    batches_sent[0] += 1
                finally:
                    for handle in handles:
                        handle.close()
            return sent
        # Await inside `with`: PTB reads the file when the coroutine runs.
        with open(filepath, "rb") as f:
            low = filepath.lower()
            if audio_only or audio_fallback:
                if low.endswith((".mp3", ".m4a", ".ogg")):
                    return await update.message.reply_audio(
                        audio=f,
                        title=(_clean_name(meta.get("track") or title)[:64]
                               or None),
                        performer=(str(meta.get("artist") or "")[:64]
                                   or None),
                        duration=_int_or_none(meta.get("duration")),
                        caption=caption, parse_mode="HTML", **_UPLOAD_KW)
                return await update.message.reply_document(
                    document=f, caption=caption, parse_mode="HTML",
                    **_UPLOAD_KW)
            if low.endswith((".mp4", ".mov", ".m4v")):
                return await update.message.reply_video(
                    video=f, caption=caption, parse_mode="HTML",
                    width=_int_or_none(meta.get("width")),
                    height=_int_or_none(meta.get("height")),
                    duration=_int_or_none(meta.get("duration")),
                    supports_streaming=True, **_UPLOAD_KW)
            if low.endswith((".gif", ".webm")):
                return await update.message.reply_animation(
                    animation=f, caption=caption,
                    parse_mode="HTML", **_UPLOAD_KW)
            if low.endswith((".jpg", ".jpeg", ".png", ".webp")):
                if size_mb > 10:
                    return await update.message.reply_document(
                        document=f, caption=caption,
                        parse_mode="HTML", **_UPLOAD_KW)
                return await update.message.reply_photo(
                    photo=f, caption=caption, parse_mode="HTML",
                    **_UPLOAD_KW)
            return await update.message.reply_document(
                document=f, caption=caption, parse_mode="HTML",
                **_UPLOAD_KW)

    for attempt in range(3):
        try:
            await _send()
            break
        except (TimedOut, NetworkError):
            # Never re-send a partly delivered album (duplicates).
            if attempt == 2 or batches_sent[0]:
                raise
            logger.warning("Upload attempt %s failed, retrying: %s",
                           attempt + 1, title)
            progress.stage("📤 Uploading…")
            await _backoff(attempt)
    try:
        await _send_extras(update, meta, overflow, title)
    except Exception:
        logger.exception("Send extras failed for %s", title)
    await progress.finish()
    return True


async def _send_extras(update, meta, overflow, title):
    if overflow:
        text = overflow
        while text:
            chunk, text = text[:3000], text[3000:]
            while len(html.escape(chunk)) > 3400 and len(chunk) > 100:
                half = len(chunk) // 2
                chunk, text = chunk[:half], chunk[half:] + text
            if text:
                cut = max(chunk.rfind("\n"), chunk.rfind(" "))
                if cut > 1500:
                    chunk, text = chunk[:cut], chunk[cut:].strip() + text
            await update.message.reply_text(
                "<blockquote expandable>"
                f"{html.escape(chunk.strip())}</blockquote>",
                parse_mode="HTML")
    if meta.get("photo_audio") and os.path.exists(meta["photo_audio"]):
        with open(meta["photo_audio"], "rb") as f:
            await update.message.reply_audio(
                audio=f, title=_clean_name(
                    meta.get("photo_name") or title)[:64] or None,
                caption="🎧 Slideshow audio", **_UPLOAD_KW)


_JOBS = PersistedDict("download_jobs.json")


def _ladder(max_height, audio_only):
    if audio_only:
        return [None]
    rungs = [2160, 1440, 1080, 720, 480, 360, 240]
    if not max_height:
        return [None, 1080, 720, 480, 360]
    return [h for h in rungs if h <= int(max_height)][:4] or [240]


async def _run_download(update, query, audio_only, max_height,
                        audio_format="mp3-192"):
    ok, query, err = validate_url(query)
    if not ok:
        await update.message.reply_text(f"❌ {err}")
        return
    site = detect_site(query)
    audio_format = normalize_audio_format(audio_format)
    user_id = (update.effective_user.id if update.effective_user
               else update.effective_chat.id)
    job_key = f"{audio_only}:{max_height}:{audio_format}:{query.lower()}"
    why = acquire_job(user_id, job_key)
    if why:
        await update.message.reply_text(_job_limit_text(why))
        return
    label = (f"🎧 {AUDIO_FORMATS[audio_format][2]}" if audio_only
             else f"🎬 {int(max_height)}p" if max_height
             else "🎬 Original quality")
    kind = ("Song" if audio_only
            else "Post" if site in SOCIAL_SITES else "Video")
    link = _link_line(f"{kind} Link", query)
    info = label + ("\n" + link if link
                    else f"\n🔎 {html.escape(query[:80])}")
    progress = await Progress.send(
        update.message, "📥 <b>Downloading…</b>", info)
    job_id = secrets.token_hex(4)
    while job_id in _JOBS:
        job_id = secrets.token_hex(4)
    _JOBS[job_id] = {
        "chat_id": update.effective_chat.id,
        "query": (_clean_link(query) or query)[:500],
        "audio_only": bool(audio_only), "at": time.time()}

    def _progress(done, total):
        progress.set(done, total)
        progress.stage("🔀 Merging / converting…"
                       if total and done >= total else "")

    rungs = _ladder(max_height, audio_only)
    last_exc = None
    try:
        for rung_i, rung in enumerate(rungs):
            for attempt in range(3):
                meta = {}
                tmpdir = tempfile.mkdtemp(prefix="marsdl-")
                try:
                    filepath, title, audio_fallback = \
                        await asyncio.to_thread(
                            download_media, query, audio_only,
                            tmpdir, rung, audio_format, meta,
                            _progress)
                    if rung_i and not audio_only:
                        meta["requested_height"] = (
                            int(max_height) if max_height
                            else meta.get("original_height"))
                        meta["step_reason"] = "size"
                    await _send_file(
                        update, filepath, title, audio_only,
                        progress, audio_fallback=audio_fallback,
                        meta=meta)
                    return
                except _Oversize as e:
                    last_exc = e
                    break  # step down the ladder
                except (TimedOut, NetworkError) as e:
                    # Upload-side timeout after download: retrying
                    # would re-download everything; report instead.
                    last_exc = e
                    await progress.fail(
                        "❌ The file downloaded, but uploading it "
                        "to Telegram timed out.\nYour connection "
                        "is very slow right now. Try again on "
                        "WiFi, or /yt 360 for a smaller file.")
                    return
                except Exception as e:
                    last_exc = e
                    if _is_size_error(e) and rung_i + 1 < len(rungs):
                        break
                    if _is_transient(e) and attempt < 2:
                        logger.warning(
                            "Transient download error, retry %s: %s",
                            attempt + 1, safe_reason(e))
                        await _backoff(attempt)
                        continue
                    raise
                finally:
                    shutil.rmtree(tmpdir, ignore_errors=True)
            if not (_is_size_error(last_exc)
                    or isinstance(last_exc, _Oversize)):
                break
        if isinstance(last_exc, _Oversize):
            await progress.fail(
                f"❌ Even the smallest quality is "
                f"{last_exc.size_mb:.1f} MB — Telegram bots can't "
                "send files over 50 MB. Try /song for the audio.")
        elif last_exc is not None:
            logger.exception("Download failed for %s", site or "link")
            await progress.fail(
                html.escape(friendly_error(site, last_exc)))
    except Exception as e:
        logger.exception("Download failed for %s", site or "link")
        await progress.fail(html.escape(friendly_error(site, e)))
    finally:
        _JOBS.pop(job_id, None)
        release_job(user_id, job_key)


async def _download_cmd(update, context, audio_only=False,
                        max_height=720, usage="", site=None):
    if not context.args:
        await update.message.reply_text(
            "📥 <b>Downloader</b>\n\n"
            + (usage or "Please send a link or a search term."),
            parse_mode="HTML")
        return
    q, query = parse_quality(context.args, default=max_height)
    if query != " ".join(context.args):
        max_height = q
    audio_format = "mp3-192"
    if audio_only:
        audio_format, query = parse_audio_format(query.split())
    elif site in SOCIAL_SITES:
        words = query.split()
        if words and words[0].lower() in (
                set(AUDIO_FORMATS) | {"mp3", "aac", "audio"}):
            await update.message.reply_text(
                "🎬 Social downloads are video (Original "
                "quality by default). For audio use "
                "<code>/audio &lt;link&gt;</code> 🙂",
                parse_mode="HTML")
            return
        if len(words) == 1 and "://" not in words[0]:
            expanded = expand_social_id(site, words[0])
            if expanded:
                query = expanded
            elif detect_site(words[0]) == site:
                query = "https://" + words[0]
            else:
                await update.message.reply_text(
                    usage or "Please send a link.",
                    parse_mode="HTML")
                return
    if not query:
        await update.message.reply_text(
            usage or "Please send a link after the quality.",
            parse_mode="HTML")
        return
    await _run_download(update, query, audio_only, max_height,
                        audio_format)

def _yt_video_id(url):
    m = re.search(r"(?:youtu\.be/|youtube\.com/(?:watch\?v=|shorts/|"
                  r"live/|embed/))([\w-]{6,})", url or "")
    return m.group(1) if m else None


def _fetch_thumb(url):
    vid = _yt_video_id(url)
    if vid:
        for name, label in (("maxresdefault", "1280×720"),
                            ("sddefault", "640×480"),
                            ("hqdefault", "480×360"),
                            ("mqdefault", "320×180")):
            try:
                data = _download_bytes(
                    f"https://i.ytimg.com/vi/{vid}/{name}.jpg",
                    max_mb=10)
                if len(data) > 10 * 1024:
                    return data, label
            except Exception:
                continue
    info = get_info(url)
    thumbs = [t for t in (info.get("thumbnails") or [])
              if isinstance(t, dict) and t.get("url")]
    thumbs.sort(key=lambda t: t.get("width") or 0, reverse=True)
    candidates = [t["url"] for t in thumbs]
    if info.get("thumbnail"):
        candidates.append(info["thumbnail"])
    seen = set()
    for cand in candidates:
        ok, cand, _e = validate_url(cand)
        if not ok or cand in seen:
            continue
        seen.add(cand)
        try:
            data = _download_bytes(cand, max_mb=10)
            if len(data) > 1024:
                return data, ""
        except Exception:
            continue
    raise ValueError("Thumbnail not found for that link.")


def _image_dims(data):
    try:
        import io as _io
        from PIL import Image
        with Image.open(_io.BytesIO(data)) as img:
            return f"{img.width}×{img.height}"
    except Exception:
        return ""


async def thumb_cmd(update, context):
    if not context.args:
        await update.message.reply_text(
            "🖼️ <b>Thumbnail</b>\n\nUsage: <code>/thumb &lt;link&gt;</code>",
            parse_mode="HTML")
        return
    ok, url, err = validate_url(context.args[0])
    if not ok:
        await update.message.reply_text(f"❌ {err}")
        return
    user_id = (update.effective_user.id if update.effective_user
               else update.effective_chat.id)
    job_key = f"thumb:{url.lower()}"
    why = acquire_job(user_id, job_key)
    if why:
        await update.message.reply_text(_job_limit_text(why))
        return
    kind = "Post" if detect_site(url) in SOCIAL_SITES else "Video"
    progress = await Progress.send(
        update.message, "🖼️ <b>Fetching thumbnail…</b>",
        _link_line(f"{kind} Link", url))
    try:
        thumb_res = info_res = None
        for attempt in range(3):
            thumb_res, info_res = await asyncio.gather(
                asyncio.to_thread(_fetch_thumb, url),
                asyncio.to_thread(get_info, url),
                return_exceptions=True)
            if not isinstance(thumb_res, Exception) \
                    or not _is_transient(thumb_res) or attempt == 2:
                break
            await _backoff(attempt)
        if isinstance(thumb_res, Exception):
            raise thumb_res
        data, label = thumb_res
        info = info_res if isinstance(info_res, dict) else {}
        title = _clean_name(info.get("title") or "Thumbnail")
        author = str(info.get("uploader") or info.get("channel")
                     or "").strip()
        if _norm_line(author) in _norm_line(title):
            author = ""
        link = info.get("webpage_url") or url
        dims = await asyncio.to_thread(_image_dims, data)
        if dims:
            label = dims
        lines = [f"🖼️ <b>Name:</b> {html.escape(title)}"]
        if author:
            lines.append(f"<b>Author:</b> {html.escape(author[:120])}")
        link_line = _link_line("Video Link", link)
        if link_line:
            lines.append(link_line)
        lines.append("🖼️ Thumbnail" + (f" · {label}" if label else "")
                     + f" · {_fmt_size(len(data) / 1048576)}")
        import io
        progress.stage("📤 Uploading…")
        for attempt in range(3):
            try:
                if len(data) > 10 * 1024 * 1024:
                    await update.message.reply_document(
                        document=io.BytesIO(data),
                        filename="thumbnail.jpg",
                        caption="\n".join(lines), parse_mode="HTML",
                        **_UPLOAD_KW)
                else:
                    await update.message.reply_photo(
                        photo=io.BytesIO(data),
                        caption="\n".join(lines), parse_mode="HTML",
                        **_UPLOAD_KW)
                break
            except (TimedOut, NetworkError):
                if attempt == 2:
                    raise
                await _backoff(attempt)
        await progress.finish()
    except Exception as e:
        logger.warning("Thumbnail failed: %s", safe_reason(e))
        await progress.fail(html.escape(
            "❌ Couldn't get that thumbnail — check the link is "
            "public, or try another link."
            + _reason_line(safe_reason(e))))
    finally:
        release_job(user_id, job_key)


def _site_cmd(site, usage):
    async def cmd(update, context):
        await _download_cmd(update, context, False,
                            SITE_PRESETS[site], usage, site=site)
    return cmd


fb_cmd = _site_cmd("facebook", "Usage: <code>/fb &lt;Facebook link&gt;</code>")
ig_cmd = _site_cmd("instagram", "Usage: <code>/ig &lt;Instagram link&gt;</code>")
li_cmd = _site_cmd("linkedin", "Usage: <code>/li &lt;LinkedIn post link&gt;</code>")
pn_cmd = _site_cmd("pinterest", "Usage: <code>/pn &lt;Pinterest link&gt;</code>")
tdl_cmd = _site_cmd("threads", "Usage: <code>/tdl &lt;Threads link&gt;</code>")
tik_cmd = _site_cmd("tiktok", "Usage: <code>/tik &lt;TikTok link&gt;</code>")
x_cmd = _site_cmd("x", "Usage: <code>/x &lt;Twitter/X link&gt;</code>")


async def yt_cmd(update, context):
    if not context.args:
        await update.message.reply_text(
            "📥 <b>YouTube Downloader</b>\n\n"
            "Usage: <code>/yt [360|480|720|1080|2160] &lt;link or "
            "search term&gt;</code>\n"
            "Example: <code>/yt 1080 &lt;link&gt;</code> · "
            "<code>/song &lt;link&gt;</code> for audio\n"
            "Over 50 MB? I send the best quality that fits and "
            "say so in the caption.",
            parse_mode="HTML")
        return
    max_height, query = parse_quality(context.args)
    if not query:
        await update.message.reply_text(
            "📥 <b>YouTube Downloader</b>\n\nAdd a link or search "
            "term after the quality.\n"
            "Example: <code>/yt 360 lofi beats</code>",
            parse_mode="HTML")
        return
    await _run_download(update, query, False, max_height)


async def song_cmd(update, context):
    await _download_cmd(update, context, True, 720, "Usage: <code>/song [mp3-128|mp3-192|mp3-320|opus|m4a|flac|wav] &lt;song name or YouTube link&gt;</code>\nExample: <code>/song flac lofi beats</code> · <code>/song mp3-320 &lt;link&gt;</code>")


async def dl_cmd(update, context):
    if not context.args:
        await update.message.reply_text(
            "📥 <b>Downloader</b>\n\nUsage: <code>/dl &lt;link&gt;</code>\n"
            "Send any public video/post link — I auto-detect the site.",
            parse_mode="HTML")
        return
    max_height, query = parse_quality(context.args, default=None)
    if not query:
        await update.message.reply_text(
            "📥 <b>Downloader</b>\n\nAdd a link after the quality.",
            parse_mode="HTML")
        return
    if query == " ".join(context.args):
        max_height = SITE_PRESETS.get(detect_site(query), 720)
    await _run_download(update, query, False, max_height)

async def fbp_cmd(update, context):
    if not context.args:
        await update.message.reply_text(
            "👤 <b>Facebook Profile Picture</b>\n\n"
            "Usage: <code>/fbp &lt;Facebook profile link&gt;</code>",
            parse_mode="HTML")
        return
    ok, raw, err = validate_url(context.args[0])
    if not ok or detect_site(raw) != "facebook":
        await update.message.reply_text(
            "👤 <b>Facebook Profile Picture</b>\n\n"
            "Send a Facebook profile link, e.g. "
            "<code>/fbp &lt;profile link&gt;</code>",
            parse_mode="HTML")
        return
    user_id = (update.effective_user.id if update.effective_user
               else update.effective_chat.id)
    job_key = f"fbp:{raw.lower()}"
    why = acquire_job(user_id, job_key)
    if why:
        await update.message.reply_text(_job_limit_text(why))
        return
    progress = await Progress.send(
        update.message, "👤 <b>Fetching profile picture…</b>",
        _link_line("Profile Link", raw))
    caption = "👤 <b>Profile picture</b>"
    link_line = _link_line("Profile Link", raw)
    if link_line:
        caption += "\n\n" + link_line
    try:
        url = raw
        for attempt in range(3):
            try:
                url = await asyncio.to_thread(resolve_url, raw)
                break
            except Exception as e:
                if not _is_transient(e) or attempt == 2:
                    url = raw
                    break
                await _backoff(attempt)
        if detect_site(url) != "facebook":
            url = raw
        img_url = None
        try:
            info = await asyncio.to_thread(get_info, url)
            thumb = info.get("thumbnail") if isinstance(info, dict) else None
            if thumb and validate_url(thumb)[0]:
                img_url = thumb
        except Exception:
            pass
        if not img_url:
            def _og_image():
                # _get_public re-validates every redirect hop (SSRF).
                chunks, total = [], 0
                with _get_public(url, timeout=20) as r:
                    for chunk in r.iter_content(chunk_size=65536):
                        total += len(chunk)
                        if total > 2 * 1024 * 1024:
                            break
                        chunks.append(chunk)
                text = b"".join(chunks).decode("utf-8", "replace")
                m = (re.search(
                        r'property="og:image"[^>]*content="([^"]+)"', text)
                     or re.search(
                        r'content="([^"]+)"[^>]*property="og:image"', text))
                return m.group(1).replace("&amp;", "&") if m else None

            img_url = await asyncio.to_thread(_og_image)
        if not img_url or not validate_url(img_url)[0]:
            await progress.fail(
                "❌ Couldn't get the profile picture. The profile "
                "may be private, or Facebook blocked the request.")
            return
        # Fetch bytes ourselves (public-URL guard) instead of handing
        # an unvalidated URL to Telegram.
        data = None
        for attempt in range(3):
            try:
                data = await asyncio.to_thread(
                    _download_bytes, img_url, 10)
                break
            except Exception as e:
                if not _is_transient(e) or attempt == 2:
                    raise
                await _backoff(attempt)
        if not data or not data[:3] in (b"\xff\xd8\xff", b"\x89PN") \
                and not data.startswith((b"RIFF", b"GIF8")):
            await progress.fail(
                "❌ Couldn't get the profile picture — Facebook "
                "didn't return an image for that profile.")
            return
        import io
        progress.stage("📤 Uploading…")
        for attempt in range(3):
            try:
                if len(data) > 10 * 1024 * 1024:
                    await update.message.reply_document(
                        document=io.BytesIO(data),
                        filename="profile.jpg", caption=caption,
                        parse_mode="HTML", **_UPLOAD_KW)
                else:
                    await update.message.reply_photo(
                        photo=io.BytesIO(data), caption=caption,
                        parse_mode="HTML", **_UPLOAD_KW)
                break
            except (TimedOut, NetworkError):
                if attempt == 2:
                    raise
                await _backoff(attempt)
        await progress.finish()
    except Exception as e:
        logger.warning("FBP failed: %s", safe_reason(e))
        await progress.fail(
            "❌ Couldn't get the profile picture. The profile may "
            "be private, or Facebook blocked the request.")
    finally:
        release_job(user_id, job_key)


async def handle_link(update, context, audio_only=False):
    msg = update.message
    if msg is None:
        return
    text = msg.text or ""
    m = URL_RE.search(text)
    if not m and msg.reply_to_message:
        rep = msg.reply_to_message
        m = URL_RE.search(rep.text or rep.caption or "")
    if not m:
        if audio_only:
            await msg.reply_text(
                "🎧 <b>Audio Downloader</b>\n\n"
                "Usage: <code>/audio &lt;link&gt;</code> — send them "
                "together in one message, or reply to a link "
                "message with /audio.",
                parse_mode="HTML")
            return
        return
    url = m.group(0).rstrip(").,]}>\"\'")
    ok, url, err = validate_url(url)
    if not ok:
        if audio_only:
            await msg.reply_text(f"❌ {err}")
        return  # auto-link: never spam groups over a bad link
    await _run_download(update, url, audio_only,
                        SITE_PRESETS.get(detect_site(url), 720))


_BARE_LINK_RE = re.compile(
    r"(?<![\w@.-])(?:www\.|m\.|web\.)?"
    r"(?:facebook\.com|fb\.watch|fb\.com|instagram\.com|instagr\.am|"
    r"tiktok\.com|youtube\.com|youtu\.be|twitter\.com|x\.com|"
    r"threads\.(?:net|com)|linkedin\.com|pin\.it|"
    r"pinterest\.[a-z.]+)/[^\s]*", re.I)


def supported_link(text):
    """First plain link from a downloader site, else None.

    Covers full URLs (incl. facebook.com/share/r|v|p/...) and bare
    known-domain links pasted without https://.
    """
    text = text or ""
    hits = [(m.start(), m.group(0)) for m in URL_RE.finditer(text)]
    hits += [(m.start(), "https://" + m.group(0))
             for m in _BARE_LINK_RE.finditer(text)
             if not text[max(0, m.start() - 8):m.start()]
             .lower().endswith(("http://", "https://"))]
    for _pos, raw in sorted(hits):
        url = raw.rstrip(").,]}>\"'")
        if detect_site(url) in SITE_PRESETS:
            return url
    return None


async def handle_message(update, context):
    # Plain link: auto-download only downloader sites; every
    # other site falls through to AI direct chat (group 1).
    msg = update.message
    url = supported_link(msg.text or "") if msg else None
    if not url:
        return
    ok, url, err = validate_url(url)
    if ok:
        await _run_download(update, url, False,
                            SITE_PRESETS.get(detect_site(url), 720))
    elif msg.chat and msg.chat.type == "private":
        await msg.reply_text(f"❌ {err}")


async def audio_cmd(update, context):
    if context.args:
        fmt, query = parse_audio_format(context.args)
        if query:
            await _run_download(update, query, True, 720, fmt)
            return
    await handle_link(update, context, audio_only=True)


def register(app):
    prev_post_init = getattr(app, "post_init", None)

    async def _post_init(application):
        if prev_post_init is not None:
            await prev_post_init(application)
        jobs = list(_JOBS.values())
        _JOBS.clear()
        by_chat = {}
        for job in jobs:
            if isinstance(job, dict) and job.get("chat_id"):
                by_chat.setdefault(job["chat_id"], []).append(job)
        for chat_id, chat_jobs in by_chat.items():
            lines = ["📥 <b>Download interrupted</b> — I restarted "
                     "mid-download, sorry! Send it again and "
                     "I'll finish it:", ""]
            seen_q = set()
            for job in chat_jobs:
                q = str(job.get("query") or "").strip()
                if not q or q.lower() in seen_q or len(seen_q) >= 5:
                    continue
                seen_q.add(q.lower())
                lines.append(f"<code>{html.escape(q[:300])}</code>")
            try:
                await application.bot.send_message(
                    chat_id, "\n".join(lines), parse_mode="HTML")
            except Exception:
                pass

    app.post_init = _post_init
    app.add_handler(CommandHandler("thumb", thumb_cmd))
    app.add_handler(CommandHandler("audio", audio_cmd))
    app.add_handler(CommandHandler("fb", fb_cmd))
    app.add_handler(CommandHandler("fbp", fbp_cmd))
    app.add_handler(CommandHandler("ig", ig_cmd))
    app.add_handler(CommandHandler("li", li_cmd))
    app.add_handler(CommandHandler("pn", pn_cmd))
    app.add_handler(CommandHandler("song", song_cmd))
    app.add_handler(CommandHandler("tdl", tdl_cmd))
    app.add_handler(CommandHandler("tik", tik_cmd))
    app.add_handler(CommandHandler("x", x_cmd))
    app.add_handler(CommandHandler("dl", dl_cmd))
    app.add_handler(CommandHandler("yt", yt_cmd))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_message))
