import asyncio
import hashlib
import copy
import html
import logging
import os
import time
from pathlib import Path
from urllib.parse import quote
from datetime import datetime, timezone

import requests
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup, Update,
                      WebAppInfo)
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from extensions.common import (Progress, backup_corrupt_state, low_resource,
                               load_json_state, missed_during_offline,
                               offline_label, queue_catchup,
                               save_json_state, truncate_html)

UA = {"User-Agent": "MarsAiAssistant/1.0 (Telegram bot)"}
logger = logging.getLogger(__name__)

STORES = {
    1: "Steam", 2: "GamersGate", 3: "GreenManGaming", 7: "GOG",
    13: "Uplay", 15: "Fanatical", 21: "WinGameStore", 23: "GameBillet",
    25: "Epic Games", 27: "Gamesplanet", 30: "IndieGala",
    32: "AllYouPlay", 35: "DreamGame",
}

EPIC_FREE_URL = (
    "https://store-site-backend-static.ak.epicgames.com/freeGamesPromotions"
    "?locale=en-US&country=US&allowCountries=US"
)
EPIC_FREE_PAGE = "https://store.epicgames.com/en-US/free-games"
CS_DEALS = "https://www.cheapshark.com/api/1.0/deals"
CS_GAMES = "https://www.cheapshark.com/api/1.0/games"
F2P_URL = "https://www.freetogame.com/api/games"


def _get(url, params=None):
    r = requests.get(url, params=params, headers=UA, timeout=15,
                     stream=True)
    try:
        chunks, total = [], 0
        for chunk in r.iter_content(65536):
            chunks.append(chunk)
            total += len(chunk)
            if total > 5 * 1024 * 1024:
                raise ValueError("response too large")
        r._content = b"".join(chunks)
    finally:
        r.close()
    return r


def _parse_iso(s):
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00"))
    except Exception:
        return None


def _time_left(end_dt):
    if not end_dt:
        return ""
    secs = int((end_dt - datetime.now(timezone.utc)).total_seconds())
    if secs <= 0:
        return "ended"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"{days}d {hours}h left"
    if hours > 0:
        return f"{hours}h {mins}m left"
    return f"{mins}m left"


def _time_until(start_dt):
    if not start_dt:
        return ""
    secs = int((start_dt - datetime.now(timezone.utc)).total_seconds())
    if secs <= 0:
        return "starts soon"
    days, rem = divmod(secs, 86400)
    hours, rem = divmod(rem, 3600)
    mins = rem // 60
    if days > 0:
        return f"starts in {days}d {hours}h"
    if hours > 0:
        return f"starts in {hours}h {mins}m"
    return f"starts in {mins}m"


def _cache_bust(url):
    if not url:
        return url
    base, hash_sep, frag = url.partition("#")
    if "v=" in base:
        return url
    sep = "&" if "?" in base else "?"
    version = datetime.now().strftime("%Y%m%d%H")
    return f"{base}{sep}v={version}{hash_sep}{frag}"


def _webapp_url():
    try:
        from extensions.menu import _webapp_url as _menu_url
        return _menu_url()
    except Exception:
        url = (os.environ.get("WEBAPP_URL") or "").strip()
        return _cache_bust(url) if url.startswith("https://") else ""


