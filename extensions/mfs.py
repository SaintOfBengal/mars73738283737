import asyncio
import html
import math
import re

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import render_card

# (label, charge per 1,000 Taka)
WALLETS = {
    "bkash": {
        "name": "bKash",
        "ussd": "*247#",
        "methods": [
            ("Priyo Agent", 13.95, "2 agents, first ৳50,000/month"),
            ("ATM", 14.90, "BRAC Bank / City Bank / Q-Cash"),
            ("Any agent", 18.50, "standard rate"),
        ],
        "send_money": "Send money: free",
    },
    "nagad": {
        "name": "Nagad",
        "ussd": "*167#",
        "methods": [
            ("App", 12.99, "regular account"),
            ("USSD *167#", 15.00, "also Islamic app"),
        ],
        "send_money": "Send money: app first 2/month free, then ৳5 · USSD ৳5",
    },
    "rocket": {
        "name": "Rocket",
        "ussd": "*322#",
        "methods": [
            ("DBBL ATM", 9.00, "ATM / FastTrack — cheapest"),
            # 4th value = minimum fee, actually applied below.
            ("DBBL branch", 9.00, "min fee ৳10", 10.00),
            ("Agent", 18.00, "general account"),
        ],
        "send_money": "Send money: free",
    },
}


def _fmt(n: float) -> str:
    s = f"{n:,.2f}"
    return s[:-3] if s.endswith(".00") else s


def _parse_amount(text: str):
    if not text:
        return None
    t = text.strip().lower().replace(",", "").replace("৳", "").replace("tk", "")
    m = re.fullmatch(r"(\d+(?:\.\d+)?)\s*k", t)
    if m:
        v = float(m.group(1)) * 1000
    else:
        try:
            v = float(t)
        except ValueError:
            return None
    if not math.isfinite(v) or v <= 0 or v > 100_000_000:
        return None
    return v


def _fee(amount: float, per_1000: float, min_fee: float = 0) -> float:
    return round(max(amount * per_1000 / 1000, min_fee), 2)


def _method_line(amount, method) -> str:
    label, per_1000, note = method[0], method[1], method[2]
    min_fee = method[3] if len(method) > 3 else 0
    fee = _fee(amount, per_1000, min_fee)
    # Min-fee routes on tiny amounts: fee can exceed the amount;
    # "You get" never goes negative.
    get = max(0.0, round(amount - fee, 2))
    need = round(amount + fee, 2)
    return (
        f"<b>{label}</b> — <code>৳{_fmt(per_1000)}/1k</code>\n"
        f"Fee: <code>৳{_fmt(fee)}</code> · You get: "
        f"<code>৳{_fmt(get)}</code>\n"
        f"Balance needed: <code>৳{_fmt(need)}</code>"
        + (f"\n<i>{note}</i>" if note else "")
    )


def _limit_note(amount: float) -> str:
    if amount > 30000:
        return (
            "\n⚠️ Per-transaction cash-out limit is ৳30,000 — "
            "split this into smaller cash-outs."
        )
    return ""


def _rate_card() -> str:
    lines = ["💸 <b>bKash / Nagad / Rocket — cash-out rates</b> (per ৳1,000)\n"]
    for key in ("bkash", "nagad", "rocket"):
        w = WALLETS[key]
        lines.append(f"<b>{w['name']}</b>  <code>{w['ussd']}</code>")
        for method in w["methods"]:
            label, rate, note = method[0], method[1], method[2]
            lines.append(
                f"{label}: <code>৳{_fmt(rate)}</code> <i>({note})</i>")
        lines.append(w["send_money"])
        lines.append("")
    lines.append("Try: <code>/mfs 5000</code> — cheapest route first.")
    lines.append("Or: <code>/bkash 10000</code> · <code>/nagad 2500</code> · <code>/rocket 5000</code>")
    lines.append("\n<i>Rates checked Dec 2026, VAT included. Confirm in your app before a big cash-out — rates change.</i>")
    return "\n".join(lines)


def _wallet_reply(key: str, amount: float) -> str:
    w = WALLETS[key]
    lines = [f"💸 <b>{w['name']} — cash out ৳{_fmt(amount)}</b>\n"]
    for method in w["methods"]:
        lines.append(_method_line(amount, method))
        lines.append("")
    lines.append(f"\n{w['send_money']} · Cash in: free")
    lines.append(_limit_note(amount))
    lines.append("\n<i>Rates checked Dec 2026. Confirm in your app before a big cash-out.</i>")
    return "\n".join(x for x in lines if x)


