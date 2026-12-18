import asyncio
import html
import io
import json
import logging
import copy
import secrets
import time
from functools import lru_cache
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      KeyboardButton, ReplyKeyboardMarkup,
                      Update)
from telegram.error import BadRequest
from telegram.ext import (ApplicationHandlerStop, CallbackQueryHandler,
                          CommandHandler, ContextTypes, MessageHandler,
                          filters)

from extensions.common import (PersistedDict, Progress,
                               backup_corrupt_state, load_json_state,
                               missed_during_offline, offline_label,
                               queue_catchup, save_json_state)

logger = logging.getLogger(__name__)

try:
    from PIL import Image, ImageDraw, ImageFont
    _PIL = True
except Exception:
    _PIL = False

GEOCODE_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT = 25

DEFAULT_CITY = "Dhaka"
DEFAULT_COUNTRY = "Bangladesh"

MAX_SEARCHES = 30
FORECAST_DAYS = 15  # fetched once; 7/15 buttons slice it

# sid -> {"place": {...}, "data": {...}, "days": int}
_WEATHER: dict = {}

# WMO weather codes -> (description, Pillow-safe symbol, Telegram emoji)
WMO = {
    0: ("Clear sky", "☀", "☀️"),
    1: ("Mainly clear", "☀", "🌤️"),
    2: ("Partly cloudy", "☁", "⛅"),
    3: ("Overcast", "☁", "☁️"),
    45: ("Fog", "≡", "🌫️"),
    48: ("Rime fog", "≡", "🌫️"),
    51: ("Light drizzle", "☂", "🌦️"),
    53: ("Drizzle", "☂", "🌦️"),
    55: ("Dense drizzle", "☂", "🌦️"),
    56: ("Freezing drizzle", "☂", "🌧️"),
    57: ("Freezing drizzle", "☂", "🌧️"),
    61: ("Light rain", "☂", "🌧️"),
    63: ("Rain", "☂", "🌧️"),
    65: ("Heavy rain", "☂", "🌧️"),
    66: ("Freezing rain", "☂", "🌧️"),
    67: ("Freezing rain", "☂", "🌧️"),
    71: ("Light snow", "❄", "🌨️"),
    73: ("Snow", "❄", "🌨️"),
    75: ("Heavy snow", "❄", "❄️"),
    77: ("Snow grains", "❄", "🌨️"),
    80: ("Light rain showers", "☂", "🌦️"),
    81: ("Rain showers", "☂", "🌧️"),
    82: ("Violent rain showers", "☂", "🌧️"),
    85: ("Snow showers", "❄", "🌨️"),
    86: ("Snow showers", "❄", "🌨️"),
    95: ("Thunderstorm", "⚡", "⛈️"),
    96: ("Thunderstorm + hail", "⚡", "⛈️"),
    99: ("Thunderstorm + hail", "⚡", "⛈️"),
}


def _wmo(code):
    return WMO.get(code, ("—", "•", "🌡️"))


def _compass(deg):
    try:
        d = float(deg)
    except (TypeError, ValueError):
        return ""
    dirs = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE",
            "S", "SSW", "SW", "WSW", "W", "WNW", "NW", "NNW"]
    return dirs[int((d + 11.25) % 360 // 22.5)]


def _fmt_num(x, nd=0):
    if x is None:
        return "—"
    try:
        return f"{float(x):.{nd}f}"
    except (TypeError, ValueError):
        return "—"


def _fmt_time(iso):
    if not iso:
        return "—"
    try:
        return datetime.fromisoformat(str(iso)).strftime("%H:%M")
    except ValueError:
        return str(iso)[11:16] if len(str(iso)) >= 16 else str(iso)


def _fmt_day(iso):
    try:
        return datetime.fromisoformat(str(iso)).strftime("%a %d %b")
    except ValueError:
        return str(iso)


def _geocode(city: str, country: str | None):
    r = requests.get(GEOCODE_URL, params={
        "name": city, "count": 5, "language": "en", "format": "json"},
        timeout=_TIMEOUT)
    r.raise_for_status()
    payload = r.json()
    results = payload.get("results") \
        if isinstance(payload, dict) else None
    results = ([x for x in results if isinstance(x, dict)
                and isinstance(x.get("latitude"), (int, float))
                and isinstance(x.get("longitude"), (int, float))]
               if isinstance(results, list) else [])
    if not results:
        return None
    if country:
        c = country.strip().lower()
        c = {"uk": "gb", "usa": "us", "uae": "ae",
             "bd": "bd", "united states": "us",
             "united kingdom": "gb",
             "united arab emirates": "ae"}.get(c, c)
        for x in results:
            if (c == str(x.get("country") or "").strip().lower()
                    or c == str(x.get("country_code")
                                or "").strip().lower()):
                return x
    return results[0]


_FETCH_CACHE = {}


def _fetch_weather(lat, lon, tz, days=FORECAST_DAYS):
    _key = (round(float(lat), 3), round(float(lon), 3), tz, days)
    _hit = _FETCH_CACHE.get(_key)
    if _hit and time.time() - _hit[0] < 300:
        return _hit[1]
    r = requests.get(FORECAST_URL, params={
        "latitude": lat, "longitude": lon, "timezone": tz,
        "forecast_days": days,
        "current": ("temperature_2m,relative_humidity_2m,"
                    "apparent_temperature,is_day,precipitation,"
                    "weather_code,cloud_cover,pressure_msl,"
                    "wind_speed_10m,wind_direction_10m,wind_gusts_10m"),
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_sum,precipitation_probability_max,"
                  "wind_speed_10m_max,wind_gusts_10m_max,"
                  "sunrise,sunset,uv_index_max"),
        "hourly": ("temperature_2m,precipitation_probability,"
                   "precipitation,weather_code,wind_gusts_10m"),
    }, timeout=_TIMEOUT)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict):
        raise RuntimeError("weather service returned bad data")
    if len(_FETCH_CACHE) >= 100:
        _FETCH_CACHE.pop(next(iter(_FETCH_CACHE)), None)
    _FETCH_CACHE[_key] = (time.time(), data)
    return data


