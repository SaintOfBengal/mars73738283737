import asyncio
import html
import io
import re
from urllib.parse import quote, urlparse

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress, render_card

API = "https://api.dictionaryapi.dev/api/v2/entries/en/{}"
MAX_DEFINITIONS = 2
MAX_MEANINGS = 2

VOWELS = "aeiouy"


def _syllables(word: str):
    w = word.lower()
    groups = []
    i = 0
    while i < len(w):
        if w[i] in VOWELS:
            j = i
            while j < len(w) and w[j] in VOWELS:
                j += 1
            groups.append((i, j))
            i = j
        else:
            i += 1
    if not groups:
        return [word]
    # Silent final "e" is not its own syllable.
    if (len(groups) > 1 and groups[-1][1] == len(w)
            and w[groups[-1][0]:groups[-1][1]] == "e"):
        groups = groups[:-1]
    # Hiatus: "ia"/"io" split, except in -tion/-sion.
    expanded = []
    for (a, b) in groups:
        text = w[a:b]
        if "ia" in text:
            k = a + text.index("ia") + 1
            expanded.append((a, k))
            expanded.append((k, b))
        elif "io" in text and (a == 0 or w[a - 1] not in "ts"):
            k = a + text.index("io") + 1
            expanded.append((a, k))
            expanded.append((k, b))
        else:
            expanded.append((a, b))
    groups = expanded
    bounds = []
    for k in range(len(groups) - 1):
        a_end = groups[k][1]
        b_start = groups[k + 1][0]
        gap = b_start - a_end
        if gap <= 1:
            bounds.append(a_end)
        else:
            bounds.append(a_end + gap - 1)
    parts, prev = [], 0
    for b in bounds:
        parts.append(w[prev:b])
        prev = b
    parts.append(w[prev:])
    parts = [p for p in parts if p]
    # Syllabic -le: table -> ta-ble.
    last = parts[-1]
    if len(last) > 3 and last.endswith("le") and last[-3] in "bcdfgkptvz":
        parts = parts[:-1] + [last[:-3], last[-3:]]
    return parts


def _first_word(text: str):
    m = re.search(r"[A-Za-z][A-Za-z'\-]*", text or "")
    return m.group(0) if m else ""


def _fetch_audio(word: str, audio_url):
    # API audio links are often dead; fall back to Google TTS.
    import requests
    ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/120.0.0.0 Safari/537.36"}
    def _grab(url, **kw):
        # Stream with a cap: a clip is ~10 KB, over 5 MB is not a clip.
        with requests.get(url, timeout=20, stream=True, **kw) as r:
            if r.status_code != 200:
                return None
            data = b""
            for chunk in r.iter_content(chunk_size=65536):
                data += chunk
                if len(data) > 5 * 1024 * 1024:
                    return None
            return data if len(data) > 1000 else None

    _au = urlparse(str(audio_url or ""))
    if audio_url and _au.scheme == "https" and _au.hostname \
            and "." in _au.hostname \
            and _au.hostname not in ("localhost",):
        try:
            data = _grab(audio_url)
            if data:
                return data
        except Exception:
            pass
    try:
        return _grab(
            "https://translate.google.com/translate_tts",
            params={"ie": "UTF-8", "q": word, "tl": "en",
                    "client": "tw-ob"},
            headers=ua)
    except Exception:
        return None


_LOOKUP_CACHE = {}


def _lookup(word: str):
    import time as _t
    hit = _LOOKUP_CACHE.get(word.lower())
    if hit and _t.time() - hit[0] < 3600:
        return hit[1], hit[2]
    import requests
    try:
        r = requests.get(API.format(quote(word.lower())), timeout=20)
    except Exception as e:
        raise RuntimeError(
            "The dictionary didn't answer — check the connection "
            "and try again.") from e
    if r.status_code == 404:
        raise RuntimeError(
            f"I couldn't find '{word}' in the dictionary. "
            "Check the spelling and try again.")
    if r.status_code != 200:
        raise RuntimeError(
            f"The dictionary returned an error ({r.status_code}). "
            "Try again.")
    try:
        entry = r.json()[0]
    except (ValueError, IndexError, KeyError, TypeError):
        raise RuntimeError(
            "The dictionary returned an unreadable response.") from None
    if not isinstance(entry, dict):
        raise RuntimeError(
            "The dictionary returned an unreadable response.")
    audio_url = None
    phonetics = entry.get("phonetics")
    for p in phonetics if isinstance(phonetics, list) else []:
        if isinstance(p, dict) and p.get("audio"):
            audio_url = p["audio"]
            break
    audio = _fetch_audio(word, audio_url)
    if len(_LOOKUP_CACHE) >= 50:
        _LOOKUP_CACHE.pop(next(iter(_LOOKUP_CACHE)), None)
    _LOOKUP_CACHE[word.lower()] = (_t.time(), entry, audio)
    return entry, audio


