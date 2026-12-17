import asyncio
import html
import io
import re

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress

RDAP = "https://rdap.org/domain/"
MAX_DOMAINS = 10

DOMAIN_RE = re.compile(
    r"^(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+"
    r"[a-z]{2,}$", re.IGNORECASE)


def _clean(raw: str) -> str:
    d = raw.strip().lower()
    d = re.sub(r"^https?://", "", d)
    d = d.split("/")[0].split("?")[0].split(":")[0].strip().rstrip(".")
    if d.startswith("www."):
        d = d[4:]
    return d


def _fetch(domain: str) -> dict:
    import requests
    import time
    last_exc = None
    for attempt in range(2):
        try:
            r = requests.get(
                RDAP + domain, timeout=25,
                headers={"Accept": "application/json"})
            break
        except Exception as e:
            last_exc = e
            if attempt == 0:
                time.sleep(1)
    else:
        # No response: usually unregistered, maybe a network blip; hedge.
        raise RuntimeError(
            f"{domain}: no WHOIS record found — the domain may "
            "not be registered. (If you're sure it exists, the "
            "lookup itself may have failed — try again.)"
        ) from last_exc
    if r.status_code == 404:
        raise RuntimeError(
            f"{domain}: no WHOIS record — the domain may not be "
            "registered.")
    if r.status_code != 200:
        raise RuntimeError(
            f"{domain}: RDAP returned HTTP {r.status_code}.")
    try:
        data = r.json()
    except ValueError:
        raise RuntimeError(
            f"{domain}: RDAP returned an unreadable response."
        ) from None
    if not isinstance(data, dict):
        raise RuntimeError(
            f"{domain}: RDAP returned an unexpected response.")
    return data


def _registrar(data: dict):
    entities = data.get("entities")
    for ent in entities if isinstance(entities, list) else []:
        if not isinstance(ent, dict):
            continue
        if "registrar" in (ent.get("roles") or []):
            vcard = ent.get("vcardArray")
            props = (vcard[1] if isinstance(vcard, list)
                     and len(vcard) > 1 else [])
            for prop in props or []:
                if isinstance(prop, list) and len(prop) > 3 \
                        and prop[0] == "fn":
                    return str(prop[3])
    return None


def _event(data: dict, action: str):
    events = data.get("events")
    for ev in events if isinstance(events, list) else []:
        if isinstance(ev, dict) and ev.get("eventAction") == action:
            return str(ev.get("eventDate") or "")[:10] or None
    return None


def _status_list(data: dict) -> list:
    status = data.get("status")
    if isinstance(status, str):
        return [status]
    if isinstance(status, list):
        return [str(x) for x in status]
    return []


def _format(domain: str, data: dict) -> str:
    name = str(data.get("ldhName") or domain).lower()
    lines = [f"🌐 <b>{html.escape(name)}</b>", ""]
    registrar = _registrar(data)
    if registrar:
        lines.append(
            f"Registrar: <code>{html.escape(registrar[:120])}</code>")
    created = _event(data, "registration")
    if created:
        lines.append(f"Registered: <code>{html.escape(created)}</code>")
    expires = _event(data, "expiration")
    if expires:
        lines.append(f"Expires: <code>{html.escape(expires)}</code>")
    changed = _event(data, "last changed")
    if changed:
        lines.append(f"Last changed: <code>{html.escape(changed)}</code>")
    status = _status_list(data)
    if status:
        lines.append("Status: <code>"
                     + html.escape(", ".join(status[:4])[:160])
                     + "</code>")
    servers = data.get("nameservers")
    ns = [str(n.get("ldhName")).lower()
          for n in servers if isinstance(n, dict)
          and n.get("ldhName")] \
        if isinstance(servers, list) else []
    if ns:
        lines.append(
            "Nameservers: <code>"
            + html.escape(", ".join(ns[:4])[:200]) + "</code>")
    return "\n".join(lines)


def _domain_card_png(domain, data):
    from extensions.common import render_card
    name = str(data.get("ldhName") or domain).lower()
    rows = []
    registrar = _registrar(data)
    if registrar:
        rows.append(("Registrar", registrar))
    created = _event(data, "registration")
    if created:
        rows.append(("Registered", created))
    expires = _event(data, "expiration")
    if expires:
        rows.append(("Expires", expires))
    status = _status_list(data)
    if status:
        rows.append(("Status", ", ".join(status[:3])))
    servers = data.get("nameservers")
    ns = [str(n.get("ldhName")).lower()
          for n in servers if isinstance(n, dict)
          and n.get("ldhName")] \
        if isinstance(servers, list) else []
    if ns:
        rows.append(("Nameservers", ", ".join(ns[:2])))
    return render_card(name, subtitle="Domain WHOIS", rows=rows,
                       badge="DOMAIN", accent=(56, 189, 248))