def _new_sid() -> str:
    while True:
        sid = secrets.token_hex(6)
        if sid not in _WEATHER:
            return sid


def _store_weather(place, data, days=7) -> str:
    if len(_WEATHER) >= MAX_SEARCHES:
        _WEATHER.pop(next(iter(_WEATHER)))
    sid = _new_sid()
    _WEATHER[sid] = {"place": place, "data": data, "days": days}
    return sid


def _as_dict(v):
    return v if isinstance(v, dict) else {}


def _as_list(v):
    return v if isinstance(v, list) else []


@lru_cache(maxsize=32)
def _font(size, bold=False):
    from pathlib import Path
    names = (["DejaVuSans-Bold.ttf", "DejaVuSans.ttf"] if bold
             else ["DejaVuSans.ttf", "DejaVuSans-Bold.ttf"])
    for name in names:
        for base in ("/usr/share/fonts", "/system/fonts"):
            p = Path(base) / "truetype" / "dejavu" / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    pass
    try:
        return ImageFont.load_default(size)
    except TypeError:
        return ImageFont.load_default()


def _render_card(place, data, days):
    if not _PIL:
        return None
    cur = _as_dict(data.get("current"))
    daily = _as_dict(data.get("daily"))
    n_days = len(_as_list(daily.get("time")))
    show = min(max(days, 1), n_days)

    W = 900
    # Header 92, current 170, stats 96, sun 44, forecast head 44,
    # rows 46 each, footer 44, padding.
    H = 92 + 170 + 96 + 44 + 44 + 46 * show + 44 + 28

    BG = (13, 42, 84)
    PANEL = (19, 58, 110)
    GOLD = (255, 200, 60)
    CYAN = (120, 210, 255)
    WHITE = (255, 255, 255)
    MUTED = (190, 205, 225)
    LINE = (255, 255, 255, 40)

    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img, "RGBA")
    d.rectangle([0, 0, W, 92], fill=PANEL)
    d.line([(0, 92), (W, 92)], fill=LINE, width=2)

    name = str(place.get("name") or "?")
    country = str(place.get("country") or "")
    tz = data.get("timezone") or place.get("timezone") or ""
    now = cur.get("time") or ""
    try:
        when = datetime.fromisoformat(str(now)).strftime("%a %d %b, %H:%M")
    except ValueError:
        when = str(now)
    f_big = _font(40, bold=True)
    f_med = _font(26, bold=True)
    f_small = _font(22)
    f_tiny = _font(20)

    d.text((28, 16), f"{name}, {country}", font=f_big, fill=WHITE)
    d.text((28, 58), f"{when}  •  {tz}", font=f_small, fill=MUTED)

    code = cur.get("weather_code")
    desc, sym, _emoji = _wmo(code)
    temp = _fmt_num(cur.get("temperature_2m"), 0)
    feels = _fmt_num(cur.get("apparent_temperature"), 0)
    d.text((28, 118), sym, font=_font(96, bold=True), fill=GOLD)
    d.text((150, 118), f"{temp}°C", font=_font(96, bold=True), fill=WHITE)
    d.text((150, 216), f"{desc}  •  Feels like {feels}°C",
           font=f_med, fill=CYAN)

    is_day = cur.get("is_day")
    pill = "DAYTIME" if is_day == 1 else "NIGHTTIME" if is_day == 0 else ""
    if pill:
        pw = 170
        d.rounded_rectangle([W - pw - 28, 120, W - 28, 162],
                            radius=21, fill=GOLD)
        d.text((W - pw - 28 + 22, 128), pill, font=_font(22, bold=True),
               fill=(20, 30, 50))

    y = 92 + 170 + 12
    stats = [
        ("Humidity", f"{_fmt_num(cur.get('relative_humidity_2m'), 0)}%"),
        ("Wind", f"{_fmt_num(cur.get('wind_speed_10m'), 0)} km/h "
                 f"{_compass(cur.get('wind_direction_10m'))}"),
        ("Gusts", f"{_fmt_num(cur.get('wind_gusts_10m'), 0)} km/h"),
        ("Pressure", f"{_fmt_num(cur.get('pressure_msl'), 0)} hPa"),
    ]
    x = 28
    col_w = (W - 56) // 4
    for label, val in stats:
        d.text((x, y), label, font=f_tiny, fill=MUTED)
        d.text((x, y + 26), val, font=_font(26, bold=True), fill=WHITE)
        x += col_w

    y2 = y + 96 - 12
    d.line([(28, y2), (W - 28, y2)], fill=LINE, width=2)
    sun = _as_list(daily.get("sunrise")) or [None]
    set_ = _as_list(daily.get("sunset")) or [None]
    uv = _as_list(daily.get("uv_index_max")) or [None]
    precip = cur.get("precipitation")
    sun_txt = (f"Sunrise { _fmt_time(sun[0]) }   •   Sunset "
               f"{_fmt_time(set_[0])}   •   UV max "
               f"{_fmt_num(uv[0], 1)}   •   Precip "
               f"{_fmt_num(precip, 1)} mm")
    d.text((28, y2 + 12), sun_txt, font=f_small, fill=MUTED)

    y3 = y2 + 44 + 8
    d.text((28, y3), f"{show}-day forecast", font=f_med, fill=WHITE)
    d.text((590, y3), "Rain · Wind", font=f_small, fill=MUTED)
    hl_head = "High / Low"
    hl_hw = d.textlength(hl_head, font=f_small)
    d.text((W - 28 - hl_hw, y3), hl_head, font=f_small, fill=MUTED)

    times = _as_list(daily.get("time"))
    codes = _as_list(daily.get("weather_code"))
    tmax = _as_list(daily.get("temperature_2m_max"))
    tmin = _as_list(daily.get("temperature_2m_min"))
    pp = _as_list(daily.get("precipitation_probability_max"))
    wmax = _as_list(daily.get("wind_speed_10m_max"))
    y4 = y3 + 44
    f_row = _font(24, bold=True)
    for i in range(show):
        if i >= len(times):
            break
        _d, s, _e = _wmo(codes[i] if i < len(codes) else None)
        row_y = y4 + 46 * i
        if i % 2 == 0:
            d.rectangle([0, row_y, W, row_y + 46], fill=(255, 255, 255, 8))
        d.text((28, row_y + 8), _fmt_day(times[i]), font=f_small, fill=WHITE)
        d.text((250, row_y + 8), s, font=_font(26, bold=True), fill=GOLD)
        d.text((300, row_y + 8), _d, font=f_small, fill=MUTED)
        p = pp[i] if i < len(pp) else None
        w = wmax[i] if i < len(wmax) else None
        mid = []
        if p is not None:
            mid.append(f"{_fmt_num(p, 0)}%")
        if w is not None:
            mid.append(f"{_fmt_num(w, 0)} km/h")
        if mid:
            d.text((590, row_y + 8), " · ".join(mid),
                   font=_font(20), fill=MUTED)
        hi = _fmt_num(tmax[i] if i < len(tmax) else None, 0)
        lo = _fmt_num(tmin[i] if i < len(tmin) else None, 0)
        hl = f"{hi}° / {lo}°"
        hl_w = d.textlength(hl, font=f_row)
        d.text((W - 28 - hl_w, row_y + 8), hl, font=f_row, fill=WHITE)

    fy = H - 44
    d.line([(28, fy), (W - 28, fy)], fill=LINE, width=2)
    d.text((28, fy + 10), "Source: Open-Meteo  •  Free, no key",
           font=f_tiny, fill=MUTED)
    foot = "Mars Ai Assistant"
    fw = d.textlength(foot, font=f_tiny)
    d.text((W - 28 - fw, fy + 10), foot, font=f_tiny, fill=MUTED)

    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def _text_card(place, data, days):
    cur = _as_dict(data.get("current"))
    daily = _as_dict(data.get("daily"))
    n_days = len(_as_list(daily.get("time")))
    show = min(max(days, 1), n_days)
    name = str(place.get("name") or "?")
    country = str(place.get("country") or "")
    code = cur.get("weather_code")
    desc, _sym, emoji = _wmo(code)
    temp = _fmt_num(cur.get("temperature_2m"), 0)
    feels = _fmt_num(cur.get("apparent_temperature"), 0)
    now = cur.get("time") or ""
    try:
        when = datetime.fromisoformat(str(now)).strftime("%a %d %b, %H:%M")
    except ValueError:
        when = str(now)

    lat, lon = place.get("latitude"), place.get("longitude")
    lines = [
        f"{emoji} <b>{html.escape(name)}, {html.escape(country)}</b>",
        f"<i>{html.escape(str(when))}</i>",
    ]
    if lat is not None and lon is not None:
        lines.append(
            f"📍 <code>{html.escape(str(lat))}, "
            f"{html.escape(str(lon))}</code>")
    lines += [
        "",
        f"<b><code>{temp}°C</code></b> — {html.escape(desc)}",
        f"Feels like <code>{feels}°C</code>",
        "",
        f"💧 Humidity: <code>{_fmt_num(cur.get('relative_humidity_2m'), 0)}%</code>",
        (f"💨 Wind: <code>{_fmt_num(cur.get('wind_speed_10m'), 0)} km/h "
         f"{_compass(cur.get('wind_direction_10m'))}</code> "
         f"(gusts <code>{_fmt_num(cur.get('wind_gusts_10m'), 0)} km/h</code>)"),
        f"🧭 Pressure: <code>{_fmt_num(cur.get('pressure_msl'), 0)} hPa</code>",
        f"☁️ Cloud cover: <code>{_fmt_num(cur.get('cloud_cover'), 0)}%</code>",
        f"🌧️ Precipitation: <code>{_fmt_num(cur.get('precipitation'), 1)} mm</code>",
    ]
    sun = _as_list(daily.get("sunrise")) or [None]
    set_ = _as_list(daily.get("sunset")) or [None]
    uv = _as_list(daily.get("uv_index_max")) or [None]
    lines.append(
        f"🌅 Sunrise <code>{_fmt_time(sun[0])}</code>  •  "
        f"🌇 Sunset <code>{_fmt_time(set_[0])}</code>")
    lines.append(f"🔆 UV index (max): <code>{_fmt_num(uv[0], 1)}</code>")
    lines.append("")
    lines.append(f"📅 <b>{show}-day forecast</b>")
    times = _as_list(daily.get("time"))
    codes = _as_list(daily.get("weather_code"))
    tmax = _as_list(daily.get("temperature_2m_max"))
    tmin = _as_list(daily.get("temperature_2m_min"))
    pp = _as_list(daily.get("precipitation_probability_max"))
    wmax = _as_list(daily.get("wind_speed_10m_max"))
    for i in range(show):
        if i >= len(times):
            break
        _d, _s, e = _wmo(codes[i] if i < len(codes) else None)
        hi = _fmt_num(tmax[i] if i < len(tmax) else None, 0)
        lo = _fmt_num(tmin[i] if i < len(tmin) else None, 0)
        p = pp[i] if i < len(pp) else None
        w = wmax[i] if i < len(wmax) else None
        extra = f" · {_fmt_num(p, 0)}% rain" if p is not None else ""
        if w is not None:
            extra += f" · wind {_fmt_num(w, 0)} km/h"
        lines.append(
            f"{e} {_fmt_day(times[i])}: {hi}° / {lo}° — {_d}{extra}")
    return "\n".join(lines).rstrip()