def _dict_items(value) -> list:
    return ([v for v in value if isinstance(v, dict)]
            if isinstance(value, list) else [])


def _render(entry: dict, word: str) -> str:
    display = entry.get("word") or word
    phonetic = ""
    for p in _dict_items(entry.get("phonetics")):
        if p.get("text"):
            phonetic = p["text"]
            break
    syl = _syllables(display)
    lines = [f"📚 <b>{html.escape(str(display))}</b>", ""]
    if phonetic:
        lines.append(f"Pronunciation: <code>{html.escape(str(phonetic))}</code>")
    lines.append(
        f"Syllables: <code>{html.escape(' · '.join(syl))}</code> "
        f"({len(syl)})")
    lines.append("")
    shown = 0
    for meaning in _dict_items(entry.get("meanings")):
        if shown >= MAX_MEANINGS:
            break
        defs = _dict_items(meaning.get("definitions"))
        if not defs:
            continue
        shown += 1
        pos = meaning.get("partOfSpeech") or "definition"
        lines.append(f"📖 <b>{html.escape(str(pos))}</b>")
        for i, d in enumerate(defs[:MAX_DEFINITIONS], 1):
            text = str(d.get("definition") or "").strip()
            if len(text) > 200:
                text = text[:200] + "…"
            lines.append(f"{i}. {html.escape(text)}")
            example = str(d.get("example") or "").strip()
            if example:
                if len(example) > 120:
                    example = example[:120] + "…"
                lines.append(f"   <i>e.g. “{html.escape(example)}”</i>")
        lines.append("")
    if not shown:
        lines.append("No definitions found.")
    return "\n".join(lines).strip()


def _word_png(entry: dict, word: str):
    display = str(entry.get("word") or word)
    phonetic = ""
    for p in _dict_items(entry.get("phonetics")):
        if p.get("text"):
            phonetic = str(p["text"])
            break
    syl = _syllables(display)
    rows = [("Syllables", " · ".join(syl))]
    for meaning in _dict_items(entry.get("meanings"))[:2]:
        pos = meaning.get("partOfSpeech") or "definition"
        defs = _dict_items(meaning.get("definitions"))
        if not defs:
            continue
        rows.append(("Part of speech", str(pos)))
        text = str(defs[0].get("definition") or "").strip()
        if text:
            rows.append(("Meaning",
                         text[:64] + ("…" if len(text) > 64 else "")))
        example = str(defs[0].get("example") or "").strip()
        if example:
            rows.append(("Example",
                         example[:64]
                         + ("…" if len(example) > 64 else "")))
        break
    try:
        return render_card(
            display, subtitle=phonetic or "Pronunciation",
            rows=rows, badge="WORD", accent=(52, 211, 153))
    except Exception:
        return None


async def pron_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = " ".join(context.args).strip()
    if not text and update.message.reply_to_message:
        _rep = update.message.reply_to_message
        text = (_rep.text or _rep.caption or "").strip()
    word = _first_word(text)
    if not word:
        await update.message.reply_text(
            "📚 <b>Pronunciation</b>\n\n"
            "Usage: <code>/pron hello</code>\n"
            "Or reply to a message with <code>/pron</code>.\n\n"
            "Shows IPA pronunciation, syllable breakdown, "
            "definitions, and audio.",
            parse_mode="HTML")
        return
    p = await Progress.send(
        update.message, "📚 <b>Pronunciation</b>",
        f"Looking up {html.escape(word)}…")
    try:
        entry, audio = await asyncio.to_thread(_lookup, word)
        text = _render(entry, word)
        p.stage("Rendering card…")
        png = await asyncio.to_thread(_word_png, entry, word)
        sent_card = False
        if png:
            caption = text
            if len(caption) > 1000:
                # Keep whole lines; trim only from the caption.
                lines, used = [], 0
                for line in caption.split("\n"):
                    if used + len(line) + 1 > 960:
                        break
                    lines.append(line)
                    used += len(line) + 1
                caption = "\n".join(lines).strip()
            try:
                await update.message.reply_photo(
                    io.BytesIO(png), caption=caption,
                    parse_mode="HTML")
                sent_card = True
            except Exception:
                sent_card = False
        if not sent_card:
            await update.message.reply_text(text, parse_mode="HTML")
        if audio:
            try:
                await update.message.reply_audio(
                    audio=io.BytesIO(audio),
                    filename=f"{word}.mp3",
                    caption=f"🔊 {word}",
                    read_timeout=60, write_timeout=120,
                    connect_timeout=30, pool_timeout=30)
            except Exception as e:
                await update.message.reply_text(
                    f"🔇 Couldn't send the audio clip: {e}")
        else:
            await update.message.reply_text(
                "🔇 No audio clip for this word.")
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")


def register(app):
    app.add_handler(CommandHandler("pron", pron_cmd))
