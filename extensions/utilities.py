import asyncio
import html
import io
import math
import re
from urllib.parse import quote

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress, real_name
try:
    from extensions import privacy as _privacy
except ImportError:
    import privacy as _privacy


async def _deliver(msg, text, png):
    if png:
        caption = (text if len(text) <= 1024
                   else text[:1000].rsplit("\n", 1)[0] + "…")
        try:
            await msg.reply_photo(io.BytesIO(png), caption=caption,
                                  parse_mode="HTML")
            return
        except Exception:
            pass
    await msg.reply_text(text, parse_mode="HTML",
                         disable_web_page_preview=True)


def _card(*args, **kwargs):
    try:
        from extensions.common import render_card
        return render_card(*args, **kwargs)
    except Exception:
        return None


async def _card_async(*args, **kwargs):
    return await asyncio.to_thread(_card, *args, **kwargs)


async def id_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Bot API getChat only sees known users; strangers fall back to MTProto.
    if context.args:
        arg = context.args[0].strip()
        target = arg.lstrip("@")
        if not target or not (target.lstrip("-").isdigit()
                               or re.fullmatch(
                                   r"[A-Za-z][A-Za-z0-9_]{2,63}",
                                   target)):
            await update.message.reply_text(
                "❌ Give a @username or numeric ID — "
                "example: <code>/id @username</code>",
                parse_mode="HTML")
            return
        viewer = update.effective_user.id \
            if update.effective_user else None
        chat_type = update.effective_chat.type \
            if update.effective_chat else "private"
        if (target.casefold() == _privacy.OWNER_USERNAME or (
                target.isdigit() and _privacy.is_owner(int(target)))) \
                and not (chat_type == "private"
                         and _privacy.is_owner(viewer)):
            png = await _card_async(
                _privacy.OWNER_NAME, subtitle="Telegram User",
                rows=[("Username", f"@{_privacy.OWNER_USERNAME}")],
                badge="USER INFO", accent=(59, 130, 246))
            await _deliver(
                update.message,
                "👤 <b>User Information</b>\n\n"
                f"Name: {_privacy.OWNER_NAME}\n"
                f"Username: <code>@{_privacy.OWNER_USERNAME}</code>\n\n"
                "🔒 বাকি info strictly private.", png)
            return
        p = await Progress.send(
            update.message, "🆔 <b>User ID</b>",
            f"Looking up {html.escape(arg)}…")
        uid = None
        uname = None
        name = None
        try:
            if target.lstrip("-").isdigit():
                chat = await context.bot.get_chat(int(target))
            else:
                # getChat only resolves a username WITH the @.
                chat = await context.bot.get_chat("@" + target)
            uid = chat.id
            uname = getattr(chat, "username", None)
            name = real_name(chat) or getattr(chat, "title", None)
        except Exception:
            try:
                from extensions import mtproto as _mt
                if _mt.available():
                    resolved = await _mt.resolve_user(
                        int(target)
                        if target.lstrip("-").isdigit() else target,
                        username=None
                        if target.lstrip("-").isdigit() else target)
                    if resolved is not None:
                        uid = resolved["id"]
                        uname = resolved["username"]
                        name = real_name(resolved) or None
            except Exception:
                pass
        if uid is None:
            await p.fail(
                "❌ Couldn't find that user — check the "
                "username/ID, or the chat may be private.")
            return
        full = chat_type == "private" and (
            viewer == uid or _privacy.is_owner(viewer))
        if full:
            lines = ["🆔 <b>User ID</b>", "",
                     f"ID: <code>{uid}</code>"]
            rows = [("User ID", str(uid)),
                    ("Chat ID", str(update.effective_chat.id))]
        else:
            lines = ["👤 <b>User Information</b>", ""]
            rows = []
        if name:
            lines.append(f"Name: {html.escape(name)}")
        if uname:
            lines.append(
                f"Username: <code>@{html.escape(uname)}</code>")
            rows.insert(1 if full else 0, ("Username", f"@{uname}"))
        if full:
            lines.append(
                f"Chat ID: <code>{update.effective_chat.id}</code>")
        else:
            lines += ["", "🔒 বাকি info strictly private."]
        p.stage("Rendering card…")
        png = await _card_async(str(name or (f"@{uname}" if uname else "Telegram User")),
                    subtitle="Telegram User", rows=rows,
                    badge="USER ID", accent=(59, 130, 246))
        try:
            await _deliver(update.message, "\n".join(lines), png)
        finally:
            await p.finish()
        return
    u = update.effective_user
    if u is None:
        if update.effective_chat.type == "private":
            await update.message.reply_text(
                f"💬 Chat ID: <code>{update.effective_chat.id}</code>",
                parse_mode="HTML")
        return
    if update.effective_chat.type != "private":
        uname = (f"<code>@{html.escape(u.username)}</code>"
                 if u.username else "—")
        await update.message.reply_text(
            "👤 <b>User Information</b>\n\n"
            f"Name: {html.escape(real_name(u) or '—')}\n"
            f"Username: {uname}\n\n"
            "🔒 ID private chat-এ দেখো।", parse_mode="HTML")
        return
    # Escaped HTML: "_" in a username broke legacy Markdown.
    uname = f"<code>@{html.escape(u.username)}</code>" if u.username else "—"
    name = real_name(u)
    rows = [("User ID", str(u.id)),
            ("Chat ID", str(update.effective_chat.id))]
    if u.username:
        rows.insert(1, ("Username", f"@{u.username}"))
    png = await _card_async(name or "Your ID", subtitle="Telegram User",
                rows=rows, badge="USER ID", accent=(59, 130, 246))
    await _deliver(
        update.message,
        "🆔 <b>Your ID</b>\n\n"
        f"ID: <code>{u.id}</code>\n"
        f"Username: {uname}\n"
        f"Chat ID: <code>{update.effective_chat.id}</code>",
        png)


