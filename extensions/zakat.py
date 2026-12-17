import asyncio
import math
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from extensions.common import PersistedDict, render_card

GOLD_NISAB_GRAMS = 85.0
SILVER_NISAB_GRAMS = 595.0
GRAMS_PER_VORI = 11.664
GRAMS_PER_TROY_OZ = 31.1035
ZAKAT_RATE = 0.025

DEFAULT_GOLD_PER_VORI_BDT = 206_803.0
DEFAULT_SILVER_PER_VORI_BDT = 3_208.0
_BAJUS_URL = "https://www.commodity-intel.com/prices/gold-price-bangladesh"
_GOLD_API = "https://api.gold-api.com/price/"
_FX_URL = "https://open.er-api.com/v6/latest/USD"

_SESSION_TTL = 600
_SESSIONS = PersistedDict("zakat_sessions.json")


def _fmt_bdt(n: float) -> str:
    if abs(n - round(n)) < 0.005:
        return f"৳{int(round(n)):,}"
    return f"৳{n:,.2f}"


def _parse_amount(text: str):
    if text is None:
        return None
    t = text.strip().lower()
    if t in ("0", "none", "no", "skip", "-", "nai", "nei"):
        return 0.0
    t = t.replace("৳", "").replace("tk", "").replace("taka", "").replace(",", "").strip()
    mult = 1.0
    if t.endswith("lakh"):
        mult = 100_000.0
        t = t[:-4].strip()
    elif t.endswith("lac"):
        mult = 100_000.0
        t = t[:-3].strip()
    elif t.endswith("k"):
        mult = 1_000.0
        t = t[:-1].strip()
    try:
        v = float(t) * mult
    except ValueError:
        return None
    # NaN comparisons are all False — check finite explicitly,
    # or 'nan'/'inf' would poison the whole calculation.
    if not math.isfinite(v) or v < 0 or v > 10_000_000_000:
        return None
    return v