def _short_caption(place, data, days):
    cur = _as_dict(data.get("current"))
    daily = _as_dict(data.get("daily"))
    name = str(place.get("name") or "?")
    country = str(place.get("country") or "")
    desc, _sym, emoji = _wmo(cur.get("weather_code"))
    temp = _fmt_num(cur.get("temperature_2m"), 0)
    feels = _fmt_num(cur.get("apparent_temperature"), 0)
    sun = _as_list(daily.get("sunrise")) or [None]
    set_ = _as_list(daily.get("sunset")) or [None]
    uv = _as_list(daily.get("uv_index_max")) or [None]
    return (
        f"{emoji} <b>{html.escape(name)}, {html.escape(country)}</b>\n\n"
        f"<b><code>{temp}°C</code></b> — {html.escape(desc)}\n"
        f"Feels like <code>{feels}°C</code>\n\n"
        f"💧 Humidity: <code>{_fmt_num(cur.get('relative_humidity_2m'), 0)}%</code>\n"
        f"💨 Wind: <code>{_fmt_num(cur.get('wind_speed_10m'), 0)} km/h "
        f"{_compass(cur.get('wind_direction_10m'))}</code> "
        f"(gusts <code>{_fmt_num(cur.get('wind_gusts_10m'), 0)} km/h</code>)\n"
        f"🌅 Sunrise <code>{_fmt_time(sun[0])}</code>  •  "
        f"🌇 Sunset <code>{_fmt_time(set_[0])}</code>\n"
        f"🔆 UV index (max): <code>{_fmt_num(uv[0], 1)}</code>\n\n"
        f"📅 {days}-day forecast on the card above 👆")


