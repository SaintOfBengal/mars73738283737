import asyncio
import html
import io
import json
import re
import secrets

import requests
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from extensions.common import PersistedDict, Progress, render_card

MCP_URL = "https://coupossum.com/mcp"
_MCP_HDRS = {"Content-Type": "application/json",
             "Accept": "application/json, text/event-stream"}
_MCP_TIMEOUT = 30

# Older PTB lacks style=; detect once, degrade to plain.
try:
    InlineKeyboardButton("x", callback_data="y", style="primary")
    _BTN_STYLE = True
except TypeError:
    _BTN_STYLE = False


def _btn(text, style=None, url=None, callback_data=None):
    kw = {}
    if url is not None:
        kw["url"] = url
    if callback_data is not None:
        kw["callback_data"] = callback_data
    if style and _BTN_STYLE:
        kw["style"] = style
    return InlineKeyboardButton(text, **kw)


MAX_SEARCHES = 30
MAX_STORES = 8
MAX_OFFERS = 6

# search_id -> {"query": str, "stores": [store, ...]}
_SEARCHES = PersistedDict("coupon_searches.json")


def _new_search_id() -> str:
    while True:
        sid = secrets.token_hex(3)
        if sid not in _SEARCHES:
            return sid


def _store_search(query: str, stores: list) -> str:
    while len(_SEARCHES) >= MAX_SEARCHES:
        _SEARCHES.pop(next(iter(_SEARCHES)))
    sid = _new_search_id()
    _SEARCHES[sid] = {"query": query[:80],
                      "stores": stores[:MAX_STORES]}
    return sid


def _parse_rpc_response(resp):
    ctype = resp.headers.get("content-type", "")
    text = resp.text
    if "text/event-stream" in ctype:
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    obj = json.loads(payload)
                except ValueError:
                    continue
                if isinstance(obj, dict) and "error" in obj:
                    raise RuntimeError(f"MCP error: {obj['error']}")
                if isinstance(obj, dict) and "result" in obj:
                    return obj["result"]
        raise RuntimeError("No JSON-RPC result in MCP reply.")
    obj = resp.json()
    if not isinstance(obj, dict):
        raise RuntimeError("MCP returned an unexpected reply.")
    if "error" in obj:
        raise RuntimeError(f"MCP error: {obj['error']}")
    return obj.get("result", obj)


def _mcp_tool(tool_name: str, arguments: dict) -> str:
    s = requests.Session()
    try:
        return _mcp_tool_session(s, tool_name, arguments)
    finally:
        s.close()