async def crypto_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🪙 <b>Crypto Price</b>\n\n"
            "Usage: <code>/crypto btc</code>\n"
            "Also: eth, sol, xrp, doge, bnb, usdt",
            parse_mode="HTML")
        return
    sym = context.args[0].lower()
    mapping = {"btc": "bitcoin", "eth": "ethereum", "usdt": "tether", "bnb": "binancecoin", "sol": "solana", "xrp": "ripple", "doge": "dogecoin"}
    coin = mapping.get(sym, sym)
    p = await Progress.send(
        update.message, "🪙 <b>Crypto Price</b>",
        f"Checking {html.escape(sym.upper())}…")
    try:
        import requests
        # Blocking HTTP: run off the event loop or the bot freezes.
        resp = await asyncio.to_thread(
            requests.get,
            "https://api.coingecko.com/api/v3/simple/price",
            params={"ids": coin, "vs_currencies": "usd,bdt", "include_24hr_change": "true"},
            timeout=15,
        )
        if resp.status_code == 429:
            await p.fail(
                "❌ Price service is rate-limiting right now — "
                "try again in a minute.")
            return
        r = resp.json()
        if not isinstance(r, dict) or coin not in r:
            await p.fail(
                f"❌ Coin '{html.escape(sym)}' not found. "
                "Try <code>/crypto btc</code>")
            return
        d = r[coin] if isinstance(r[coin], dict) else {}
        change = d.get("usd_24h_change")
        change_s = (f"{change:+.2f}%" if type(change) in (int, float)
                    and math.isfinite(change) else "—")
        def _money(v):
            return (f"{v:,}" if type(v) in (int, float)
                    and math.isfinite(v) else "—")
        text = (
            f"🪙 <b>{html.escape(coin.title())} ({html.escape(sym.upper())})</b>\n\n"
            f"USD: <code>${_money(d.get('usd'))}</code>\n"
            f"BDT: <code>৳{_money(d.get('bdt'))}</code>\n"
            f"24h change: <code>{change_s}</code>")
        png = await _card_async(
            f"{coin.title()} ({sym.upper()})",
            subtitle="Crypto Price",
            rows=[("BDT", f"৳{_money(d.get('bdt'))}"),
                  ("24h Change", change_s)],
            badge="CRYPTO", accent=(247, 147, 26),
            big_value=f"${_money(d.get('usd'))}", big_label="USD")
        await _deliver(update.message, text, png)
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")