def _days_keyboard(sid: str, days: int, chat_id=None):
    rows = [[
        InlineKeyboardButton(
            ("✅ " if days == 7 else "") + "📅 7 days",
            callback_data=f"weather:days:{sid}:7"),
        InlineKeyboardButton(
            ("✅ " if days == 15 else "") + "📅 15 days",
            callback_data=f"weather:days:{sid}:15"),
    ], [
        InlineKeyboardButton(
            "⚠️ Weather Alert" + (" ✅ ON" if _sub(chat_id) else ""),
            callback_data=f"weather:alert:{sid}"),
    ]]
    return InlineKeyboardMarkup(rows)


_KNOWN_COUNTRIES = {
    "bangladesh", "bd", "india", "pakistan", "nepal", "bhutan",
    "maldives", "myanmar", "usa", "us", "uk", "uae", "qatar",
    "kuwait", "oman", "malaysia", "indonesia", "singapore",
    "thailand", "canada", "australia", "germany", "france",
    "italy", "spain", "turkey", "egypt", "nigeria", "kenya",
    "china", "japan", "korea", "russia", "brazil", "mexico"}


def _parse_place(args: list):
    if not args:
        return DEFAULT_CITY, DEFAULT_COUNTRY
    text = " ".join(args).strip()
    if "," in text:
        city, _, country = text.partition(",")
        return city.strip(), country.strip() or None
    if len(args) >= 2 and args[-1].lower() in _KNOWN_COUNTRIES:
        return " ".join(args[:-1]), args[-1]
    if len(args) >= 3 and " ".join(args[-2:]).lower() in (
            "sri lanka", "saudi arabia", "united states",
            "united kingdom", "new zealand", "south africa"):
        return " ".join(args[:-2]), " ".join(args[-2:])
    return text, None


async def _reply_weather(update, place, data, sid, days):
    png = None
    try:
        png = await asyncio.to_thread(_render_card, place, data, days)
    except Exception:
        png = None
    caption = _text_card(place, data, days)
    kb = _days_keyboard(sid, days, update.effective_chat.id)
    if png:
        try:
            await update.message.reply_photo(
                photo=io.BytesIO(png),
                caption=_short_caption(place, data, days),
                parse_mode="HTML", reply_markup=kb)
            return
        except BadRequest:
            pass
    if not _PIL:
        caption += ("\n\n<i>No image card — Pillow is missing. "
                    "In Termux: pkg install python-pillow, then restart.</i>")
    try:
        await update.message.reply_text(
            caption, parse_mode="HTML", reply_markup=kb)
    except BadRequest:
        await update.message.reply_text(caption, reply_markup=kb)


async def weather_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if args and args[0].lower() == "alert":
        chat_id = update.effective_chat.id
        rest = args[1:]
        if rest and rest[0].lower() in ("off", "stop", "cancel"):
            if not await _can_manage(update):
                await update.message.reply_text(
                    "⚠️ Group-এ শুধু admin Weather Alert বন্ধ করতে পারবে।")
                return
            done = await asyncio.to_thread(_unsubscribe, chat_id)
            await update.message.reply_text(
                "🔕 Weather alerts turned off." if done
                else "ℹ️ Weather Alert চালু ছিল না।")
            return
        if rest:
            await _subscribe_city(update.message, chat_id, " ".join(rest))
            return
        sub = _sub(chat_id)
        if sub:
            await update.message.reply_text(
                _confirm_text(sub), parse_mode="HTML",
                reply_markup=_alert_kb(sub.get("daily")))
        else:
            _PENDING[(chat_id, update.effective_user.id)] = time.time() + 600
            await _ask_location(update.message)
        return
    city, country = _parse_place(args)
    p = await Progress.send(
        update.message, "🌤️ <b>Weather</b>",
        f"Checking weather for {html.escape(city)}…")
    try:
        place = await asyncio.to_thread(_geocode, city, country)
        if not place:
            await p.fail(
                f"❌ City not found: {html.escape(city)}\n\n"
                "Try /weather dhaka or /weather london uk")
            return
        p.stage("Fetching forecast…")
        data = await asyncio.to_thread(
            _fetch_weather, place["latitude"], place["longitude"],
            place.get("timezone") or "auto")
    except Exception as e:
        await p.fail(
            f"❌ Weather lookup failed: {html.escape(str(e))}")
        return
    await asyncio.to_thread(remember_place,
                            update.effective_chat.id, place)
    sid = _store_weather(place, data, days=7)
    p.stage("Rendering weather card…")
    try:
        await _reply_weather(update, place, data, sid, days=7)
    finally:
        await p.finish()


