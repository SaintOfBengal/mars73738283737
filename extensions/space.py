import asyncio
import html
import io
import random
import time
from datetime import datetime, timezone
from urllib.parse import quote

import requests
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from extensions.common import Progress, render_card

ISS_NOW_URL = "http://api.open-notify.org/iss-now.json"
ASTROS_URL = "http://api.open-notify.org/astros.json"
APOD_URL = "https://api.nasa.gov/planetary/apod?api_key=DEMO_KEY"

SPACE_FACTS = [
    "🪐 A day on Venus is longer than a year on Venus — it takes "
    "243 Earth days to rotate once, but only 225 Earth days to orbit "
    "the Sun.",
    "🌌 There are more stars in the universe than grains of sand on "
    "all of Earth's beaches combined.",
    "👣 The footprints left by Apollo astronauts on the Moon will "
    "probably last 100 million years — there is no wind or water to "
    "erase them.",
    "🛰️ The International Space Station travels at about 28,000 "
    "km/h — it orbits Earth once every 90 minutes, so astronauts see "
    "16 sunrises and sunsets every day.",
    "🌑 The Moon is drifting away from Earth by about 3.8 cm every "
    "year.",
    "☀️ The Sun holds 99.86% of all the mass in our solar system. "
    "About 1.3 million Earths could fit inside it.",
    "🪐 Saturn would float in water — it is the only planet in our "
    "solar system less dense than water.",
    "💎 It rains diamonds on Neptune and Uranus — the extreme "
    "pressure turns carbon into solid diamonds deep inside.",
    "🌠 A neutron star is so dense that one teaspoon of it would "
    "weigh about a billion tonnes.",
    "🚀 Space is completely silent — there is no air to carry sound, "
    "so explosions and collisions make no noise at all.",
    "🌡️ The hottest planet is not Mercury but Venus — its thick "
    "atmosphere traps heat, reaching about 465°C.",
    "🛸 The first living creatures in space were fruit flies, sent up "
    "by the USA in 1947 — before any human or dog.",
    "🌍 Earth is the only known planet with life — and the only one "
    "not named after a god.",
    "🔭 Light from the Sun takes about 8 minutes and 20 seconds to "
    "reach Earth. When you look at the Sun, you see it as it was "
    "8 minutes ago.",
    "🌌 The largest known star, UY Scuti, is so big that about "
    "5 billion Suns could fit inside it.",
]


_JSON_CACHE = {}


def _get_json(url, timeout=15):
    ttl = 3600 if "apod" in url else 60
    hit = _JSON_CACHE.get(url)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    r = requests.get(url, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"API returned {r.status_code}")
    if len(r.content) > 2 * 1024 * 1024:
        raise RuntimeError("API returned an unexpectedly large response")
    data = r.json()
    if not isinstance(data, dict):
        raise RuntimeError("API returned an unexpected response")
    _JSON_CACHE[url] = (time.time(), data)
    return data


def _dhaka_time(ts):
    if not isinstance(ts, (int, float)):
        return "unknown"
    try:
        from zoneinfo import ZoneInfo
        return datetime.fromtimestamp(
            ts, tz=timezone.utc).astimezone(
                ZoneInfo("Asia/Dhaka")).strftime("%d %b %Y, %H:%M")
    except Exception:
        return datetime.fromtimestamp(
            ts, tz=timezone.utc).strftime("%d %b %Y, %H:%M UTC")


def _menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🛰️ ISS Now", callback_data="sp:iss"),
         InlineKeyboardButton("👨‍🚀 People in Space",
                              callback_data="sp:people")],
        [InlineKeyboardButton("🌌 Astronomy Picture",
                              callback_data="sp:apod")],
        [InlineKeyboardButton("💡 Space Fact", callback_data="sp:fact")],
    ])


def _back_kb(refresh="sp:apod"):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔄 Refresh", callback_data=refresh)],
        [InlineKeyboardButton("« Back", callback_data="sp:menu")],
    ])


async def _safe_edit(q, text, reply_markup=None):
    try:
        await q.edit_message_text(text, parse_mode="HTML",
                                  reply_markup=reply_markup)
    except Exception:
        pass