def _fetch_bajus_rates():
    import html as _html
    import re

    import requests

    r = requests.get(_BAJUS_URL, timeout=12,
                     headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    txt = _html.unescape(re.sub(r"<[^>]+>", " ", r.text))
    txt = re.sub(r"\s+", " ", txt)

    def per_bhori(metal):
        m = re.search(metal + r" 22 Karat[^0-9]*[0-9,]+ per gram "
                      r"([0-9,]+) per bhori", txt)
        return float(m.group(1).replace(",", "")) if m else None

    gold, silver = per_bhori("Gold"), per_bhori("Silver")
    if gold and silver and gold > 50_000 and 500 < silver < 50_000:
        dm = re.search(r"Latest prices · ([0-9]{1,2} [A-Za-z]{3} [0-9]{4})",
                       txt)
        label = "live BAJUS 22K rate" + (f" · {dm.group(1)}" if dm else "")
        return gold, silver, label
    return None


def _fetch_live_rates():
    try:
        import requests

        gold_usd_oz = float(requests.get(
            _GOLD_API + "XAU", timeout=10).json()["price"])
        silver_usd_oz = float(requests.get(
            _GOLD_API + "XAG", timeout=10).json()["price"])
        usd_bdt = float(requests.get(
            _FX_URL, timeout=10).json()["rates"]["BDT"])
        if not all(math.isfinite(x) and x > 0 for x in
                   (gold_usd_oz, silver_usd_oz, usd_bdt)):
            return None
        per_vori = GRAMS_PER_VORI / GRAMS_PER_TROY_OZ * 22 / 24
        return (gold_usd_oz * per_vori * usd_bdt,
                silver_usd_oz * per_vori * usd_bdt,
                "live international 22K rate × USD/BDT "
                "(BAJUS local rate is usually higher)")
    except Exception:
        return None


_RATES_CACHE = {"at": 0.0, "rates": None}


def _get_rates():
    if _RATES_CACHE["rates"] and \
            time.time() - _RATES_CACHE["at"] < 3600:
        return _RATES_CACHE["rates"]
    rates = _fetch_rates()
    _RATES_CACHE.update(at=time.time(), rates=rates)
    return rates


def _fetch_rates():
    try:
        live = _fetch_bajus_rates()
    except Exception:
        live = None
    if live:
        return live
    live = _fetch_live_rates()
    if live:
        return live
    return (DEFAULT_GOLD_PER_VORI_BDT, DEFAULT_SILVER_PER_VORI_BDT,
            "estimate — BAJUS rate of 15 Dec 2026, "
            "live rate unreachable")


def _calculate(data: dict, gold_rate: float, silver_rate: float) -> dict:
    cash = data.get("cash", 0.0)
    gold_vori = data.get("gold_vori", 0.0)
    silver_vori = data.get("silver_vori", 0.0)
    assets = data.get("assets", 0.0)
    debts = data.get("debts", 0.0)
    gold_value = gold_vori * gold_rate
    silver_value = silver_vori * silver_rate
    gross = cash + gold_value + silver_value + assets
    net = max(gross - debts, 0.0)
    gold_nisab_bdt = (GOLD_NISAB_GRAMS / GRAMS_PER_VORI) * gold_rate
    silver_nisab_bdt = (SILVER_NISAB_GRAMS / GRAMS_PER_VORI) * silver_rate
    nisab_bdt = min(gold_nisab_bdt, silver_nisab_bdt)
    due = net >= nisab_bdt and net > 0
    zakat = net * ZAKAT_RATE if due else 0.0
    return {
        "cash": cash, "gold_vori": gold_vori, "silver_vori": silver_vori,
        "assets": assets, "debts": debts,
        "gold_value": gold_value, "silver_value": silver_value,
        "gross": gross, "net": net,
        "gold_nisab_bdt": gold_nisab_bdt,
        "silver_nisab_bdt": silver_nisab_bdt,
        "nisab_bdt": nisab_bdt, "due": due, "zakat": zakat,
    }


def _result_text(res: dict, gold_rate: float, silver_rate: float,
                rate_label: str) -> str:
    lines = [
        "🕌 <b>Zakat Calculation</b>",
        "",
        f"💵 Cash in hand / bank: <code>{_fmt_bdt(res['cash'])}</code>",
    ]
    if res["gold_vori"]:
        lines.append(
            f"🥇 Gold: <code>{res['gold_vori']:g} vori</code> × "
            f"<code>{_fmt_bdt(gold_rate)}</code> "
            f"= <code>{_fmt_bdt(res['gold_value'])}</code>")
    if res["silver_vori"]:
        lines.append(
            f"🥈 Silver: <code>{res['silver_vori']:g} vori</code> × "
            f"<code>{_fmt_bdt(silver_rate)}</code> "
            f"= <code>{_fmt_bdt(res['silver_value'])}</code>")
    if res["assets"]:
        lines.append(
            f"🏪 Business / other assets: "
            f"<code>{_fmt_bdt(res['assets'])}</code>")
    if res["debts"]:
        lines.append(
            f"💳 Debts you owe: −<code>{_fmt_bdt(res['debts'])}</code>")
    lines.append(
        f"💰 <b>Total zakatable wealth:</b> "
        f"<code>{_fmt_bdt(res['net'])}</code>")
    lines.append("")
    if res["silver_nisab_bdt"] <= res["gold_nisab_bdt"]:
        nisab_note = (f"silver Nisab — 595g silver; gold Nisab is "
                      f"<code>{_fmt_bdt(res['gold_nisab_bdt'])}</code>")
    else:
        nisab_note = (f"gold Nisab — 85g gold; silver Nisab is "
                      f"<code>{_fmt_bdt(res['silver_nisab_bdt'])}</code>")
    lines.append(
        f"⚖️ Nisab (minimum): <code>{_fmt_bdt(res['nisab_bdt'])}</code> "
        f"({nisab_note})")
    if res["due"]:
        lines.append("")
        lines.append(
            f"✅ Zakat is due — your wealth is above Nisab.")
        lines.append(
            f"🕌 <b>Your Zakat:</b> "
            f"<code>{_fmt_bdt(res['zakat'])}</code>  (2.5%)")
    else:
        lines.append("")
        lines.append(
            "ℹ️ Zakat is <b>not due</b> — your wealth is below the "
            f"Nisab of <code>{_fmt_bdt(res['nisab_bdt'])}</code>.")
    lines.append("")
    lines.append(
        f"📊 Rates used: gold <code>{_fmt_bdt(gold_rate)}/vori</code>, "
        f"silver <code>{_fmt_bdt(silver_rate)}/vori</code> "
        f"({rate_label}). Gold/silver "
        "prices change daily — verify today's BAJUS rate for exactness.")
    return "\n".join(lines)


def _result_card(res: dict, gold_rate: float, silver_rate: float):
    rows = [("Cash in hand / bank", _fmt_bdt(res["cash"]))]
    if res["gold_vori"]:
        rows.append((f"Gold ({res['gold_vori']:g} vori)",
                     _fmt_bdt(res["gold_value"])))
    if res["silver_vori"]:
        rows.append((f"Silver ({res['silver_vori']:g} vori)",
                     _fmt_bdt(res["silver_value"])))
    if res["assets"]:
        rows.append(("Business / other assets",
                     _fmt_bdt(res["assets"])))
    if res["debts"]:
        rows.append(("Debts you owe", f"-{_fmt_bdt(res['debts'])}"))
    rows.append(("Total zakatable wealth", _fmt_bdt(res["net"])))
    rows.append(("Nisab (minimum)", _fmt_bdt(res["nisab_bdt"])))
    rows.append(("Status",
                 "Zakat due" if res["due"] else "Not due"))
    return render_card(
        "Zakat Calculation",
        subtitle="2.5% of zakatable wealth",
        badge="ZAKAT",
        accent=(212, 175, 55),
        big_value=(_fmt_bdt(res["zakat"]) if res["due"]
                   else "Not Due"),
        big_label=("Your Zakat (2.5%)" if res["due"]
                   else "Below Nisab"),
        rows=rows,
    )


async def _send_result(update, res, gold_rate, silver_rate, label):
    text = _result_text(res, gold_rate, silver_rate, label)
    png = None
    if len(text) <= 1024:
        try:
            png = await asyncio.to_thread(
                _result_card, res, gold_rate, silver_rate)
        except Exception:
            png = None
    if png:
        try:
            await update.message.reply_photo(
                png, caption=text, parse_mode="HTML")
            return
        except Exception:
            pass
    await update.message.reply_text(text, parse_mode="HTML")


_STEPS = [
    ("cash", "💵 How much <b>cash</b> do you have in hand and in the bank? (BDT)\nSend the amount, or 0 if none."),
    ("gold_vori", "🥇 How much <b>gold</b> do you own? (vori)\n1 vori = 11.664 g. Send the vori, or 0 if none."),
    ("silver_vori", "🥈 How much <b>silver</b> do you own? (vori)\nSend the vori, or 0 if none."),
    ("assets", "🏪 <b>Business stock, goods for sale, or money others owe you?</b> (BDT)\nSend the amount, or 0 if none."),
    ("debts", "💳 <b>Debts / loans you owe</b> right now? (BDT)\nSend the amount, or 0 if none."),
]


def _start_session(chat_id: int, user_id: int, rates):
    # Rates are fetched by the caller in a thread — _get_rates
    # does blocking HTTP and must never run in the event loop.
    gold_rate, silver_rate, label = rates
    now = time.time()
    for k in [k for k, v in _SESSIONS.items()
              if now - v.get("ts", 0) > _SESSION_TTL]:
        _SESSIONS.pop(k, None)
    while len(_SESSIONS) >= 200:
        _SESSIONS.pop(next(iter(_SESSIONS)), None)
    _SESSIONS[(chat_id, user_id)] = {
        "step": 0, "data": {},
        "rates": (gold_rate, silver_rate, label),
        "ts": time.time(),
    }
    return _SESSIONS[(chat_id, user_id)]


def _session(chat_id: int, user_id: int):
    s = _SESSIONS.get((chat_id, user_id))
    if not s:
        return None
    if time.time() - s["ts"] > _SESSION_TTL:
        _SESSIONS.pop((chat_id, user_id), None)
        return None
    return s


def _step_keyboard():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("❌ Cancel", callback_data="zakat:cancel")],
    ])