async def weather_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    if len(parts) >= 2 and parts[1] in ("alert", "use", "off", "change",
                                        "daily", "cancel"):
        await _alert_callback(update, context, parts)
        return
    if len(parts) != 4:
        return
    sid = parts[2]
    try:
        days = int(parts[3])
    except ValueError:
        return
    if days not in (7, 15):
        days = 7
    entry = _WEATHER.get(sid)
    if not entry:
        try:
            await q.answer("This weather card expired — run /weather again.")
        except Exception:
            pass
        return
    if entry.get("days") == days:
        # Double-tap on the already-selected range: nothing to do
        # (editing identical media would error / duplicate).
        try:
            await q.answer(f"Already showing {days} days 🙂")
        except Exception:
            pass
        return
    try:
        await q.answer(f"Showing {days}-day forecast...")
    except Exception:
        pass
    place, wdata = entry["place"], entry["data"]
    png = None
    try:
        png = await asyncio.to_thread(_render_card, place, wdata, days)
    except Exception:
        png = None
    caption = _text_card(place, wdata, days)
    kb = _days_keyboard(sid, days, q.message.chat.id)
    try:
        if png:
            await q.edit_message_media(
                media=__import__("telegram").InputMediaPhoto(
                    media=io.BytesIO(png),
                    caption=_short_caption(place, wdata, days),
                    parse_mode="HTML"),
                reply_markup=kb)
        else:
            await q.edit_message_caption(
                caption=caption, parse_mode="HTML", reply_markup=kb)
        entry["days"] = days
    except BadRequest as e:
        if "not modified" in str(e).lower():
            return
        # Media/caption edit failed (e.g. message was text-only):
        # send a fresh card instead of silently doing nothing.
        try:
            if png:
                await q.message.reply_photo(
                    photo=io.BytesIO(png),
                    caption=_short_caption(place, wdata, days),
                    parse_mode="HTML", reply_markup=kb)
            else:
                await q.message.reply_text(
                    caption, parse_mode="HTML", reply_markup=kb)
            entry["days"] = days
        except Exception:
            pass
    except Exception:
        pass


async def _can_manage(update):
    chat = update.effective_chat
    user = update.effective_user
    if chat is None or chat.type == "private":
        return True
    if user is None:
        return False
    try:
        member = await chat.get_member(user.id)
        return member.status in ("administrator", "creator")
    except Exception:
        return False


async def _alert_callback(update, context, parts):
    q = update.callback_query
    chat_id = q.message.chat.id
    action = parts[1]
    if not await _can_manage(update):
        try:
            await q.answer("Group-এ শুধু admin এটা বদলাতে পারবে 🙂",
                           show_alert=True)
        except Exception:
            pass
        return
    try:
        await q.answer()
    except Exception:
        pass
    if action == "alert":
        sid = parts[2] if len(parts) > 2 else None
        _PENDING[(chat_id, q.from_user.id)] = time.time() + 600
        await _ask_location(q.message, sid)
    elif action == "use" and len(parts) > 2 and parts[2] in _WEATHER:
        _PENDING.pop((chat_id, q.from_user.id), None)
        await _finish_subscribe(q.message, chat_id,
                                _WEATHER[parts[2]]["place"])
    elif action == "change":
        _PENDING[(chat_id, q.from_user.id)] = time.time() + 600
        await _ask_location(q.message)
    elif action == "cancel":
        _PENDING.pop((chat_id, q.from_user.id), None)
        await q.message.reply_text("❌ Cancelled.")
        await _restore_bar(q.message)
    elif action == "off":
        await asyncio.to_thread(_unsubscribe, chat_id)
        await q.message.reply_text(
            "🔕 Weather alerts turned off. আবার চালু করতে /weather alert")
    elif action == "daily":
        def _toggle():
            subs = _load_subs()
            sub = subs.get(str(chat_id))
            if not sub:
                return None
            sub["daily"] = not sub.get("daily")
            _save_subs(subs)
            return sub
        sub = await asyncio.to_thread(_toggle)
        if not sub:
            await q.message.reply_text(
                "ℹ️ আগে Weather Alert চালু করো: /weather alert")
            return
        await q.message.reply_text(
            "🌅 Daily morning summary "
            + ("✅ ON — প্রতিদিন সকালে পাঠাবো।" if sub["daily"] else "OFF।"),
            reply_markup=_alert_kb(sub["daily"]))


class _PendingWeather(filters.MessageFilter):
    # Only claim text/location while a weather subscribe is pending;
    # an unconditional TEXT handler here shadows the downloader
    # catch-all (group 0, registered last) and plain links go silent.
    def filter(self, message):
        if not message or not message.chat or not message.from_user:
            return False
        exp = _PENDING.get((message.chat.id, message.from_user.id))
        return isinstance(exp, (int, float)) and exp >= time.time()


def register(app):
    global _APP
    _APP = app
    prev_post_init = getattr(app, "post_init", None)

    async def _post_init(application):
        if prev_post_init is not None:
            await prev_post_init(application)
        _ensure_alert_loop()

    app.post_init = _post_init
    app.add_handler(CommandHandler("weather", weather_cmd))
    app.add_handler(CallbackQueryHandler(
        weather_callback, pattern="^weather:"))
    app.add_handler(MessageHandler(
        ((filters.TEXT & ~filters.COMMAND) | filters.LOCATION)
        & _PendingWeather(), pending_handler), group=0)

_STATE_FILE = Path(__file__).resolve().parent.parent / "weather_alerts.json"
_PENDING = PersistedDict("weather_pending.json")
_APP = None
_alert_task = None
_CHECK_EVERY = 2 * 3600
_COOLDOWN = 12 * 3600


_STATE_CACHE = {"key": None, "data": None}


