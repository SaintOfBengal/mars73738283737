import asyncio
import io
import time
from datetime import datetime, timedelta
from functools import lru_cache
from html import escape
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.error import TimedOut
from telegram.ext import CommandHandler, ContextTypes

API_URL = "https://api.aladhan.com/v1/timingsByCity"
METHOD = 1  # University of Islamic Sciences, Karachi (South Asia standard)

# PRAYERS: (key, label, emoji for text card). Image uses IMAGE_GLYPHS — DejaVu has
# no colour-emoji glyphs (tofu boxes); those symbols render cleanly.
PRAYERS = [
    ("Fajr", "Fajr", "🌅"),
    ("Sunrise", "Sunrise", "☀️"),
    ("Dhuhr", "Dhuhr", "🌤️"),
    ("Asr", "Asr", "⛅"),
    ("Maghrib", "Maghrib", "🌇"),
    ("Isha", "Isha", "🌙"),
]
IMAGE_GLYPHS = {
    "Fajr": "◐",
    "Sunrise": "☀",
    "Dhuhr": "★",
    "Asr": "☁",
    "Maghrib": "◑",
    "Isha": "☾",
}
HEADER_GLYPH = "☪"

BOT_FONTS = Path(__file__).resolve().parent.parent / "fonts"
_FONT_DIRS = [
    BOT_FONTS,
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts"),
    Path("/system/fonts"),
    Path("/data/data/com.termux/files/usr/share/fonts"),
]
_FONT_FILES = {
    True: ["DejaVuSans-Bold.ttf", "Roboto-Bold.ttf", "DroidSans-Bold.ttf",
           "DejaVuSans.ttf", "Roboto-Regular.ttf", "DroidSans.ttf"],
    False: ["DejaVuSans.ttf", "Roboto-Regular.ttf", "DroidSans.ttf",
            "DejaVuSans-Bold.ttf", "Roboto-Bold.ttf", "DroidSans-Bold.ttf"],
}


@lru_cache(maxsize=64)
def _font(size, bold=True):
    from PIL import ImageFont

    for d in _FONT_DIRS:
        for name in _FONT_FILES[bold]:
            p = d / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _text_size(draw, text, font):
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0], box[3] - box[1]


BG = (10, 38, 28)
BORDER = (201, 162, 39)
GOLD = (201, 162, 39)
WHITE = (255, 255, 255)
CREAM = (240, 230, 200)
MUTED = (150, 180, 165)
NEXT_BG = (201, 162, 39)
NEXT_TEXT = (10, 38, 28)


def _to_12h(hhmm) -> str:
    hhmm = str(hhmm or "")
    try:
        dt = datetime.strptime(hhmm.strip()[:5], "%H:%M")
    except ValueError:
        return hhmm
    return dt.strftime("%I:%M %p").lstrip("0")


def _parse_hhmm(hhmm):
    try:
        return datetime.strptime(
            str(hhmm or "").strip()[:5], "%H:%M").time()
    except ValueError:
        return None


def _next_prayer(timings: dict, tz_name: str):
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        return None, ""
    now = datetime.now(tz)
    today = now.date()
    order = ["Fajr", "Dhuhr", "Asr", "Maghrib", "Isha"]
    for key in order:
        t = _parse_hhmm(timings.get(key, ""))
        if t is None:
            continue
        dt = datetime.combine(today, t, tzinfo=tz)
        if dt > now:
            delta = dt - now
            return key, _countdown(delta)
    t = _parse_hhmm(timings.get("Fajr", ""))
    if t is None:
        return None, ""
    dt = datetime.combine(today + timedelta(days=1), t, tzinfo=tz)
    return "Fajr", _countdown(dt - now)


def _countdown(delta: timedelta) -> str:
    total = int(delta.total_seconds())
    h, rem = divmod(total, 3600)
    m = rem // 60
    if h > 0:
        return f"{h}h {m}m"
    return f"{m}m"


_TIMINGS_CACHE = {}
_COUNTRIES = {"bangladesh", "india", "pakistan", "nepal", "bhutan",
              "sri lanka", "maldives", "myanmar", "usa", "uk",
              "uae", "saudi arabia", "qatar", "kuwait", "oman",
              "malaysia", "indonesia", "singapore", "thailand",
              "canada", "australia", "germany", "france", "italy",
              "spain", "turkey", "egypt", "nigeria", "kenya"}


