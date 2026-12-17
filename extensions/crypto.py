import asyncio
import html
import io
import math
import re
import time
from datetime import datetime, timezone
from pathlib import Path

from telegram import (
    InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto, Update,
)
from telegram.error import BadRequest, TimedOut
from telegram.ext import (
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
)

from extensions.common import Progress, render_card

VISION = "https://data-api.binance.vision"
FAPI = "https://fapi.binance.com"
P2P_URL = "https://p2p.binance.com/bapi/c2c/v2/friendly/c2c/adv/search"

COIN_NAMES = {
    "BTC": "Bitcoin", "ETH": "Ethereum", "BNB": "BNB", "SOL": "Solana",
    "XRP": "XRP", "DOGE": "Dogecoin", "ADA": "Cardano", "TRX": "TRON",
    "LINK": "Chainlink", "TON": "Toncoin", "AVAX": "Avalanche",
    "DOT": "Polkadot", "LTC": "Litecoin", "BCH": "Bitcoin Cash",
    "NEAR": "NEAR Protocol", "UNI": "Uniswap", "ATOM": "Cosmos",
    "ETC": "Ethereum Classic", "XLM": "Stellar", "HBAR": "Hedera",
    "PEPE": "Pepe", "SHIB": "Shiba Inu", "USDT": "Tether",
    "USDC": "USD Coin", "DAI": "Dai", "FDUSD": "First Digital USD",
    "SUI": "Sui", "APT": "Aptos", "ARB": "Arbitrum", "OP": "Optimism",
}

FIAT_SYMBOLS = {
    "BDT": "৳", "USD": "$", "EUR": "€", "GBP": "£", "INR": "₹",
    "PKR": "₨", "TRY": "₺", "JPY": "¥", "CNY": "¥", "RUB": "₽",
    "NGN": "₦", "KES": "KSh", "THB": "฿", "VND": "₫", "PHP": "₱",
    "MYR": "RM", "IDR": "Rp", "EGP": "E£",
}

POPULAR_FIATS = ["BDT", "USD", "INR", "EUR", "GBP", "AED", "PKR", "TRY"]
P2P_PAGE_SIZE = 5


def _get_json(url, params=None, payload=None, timeout=25):
    import requests
    try:
        if payload is not None:
            r = requests.post(url, json=payload, timeout=timeout)
        else:
            r = requests.get(url, params=params, timeout=timeout)
    except Exception as e:
        raise RuntimeError(
            "Binance didn't answer — check the connection and try again."
        ) from e
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(
            "Binance returned an unreadable response. Try again."
        ) from None
    if isinstance(data, dict):
        # Success: no code, or P2P "000000". Errors carry code+msg — 451 geo-block oddly uses code 0.
        code = data.get("code")
        msg = str(data.get("msg") or data.get("message")
                  or "").strip()
        if (code not in (None, 0, "0", "000000")
                or "restricted location" in msg.lower()):
            if "restricted location" in msg.lower():
                raise RuntimeError(
                    "Binance is blocked from this network (restricted "
                    "location). Try again later or on another connection."
                )
            if "Invalid symbol" in msg:
                raise RuntimeError("invalid-symbol")
            if (r.status_code in (418, 429)
                    or "too many requests" in msg.lower()
                    or "rate limit" in msg.lower()):
                raise RuntimeError(
                    "Binance is rate-limiting this connection right "
                    "now. Wait a minute and try again.")
            raise RuntimeError(
                f"Binance error: {msg[:120] or 'unknown error'}")
    if r.status_code >= 400:
        raise RuntimeError(
            f"Binance error: HTTP {r.status_code}. Try again.")
    return data


def _fmt_price(x: float) -> str:
    x = abs(x)
    if x >= 1:
        return f"{x:,.2f}"
    if x >= 0.01:
        return f"{x:,.4f}"
    if x == 0:
        return "0"
    # Tiny-priced coins: keep ~4 significant digits, not 0.000000.
    decimals = min(12, max(6, -math.floor(math.log10(x)) + 3))
    return f"{x:,.{decimals}f}".rstrip("0").rstrip(".")


def _fmt_num(x: float) -> str:
    if x >= 1_000_000:
        return f"{x:,.0f}"
    return f"{x:,.2f}"


def _arrow(pct: float) -> str:
    return "🟢" if pct >= 0 else "🔴"


def _spot_symbol(sym: str) -> str:
    sym = sym.upper().strip()
    if sym.endswith("USDT"):
        return sym
    return sym + "USDT"