async def github_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "Usage: /github <username> [repo]\n"
            "Example: /github torvalds\n"
            "Example: /github torvalds linux\n"
            "A full link works too: /github https://github.com/Poko-Apps")
        return
    raw = " ".join(context.args).strip()
    owner = repo = None
    m = re.match(
        r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)(?:/([^/\s]+?))?(?:\.git)?/?$",
        raw, re.IGNORECASE)
    if m:
        owner = m.group(1)
        repo = m.group(2) or None
    elif "/" in raw and len(raw.split()) == 1:
        owner, repo = raw.split("/", 1)
        repo = repo or None
    elif len(context.args) >= 2:
        owner, repo = context.args[0], context.args[1]
    else:
        owner = context.args[0]
    if not owner:
        await update.message.reply_text("❌ Give me a GitHub username or a github.com link.")
        return
    p = await Progress.send(
        update.message, "🐙 <b>GitHub</b>",
        f"Looking up {html.escape(owner)}"
        f"{'/' + html.escape(repo) if repo else ''}…")
    try:
        import requests
        from extensions.common import (
            github_headers, github_rate_limit_message)
        from urllib.parse import quote as _q
        if repo:
            url = (f"https://api.github.com/repos/"
                   f"{_q(owner, safe='')}/{_q(repo, safe='')}")
        else:
            url = f"https://api.github.com/users/{_q(owner, safe='')}"
        resp = await asyncio.to_thread(
            requests.get, url, headers=github_headers(), timeout=15)
        if resp.status_code == 403:
            friendly = github_rate_limit_message(resp)
            await p.fail(
                html.escape(friendly)
                if friendly
                else "❌ GitHub refused the request (403).")
            return
        if resp.status_code == 404:
            what = f"{owner}/{repo}" if repo else owner
            await p.fail(
                f"❌ GitHub: '{html.escape(what)}' not found — "
                "check the name, or it may be private.")
            return
        if resp.status_code != 200:
            await p.fail(
                f"❌ GitHub returned an error ({resp.status_code}). "
                "Try again in a bit.")
            return
        r = resp.json()
        if not isinstance(r, dict):
            await p.fail(
                "❌ GitHub returned an unexpected response.")
            return

        def _count(key):
            v = r.get(key)
            return f"{v:,}" if isinstance(v, (int, float)) else "0"
        if repo:
            desc = html.escape(
                str(r.get("description") or "").strip()[:500])
            text = (
                f"🐙 <b>{html.escape(str(r.get('full_name') or ''))}</b>\n\n"
                f"Stars: <code>{_count('stargazers_count')}</code>\n"
                f"Forks: <code>{_count('forks_count')}</code>"
                + (f"\n\n{desc}" if desc else "")
                + f"\n\n🔗 {html.escape(str(r.get('html_url') or ''))}")
            rows = [("Stars", f"{_count('stargazers_count')}"),
                    ("Forks", f"{_count('forks_count')}")]
            if r.get("language"):
                rows.append(("Language", str(r["language"])))
            if r.get("open_issues_count") is not None:
                rows.append(("Open Issues",
                             f"{_count('open_issues_count')}"))
            png = await _card_async(str(r.get("full_name") or f"{owner}/{repo}"),
                        subtitle="GitHub Repository", rows=rows,
                        badge="GITHUB", accent=(167, 139, 250))
            await _deliver(update.message, text, png)
            await p.finish()
        else:
            name = html.escape(str(r.get("name") or ""))
            text = (
                f"🐙 <b>{html.escape(str(r.get('login') or ''))}</b>"
                + (f" — {name}" if name else "") + "\n\n"
                f"Followers: <code>{_count('followers')}</code>\n"
                f"Following: <code>{_count('following')}</code>\n"
                f"Public repos: <code>{_count('public_repos')}</code>\n\n"
                f"🔗 {html.escape(str(r.get('html_url') or ''))}")
            png = await _card_async(
                str(r.get("name") or r.get("login") or owner),
                subtitle=f"@{r.get('login') or owner} on GitHub",
                rows=[("Followers", f"{_count('followers')}"),
                      ("Following", f"{_count('following')}"),
                      ("Public Repos",
                       f"{_count('public_repos')}")],
                badge="GITHUB", accent=(167, 139, 250))
            await _deliver(update.message, text, png)
            await p.finish()
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")