def _load_state():
    try:
        st = _STATE_FILE.stat()
        cache_key = (st.st_mtime_ns, st.st_size)
    except OSError:
        cache_key = None
    if cache_key is not None and _STATE_CACHE["key"] == cache_key:
        return copy.deepcopy(_STATE_CACHE["data"])
    data = load_json_state(_STATE_FILE)
    if not isinstance(data, dict):
        if data is not None:
            backup_corrupt_state(_STATE_FILE)
        return {"subs": {}, "last": {}}
    subs = data.get("subs")
    last = data.get("last")
    out = {"subs": subs if isinstance(subs, dict) else {},
           "last": last if isinstance(last, dict) else {}}
    if cache_key is not None:
        _STATE_CACHE.update(key=cache_key, data=copy.deepcopy(out))
    return out


def _load_subs():
    return {k: v for k, v in _load_state()["subs"].items()
            if isinstance(v, dict) and isinstance(v.get("place"), dict)}


def _save_subs(subs):
    state = _load_state()
    state["subs"] = subs
    if not save_json_state(_STATE_FILE, state):
        logger.warning("weather alert save failed")
    _STATE_CACHE.update(key=None, data=None)


def remember_place(chat_id, place):
    state = _load_state()
    state["last"][str(chat_id)] = _place_of(place)
    if len(state["last"]) > 5000:
        state["last"].pop(next(iter(state["last"])))
    save_json_state(_STATE_FILE, state)
    _STATE_CACHE.update(key=None, data=None)


def last_place(chat_id):
    return _load_state()["last"].get(str(chat_id))


def _sub(chat_id):
    if chat_id is None:
        return None
    return _load_subs().get(str(chat_id))


def _place_of(place):
    return {"name": str(place.get("name") or "?"),
            "country": str(place.get("country") or ""),
            "latitude": place.get("latitude"),
            "longitude": place.get("longitude"),
            "timezone": place.get("timezone") or "Asia/Dhaka"}


def _subscribe(chat_id, place):
    subs = _load_subs()
    old = subs.get(str(chat_id)) or {}
    subs[str(chat_id)] = {
        "place": _place_of(place),
        "daily": bool(old.get("daily")),
        "sent": old.get("sent") if isinstance(old.get("sent"), dict) else {},
        "last_daily": old.get("last_daily") or "",
    }
    if len(subs) > 5000:
        subs.pop(next(iter(subs)))
    _save_subs(subs)
    return subs[str(chat_id)]


def _unsubscribe(chat_id):
    subs = _load_subs()
    if subs.pop(str(chat_id), None) is None:
        return False
    _save_subs(subs)
    return True


def _alert_kb(daily=False):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "🌅 Daily summary " + ("✅ ON" if daily else "OFF"),
            callback_data="weather:daily"),
        InlineKeyboardButton("📍 Change location",
                             callback_data="weather:change"),
    ], [
        InlineKeyboardButton("🔕 Turn off alerts",
                             callback_data="weather:off"),
    ]])


def _confirm_text(sub):
    p = sub["place"]
    return (f"⚠️ <b>Weather Alert ON</b>\n\n"
            f"📍 Location: <b>{html.escape(p['name'])}, "
            f"{html.escape(p['country'])}</b>\n\n"
            "গুরুত্বপূর্ণ আবহাওয়ার আপডেট নিজে থেকেই পাঠাবো — "
            "বজ্রঝড়, ভারী বৃষ্টি, ঝোড়ো হাওয়া, heatwave আর "
            "বৃষ্টি আসার আগাম খবর।\n"
            "I'll proactively send important updates: thunderstorms, "
            "heavy rain, strong wind, heatwaves and rain soon.")


async def _restore_bar(message):
    if message.chat.type != "private":
        return
    try:
        from extensions.webapp import (location_keyboard_shown,
                                       restore_app_bar)
        if location_keyboard_shown(message.chat.id):
            await restore_app_bar(message.get_bot(),
                                  message.chat.id, force=True)
    except Exception:
        pass


async def _ask_location(message, sid=None):
    rows = []
    if sid and sid in _WEATHER:
        name = _WEATHER[sid]["place"].get("name") or "this city"
        rows.append([InlineKeyboardButton(
            f"📍 Use {name}", callback_data=f"weather:use:{sid}")])
    rows.append([InlineKeyboardButton("❌ Cancel",
                                      callback_data="weather:cancel")])
    await message.reply_text(
        "⚠️ <b>Weather Alert</b>\n\n"
        "তোমার location লিখে পাঠাও — যেমন <code>Dhaka</code>, "
        "<code>Chattogram</code>, <code>Khulna</code>।\n"
        "Type your city name, or share your Telegram location 📍",
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))
    if message.chat.type != "private":
        return
    try:
        await message.reply_text(
            "👇 Location share করতে চাইলে এই button টা চাপো",
            reply_markup=ReplyKeyboardMarkup(
                [[KeyboardButton("📍 Share my location",
                                 request_location=True)]],
                resize_keyboard=True, one_time_keyboard=True))
        from extensions.webapp import mark_location_keyboard
        mark_location_keyboard(message.chat.id)
    except Exception:
        pass


def _reverse_name(lat, lon):
    try:
        r = requests.get(
            "https://api.bigdatacloud.net/data/reverse-geocode-client",
            params={"latitude": lat, "longitude": lon,
                    "localityLanguage": "en"}, timeout=10)
        d = r.json()
        name = d.get("city") or d.get("locality") or ""
        if name:
            return name, d.get("countryName") or ""
    except Exception:
        pass
    return "Your location", ""


async def subscribe_place(message, chat_id, place):
    await asyncio.to_thread(remember_place, chat_id, place)
    await _finish_subscribe(message, chat_id, place)