def _fmt_lakh(x: float) -> str:
    neg = x < 0
    s = f"{abs(x):,.0f}" if abs(x) >= 10000 else f"{abs(x):,.2f}"
    int_part, _, frac = s.partition(".")
    digits = int_part.replace(",", "")
    if len(digits) > 3:
        head, tail = digits[:-3], digits[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        int_part = ",".join(parts + [tail])
    out = int_part + ("." + frac if frac else "")
    return ("-" if neg else "") + out


# Fiat cache 10 min. BDT prefers real Binance P2P USDT/BDT rate (what BD users pay);
# EUR/GBP/INR + BDT fallback from official FX. Best-effort: failure omits lines.
_FIAT_CACHE = {"t": 0.0, "data": None}


def _fiat_rates():
    now = time.time()
    if _FIAT_CACHE["data"] and now - _FIAT_CACHE["t"] < 600:
        return _FIAT_CACHE["data"]
    data = {}
    try:
        fx = _get_json("https://open.er-api.com/v6/latest/USD",
                       timeout=10)
        rates = fx.get("rates") or {}
        for code in ("BDT", "EUR", "GBP", "INR"):
            v = float(rates.get(code) or 0)
            if math.isfinite(v) and v > 0:
                data[code] = v
        if "BDT" in data:
            data["BDT_SRC"] = "official rate"
    except Exception:
        pass
    try:
        ads, _total = _p2p_fetch("BDT", "BUY", 1)
        prices = []
        for a in ads:
            try:
                p = float((a.get("adv") or {}).get("price") or 0)
            except (TypeError, ValueError, AttributeError):
                continue
            if math.isfinite(p) and p > 0:
                prices.append(p)
        if prices:
            data["BDT"] = min(prices)
            data["BDT_SRC"] = "P2P rate"
    except Exception:
        pass
    if data:
        _FIAT_CACHE.update(t=now, data=data)
    return data or _FIAT_CACHE["data"] or {}


# CoinGecko ids (mcap/rank); unlisted symbols skip it, card still shows Binance data.
_COINGECKO_IDS = {
    "BTC": "bitcoin", "ETH": "ethereum", "BNB": "binancecoin",
    "SOL": "solana", "XRP": "ripple", "DOGE": "dogecoin",
    "ADA": "cardano", "TRX": "tron", "LINK": "chainlink",
    "TON": "the-open-network", "AVAX": "avalanche-2",
    "DOT": "polkadot", "LTC": "litecoin", "BCH": "bitcoin-cash",
    "NEAR": "near", "UNI": "uniswap", "ATOM": "cosmos",
    "ETC": "ethereum-classic", "XLM": "stellar",
    "HBAR": "hedera-hashgraph", "PEPE": "pepe", "SHIB": "shiba-inu",
    "USDT": "tether", "USDC": "usd-coin", "DAI": "dai",
    "FDUSD": "first-digital-usd", "SUI": "sui", "APT": "aptos",
    "ARB": "arbitrum", "OP": "optimism",
}

_COIN_COLOURS = {
    "BTC": (247, 147, 26), "ETH": (98, 126, 234), "BNB": (240, 185, 11),
    "SOL": (153, 69, 255), "XRP": (70, 90, 110), "DOGE": (194, 166, 51),
    "ADA": (0, 51, 173), "TRX": (255, 0, 61), "LINK": (44, 98, 220),
    "TON": (0, 136, 204), "AVAX": (232, 65, 66), "DOT": (230, 0, 122),
    "LTC": (165, 180, 190), "BCH": (140, 206, 0), "NEAR": (0, 236, 151),
    "UNI": (255, 0, 122), "ATOM": (46, 68, 116), "ETC": (58, 122, 63),
    "XLM": (20, 20, 20), "HBAR": (0, 0, 0), "PEPE": (61, 133, 54),
    "SHIB": (255, 165, 0), "USDT": (38, 161, 123), "USDC": (39, 117, 202),
    "DAI": (247, 180, 46), "SUI": (77, 162, 255), "APT": (0, 0, 0),
    "ARB": (40, 160, 240), "OP": (255, 4, 32),
}


_PRICE_CACHE = {}


def _price_data(symbol: str):
    cached = _PRICE_CACHE.get(symbol.upper())
    if cached and time.time() - cached[0] < 15:
        return cached[1]
    data = _price_data_live(symbol)
    _PRICE_CACHE[symbol.upper()] = (time.time(), data)
    while len(_PRICE_CACHE) > 100:
        _PRICE_CACHE.pop(next(iter(_PRICE_CACHE)))
    return data


def _price_data_live(symbol: str):
    pair = _spot_symbol(symbol)
    try:
        t = _get_json(f"{VISION}/api/v3/ticker/24hr", {"symbol": pair})
    except RuntimeError as e:
        if str(e) == "invalid-symbol":
            raise RuntimeError(
                f"I don't know {pair} on Binance. "
                "Check the symbol and try again — example: /price btc"
            )
        raise
    # Validate the ticker shape here: caption/card rendering
    # indexes these fields directly, outside the fetch try.
    if not isinstance(t, dict) or not isinstance(
            t.get("symbol"), str):
        raise RuntimeError(
            "Binance returned an unexpected response. Try again.")
    for _f in ("lastPrice", "priceChangePercent", "highPrice",
               "lowPrice", "quoteVolume"):
        try:
            if not math.isfinite(float(t[_f])):
                raise ValueError
        except (KeyError, TypeError, ValueError):
            raise RuntimeError(
                "Binance returned an unexpected response. "
                "Try again.") from None
    closes, high7, low7 = [], None, None
    try:
        klines = _get_json(f"{VISION}/api/v3/klines",
                           {"symbol": pair, "interval": "1d", "limit": 8})
        rows = [k for k in klines
                if isinstance(k, (list, tuple)) and len(k) > 4]
        closes = [float(k[4]) for k in rows
                  if math.isfinite(float(k[4]))]
        high7 = max(float(k[2]) for k in rows)
        low7 = min(float(k[3]) for k in rows)
        if not (math.isfinite(high7) and math.isfinite(low7)):
            raise ValueError
    except Exception:
        pass
    mcap, rank = None, None
    cid = _COINGECKO_IDS.get(pair[:-4])
    if cid:
        try:
            data = _get_json(
                "https://api.coingecko.com/api/v3/coins/markets",
                {"vs_currency": "usd", "ids": cid})
            if (isinstance(data, list) and data
                    and isinstance(data[0], dict)):
                mcap = data[0].get("market_cap")
                rank = data[0].get("market_cap_rank")
                if type(mcap) not in (int, float) \
                        or not math.isfinite(mcap):
                    mcap = None
                if type(rank) is not int:
                    rank = None
        except Exception:
            pass
    try:
        fiat = _fiat_rates()
    except Exception:
        fiat = {}
    return t, closes, high7, low7, mcap, rank, fiat


def _fmt_big(x):
    if x is None or type(x) not in (int, float) \
            or not math.isfinite(x):
        return "—"
    if x >= 1_000_000_000:
        return f"${x / 1_000_000_000:,.2f}B"
    if x >= 1_000_000:
        return f"${x / 1_000_000:,.2f}M"
    if x >= 1_000:
        return f"${x / 1_000:,.2f}K"
    return f"${x:,.2f}"


_BOT_FONTS = Path(__file__).resolve().parent.parent / "fonts"
_FONT_DIRS = [
    _BOT_FONTS,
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


def _text_w(draw, text, font):
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0]


def _render_price_card(data):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    t, closes, high7, low7, mcap, rank = data[:6]
    pair = t["symbol"]
    base = pair[:-4]
    name = COIN_NAMES.get(base, base)
    last = float(t["lastPrice"])
    pct24 = float(t["priceChangePercent"])
    high24 = float(t["highPrice"])
    low24 = float(t["lowPrice"])
    vol_q = float(t["quoteVolume"])
    pct7 = (((last - closes[0]) / closes[0] * 100)
            if closes and closes[0] else None)
    down24, down7 = pct24 < 0, (pct7 or 0) < 0
    red, green = (239, 68, 68), (34, 197, 94)
    teal = (20, 184, 166)
    white, gray = (255, 255, 255), (148, 163, 184)

    W, H = 900, 560
    img = Image.new("RGBA", (W, H), (11, 18, 32, 255))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([1, 1, W - 2, H - 2], radius=24,
                        outline=(30, 41, 59, 255), width=2)

    colour = _COIN_COLOURS.get(base, (46, 134, 222))
    d.ellipse([36, 28, 100, 92], fill=colour)
    lf = _font(36, bold=True)
    letter = base[0]
    lw = _text_w(d, letter, lf)
    d.text((68 - lw / 2, 40), letter, font=lf, fill=white)
    d.text((116, 30), f"{base} / USDT", font=_font(38, bold=True), fill=white)
    subtitle = f"{name} · Rank #{rank}" if rank else name
    d.text((116, 78), subtitle, font=_font(20, bold=False), fill=gray)
    d.ellipse([851, 39, 865, 53], fill=(34, 197, 94))

    price_txt = f"${_fmt_price(last)}"
    pf = _font(62, bold=True)
    d.text((36, 118), price_txt, font=pf, fill=white)
    pill_txt = f"{'▼' if down24 else '▲'} {abs(pct24):.2f}%"
    pill_f = _font(22, bold=True)
    pw = _text_w(d, pill_txt, pill_f)
    px = 36 + _text_w(d, price_txt, pf) + 20
    d.rounded_rectangle([px, 138, px + pw + 28, 178], radius=20,
                        fill=red if down24 else green)
    d.text((px + 14, 145), pill_txt, font=pill_f, fill=white)

    if len(closes) >= 2:
        x0, x1, y0, y1 = 36, 630, 218, 352
        lo, hi = min(closes), max(closes)
        span = (hi - lo) or 1
        pts = [(x0 + i * (x1 - x0) / (len(closes) - 1),
                y1 - (c - lo) / span * (y1 - y0)) for i, c in enumerate(closes)]
        line_col = red if closes[-1] < closes[0] else green
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        od = ImageDraw.Draw(overlay)
        od.polygon(pts + [(x1, y1), (x0, y1)], fill=line_col + (38,))
        img = Image.alpha_composite(img, overlay)
        d = ImageDraw.Draw(img)
        d.line(pts, fill=line_col, width=3, joint="curve")
    if high7 is not None:
        d.text((680, 222), "7D HIGH", font=_font(17, bold=False), fill=gray)
        d.text((680, 244), f"${_fmt_price(high7)}",
               font=_font(25, bold=True), fill=white)
        d.text((680, 292), "7D LOW", font=_font(17, bold=False), fill=gray)
        d.text((680, 314), f"${_fmt_price(low7)}",
               font=_font(25, bold=True), fill=white)

    cells = [
        ("24h High", f"${_fmt_price(high24)}", teal),
        ("24h Low", f"${_fmt_price(low24)}", teal),
        ("24h Change", f"{'▼' if down24 else '▲'} {abs(pct24):.2f}%",
         red if down24 else green),
        ("7d Change",
         f"{'▼' if down7 else '▲'} {abs(pct7):.2f}%" if pct7 is not None else "—",
         red if down7 else green),
        ("Market Cap", _fmt_big(mcap), teal),
        ("24h Volume", _fmt_big(vol_q), teal),
    ]
    col_x = [36, 340, 644]
    for i, (label, value, accent) in enumerate(cells):
        cx, row = col_x[i % 3], i // 3
        ly, vy = 382 + row * 70, 404 + row * 70
        d.line([(cx, ly - 4), (cx + 240, ly - 4)], fill=accent, width=2)
        d.text((cx, ly), label, font=_font(17, bold=False), fill=gray)
        vcol = accent if "Change" in label and value != "—" else white
        d.text((cx, vy), value, font=_font(23, bold=True), fill=vcol)

    now = datetime.now(timezone.utc).strftime("%d %b, %Y at %I:%M %p UTC")
    d.text((36, 528), f"Updated: {now}", font=_font(15, bold=False), fill=gray)
    src = "Source: Binance - CoinGecko"
    src_f = _font(15, bold=False)
    d.text((864 - _text_w(d, src, src_f), 528), src,
           font=src_f, fill=gray)

    buf = io.BytesIO()
    img.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def _price_caption(data) -> str:
    t, closes, _high7, _low7, mcap, rank = data[:6]
    pair = t["symbol"]
    base = pair[:-4]
    name = COIN_NAMES.get(base, base)
    last = float(t["lastPrice"])
    pct24 = float(t["priceChangePercent"])
    lines = [
        f"🪙 <b>{html.escape(name)} ({html.escape(base)}/USDT)</b>",
        "",
        f"Price: <code>${_fmt_price(last)}</code>",
    ]
    fiat = data[6] if len(data) > 6 and isinstance(data[6], dict) else {}
    if fiat.get("BDT"):
        lines.append(
            f"BDT 🇧🇩: <code>৳{_fmt_lakh(last * fiat['BDT'])}</code> "
            f"({fiat.get('BDT_SRC', 'official rate')} "
            f"৳{_fmt_price(fiat['BDT'])}/USDT)")
    majors = [f"{FIAT_SYMBOLS[c]}{_fmt_price(last * fiat[c])}"
              for c in ("EUR", "GBP", "INR") if fiat.get(c)]
    if majors:
        lines.append("Also: <code>" + " · ".join(majors) + "</code>")
    lines.append(
        f"24h Change: <code>{pct24:+.2f}%</code> {_arrow(pct24)}")
    if closes and closes[0]:
        pct7 = (last - closes[0]) / closes[0] * 100
        lines.append(f"7d Change: <code>{pct7:+.2f}%</code> {_arrow(pct7)}")
    lines.append(
        f"24h High: <code>${_fmt_price(float(t['highPrice']))}</code>")
    lines.append(
        f"24h Low: <code>${_fmt_price(float(t['lowPrice']))}</code>")
    lines.append(
        f"24h Volume: <code>{_fmt_big(float(t['quoteVolume']))}</code>")
    if mcap:
        lines.append(f"Market Cap: <code>{_fmt_big(mcap)}</code>")
    if rank:
        lines.append(f"Rank: <code>#{rank}</code>")
    return "\n".join(lines)


def _price_keyboard(symbol: str):
    pair = _spot_symbol(symbol)
    base = pair[:-4]
    return InlineKeyboardMarkup([[
        InlineKeyboardButton(
            "📊 Binance Insight",
            url=f"https://www.binance.com/en/trade/{base}_USDT"),
        InlineKeyboardButton("🔄 Refresh",
                             callback_data=f"price:refresh:{base}"),
    ]])


async def _send_price_photo(message, png, caption, kb):
    bio = io.BytesIO(png)
    for attempt in range(2):
        try:
            bio.seek(0)
            await message.reply_photo(
                photo=bio, caption=caption, parse_mode="HTML",
                reply_markup=kb, read_timeout=120, write_timeout=300,
                connect_timeout=30, pool_timeout=30)
            return
        except TimedOut:
            if attempt == 1:
                raise RuntimeError(
                    "Timed out uploading the card — the connection "
                    "is too slow right now. Try again in a bit.")
            continue


async def price_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "💰 <b>Live crypto price</b>\n\n"
            "Usage: <code>/price &lt;symbol&gt;</code>\n"
            "Example: <code>/price btc</code>\n\n"
            "Any crypto traded on Binance against USDT.",
            parse_mode="HTML")
        return
    symbol = context.args[0].upper().strip()
    if not re.fullmatch(r"[A-Z0-9]{2,20}", symbol):
        await update.message.reply_text(
            "❌ That doesn't look like a coin symbol. "
            "Example: <code>/price btc</code>", parse_mode="HTML")
        return
    p = await Progress.send(
        update.message, "💰 <b>Live crypto price</b>",
        f"Checking {html.escape(symbol)}…")
    try:
        data = await asyncio.to_thread(_price_data, symbol)
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")
        return
    caption = _price_caption(data)
    kb = _price_keyboard(symbol)
    p.stage("Rendering card…")
    try:
        png = await asyncio.to_thread(_render_price_card, data)
    except Exception:
        png = None
    if png:
        p.stage("Sending card…")
        try:
            await _send_price_photo(update.message, png, caption, kb)
        except Exception as e:
            await update.message.reply_text(
                caption + f"\n\n❌ {html.escape(str(e))}",
                parse_mode="HTML", reply_markup=kb)
        await p.finish()
    else:
        # No Pillow on the phone — text card only.
        await p.finish()
        await update.message.reply_text(
            caption + "\n\n(Image card needs Pillow — run the bot from "
            "Termux: <code>pkg install python-pillow</code>)",
            parse_mode="HTML", reply_markup=kb)