def _lookup_all(domains, progress=None):
    # Parallel: 10 sequential RDAP calls could take minutes.
    import threading
    from concurrent.futures import ThreadPoolExecutor

    checked = 0
    lock = threading.Lock()

    def one(d):
        nonlocal checked
        try:
            data = _fetch(d)
            return _format(d, data), d, data
        except Exception as e:
            # One malformed RDAP reply must not kill the whole lookup.
            return (f"🌐 <b>{html.escape(d)}</b>\n\n"
                    f"❌ {html.escape(str(e))}", d, None)
        finally:
            if progress is not None:
                with lock:
                    checked += 1
                    progress.set(checked, len(domains))
                    progress.stage(
                        f"Checked {checked}/{len(domains)} domains")

    with ThreadPoolExecutor(max_workers=min(5, len(domains))) as ex:
        return list(ex.map(one, domains))


async def dmn_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        await update.message.reply_text(
            "🌐 <b>Domain WHOIS</b>\n\n"
            "Usage: <code>/dmn google.com</code>\n"
            "Multiple: <code>/dmn google.com facebook.com</code>\n\n"
            f"Up to {MAX_DOMAINS} domains in one command. Shows "
            "registrar, registration and expiration dates.",
            parse_mode="HTML")
        return
    domains = [_clean(a) for a in context.args]
    extra = len(domains) > MAX_DOMAINS
    domains = domains[:MAX_DOMAINS]
    bad = [d for d in domains if not DOMAIN_RE.match(d)]
    if bad:
        await update.message.reply_text(
            "❌ Not a valid domain: "
            + html.escape(", ".join(bad)) + "\n"
            "Send bare domains like <code>google.com</code>.",
            parse_mode="HTML")
        return
    p = await Progress.send(
        update.message, "🌐 <b>Domain WHOIS</b>",
        f"Looking up {len(domains)} domain"
        f"{'s' if len(domains) > 1 else ''}…", unit="domains")
    p.set(0, len(domains))
    p.stage(f"Checked 0/{len(domains)} domains")
    try:
        found = await asyncio.to_thread(_lookup_all, domains, p)
        results = [text for text, _d, _data in found]
        if extra:
            results.append(
                f"<i>Showing the first {MAX_DOMAINS} — send fewer "
                "domains to see the rest.</i>")
        # Split into <=3900-char messages (10 domains overflow one).
        # A single block can itself pass the limit: split by line.
        split_results = []
        for block in results:
            while len(block) > 3900:
                cut = block.rfind("\n", 0, 3900)
                cut = cut if cut > 0 else 3900
                split_results.append(block[:cut])
                block = block[cut:].lstrip("\n")
            split_results.append(block)
        chunks, cur = [], ""
        for block in split_results:
            if cur and len(cur) + len(block) + 2 > 3900:
                chunks.append(cur)
                cur = block
            else:
                cur = f"{cur}\n\n{block}" if cur else block
        if cur:
            chunks.append(cur)
        # Card for the first resolved domain; the rest follows as text.
        p.stage("Rendering card…")
        png = None
        for _text, d, data in found:
            if data is not None:
                try:
                    png = await asyncio.to_thread(
                        _domain_card_png, d, data)
                except Exception:
                    png = None
                break
        sent_photo = False
        if png:
            # Cut at a line boundary so HTML tags/entities are never split.
            caption = chunks[0]
            if len(caption) > 1024:
                cut = caption[:1000].rsplit("\n", 1)[0]
                caption = (cut if "\n" in caption[:1000]
                           else caption[:1000]) + "…"
            try:
                await update.message.reply_photo(
                    io.BytesIO(png), caption=caption,
                    parse_mode="HTML")
                sent_photo = True
            except Exception:
                sent_photo = False
        await p.finish()
        if sent_photo:
            rest = chunks[1:]
            if len(chunks[0]) > 1024:
                rest = [chunks[0]] + rest
            for chunk in rest:
                await update.message.reply_text(chunk,
                                                parse_mode="HTML")
        else:
            for chunk in chunks:
                await update.message.reply_text(chunk,
                                                parse_mode="HTML")
    except Exception as e:
        await p.fail(f"❌ {html.escape(str(e))}")


def register(app):
    app.add_handler(CommandHandler("dmn", dmn_cmd))
