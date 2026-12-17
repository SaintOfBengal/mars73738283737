import asyncio
import html
import io
import ipaddress
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib.parse import quote

from telegram import Update
from telegram.ext import CommandHandler, ContextTypes

from extensions.common import Progress

IP_RE = re.compile(
    r"\b(?:\d{1,3}\.){3}\d{1,3}\b|"
    r"\b(?:[0-9A-Fa-f]{0,4}:){2,7}[0-9A-Fa-f]{0,4}\b")
IPAPI_FIELDS = ("status,message,country,countryCode,regionName,city,"
                "zip,lat,lon,timezone,isp,org,as,mobile,proxy,hosting,"
                "query")

# Gates only check the site loads through the proxy; no logins/payments.
GATES = [
    ("Stripe", "https://stripe.com"),
    ("PayPal", "https://www.paypal.com"),
    ("Braintree", "https://www.braintreepayments.com"),
    ("Shopify", "https://www.shopify.com"),
    ("Clover", "https://www.clover.com"),
    ("NMI", "https://www.nmi.com"),
    ("Square", "https://squareup.com"),
    ("Authnet", "https://authorize.net"),
    ("Fastspring", "https://fastspring.com"),
    ("Adyen", "https://www.adyen.com"),
    ("CyberSource", "https://www.cybersource.com"),
    ("Google", "https://www.google.com"),
]

HOST_RE = re.compile(
    r"^(?=.{1,253}$)(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
    r"(\.(?!-)[A-Za-z0-9-]{1,63}(?<!-))*$")


def _requests():
    import requests
    return requests


def _flag(code):
    if (not isinstance(code, str) or len(code) != 2
            or not code.isascii() or not code.isalpha()):
        return ""
    return "".join(chr(0x1F1E6 + ord(c) - ord("A"))
                   for c in code.upper())


def _lookup_ip(ip):
    r = _requests()
    try:
        resp = r.get(f"http://ip-api.com/json/{quote(str(ip), safe=':')}",
                     params={"fields": IPAPI_FIELDS}, timeout=15)
        geo = resp.json()
    except Exception as e:
        return None, None, f"ip-api.com unreachable: {e}"
    if not isinstance(geo, dict):
        return None, None, "Lookup failed"
    if geo.get("status") != "success":
        return None, None, str(geo.get("message")
                               or "Lookup failed")
    proxy = None
    try:
        resp = r.get(f"https://proxycheck.io/v2/{quote(str(ip), safe=':')}",
                     params={"vpn": 1, "asn": 1}, timeout=15)
        data = resp.json()
        if isinstance(data, dict) and data.get("status") == "ok":
            proxy = data.get(str(ip)) or data.get(ip)
            if not isinstance(proxy, dict):
                proxy = None
    except Exception:
        proxy = None
    return geo, proxy, None


def _render_ip(ip, geo, proxy):
    esc = lambda v: (html.escape(str(v)[:120])
                     if v not in (None, "") else "—")
    lines = ["🌐 <b>IP Lookup</b>", "",
             f"IP: <code>{esc(ip)}</code>",
             f"📍 Location: {esc(geo.get('city'))}, "
             f"{esc(geo.get('regionName'))} "
             f"{esc(geo.get('country'))} "
             f"{_flag(geo.get('countryCode'))}".strip(),
             f"🗺 Coordinates: <code>{esc(geo.get('lat'))}, "
             f"{esc(geo.get('lon'))}</code>"
             if geo.get("lat") is not None else None,
             f"🏢 ISP: {esc(geo.get('isp'))}",
             f"🏭 Org: {esc(geo.get('org'))}",
             f"🔌 ASN: <code>{esc(geo.get('as'))}</code>",
             f"🕐 Timezone: {esc(geo.get('timezone'))}",
             f"📮 ZIP: <code>{esc(geo.get('zip'))}</code>"]
    signals = []
    if geo.get("proxy"):
        signals.append("ip-api: proxy ⚠️")
    if geo.get("hosting"):
        signals.append("ip-api: hosting/datacenter ⚠️")
    if geo.get("mobile"):
        signals.append("ip-api: mobile network")
    if proxy:
        if proxy.get("proxy") == "yes":
            signals.append(
                f"proxycheck: PROXY ({proxy.get('type', '?')}) ⚠️")
        else:
            signals.append("proxycheck: not a proxy ✅")
        if str(proxy.get("vpn", "")).lower() == "yes":
            signals.append("proxycheck: VPN ⚠️")
    if signals:
        lines.append("")
        lines.extend(f"🛡 {html.escape(sig)}" for sig in signals)
    elif proxy is None:
        lines.append("🛡 Proxy check unavailable right now")
    else:
        lines.append("🛡 No proxy/VPN signals ✅")
    return "\n".join(l for l in lines if l)