async def price_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    if len(parts) != 3 or parts[1] != "refresh":
        await q.answer()
        return
    symbol = parts[2].upper()
    if not re.fullmatch(r"[A-Z0-9]{2,20}", symbol):
        await q.answer("❌ Bad symbol.", show_alert=True)
        return
    try:
        data = await asyncio.to_thread(_price_data, symbol)
    except Exception as e:
        # Not answered yet so alert shows (double-answer is rejected); answers cap at 200 chars.
        await q.answer(f"❌ {e}"[:190], show_alert=True)
        return
    await q.answer("🔄 Refreshed")
    caption = _price_caption(data)
    kb = _price_keyboard(symbol)
    try:
        png = await asyncio.to_thread(_render_price_card, data)
    except Exception:
        png = None
    if png:
        try:
            await q.edit_message_media(
                media=InputMediaPhoto(io.BytesIO(png), caption=caption,
                                      parse_mode="HTML"),
                reply_markup=kb)
        except BadRequest as e:
            if "not modified" in str(e).lower():
                return  # double-tap / price unchanged — already fresh
            # Message too old to edit — send a fresh card instead.
            try:
                await _send_price_photo(q.message, png, caption, kb)
            except Exception:
                pass
    else:
        try:
            await q.edit_message_caption(
                caption=caption, parse_mode="HTML", reply_markup=kb)
        except BadRequest:
            pass