async def _ask_step(update: Update, session: dict):
    _, prompt = _STEPS[session["step"]]
    await update.message.reply_text(
        prompt + "\n\nReply <i>cancel</i> to stop.",
        parse_mode="HTML",
        reply_markup=_step_keyboard(),
    )


async def zakat_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if args:
        nums = [_parse_amount(a) for a in args]
        if any(n is None for n in nums) or not 3 <= len(nums) <= 5:
            await update.message.reply_text(
                "🕌 <b>Zakat Calculator</b>\n\n"
                "Usage: <code>/zakat &lt;cash_BDT&gt; &lt;gold_vori&gt; "
                "&lt;silver_vori&gt; [assets_BDT] [debts_BDT]</code>\n"
                "Example: <code>/zakat 50000 2 0</code>\n"
                "Or just send /zakat and I will ask you step by step.",
                parse_mode="HTML",
            )
            return
        if nums[1] > 10000 or nums[2] > 100000:
            await update.message.reply_text(
                "❌ That gold/silver amount looks too large — "
                "send it in vori (1 vori = 11.664 g).")
            return
        data = {
            "cash": nums[0], "gold_vori": nums[1], "silver_vori": nums[2],
            "assets": nums[3] if len(nums) > 3 else 0.0,
            "debts": nums[4] if len(nums) > 4 else 0.0,
        }
        gold_rate, silver_rate, label = await asyncio.to_thread(
            _get_rates)
        res = _calculate(data, gold_rate, silver_rate)
        await _send_result(update, res, gold_rate, silver_rate, label)
        return
    if not update.effective_chat or not update.effective_user:
        return
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    rates = await asyncio.to_thread(_get_rates)
    session = _start_session(chat_id, user_id, rates)
    await update.message.reply_text(
        "🕌 <b>Zakat Calculator</b>\n\n"
        "Zakat is <b>2.5%</b> of your zakatable wealth, due when it "
        "reaches the Nisab (85g gold or 595g silver). I will ask 5 "
        "quick questions — cash, gold, silver, assets, debts — then "
        "tell you exactly how much Zakat you owe in Taka.\n\n"
        "Rates are live when reachable, otherwise approximate — the "
        "result always shows the rate used.",
        parse_mode="HTML",
    )
    await _ask_step(update, session)