def _ip_card_png(ip, geo, proxy):
    from extensions.common import render_card
    loc = ", ".join(x for x in (geo.get("city"),
                                geo.get("regionName"),
                                geo.get("country")) if x) or "—"
    rows = [("Location", loc),
            ("ISP", str(geo.get("isp") or "—")),
            ("Org", str(geo.get("org") or "—"))]
    if geo.get("as"):
        rows.append(("ASN", str(geo["as"])))
    if geo.get("timezone"):
        rows.append(("Timezone", str(geo["timezone"])))
    risk = "Clean"
    if proxy and proxy.get("proxy") == "yes":
        risk = f"PROXY ({proxy.get('type', '?')})"
    elif proxy and str(proxy.get("vpn", "")).lower() == "yes":
        risk = "VPN"
    elif geo.get("proxy"):
        risk = "Proxy signal"
    elif geo.get("hosting"):
        risk = "Hosting / Datacenter"
    elif proxy is None:
        risk = "Check unavailable"
    rows.append(("Proxy Risk", risk))
    return render_card(str(ip), subtitle="IP Lookup", rows=rows,
                       badge="NETWORK", accent=(34, 197, 94))


def _px_card_png(results):
    from extensions.common import render_card
    alive = sum(1 for r in results if r["ok"])
    rows = []
    for i, res in enumerate(results[:6], 1):
        if res["ok"]:
            value = f"Working · {res['ms']} ms"
            if res.get("country"):
                value += f" · {res['country']}"
        else:
            value = "Dead"
        rows.append((f"Proxy {i}", value))
    if len(results) > 6:
        rows.append(("More", f"+{len(results) - 6} in details below"))
    return render_card(
        "Proxy Check", subtitle="Live proxy test",
        rows=rows, badge="NETWORK", accent=(34, 197, 94),
        big_value=f"{alive}/{len(results)}", big_label="alive")


async def _deliver(msg, text, png, progress=None, extra_chunks=()):
    try:
        sent_photo = False
        if png:
            caption = (text if len(text) <= 1024
                       else text[:1000].rsplit("\n", 1)[0] + "…")
            try:
                await msg.reply_photo(io.BytesIO(png), caption=caption,
                                      parse_mode="HTML")
                sent_photo = True
            except Exception:
                sent_photo = False
        if not sent_photo:
            await msg.reply_text(text, parse_mode="HTML")
        for chunk in extra_chunks:
            await msg.reply_text(chunk, parse_mode="HTML")
    finally:
        if progress is not None:
            await progress.finish()


async def ip_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target = None
    if context.args:
        target = context.args[0]
    elif update.message.reply_to_message:
        rep = update.message.reply_to_message
        text = rep.text or rep.caption or ""
        m = IP_RE.search(text)
        if m:
            target = m.group(0)
    if not target:
        await update.message.reply_text(
            "🌐 <b>IP Lookup</b>\n\n"
            "Usage: <code>/ip 8.8.8.8</code>\n"
            "Accepts IPv4 or IPv6. Or reply to a message "
            "containing an IP address with /ip.",
            parse_mode="HTML")
        return
    try:
        parsed = ipaddress.ip_address(target)
    except ValueError:
        await update.message.reply_text(
            f"❌ {target} is not a valid IP address.")
        return
    if parsed.is_private or parsed.is_loopback or parsed.is_link_local \
            or parsed.is_reserved or parsed.is_multicast:
        await update.message.reply_text(
            "❌ That's a private/reserved IP — public lookups only 🙂")
        return
    p = await Progress.send(
        update.message, "🌐 <b>IP Lookup</b>",
        f"Looking up <code>{html.escape(str(parsed))}</code>…")
    try:
        geo, proxy, err = await asyncio.to_thread(_lookup_ip,
                                                  str(parsed))
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")
        return
    if err:
        await p.fail(f"❌ {html.escape(str(err))}")
        return
    text = _render_ip(str(parsed), geo, proxy)
    p.stage("Rendering card…")
    try:
        png = await asyncio.to_thread(
            _ip_card_png, str(parsed), geo, proxy)
    except Exception:
        png = None
    await _deliver(update.message, text, png, progress=p)