async def _show(q, bot, text, kb, png=None):
    msg = q.message
    chat_id = msg.chat_id if msg else None
    if png:
        cap = (text if len(text) <= 1000
               else text[:960].rsplit("\n", 1)[0] + "…")
        try:
            await q.edit_message_media(
                InputMediaPhoto(io.BytesIO(png), caption=cap,
                                parse_mode="HTML"),
                reply_markup=kb)
            return
        except Exception as e:
            if "not modified" in str(e).lower():
                return
        try:
            await bot.send_photo(chat_id, io.BytesIO(png),
                                 caption=cap, parse_mode="HTML",
                                 reply_markup=kb)
            try:
                await msg.delete()
            except Exception:
                pass
            return
        except Exception:
            pass
    if msg is not None and msg.photo:
        try:
            cap = (text if len(text) <= 1000
                   else text[:960].rsplit("\n", 1)[0] + "…")
            await q.edit_message_caption(
                caption=cap, parse_mode="HTML", reply_markup=kb)
            return
        except Exception as e:
            if "not modified" in str(e).lower():
                return
        try:
            await bot.send_message(chat_id, text, parse_mode="HTML",
                                   reply_markup=kb)
            try:
                await msg.delete()
            except Exception:
                pass
            return
        except Exception:
            pass
    await _safe_edit(q, text, reply_markup=kb)


async def space_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "🚀 <b>Science &amp; Space</b>\n\n"
        "Track the ISS, see who is in space right now, and explore "
        "the universe — no keys needed.",
        parse_mode="HTML", reply_markup=_menu_kb())


async def _progress(q, title, info=""):
    if q.message is None:
        return None
    try:
        return await Progress.send(q.message, title, info)
    except Exception:
        return None


async def _show_iss(q, bot):
    p = await _progress(q, "🛰️ <b>ISS — live position</b>",
                        "Fetching current position…")
    png = None
    try:
        d = await asyncio.to_thread(_get_json, ISS_NOW_URL)
        pos = d.get("iss_position")
        if not isinstance(pos, dict):
            pos = {}
        try:
            lat = float(pos.get("latitude"))
            lon = float(pos.get("longitude"))
            if not (-90 <= lat <= 90 and -180 <= lon <= 180):
                raise ValueError
        except (TypeError, ValueError):
            lat = lon = "?"
        ts = d.get("timestamp")
        when = _dhaka_time(ts) if ts else "unknown"
        text = (
            "🛰️ <b>ISS — live position</b>\n\n"
            f"📍 Latitude: <code>{html.escape(str(lat))}</code>\n"
            f"📍 Longitude: <code>{html.escape(str(lon))}</code>\n"
            f"🕒 Updated: {html.escape(when)} (Dhaka)\n\n"
            f"🗺️ <a href=\"https://maps.google.com/?q="
            f"{quote(str(lat), safe='')},{quote(str(lon), safe='')}\">"
            "See it on the map</a>\n\n"
            "<i>The ISS orbits Earth every ~90 minutes at 28,000 km/h.</i>"
        )
        png = await asyncio.to_thread(
            render_card, "ISS — Live Position",
            subtitle="International Space Station",
            rows=[("Latitude", str(lat)), ("Longitude", str(lon)),
                  ("Altitude", "~408 km"),
                  ("Velocity", "28,000 km/h"),
                  ("Orbit period", "~90 minutes"),
                  ("Updated (Dhaka)", when)],
            badge="LIVE", accent=(56, 189, 248))
    except Exception as e:
        text = (f"❌ Couldn't load the ISS position right now: {html.escape(str(e))}\n"
                "Try again in a moment.")
    if p:
        await p.finish()
    await _show(
        q, bot, text,
        InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Refresh",
                                  callback_data="sp:iss")],
            [InlineKeyboardButton("« Back", callback_data="sp:menu")],
        ]), png)


async def _show_people(q, bot):
    p = await _progress(q, "👨‍🚀 <b>People in Space</b>",
                        "Fetching who's up there…")
    png = None
    try:
        d = await asyncio.to_thread(_get_json, ASTROS_URL)
        raw_people = d.get("people")
        people = ([p for p in raw_people if isinstance(p, dict)]
                  if isinstance(raw_people, list) else [])
        n = d.get("number")
        if not isinstance(n, int):
            n = len(people)
        parts = [f"👨‍🚀 <b>People in Space — {n} right now</b>", ""]
        for p in people[:30]:
            name = html.escape(str(p.get("name", "?"))[:60])
            craft = html.escape(str(p.get("craft", "?"))[:40])
            parts.append(f"<b>{name}</b> — {craft}")
        if not people:
            parts.append("<i>No data right now.</i>")
        text = "\n".join(parts)
        rows = [(str(p.get("craft", "?"))[:24],
                 str(p.get("name", "?"))[:34])
                for p in people[:8]]
        png = await asyncio.to_thread(
            render_card, "People in Space",
            subtitle="Humans off Earth right now", rows=rows,
            badge="LIVE", accent=(56, 189, 248),
            big_value=str(n), big_label="in space now")
    except Exception as e:
        text = (f"❌ Couldn't load who's in space right now: {html.escape(str(e))}\n"
                "Try again in a moment.")
    if p:
        await p.finish()
    await _show(
        q, bot, text,
        InlineKeyboardMarkup([
            [InlineKeyboardButton("🔄 Refresh",
                                  callback_data="sp:people")],
            [InlineKeyboardButton("« Back", callback_data="sp:menu")],
        ]), png)