async def handle_start_payload(update, context, payload):
    try:
        _tag, lat, lon = payload.split("_", 2)
        lat = float(lat) if "." in lat else int(lat) / 10000
        lon = float(lon) if "." in lon else int(lon) / 10000
        assert -90 <= lat <= 90 and -180 <= lon <= 180
    except Exception:
        await update.message.reply_text("⚠️ That weather link didn't look right 🙂")
        return
    name, country = await asyncio.to_thread(_reverse_name, lat, lon)
    await subscribe_place(update.message, update.effective_chat.id, {
        "name": name, "country": country, "latitude": lat,
        "longitude": lon, "timezone": "auto"})


async def _finish_subscribe(message, chat_id, place):
    sub = await asyncio.to_thread(_subscribe, chat_id, place)
    _ensure_alert_loop()
    await message.reply_text(
        _confirm_text(sub), parse_mode="HTML",
        reply_markup=_alert_kb(sub.get("daily")))
    await _restore_bar(message)


async def _subscribe_city(message, chat_id, text):
    city, country = _parse_place(text.split())
    p = await Progress.send(
        message, "⚠️ <b>Weather Alert</b>",
        f"Looking up {html.escape(city)}…")
    try:
        place = await asyncio.to_thread(_geocode, city, country)
    except Exception:
        place = None
    if not place:
        await p.fail(
            f"❌ Location খুঁজে পেলাম না: {html.escape(text)}\n"
            "আবার লিখো — যেমন <code>Dhaka</code> বা "
            "<code>London UK</code>")
        return False
    await p.finish()
    await _finish_subscribe(message, chat_id, place)
    return True


async def pending_handler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if not msg or not update.effective_user:
        return
    key = (msg.chat.id, update.effective_user.id)
    exp = _PENDING.get(key)
    if not exp or not isinstance(exp, (int, float)) \
            or exp < time.time():
        if key in _PENDING:
            _PENDING.pop(key, None)
        return
    if msg.location:
        _PENDING.pop(key, None)
        lat, lon = msg.location.latitude, msg.location.longitude
        p = await Progress.send(msg, "⚠️ <b>Weather Alert</b>",
                                "Finding your location…")
        try:
            name, country = await asyncio.to_thread(
                _reverse_name, lat, lon)
        finally:
            await p.finish()
        await _finish_subscribe(msg, msg.chat.id, {
            "name": name, "country": country, "latitude": lat,
            "longitude": lon, "timezone": "auto"})
        raise ApplicationHandlerStop
    text = (msg.text or "").strip()
    if text and not text.startswith("/"):
        if await _subscribe_city(msg, msg.chat.id, text):
            _PENDING.pop(key, None)
        raise ApplicationHandlerStop


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _evaluate_alerts(data):
    cur = _as_dict(data.get("current"))
    daily = _as_dict(data.get("daily"))
    hourly = _as_dict(data.get("hourly"))
    alerts = []
    codes = [cur.get("weather_code")]
    _times = _as_list(hourly.get("time"))
    _cur_t = str(cur.get("time") or "")
    _start = next((i for i, t in enumerate(_times)
                   if str(t) >= _cur_t[:13]), 0) if _cur_t else 0
    h_codes = _as_list(hourly.get("weather_code"))[_start:_start + 12]
    codes += h_codes
    temp = _num(cur.get("temperature_2m"))
    gust = max([g for g in [_num(cur.get("wind_gusts_10m"))]
                + [_num(x) for x in _as_list(daily.get("wind_gusts_10m_max"))[:2]]
                if g is not None], default=None)
    rain_day = max([x for x in [_num(v) for v in
                    _as_list(daily.get("precipitation_sum"))[:2]]
                    if x is not None], default=None)
    tmax = max([x for x in [_num(v) for v in
                _as_list(daily.get("temperature_2m_max"))[:2]]
                if x is not None], default=None)
    tmin = min([x for x in [_num(v) for v in
                _as_list(daily.get("temperature_2m_min"))[:2]]
                if x is not None], default=None)
    if any(c in (95, 96, 99) for c in codes):
        alerts.append(("storm", "⛈️ Thunderstorm / বজ্রঝড়",
                       "বজ্রসহ ঝড়ের সম্ভাবনা আছে।",
                       "বাইরে থাকলে নিরাপদ জায়গায় যাও, গাছ/খোলা জায়গা এড়াও।"))
    if any(c in (65, 82) for c in codes) or (rain_day or 0) >= 30:
        alerts.append(("heavy_rain", "🌧️ Heavy rain / ভারী বৃষ্টি",
                       f"ভারী বৃষ্টি হতে পারে ({_fmt_num(rain_day, 0)} mm পর্যন্ত)।",
                       "জলাবদ্ধতা হতে পারে — ছাতা নাও, সাবধানে চলো।"))
    if gust is not None and gust >= 60:
        alerts.append(("wind", "💨 Strong wind / ঝোড়ো হাওয়া",
                       f"ঝোড়ো হাওয়া {_fmt_num(gust, 0)} km/h পর্যন্ত।",
                       "হালকা জিনিস বেঁধে রাখো, বাইরে সাবধান।"))
    if (tmax or 0) >= 38 or (temp or 0) >= 38:
        alerts.append(("heat", "🥵 Heatwave / তাপপ্রবাহ",
                       f"তাপমাত্রা {_fmt_num(max(tmax or 0, temp or 0), 0)}°C পর্যন্ত উঠতে পারে।",
                       "প্রচুর পানি খাও, রোদ এড়িয়ে চলো।"))
    if tmin is not None and tmin <= 10:
        alerts.append(("cold", "🥶 Cold wave / শৈত্যপ্রবাহ",
                       f"তাপমাত্রা {_fmt_num(tmin, 0)}°C পর্যন্ত নামতে পারে।",
                       "গরম কাপড় পরো, বয়স্কদের খেয়াল রাখো।"))
    if any(c in (45, 48) for c in codes):
        alerts.append(("fog", "🌫️ Dense fog / ঘন কুয়াশা",
                       "ঘন কুয়াশা থাকতে পারে।",
                       "রাস্তায় ধীরে চলো, headlight জ্বালাও।"))
    probs = [_num(x) for x in _as_list(
        hourly.get("precipitation_probability"))[_start:_start + 4]]
    if cur.get("weather_code") not in (51, 53, 55, 61, 63, 65, 80, 81, 82, 95, 96, 99) \
            and any((p or 0) >= 70 for p in probs):
        alerts.append(("rain_soon", "☂️ Rain soon / বৃষ্টি আসছে",
                       "আগামী কয়েক ঘণ্টায় বৃষ্টির সম্ভাবনা বেশি।",
                       "বের হলে ছাতা নিয়ে যাও।"))
    return alerts