def _parse_proxy(spec):
    spec = spec.strip()
    # Bracketed IPv6: [2001:db8::1]:8080[:user:password]
    if spec.startswith("[") and "]:" in spec:
        host, rest = spec[1:].split("]:", 1)
        parts = [host] + rest.split(":")
    else:
        parts = spec.split(":")
    if len(parts) == 2:
        host, port = parts
        auth = ""
        label = spec
    elif len(parts) >= 4:
        # Password may itself contain ':' — keep the rest whole.
        host, port, user = parts[0], parts[1], parts[2]
        pwd = ":".join(parts[3:])
        # Quote credentials; never show the password (results may land in groups).
        auth = f"{quote(user, safe='')}:{quote(pwd, safe='')}@"
        label = f"{host}:{port}:{user}:••••"
    else:
        raise ValueError(
            "use host:port or host:port:username:password")
    try:
        parsed = ipaddress.ip_address(host)
        is_ip = True
        if not parsed.is_global:
            raise ValueError(
                "private/reserved proxy addresses are not allowed")
    except ValueError as e:
        if "private/reserved" in str(e):
            raise
        is_ip = False
        if not HOST_RE.match(host):
            raise ValueError(f"{host} is not a valid IP or hostname")
    try:
        port_n = int(port)
    except ValueError:
        raise ValueError(f"port {port} is not a number")
    if not 1 <= port_n <= 65535:
        raise ValueError(f"port {port_n} out of range")
    url_host = f"[{host}]" if ":" in host else host
    return f"http://{auth}{url_host}:{port_n}", label, is_ip


def _risk_label(risk):
    try:
        n = int(risk)
    except (TypeError, ValueError):
        return None
    n = max(0, min(100, n))
    if n <= 33:
        return f"Low ({n}/100) 🟢"
    if n <= 66:
        return f"Medium ({n}/100) 🟡"
    return f"High ({n}/100) 🔴"


def _check_gate(args):
    name, url, proxies = args
    r = _requests()
    try:
        resp = r.get(url, proxies=proxies, timeout=5,
                     headers={"User-Agent": "Mozilla/5.0"},
                     stream=True)
        resp.close()
        return name, resp.status_code < 400
    except Exception:
        return name, False


def _mask_spec(spec):
    parts = str(spec).strip().split(":")
    if len(parts) >= 4:
        return ":".join(parts[:3]) + ":••••"
    return str(spec).strip()


def _check_one(spec):
    try:
        url, label, is_ip = _parse_proxy(spec)
    except ValueError as e:
        return {"label": _mask_spec(spec), "ok": False,
                "reason": str(e)}
    if not is_ip:
        host = spec.strip().lstrip("[").split("]")[0].split(":")[0]
        try:
            resolved = socket.gethostbyname(host)
            if not ipaddress.ip_address(resolved).is_global:
                return {"label": label, "ok": False,
                        "reason": "hostname resolves to a "
                                  "private/reserved address"}
        except ValueError:
            return {"label": label, "ok": False,
                    "reason": f"could not resolve hostname {host}"}
        except Exception:
            return {"label": label, "ok": False,
                    "reason": f"could not resolve hostname {host}"}
    r = _requests()
    proxies = {"http": url, "https": url}
    last_err = "connection failed"
    for scheme in ("http://", "https://"):
        start = time.time()
        try:
            resp = r.get(
                f"{scheme}ip-api.com/json/?fields=status,query,"
                "country,city",
                proxies=proxies, timeout=10)
            ms = int((time.time() - start) * 1000)
            data = resp.json()
            if data.get("status") != "success":
                return {"label": label, "ok": False,
                        "reason": "proxy answered but lookup failed"}
            result = {"label": label, "ok": True, "ms": ms,
                      "ip": data.get("query"),
                      "city": data.get("city"),
                      "country": data.get("country")}
            try:
                geo, proxy, _err = _lookup_ip(data.get("query"))
                if geo:
                    result["city"] = geo.get("city") or result["city"]
                    result["country"] = (geo.get("country")
                                         or result["country"])
                    result["org"] = geo.get("org") or geo.get("isp")
                if proxy:
                    result["risk"] = _risk_label(proxy.get("risk"))
            except Exception:
                pass
            with ThreadPoolExecutor(max_workers=6) as pool:
                gates = list(pool.map(
                    _check_gate,
                    [(name, gurl, proxies) for name, gurl in GATES]))
            result["gates"] = gates
            return result
        except Exception as e:
            err = type(e).__name__
            if "ConnectTimeout" in err or "Timeout" in err:
                err = "timed out"
            elif "ProxyError" in err or "ConnectionError" in err:
                err = "connection failed"
            last_err = err
    return {"label": label, "ok": False, "reason": last_err}