def _mcp_tool_session(s, tool_name: str, arguments: dict) -> str:
    r = s.post(MCP_URL, json={
        "jsonrpc": "2.0", "id": 1, "method": "initialize",
        "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                   "clientInfo": {"name": "mars-ai", "version": "1.0"}}},
        headers=_MCP_HDRS, timeout=_MCP_TIMEOUT)
    r.raise_for_status()
    sid = r.headers.get("mcp-session-id")
    h = dict(_MCP_HDRS)
    if sid:
        h["mcp-session-id"] = sid
    _parse_rpc_response(r)
    try:
        s.post(MCP_URL, json={"jsonrpc": "2.0",
                              "method": "notifications/initialized"},
               headers=h, timeout=_MCP_TIMEOUT)
    except Exception:
        pass
    r2 = s.post(MCP_URL, json={
        "jsonrpc": "2.0", "id": 2, "method": "tools/call",
        "params": {"name": tool_name, "arguments": arguments}},
        headers=h, timeout=_MCP_TIMEOUT)
    r2.raise_for_status()
    result = _parse_rpc_response(r2)
    if not isinstance(result, dict):
        raise RuntimeError("MCP returned an unexpected reply.")
    content = result.get("content", [])
    texts = [str(c.get("text", "")) for c in content
             if isinstance(c, dict) and c.get("type") == "text"] \
        if isinstance(content, list) else []
    return "\n".join(texts)


def _parse_tool_json(text: str):
    # JSON is followed by a disclosure line; parse only the leading value.
    text = (text or "").strip()
    if not text:
        return None, ""
    try:
        data, _idx = json.JSONDecoder().raw_decode(text)
    except ValueError:
        return None, text
    return data, ""


def _store_list_text(query: str) -> str:
    return (
        "🏷️ <b>Coupon Finder</b>\n\n"
        f"Stores matching <b>{html.escape(query)}</b>:\n"
        "Pick a store to view its coupons."
    )


def _store_list_keyboard(sid: str, stores: list):
    rows = []
    for i, st in enumerate(stores[:MAX_STORES]):
        name = st.get("store", "?")
        count = st.get("current_offers")
        label = f"🏪 {str(name)[:40]}"
        if isinstance(count, int):
            label += f" · {count} offer{'s' if count != 1 else ''}"
        rows.append([_btn(label, style="success",
                          callback_data=f"coupon:store:{sid}:{i}")])
    rows.append([_btn("🗑️ Close", style="danger",
                      callback_data="coupon:close")])
    return InlineKeyboardMarkup(rows)


def _offer_line(offer: dict) -> str:
    title = html.escape(str(offer.get("title") or "Offer")[:140])
    discount = str(offer["discount"])[:80] \
        if offer.get("discount") else None
    code = str(offer["code"])[:64] if offer.get("code") else None
    ends = str(offer["ends"])[:60] if offer.get("ends") else None
    line = f"🎟️ <b>{title}</b>"
    if discount:
        line += f"\nDiscount: {html.escape(str(discount))}"
    if code:
        line += f"\nCode: <code>{html.escape(str(code))}</code>"
    else:
        line += "\nCode: <i>none needed — just open the deal</i>"
    if ends:
        line += f"\nEnds: {html.escape(str(ends))}"
    return line


def _offers_text(store_name: str, offers: list, total: int | None) -> str:
    text = f"🏷️ <b>{html.escape(store_name)}</b>"
    if total is not None:
        text += f" — {total} offer{'s' if total != 1 else ''}"
    text += "\n\n"
    shown = offers[:MAX_OFFERS]
    text += "\n\n".join(_offer_line(o) for o in shown)
    if total is not None and total > len(shown):
        text += f"\n\n<i>Showing {len(shown)} of {total} offers.</i>"
    text += ("\n\n⚠️ Real offers from the store's affiliate feed — "
             "try a code at checkout, I can't guarantee it still works.")
    return text


def _offers_keyboard(sid: str, store_page: str | None):
    rows = []
    if store_page and str(store_page).startswith(("http://", "https://")):
        rows.append([_btn("🔗 View all on Coupossum", url=store_page)])
    rows.append([
        _btn("« Back", style="success", callback_data=f"coupon:back:{sid}"),
        _btn("🗑️ Close", style="danger", callback_data="coupon:close"),
    ])
    return InlineKeyboardMarkup(rows)


def _offers_png(store_name: str, offers: list, total):
    rows = []
    for o in offers[:6]:
        discount = str(o.get("discount") or "Deal")[:28]
        code = o.get("code")
        value = str(code)[:34] if code else "No code needed"
        rows.append((discount, value))
    subtitle = (f"{total} offers available" if total is not None
                else "Current offers")
    try:
        return render_card(
            str(store_name)[:48], subtitle=subtitle, rows=rows,
            badge="COUPONS", accent=(251, 191, 36))
    except Exception:
        return None


def _offers_caption(store_name: str, offers: list, total) -> str:
    head = f"🏷️ <b>{html.escape(store_name)}</b>"
    if total is not None:
        head += f" — {total} offer{'s' if total != 1 else ''}"
    foot = "\n\n⚠️ Try a code at checkout — I can't guarantee it works."
    parts = [head, ""]
    used = len(head) + len(foot) + 2
    shown = 0
    for o in offers[:MAX_OFFERS]:
        line = _offer_line(o)
        if used + len(line) + 2 > 1000:
            break
        parts.append(line)
        parts.append("")
        used += len(line) + 2
        shown += 1
    if total is not None and total > shown:
        parts.append(f"<i>Showing {shown} of {total} offers.</i>")
    return "\n".join(parts).strip() + foot


def _no_results_text(query: str) -> str:
    return (
        "🏷️ <b>Coupon Finder</b>\n\n"
        f"No real coupon codes or deals found for "
        f"<b>{html.escape(query)}</b> right now.\n\n"
        "Try a different store name (e.g. /coupon nike), or check "
        "the store's official offers page / app voucher centre."
    )


async def _send_html(update, text, reply_markup=None):
    try:
        await update.message.reply_text(
            text, parse_mode="HTML", reply_markup=reply_markup)
    except BadRequest:
        import re as _re
        plain = html.unescape(_re.sub(r"</?[^>]+>", "", text))
        await update.message.reply_text(plain, reply_markup=reply_markup)


async def _edit_html(q, text, reply_markup=None, bot=None):
    # Current message may be a photo card: edit caption or resend.
    msg = q.message
    if msg is not None and msg.photo:
        cap = text if len(text) <= 1000 else text[:960] + "…"
        try:
            await q.edit_message_caption(
                caption=cap, parse_mode="HTML",
                reply_markup=reply_markup)
            return
        except Exception as e:
            if "not modified" in str(e).lower():
                return
        if bot is not None:
            try:
                await bot.send_message(
                    msg.chat_id, text, parse_mode="HTML",
                    reply_markup=reply_markup)
                try:
                    await msg.delete()
                except Exception:
                    pass
                return
            except Exception:
                pass
    try:
        await q.edit_message_text(
            text, parse_mode="HTML", reply_markup=reply_markup)
    except BadRequest as e:
        if "message is not modified" in str(e).lower():
            return
        # Strip tags ourselves; Telegram fallback would show raw HTML.
        import re as _re
        plain = html.unescape(_re.sub(r"</?[^>]+>", "", text))
        try:
            await q.edit_message_text(plain, reply_markup=reply_markup)
        except Exception:
            pass


async def _show_offers(q, bot, store_name, offers, total, kb):
    png = await asyncio.to_thread(
        _offers_png, store_name, offers, total)
    if png:
        cap = _offers_caption(store_name, offers, total)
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
            await bot.send_photo(q.message.chat_id,
                                 io.BytesIO(png), caption=cap,
                                 parse_mode="HTML", reply_markup=kb)
            try:
                await q.message.delete()
            except Exception:
                pass
            return
        except Exception:
            pass
    await _edit_html(q, _offers_text(store_name, offers, total),
                     reply_markup=kb, bot=bot)


BD_STORES = {
    "daraz": ("Daraz Bangladesh", "https://www.daraz.com.bd/",
              "Daraz mostly uses vouchers you collect in the app "
              "(Voucher Centre), not typed codes — collect before "
              "checkout, payment offers (bKash/Nagad/bank) stack."),
    "foodpanda": ("foodpanda Bangladesh", "https://www.foodpanda.com.bd/",
                  "Codes appear in the app banner / PRO deals."),
    "pickaboo": ("Pickaboo", "https://www.pickaboo.com/", ""),
    "shajgoj": ("Shajgoj", "https://www.shajgoj.com/", ""),
    "chaldal": ("Chaldal", "https://chaldal.com/", ""),
    "rokomari": ("Rokomari", "https://www.rokomari.com/", ""),
    "star tech": ("Star Tech", "https://www.startech.com.bd/", ""),
    "startech": ("Star Tech", "https://www.startech.com.bd/", ""),
    "ajkerdeal": ("AjkerDeal", "https://ajkerdeal.com/", ""),
    "othoba": ("Othoba", "https://www.othoba.com/", ""),
    "bkash": ("bKash", "https://www.bkash.com/", ""),
    "nagad": ("Nagad", "https://nagad.com.bd/", ""),
    "pathao": ("Pathao", "https://pathao.com/", ""),
    "evaly": ("Evaly", "https://evaly.com.bd/", ""),
    "fabrilife": ("Fabrilife", "https://fabrilife.com/", ""),
    "aarong": ("Aarong", "https://www.aarong.com/", ""),
}

_CODE_STOP = {"CODE", "COUPON", "PROMO", "OFF", "THE", "AND", "FOR",
              "WITH", "YOUR", "THIS", "THAT", "FROM", "DECEMBER",
              "NOVEMBER", "JANUARY", "SALE", "DEAL", "DEALS",
              "VOUCHER", "DISCOUNT", "OFFERS", "STORE", "ONLINE"}


def _extract_code(text: str):
    pats = [
        r"(?i:using|use|with|enter|apply)\s+(?i:the\s+)?(?i:promo\s+|coupon\s+|voucher\s+)?(?i:code)\s*[:\-]?\s*['\"]?([A-Z][A-Z0-9]{3,19})\b",
        r"(?i:promo|coupon|voucher)\s+(?i:code)\s*[:\-]\s*['\"]?([A-Z][A-Z0-9]{3,19})\b",
        r"(?i:code)\s*[:\-]\s*([A-Z][A-Z0-9]{3,19})\b",
    ]
    for pat in pats:
        for m in re.finditer(pat, text or ""):
            code = m.group(1)
            if code not in _CODE_STOP and any(c.isdigit() for c in code) \
                    or (code not in _CODE_STOP and len(code) >= 5
                        and code.isalpha() and code.isupper()):
                return code
    return None


def _extract_discount(text: str):
    m = re.search(
        r"(\d{1,3}%\s*(?:off|cashback|discount)"
        r"|(?:Tk\.?|\u09f3|\$)\s?[\d,]+\s*(?:off|cashback|discount)"
        r"|up to \d{1,3}%[^.]{0,30})", text or "", re.I)
    return m.group(1).strip() if m else None


def _extract_ends(text: str):
    m = re.search(
        r"(?:expires?|valid (?:till|until|through)|ends?)\s*[:\-]?\s*"
        r"([0-9]{1,2}\s*(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s*20\d\d"
        r"|(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s*[0-9]{1,2},?\s*20\d\d"
        r"|[0-9]{1,2}/[0-9]{1,2}/20\d\d)", text or "", re.I)
    return m.group(1) if m else None


def _web_deals(query: str) -> list:
    """Tavily web search fallback (key if set, else keyless).
    Returns offer dicts; codes only when a source states them."""
    key = ""
    try:
        from extensions.ai import _tavily_key
        key = _tavily_key()
    except Exception:
        key = ""
    headers = {"Content-Type": "application/json"}
    payload = {"query": f"{query} promo code coupon voucher offer",
               "search_depth": "basic", "max_results": 8}
    if key:
        payload["api_key"] = key
    else:
        headers["X-Tavily-Access-Mode"] = "keyless"
    try:
        r = requests.post("https://api.tavily.com/search",
                          headers=headers, json=payload, timeout=25)
        if r.status_code != 200:
            return []
        results = r.json().get("results") or []
    except Exception:
        return []
    offers, seen = [], set()
    qwords = [w for w in re.findall(r"[a-z0-9]+", query.lower())
              if len(w) > 2]
    for item in results:
        if not isinstance(item, dict):
            continue
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        content = str(item.get("content") or "")
        if not title or not url.startswith(("http://", "https://")) \
                or "/" not in url.split("://", 1)[1]:
            continue
        blob = (title + " " + content + " " + url).lower()
        if qwords and not any(w in blob for w in qwords):
            continue
        code = _extract_code(content) or _extract_code(title)
        key2 = (code or title.lower()[:60])
        if key2 in seen:
            continue
        seen.add(key2)
        offers.append({
            "title": title[:110], "code": code,
            "discount": _extract_discount(title + " " + content),
            "ends": _extract_ends(content),
            "link": url,
            "source": url.split("://", 1)[1].split("/")[0][:60],
            "note": content.strip()[:220],
        })
        if len(offers) >= MAX_OFFERS:
            break
    offers.sort(key=lambda o: 0 if o["code"] else 1)
    return offers


def _bd_store(query: str):
    q = query.strip().lower()
    for k, v in BD_STORES.items():
        if q == k or re.search(
                r"(?<![a-z0-9])" + re.escape(k) + r"(?![a-z0-9])", q):
            return v
    return None


def _web_offers_text(query: str, offers: list) -> str:
    bd = _bd_store(query)
    name = bd[0] if bd else query
    lines = [f"🏷️ <b>{html.escape(name)}</b> — web deals", ""]
    for o in offers:
        lines.append(_offer_line(o))
        if o.get("note"):
            lines.append(html.escape(o["note"][:200]))
        lines.append(
            f'<a href="{html.escape(o["link"], quote=True)}">' 
            f"🔗 {html.escape(o.get('source') or 'Source')}</a>")
        lines.append("")
    if bd and bd[2]:
        lines.append(f"ℹ️ {html.escape(bd[2])}")
        lines.append("")
    lines.append("⚠️ Codes are as stated by the source — try at "
                 "checkout, I can't guarantee they still work.")
    return "\n".join(lines).strip()


def _web_offers_keyboard(query: str):
    rows = []
    bd = _bd_store(query)
    if bd:
        rows.append([_btn(f"🛒 Open {bd[0]}", url=bd[1])])
    rows.append([_btn("🗑️ Close", style="danger",
                      callback_data="coupon:close")])
    return InlineKeyboardMarkup(rows)


async def coupon_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🏷️ <b>Coupon Finder</b>\n\n"
            "Usage: <code>/coupon &lt;store&gt;</code>\n"
            "Example: <code>/coupon nike</code>\n\n"
            "I'll search real coupon/deal feeds for that store. "
            "Pick a store from the list to see its codes — tap a "
            "code to copy it.",
            parse_mode="HTML",
        )
        return
    query = " ".join(context.args).strip()[:80]
    status = await Progress.send(
        update.message, "🏷️ <b>Searching real deals…</b>")
    try:
        text = await asyncio.to_thread(
            _mcp_tool, "search_stores", {"query": query, "limit": MAX_STORES})
        stores, _msg = _parse_tool_json(text)
        if isinstance(stores, list):
            stores = [s for s in stores if isinstance(s, dict)]
        if isinstance(stores, list) and stores:
            sid = _store_search(query, stores)
            try:
                await status.finish()
            except Exception:
                pass
            await _send_html(
                update, _store_list_text(query),
                reply_markup=_store_list_keyboard(sid, stores))
            return
        text2 = await asyncio.to_thread(
            _mcp_tool, "search_coupons", {"query": query})
        offers, _msg2 = _parse_tool_json(text2)
        if isinstance(offers, list):
            offers = [o for o in offers if isinstance(o, dict)]
        try:
            await status.finish()
        except Exception:
            pass
        if isinstance(offers, list) and offers:
            kb = InlineKeyboardMarkup([[
                _btn("🗑️ Close", style="danger",
                     callback_data="coupon:close")]])
            png = await asyncio.to_thread(
                _offers_png, query, offers, len(offers))
            sent = False
            if png:
                try:
                    await update.message.reply_photo(
                        io.BytesIO(png),
                        caption=_offers_caption(
                            query, offers, len(offers)),
                        parse_mode="HTML", reply_markup=kb)
                    sent = True
                except Exception:
                    sent = False
            if not sent:
                await _send_html(
                    update, _offers_text(query, offers, len(offers)),
                    reply_markup=kb)
        else:
            web = await asyncio.to_thread(_web_deals, query)
            if web:
                await _send_html(
                    update, _web_offers_text(query, web),
                    reply_markup=_web_offers_keyboard(query))
            else:
                await _send_html(
                    update, _no_results_text(query),
                    reply_markup=_web_offers_keyboard(query)
                    if _bd_store(query) else None)
    except Exception as e:
        # Feed down must not dead-end: fall back to web deals.
        try:
            web = await asyncio.to_thread(_web_deals, query)
        except Exception:
            web = []
        try:
            await status.finish()
        except Exception:
            pass
        if web:
            await _send_html(
                update, _web_offers_text(query, web),
                reply_markup=_web_offers_keyboard(query))
            return
        try:
            await update.message.reply_text(
                f"❌ Coupon search failed: {e}\n\n"
                "The coupon feed may be down — try again in a bit.")
        except Exception:
            pass