async def _show_card_or_text(q, png, caption, text, kb):
    msg = q.message
    is_photo = bool(msg is not None and getattr(msg, "photo", None))
    if png and len(caption) <= 1024:
        bio = io.BytesIO(png)
        bio.name = "card.png"
        try:
            if is_photo:
                await q.edit_message_media(
                    media=InputMediaPhoto(
                        bio, caption=caption, parse_mode="HTML"),
                    reply_markup=kb)
            else:
                await q.bot.send_photo(
                    msg.chat_id, bio, caption=caption,
                    reply_markup=kb, parse_mode="HTML")
                try:
                    await msg.delete()
                except Exception:
                    pass
            return
        except BadRequest as e:
            if "message is not modified" in str(e).lower():
                return
        except Exception:
            pass
    if is_photo:
        try:
            await q.bot.send_message(
                msg.chat_id, text, parse_mode="HTML", reply_markup=kb)
            try:
                await msg.delete()
            except Exception:
                pass
            return
        except Exception:
            pass
    try:
        await q.edit_message_text(text, parse_mode="HTML",
                                  reply_markup=kb)
    except BadRequest:
        try:
            await q.edit_message_text(text, parse_mode="HTML")
        except Exception:
            pass


_MOVERS_CACHE = {}


def _top_movers(side: str, market: str, limit: int = 10):
    key = (side, market, limit)
    cached = _MOVERS_CACHE.get(key)
    if cached and time.time() - cached[0] < 30:
        return cached[1]
    rows = _top_movers_live(side, market, limit)
    _MOVERS_CACHE[key] = (time.time(), rows)
    return rows