def _parse_place(args):
    if not args:
        return "Dhaka", "Bangladesh"
    text = " ".join(args).strip()
    if "," in text:
        city, _, country = text.partition(",")
        return city.strip(), country.strip() or "Bangladesh"
    low = text.lower()
    for c in sorted(_COUNTRIES, key=len, reverse=True):
        if low.endswith(" " + c):
            return text[:-(len(c) + 1)].strip(), c.title()
    return text, "Bangladesh"


def _fetch_timings(city: str, country: str):
    key = (city.lower(), country.lower())
    hit = _TIMINGS_CACHE.get(key)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    import requests

    try:
        r = requests.get(
            API_URL,
            params={"city": city, "country": country, "method": METHOD},
            timeout=20,
        )
    except Exception as e:
        raise RuntimeError(f"Could not reach the prayer-times service: {e}")
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError("Prayer-times service returned an unreadable reply.")
    if (r.status_code != 200 or not isinstance(data, dict)
            or data.get("code") != 200):
        msg = (data.get("data") or "") if isinstance(data, dict) else ""
        if isinstance(msg, str) and msg:
            raise RuntimeError(msg)
        raise RuntimeError(
            f"Could not find prayer times for {city}, {country}. "
            "Check the city name and try again.")
    inner = data.get("data")
    if (not isinstance(inner, dict)
            or not isinstance(inner.get("timings"), dict)):
        raise RuntimeError(
            "Prayer-times service returned an unexpected reply.")
    # Normalize date/hijri so renderers can index safely.
    date = inner.get("date")
    if not isinstance(date, dict):
        date = {}
        inner["date"] = date
    date.setdefault("readable", "")
    hijri = date.get("hijri")
    if not isinstance(hijri, dict):
        hijri = {}
        date["hijri"] = hijri
    hijri.setdefault("day", "")
    hijri.setdefault("year", "")
    month = hijri.get("month")
    if not isinstance(month, dict):
        hijri["month"] = {"en": ""}
    else:
        month.setdefault("en", "")
    if len(_TIMINGS_CACHE) >= 100:
        _TIMINGS_CACHE.pop(next(iter(_TIMINGS_CACHE)), None)
    _TIMINGS_CACHE[key] = (time.time(), inner)
    return inner


def _render_card(city: str, country: str, data: dict, next_key: str):
    from PIL import Image, ImageDraw

    timings = data["timings"]
    greg = data["date"]["readable"]
    hijri = data["date"]["hijri"]
    hijri_str = " ".join(str(x) for x in
                         (hijri['day'], hijri['month']['en'],
                          hijri['year'], "AH") if str(x).strip())

    W, H = 900, 660
    img = Image.new("RGB", (W, H), BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, W - 1, H - 1], radius=28,
                           outline=BORDER, width=3)
    draw.text((40, 26), HEADER_GLYPH, font=_font(54, bold=True), fill=GOLD)
    draw.text((112, 30), city.title(), font=_font(46, bold=True), fill=WHITE)
    draw.text((112, 86), country.title(), font=_font(22), fill=MUTED)
    for i, line in enumerate([greg, hijri_str]):
        w, _ = _text_size(draw, line, _font(22, bold=(i == 0)))
        draw.text((W - 40 - w, 34 + i * 32), line,
                  font=_font(22, bold=(i == 0)),
                  fill=CREAM if i == 0 else MUTED)
    draw.line([(40, 140), (W - 40, 140)], fill=GOLD, width=2)
    y = 168
    row_h = 72
    for key, label, _glyph in PRAYERS:
        t12 = _to_12h(timings.get(key, ""))
        is_next = (key == next_key)
        if is_next:
            draw.rounded_rectangle([30, y - 8, W - 30, y + row_h - 16],
                                   radius=16, fill=NEXT_BG)
            name_fill, time_fill, glyph_fill = NEXT_TEXT, NEXT_TEXT, NEXT_TEXT
        else:
            name_fill, time_fill = CREAM, WHITE
            glyph_fill = GOLD
        draw.text((48, y), IMAGE_GLYPHS.get(key, "•"),
                  font=_font(30, bold=True), fill=glyph_fill)
        draw.text((100, y + 2), label, font=_font(30, bold=True), fill=name_fill)
        w, _ = _text_size(draw, t12, _font(30, bold=True))
        draw.text((W - 48 - w, y + 2), t12, font=_font(30, bold=True),
                  fill=time_fill)
        y += row_h
    imsak = _to_12h(timings.get("Imsak", ""))
    draw.text((40, H - 44),
              f"Imsak (Sehri ends): {imsak}  ·  Method: Karachi (South Asia)",
              font=_font(19), fill=MUTED)
    return img