def _alert_text(place, data, alert):
    _key, title, detail, advice = alert
    cur = _as_dict(data.get("current"))
    desc, _s, emoji = _wmo(cur.get("weather_code"))
    return (f"⚠️ <b>Weather Alert — {html.escape(place['name'])}, "
            f"{html.escape(place['country'])}</b>\n\n"
            f"{title}\n{detail}\n\n"
            f"{emoji} Now: <code>{_fmt_num(cur.get('temperature_2m'), 0)}°C</code> "
            f"— {html.escape(desc)}\n"
            f"💡 {advice}")


def _daily_text(place, data):
    cur = _as_dict(data.get("current"))
    daily = _as_dict(data.get("daily"))
    desc, _s, emoji = _wmo(cur.get("weather_code"))
    hi = _fmt_num((_as_list(daily.get("temperature_2m_max")) or [None])[0], 0)
    lo = _fmt_num((_as_list(daily.get("temperature_2m_min")) or [None])[0], 0)
    pp = _fmt_num((_as_list(daily.get("precipitation_probability_max"))
                   or [None])[0], 0)
    return (f"🌅 <b>Good morning — {html.escape(place['name'])}</b>\n\n"
            f"{emoji} <code>{_fmt_num(cur.get('temperature_2m'), 0)}°C</code> "
            f"— {html.escape(desc)}\n"
            f"High <code>{hi}°</code> · Low <code>{lo}°</code> · "
            f"Rain chance <code>{pp}%</code>")


async def _check_alerts(bot, boot=False):
    subs = _load_subs()
    if not subs:
        return
    now = time.time()
    changed = False
    _place_data = {}
    for chat_key, sub in list(subs.items()):
        place = sub["place"]
        _pk = (place.get("latitude"), place.get("longitude"),
               place.get("timezone"))
        try:
            if _pk in _place_data:
                data = _place_data[_pk]
            else:
                data = await asyncio.to_thread(
                    _fetch_weather, place["latitude"],
                    place["longitude"],
                    place.get("timezone") or "auto", 3)
                _place_data[_pk] = data
        except Exception as e:
            logger.warning("weather alert fetch failed %s: %s", chat_key, e)
            continue
        try:
            tz = ZoneInfo(place.get("timezone") or "Asia/Dhaka")
        except Exception:
            tz = ZoneInfo("Asia/Dhaka")
        local = datetime.now(tz)
        if not isinstance(sub.get("sent"), dict):
            sub["sent"] = {}
        sent = sub["sent"]
        for alert in _evaluate_alerts(data):
            key = alert[0]
            cooldown = 6 * 3600 if key == "rain_soon" else _COOLDOWN
            _sent_at = sent.get(key)
            if not isinstance(_sent_at, (int, float)):
                _sent_at = 0
            if now - _sent_at < cooldown:
                continue
            if key in ("fog", "rain_soon", "cold") \
                    and (local.hour >= 23 or local.hour < 6):
                continue
            text = _alert_text(place, data, alert)
            kb = _alert_kb(sub.get("daily"))
            try:
                if boot and queue_catchup(
                        bot, int(chat_key),
                        offline_label() + "\n\n" + text,
                        buttons=[kb.inline_keyboard[0]]):
                    pass
                else:
                    await bot.send_message(
                        int(chat_key), text, parse_mode="HTML",
                        reply_markup=kb)
                sent[key] = now
                changed = True
            except Exception as e:
                logger.warning("weather alert send failed %s: %s", chat_key, e)
        if sub.get("daily") and 7 <= local.hour < 12 \
                and sub.get("last_daily") != local.strftime("%Y-%m-%d"):
            text = _daily_text(place, data)
            sched = local.replace(hour=7, minute=0, second=0,
                                  microsecond=0).timestamp()
            try:
                if boot and missed_during_offline(sched) and \
                        queue_catchup(
                            bot, int(chat_key),
                            offline_label(sched) + "\n\n" + text,
                            buttons=[_alert_kb(True)
                                     .inline_keyboard[0]],
                            scheduled_ts=sched):
                    pass
                else:
                    await bot.send_message(
                        int(chat_key), text, parse_mode="HTML",
                        reply_markup=_alert_kb(True))
                sub["last_daily"] = local.strftime("%Y-%m-%d")
                changed = True
            except Exception:
                pass
    if changed:
        await asyncio.to_thread(_save_subs, subs)


async def _expire_pending(bot):
    now = time.time()
    for key, exp in list(_PENDING.items()):
        if isinstance(exp, (int, float)) and exp < now:
            dict.pop(_PENDING, key, None)
            _PENDING.save()
            if not missed_during_offline(exp):
                continue
            try:
                await bot.send_message(
                    key[0],
                    "⚠️ Weather Alert setup expired while I was "
                    "off — send /weather and tap ⚠️ Weather "
                    "Alerts to set it up again 🙂")
            except Exception:
                pass


async def _alert_loop(bot):
    boot = True
    while True:
        try:
            if boot:
                await _expire_pending(bot)
            await _check_alerts(bot, boot=boot)
        except Exception as e:
            logger.warning("weather alert loop error: %s", e)
        boot = False
        await asyncio.sleep(_CHECK_EVERY)


def _ensure_alert_loop():
    global _alert_task
    if _APP is None:
        return
    if _alert_task is None or _alert_task.done():
        try:
            _alert_task = _APP.create_task(_alert_loop(_APP.bot))
        except RuntimeError:
            pass