def _top_movers_live(side: str, market: str, limit: int = 10):
    if market == "futures":
        tickers = _get_json(f"{FAPI}/fapi/v1/ticker/24hr")
    else:
        tickers = _get_json(f"{VISION}/api/v3/ticker/24hr")
    if not isinstance(tickers, list):
        raise RuntimeError(
            "Binance returned an unexpected response. Try again.")
    rows = []
    for t in tickers:
        if not isinstance(t, dict):
            continue
        sym = t.get("symbol", "")
        if not isinstance(sym, str) or not sym.endswith("USDT"):
            continue
        base = sym[:-4]
        # Skip leveraged tokens (BTCUP, ETHDOWN, ...) — their %
        # moves are not real coins. Length guard so real coins
        # whose ticker merely ends in UP (JUP) are not dropped.
        if ((base.endswith("UP") and len(base) >= 5)
                or base.endswith(("DOWN", "BULL", "BEAR"))):
            continue
        try:
            pct = float(t["priceChangePercent"])
            price = float(t["lastPrice"])
            vol = float(t.get("quoteVolume") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if not all(math.isfinite(v) for v in (pct, price, vol)):
            continue
        rows.append((sym, base, pct, price, vol))
    if market == "crypto":
        rows.sort(key=lambda r: r[4], reverse=True)
        rows = rows[:50]
    rows.sort(key=lambda r: r[2], reverse=(side == "gainers"))
    return rows[:limit]


def _mkt_view(side: str, market: str):
    rows = _top_movers(side, market)
    title = "📈 Top Gainers" if side == "gainers" else "📉 Top Losers"
    market_name = {"spot": "Spot", "futures": "Futures",
                   "crypto": "Crypto (top coins)"}[market]
    lines = [f"<b>{title} — Binance {market_name} (24h)</b>", ""]
    if not rows:
        lines.append("No data right now — Binance returned nothing "
                     "for this market. Try Refresh in a minute.")
        return "\n".join(lines), None
    for i, (_sym, base, pct, price, _vol) in enumerate(rows, 1):
        lines.append(
            f"{i}. <b>{html.escape(base)}</b> {_arrow(pct)} "
            f"<code>{pct:+.2f}%</code> — "
            f"<code>${_fmt_price(price)}</code>")
    lines.append("")
    lines.append("<i>Source: Binance · tap a price to copy</i>")
    green, red = (74, 222, 128), (248, 113, 113)
    try:
        png = render_card(
            "Top Gainers" if side == "gainers" else "Top Losers",
            subtitle=f"Binance {market_name} · 24h",
            badge="LIVE",
            accent=green if side == "gainers" else red,
            rows=[(base, f"{pct:+.2f}%  ${_fmt_price(price)}",
                   green if pct >= 0 else red)
                  for _s, base, pct, price, _v in rows[:8]])
    except Exception:
        png = None
    return "\n".join(lines), png


def _mkt_keyboard(side: str, market: str):
    return InlineKeyboardMarkup([[
        InlineKeyboardButton("🔄 Refresh",
                             callback_data=f"mkt:show:{side}:{market}"),
        InlineKeyboardButton("« Markets",
                             callback_data=f"mkt:side:{side}"),
    ]])


async def mkt_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = InlineKeyboardMarkup([
        [InlineKeyboardButton("📈 Top Gainers",
                              callback_data="mkt:side:gainers")],
        [InlineKeyboardButton("📉 Top Losers",
                              callback_data="mkt:side:losers")],
    ])
    await update.message.reply_text(
        "📊 Binance markets — gainers or losers?", reply_markup=kb)


async def mkt_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    try:
        await q.answer()
    except Exception:
        pass
    if len(parts) >= 3 and parts[1] == "side":
        side = parts[2]
        if side not in ("gainers", "losers"):
            return
        kb = InlineKeyboardMarkup([
            [InlineKeyboardButton("🪙 Crypto",
                                  callback_data=f"mkt:show:{side}:crypto"),
             InlineKeyboardButton("📊 Spot",
                                  callback_data=f"mkt:show:{side}:spot")],
            [InlineKeyboardButton("📈 Futures",
                                  callback_data=f"mkt:show:{side}:futures")],
        ])
        try:
            if q.message is not None and getattr(q.message, "photo", None):
                await q.bot.send_message(q.message.chat_id,
                                         "Which market?",
                                         reply_markup=kb)
                try:
                    await q.message.delete()
                except Exception:
                    pass
            else:
                await q.edit_message_text(
                    "Which market?", reply_markup=kb)
        except BadRequest:
            pass
        return
    if len(parts) >= 4 and parts[1] == "show":
        side, market = parts[2], parts[3]
        if side not in ("gainers", "losers") or market not in (
                "spot", "futures", "crypto"):
            return
        p = None
        if q.message is not None:
            try:
                p = await Progress.send(
                    q.message, "📊 <b>Binance markets</b>",
                    f"Loading top {side} ({market})…")
            except Exception:
                p = None
        try:
            text, png = await asyncio.to_thread(
                _mkt_view, side, market)
        except Exception as e:
            text, png = f"❌ {html.escape(str(e))}", None
        if p:
            await p.finish()
        await _show_card_or_text(q, png, text, text,
                                 _mkt_keyboard(side, market))


def _p2p_fetch(fiat: str, trade_type: str, page: int):
    payload = {
        "asset": "USDT", "fiat": fiat, "tradeType": trade_type,
        "page": page, "rows": P2P_PAGE_SIZE,
        "payTypes": [], "publisherType": None,
    }
    data = _get_json(P2P_URL, payload=payload)
    if not isinstance(data, dict):
        raise RuntimeError(
            "Binance returned an unexpected response. Try again.")
    ads = data.get("data") or []
    if not isinstance(ads, list):
        ads = []
    try:
        total = max(0, int(data.get("total") or 0))
    except (TypeError, ValueError):
        total = len(ads)
    return ads, total


def _p2p_keyboard(fiat: str, trade_type: str, page: int, total_pages: int):
    rows = [[
        InlineKeyboardButton(
            f"{'✅ BUY' if trade_type == 'BUY' else 'BUY'}",
            callback_data=f"p2p:show:{fiat}:BUY:1"),
        InlineKeyboardButton(
            f"{'✅ SELL' if trade_type == 'SELL' else 'SELL'}",
            callback_data=f"p2p:show:{fiat}:SELL:1"),
    ]]
    nav = []
    if page > 1:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"p2p:show:{fiat}:{trade_type}:{page - 1}"))
    if page < total_pages:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"p2p:show:{fiat}:{trade_type}:{page + 1}"))
    if nav:
        rows.append(nav)
    return InlineKeyboardMarkup(rows)