def _text_card(city: str, country: str, data: dict, next_key: str,
               countdown: str) -> str:
    timings = data["timings"]
    greg = data["date"]["readable"]
    hijri = data["date"]["hijri"]
    hijri_str = " ".join(str(x) for x in
                         (hijri['day'], hijri['month']['en'],
                          hijri['year'], "AH") if str(x).strip())
    lines = [
        f"🕌 <b>Prayer Times — {escape(city.title())}, "
        f"{escape(country.title())}</b>",
        f"📅 {escape(greg)}  ·  🌙 {escape(hijri_str)}",
        "",
    ]
    for key, label, glyph in PRAYERS:
        t12 = _to_12h(timings.get(key, ""))
        mark = "  ⏰ <b>next</b>" if key == next_key else ""
        lines.append(f"{glyph} {label}: <code>{escape(t12)}</code>{mark}")
    if next_key and countdown:
        lines.append("")
        lines.append(
            f"⏰ Next prayer: <b>{escape(next_key)} in "
            f"{escape(countdown)}</b>")
    imsak = _to_12h(timings.get("Imsak", ""))
    lines.append("")
    lines.append(f"🌙 Imsak (Sehri ends): <code>{escape(imsak)}</code>")
    return "\n".join(lines)


async def prayer_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    city, country = _parse_place(context.args or [])
    from extensions.common import Progress
    status = await Progress.send(
        update.message, "🕌 <b>Prayer Times</b>",
        f"Fetching prayer times for {escape(city.title())}…")
    try:
        data = await _fetch_async(city, country)
        if not isinstance(data, dict) or not data.get("timings"):
            raise RuntimeError(
                f"Could not find prayer times for {city}, {country}. "
                "Check the city name and try again.")
    except RuntimeError as e:
        await status.fail(f"❌ {escape(str(e))}")
        return
    timings = data["timings"]
    meta = data.get("meta")
    tz_name = ((meta.get("timezone") if isinstance(meta, dict)
                else None) or "Asia/Dhaka")
    next_key, countdown = _next_prayer(timings, tz_name)
    text = _text_card(city, country, data, next_key, countdown)
    # Image card first; without Pillow, text card alone + Termux hint.
    try:
        from PIL import Image  # noqa: F401
    except ImportError:
        await status.finish()
        await update.message.reply_text(
            text + "\n\n📷 Image card needs Pillow — install it in Termux "
            "(pkg install python-pillow) and restart the bot.",
            parse_mode="HTML",
        )
        return

    def _render_png():
        img = _render_card(city, country, data, next_key)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()

    try:
        png = await asyncio.to_thread(_render_png)
    except Exception:
        await status.finish()
        await update.message.reply_text(text, parse_mode="HTML")
        return
    await status.finish()
    for attempt in range(2):
        try:
            await update.message.reply_photo(
                photo=io.BytesIO(png), caption=text, parse_mode="HTML",
                read_timeout=60, write_timeout=120,
                connect_timeout=30, pool_timeout=30)
            break
        except TimedOut:
            if attempt == 1:
                await update.message.reply_text(text, parse_mode="HTML")
        except Exception:
            await update.message.reply_text(text, parse_mode="HTML")
            break


async def _fetch_async(city: str, country: str):
    return await asyncio.to_thread(_fetch_timings, city, country)


def register(app):
    app.add_handler(CommandHandler("prayer", prayer_cmd))