def _play_rows():
    base = _webapp_url()
    if not base:
        return []
    sep = "&" if "?" in base else "?"
    return [
        [InlineKeyboardButton(
            "🐍 Play Snake",
            web_app=WebAppInfo(url=f"{base}{sep}game=snake#games/snake")),
         InlineKeyboardButton(
            "🎲 Play Ludo-Chase",
            web_app=WebAppInfo(url=f"{base}{sep}game=ludo#games/ludo"))],
        [InlineKeyboardButton(
            "🔢 Play 2048",
            web_app=WebAppInfo(url=f"{base}{sep}game=2048#games/2048")),
         InlineKeyboardButton(
            "🏎️ Play Road Rush",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=road-rush#games/road-rush"))],
        [InlineKeyboardButton(
            "🧱 Play Brick Breaker",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=brick-breaker#games/brick-breaker")),
         InlineKeyboardButton(
            "🐦 Play Flappy Mars",
            web_app=WebAppInfo(url=f"{base}{sep}game=flappy#games/flappy"))],
        [InlineKeyboardButton(
            "🧠 Play Memory Match",
            web_app=WebAppInfo(url=f"{base}{sep}game=memory#games/memory")),
         InlineKeyboardButton(
            "🦄 Play Unicorn Dash",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=unicorn-dash#games/unicorn-dash"))],
        [InlineKeyboardButton(
            "🥊 Play Street Brawl",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=street-brawl#games/street-brawl")),
         InlineKeyboardButton(
            "🟨 Play Geo Dash",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=geo-dash#games/geo-dash"))],
        [InlineKeyboardButton(
            "🚙 Play Hill Climb",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=hill-climb#games/hill-climb")),
         InlineKeyboardButton(
            "🦈 Play Hungry Shark",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=hungry-shark#games/hungry-shark"))],
        [InlineKeyboardButton(
            "🎸 Play Guitar Mars",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=guitar-mars#games/guitar-mars")),
         InlineKeyboardButton(
            "🕳️ Play Falling Mars",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=falling-mars#games/falling-mars"))],
        [InlineKeyboardButton(
            "🐵 Play Monkey Boxing",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=monkey-boxing#games/monkey-boxing")),
         InlineKeyboardButton(
            "🪖 Play Doodle Army",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=doodle-army#games/doodle-army"))],
        [InlineKeyboardButton(
            "⛏️ Play BlockCraft 2D",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=blockcraft#games/blockcraft")),
         InlineKeyboardButton(
            "🏎️ Play Road Trip",
            web_app=WebAppInfo(
                url=f"{base}{sep}game=road-trip#games/road-trip"))],
    ]


def _games_kb(private=True):
    rows = _play_rows() if private else []
    return InlineKeyboardMarkup(rows) if rows else None


def _deals_kb(chat_id=None):
    watching = bool(chat_id) and _is_watching(chat_id)
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🔥 Top Deals", callback_data="game:top"),
         InlineKeyboardButton("🆓 Free Games", callback_data="game:free")],
        [InlineKeyboardButton("🎮 Epic Free Games", callback_data="game:epic"),
         InlineKeyboardButton("💰 Steam Free", callback_data="game:steamfree")],
        [InlineKeyboardButton("🔍 Search a Game", callback_data="game:search")],
        [InlineKeyboardButton(
            "🔔 Free Game Alerts: ON ✅" if watching
            else "🔔 Free Game Alerts: OFF",
            callback_data="game:watch")],
    ])


def _back_kb(refresh=None):
    row = []
    if refresh:
        row.append(InlineKeyboardButton("🔄 Refresh", callback_data=refresh))
    row.append(InlineKeyboardButton("« Back", callback_data="game:menu"))
    return InlineKeyboardMarkup([row])


def _games_text(private=True):
    text = (
        "🎮 <b>Games</b>\n\n"
        "Play right inside MarsAi — no download, no waiting.\n\n"
        "🐍 <b>Snake</b> — swipe, eat, grow.\n"
        "🎲 <b>Ludo-Chase</b> — you vs 3 AI opponents.\n"
        "🔢 <b>2048</b> — swipe and merge to 2048.\n"
        "🏎️ <b>Road Rush</b> — old classic arcade racer.\n"
        "🧱 <b>Brick Breaker</b> — smash every brick.\n"
        "🐦 <b>Flappy Mars</b> — tap, flap, dodge the pipes.\n"
        "🧠 <b>Memory Match</b> — find all 8 pairs.\n"
        "🦄 <b>Unicorn Dash</b> — floating islands, coin arcs, challenges.\n"
        "🥊 <b>Street Brawl</b> — 16-bit beat-'em-up, combos + boss fight.\n"
        "🟨 <b>Geo Dash</b> — rhythm cube, spikes, pads, 100% run.\n"
        "🚙 <b>Hill Climb Mars</b> — physics hills, flips, fuel cans.\n"
        "🦈 <b>Hungry Shark</b> — eat, grow to MEGA, dodge predators.\n"
        "🎸 <b>Guitar Mars</b> — rhythm highway, tap lanes on the beat.\n"
        "🕳️ <b>Falling Mars</b> — dodge saws and lasers down the shaft.\n"
        "🐵 <b>Monkey Boxing</b> — jab, hook, block, KO the champions.\n"
        "🪖 <b>Doodle Army Mars</b> — notebook shooter, grenades, mini tank.\n"
        "⛏️ <b>BlockCraft 2D</b> — mine, build, survive the night.\n"
        "🏎️ <b>Road Trip Mars</b> — sunset highway, nitro, checkpoints."
    )
    if not private:
        text += ("\n\n<i>Play buttons work in private chat — "
                 "open MarsAi there and send /games.</i>")
    return text


def _deals_text():
    return (
        "🔥 <b>Game Deals &amp; Free Games</b>\n\n"
        "Top deals, Epic freebies and Free Game Alerts.\n\n"
        "🔥 <b>Top Deals</b> — best discounts right now.\n"
        "🆓 <b>Free Games</b> — free across Epic, Steam &amp; more.\n"
        "🎮 <b>Epic Free Games</b> — this week's free games.\n"
        "💰 <b>Steam Free</b> — free to keep, limited time.\n\n"
        "<i>Tip: /deal &lt;game&gt; searches deals for any game.</i>"
    )


async def _safe_edit(query, text, reply_markup=None):
    text = truncate_html(text, 4000)
    try:
        await query.edit_message_text(text, reply_markup=reply_markup,
                                      parse_mode="HTML",
                                      disable_web_page_preview=True)
        return True
    except Exception as e:
        low = str(e).lower()
        if "message is not modified" in low:
            return True
        if not any(x in low for x in (
                "message to edit not found", "message can't be edited",
                "message_id_invalid", "there is no text in the message")):
            logger.warning("games edit failed: %s", e)
            return False
        logger.debug("games edit gone, sending fresh: %s", e)
    try:
        chat_id = query.message.chat_id if query.message else None
        if chat_id is None:
            return False
        await query.bot.send_message(chat_id, text, reply_markup=reply_markup,
                                     parse_mode="HTML",
                                     disable_web_page_preview=True)
        return True
    except Exception:
        return False


def _json_list(r):
    data = r.json()
    if not isinstance(data, list):
        return []
    return [x for x in data if isinstance(x, dict)]


def _top_deals():
    r = _get(CS_DEALS, params={"sortBy": "DealRating", "pageSize": 8})
    r.raise_for_status()
    return _json_list(r)


def _free_steam():
    r = _get(CS_DEALS, params={"storeID": 1, "upperPrice": 0, "pageSize": 8})
    r.raise_for_status()
    return _json_list(r)


def _search_games(title):
    r = _get(CS_GAMES, params={"title": title, "limit": 8})
    r.raise_for_status()
    return _json_list(r)


def _epic_free():
    r = _get(EPIC_FREE_URL)
    r.raise_for_status()
    data = r.json()
    if not isinstance(data, dict):
        data = {}
    els = (((data.get("data") or {}).get("Catalog") or {})
           .get("searchStore") or {}).get("elements") or []
    if not isinstance(els, list):
        els = []
    current, upcoming = [], []
    for e in els:
        if not isinstance(e, dict):
            continue
        title = str(e.get("title") or "Unknown")[:150]
        slug = None
        mappings = (e.get("catalogNs") or {}).get("mappings") or []
        if mappings and isinstance(mappings[0], dict):
            slug = mappings[0].get("pageSlug")
        prom = e.get("promotions") or {}
        for bucket, out in (("promotionalOffers", current),
                            ("upcomingPromotionalOffers", upcoming)):
            offers = prom.get(bucket) or []
            if not offers or not isinstance(offers[0], dict):
                continue
            inner = offers[0].get("promotionalOffers") or []
            if not inner or not isinstance(inner[0], dict):
                continue
            o = inner[0]
            disc = (o.get("discountSetting") or {}).get("discountPercentage")
            if disc != 0:
                continue
            image = ""
            for img in e.get("keyImages") or []:
                if not isinstance(img, dict):
                    continue
                if img.get("type") in ("OfferImageWide",
                                       "DieselStoreFrontWide",
                                       "Thumbnail"):
                    image = img.get("url") or ""
                    if img.get("type") == "OfferImageWide":
                        break
            price = ""
            try:
                fmt = (e.get("price") or {}).get("totalPrice") or {}
                price = (fmt.get("fmtPrice") or {}).get(
                    "originalPrice") or ""
                if price in ("0", "$0.00", "0.00"):
                    price = ""
            except Exception:
                price = ""
            out.append({
                "title": title,
                "slug": slug,
                "start": _parse_iso(o.get("startDate") or ""),
                "end": _parse_iso(o.get("endDate") or ""),
                "image": image,
                "price": price,
            })
    return current, upcoming


def _f2p_top():
    r = _get(F2P_URL, params={"sort-by": "popularity"})
    r.raise_for_status()
    return _json_list(r)[:5]


def _fmt_deal(x):
    title = html.escape(str(x.get("title") or "?")[:120])
    sale = html.escape(str(x.get("salePrice", "?")))
    normal = html.escape(str(x.get("normalPrice", "?")))
    try:
        store_id = int(x.get("storeID") or 0)
    except (TypeError, ValueError):
        store_id = 0
    store = html.escape(STORES.get(store_id, "Store"))
    deal_id = x.get("dealID", "")
    link = ("https://www.cheapshark.com/redirect?dealID="
            + quote(str(deal_id), safe="")) if deal_id else ""
    try:
        s, n = float(sale), float(normal)
        pct = max(0, min(100, round((1 - s / n) * 100))) if n > 0 else 0
    except Exception:
        pct = 0
    if link:
        line = (f'🎮 <a href="{html.escape(link, quote=True)}">'
                f"{title}</a> — <code>${sale}</code>")
    else:
        line = f"🎮 <b>{title}</b> — <code>${sale}</code>"
    if normal and str(normal) != str(sale):
        line += f" (was <code>${normal}</code>, -{pct}%)"
    line += f" · {store}"
    return line


def _fmt_epic(g, when):
    title = html.escape(str(g["title"])[:120])
    if g["slug"]:
        link = "https://store.epicgames.com/en-US/p/" + quote(str(g["slug"]), safe="/-._~")
    else:
        link = EPIC_FREE_PAGE
    line = f"🎮 <a href=\"{html.escape(link, quote=True)}\">{title}</a>"
    if when == "current":
        line += f" — <b>FREE</b> · ⏳ {_time_left(g['end'])}"
    else:
        line += f" — <b>FREE</b> · {_time_until(g['start'])}"
    return line


async def _show_games(target, edit=False):
    private = True
    try:
        chat = target.message.chat if edit else target.chat
        private = chat.type == "private"
    except Exception:
        pass
    if edit:
        await _safe_edit(target, _games_text(private),
                         reply_markup=_games_kb(private))
    else:
        await target.reply_text(_games_text(private),
                                reply_markup=_games_kb(private),
                                parse_mode="HTML")


async def _show_deals(target, edit=False):
    chat_id = None
    try:
        chat = target.message.chat if edit else target.chat
        chat_id = chat.id
    except Exception:
        pass
    if edit:
        await _safe_edit(target, _deals_text(),
                         reply_markup=_deals_kb(chat_id))
    else:
        await target.reply_text(_deals_text(),
                                reply_markup=_deals_kb(chat_id),
                                parse_mode="HTML")


async def _progress(query, title, info=""):
    if query.message is None:
        return None
    try:
        return await Progress.send(query.message, title, info)
    except Exception:
        return None


async def _show_top(query):
    p = await _progress(query, "🔥 <b>Top Gaming Deals</b>",
                        "Loading deals from all stores…")
    try:
        deals = await asyncio.to_thread(_top_deals)
    except Exception as e:
        logger.warning("games top deals failed: %s", e)
        if p:
            await p.finish()
        await _safe_edit(
            query, "❌ Couldn't load deals right now. Try again in a moment.",
            reply_markup=_back_kb("game:top"))
        return
    if not deals:
        if p:
            await p.finish()
        await _safe_edit(query, "❌ No deals found right now.",
                         reply_markup=_back_kb("game:top"))
        return
    lines = ["🔥 <b>Top Gaming Deals — All Stores</b>\n"]
    lines += [_fmt_deal(x) for x in deals]
    lines.append("\n<i>Prices in USD. Tap a title to open the deal.</i>")
    if p:
        await p.finish()
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:top"))


async def _show_epic(query):
    p = await _progress(query, "🎮 <b>Epic Games — Free Games</b>",
                        "Loading free games…")
    try:
        current, upcoming = await asyncio.to_thread(_epic_free)
    except Exception as e:
        logger.warning("games epic failed: %s", e)
        if p:
            await p.finish()
        await _safe_edit(
            query, "❌ Couldn't load Epic free games right now. Try again in a moment.",
            reply_markup=_back_kb("game:epic"))
        return
    lines = ["🎮 <b>Epic Games — Free Games</b>\n"]
    if current:
        lines.append("🆓 <b>Free right now</b>")
        lines += [_fmt_epic(g, "current") for g in current]
    else:
        lines.append("No free game live on Epic right now.")
    if upcoming:
        lines.append("\n🔜 <b>Coming next</b>")
        lines += [_fmt_epic(g, "upcoming") for g in upcoming]
    lines.append(f"\n<a href=\"{EPIC_FREE_PAGE}\">Browse all free games on Epic</a>")
    if p:
        await p.finish()
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:epic"))


async def _show_steamfree(query):
    p = await _progress(query, "💰 <b>Steam — Free to Keep</b>",
                        "Loading free games…")
    try:
        deals = await asyncio.to_thread(_free_steam)
    except Exception as e:
        logger.warning("games steam-free failed: %s", e)
        if p:
            await p.finish()
        await _safe_edit(
            query, "❌ Couldn't load Steam free games right now. Try again in a moment.",
            reply_markup=_back_kb("game:steamfree"))
        return
    lines = ["💰 <b>Steam — Free to Keep (Limited Time)</b>\n"]
    if deals:
        lines += [_fmt_deal(x) for x in deals]
        lines.append("\n<i>These are free to keep — grab them before the offer ends.</i>")
    else:
        lines.append("No Steam game is free to keep right now.\n"
                     "Check back soon — free Steam games appear for a few days at a time.")
    if p:
        await p.finish()
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:steamfree"))


async def _show_free(query):
    p = await _progress(query, "🆓 <b>Free Games — Every Platform</b>",
                        "Loading Epic, Steam & free-to-play…")
    loaded = 0

    async def _load(fn):
        nonlocal loaded
        try:
            return await asyncio.to_thread(fn)
        finally:
            loaded += 1
            if p:
                p.stage(f"Loaded {loaded}/3 sources")

    epic_r, steam_r, f2p_r = await asyncio.gather(
        _load(_epic_free), _load(_free_steam), _load(_f2p_top),
        return_exceptions=True)
    current, upcoming = epic_r if isinstance(epic_r, tuple) else ([], [])
    steam = steam_r if isinstance(steam_r, list) else []
    f2p = f2p_r if isinstance(f2p_r, list) else []
    for label, r in (("epic", epic_r), ("steam", steam_r), ("f2p", f2p_r)):
        if isinstance(r, Exception):
            logger.warning("games free %s failed: %s", label, r)

    lines = ["🆓 <b>Free Games — Every Platform</b>\n"]
    lines.append("🎮 <b>Epic Games (free to keep):</b>")
    if current:
        lines += [_fmt_epic(g, "current") for g in current]
    else:
        lines.append("— none live right now")
    if upcoming:
        lines.append("\n🔜 <b>Next on Epic</b>")
        lines += [_fmt_epic(g, "upcoming") for g in upcoming]
    lines.append("\n💰 <b>Steam (free to keep, limited time):</b>")
    if steam:
        lines += [_fmt_deal(x) for x in steam]
    else:
        lines.append("— none right now")
    lines.append("\n🆓 <b>Free to play (always free)</b>")
    if f2p:
        for g in f2p:
            t = html.escape(str(g.get("title") or "?")[:120])
            genre = html.escape(str(g.get("genre") or "")[:40])
            url = str(g.get("game_url") or "")
            if url.startswith(("http://", "https://")):
                lines.append(
                    f'🎮 <a href="{html.escape(url, quote=True)}">{t}</a>'
                    f" · {genre}")
            else:
                lines.append(f"🎮 {t} · {genre}")
    else:
        lines.append("— couldn't load right now")
    lines.append(f"\n<a href=\"{EPIC_FREE_PAGE}\">Epic free games page</a>")
    if p:
        await p.finish()
    await _safe_edit(query, "\n".join(lines), reply_markup=_back_kb("game:free"))


async def games_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    await _show_games(update.message)


async def deals_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    await _show_deals(update.message)


_INFLIGHT = set()


async def deal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    guard = ("deal", update.effective_chat.id
             if update.effective_chat else 0,
             update.effective_user.id if update.effective_user else 0)
    if guard in _INFLIGHT:
        return
    _INFLIGHT.add(guard)
    try:
        await _deal_cmd(update, context)
    finally:
        _INFLIGHT.discard(guard)


async def _deal_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🎮 <b>Game Deal Search</b>\n\n"
            "Usage: <code>/deal &lt;game name&gt;</code>\n"
            "Example: <code>/deal elden ring</code>",
            parse_mode="HTML")
        return
    title = " ".join(context.args)[:100]
    p = await Progress.send(
        update.message, "🎮 <b>Game Deal Search</b>",
        f"Searching deals for {html.escape(title)}…")
    try:
        games = await asyncio.to_thread(_search_games, title)
    except Exception as e:
        logger.warning("games search failed: %s", e)
        await p.fail("❌ Couldn't search right now. "
                     "Try again in a moment.")
        return
    if not games:
        await p.fail(
            f"❌ No deals found for <b>{html.escape(title)}</b> "
            "— check the spelling.")
        return
    lines = [f"🔍 <b>Deals for {html.escape(title)}</b>\n"]
    for g in games:
        t = html.escape(str(g.get("external") or "?")[:120])
        cheap = html.escape(str(g.get("cheapest", "?")))
        deal_id = g.get("cheapestDealID", "")
        link = ("https://www.cheapshark.com/redirect?dealID="
                + quote(str(deal_id), safe="")) if deal_id else ""
        if link:
            lines.append(
                f'🎮 <a href="{html.escape(link, quote=True)}">{t}</a>'
                f" — cheapest <code>${cheap}</code>")
        else:
            lines.append(f"🎮 {t} — cheapest <code>${cheap}</code>")
    await p.finish()
    await update.message.reply_text(
        "\n".join(lines), parse_mode="HTML", disable_web_page_preview=True)


async def games_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    try:
        await query.answer()
    except Exception:
        pass
    data = query.data
    guard = (data, query.message.chat_id if query.message else 0,
             query.from_user.id if query.from_user else 0)
    if guard in _INFLIGHT:
        return
    _INFLIGHT.add(guard)
    try:
        if data == "game:menu":
            await _show_deals(query, edit=True)
        elif data == "game:top":
            await _show_top(query)
        elif data == "game:epic":
            await _show_epic(query)
        elif data == "game:steamfree":
            await _show_steamfree(query)
        elif data == "game:free":
            await _show_free(query)
        elif data == "game:search":
            await _safe_edit(
                query,
                "🔍 Search a game:\nSend <code>/deal &lt;game name&gt;</code>\n"
                "Example: <code>/deal elden ring</code>",
                reply_markup=_back_kb())
        elif data == "game:watch":
            result, error = await _toggle_watch(update, context)
            if error:
                await _safe_edit(query, error,
                                 reply_markup=_back_kb())
                return
            chat_id = query.message.chat_id if query.message else None
            if result:
                await _safe_edit(
                    query,
                    "🔔 <b>Free Game Alerts ON!</b> ✅\n\n"
                    "I'll message you myself whenever a popular "
                    "game goes FREE on Epic or any store, and "
                    "remind you before it ends. Tap ✅ I Claimed "
                    "It on an offer and I'll never disturb you "
                    "about that one again.\n\n"
                    "Here's what's free right now 👇",
                    reply_markup=_deals_kb(chat_id))
                if chat_id:
                    await _send_current_offers(context.bot, chat_id)
            else:
                await _safe_edit(
                    query,
                    "🔕 Free Game Alerts OFF. Turn them back on "
                    "anytime from the button below.",
                    reply_markup=_deals_kb(chat_id))
    except Exception:
        logger.exception("games callback failed: %s", data)
        try:
            await query.bot.send_message(
                query.message.chat_id,
                "❌ Something went wrong loading that. Tap /deals and try again.",
                parse_mode="HTML")
        except Exception:
            pass
    finally:
        _INFLIGHT.discard(guard)


def _is_offer_id(value):
    return len(value) == 12 and all(
        c in "0123456789abcdef" for c in value)


_WATCH_FILE = (Path(__file__).resolve().parent.parent
               / "games_watch.json")
_WATCH_INTERVAL = 30 * 60
_REMIND_BEFORE_END = 24 * 3600
_REMIND_NO_END = 48 * 3600
_MIN_NORMAL_PRICE = 9.99
_watch_state = None
_watcher_task = None


def _load_watch():
    global _watch_state
    if _watch_state is None:
        _watch_state = load_json_state(_WATCH_FILE) or {}
        chats = _watch_state.get("chats")
        if not isinstance(chats, dict):
            if _watch_state:
                backup_corrupt_state(_WATCH_FILE)
            chats = {}
        _watch_state["chats"] = {
            k: v for k, v in chats.items()
            if isinstance(v, dict) and str(k).lstrip("-").isdigit()}
        for chat in _watch_state["chats"].values():
            offers = chat.get("offers")
            chat["offers"] = {
                str(k): v for k, v in offers.items()
                if isinstance(v, dict)} \
                if isinstance(offers, dict) else {}
    return _watch_state


async def _save_watch():
    snapshot = copy.deepcopy(_load_watch())
    if not await asyncio.to_thread(
            save_json_state, _WATCH_FILE, snapshot):
        logger.warning("games watch save failed")


def _is_watching(chat_id):
    return str(chat_id) in _load_watch()["chats"]


def _offer_id(store, title):
    raw = f"{store}|{title.strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def _free_offers():
    offers, errors = [], []
    try:
        current, _upcoming = _epic_free()
        for g in current:
            link = ("https://store.epicgames.com/en-US/p/"
                    + quote(str(g["slug"]), safe="/-._~")
                    if g["slug"] else EPIC_FREE_PAGE)
            offers.append({
                "id": _offer_id("Epic Games", g["title"]),
                "title": g["title"], "store": "Epic Games",
                "link": link, "image": g.get("image") or "",
                "price": g.get("price") or "",
                "end": g["end"].timestamp() if g["end"] else None,
            })
    except Exception as e:
        errors.append(e)
    try:
        r = _get(CS_DEALS, params={
            "upperPrice": 0, "sortBy": "DealRating", "pageSize": 30})
        r.raise_for_status()
        for x in _json_list(r):
            try:
                store_id = int(x.get("storeID") or 0)
                normal = float(x.get("normalPrice") or 0)
            except (TypeError, ValueError):
                continue
            if store_id == 25:
                for o in offers:
                    if (o["store"] == "Epic Games"
                            and not o["price"]
                            and o["title"].strip().lower()
                            == (x.get("title") or "").strip().lower()
                            and normal > 0):
                        o["price"] = f"${normal:.2f}"
                continue
            if normal < _MIN_NORMAL_PRICE:
                continue
            title = x.get("title") or "Unknown"
            store = STORES.get(store_id, "Store")
            deal_id = x.get("dealID", "")
            link = ("https://www.cheapshark.com/redirect?dealID="
                    + quote(str(deal_id), safe="")) if deal_id else ""
            if not link:
                continue
            offers.append({
                "id": _offer_id(store, title),
                "title": title, "store": store, "link": link,
                "image": x.get("thumb") or "",
                "price": f"${normal:.2f}", "end": None,
            })
    except Exception as e:
        errors.append(e)
    if not offers and len(errors) == 2:
        raise errors[0]
    seen, out = set(), []
    for o in offers:
        if o["id"] not in seen:
            seen.add(o["id"])
            out.append(o)
    return out


def _alert_text(offer, reminder=False):
    title = html.escape(offer["title"])
    store = html.escape(offer["store"])
    head = ("⏰ <b>Last chance — still unclaimed!</b>" if reminder
            else "🔔 <b>FREE GAME ALERT</b>")
    lines = [head, "", f"🎮 <b>{title}</b>",
             f"Store: {store}"]
    if offer.get("price"):
        lines.append(f"Price: <code>{html.escape(offer['price'])}</code>"
                     " → <b>FREE</b> 🆓")
    else:
        lines.append("Price: <b>FREE</b> 🆓")
    if offer.get("end"):
        end_dt = datetime.fromtimestamp(offer["end"], timezone.utc)
        lines.append(f"Ends: {end_dt.strftime('%d %b %Y')} · "
                     f"⏳ {_time_left(end_dt)}")
    lines.append("")
    lines.append("Claim it before it's gone — tap "
                 "<b>✅ I Claimed It</b> and I won't disturb you "
                 "about this one again. 🔥")
    return "\n".join(lines)


def _alert_kb(offer):
    link = offer.get("link") or ""
    if not link.startswith("https://"):
        link = EPIC_FREE_PAGE
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔗 Claim Now", url=link),
        InlineKeyboardButton("✅ I Claimed It",
                             callback_data=f"gw:claimed:{offer['id']}"),
    ]])


async def _send_alert(bot, chat_id, offer, reminder=False):
    text = truncate_html(_alert_text(offer, reminder=reminder), 1000)
    kb = _alert_kb(offer)
    if str(offer.get("image") or "").startswith("https://"):
        try:
            await bot.send_photo(chat_id, offer["image"],
                                 caption=text, reply_markup=kb,
                                 parse_mode="HTML")
            return True
        except Exception:
            pass
    try:
        await bot.send_message(chat_id, text, reply_markup=kb,
                               parse_mode="HTML",
                               disable_web_page_preview=True)
        return True
    except Exception as e:
        logger.warning("games alert to %s failed: %s", chat_id, e)
        low = str(e).lower()
        if getattr(e, "retry_after", None):
            return "flood"
        if "forbidden" in low or "bot was blocked" in low \
                or "chat not found" in low:
            return "forbidden"
        return False


async def _watch_check(bot, boot=False):
    state = _load_watch()
    if not state["chats"]:
        return
    try:
        offers = await asyncio.to_thread(_free_offers)
    except Exception as e:
        logger.warning("games watch fetch failed: %s", e)
        return
    now = time.time()
    live_ids = {o["id"] for o in offers}
    changed = False
    for chat_key, chat in list(state["chats"].items()):
        chat_id = int(chat_key)
        seen = chat.setdefault("offers", {})
        for offer in offers:
            rec = seen.get(offer["id"])
            if rec is None:
                queued = boot and queue_catchup(
                    bot, chat_id,
                    offline_label() + "\n\n"
                    + _alert_text(offer),
                    buttons=_alert_kb(offer).inline_keyboard)
                sent = True if queued else await _send_alert(
                    bot, chat_id, offer)
                if sent == "forbidden":
                    state["chats"].pop(chat_key, None)
                    changed = True
                    break
                if sent == "flood":
                    if changed:
                        await _save_watch()
                    return
                if sent:
                    seen[offer["id"]] = {
                        "title": offer["title"],
                        "store": offer["store"],
                        "claimed": False, "reminded": False,
                        "alerted_at": now, "end": offer.get("end"),
                    }
                    changed = True
                continue
            if rec.get("claimed") or rec.get("reminded"):
                continue
            end = offer.get("end") or rec.get("end")
            due = (end and 0 < end - now <= _REMIND_BEFORE_END) or (
                not end and now - rec.get("alerted_at", now)
                >= _REMIND_NO_END)
            sched = (end - _REMIND_BEFORE_END if end else
                     rec.get("alerted_at", now) + _REMIND_NO_END)
            queued = bool(due and boot
                          and missed_during_offline(sched)
                          and queue_catchup(
                              bot, chat_id,
                              offline_label(sched) + "\n\n"
                              + _alert_text(offer, reminder=True),
                              buttons=_alert_kb(offer)
                              .inline_keyboard,
                              scheduled_ts=sched))
            sent = True if queued else (
                await _send_alert(bot, chat_id, offer, reminder=True)
                if due else False)
            if sent == "forbidden":
                state["chats"].pop(chat_key, None)
                changed = True
                break
            if sent == "flood":
                if changed:
                    await _save_watch()
                return
            if due and sent:
                rec["reminded"] = True
                changed = True
        for oid in list(seen):
            rec = seen[oid]
            end = rec.get("end")
            gone_since = end or rec.get("alerted_at", now)
            if oid not in live_ids and now - gone_since > 7 * 86400:
                del seen[oid]
                changed = True
    if changed:
        await _save_watch()


async def _watch_loop(bot):
    boot = True
    while True:
        try:
            await _watch_check(bot, boot=boot)
        except Exception as e:
            logger.warning("games watch loop error: %s", e)
        boot = False
        await asyncio.sleep(_WATCH_INTERVAL * (2 if low_resource() else 1))


def _ensure_watcher(bot, app=None):
    global _watcher_task
    if _watcher_task is None or _watcher_task.done():
        try:
            _watcher_task = (app.create_task(_watch_loop(bot))
                             if app is not None else
                             asyncio.create_task(_watch_loop(bot)))
        except RuntimeError:
            pass


async def _toggle_watch(update, context):
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        return None, ("🔔 Free Game Alerts work in private chat — "
                      "open me in DM and tap the button there.")
    state = _load_watch()
    key = str(chat.id)
    if key in state["chats"]:
        del state["chats"][key]
        await _save_watch()
        return False, None
    state["chats"][key] = {"offers": {}, "since": time.time()}
    await _save_watch()
    _ensure_watcher(context.bot, context.application)
    return True, None


async def _send_current_offers(bot, chat_id):
    p = None
    try:
        p = Progress(None, "🎮 <b>Free Game Alerts</b>",
                     bot=bot, chat_id=chat_id)
        await p.start()
    except Exception:
        p = None
    try:
        try:
            offers = await asyncio.to_thread(_free_offers)
        except Exception:
            return
        state = _load_watch()
        if str(chat_id) not in state["chats"]:
            return
        seen = state["chats"][str(chat_id)].setdefault("offers", {})
        now = time.time()
        for offer in offers:
            if str(chat_id) not in state["chats"]:
                break
            if offer["id"] in seen:
                continue
            sent = await _send_alert(bot, chat_id, offer)
            if sent in ("flood", "forbidden"):
                break
            if sent:
                seen[offer["id"]] = {
                    "title": offer["title"], "store": offer["store"],
                    "claimed": False, "reminded": False,
                    "alerted_at": now, "end": offer.get("end"),
                }
        await _save_watch()
    finally:
        if p:
            await p.finish()


async def dealswatch_cmd(update: Update,
                         context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    arg = (context.args[0].lower() if context.args else "")
    chat = update.effective_chat
    watching = bool(chat) and _is_watching(chat.id)
    if arg in ("on", "off") and (arg == "on") == watching:
        await update.message.reply_text(
            "🔔 Free Game Alerts are already "
            + ("ON ✅ — I'll message you when a popular game "
               "goes free." if watching else "OFF."))
        return
    if arg not in ("", "on", "off"):
        await update.message.reply_text(
            "Usage: <code>/dealswatch on</code> or "
            "<code>/dealswatch off</code>", parse_mode="HTML")
        return
    if not arg:
        await update.message.reply_text(
            "🔔 <b>Free Game Alerts</b>\n\n"
            f"Status: <b>{'ON ✅' if watching else 'OFF'}</b>\n\n"
            "When ON, I message you myself whenever a popular "
            "game goes <b>FREE</b> on Epic or any other store, "
            "and remind you before it ends — until you tap "
            "✅ I Claimed It.\n\n"
            "<code>/dealswatch on</code> — turn on\n"
            "<code>/dealswatch off</code> — turn off",
            parse_mode="HTML")
        return
    result, error = await _toggle_watch(update, context)
    if error:
        await update.message.reply_text(error)
        return
    if result:
        await update.message.reply_text(
            "🔔 <b>Free Game Alerts ON!</b> ✅\n\n"
            "I'll message you myself whenever a popular game "
            "goes FREE on Epic or any store, and remind you "
            "before it ends. Tap ✅ I Claimed It on an offer "
            "and I'll never disturb you about that one again.",
            parse_mode="HTML")
        await _send_current_offers(context.bot, chat.id)
    else:
        await update.message.reply_text(
            "🔕 Free Game Alerts OFF. Turn them back on anytime "
            "with <code>/dealswatch on</code>.", parse_mode="HTML")


async def watch_callback(update: Update,
                         context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    data = query.data or ""
    if not data.startswith("gw:claimed:"):
        return
    offer_id = data.split(":", 2)[2]
    if not _is_offer_id(offer_id):
        return
    chat_id = query.message.chat_id if query.message else None
    if chat_id is None:
        return
    state = _load_watch()
    rec = (state["chats"].get(str(chat_id), {})
           .get("offers", {}).get(offer_id))
    title = (rec or {}).get("title", "that game")
    if rec is not None:
        rec["claimed"] = True
        await _save_watch()
    try:
        await query.answer("✅ Claimed! Enjoy the game 🎮")
    except Exception:
        pass
    done = (f"✅ <b>Claimed!</b> 🎮 {html.escape(title)}\n\n"
            "Enjoy — I won't remind you about this one again. 🔥")
    try:
        if query.message and query.message.photo:
            await query.edit_message_caption(
                caption=done, parse_mode="HTML")
        else:
            await query.edit_message_text(done, parse_mode="HTML")
    except Exception:
        pass


def register(app):
    if app.bot_data.get("_games_registered"):
        return
    app.bot_data["_games_registered"] = True
    app.add_handler(CommandHandler("games", games_cmd))
    app.add_handler(CommandHandler("deals", deals_cmd))
    app.add_handler(CommandHandler("deal", deal_cmd))
    app.add_handler(CommandHandler("dealswatch", dealswatch_cmd))
    app.add_handler(CallbackQueryHandler(games_callback, pattern="^game:"))
    app.add_handler(CallbackQueryHandler(watch_callback, pattern="^gw:"))
    old_post_init = getattr(app, "post_init", None)

    async def _games_post_init(application):
        if old_post_init is not None:
            await old_post_init(application)
        _ensure_watcher(application.bot, application)

    try:
        app.post_init = _games_post_init
    except Exception:
        pass