async def p2p_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        rows = []
        for i in range(0, len(POPULAR_FIATS), 4):
            rows.append([InlineKeyboardButton(
                f, callback_data=f"p2p:pick:{f}")
                for f in POPULAR_FIATS[i:i + 4]])
        await update.message.reply_text(
            "🏦 <b>Binance P2P</b> — pick a fiat currency, or type "
            "<code>/p2p BDT</code>.",
            parse_mode="HTML",
            reply_markup=InlineKeyboardMarkup(rows))
        return
    fiat = context.args[0].upper().strip()
    if not re.fullmatch(r"[A-Z]{3}", fiat):
        await update.message.reply_text(
            "❌ Use a 3-letter currency code, like "
            "<code>/p2p BDT</code> or <code>/p2p USD</code>.",
            parse_mode="HTML")
        return
    await _p2p_show(update.message, fiat, "BUY", 1)


def _p2p_card_and_caption(fiat, trade_type, page, ads, total):
    sym = FIAT_SYMBOLS.get(fiat, fiat + " ")
    direction = "BUY" if trade_type == "BUY" else "SELL"
    parsed = []
    for a in ads:
        try:
            adv = a.get("adv") or {}
            merchant = a.get("advertiser") or {}
            parsed.append((
                str(merchant.get("nickName") or "Merchant"),
                float(adv.get("price") or 0),
                float(adv.get("surplusAmount") or 0)))
        except (TypeError, ValueError, AttributeError):
            continue
    lines = [f"🏦 <b>Binance P2P — USDT/{html.escape(fiat)} "
             f"({direction})</b>",
             f"{total} ads total · page {page}", ""]
    for i, (name, price, avail) in enumerate(parsed, 1):
        lines.append(
            f"{i}. <b>{html.escape(name[:24])}</b> — "
            f"<code>{sym}{_fmt_price(price)}</code> / USDT · "
            f"<code>{_fmt_num(avail)} USDT</code> avail")
    lines.append("")
    lines.append("<i>Source: Binance P2P · tap a price to copy</i>")
    caption = "\n".join(lines)
    if len(caption) > 1024:
        caption = caption[:1000].rsplit("\n", 1)[0] + "\n…"
    png = None
    if parsed:
        best = parsed[0][1]
        try:
            png = render_card(
                f"USDT / {fiat}",
                subtitle=f"Binance P2P · {direction} · {total} ads",
                badge="P2P",
                big_value=f"{sym}{_fmt_price(best)}",
                big_label="Best rate per USDT",
                rows=[(name[:22], f"{sym}{_fmt_price(price)}")
                      for name, price, _a in parsed[:6]])
        except Exception:
            png = None
    return png, caption