async def domain_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🌐 <b>Domain Lookup</b>\n\n"
            "Usage: <code>/domain google.com</code>",
            parse_mode="HTML")
        return
    dom = context.args[0].lower().replace("https://", "").replace("http://", "").split("/")[0].split("?")[0].rstrip(".")
    if not re.fullmatch(
            r"(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
            r"[a-z]{2,}", dom):
        await update.message.reply_text(
            "❌ Not a valid domain — try "
            "<code>/domain google.com</code>.", parse_mode="HTML")
        return
    p = await Progress.send(
        update.message, "🌐 <b>Domain Lookup</b>",
        f"Looking up {html.escape(dom)}…")
    try:
        import requests
        r = await asyncio.to_thread(
            requests.get,
            f"https://rdap.org/domain/{quote(dom, safe='')}",
            timeout=15)
        if r.status_code != 200:
            await p.fail(
                f"❌ Domain '{html.escape(dom)}' not found "
                "or RDAP blocked it.")
            return
        d = r.json()
        if not isinstance(d, dict):
            await p.fail("❌ RDAP returned an unexpected response.")
            return
        registrar = "—"
        entities = d.get("entities")
        for ent in entities if isinstance(entities, list) else []:
            if not isinstance(ent, dict):
                continue
            if "registrar" not in (ent.get("roles") or []):
                continue
            vcard = ent.get("vcardArray")
            props = (vcard[1] if isinstance(vcard, list)
                     and len(vcard) > 1 else [])
            for prop in props or []:
                if isinstance(prop, list) and len(prop) > 3 \
                        and prop[0] == "fn":
                    registrar = str(prop[3])[:120]
                    break
            if registrar != "—":
                break
        expires = ""
        events = d.get("events")
        for ev in events if isinstance(events, list) else []:
            if isinstance(ev, dict) and \
                    ev.get("eventAction") == "expiration":
                expires = str(ev.get("eventDate") or "")[:10]
        raw_status = d.get("status")
        if isinstance(raw_status, str):
            raw_status = [raw_status]
        status = ", ".join(
            str(x) for x in raw_status[:4]) \
            if isinstance(raw_status, list) else ""
        text = (
            f"🌐 <b>{html.escape(str(d.get('ldhName') or dom))}</b>\n\n"
            f"Registrar: <code>{html.escape(registrar)}</code>\n"
            + (f"Expires: <code>{html.escape(expires)}</code>\n"
               if expires else "")
            + f"Status: <code>{html.escape(status) or '—'}</code>")
        rows = [("Registrar", registrar)]
        if expires:
            rows.append(("Expires", expires))
        rows.append(("Status", status or "—"))
        png = await _card_async(str(d.get("ldhName") or dom),
                    subtitle="Domain WHOIS", rows=rows,
                    badge="DOMAIN", accent=(56, 189, 248))
        await _deliver(update.message, text, png)
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")


