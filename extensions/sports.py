import asyncio
import html
import io
import json
import logging
import os
import re
import threading
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from extensions.common import (Progress, backup_corrupt_state, low_resource,
                               load_json_state, missed_during_offline,
                               offline_label, queue_catchup,
                               render_card, save_json_state)

ESPN = "https://site.web.api.espn.com/apis/site/v2/sports"
SPORTSCORE = "https://sportscore.com/api/widget/matches/"
THESPORTSDB = "https://www.thesportsdb.com/api/v1/json/123"
WWE_LEAGUE_ID = "4444"
DHAKA = ZoneInfo("Asia/Dhaka")

LEAGUES = [
    ("eng.1", "Premier League"),
    ("esp.1", "La Liga"),
    ("ita.1", "Serie A"),
    ("ger.1", "Bundesliga"),
    ("fra.1", "Ligue 1"),
    ("uefa.champions", "Champions League"),
    ("uefa.europa", "Europa League"),
    ("fifa.world", "World Cup"),
    ("uefa.euro", "Euro"),
]
LEAGUE_NAMES = dict(LEAGUES)
LEAGUE_FLAGS = {
    "eng.1": "🏴󐁧󐁢󐁥󐁮󐁧󐁿", "esp.1": "🇪🇸", "ita.1": "🇮🇹",
    "ger.1": "🇩🇪", "fra.1": "🇫🇷", "uefa.champions": "⭐",
    "uefa.europa": "🏆", "fifa.world": "🌍", "uefa.euro": "🇪🇺",
}

ACCENTS = {
    "football": (34, 197, 94),
    "cricket": (20, 184, 166),
    "wwe": (168, 85, 247),
}
LIVE_RED = (239, 68, 68)


_JSON_CACHE = {}
_JSON_LOCK = threading.Lock()


def _get_json(url, timeout=20):
    ttl = 600 if "dates=" in url else 45
    with _JSON_LOCK:
        hit = _JSON_CACHE.get(url)
        if hit and time.monotonic() - hit[0] < ttl:
            return hit[1]
    r = requests.get(
        url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"},
        timeout=timeout)
    if r.status_code == 429:
        raise RuntimeError(
            "the sports feed is rate-limiting us — wait a minute "
            "and tap Refresh")
    if r.status_code != 200:
        raise RuntimeError(f"the sports feed returned {r.status_code}")
    if len(r.content) > 5 * 1024 * 1024:
        raise RuntimeError("the sports feed returned too much data")
    data = r.json()
    with _JSON_LOCK:
        if len(_JSON_CACHE) >= 200:
            _JSON_CACHE.clear()
        _JSON_CACHE[url] = (time.monotonic(), data)
    return data