async def _p2p_show(message, fiat: str, trade_type: str, page: int):
    p = await Progress.send(
        message, "🏦 <b>Binance P2P</b>",
        f"Loading USDT/{html.escape(fiat)} P2P ads…")
    try:
        ads, total = await asyncio.to_thread(
            _p2p_fetch, fiat, trade_type, page)
        total_pages = max(1, -(-total // P2P_PAGE_SIZE))
        text = _p2p_text_from_ads(fiat, trade_type, page, ads, total)
        p.stage("Rendering card…")
        png, caption = await asyncio.to_thread(
            _p2p_card_and_caption, fiat, trade_type, page, ads, total)
        kb = _p2p_keyboard(fiat, trade_type, page, total_pages)
        if png:
            try:
                bio = io.BytesIO(png)
                bio.name = "p2p-card.png"
                await message.reply_photo(
                    bio, caption=caption, reply_markup=kb,
                    parse_mode="HTML")
                await p.finish()
                return
            except Exception:
                pass
        await p.finish()
        await message.reply_text(text, parse_mode="HTML", reply_markup=kb)
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")


def _p2p_text_from_ads(fiat, trade_type, page, ads, total) -> str:
    sym = FIAT_SYMBOLS.get(fiat, fiat + " ")
    direction = "BUY" if trade_type == "BUY" else "SELL"
    verb = "buy" if trade_type == "BUY" else "sell"
    lines = [f"🏦 <b>Binance P2P — USDT/{html.escape(fiat)} "
             f"({direction})</b>",
             f"Top {verb} offers · {total} ads total", ""]
    if not ads:
        lines.append("No ads on this page — try another page.")
        return "\n".join(lines)
    for i, a in enumerate(ads, 1):
        try:
            adv = a.get("adv") or {}
            merchant = a.get("advertiser") or {}
            name = merchant.get("nickName") or "Merchant"
            price = float(adv.get("price") or 0)
            avail = float(adv.get("surplusAmount") or 0)
            min_amt = adv.get("minSingleTransAmount") or "?"
            max_amt = adv.get("maxSingleTransAmount") or "?"
            pays = [str(p.get("identifier"))[:30] for p in
                    (adv.get("tradeMethods") or [])
                    if isinstance(p, dict) and p.get("identifier")]
            rate = merchant.get("monthFinishRate")
            rate_txt = (f" · ✅ {float(rate) * 100:.1f}%"
                        if rate is not None else "")
        except (TypeError, ValueError, AttributeError):
            continue  # one malformed ad must not kill the page
        lines.append(
            f"{i}. <b>{html.escape(str(name)[:40])}</b> — "
            f"<code>{sym}{_fmt_price(price)}</code> / USDT")
        lines.append(
            f"Avail: <code>{_fmt_num(avail)} USDT</code> · "
            f"Limit: <code>{sym}{html.escape(str(min_amt)[:24])} – "
            f"{sym}{html.escape(str(max_amt)[:24])}</code>")
        lines.append(
            f"Pay: {html.escape(', '.join(pays[:3]) or '—')}{rate_txt}")
        lines.append("")
    lines.append("<i>Source: Binance P2P · tap a price to copy</i>")
    return "\n".join(lines)


async def _p2p_callback_show(q, fiat, trade_type, page):
    p = None
    if q.message is not None:
        try:
            p = await Progress.send(
                q.message, "🏦 <b>Binance P2P</b>",
                f"Loading USDT/{html.escape(fiat)} P2P ads…")
        except Exception:
            p = None
    try:
        ads, total = await asyncio.to_thread(
            _p2p_fetch, fiat, trade_type, page)
        total_pages = max(1, -(-total // P2P_PAGE_SIZE))
        text = _p2p_text_from_ads(fiat, trade_type, page, ads, total)
        if p:
            p.stage("Rendering card…")
        png, caption = await asyncio.to_thread(
            _p2p_card_and_caption, fiat, trade_type, page,
            ads, total)
        if p:
            await p.finish()
        await _show_card_or_text(
            q, png, caption, text,
            _p2p_keyboard(fiat, trade_type, page, total_pages))
    except Exception as e:
        if p:
            await p.fail(f"❌ {html.escape(str(e))}")
        else:
            try:
                await q.edit_message_text(f"❌ {e}")
            except Exception:
                pass


async def p2p_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    try:
        await q.answer()
    except Exception:
        pass
    if len(parts) >= 3 and parts[1] == "pick":
        if re.fullmatch(r"[A-Z]{3}", parts[2]):
            await _p2p_callback_show(q, parts[2], "BUY", 1)
        return
    if len(parts) >= 5 and parts[1] == "show":
        fiat, trade_type = parts[2], parts[3]
        try:
            page = min(1000, max(1, int(parts[4])))
        except ValueError:
            return
        if (not re.fullmatch(r"[A-Z]{3}", fiat)
                or trade_type not in ("BUY", "SELL")):
            return
        await _p2p_callback_show(q, fiat, trade_type, page)


def _spot_price(pair: str) -> float:
    data = _get_json(f"{VISION}/api/v3/ticker/price", {"symbol": pair})
    price = float(data["price"])
    if not math.isfinite(price) or price <= 0:
        raise RuntimeError("Binance returned an unexpected price.")
    return price


def _swap_calc(amount: float, frm: str, to: str):
    frm, to = frm.upper(), to.upper()
    if frm == to:
        raise RuntimeError(f"{frm} to {to}? That's the same coin 🙂")
    if to == "USDT":
        try:
            price = _spot_price(frm + "USDT")
        except RuntimeError as e:
            if str(e) == "invalid-symbol":
                raise RuntimeError(
                    f"I don't know {frm} on Binance. Check the "
                    "symbol and try again — example: /swap 10 TON USDT")
            raise
        return amount * price, f"1 {frm} = ${_fmt_price(price)}"
    if frm == "USDT":
        try:
            price = _spot_price(to + "USDT")
        except RuntimeError as e:
            if str(e) == "invalid-symbol":
                raise RuntimeError(
                    f"I don't know {to} on Binance. Check the "
                    "symbol and try again — example: /swap 10 TON USDT")
            raise
        return amount / price, f"1 {to} = ${_fmt_price(price)}"
    try:
        price = _spot_price(frm + to)
        return amount * price, f"1 {frm} = {_fmt_price(price)} {to} (direct)"
    except RuntimeError as e:
        if str(e) != "invalid-symbol":
            raise
    try:
        price = _spot_price(to + frm)
        return amount / price, f"1 {to} = {_fmt_price(price)} {frm} (direct)"
    except RuntimeError as e:
        if str(e) != "invalid-symbol":
            raise
    try:
        p_from = _spot_price(frm + "USDT")
        p_to = _spot_price(to + "USDT")
        return (amount * p_from / p_to,
                f"1 {frm} = ${_fmt_price(p_from)}  •  "
                f"1 {to} = ${_fmt_price(p_to)} (via USDT)")
    except RuntimeError as e:
        if str(e) != "invalid-symbol":
            raise
        raise RuntimeError(
            f"No live route for {frm} → {to} on Binance. "
            "Check both symbols and try again."
        )


async def swap_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) != 3:
        await update.message.reply_text(
            "🔄 <b>Convert crypto</b>\n\n"
            "Usage: <code>/swap &lt;amount&gt; &lt;from&gt; "
            "&lt;to&gt;</code>\n"
            "Example: <code>/swap 10 TON USDT</code>\n\n"
            "Converts at live Binance prices — direct, inverse, "
            "or via USDT when there is no direct pair.",
            parse_mode="HTML")
        return
    try:
        amount = float(context.args[0].replace(",", ""))
        if (not math.isfinite(amount) or amount <= 0
                or amount > 1e15):
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ The amount must be a number above 0. "
            "Example: <code>/swap 10 TON USDT</code>",
            parse_mode="HTML")
        return
    frm, to = context.args[1].upper(), context.args[2].upper()
    if not (re.fullmatch(r"[A-Z0-9]{2,20}", frm)
            and re.fullmatch(r"[A-Z0-9]{2,20}", to)):
        await update.message.reply_text(
            "❌ Those don't look like coin symbols. "
            "Example: <code>/swap 10 TON USDT</code>",
            parse_mode="HTML")
        return
    p = await Progress.send(
        update.message, "🔄 <b>Convert crypto</b>",
        f"Converting {amount:g} {html.escape(frm)} → "
        f"{html.escape(to)}…")
    try:
        result, rate_text = await asyncio.to_thread(
            _swap_calc, amount, frm, to)
        text = (f"🔄 <b>{amount:g} {frm} ≈ "
                f"<code>{_fmt_price(result)} {to}</code></b>\n\n"
                f"Rate: <code>{html.escape(rate_text)}</code>\n\n"
                "<i>Source: Binance · tap the result to copy</i>")
        png = None
        try:
            png = await asyncio.to_thread(
                lambda: render_card(
                    f"{frm} to {to}",
                    subtitle="Live Binance conversion",
                    badge="SWAP",
                    big_value=f"{_fmt_price(result)} {to}",
                    big_label=f"{amount:g} {frm} converts to",
                    rows=[("Rate", rate_text[:44])]))
        except Exception:
            png = None
        if png:
            try:
                bio = io.BytesIO(png)
                bio.name = "swap-card.png"
                await update.message.reply_photo(
                    bio, caption=text, parse_mode="HTML")
                await p.finish()
                return
            except Exception:
                pass
        await p.finish()
        await update.message.reply_text(text, parse_mode="HTML")
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")


def register(app):
    app.add_handler(CommandHandler("price", price_cmd))
    app.add_handler(CommandHandler("mkt", mkt_cmd))
    app.add_handler(CommandHandler("p2p", p2p_cmd))
    app.add_handler(CommandHandler("swap", swap_cmd))
    app.add_handler(CallbackQueryHandler(price_callback, pattern="^price:"))
    app.add_handler(CallbackQueryHandler(mkt_callback, pattern="^mkt:"))
    app.add_handler(CallbackQueryHandler(p2p_callback, pattern="^p2p:"))