async def _show_apod(q, bot):
    p = await _progress(
        q, "🌌 <b>Astronomy Picture of the Day</b>",
        "Fetching today's picture from NASA…")
    try:
        d = await asyncio.to_thread(_get_json, APOD_URL)
    except Exception as e:
        if p:
            await p.finish()
        await _show(
            q, bot,
            "🌌 <b>Astronomy Picture of the Day</b>\n\n"
            f"❌ Couldn't load it right now: {html.escape(str(e))}\n"
            "The NASA demo key is rate-limited (~30/hour) — "
            "try again in a bit.",
            _back_kb())
        return
    title = html.escape(str(d.get("title", "Astronomy Picture")))
    expl = str(d.get("explanation", "") or "")
    # Photo captions cap at 1024 chars — leave room for the title.
    budget = max(200, 950 - len(str(d.get("title", ""))))
    if len(expl) > budget:
        expl = expl[:budget].rsplit(" ", 1)[0] + "…"
    expl = html.escape(expl)
    media_type = str(d.get("media_type") or "image").lower()
    url = d.get("url") or d.get("hdurl") or ""
    if not isinstance(url, str) or not url.startswith("https://"):
        url = ""
    if media_type == "video" or not url:
        # A video (or no image) — show the title + link instead.
        if p:
            await p.finish()
        await _show(
            q, bot,
            f"🌌 <b>{title}</b>\n\n"
            f"{expl}\n\n"
            f"▶️ <a href=\"{html.escape(url, quote=True)}\">Watch today's video</a>"
            if url else
            f"🌌 <b>{title}</b>\n\n{expl}",
            _back_kb())
        return
    caption = f"🌌 <b>{title}</b>\n\n{expl}"
    try:
        await q.message.reply_photo(
            photo=url, caption=caption, parse_mode="HTML",
            reply_markup=_menu_kb(),
            read_timeout=60, write_timeout=120,
            connect_timeout=30, pool_timeout=30)
        await _show(
            q, bot,
            "🌌 <b>Astronomy Picture of the Day</b>\n\n"
            "<i>Sent above 👆 — tap a button for more.</i>",
            _menu_kb())
        if p:
            await p.finish()
    except Exception:
        # Photo send failed (bad URL etc.) — fall back to a link.
        if p:
            await p.finish()
        await _show(
            q, bot,
            f"🌌 <b>{title}</b>\n\n"
            f"{expl}\n\n"
            f"🖼️ <a href=\"{html.escape(url, quote=True)}\">View today's picture</a>",
            _back_kb())


async def _show_fact(q, bot):
    fact = random.choice(SPACE_FACTS)
    try:
        png = await asyncio.to_thread(
            render_card, "Space Fact", subtitle="Did you know?",
            rows=[("Fact", fact[:64] + ("…" if len(fact) > 64 else ""))],
            badge="SPACE", accent=(167, 139, 250))
    except Exception:
        png = None
    await _show(
        q, bot,
        f"💡 <b>Space Fact</b>\n\n{html.escape(fact)}\n\n"
        "<i>Tap 💡 Space Fact again for another one.</i>",
        InlineKeyboardMarkup([
            [InlineKeyboardButton("💡 Another Fact",
                                  callback_data="sp:fact")],
            [InlineKeyboardButton("« Back", callback_data="sp:menu")],
        ]), png)


async def space_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    try:
        await q.answer()
    except Exception:
        pass
    bot = context.bot
    if data in ("sp:menu", "sp:refresh"):
        try:
            await _show(
                q, bot,
                "🚀 <b>Science &amp; Space</b>\n\n"
                "Track the ISS, see who is in space right now, and "
                "explore the universe — no keys needed.",
                _menu_kb())
        except Exception:
            pass
        return
    if data == "sp:iss":
        await _show_iss(q, bot)
        return
    if data == "sp:people":
        await _show_people(q, bot)
        return
    if data == "sp:apod":
        await _show_apod(q, bot)
        return
    if data == "sp:fact":
        await _show_fact(q, bot)
        return


def register(app):
    app.add_handler(CommandHandler("space", space_cmd))
    app.add_handler(CallbackQueryHandler(
        space_callback, pattern="^sp:"))