def _dhaka(iso):
    try:
        dt = datetime.fromisoformat(
            str(iso or "").replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(DHAKA).strftime("%d %b %I:%M %p")
    except Exception:
        return ""


def _espn_scoreboard(league):
    return _get_json(f"{ESPN}/soccer/{league}/scoreboard")


def _espn_recent(league, days=7, limit=10):
    today = datetime.now(timezone.utc).date()

    def _one(offset):
        d = (today - timedelta(days=offset)).strftime("%Y%m%d")
        try:
            data = _get_json(
                f"{ESPN}/soccer/{league}/scoreboard?dates={d}")
        except Exception:
            return []
        events = data.get("events") if isinstance(data, dict) else []
        return [e for e in events if isinstance(e, dict)
                and isinstance(e.get("status"), dict)
                and isinstance(e["status"].get("type"), dict)
                and e["status"]["type"].get("state") == "post"] \
            if isinstance(events, list) else []

    with ThreadPoolExecutor(max_workers=3 if low_resource() else 7) as ex:
        results = list(ex.map(_one, range(1, days + 1)))
    events = [e for day in results for e in day]
    events.sort(key=lambda e: str(e.get("date") or ""),
                reverse=True)
    return events[:limit]


def _espn_parts(e):
    if not isinstance(e, dict):
        e = {}
    comps_list = e.get("competitions")
    comps = (comps_list[0] if isinstance(comps_list, list)
             and comps_list and isinstance(comps_list[0], dict)
             else {})
    teams = comps.get("competitors")
    teams = ([t for t in teams if isinstance(t, dict)]
             if isinstance(teams, list) else [])
    home = next((t for t in teams if t.get("homeAway") == "home"),
                teams[0] if teams else {})
    away = next((t for t in teams if t.get("homeAway") == "away"),
                teams[1] if len(teams) > 1 else {})

    def _team_name(t):
        team = t.get("team")
        name = (team.get("shortDisplayName")
                if isinstance(team, dict) else None)
        return str(name) if name else "?"
    status = e.get("status")
    if not isinstance(status, dict):
        status = {}
    stype = status.get("type")
    if not isinstance(stype, dict):
        stype = {}
    return {
        "home": _team_name(home), "away": _team_name(away),
        "hs": home.get("score"), "as": away.get("score"),
        "state": str(stype.get("state") or ""),
        "clock": str(status.get("displayClock") or ""),
        "detail": str(stype.get("shortDetail")
                      or stype.get("description") or ""),
        "date": str(e.get("date") or ""),
    }


def _fmt_football(e, league_name=""):
    p = _espn_parts(e)
    tag = f" <i>· {html.escape(league_name)}</i>" if league_name else ""
    if p["state"] == "in":
        extra = f" · {html.escape(p['clock'])}" if p["clock"] else ""
        return (f"⚽ 🔴 <b>{html.escape(p['home'])} "
                f"{html.escape(str(p['hs'] or 0))} - "
                f"{html.escape(str(p['as'] or 0))} "
                f"{html.escape(p['away'])}</b>{extra}{tag}"), True
    if p["state"] == "post":
        return (f"⚽ ✅ <b>{html.escape(p['home'])} "
                f"{html.escape(str(p['hs'] or 0))} - "
                f"{html.escape(str(p['as'] or 0))} "
                f"{html.escape(p['away'])}</b> · FT{tag}"), False
    when = _dhaka(p["date"])
    return (f"⚽ 🕒 {html.escape(p['home'])} vs "
            f"{html.escape(p['away'])}"
            + (f" · {when}" if when else "") + tag), False


def _football_top(events, league_name=""):
    if not events:
        return None
    parts = [_espn_parts(e) for e in events]
    pick = (next((p for p in parts if p["state"] == "in"), None)
            or next((p for p in parts if p["state"] == "pre"), None)
            or parts[0])
    rows = []
    if pick["state"] == "in":
        big = f"{pick['hs'] or 0} - {pick['as'] or 0}"
        badge = "LIVE"
        rows.append(("Status", pick["detail"] or "Live"))
        if pick["clock"]:
            rows.append(("Clock", pick["clock"]))
    elif pick["state"] == "post":
        big = f"{pick['hs'] or 0} - {pick['as'] or 0}"
        badge = "FT"
        rows.append(("Status", "Full time"))
    else:
        big = "VS"
        badge = "UPCOMING"
        rows.append(("Kick-off (Dhaka)",
                     _dhaka(pick["date"]) or "TBA"))
    if league_name:
        rows.append(("League", league_name))
    return {"sport": "football",
            "title": f"{pick['home']} vs {pick['away']}",
            "subtitle": f"Football · {league_name}".strip(" ·"),
            "big_value": big, "big_label": badge.title(),
            "badge": badge, "rows": rows}


_CRICKET_CACHE = {"at": None, "matches": []}
_NATIONAL_TEAMS = {
    "bangladesh", "india", "pakistan", "sri lanka", "australia",
    "england", "new zealand", "south africa", "west indies",
    "afghanistan", "zimbabwe", "ireland", "nepal", "netherlands",
    "scotland", "usa", "united states", "canada", "uae",
    "united arab emirates", "oman", "namibia", "kenya",
    "hong kong", "papua new guinea", "india a", "bangladesh a",
    "pakistan a", "sri lanka a", "australia a", "england lions",
}
_MAJOR_CRICKET = (
    "world cup", "asia cup", "champions trophy", "ashes",
    "indian premier", "ipl", "bangladesh premier", "bpl",
    "pakistan super", "psl", "big bash", "bbl", "caribbean",
    "cpl", "the hundred", "sa20", "ilt20", "international league",
    "wpl", "women's premier", "test championship", "odi",
    "t20i", "test series", "odi series", "t20 series",
    "tri-series", "tri series",
)


def _is_major_cricket(m):
    if not isinstance(m, dict):
        return False
    comp = str(m.get("competition") or "").lower()
    if any(k in comp for k in _MAJOR_CRICKET):
        return True
    home = str(m.get("home") or "").strip().lower()
    away = str(m.get("away") or "").strip().lower()
    # Strip suffixes like "Women"/"U19" for national check.
    def base(name):
        for suf in (" women", " u19", " under-19"):
            name = name.replace(suf, "")
        return name.strip()
    return base(home) in _NATIONAL_TEAMS and \
        base(away) in _NATIONAL_TEAMS


def _cricket_raw():
    now = time.monotonic()
    if (_CRICKET_CACHE["at"] is not None
            and now - _CRICKET_CACHE["at"] < 60):
        return _CRICKET_CACHE["matches"]
    try:
        d = _get_json(f"{SPORTSCORE}?sport=cricket&limit=100")
    except Exception:
        _CRICKET_CACHE["at"] = now - 30
        raise
    matches = d.get("matches", []) if isinstance(d, dict) else []
    if not isinstance(matches, list):
        matches = []
    matches = [m for m in matches if isinstance(m, dict)]
    _CRICKET_CACHE["at"] = now
    _CRICKET_CACHE["matches"] = matches
    return matches


def _cricket_matches():
    return [m for m in _cricket_raw() if _is_major_cricket(m)]


def _split_cricket(matches):
    live, upcoming, finished = [], [], []
    for m in matches:
        st = str(m.get("status") or "").lower()
        if st == "live":
            live.append(m)
        elif st in ("finished", "complete", "completed"):
            finished.append(m)
        else:
            upcoming.append(m)
    upcoming.sort(key=lambda m: str(m.get("time") or ""))
    finished.sort(key=lambda m: str(m.get("time") or ""),
                  reverse=True)
    return live, upcoming, finished


def _fmt_cricket(m):
    t1, t2 = m.get("home") or "?", m.get("away") or "?"
    s1 = str(m.get("home_score") or "").strip()
    s2 = str(m.get("away_score") or "").strip()
    comp = str(m.get("competition") or "").strip()
    st = str(m.get("status") or "").lower()
    head = f"<b>{html.escape(str(t1))} vs {html.escape(str(t2))}</b>"
    score = ""
    if s1 not in ("", "-") or s2 not in ("", "-"):
        score = f"{s1} - {s2}".strip(" -")
    if st == "live":
        line = f"🏏 🔴 {head}"
        if score:
            line += f"\n      {html.escape(score)}"
    elif st in ("finished", "complete", "completed"):
        line = f"🏏 ✅ {head}" + (
            f" · {html.escape(score)}" if score else " · FT")
    else:
        when = _dhaka(m.get("time") or "")
        line = f"🏏 🕒 {head}" + (f" · {when}" if when else "")
    if comp:
        line += f"\n      <i>{html.escape(comp)}</i>"
    return line, st == "live"


def _cricket_top(live, upcoming, finished=None):
    pick, badge = None, ""
    if live:
        pick, badge = live[0], "LIVE"
    elif upcoming:
        pick, badge = upcoming[0], "UPCOMING"
    elif finished:
        pick, badge = finished[0], "FT"
    if not pick:
        return None
    t1, t2 = pick.get("home") or "?", pick.get("away") or "?"
    s1 = str(pick.get("home_score") or "").strip()
    s2 = str(pick.get("away_score") or "").strip()
    comp = str(pick.get("competition") or "").strip()
    rows = []
    if s1 not in ("", "-"):
        rows.append((str(t1)[:24], s1))
    if s2 not in ("", "-"):
        rows.append((str(t2)[:24], s2))
    if badge == "UPCOMING":
        rows.append(("Starts (Dhaka)",
                     _dhaka(pick.get("time") or "") or "TBA"))
    if comp:
        rows.append(("Competition", comp))
    big = (f"{s1} - {s2}".strip(" -")
           if s1 not in ("", "-") or s2 not in ("", "-") else "VS")
    return {"sport": "cricket", "title": f"{t1} vs {t2}",
            "subtitle": f"Cricket · {comp}".strip(" ·"),
            "big_value": big, "big_label": badge.title(),
            "badge": badge, "rows": rows}


_WWE_CACHE = {"at": None, "next": [], "past": []}


def _wwe_events():
    now = time.monotonic()
    if (_WWE_CACHE["at"] is not None
            and now - _WWE_CACHE["at"] < 1800):
        return _WWE_CACHE["next"], _WWE_CACHE["past"]
    nxt = _get_json(
        f"{THESPORTSDB}/eventsnextleague.php?id={WWE_LEAGUE_ID}")
    past = _get_json(
        f"{THESPORTSDB}/eventspastleague.php?id={WWE_LEAGUE_ID}")
    def _events(d):
        ev = d.get("events") if isinstance(d, dict) else None
        return ([e for e in ev if isinstance(e, dict)]
                if isinstance(ev, list) else [])
    next_ev, past_ev = _events(nxt), _events(past)
    _WWE_CACHE.update(at=now, next=next_ev, past=past_ev)
    return next_ev, past_ev


def _wwe_date(ev):
    ts = str(ev.get("strTimestamp") or ev.get("dateEvent") or "")
    try:
        return datetime.fromisoformat(ts).strftime("%d %b %Y")
    except Exception:
        return ts[:10]


def _wwe_matches(ev, limit=6):
    desc = str(ev.get("strDescriptionEN") or "").strip()
    if not desc:
        return []
    blocks = [b.strip() for b in desc.replace("\r", "").split("\n\n")
              if b.strip()]
    out = []
    for b in blocks:
        lines = [ln.strip() for ln in b.split("\n") if ln.strip()]
        if len(lines) >= 2:
            out.append(f"{lines[0]}: {lines[1]}")
        elif lines:
            out.append(lines[0])
    return out[:limit]


def _fmt_wwe(ev, upcoming=True):
    name = str(ev.get("strEvent") or "WWE Show")
    mark = "🤼 🕒" if upcoming else "🤼 ✅"
    return f"{mark} <b>{html.escape(name)}</b> · {html.escape(_wwe_date(ev))}"


def _wwe_top(next_ev, past_ev):
    ev = (next_ev or past_ev or [None])[0]
    if not ev:
        return None
    matches = _wwe_matches(ev, limit=4)
    rows = [(f"Match {i + 1}", m) for i, m in enumerate(matches)]
    return {"sport": "wwe",
            "title": str(ev.get("strEvent") or "WWE"),
            "subtitle": "WWE · Next Show" if next_ev
            else "WWE · Latest Show",
            "big_value": _wwe_date(ev), "big_label": "Show date",
            "badge": "WWE", "rows": rows}


def _match_png(top):
    if not top:
        return None
    accent = (LIVE_RED if top.get("badge") == "LIVE"
              else ACCENTS.get(top.get("sport"), (34, 197, 94)))
    try:
        return render_card(
            top["title"], subtitle=top.get("subtitle", ""),
            rows=top.get("rows"), badge=top.get("badge", ""),
            accent=accent, big_value=top.get("big_value", ""),
            big_label=top.get("big_label", ""))
    except Exception:
        return None


def _fetch_all():
    def _one(code):
        try:
            data = _espn_scoreboard(code)
            events = data.get("events") if isinstance(data, dict) \
                else []
            return code, ([e for e in events
                           if isinstance(e, dict)]
                          if isinstance(events, list) else [])
        except Exception:
            return code, []

    with ThreadPoolExecutor(max_workers=4 if low_resource() else 12) as ex:
        cr_fut = ex.submit(lambda: _split_cricket(_cricket_matches()))
        wwe_fut = ex.submit(_wwe_events)
        fb_fut = list(ex.map(_one, [c for c, _ in LEAGUES]))
        football = dict(fb_fut)
        try:
            cricket = cr_fut.result()
        except Exception:
            cricket = ([], [], [])
        try:
            wwe = wwe_fut.result()
        except Exception:
            wwe = ([], [])
    return football, cricket, wwe


def _landing(football, cricket, wwe):
    entries = []
    clive, cupcoming, _ = cricket
    wnext, _wpast = wwe
    parts = ["<b>🏟️ Live Sports</b>", ""]
    top = None

    fb_live, fb_up, fb_live_e = [], [], []
    for code, name in LEAGUES:
        for e in football.get(code, []):
            line, is_live = _fmt_football(e, name)
            if is_live:
                fb_live.append(line)
                if e.get("id"):
                    fb_live_e.append(_fb_entry(e, code))
                if top is None:
                    top = _football_top([e], name)
            elif _espn_parts(e)["state"] == "pre":
                fb_up.append((e.get("date", ""), line, e, code))
    fb_up_sorted = sorted(fb_up, key=lambda x: x[0])
    fb_up = [line for _d, line, _e, _c in fb_up_sorted]
    if fb_live:
        entries.extend(fb_live_e[:4])
    else:
        entries.extend(_fb_entry(e, c)
                       for _d, _l, e, c in fb_up_sorted[:3]
                       if e.get("id"))
    parts.append("⚽ <b>FOOTBALL</b>")
    if fb_live:
        parts.extend(fb_live[:4])
    elif fb_up:
        parts.extend(fb_up[:3])
    else:
        parts.append("<i>No football match today.</i>")
    parts.append("")

    parts.append("🏏 <b>CRICKET</b>")
    if clive:
        parts.extend(_fmt_cricket(m)[0] for m in clive[:4])
        entries.extend(_cr_entry(m) for m in clive[:4])
        if top is None:
            top = _cricket_top(clive, cupcoming)
    elif cupcoming:
        parts.extend(_fmt_cricket(m)[0] for m in cupcoming[:3])
        entries.extend(_cr_entry(m) for m in cupcoming[:3])
    else:
        parts.append("<i>No major cricket match right now.</i>")
    parts.append("")

    parts.append("🤼 <b>WWE</b>")
    if wnext:
        parts.extend(_fmt_wwe(ev) for ev in wnext[:3])
        entries.extend(_wwe_entry(ev) for ev in wnext[:3])
    else:
        parts.append("<i>No WWE show scheduled.</i>")
    parts.append("")

    if top is None:
        top = _cricket_top(clive, cupcoming) or _wwe_top(wnext, [])
    now = datetime.now(DHAKA).strftime("%I:%M %p")
    parts.append(f"<i>Updated {now} Dhaka · pick a sport below.</i>")
    return "\n".join(parts).strip(), top, entries[:8]


def _menu_kb(chat_id=None, entries=None):
    watching = bool(chat_id) and _is_match_watching(chat_id)
    rows = [[_sub_button(e, chat_id, "h")] for e in (entries or [])]
    rows += [
        [InlineKeyboardButton("⚽ Football", callback_data="spt:fb"),
         InlineKeyboardButton("🏏 Cricket", callback_data="spt:cr")],
        [InlineKeyboardButton("🤼 WWE", callback_data="spt:wwe"),
         InlineKeyboardButton("🔄 Refresh", callback_data="spt:hot")],
        [InlineKeyboardButton("📌 My Subscriptions",
                              callback_data="spt:subs")],
        [InlineKeyboardButton(
            "🔔 Big Match Alerts: ON ✅" if watching
            else "🔔 Big Match Alerts: OFF",
            callback_data="spt:matchalerts")],
    ]
    return InlineKeyboardMarkup(rows)


def _fb_kb():
    rows = []
    for i in range(0, len(LEAGUES), 2):
        rows.append([InlineKeyboardButton(
            f"{LEAGUE_FLAGS.get(code, '⚽')} {name}",
            callback_data=f"spt:fb:{code}")
            for code, name in LEAGUES[i:i + 2]])
    rows.append([InlineKeyboardButton("« Back",
                                      callback_data="spt:menu")])
    return InlineKeyboardMarkup(rows)


def _back_refresh_kb(back_cb, refresh_cb, recent_cb=None,
                     entries=None, chat_id=None, origin="h"):
    rows = [[_sub_button(e, chat_id, origin)]
            for e in (entries or [])]
    rows.append([InlineKeyboardButton("🔄 Refresh",
                                      callback_data=refresh_cb)])
    if recent_cb:
        rows[0].append(InlineKeyboardButton(
            "📅 Recent", callback_data=recent_cb))
    rows.append([InlineKeyboardButton("« Back", callback_data=back_cb)])
    return InlineKeyboardMarkup(rows)


async def _edit(q, text, **kw):
    try:
        await q.edit_message_text(text, **kw)
    except Exception as e:
        if "not modified" not in str(e).lower():
            raise


def _caption(text, limit=1000):
    if len(text) <= limit:
        return text
    out, used = [], 0
    for line in text.split("\n"):
        if used + len(line) + 1 > limit - 40:
            break
        out.append(line)
        used += len(line) + 1
    out.append("<i>…more — tap Refresh / pick a sport.</i>")
    return "\n".join(out)


async def _show(q, bot, text, kb, png=None):
    msg = q.message
    chat_id = msg.chat_id if msg else None
    if png:
        cap = _caption(text)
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
            await q.edit_message_caption(
                caption=_caption(text), parse_mode="HTML",
                reply_markup=kb)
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
    await _edit(q, text, parse_mode="HTML", reply_markup=kb)


async def _progress(q, title, info=""):
    if q.message is None:
        return None
    try:
        return await Progress.send(q.message, title, info)
    except Exception:
        return None


async def _show_hot(q, bot):
    p = await _progress(q, "🏟️ <b>Live Sports</b>",
                        "Fetching football, cricket & WWE…")
    png = None
    try:
        football, cricket, wwe = await asyncio.to_thread(_fetch_all)
        text, top, entries = _landing(football, cricket, wwe)
        png = await asyncio.to_thread(_match_png, top)
    except Exception as e:
        entries = []
        text = (f"❌ Couldn't load live sports right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    if p:
        await p.finish()
    await _show(q, bot, text, _menu_kb(
        q.message.chat_id if q.message else None, entries), png)


async def sports_cmd(update: Update,
                     context: ContextTypes.DEFAULT_TYPE):
    p = await Progress.send(update.message, "🏟️ <b>Live Sports</b>",
                            "Fetching football, cricket & WWE…")
    png = None
    try:
        football, cricket, wwe = await asyncio.to_thread(_fetch_all)
        text, top, entries = _landing(football, cricket, wwe)
        png = await asyncio.to_thread(_match_png, top)
    except Exception as e:
        entries = []
        text = (f"❌ Couldn't load live sports right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    await p.finish()
    if png:
        try:
            await update.message.reply_photo(
                io.BytesIO(png), caption=_caption(text),
                parse_mode="HTML",
                reply_markup=_menu_kb(update.effective_chat.id,
                                      entries))
            return
        except Exception:
            pass
    await update.message.reply_text(
        text, parse_mode="HTML",
        reply_markup=_menu_kb(update.effective_chat.id, entries))


def _league_card(league, events, recent=False):
    name = LEAGUE_NAMES.get(league, league)
    flag = LEAGUE_FLAGS.get(league, "⚽")
    live, sched, done = [], [], []
    for e in events:
        line, is_live = _fmt_football(e)
        state = _espn_parts(e)["state"]
        if is_live:
            live.append(line)
        elif state == "post":
            done.append(line)
        else:
            sched.append(line)
    title = f"⚽ {flag} <b>{html.escape(name)}</b>"
    if recent:
        title += " — 📅 Recent"
    parts = [title, ""]
    if live:
        parts.append("🔴 <b>Live now</b>")
        parts.extend(live[:10])
        parts.append("")
    if sched:
        parts.append("🕒 <b>Upcoming</b> <i>(Dhaka time)</i>")
        parts.extend(sched[:10])
        parts.append("")
    if done:
        parts.append("✅ <b>Results</b>")
        parts.extend(done[:10])
        parts.append("")
    if not (live or sched or done):
        parts.append("<i>No matches today.</i>")
        parts.append("")
    parts.append("<i>Tap 🔄 Refresh for the latest score.</i>")
    return "\n".join(parts).strip()


async def _show_football_league(q, bot, league):
    if league not in LEAGUE_NAMES:
        league = "eng.1"
    p = await _progress(
        q, "⚽ <b>Football</b>",
        f"Fetching {html.escape(LEAGUE_NAMES[league])}…")
    png = None
    try:
        data = await asyncio.to_thread(_espn_scoreboard, league)
        events = data.get("events") if isinstance(data, dict) else []
        if not isinstance(events, list):
            events = []
        text = _league_card(league, events)
        png = await asyncio.to_thread(
            _match_png, _football_top(
                events, LEAGUE_NAMES.get(league, league)))
    except Exception as e:
        text = (f"❌ Couldn't load that league right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    if p:
        await p.finish()
    entries = [_fb_entry(e, league) for e in events
               if _espn_parts(e)["state"] in ("in", "pre")][:10] \
        if 'events' in locals() else []
    await _show(q, bot, text, _back_refresh_kb(
        "spt:fb", f"spt:fb:{league}", f"spt:fb:recent:{league}",
        entries, q.message.chat_id if q.message else None, "f"), png)


async def _show_football_recent(q, bot, league):
    if league not in LEAGUE_NAMES:
        league = "eng.1"
    p = await _progress(
        q, "⚽ <b>Football</b>",
        f"Fetching recent {html.escape(LEAGUE_NAMES[league])} "
        "matches…")
    png = None
    try:
        events = await asyncio.to_thread(_espn_recent, league)
        text = _league_card(league, events, recent=True)
        png = await asyncio.to_thread(
            _match_png, _football_top(
                events, LEAGUE_NAMES.get(league, league)))
    except Exception as e:
        text = (f"❌ Couldn't load recent matches right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    if p:
        await p.finish()
    await _show(q, bot, text, _back_refresh_kb(
        f"spt:fb:{league}", f"spt:fb:recent:{league}"), png)


def _cricket_view(live, upcoming, recent=False, finished=None):
    parts = ["🏏 <b>CRICKET</b>" + (" — 📅 Recent" if recent else ""), ""]
    if recent:
        if finished:
            parts.extend(_fmt_cricket(m)[0] for m in finished[:10])
        else:
            parts.append("<i>No recently finished major matches.</i>")
        parts.append("")
    else:
        if live:
            parts.append("🔴 <b>Live now</b>")
            parts.extend(_fmt_cricket(m)[0] for m in live[:8])
            parts.append("")
        else:
            parts.append("<i>No live major match right now.</i>")
            parts.append("")
        if upcoming:
            parts.append("🕒 <b>Upcoming</b> <i>(Dhaka time)</i>")
            parts.extend(_fmt_cricket(m)[0] for m in upcoming[:8])
            parts.append("")
    parts.append("<i>Internationals & major leagues only. "
                 "Tap 🔄 Refresh for the latest score.</i>")
    return "\n".join(parts).strip()


async def _show_cricket(q, bot):
    p = await _progress(q, "🏏 <b>Cricket</b>",
                        "Fetching live & upcoming matches…")
    png = None
    try:
        live, upcoming, _ = _split_cricket(
            await asyncio.to_thread(_cricket_matches))
        text = _cricket_view(live, upcoming)
        png = await asyncio.to_thread(
            _match_png, _cricket_top(live, upcoming))
    except Exception as e:
        text = (f"❌ Couldn't load cricket right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    if p:
        await p.finish()
    entries = [_cr_entry(m) for m in (live + upcoming)[:8]] \
        if 'live' in locals() else []
    await _show(q, bot, text, _back_refresh_kb(
        "spt:menu", "spt:cr", "spt:cr:recent", entries,
        q.message.chat_id if q.message else None, "c"), png)


async def _show_cricket_recent(q, bot):
    p = await _progress(q, "🏏 <b>Cricket</b>",
                        "Fetching recent matches…")
    png = None
    try:
        _, _, finished = _split_cricket(
            await asyncio.to_thread(_cricket_matches))
        text = _cricket_view([], [], recent=True, finished=finished)
        png = await asyncio.to_thread(
            _match_png, _cricket_top([], [], finished))
    except Exception as e:
        text = (f"❌ Couldn't load recent cricket right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    if p:
        await p.finish()
    await _show(q, bot, text, _back_refresh_kb(
        "spt:cr", "spt:cr:recent"), png)


def _wwe_view(next_ev, past_ev):
    parts = ["🤼 <b>WWE</b>", ""]
    if next_ev:
        parts.append("🕒 <b>Upcoming shows</b>")
        for ev in next_ev[:4]:
            parts.append(_fmt_wwe(ev))
            for m in _wwe_matches(ev, limit=3):
                parts.append(f"      <i>{html.escape(m)}</i>")
        parts.append("")
    else:
        parts.append("<i>No upcoming WWE show listed.</i>")
        parts.append("")
    if past_ev:
        parts.append("✅ <b>Latest shows</b>")
        parts.extend(_fmt_wwe(ev, upcoming=False)
                     for ev in past_ev[:4])
        parts.append("")
    parts.append("<i>RAW, SmackDown, NXT & premium live events.</i>")
    return "\n".join(parts).strip()


async def _show_wwe(q, bot):
    p = await _progress(q, "🤼 <b>WWE</b>", "Fetching shows…")
    png = None
    try:
        next_ev, past_ev = await asyncio.to_thread(_wwe_events)
        text = _wwe_view(next_ev, past_ev)
        png = await asyncio.to_thread(
            _match_png, _wwe_top(next_ev, past_ev))
    except Exception as e:
        text = (f"❌ Couldn't load WWE right now: "
                f"{html.escape(str(e))}\nTry again in a moment.")
    if p:
        await p.finish()
    entries = [_wwe_entry(ev) for ev in next_ev[:4]] \
        if 'next_ev' in locals() else []
    await _show(q, bot, text, _back_refresh_kb(
        "spt:menu", "spt:wwe", None, entries,
        q.message.chat_id if q.message else None, "w"), png)


async def sports_callback(update: Update,
                          context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    parts = data.split(":")
    if not data.startswith(("spt:sub:", "spt:unsub:")):
        try:
            await q.answer()
        except Exception:
            pass
    bot = context.bot
    if data.startswith(("spt:sub:", "spt:unsub:")):
        await _toggle_sub_callback(update, context, data)
    elif data == "spt:subs":
        chat_id = q.message.chat_id if q.message else None
        text, kb = _subs_view(chat_id)
        await _show(q, bot, text, kb)
    elif data in ("spt:menu", "spt:hot"):
        await _show_hot(q, bot)
    elif data == "spt:fb":
        await _show(q, bot, "⚽ <b>FOOTBALL — pick a league</b>",
                    _fb_kb())
    elif data == "spt:cr":
        await _show_cricket(q, bot)
    elif data == "spt:cr:recent":
        await _show_cricket_recent(q, bot)
    elif data == "spt:wwe":
        await _show_wwe(q, bot)
    elif data == "spt:matchalerts":
        result, error = await _toggle_match_alerts(update, context)
        chat_id = q.message.chat_id if q.message else None
        if error:
            await _show(q, bot, error, _menu_kb(chat_id))
            return
        if result:
            await _show(
                q, bot,
                "🔔 <b>Big Match Alerts ON!</b> ✅\n\n"
                "I'll message you before every big match with "
                "the Bangladesh time. Checking what's coming "
                "up now…", _menu_kb(chat_id))
            p = await _progress(q, "🔔 <b>Big Match Alerts</b>",
                                "Checking what's coming up…")
            try:
                await _prematch_check(bot)
            finally:
                if p:
                    await p.finish()
        else:
            await _show(
                q, bot,
                "🔕 Big Match Alerts OFF. Turn them back on "
                "anytime from the button below.",
                _menu_kb(chat_id))
    elif data.startswith("spt:follow:") or \
            data.startswith("spt:ignore:"):
        _bits = data.split(":", 3)
        if len(_bits) != 4:
            return
        _p, action, league, eid = _bits
        chat_id = q.message.chat_id if q.message else None
        if league not in LEAGUE_NAMES or chat_id is None:
            return
        state = _load_match_state()
        # Don't create a chat entry here: that implicitly
        # subscribes the user to Big Match Alerts. Only a real
        # follow (below) or the alerts toggle creates one.
        chat = state["chats"].get(str(chat_id)) or {}
        if not isinstance(chat, dict):
            chat = {}
        alerted = chat.get("alerted")
        rec = (alerted.get(eid) if isinstance(alerted, dict)
               else None) or {}
        if not isinstance(rec, dict):
            rec = {}
        m = rec.get("match")
        if not isinstance(m, dict):
            m = None
        if m is None:
            try:
                found = await asyncio.to_thread(
                    _upcoming_big_matches)
                m = next((x for x in found if x["id"] == eid), None)
            except Exception:
                m = None
        if action == "ignore":
            if rec:
                rec["ignored"] = True
                _save_match_state()
            # Already answered at handler start — confirm by
            # editing the alert card instead of a second answer.
            try:
                note = "\n\n🔕 <b>Ignored</b> — no more alerts " \
                       "for this match."
                if q.message and q.message.photo:
                    await q.edit_message_caption(
                        caption=(q.message.caption or "") + note,
                        parse_mode="HTML")
                elif q.message:
                    await q.edit_message_text(
                        (q.message.text or "") + note,
                        parse_mode="HTML")
            except Exception:
                pass
            return
        if m is None or not isinstance(m.get("kickoff"),
                                       (int, float)):
            try:
                if q.message:
                    await q.message.reply_text(
                        "That match is no longer upcoming.")
            except Exception:
                pass
            return
        chat = state["chats"].setdefault(
            str(chat_id), {"alerted": {}, "follow": {},
                           "big": False})
        if not isinstance(chat.get("follow"), dict):
            chat["follow"] = {}
        chat["follow"][eid] = {
            "league": league,
            "league_name": str(m.get("league_name")
                               or LEAGUE_NAMES[league]),
            "home": str(m.get("home") or "?"),
            "away": str(m.get("away") or "?"),
            "kickoff": m["kickoff"], "sent": [], "done": False}
        _save_match_state()
        _ensure_match_loop(bot, context.application)
        # Confirm on the alert card itself (query already
        # answered at handler start, so a toast may not show).
        confirm = ("\n\n📺 <b>Following live score ✅</b> — "
                   "kick-off, goals, red cards, HT & FT "
                   "coming to you.")
        try:
            if q.message and q.message.photo:
                await q.edit_message_caption(
                    caption=(q.message.caption or "") + confirm,
                    parse_mode="HTML")
            elif q.message:
                await q.edit_message_text(
                    (q.message.text or "") + confirm,
                    parse_mode="HTML")
        except Exception:
            pass
    elif len(parts) == 4 and parts[1] == "fb" and parts[2] == "recent":
        await _show_football_recent(q, bot, parts[3])
    elif len(parts) == 3 and parts[1] == "fb":
        await _show_football_league(q, bot, parts[2])


logger = logging.getLogger(__name__)
_MATCH_FILE = (Path(__file__).resolve().parent.parent
               / "sports_watch.json")
_ALERT_WINDOW = 24 * 3600       # pre-match alert within 24h
_REMIND_WINDOW = 3600           # reminder 1h before kick-off
_match_state = None
_match_task = None

_BIG_CLUBS = {
    "real madrid", "barcelona", "atletico", "atletico madrid",
    "man city", "manchester city", "liverpool", "arsenal",
    "chelsea", "man united", "manchester united", "tottenham",
    "newcastle", "aston villa", "bayern", "bayern munich",
    "dortmund", "borussia dortmund", "psg", "paris saint-germain",
    "inter", "inter milan", "ac milan", "milan", "juventus",
    "napoli", "roma", "leverkusen", "bayer leverkusen",
    "rb leipzig", "leipzig", "marseille", "porto", "benfica",
    "sporting cp", "ajax", "celtic", "rangers",
}


def _norm_team(name):
    name = unicodedata.normalize("NFKD", name or "")
    name = "".join(c for c in name if not unicodedata.combining(c))
    return name.strip().lower()


def _is_big_match(home, away):
    h, a = _norm_team(home), _norm_team(away)
    if {h, a} == {"real madrid", "barcelona"}:
        return "EL CLASICO"
    if h in _BIG_CLUBS and a in _BIG_CLUBS:
        return "BIG MATCH"
    return ""


def _load_match_state():
    global _match_state
    if _match_state is None:
        _match_state = load_json_state(_MATCH_FILE) or {}
        if not isinstance(_match_state.get("chats"), dict):
            if _match_state:
                backup_corrupt_state(_MATCH_FILE)
            _match_state = {"chats": {}}
    return _match_state


def _save_match_state():
    if not save_json_state(_MATCH_FILE, _load_match_state()):
        logger.warning("sports watch save failed")


def _is_match_watching(chat_id):
    chat = _load_match_state()["chats"].get(str(chat_id))
    return isinstance(chat, dict) and chat.get("big", True) is not False


def _upcoming_big_matches():
    out = []
    today = datetime.now(timezone.utc).date()
    jobs = []
    for code, _name in LEAGUES:
        for offset in (0, 1):
            d = (today + timedelta(days=offset)).strftime("%Y%m%d")
            jobs.append((code, d))

    def _one(job):
        code, d = job
        try:
            data = _get_json(
                f"{ESPN}/soccer/{code}/scoreboard?dates={d}")
            events = data.get("events") \
                if isinstance(data, dict) else []
            return code, ([e for e in events
                           if isinstance(e, dict)]
                          if isinstance(events, list) else [])
        except Exception:
            return code, []

    with ThreadPoolExecutor(max_workers=3 if low_resource() else 10) as ex:
        results = list(ex.map(_one, jobs))
    now = time.time()
    seen = set()
    for code, events in results:
        for e in events:
            p = _espn_parts(e)
            if p["state"] != "pre":
                continue
            tag = _is_big_match(p["home"], p["away"])
            if not tag:
                continue
            try:
                kickoff = datetime.fromisoformat(
                    p["date"].replace("Z", "+00:00")).timestamp()
            except Exception:
                continue
            if not (0 < kickoff - now <= _ALERT_WINDOW):
                continue
            eid = str(e.get("id") or "")
            if not eid or eid in seen:
                continue
            seen.add(eid)
            out.append({
                "id": eid, "league": code,
                "league_name": LEAGUE_NAMES.get(code, code),
                "home": p["home"], "away": p["away"],
                "kickoff": kickoff, "tag": tag,
            })
    out.sort(key=lambda m: m["kickoff"])
    return out


def _prematch_text(m, reminder=False):
    when = datetime.fromtimestamp(
        m["kickoff"], DHAKA).strftime("%d %b %I:%M %p")
    head = ("⏰ <b>1 hour to kick-off!</b>" if reminder
            else f"🔔 <b>{m['tag']} — coming up!</b>")
    return (
        f"{head}\n\n"
        f"⚽ <b>{html.escape(m['home'])} vs "
        f"{html.escape(m['away'])}</b>\n"
        f"League: {html.escape(m['league_name'])}\n"
        f"🇧🇩 Bangladesh time: <b>{when}</b>\n\n"
        "Tap <b>📺 Follow Live Score</b> and I'll send you the "
        "important updates — kick-off, goals, red cards, "
        "half-time and full-time. 🔥")


def _prematch_kb(m):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "📺 Follow Live Score",
            callback_data=f"spt:follow:{m['league']}:{m['id']}"),
        InlineKeyboardButton(
            "🔕 Ignore",
            callback_data=f"spt:ignore:{m['league']}:{m['id']}"),
    ]])


async def _send_prematch(bot, chat_id, m, reminder=False):
    text = _prematch_text(m, reminder=reminder)
    kb = _prematch_kb(m)
    top = {"sport": "football",
           "title": f"{m['home']} vs {m['away']}",
           "subtitle": f"Football · {m['league_name']}",
           "big_value": datetime.fromtimestamp(
               m["kickoff"], DHAKA).strftime("%I:%M %p"),
           "big_label": "Kick-off (Bangladesh)",
           "badge": m["tag"],
           "rows": [("League", m["league_name"]),
                    ("Date", datetime.fromtimestamp(
                        m["kickoff"], DHAKA).strftime("%d %b %Y"))]}
    png = await asyncio.to_thread(_match_png, top)
    if png:
        try:
            await bot.send_photo(chat_id, io.BytesIO(png),
                                 caption=text, parse_mode="HTML",
                                 reply_markup=kb)
            return True
        except Exception:
            pass
    try:
        await bot.send_message(chat_id, text, parse_mode="HTML",
                               reply_markup=kb)
        return True
    except Exception as e:
        logger.warning("prematch alert to %s failed: %s", chat_id, e)
        return False


def _match_events(e):
    if not isinstance(e, dict):
        return []
    comps = e.get("competitions")
    comp = (comps[0] if isinstance(comps, list) and comps
            and isinstance(comps[0], dict) else {})
    team_names = {}
    competitors = comp.get("competitors")
    for t in competitors if isinstance(competitors, list) else []:
        if not isinstance(t, dict):
            continue
        team = t.get("team")
        if not isinstance(team, dict):
            team = {}
        team_names[str(team.get("id"))] = str(
            team.get("shortDisplayName") or "")
    out = []
    details = comp.get("details")
    for d in details if isinstance(details, list) else []:
        if not isinstance(d, dict):
            continue
        dtype_obj = d.get("type")
        dtype = str((dtype_obj.get("text")
                     if isinstance(dtype_obj, dict) else "") or "")
        low = dtype.lower()
        is_goal = "goal" in low or "penalty - scored" in low
        is_red = "red card" in low
        if not (is_goal or is_red):
            continue
        clock_obj = d.get("clock")
        clock = str((clock_obj.get("displayValue")
                     if isinstance(clock_obj, dict) else "") or "")
        involved = d.get("athletesInvolved")
        athletes = [str(a["displayName"]) for a in involved
                    if isinstance(a, dict)
                    and a.get("displayName")] \
            if isinstance(involved, list) else []
        team_obj = d.get("team")
        team = team_names.get(
            str(team_obj.get("id")
                if isinstance(team_obj, dict) else None), "")
        # Stable dedupe key: ESPN rewrites type text ("Goal" -> "Goal - Header") later;
        # minute + scorer + team never changes.
        minute = "".join(c for c in clock if c.isdigit())
        who_key = athletes[0] if athletes else team
        key = f"{'goal' if is_goal else 'red'}|{minute}|{who_key}|{team}"
        if is_goal:
            who = athletes[0] if athletes else team
            text = f"⚽ <b>GOAL!</b> {html.escape(who)}"
            if team:
                text += f" ({html.escape(team)})"
            if clock:
                text += f" · {html.escape(clock)}"
        else:
            who = athletes[0] if athletes else team
            text = f"🟥 <b>RED CARD!</b> {html.escape(who)}"
            if team:
                text += f" ({html.escape(team)})"
            if clock:
                text += f" · {html.escape(clock)}"
        out.append((key, text))
    return out


async def _follow_check(bot, boot=False):
    state = _load_match_state()
    now = time.time()
    changed = False
    by_league = {}
    for chat_key, chat in list(state["chats"].items()):
        if not isinstance(chat, dict):
            continue
        follow = chat.get("follow")
        if not isinstance(follow, dict):
            continue
        subs = chat.get("subs") if isinstance(
            chat.get("subs"), dict) else {}
        for eid, rec in list(follow.items()):
            if not isinstance(rec, dict) or rec.get("done"):
                continue
            if f"football:{rec.get('league')}:{eid}" in subs:
                continue
            if rec.get("league") not in LEAGUE_NAMES:
                continue
            kickoff = rec.get("kickoff")
            if not isinstance(kickoff, (int, float)):
                continue
            if now < kickoff - 600:
                continue
            day = datetime.fromtimestamp(
                kickoff, timezone.utc).strftime("%Y%m%d")
            by_league.setdefault((rec["league"], day), []).append(
                (chat_key, eid, rec))
    for (league, day), follows in by_league.items():
        try:
            data = await asyncio.to_thread(
                _get_json,
                f"{ESPN}/soccer/{league}/scoreboard?dates={day}")
            events = data.get("events") \
                if isinstance(data, dict) else []
            if not isinstance(events, list):
                events = []
        except Exception:
            continue
        by_id = {str(e.get("id")): e for e in events
                 if isinstance(e, dict)}
        for chat_key, eid, rec in follows:
            e = by_id.get(eid)
            if e is None:
                continue
            p = _espn_parts(e)
            try:
                chat_id = int(chat_key)
            except (TypeError, ValueError):
                continue
            title = (f"<b>{html.escape(str(rec.get('home') or '?'))} vs "
                     f"{html.escape(str(rec.get('away') or '?'))}</b>")
            score = html.escape(f"{p['hs'] or 0} - {p['as'] or 0}")
            if not isinstance(rec.get("sent"), list):
                rec["sent"] = []
            sent = rec["sent"]
            msgs = []
            if p["state"] == "in" and "kickoff" not in sent:
                msgs.append(("kickoff",
                             f"🟢 <b>Kick-off!</b> ⚽ {title}\n"
                             f"{html.escape(str(rec.get('league_name') or ''))} "
                             "is underway. 🔥"))
            events = _match_events(e)
            # ESPN lists goal detail before updating score; hold goal alerts until it
            # catches up (max 3 min) so the score line is right.
            goal_keys = [k for k, _t in events
                         if k.startswith("goal|")]
            try:
                score_goals = int(p["hs"] or 0) + int(p["as"] or 0)
            except (TypeError, ValueError):
                score_goals = len(goal_keys)
            if not isinstance(rec.get("pending"), dict):
                rec["pending"] = {}
            pending = rec["pending"]
            for key, text in events:
                if key in sent:
                    continue
                if key.startswith("goal|") and p["state"] == "in" \
                        and len(goal_keys) > score_goals:
                    first = pending.setdefault(key, now)
                    if now - first < 180:
                        continue
                pending.pop(key, None)
                msgs.append((key, f"{text}\n⚽ {title} · "
                                  f"<b>{score}</b>"))
            detail = (p["detail"] or "").lower()
            if p["state"] == "in" and detail in (
                    "ht", "half time", "halftime") \
                    and "ht" not in sent:
                msgs.append(("ht",
                             f"⏸️ <b>Half-time</b> ⚽ {title} · "
                             f"<b>{score}</b>"))
            if p["state"] == "post" and "ft" not in sent:
                msgs.append(("ft",
                             f"🏁 <b>Full-time!</b> ⚽ {title}\n"
                             f"Final score: <b>{score}</b> 🔥"))
            kickoff = rec.get("kickoff")
            if boot and msgs and missed_during_offline(kickoff) \
                    and queue_catchup(
                        bot, chat_id,
                        offline_label(kickoff) + "\n\n"
                        + "\n\n".join(t for _k, t in msgs),
                        scheduled_ts=kickoff):
                sent += [k for k, _t in msgs]
                changed = True
                msgs = []
            for key, text in msgs:
                try:
                    await bot.send_message(
                        chat_id, text, parse_mode="HTML")
                    sent.append(key)
                    changed = True
                except Exception:
                    pass
            if p["state"] == "post" and "ft" in sent:
                rec["done"] = True
                changed = True
    for chat in state["chats"].values():
        if not isinstance(chat, dict):
            continue
        for store in ("follow", "alerted"):
            records = chat.get(store)
            if not isinstance(records, dict):
                continue
            for eid in list(records):
                rec = records[eid]
                kickoff = (rec.get("kickoff")
                           if isinstance(rec, dict) else None)
                if (not isinstance(kickoff, (int, float))
                        or now - kickoff > 3 * 86400):
                    del records[eid]
                    changed = True
    if changed:
        _save_match_state()


async def _prematch_check(bot, boot=False):
    state = _load_match_state()
    if not state["chats"]:
        return
    try:
        matches = await asyncio.to_thread(_upcoming_big_matches)
    except Exception as e:
        logger.warning("big match scan failed: %s", e)
        return
    now = time.time()
    changed = False
    for chat_key, chat in list(state["chats"].items()):
        if not isinstance(chat, dict) or chat.get("big", True) is False:
            continue
        if not isinstance(chat.get("alerted"), dict):
            chat["alerted"] = {}
        if not isinstance(chat.get("follow"), dict):
            chat["follow"] = {}
        alerted = chat["alerted"]
        follow = chat["follow"]
        for m in matches:
            rec = alerted.get(m["id"])
            if rec is not None and not isinstance(rec, dict):
                rec = None
            if rec is None:
                if await _send_prematch(bot, int(chat_key), m):
                    alerted[m["id"]] = {
                        "kickoff": m["kickoff"], "reminded": False,
                        "ignored": False, "match": m}
                    changed = True
                continue
            if (not rec.get("reminded") and not rec.get("ignored")
                    and m["id"] not in follow
                    and 0 < m["kickoff"] - now <= _REMIND_WINDOW):
                sched = m["kickoff"] - _REMIND_WINDOW
                queued = boot and missed_during_offline(sched) \
                    and queue_catchup(
                        bot, int(chat_key),
                        offline_label(sched) + "\n\n"
                        + _prematch_text(m, reminder=True),
                        buttons=_prematch_kb(m).inline_keyboard,
                        scheduled_ts=sched)
                if queued or await _send_prematch(
                        bot, int(chat_key), m, reminder=True):
                    rec["reminded"] = True
                    changed = True
    if changed:
        _save_match_state()


async def _match_loop(bot):
    await asyncio.sleep(3)
    last_prematch = 0.0
    catchup = True
    while True:
        try:
            await _subs_check(bot, catchup=catchup)
            await _follow_check(bot, boot=catchup)
            catchup = False
            if time.time() - last_prematch >= (3600 if low_resource() else 1800):
                await _prematch_check(bot, boot=last_prematch == 0)
                last_prematch = time.time()
        except Exception as e:
            logger.warning("match loop error: %s", e)
        await asyncio.sleep(_next_sleep())


def _ensure_match_loop(bot, app=None):
    global _match_task
    if _match_task is None or _match_task.done():
        try:
            # Application.create_task is reliable under PTB polling on phone;
            # plain asyncio tasks were lost there (see reminders/management).
            if app is not None:
                _match_task = app.create_task(_match_loop(bot))
            else:
                _match_task = asyncio.create_task(
                    _match_loop(bot))
        except RuntimeError:
            pass


async def _toggle_match_alerts(update, context):
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        return None, ("🔔 Big Match Alerts work in private chat — "
                      "open me in DM and tap the button there.")
    state = _load_match_state()
    key = str(chat.id)
    existing = state["chats"].get(key)
    if isinstance(existing, dict) \
            and existing.get("big", True) is not False:
        existing["big"] = False
        _save_match_state()
        return False, None
    if isinstance(existing, dict):
        existing["big"] = True
        existing.setdefault("alerted", {})
        existing.setdefault("follow", {})
    else:
        state["chats"][key] = {"alerted": {}, "follow": {},
                               "big": True, "since": time.time()}
    _save_match_state()
    _ensure_match_loop(context.bot, context.application)
    return True, None


async def matchalerts_cmd(update: Update,
                          context: ContextTypes.DEFAULT_TYPE):
    arg = (context.args[0].lower() if context.args else "")
    chat = update.effective_chat
    watching = bool(chat) and _is_match_watching(chat.id)
    if arg in ("on", "off") and (arg == "on") == watching:
        await update.message.reply_text(
            "🔔 Big Match Alerts are already "
            + ("ON ✅" if watching else "OFF."))
        return
    if not arg:
        await update.message.reply_text(
            "🔔 <b>Big Match Alerts</b>\n\n"
            f"Status: <b>{'ON ✅' if watching else 'OFF'}</b>\n\n"
            "Before a big football match (La Liga, Premier "
            "League, UEFA, El Clasico...) I message you myself "
            "with the Bangladesh kick-off time. Tap 📺 Follow "
            "Live Score and I'll send kick-off, goals, red "
            "cards, half-time and full-time.\n\n"
            "<code>/matchalerts on</code> — turn on\n"
            "<code>/matchalerts off</code> — turn off",
            parse_mode="HTML")
        return
    result, error = await _toggle_match_alerts(update, context)
    if error:
        await update.message.reply_text(error)
        return
    if result:
        await update.message.reply_text(
            "🔔 <b>Big Match Alerts ON!</b> ✅\n\n"
            "I'll message you before every big match with the "
            "Bangladesh time. Checking what's coming up now…",
            parse_mode="HTML")
        p = await Progress.send(
            update.message, "🔔 <b>Big Match Alerts</b>",
            "Checking what's coming up…")
        try:
            await _prematch_check(context.bot)
        finally:
            await p.finish()
    else:
        await update.message.reply_text(
            "🔕 Big Match Alerts OFF. Turn them back on with "
            "<code>/matchalerts on</code>.", parse_mode="HTML")


BD_LEAGUE = "bd.1"
BD_TSDB_ID = "5078"
BD_LEAGUE_NAME = "🇧🇩 Bangladesh Premier League"
_SUB_LEAGUES = {"football": set(LEAGUE_NAMES) | {BD_LEAGUE},
                "cricket": {"major"}, "wwe": {"wwe"}}
_STREAM_HOSTS = {"youtube.com", "www.youtube.com", "youtu.be",
                 "fifa.com", "www.fifa.com", "plus.fifa.com",
                 "uefa.tv", "www.uefa.tv", "icc.tv", "www.icc.tv"}


def _parse_sub_id(raw):
    if not isinstance(raw, str) or len(raw) > 80:
        return None
    parts = raw.strip().split(":")
    if len(parts) != 3:
        return None
    sport, league, eid = parts
    if sport not in _SUB_LEAGUES or league not in _SUB_LEAGUES[sport]:
        return None
    if sport in ("football", "wwe"):
        if not re.fullmatch(r"[0-9]{1,20}", eid):
            return None
    elif not re.fullmatch(r"[0-9a-f]{8}", eid):
        return None
    return sport, league, eid


def parse_deep_sub(payload):
    if not isinstance(payload, str) or not payload.startswith("spsub_") \
            or len(payload) > 64 \
            or not re.fullmatch(r"[A-Za-z0-9_-]+", payload):
        return None
    bits = payload[6:].split("-")
    if len(bits) < 3:
        return None
    sport, eid = bits[0], bits[-1]
    league = "-".join(bits[1:-1]).replace("_", ".")
    parsed = _parse_sub_id(f"{sport}:{league}:{eid}")
    return f"{sport}:{league}:{eid}" if parsed else None


def _cricket_event_id(m):
    raw = f"{m.get('url') or ''}|{m.get('time') or ''}"
    if raw == "|":
        raw = f"{m.get('home_slug')}|{m.get('away_slug')}|{m.get('time')}"
    h = 2166136261
    for b in raw.encode("utf-8"):
        h = ((h ^ b) * 16777619) & 0xFFFFFFFF
    return f"{h:08x}"


def _fb_entry(e, league):
    p = _espn_parts(e)
    return {"key": f"football:{league}:{e.get('id')}",
            "label": f"{p['home']} v {p['away']}"}


def _cr_entry(m):
    return {"key": f"cricket:major:{_cricket_event_id(m)}",
            "label": f"{m.get('home') or '?'} v {m.get('away') or '?'}"}


def _wwe_entry(ev):
    return {"key": f"wwe:wwe:{ev.get('idEvent')}",
            "label": str(ev.get("strEvent") or "WWE Show")}


def _chat_state(chat_id, create=False):
    state = _load_match_state()
    chat = state["chats"].get(str(chat_id))
    if not isinstance(chat, dict):
        if not create:
            return None
        chat = {"alerted": {}, "follow": {}, "subs": {},
                "big": False, "since": time.time()}
        state["chats"][str(chat_id)] = chat
    for k in ("alerted", "follow", "subs"):
        if not isinstance(chat.get(k), dict):
            chat[k] = {}
    return chat


def _is_subscribed(chat_id, key):
    chat = _chat_state(chat_id) if chat_id else None
    return bool(chat and key in chat["subs"])


def _sub_button(entry, chat_id, origin):
    key = entry["key"]
    on = _is_subscribed(chat_id, key)
    label = entry["label"][:40]
    return InlineKeyboardButton(
        f"{'🔕' if on else '🔔'} {label}",
        callback_data=f"spt:{'unsub' if on else 'sub'}:{key}|{origin}")


def _official_stream(obj, depth=0):
    if depth > 6:
        return ""
    if isinstance(obj, dict):
        href = obj.get("href") or obj.get("url")
        hint = " ".join(str(obj.get(k) or "") for k in
                        ("text", "rel", "name", "type")).lower()
        if isinstance(href, str) and any(
                w in hint for w in ("live", "stream", "watch")):
            host = href.split("/")[2].lower() if "://" in href else ""
            if host in _STREAM_HOSTS and (
                    host not in ("youtube.com", "www.youtube.com",
                                 "youtu.be")
                    or "official" in hint):
                return href
        for v in obj.values():
            found = _official_stream(v, depth + 1)
            if found:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _official_stream(v, depth + 1)
            if found:
                return found
    return ""


def _ts(iso):
    try:
        dt = datetime.fromisoformat(
            str(iso).replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def _football_snapshot(e, league):
    p = _espn_parts(e)
    return {"sport": "football", "league": league,
            "event_id": str(e.get("id") or ""),
            "home": p["home"], "away": p["away"],
            "title": f"{p['home']} vs {p['away']}",
            "league_name": LEAGUE_NAMES.get(league, league),
            "start": _ts(p["date"]), "state": p["state"] or "pre",
            "score": f"{p['hs'] or 0} - {p['as'] or 0}",
            "detail": p["detail"], "clock": p["clock"],
            "events": _match_events(e),
            "stream": _official_stream(e)}


def _cricket_snapshot(m):
    st = str(m.get("status") or "").lower()
    state = ("in" if st == "live" else
             "post" if st in ("finished", "complete", "completed")
             else "pre")
    s1 = str(m.get("home_score") or "").strip()
    s2 = str(m.get("away_score") or "").strip()
    score = " · ".join(x for x in (s1, s2) if x not in ("", "-"))
    return {"sport": "cricket", "league": "major",
            "event_id": _cricket_event_id(m),
            "home": str(m.get("home") or "?"),
            "away": str(m.get("away") or "?"),
            "title": f"{m.get('home') or '?'} vs {m.get('away') or '?'}",
            "league_name": str(m.get("competition") or "Cricket"),
            "start": _ts(m.get("time")), "state": state,
            "score": score, "detail": str(m.get("status_text") or ""),
            "home_score": s1, "away_score": s2,
            "events": [], "stream": _official_stream(m)}


def _wwe_snapshot(ev, past=False):
    start = _ts(ev.get("strTimestamp") or ev.get("dateEvent"))
    result = str(ev.get("strResult") or "").strip()
    state = "post" if past or result else "pre"
    if state == "pre" and start and time.time() >= start:
        state = "in"
    return {"sport": "wwe", "league": "wwe",
            "event_id": str(ev.get("idEvent") or ""),
            "home": str(ev.get("strEvent") or "WWE Show"), "away": "",
            "title": str(ev.get("strEvent") or "WWE Show"),
            "league_name": "WWE", "start": start, "state": state,
            "score": result, "detail": result,
            "matches": _wwe_matches(ev, limit=6),
            "events": [], "stream": ""}


def _bd_snapshot(ev):
    if not isinstance(ev, dict) \
            or str(ev.get("idLeague")) != BD_TSDB_ID:
        return None
    start = _ts(ev.get("strTimestamp"))
    if start is None and ev.get("dateEvent"):
        start = _ts(f"{ev['dateEvent']}T"
                    f"{ev.get('strTime') or '00:00:00'}+00:00")
    status = str(ev.get("strStatus") or "").strip()
    hs, as_ = ev.get("intHomeScore"), ev.get("intAwayScore")
    score = (f"{hs} - {as_}" if hs is not None and as_ is not None
             else "")
    now = time.time()
    if status.upper() in ("FT", "AET", "PEN", "MATCH FINISHED"):
        state = "post"
    elif start and now >= start:
        state = "post" if score and now > start + 4 * 3600 else "in"
    else:
        state = "pre"
    home = str(ev.get("strHomeTeam") or "?")
    away = str(ev.get("strAwayTeam") or "?")
    return {"sport": "football", "league": BD_LEAGUE,
            "event_id": str(ev.get("idEvent") or ""),
            "home": home, "away": away,
            "title": f"{home} vs {away}",
            "league_name": BD_LEAGUE_NAME,
            "start": start, "state": state, "score": score,
            "detail": status, "clock": "", "events": [],
            "stream": ""}


def _fetch_snapshot(sport, league, eid):
    if sport == "football" and league == BD_LEAGUE:
        d = _get_json(f"{THESPORTSDB}/lookupevent.php?id={eid}")
        evs = d.get("events") if isinstance(d, dict) else None
        ev = evs[0] if isinstance(evs, list) and evs else None
        if not isinstance(ev, dict) \
                or str(ev.get("idEvent")) != eid:
            return None
        return _bd_snapshot(ev)
    if sport == "football":
        d = _get_json(f"{ESPN}/soccer/{league}/summary?event={eid}")
        header = d.get("header") if isinstance(d, dict) else None
        comps = header.get("competitions") if isinstance(header, dict) else None
        comp = comps[0] if isinstance(comps, list) and comps else None
        if not isinstance(comp, dict) or str(header.get("id")) != eid:
            return None
        details = []
        for k in d.get("keyEvents") or []:
            if not isinstance(k, dict):
                continue
            details.append({
                "type": k.get("type"), "clock": k.get("clock"),
                "team": k.get("team"),
                "athletesInvolved": [
                    x.get("athlete") for x in k.get("participants") or []
                    if isinstance(x, dict)]})
        comp = dict(comp, details=details)
        e = {"id": eid, "date": comp.get("date"),
             "status": comp.get("status"), "competitions": [comp],
             "links": d.get("links") or []}
        return _football_snapshot(e, league)
    if sport == "cricket":
        m = next((x for x in _cricket_raw()
                  if _cricket_event_id(x) == eid), None)
        return _cricket_snapshot(m) if m else None
    nxt, past = _wwe_events()
    ev = next((x for x in nxt if str(x.get("idEvent")) == eid), None)
    if ev:
        return _wwe_snapshot(ev)
    ev = next((x for x in past if str(x.get("idEvent")) == eid), None)
    return _wwe_snapshot(ev, past=True) if ev else None


def _sub_record(snap):
    sent = []
    if snap["state"] in ("in", "post"):
        sent += ["start", "reminder"]
        sent += [k for k, _t in snap.get("events") or []]
        if "half" in (snap.get("detail") or "").lower() \
                or snap.get("detail") == "HT":
            sent.append("ht")
    elif snap.get("start") and snap["start"] - time.time() <= 3600:
        sent.append("reminder")
    return {"sport": snap["sport"], "league": snap["league"],
            "event_id": snap["event_id"], "home": snap["home"],
            "away": snap["away"], "title": snap["title"],
            "league_name": snap["league_name"],
            "start": snap.get("start"), "state": snap["state"],
            "sent": sent, "pending": {},
            "last": {k: snap.get(k) for k in
                     ("score", "detail", "home_score", "away_score")},
            "checked_at": time.time(), "created": time.time()}


def _when(ts):
    if not isinstance(ts, (int, float)):
        return "TBA"
    return datetime.fromtimestamp(ts, DHAKA).strftime("%d %b %I:%M %p")


def _sub_text(snap, already=False):
    icon = {"football": "⚽", "cricket": "🏏", "wwe": "🤼"}[snap["sport"]]
    head = ("📌 <b>Already subscribed</b>" if already
            else "🔔 <b>Subscribed!</b> ✅")
    lines = [head, "",
             f"{icon} <b>{html.escape(snap['title'])}</b>",
             f"League: {html.escape(snap['league_name'])}",
             f"🇧🇩 Start (Dhaka): <b>{_when(snap.get('start'))}</b>"]
    if snap["state"] == "in":
        lines.append(f"🔴 Live now"
                     + (f" · <b>{html.escape(snap['score'])}</b>"
                        if snap.get("score") else ""))
    if snap.get("league") == BD_LEAGUE:
        lines += ["",
                  "I'll ping you 1 hour before, at kick-off and "
                  "with the final result — even if I was "
                  "offline, you'll get a catch-up. (No live "
                  "score feed for this league, so no goal "
                  "alerts.) 🇧🇩"]
    else:
        lines += ["",
                  "I'll ping you 1 hour before, at the start, on "
                  "big moments and with the final result — even "
                  "if I was offline, you'll get a catch-up. 🔥"]
    return "\n".join(lines)


def _sub_kb(snap):
    rows = []
    if snap.get("stream"):
        rows.append([InlineKeyboardButton(
            "📺 Official Free Stream", url=snap["stream"])])
    rows.append([InlineKeyboardButton(
        "📌 My Subscriptions", callback_data="spt:subs")])
    return InlineKeyboardMarkup(rows)


async def subscribe_chat(chat_id, raw, app=None, bot=None):
    parsed = _parse_sub_id(raw)
    if not parsed:
        return False, "⚠️ That match link didn't look right.", None
    sport, league, eid = parsed
    key = f"{sport}:{league}:{eid}"
    chat = _chat_state(chat_id) or {"subs": {}}
    try:
        snap = await asyncio.to_thread(_fetch_snapshot, sport, league, eid)
    except Exception as e:
        logger.warning("subscribe fetch failed: %s", e)
        snap = None
    if snap is None:
        return False, ("❌ I couldn't confirm that match with the "
                       "live feed — try again from /sports."), None
    if snap["state"] == "post":
        score = f" · <b>{html.escape(snap['score'])}</b>" \
            if snap.get("score") else ""
        return False, (f"✅ <b>{html.escape(snap['title'])}</b> "
                       f"already finished{score}."), snap
    already = key in chat["subs"]
    if not already:
        if len(chat["subs"]) >= 50:
            return False, "📌 Subscription limit reached (50).", snap
        chat = _chat_state(chat_id, create=True)
        chat["subs"][key] = _sub_record(snap)
        follow = chat.get("follow") or {}
        follow.pop(eid, None)
        _save_match_state()
    if bot is not None:
        _ensure_match_loop(bot, app)
    return True, _sub_text(snap, already), snap


def unsubscribe_chat(chat_id, raw):
    if not _parse_sub_id(raw):
        return False
    chat = _chat_state(chat_id)
    if chat and raw in chat["subs"]:
        del chat["subs"][raw]
        _save_match_state()
        return True
    return False


async def _toggle_sub_callback(update, context, data):
    q = update.callback_query
    action, rest = data.split(":", 2)[1], data.split(":", 2)[2]
    key, _, origin = rest.partition("|")
    chat = q.message.chat if q.message else None
    if chat is None or chat.type != "private":
        await q.answer("Subscriptions work in private chat — "
                       "open me in DM 🙂", show_alert=True)
        return
    if action == "unsub":
        ok = unsubscribe_chat(chat.id, key)
        await q.answer("🔕 Unsubscribed." if ok
                       else "Not subscribed to that match.")
    else:
        ok, msg, _snap = await subscribe_chat(
            chat.id, key, context.application, context.bot)
        await q.answer("🔔 Subscribed! Alerts on ✅" if ok
                       else "Couldn't subscribe — see chat.",
                       show_alert=not ok)
        if not ok:
            await context.bot.send_message(
                chat.id, msg, parse_mode="HTML")
            return
    league = key.split(":")[1] if key.count(":") == 2 else "eng.1"
    if league == BD_LEAGUE:
        text, kb = _subs_view(chat.id)
        await _show(q, context.bot, text, kb)
    elif origin == "f":
        await _show_football_league(q, context.bot, league)
    elif origin == "c":
        await _show_cricket(q, context.bot)
    elif origin == "w":
        await _show_wwe(q, context.bot)
    elif origin == "s":
        text, kb = _subs_view(chat.id)
        await _show(q, context.bot, text, kb)
    else:
        await _show_hot(q, context.bot)


def _subs_view(chat_id):
    chat = _chat_state(chat_id) if chat_id else None
    subs = [r for r in (chat or {}).get("subs", {}).values()
            if isinstance(r, dict)]
    subs.sort(key=lambda r: r.get("start") or 0)
    if not subs:
        return ("📌 <b>My Subscriptions</b>\n\n"
                "No matches subscribed yet. Open /sports and "
                "tap 🔔 on any match — I'll alert you before "
                "it starts, on big moments and at the result.",
                InlineKeyboardMarkup([[InlineKeyboardButton(
                    "🏟️ Open Sports", callback_data="spt:hot")]]))
    icons = {"football": "⚽", "cricket": "🏏", "wwe": "🤼"}
    lines = ["📌 <b>My Subscriptions</b>", ""]
    rows = []
    for r in subs[:20]:
        lines.append(
            f"{icons.get(r.get('sport'), '🏟️')} "
            f"<b>{html.escape(str(r.get('title') or '?'))}</b>\n"
            f"      {html.escape(str(r.get('league_name') or ''))}"
            f" · 🇧🇩 {_when(r.get('start'))}")
        key = f"{r.get('sport')}:{r.get('league')}:{r.get('event_id')}"
        rows.append([InlineKeyboardButton(
            f"🔕 {str(r.get('title') or '?')[:40]}",
            callback_data=f"spt:unsub:{key}|s")])
    if len(subs) > 20:
        lines += ["", f"<i>…and {len(subs) - 20} more.</i>"]
    rows.append([InlineKeyboardButton("« Back",
                                      callback_data="spt:hot")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def mysubs_cmd(update: Update,
                     context: ContextTypes.DEFAULT_TYPE):
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        await update.message.reply_text(
            "📌 Subscriptions live in private chat — open me in DM 🙂")
        return
    text, kb = _subs_view(chat.id)
    await update.message.reply_text(text, parse_mode="HTML",
                                    reply_markup=kb)


async def handle_start_payload(update, context, payload):
    chat = update.effective_chat
    if chat is None or chat.type != "private":
        await update.message.reply_text(
            "🔔 Match subscriptions work in private chat 🙂")
        return
    key = parse_deep_sub(payload)
    if not key:
        await update.message.reply_text(
            "⚠️ That match link didn't look right — open "
            "/sports and tap 🔔 on the match.")
        return
    p = await Progress.send(update.message, "🔔 <b>Match Alerts</b>",
                            "Confirming the match…")
    ok, msg, snap = await subscribe_chat(
        chat.id, key, context.application, context.bot)
    await p.finish()
    await update.message.reply_text(
        msg, parse_mode="HTML",
        reply_markup=_sub_kb(snap) if ok and snap else None)


def _score_parts(score):
    m = re.match(r"\s*(\d+)(?:/(\d+))?", str(score or ""))
    if not m:
        return None, None
    return int(m.group(1)), int(m.group(2) or 0)


def _sub_events(rec, snap, now):
    sent = rec.setdefault("sent", [])
    title = f"<b>{html.escape(snap['title'])}</b>"
    icon = {"football": "⚽", "cricket": "🏏", "wwe": "🤼"}[snap["sport"]]
    msgs = []
    start = snap.get("start") or rec.get("start")
    if snap["state"] == "pre" and isinstance(start, (int, float)) \
            and 0 < start - now <= 3600 and "reminder" not in sent:
        msgs.append(("reminder",
                     f"⏰ <b>1 hour to go!</b> {icon} {title}\n"
                     f"{html.escape(snap['league_name'])} · "
                     f"🇧🇩 <b>{_when(start)}</b> Dhaka"))
    if snap["state"] in ("in", "post") and "start" not in sent:
        word = {"football": "Kick-off!", "cricket": "Match started!",
                "wwe": "Show started!"}[snap["sport"]]
        msgs.append(("start", f"🟢 <b>{word}</b> {icon} {title}\n"
                              f"{html.escape(snap['league_name'])} "
                              "is underway. 🔥"))
    if snap["sport"] == "football":
        events = snap.get("events") or []
        goal_keys = [k for k, _t in events if k.startswith("goal|")]
        total = sum(int(x) for x in snap["score"].split(" - ")
                    if x.strip().isdigit())
        pending = rec.setdefault("pending", {})
        for key, text in events:
            if key in sent:
                continue
            if key.startswith("goal|") and snap["state"] == "in" \
                    and len(goal_keys) > total:
                if now - pending.setdefault(key, now) < 180:
                    continue
            pending.pop(key, None)
            msgs.append((key, f"{text}\n⚽ {title} · "
                              f"<b>{html.escape(snap['score'])}</b>"))
        detail = (snap.get("detail") or "").lower()
        if snap["state"] == "in" and detail in ("ht", "half time",
                                                "halftime") \
                and "ht" not in sent:
            msgs.append(("ht", f"⏸️ <b>Half-time</b> ⚽ {title} · "
                               f"<b>{snap['score']}</b>"))
        if snap["state"] == "post" and "ft" not in sent:
            msgs.append(("ft", f"🏁 <b>Full-time!</b> ⚽ {title}"
                               + (f"\nFinal score: "
                                  f"<b>{html.escape(snap['score'])}</b> 🔥"
                                  if snap.get("score") else
                                  "\nMatch finished 🔥")))
    elif snap["sport"] == "cricket":
        last = rec.get("last") or {}
        for side in ("home", "away"):
            runs, wkts = _score_parts(snap.get(f"{side}_score"))
            old_runs, old_wkts = _score_parts(last.get(f"{side}_score"))
            team = html.escape(snap[side])
            if wkts is not None and old_wkts is not None \
                    and wkts > old_wkts and snap["state"] == "in":
                key = f"wicket|{side}|{wkts}"
                if key not in sent:
                    msgs.append((key,
                                 f"🏏 <b>Wicket!</b> {team} "
                                 f"{html.escape(snap[f'{side}_score'])}\n"
                                 f"{title}"
                                 + (f" · {html.escape(snap['score'])}"
                                    if snap["score"] else "")))
            if runs is not None and old_runs is not None:
                for mark in (50, 100, 150, 200, 250, 300):
                    if old_runs < mark <= runs:
                        key = f"milestone|{side}|{mark}"
                        if key not in sent:
                            msgs.append((key,
                                         f"🏏 <b>{mark} up!</b> {team} "
                                         f"{html.escape(snap[f'{side}_score'])}\n{title}"))
        detail = snap.get("detail") or ""
        if detail and detail != last.get("detail") \
                and snap["state"] == "in" \
                and "innings" in detail.lower():
            key = f"innings|{detail.lower()}"
            if key not in sent:
                msgs.append((key, f"🏏 <b>{html.escape(detail)}</b>\n"
                                  f"{title}"
                                  + (f" · {html.escape(snap['score'])}"
                                     if snap["score"] else "")))
        if snap["state"] == "post" and "result" not in sent:
            msgs.append(("result",
                         f"🏁 <b>Result!</b> 🏏 {title}\n"
                         + (f"Score: <b>{html.escape(snap['score'])}</b>\n"
                            if snap["score"] else "")
                         + (html.escape(detail) if detail
                            and detail.lower() != "finished" else "")))
    else:
        if snap["state"] == "post" and "result" not in sent:
            body = snap.get("score") or ""
            if not body and snap.get("matches"):
                body = "\n".join(snap["matches"][:4])
            msgs.append(("result",
                         f"🏁 <b>Show finished!</b> 🤼 {title}"
                         + (f"\n{html.escape(body)}" if body else "")))
    return msgs


def _is_finished(snap, sent):
    if snap["state"] != "post":
        return False
    return ("ft" in sent if snap["sport"] == "football"
            else "result" in sent)


async def _subs_check(bot, catchup=False):
    state = _load_match_state()
    now = time.time()
    due = []
    for chat_key, chat in list(state["chats"].items()):
        if not isinstance(chat, dict):
            continue
        subs = chat.get("subs")
        if not isinstance(subs, dict):
            continue
        for key, rec in list(subs.items()):
            if not isinstance(rec, dict):
                continue
            start = rec.get("start")
            if isinstance(start, (int, float)) \
                    and start - now > 3700:
                continue
            due.append((chat_key, key, rec))
    if not due:
        return
    snaps = {}
    fb_jobs = {}
    for _ck, key, rec in due:
        if rec.get("sport") == "football" \
                and rec.get("league") != BD_LEAGUE:
            day = datetime.fromtimestamp(
                rec.get("start") or now, timezone.utc).strftime("%Y%m%d")
            fb_jobs.setdefault((rec.get("league"), day), []).append(key)
    for (league, day), keys in fb_jobs.items():
        try:
            data = await asyncio.to_thread(
                _get_json, f"{ESPN}/soccer/{league}/scoreboard?dates={day}")
            events = data.get("events") if isinstance(data, dict) else []
        except Exception:
            events = []
        by_id = {str(e.get("id")): e for e in events or []
                 if isinstance(e, dict)}
        for key in keys:
            eid = key.rsplit(":", 1)[-1]
            if eid in by_id:
                snaps[key] = _football_snapshot(by_id[eid], league)
    for _ck, key, rec in due:
        if rec.get("league") == BD_LEAGUE and key not in snaps:
            try:
                snap = await asyncio.to_thread(
                    _fetch_snapshot, "football", BD_LEAGUE,
                    str(rec.get("event_id") or ""))
            except Exception:
                snap = None
            if snap:
                snaps[key] = snap
    if any(r.get("sport") == "cricket" for _c, _k, r in due):
        try:
            for m in await asyncio.to_thread(_cricket_raw):
                snaps[f"cricket:major:{_cricket_event_id(m)}"] = \
                    _cricket_snapshot(m)
        except Exception:
            pass
    if any(r.get("sport") == "wwe" for _c, _k, r in due):
        try:
            nxt, past = await asyncio.to_thread(_wwe_events)
            for ev in nxt:
                snaps[f"wwe:wwe:{ev.get('idEvent')}"] = _wwe_snapshot(ev)
            for ev in past:
                snaps[f"wwe:wwe:{ev.get('idEvent')}"] = \
                    _wwe_snapshot(ev, past=True)
        except Exception:
            pass
    changed = False
    for chat_key, key, rec in due:
        snap = snaps.get(key)
        if snap is None:
            start = rec.get("start")
            if catchup or (isinstance(start, (int, float))
                           and now - start > 6 * 3600):
                parsed = _parse_sub_id(key)
                if parsed:
                    try:
                        snap = await asyncio.to_thread(
                            _fetch_snapshot, *parsed)
                    except Exception:
                        snap = None
            if snap is None:
                if isinstance(start, (int, float)) \
                        and now - start > 7 * 86400:
                    chat = state["chats"].get(chat_key) or {}
                    (chat.get("subs") or {}).pop(key, None)
                    changed = True
                continue
        sent = rec.setdefault("sent", [])
        msgs = _sub_events(rec, snap, now)
        gap = now - float(rec.get("checked_at") or now)
        bundle = catchup or gap > 900
        delivered = True
        start_ts = snap.get("start") or rec.get("start")
        if msgs and catchup and missed_during_offline(start_ts) \
                and queue_catchup(
                    bot, int(chat_key),
                    offline_label(start_ts) + "\n\n"
                    + "\n\n".join(t for _k, t in msgs),
                    buttons=_sub_kb(snap).inline_keyboard,
                    scheduled_ts=start_ts):
            sent += [k for k, _t in msgs]
        elif msgs and bundle and len(msgs) > 1:
            head = (offline_label(start_ts)
                    if missed_during_offline(start_ts) else
                    "📬 <b>Catch-up — while I was off</b>")
            lines = [head, ""]
            lines += [t for _k, t in msgs]
            if snap.get("score") and snap["state"] != "pre":
                lines += ["", f"Now: <b>{html.escape(snap['score'])}</b>"
                          f" · {html.escape(snap['detail'] or snap['state'])}"]
            try:
                await bot.send_message(int(chat_key), "\n".join(lines),
                                       parse_mode="HTML",
                                       reply_markup=_sub_kb(snap))
                sent += [k for k, _t in msgs]
            except Exception:
                delivered = False
        else:
            for k, text in msgs:
                try:
                    await bot.send_message(
                        int(chat_key), text, parse_mode="HTML",
                        reply_markup=_sub_kb(snap)
                        if k in ("reminder", "start") else None)
                    sent.append(k)
                except Exception:
                    delivered = False
                    break
        if msgs:
            changed = True
        if rec.get("state") != snap["state"]:
            changed = True
        rec["state"] = snap["state"]
        rec["start"] = snap.get("start") or rec.get("start")
        rec["last"] = {k: snap.get(k) for k in
                       ("score", "detail", "home_score", "away_score")}
        rec["checked_at"] = now
        rec["sent"] = sent[-200:]
        if delivered and _is_finished(snap, rec["sent"]):
            chat = state["chats"].get(chat_key) or {}
            (chat.get("subs") or {}).pop(key, None)
            changed = True
    if changed:
        _save_match_state()


def _next_sleep():
    now = time.time()
    state = _load_match_state()
    for chat in state["chats"].values():
        if not isinstance(chat, dict):
            continue
        records = list((chat.get("subs") or {}).values()) \
            if isinstance(chat.get("subs"), dict) else []
        records += list((chat.get("follow") or {}).values()) \
            if isinstance(chat.get("follow"), dict) else []
        for rec in records:
            if not isinstance(rec, dict) or rec.get("done"):
                continue
            start = rec.get("start") or rec.get("kickoff")
            if isinstance(start, (int, float)) \
                    and start - 4200 <= now <= start + 6 * 3600:
                return 60
    return 900 if low_resource() else 300


def register(app):
    app.add_handler(CommandHandler("sports", sports_cmd))
    app.add_handler(CommandHandler("live", sports_cmd))
    app.add_handler(CommandHandler("matchalerts", matchalerts_cmd))
    app.add_handler(CommandHandler("mysubs", mysubs_cmd))
    app.add_handler(CallbackQueryHandler(
        sports_callback, pattern="^spt:"))
    old_post_init = getattr(app, "post_init", None)

    async def _sports_post_init(application):
        if old_post_init is not None:
            await old_post_init(application)
        _ensure_match_loop(application.bot, application)

    try:
        app.post_init = _sports_post_init
    except Exception:
        pass