async def coupon_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    try:
        await q.answer()
    except Exception:
        pass

    if data == "coupon:close":
        try:
            await q.delete_message()
        except Exception:
            try:
                await q.edit_message_text("Closed.")
            except Exception:
                pass
        return

    parts = data.split(":")
    if len(parts) < 3:
        return
    sid = parts[2]
    search = _SEARCHES.get(sid)

    if data.startswith("coupon:back:"):
        if not search:
            await _edit_html(
                q, "🏷️ <b>Coupon Finder</b>\n\nThis search expired "
                "— run <code>/coupon &lt;store&gt;</code> again.",
                bot=context.bot)
            return
        await _edit_html(
            q, _store_list_text(search["query"]),
            reply_markup=_store_list_keyboard(sid, search["stores"]),
            bot=context.bot)
        return

    if data.startswith("coupon:store:"):
        if not search:
            await _edit_html(
                q, "🏷️ <b>Coupon Finder</b>\n\nThis search expired "
                "— run <code>/coupon &lt;store&gt;</code> again.",
                bot=context.bot)
            return
        try:
            idx = int(parts[3])
        except (ValueError, IndexError):
            return
        # Reject negative indexes: a forged -1 must not pick the last store.
        if not 0 <= idx < len(search["stores"]):
            return
        store = search["stores"][idx]
        if not isinstance(store, dict):
            return
        store_name = str(store.get("store") or store.get("domain")
                         or "Store")
        store_arg = store.get("store") or store.get("domain") or store_name
        try:
            text = await asyncio.to_thread(
                _mcp_tool, "get_store_offers", {"store": store_arg})
            offers, _msg = _parse_tool_json(text)
            if isinstance(offers, list):
                offers = [o for o in offers if isinstance(o, dict)]
        except Exception as e:
            await _edit_html(
                q, f"❌ Couldn't load {html.escape(store_name)} offers: "
                f"{html.escape(str(e))}",
                reply_markup=_store_list_keyboard(sid, search["stores"]),
                bot=context.bot)
            return
        if isinstance(offers, list) and offers:
            total = store.get("current_offers")
            if type(total) is not int or total < 0:
                total = None
            await _show_offers(
                q, context.bot, store_name, offers, total,
                _offers_keyboard(sid, store.get("store_page")))
        else:
            await _edit_html(
                q, _no_results_text(store_name),
                reply_markup=_store_list_keyboard(sid, search["stores"]),
                bot=context.bot)


def register(app):
    app.add_handler(CommandHandler("coupon", coupon_cmd))
    app.add_handler(CallbackQueryHandler(
        coupon_callback, pattern="^coupon:"))