async def _collect(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if (not update.effective_chat or not update.effective_user
            or not update.message):
        return
    chat_id = update.effective_chat.id
    user_id = update.effective_user.id
    session = _session(chat_id, user_id)
    if not session:
        return
    text = (update.message.text or "").strip()
    if text.lower() == "cancel":
        _SESSIONS.pop((chat_id, user_id), None)
        await update.message.reply_text("Zakat calculation cancelled.")
        raise ApplicationHandlerStop
    value = _parse_amount(text)
    if value is None:
        await update.message.reply_text(
            "Please send a number (e.g. 50000, 2, 0). Reply <i>cancel</i> to stop.",
            parse_mode="HTML",
        )
        raise ApplicationHandlerStop
    if not 0 <= session.get("step", 0) < len(_STEPS):
        _SESSIONS.pop((chat_id, user_id), None)
        return
    step_key, _prompt = _STEPS[session["step"]]
    if step_key in ("gold_vori", "silver_vori") and value > 100000:
        await update.message.reply_text(
            "That looks too large — send it in vori "
            "(1 vori = 11.664 g), or 0 if none.")
        raise ApplicationHandlerStop
    session["data"][step_key] = value
    session["ts"] = time.time()
    session["step"] += 1
    if session["step"] >= len(_STEPS):
        gold_rate, silver_rate, label = session["rates"]
        res = _calculate(session["data"], gold_rate, silver_rate)
        _SESSIONS.pop((chat_id, user_id), None)
        await _send_result(update, res, gold_rate, silver_rate, label)
        raise ApplicationHandlerStop
    await _ask_step(update, session)
    raise ApplicationHandlerStop


async def _cancel_btn(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if not (update.effective_chat and update.effective_user) \
            or _session(update.effective_chat.id,
                        update.effective_user.id) is None:
        await query.answer("No active calculation 🙂",
                           show_alert=True)
        return
    try:
        await query.answer()
    except Exception:
        pass
    _SESSIONS.pop(
        (update.effective_chat.id,
         update.effective_user.id), None)
    try:
        await query.edit_message_text("Zakat calculation cancelled.")
    except BadRequest:
        # Message already deleted/edited — nothing left to do.
        pass


class _AwaitingZakat(filters.MessageFilter):
    def filter(self, message):
        if not message or not message.text \
                or message.text.startswith("/"):
            return False
        if not message.from_user or not message.chat:
            return False
        return _session(message.chat_id,
                        message.from_user.id) is not None


def register(app):
    app.add_handler(CommandHandler("zakat", zakat_cmd))
    app.add_handler(CallbackQueryHandler(_cancel_btn, pattern=r"^zakat:cancel$"))
    app.add_handler(MessageHandler(_AwaitingZakat(), _collect), group=0)