async def convert_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if len(context.args) < 3:
        await update.message.reply_text(
            "💱 <b>Converter</b>\n\n"
            "Currency: <code>/convert 100 USD BDT</code>\n"
            "Length: <code>/convert 5 km m</code>\n"
            "Weight: <code>/convert 2 kg lb</code>\n"
            "Temperature: <code>/convert 100 c f</code>",
            parse_mode="HTML")
        return
    try:
        amount = float(context.args[0].replace(",", ""))
        if not math.isfinite(amount) or abs(amount) > 1e15:
            raise ValueError
    except ValueError:
        await update.message.reply_text(
            "❌ That amount isn't a number. "
            "Example: <code>/convert 100 USD BDT</code>",
            parse_mode="HTML")
        return
    frm_raw, to_raw = context.args[1], context.args[2]
    # Length/weight first; never mix families (km -> kg is nonsense).
    length = {"km": 1000.0, "m": 1.0, "cm": 0.01, "mm": 0.001,
              "mi": 1609.344, "ft": 0.3048, "in": 0.0254}
    weight = {"kg": 1000.0, "g": 1.0, "lb": 453.592, "oz": 28.3495}
    temp = {"c": "°C", "f": "°F", "k": "K",
            "celsius": "°C", "fahrenheit": "°F", "kelvin": "K"}
    f, t = frm_raw.lower(), to_raw.lower()
    if f in temp and t in temp:
        celsius = {"°C": amount, "°F": (amount - 32) * 5 / 9,
                   "K": amount - 273.15}[temp[f]]
        result = {"°C": celsius, "°F": celsius * 9 / 5 + 32,
                  "K": celsius + 273.15}[temp[t]]
        png = await _card_async(
            "Converter", subtitle=f"{temp[f]} to {temp[t]}",
            rows=[("From", f"{amount:g} {temp[f]}"),
                  ("To", f"{result:,.6g} {temp[t]}")],
            badge="CONVERT", accent=(245, 158, 11),
            big_value=f"{result:,.6g} {temp[t]}", big_label="result")
        await _deliver(
            update.message,
            f"🌡️ <b>{amount:g} {temp[f]}</b> = "
            f"<code>{result:,.6g} {temp[t]}</code>", png)
        return
    for family in (length, weight):
        if f in family and t in family:
            result = amount * family[f] / family[t]
            rate = family[f] / family[t]
            png = await _card_async(
                "Converter", subtitle=f"{f} to {t}",
                rows=[("From", f"{amount:g} {f}"),
                      ("To", f"{result:,.6g} {t}"),
                      ("Rate", f"1 {f} = {rate:,.6g} {t}")],
                badge="CONVERT", accent=(245, 158, 11),
                big_value=f"{result:,.6g} {t}", big_label="result")
            await _deliver(
                update.message,
                f"🔄 <b>{amount:g} {f}</b> = "
                f"<code>{result:,.6g} {t}</code>", png)
            return
    if (f in length or f in weight or f in temp) \
            or (t in length or t in weight or t in temp):
        await update.message.reply_text(
            "❌ Those units don't convert into each other. "
            "Try <code>/convert 5 km m</code> or "
            "<code>/convert 100 USD BDT</code>.",
            parse_mode="HTML")
        return
    frm, to = frm_raw.upper(), to_raw.upper()
    if not (frm.isalpha() and to.isalpha()
            and len(frm) == 3 and len(to) == 3):
        await update.message.reply_text(
            "❌ Use 3-letter currency codes, like "
            "<code>/convert 100 USD BDT</code>.",
            parse_mode="HTML")
        return
    p = await Progress.send(
        update.message, "💱 <b>Converter</b>",
        f"Converting {amount:g} {html.escape(frm)} → "
        f"{html.escape(to)}…")
    try:
        import requests
        r = await asyncio.to_thread(
            requests.get, "https://api.frankfurter.app/latest",
            params={"amount": amount, "from": frm, "to": to},
            timeout=15)
        payload = r.json() if r.status_code == 200 else {}
        rates = payload.get("rates") \
            if isinstance(payload, dict) else {}
        if not isinstance(rates, dict):
            rates = {}
        if to in rates and isinstance(rates[to], (int, float)) \
                and math.isfinite(rates[to]):
            rate = rates[to] / amount if amount else 0
            png = await _card_async(
                "Converter", subtitle=f"{frm} to {to}",
                rows=[("From", f"{amount:g} {frm}"),
                      ("To", f"{rates[to]:,.2f} {to}"),
                      ("Rate", f"1 {frm} = {rate:,.4f} {to}")],
                badge="CONVERT", accent=(245, 158, 11),
                big_value=f"{rates[to]:,.2f} {to}",
                big_label="result")
            await _deliver(
                update.message,
                f"💱 <b>{amount:g} {frm}</b> = "
                f"<code>{rates[to]:,.2f} {to}</code>", png)
            await p.finish()
        else:
            await p.fail(
                f"❌ Couldn't convert {html.escape(frm)} → "
                f"{html.escape(to)}. Check the currency codes "
                "and try again.")
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")


def register(app):
    app.add_handler(CommandHandler("id", id_cmd))
    app.add_handler(CommandHandler("crypto", crypto_cmd))
    app.add_handler(CommandHandler("github", github_cmd))
    app.add_handler(CommandHandler("domain", domain_cmd))
    app.add_handler(CommandHandler("convert", convert_cmd))