def _compare_reply(amount: float) -> str:
    rows = []
    for key in ("bkash", "nagad", "rocket"):
        w = WALLETS[key]
        for method in w["methods"]:
            min_fee = method[3] if len(method) > 3 else 0
            rows.append((method[1], w["name"], method[0], min_fee))
    # Sort by the actual fee for THIS amount (min-fee routes can
    # stop being cheapest on small amounts).
    rows.sort(key=lambda r: _fee(amount, r[0], r[3]))
    lines = [f"💸 <b>Cash out ৳{_fmt(amount)} — cheapest first</b>\n"]
    for i, (rate, name, label, min_fee) in enumerate(rows):
        fee = _fee(amount, rate, min_fee)
        get = max(0.0, round(amount - fee, 2))
        medal = "🏆 " if i == 0 else ""
        lines.append(
            f"{medal}<b>{name} · {label}</b> — "
            f"<code>৳{_fmt(rate)}/1k</code>\n"
            f"Fee: <code>৳{_fmt(fee)}</code> · You get: "
            f"<code>৳{_fmt(get)}</code>"
        )
        lines.append("")
    best, priciest = rows[0], rows[-1]
    lines.append(
        f"🏆 Cheapest: {best[1]} {best[2]} — saves "
        f"<code>৳{_fmt(_fee(amount, priciest[0], priciest[3]) - _fee(amount, best[0], best[3]))}</code> "
        f"vs the priciest route."
    )
    lines.append(_limit_note(amount))
    lines.append("\n<i>Rates checked Dec 2026. Confirm in your app before a big cash-out.</i>")
    return "\n".join(x for x in lines if x)


async def _reply(update: Update, text: str) -> None:
    await update.message.reply_text(text, parse_mode="HTML")


_ACCENTS = {
    "bkash": (236, 0, 140),
    "nagad": (238, 64, 54),
    "rocket": (139, 92, 246),
}


def _routes(amount):
    rows = []
    for key in ("bkash", "nagad", "rocket"):
        w = WALLETS[key]
        for method in w["methods"]:
            min_fee = method[3] if len(method) > 3 else 0
            rows.append((_fee(amount, method[1], min_fee),
                         w["name"], method[0], method[1]))
    rows.sort(key=lambda r: r[0])
    return rows


def _wallet_card(key: str, amount: float):
    w = WALLETS[key]
    fees = []
    rows = [("Amount", f"৳{_fmt(amount)}")]
    for method in w["methods"]:
        min_fee = method[3] if len(method) > 3 else 0
        fee = _fee(amount, method[1], min_fee)
        fees.append((fee, method[0]))
        rows.append((f"{method[0]} fee",
                     f"৳{_fmt(fee)} · get ৳{_fmt(max(0.0, amount - fee))}"))
    fees.sort()
    return render_card(
        f"{w['name']} Cash Out",
        subtitle=f"Cash out ৳{_fmt(amount)} · {w['ussd']}",
        badge=w["name"].upper(),
        accent=_ACCENTS.get(key, (34, 197, 94)),
        big_value=f"৳{_fmt(fees[0][0])}",
        big_label=f"Cheapest fee — {fees[0][1]}",
        rows=rows,
    )


def _compare_card(amount: float):
    rows_data = _routes(amount)
    best = rows_data[0]
    return render_card(
        "Cash Out Compare",
        subtitle=f"Cash out ৳{_fmt(amount)} — cheapest first",
        badge="MFS",
        big_value=f"৳{_fmt(best[0])}",
        big_label=f"Cheapest — {best[1]} {best[2]}",
        rows=[(f"{name} · {label}", f"Fee ৳{_fmt(fee)}")
              for fee, name, label, _rate in rows_data],
    )


def _rate_card_image():
    rows = []
    for key in ("bkash", "nagad", "rocket"):
        w = WALLETS[key]
        for method in w["methods"]:
            rows.append((f"{w['name']} · {method[0]}",
                         f"৳{_fmt(method[1])} / 1k"))
    return render_card(
        "Cash-Out Rates",
        subtitle="bKash / Nagad / Rocket — per ৳1,000",
        badge="MFS",
        rows=rows,
    )


async def _reply_card(update: Update, text: str, card_fn,
                      *card_args) -> None:
    png = None
    if len(text) <= 1024:
        try:
            png = await asyncio.to_thread(card_fn, *card_args)
        except Exception:
            png = None
    if png:
        try:
            await update.message.reply_photo(
                png, caption=text, parse_mode="HTML")
            return
        except Exception:
            pass
    await _reply(update, text)


async def _wallet_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE, key: str) -> None:
    amount = _parse_amount(context.args[0]) if context.args else None
    if amount is None:
        if context.args:
            await _reply(update, f"❌ '{html.escape(context.args[0])}' isn't an amount. Example: <code>/{key} 5000</code>")
            return
        await _reply_card(update, _rate_card(), _rate_card_image)
        return
    await _reply_card(update, _wallet_reply(key, amount),
                      _wallet_card, key, amount)


async def bkash_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _wallet_cmd(update, context, "bkash")


async def nagad_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _wallet_cmd(update, context, "nagad")


async def rocket_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await _wallet_cmd(update, context, "rocket")


async def mfs_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    amount = _parse_amount(context.args[0]) if context.args else None
    if amount is None:
        if context.args:
            await _reply(update, f"❌ '{html.escape(context.args[0])}' isn't an amount. Example: <code>/mfs 5000</code>")
            return
        await _reply_card(update, _rate_card(), _rate_card_image)
        return
    await _reply_card(update, _compare_reply(amount),
                      _compare_card, amount)


def register(app):
    app.add_handler(CommandHandler("bkash", bkash_cmd))
    app.add_handler(CommandHandler("nagad", nagad_cmd))
    app.add_handler(CommandHandler("rocket", rocket_cmd))
    app.add_handler(CommandHandler("mfs", mfs_cmd))
    app.add_handler(CommandHandler("cashout", mfs_cmd))