def _render_px(results):
    esc = html.escape
    lines = ["🌐 <b>Proxy Check</b>"]
    alive = 0
    for i, res in enumerate(results, 1):
        lines.append("")
        lines.append(f"<b>Proxy {i}</b>")
        lines.append(f"Address: <code>{esc(str(res['label']))}</code>")
        if not res["ok"]:
            lines.append(
                f"Status: Dead ❌ ({esc(str(res['reason']))})")
            continue
        alive += 1
        lines.append("Status: Working ✅")
        lines.append(f"Ping: <code>{res['ms']} ms</code>")
        lines.append(f"Egress IP: <code>{esc(str(res.get('ip') or '—'))}</code>")
        loc = ", ".join(p for p in (res.get("city"),
                                    res.get("country")) if p) or "—"
        lines.append(f"Location: {esc(loc)}")
        lines.append(f"Org: {esc(str(res.get('org') or '—'))}")
        if res.get("risk"):
            lines.append(f"Risk: {esc(str(res['risk']))}")
        gates = res.get("gates") or []
        if gates:
            live = sum(1 for _, ok in gates if ok)
            parts = "  ".join(f"{esc(name)} {'✅' if ok else '❌'}"
                              for name, ok in gates)
            lines.append(f"Gates: {parts}")
            lines.append(f"Live: <code>{live}/{len(gates)}</code>")
    lines.append("")
    lines.append(
        f"Summary: <code>{alive}/{len(results)} alive</code> "
        f"🟢 {alive}  🔴 {len(results) - alive}")
    lines.append("Bot by #MarsAI")
    return "\n".join(lines)


async def px_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    raw = " ".join(context.args) if context.args else ""
    specs = [s for s in re.split(r"[\s,]+", raw) if s]
    if not specs:
        await update.message.reply_text(
            "🌐 <b>Proxy Check</b>\n\n"
            "Usage: <code>/px 1.2.3.4:8080</code>\n"
            "With login: <code>/px 5.6.7.8:3128:user:pass</code>\n"
            "Hostname proxies work too. Up to 10 at once, "
            "separated by spaces. Passwords are never shown "
            "in the result.",
            parse_mode="HTML")
        return
    if len(specs) > 10:
        await update.message.reply_text(
            "Max 10 proxies per check — using the first 10 🙂")
        specs = specs[:10]
    p = await Progress.send(
        update.message, "🌐 <b>Proxy Check</b>",
        f"Checking {len(specs)} "
        f"prox{'y' if len(specs) == 1 else 'ies'}…", unit="proxies")
    p.set(0, len(specs))
    p.stage(f"Checked 0/{len(specs)} proxies")

    def _check_all():
        results = [None] * len(specs)
        checked = 0
        with ThreadPoolExecutor(max_workers=5) as pool:
            futures = {pool.submit(_check_one, spec): i
                       for i, spec in enumerate(specs)}
            for fut in as_completed(futures):
                try:
                    results[futures[fut]] = fut.result()
                except Exception:
                    results[futures[fut]] = {
                        "label": _mask_spec(
                            specs[futures[fut]]),
                        "ok": False, "reason": "check failed"}
                checked += 1
                p.set(checked, len(specs))
                p.stage(f"Checked {checked}/{len(specs)} proxies")
        return results

    try:
        results = await asyncio.to_thread(_check_all)
    except Exception as e:
        await p.fail(f"❌ Error: {html.escape(str(e))}")
        return
    p.stage("Rendering card…")
    text = _render_px(results)
    # 10 proxies with gates can pass Telegram's 4096-char limit.
    chunks = []
    while len(text) > 3900:
        cut = text.rfind("\n\n", 0, 3900)
        if cut <= 0:
            cut = text.rfind("\n", 0, 3900)
        if cut <= 0:
            cut = 3900
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    chunks.append(text)
    try:
        png = await asyncio.to_thread(_px_card_png, results)
    except Exception:
        png = None
    if png and len(chunks) == 1 and len(chunks[0]) <= 1024:
        await _deliver(update.message, chunks[0], png, progress=p)
    elif png:
        alive = sum(1 for r in results if r["ok"])
        summary = (f"🌐 <b>Proxy Check</b>\n\n"
                   f"Summary: <code>{alive}/{len(results)} alive</code>"
                   f"\nFull details below 👇")
        await _deliver(update.message, summary, png, progress=p,
                       extra_chunks=chunks)
    else:
        await p.finish()
        for chunk in chunks:
            await update.message.reply_text(chunk, parse_mode="HTML")


def register(app):
    app.add_handler(CommandHandler("ip", ip_cmd))
    app.add_handler(CommandHandler("px", px_cmd))
