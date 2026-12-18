import base64
import datetime
import html
import importlib
import logging
import os
import re
import time
import zlib
from pathlib import Path
from types import SimpleNamespace
from telegram import (BotCommand, BotCommandScopeChat,
                      InlineKeyboardButton, InlineKeyboardMarkup,
                      MenuButtonDefault, Update, WebAppInfo)
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from extensions.common import real_name


CHANNEL_URL = "https://t.me/nmb_xD"


def _webapp_version():
    return datetime.datetime.now().strftime("%Y%m%d%H")


WEBAPP_VERSION = _webapp_version()


def _cache_bust(url):
    if not url:
        return url
    base, hash_sep, frag = url.partition("#")
    if re.search(r"[?&]v=", base):
        return url
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}v={_webapp_version()}{hash_sep}{frag}"


_WEBAPP_URL_CACHE = {"key": None, "url": ""}


def _webapp_url():
    env_url = (os.environ.get("WEBAPP_URL") or "").strip()
    if env_url.startswith("https://"):
        if _WEBAPP_URL_CACHE["key"] != ("env", env_url, _webapp_version()):
            _WEBAPP_URL_CACHE.update(
                key=("env", env_url, _webapp_version()), url=_cache_bust(env_url))
        return _WEBAPP_URL_CACHE["url"]
    root = Path(__file__).resolve().parent.parent
    for cand in (root / "webapp_url.txt",
                 root / "api" / "webapp_url.txt"):
        try:
            key = (str(cand), cand.stat().st_mtime_ns, _webapp_version())
        except Exception:
            continue
        if _WEBAPP_URL_CACHE["key"] == key:
            return _WEBAPP_URL_CACHE["url"]
        try:
            url = cand.read_text(encoding="utf-8").strip()
        except Exception:
            continue
        if url.startswith("https://"):
            _WEBAPP_URL_CACHE.update(key=key, url=_cache_bust(url))
            return _WEBAPP_URL_CACHE["url"]
    _WEBAPP_URL_CACHE.update(key=None, url="")
    return ""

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

_STARTED = time.time()
_STATS = {"app": None}


def _command_count() -> int:
    app = _STATS.get("app")
    if app is None:
        return 0
    return sum(len(h.commands) for g in app.handlers.values()
               for h in g if hasattr(h, "commands"))

PAGES = [
    ["🎵 Music", "Address", "Ai", "Converter", "Coupon", "Crypto",
     "Decoder", "Domain", "Downloaders", "Education", "File"],
    ["Github", "Image", "Info", "Mail", "Mediainfo",
     "Network", "Ocr", "Pdf", "Qrcode", "Scanner"],
    ["Sticker", "Style", "Time", "Youtube", "Zakat", "Mfs", "Prayer",
     "Management", "Weather", "Reminders", "Sports"],
    ["Fun", "Games", "Space", "Generators", "Rich", "Summary", "Story",
     "Law"],
]


def _is_owner(user_id) -> bool:
    try:
        from extensions.owner import is_owner
        return bool(user_id) and is_owner(user_id)
    except Exception:
        return False


def menu_keyboard(page: int = 0, user_id=None) -> InlineKeyboardMarkup:
    page = max(0, min(int(page or 0), len(PAGES) - 1))
    items = list(PAGES[page])
    if page == len(PAGES) - 1 and _is_owner(user_id):
        items.append("👑 Owner")
    rows = []
    for i in range(0, len(items), 2):
        pair = items[i:i + 2]
        rows.append([
            _btn(name, style="success",
                 callback_data=f"cat:{name.split()[-1].lower()}")
            for name in pair
        ])
    nav = []
    if page > 0:
        nav.append(_btn("« Previous", style="success",
                        callback_data=f"page:{page - 1}"))
    if page < len(PAGES) - 1:
        nav.append(_btn("Next »", style="success",
                        callback_data=f"page:{page + 1}"))
    nav.append(_btn("« Back", style="success", callback_data="ui:back"))
    rows.append(nav)
    return InlineKeyboardMarkup(rows)


def back_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[_btn(
        "« Back", style="success", callback_data="page:0")]])


def category_keyboard(cat: str) -> InlineKeyboardMarkup:
    rows = []
    if cat == "music":
        url = _webapp_url()
        if url:
            rows.append([InlineKeyboardButton(
                "🎵 Open Mars Music Galaxy",
                web_app=WebAppInfo(url=url))])
    if cat == "ai":
        rows.append([
            _btn("🎨 Imagine", style="success",
                 callback_data="ui:imagine"),
            _btn("✖️ X AI", style="success",
                 callback_data="ui:x"),
        ])
        rows.append([
            _btn("🧠 My Memory", style="success",
                 callback_data="ui:memory"),
            _btn("🧹 Forget Me", style="danger",
                 callback_data="ui:forget"),
        ])
    rows.append([_btn("« Back", style="success",
                      callback_data="page:0")])
    return InlineKeyboardMarkup(rows)


CATEGORY_HELP = {
    "music": "🎵 Mars Music Galaxy — MMG\nFull music player inside the Mini App — প্রথম tab-ই Music!\n🎧 Search, Trending, Bangla/Hindi, Daily Mix recommendation\n▶️ Now Playing, lyrics, shuffle/repeat, Bass Increaser\n❤️ Liked, playlists, history — তোমার Telegram account-এ auto-save, data clear করলেও থাকবে\n🎨 3 premium themes — Profile থেকে বদলাও\n📥 Download গান সরাসরি bot chat-এ MP3\n/mmg — Music library backup/restore\n📥 /mmg import <link> — Spotify/YouTube public playlist import, Telegram account-এ saved\n/song <name> — গান MP3 download\nOpen MarsAi App → Music tab থেকে শোনা শুরু করো 🔥\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "address": "🪪 Address\nGenerate realistic sample identities and addresses for testing and development.\n/fake — Generate a realistic fake identity for any country.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "ai": "🤖 Ai — Instant Answers + Memory\nChat with AI — 10,000+ verified answers reply instantly, everything else gets live web search.\n/ai — Chat with MarsAI. Example: /ai latest AI news\n/aipro — Pro AI (💎 Premium).\n/x — ✖️ X AI: new free providers (Cerebras, Z.ai GLM, NVIDIA, Mistral, OpenRouter, Cohere), /ai থেকে আলাদা। Example: /x --cerebras তোমার প্রশ্ন · /x clear history মুছবে। X/Twitter link দিলে download হবে।\n/imagine — AI image generation (Cloudflare FLUX.2 Dev primary, prompt enhancer, Gemini fallback). Just /imagine + prompt — best photo quality automatic, no flags needed. Example: /imagine boy standing on Dhaka street. Optional --anime --art --logo --wide --tall. Bangla prompt-ও চলবে।\n⚡ Instant Answers: stable facts, BD law headings, capitals, English — answered in a blink, no waiting. Today\u2019s news, prices and weather always live-search.\n🧠 Memory: the bot recognises you and remembers your language, style and topics, so it behaves your way.\n/memory — See what MarsAI remembers about you.\n/memory clear or /forget — Erase your memory anytime.\nSay \u201cমনে রাখো …\u201d and it will remember that fact for you.\nReply to any message with /ai to ask about it.\n/aiclear — Forget this chat's AI history. /aistatus — AI setup status.\n/help — Ask the AI assistant anything about the bot's features and commands.\nExample: /help How to download Instagram videos?\nAsk a question about any bot feature. The AI will explain how to use it.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "converter": "🔄 Converter\nConvert audio, video, images, stickers, and animations between formats.\n/con — Convert audio, video, images, stickers, and animations between formats automatically.\nExample: /con (reply to media)\nReply to any media with /con. Optionally add a filename: /con My Song\n/mp3 — Video → MP3. Reply to a video (or audio/voice) and get the audio back as an MP3. Great for lectures, meetings and clips. Optional name: /mp3 My Lecture\n/flac — Audio → FLAC in the best quality. /flac <song title or artist> tries JioSaavn 320 kbps first, else YouTube best audio. /flac <link> downloads audio from a link as FLAC. Reply to a video/audio with /flac to extract it as FLAC. Optional name: /flac My Song\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "coupon": "🏷️ Coupon\nSearch any online store and grab its latest real discount codes and deals.\n/coupon — Find real working discount codes and deals for any online store, from live coupon feeds.\nExample: /coupon nike\nSend a store name, pick a store from the matches, then tap a code to copy it.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "crypto": "💱 Crypto\nCheck Binance P2P USDT exchange rates and real-time crypto price tickers across fiat currencies.\n/mkt — Browse top gainers and losers across Binance Crypto, Spot, and Futures markets.\nExample: /mkt\nPick gainers or losers, then choose a market type to view live 24h price movements.\n/p2p — Browse Binance P2P USDT merchant advertisements for any fiat currency.\nExample: /p2p BDT\nSend /p2p to pick a currency, or /p2p <code> for quick access (e.g. /p2p USD).\n/price — Get real-time cryptocurrency prices from Binance with a visual price card, 24h and 7d changes.\nExample: /price btc\nAccepts any crypto symbol traded on Binance against USDT.\n/crypto — Crypto overview shortcut.\n/swap — Convert between cryptocurrencies using live Binance market prices.\nExample: /swap 10 TON USDT\nSupports direct, inverse, and intermediate (via USDT) pairs automatically.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "decoder": "🔐 Decoder\nEncode and decode text across multiple formats — Base64, Binary, Hex, and more.\n/de — Encode or decode text in Base32, Base64, Base85, ASCII85, Binary, Hex, Octal, Unicode, ROT13, and URL formats.\nExample: /de Hello World\nReply to a text message or provide text after the command.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "domain": "🌐 Domain\nLook up WHOIS information for any domain name.\n/dmn or /domain — Check WHOIS information for one or multiple domain names.\nExample: /dmn google.com\nSend up to 10 domains in one command. Shows registrar, registration and expiration dates.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "downloaders": "📥 Downloaders\nFetch audio and video from the web — send a link or a search term and the bot grabs it for you.\n/dl — Download from any supported site — send any link and the bot auto-detects it.\n/fb — Download videos and images from Facebook posts, reels, watch links, and share links.\n/fbp — Download a Facebook user's profile picture and cover photo from a profile link.\n/flac — Audio → FLAC in the best quality. /flac <song title or artist> tries JioSaavn 320 kbps first, else YouTube best audio. /flac <link> downloads audio from a link as FLAC.\n/ig — Download Instagram posts, reels, carousels, stories, and profile media.\n/li — Download the video or photos from a public LinkedIn post.\n/pn — Download Pinterest videos in the highest available quality.\n/song — Download any song from YouTube as an MP3 audio file.\n/mmg — 🎵 Mars Music Galaxy: store/restore your music library under your Telegram account.\n/tdl — Download videos from Threads posts, including single and multi-video carousels.\n/tik — Download TikTok videos without watermark in the highest available quality.\n/x <link> — Download videos and images from Twitter/X posts. (/x <question> = ✖️ X AI)\n/yt — Download any YouTube video in MP4 (up to 1080p).\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "education": "📚 Education\nLook up English pronunciation, definitions, and audio.\n/pron — Get IPA pronunciation, syllable breakdown, definitions, and audio for any English word.\nExample: /pron hello\nReply to a message containing a word to look it up.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "file": "📁 File\nFile details for any Telegram file.\n/fdl — Show a file\u2019s name, size and type. Reply to a document, video, or audio.\nExample: /fdl (reply to a file)\nTo share it, forward the file in Telegram — public download links need a server, and MarsAi runs server-free.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "github": "📦 Github\nDownload public GitHub repositories as ZIP archives.\n/git — Download any public GitHub repository as a ZIP archive.\nExample: /git https://github.com/user/repo\nOptionally specify a branch: /git https://github.com/user/repo dev\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "image": "🖼️ Image\nGenerate AI images, upscale, remove background, resize, and strip metadata.\n/imagine — AI image from text (Cloudflare FLUX.2 Dev primary, prompt enhancer, Gemini fallback). Just /imagine + prompt, best quality automatic. Example: /imagine boy standing on Dhaka street. Optional --anime --art --logo --wide --tall.\n/img — Upscale, remove background, enhance background (blur, brighten, darken, or black and white), resize, and strip metadata from images. Reply to an image with /img.\nExample: /img (reply to an image)\nSupports photos, PNG, JPEG, JPG, and WEBP. Upscale and Remove BG use the iLoveIMG API.\n/res — Resize images and GIFs to preset or custom dimensions with an inline menu.\nExample: /res (reply to an image)\nSupports photos, PNG, JPG, WEBP, GIF, and Telegram animations. Choose a preset or enter a custom size like 800x600.\n/resize — Compress a photo to a target size in KB, for forms. Reply to a photo with /resize 100 (or 200 / 500). Or send a photo with /resize 100 as its caption.\nExample: /resize 100 (reply to a photo)\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "info": "📂 Info\nTools available under Info.\n/info — Get detailed information about any user, bot, group, or channel.\nExample: /info @username or /info 123456789\nReply to a message with /info, or use /info <username/id/link>. Without arguments shows your own info.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "mail": "📧 Mail\nGenerate temporary email addresses — 6 free providers (Mail.tm, Guerrilla Mail, TempMail.plus, Mail.gw, Maildrop, 1secMail) with automatic fallback rotation.\n/mail — Create a temp mailbox instantly, no provider choice needed. If one provider is down or rate-limited, the next one is tried automatically.\nExample: /mail or /mail username\nPrivate chat only. Limit: 1,000 mailboxes per day per user (provider rotation handles it, only a few-seconds cooldown between creations).\n/mails — View and manage all your mailboxes across every provider.\nExample: /mails or /mails email@example.com\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "management": "🌹 Management\nGroup management like Rose — bans, warns, locks, welcome, antiflood, federations.\n/ban — Ban a user. Reply to their message or give @username / id.\nExample: /ban (reply to a user)\n/kick — Kick a user (they can rejoin).\nExample: /kick (reply to a user)\n/mute — Mute a user so they can't send messages.\nExample: /mute (reply to a user)\n/warn — Warn a user. At the warn limit (default 3) they get banned, kicked or muted.\nExample: /warn (reply to a user)\n/purge — Delete messages from the replied message up to this one.\nExample: /purge (reply to a message)\n/pin — Pin the replied message.\nExample: /pin (reply to a message)\n/rules — Show the group rules. /setrules sets them.\nExample: /setrules Be nice. No spam.\n/save — Save a note. /get or #name shows it.\nExample: /save hello Hello there!\n/filter — When someone says a keyword, reply with your text.\nExample: /filter hi Hello!\n/lock — Lock a content type (url, sticker, photo, video, forward, ...). See /locktypes.\nExample: /lock url\n/setwelcome — Set the welcome message for new members.\nExample: /setwelcome Welcome {first} to {chatname}!\n/setcaptcha — Button captcha for new members (on/off + kick time).\nExample: /setcaptcha on 5m\n/setflood — Antiflood: limit messages per 10s. /setfloodmode sets the action.\nExample: /setflood 5\n/addblacklist — Blacklist a word or phrase.\nExample: /addblacklist free money\n/report — Reply to a message with /report to alert the admins.\n/afk — Mark yourself away. /afk lunch break\n/approve — Approved users bypass locks, flood and blacklist.\n/newfed — Create a federation (shared ban list across your groups).\nExample: /newfed MyFed\n/fban — Ban a user from every group in the federation.\n/msettings — Show this group's management settings.\n/export — Export group settings as a JSON file. /import restores them.\nMore: /unban /tmute /tban /kickme — timed & self actions · /promote /demote — admin roles · /unwarn /warns /rmwarn /setwarnlimit /setwarnmode — warn tuning · /del /unpin /unpinall — message cleanup · /setrules /clearrules — rules · /get /clear /clearall — notes · /stop /filters /stopall — keyword filters · /unlock /locks /locktypes — locks · /setgoodbye /welcome /goodbye /resetwelcome /resetgoodbye — greetings · /setreport — report settings · /unapprove /approved — group approvals · /delfed /joinfed /leavefed /unfban /fedinfo /fedlist — federations · /setlog /unsetlog — log channel.\nAdd the bot as admin (Delete messages + Ban users + Pin messages) for it to moderate.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "mediainfo": "📊 Mediainfo\nExtract detailed metadata and hashes from any media file using MediaInfo.\n/minfo — Extract detailed metadata from any media file using MediaInfo.\nExample: /minfo (reply to a media file)\nReply to a video, audio, photo, sticker, animation, or document with /minfo.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "mfs": "💸 Mfs\nbKash, Nagad and Rocket cash-out fee calculator — no other bot has this.\n/mfs — Compare every cash-out route for an amount, cheapest first.\nExample: /mfs 5000\n/bkash — All bKash cash-out routes (Priyo Agent, ATM, any agent).\nExample: /bkash 10000\n/nagad — All Nagad cash-out routes (app, USSD *167#).\nExample: /nagad 2500\n/rocket — All Rocket cash-out routes (DBBL ATM, branch, agent).\nExample: /rocket 5000\n/cashout — Same as /mfs.\nExample: /cashout 5000\nSend a command with no amount to see the full rate card. Rates checked Dec 2026 — confirm in your app before a big cash-out.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "network": "🌐 Network\nLook up IP addresses with geolocation, fraud scoring, and check proxy status.\n/ip — Look up any IP address with ASN, ISP, location, and fraud scoring.\nExample: /ip 8.8.8.8\nAccepts IPv4 or IPv6. Reply to a message containing an IP address.\n/px — Check if HTTP/HTTPS proxies are alive with geolocation.\nExample: /px 1.2.3.4:8080 5.6.7.8:3128:user:pass\nSupports ip:port and ip:port:username:password. Multiple proxies separated by spaces or newlines.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "ocr": "🔎 Ocr\nExtract text from images and PDFs using OCR.\n/ocr — Extract text from an image using OCR.\nExample: /ocr (attach or reply to an image)\nSend a photo with /ocr as the caption, reply to one, or send an album. Powered by Datalab OCR.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "pdf": "📄 Pdf\nConvert images to PDF, merge multiple PDFs, and compress PDF files.\n/pdf — Convert images to PDF, merge PDFs, and compress PDFs.\nExample: /pdf\nImage to PDF, Merge PDF, and Compress PDF. Works in private chat. Powered by iLovePDF.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "qrcode": "📂 Qrcode\nTools available under Qrcode.\n/qr — Generate QR codes from text, URLs, WiFi, emails, and more with customizable styles, logos, and labels.\nExample: /qr https://example.com\nUse /qr alone for interactive mode with size, style, logo, and label options.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "scanner": "🧾 Scanner\nScan paper documents from photos — auto-crop, straighten, and clean up into a PDF or images.\n/scan — Turn photos of paper documents into clean, cropped, straightened scans with CamScanner filters, delivered as a PDF or as images.\nExample: /scan\nPrivate chat only. Pick a filter (Magic Pro, B&W, No Shadow, No Handwriting...) and PDF or Images, then send one or more photos and tap Scan. Send /scan as a photo caption or reply to a photo to start with that page.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "sticker": "🎭 Sticker\nGenerate quote stickers and kang stickers into your own custom packs.\n/kang — Steal any sticker, image, or GIF into your own custom sticker pack. Create and manage packs via /settings.\nExample: /kang or /kang 😂\nReply to a sticker, photo, or GIF with /kang. Add an emoji to set the sticker emoji. Set a default pack in Settings to skip pack selection.\n/q — Create Telegram quote stickers from text or replied messages with avatars and formatting.\nExample: /q Hello World\nReply to a message with /q to quote it, or use /q <text> for custom text.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "style": "✨ Style\nTransform text into fancy Unicode font styles.\n/style or /fancy — Transform any text into 44 fancy Unicode font styles.\nExample: /style Hello World\nPick a style from the inline keyboard. Supports pagination and copy-to-clipboard.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "time": "🕐 Time\nCheck current time, date, and holidays for any country with an interactive calendar.\n/time — Get the current time, date, and interactive calendar for any country by its ISO code.\nExample: /time us\nAccepts ISO 3166-1 alpha-2 country codes. Reply to a message containing a code with /time.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "youtube": "▶️ Youtube\nDownload YouTube videos, music, and thumbnails.\n/ytag — Extract and display all tags from any YouTube video.\nExample: /ytag https://youtu.be/dQw4w9WgXcQ\nSupports watch, youtu.be, embed, shorts, and live URLs. Reply to a message containing a URL.\n/yth — Download the highest quality thumbnail from any YouTube video as a PNG.\nExample: /yth https://youtu.be/dQw4w9WgXcQ\nSupports watch, youtu.be, embed, shorts, and live URLs. Reply to a message containing a URL.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "zakat": "🕌 Zakat\nCalculate your Zakat in Taka — 2.5% of zakatable wealth above the Nisab (85g gold or 595g silver).\n/zakat — Guided calculator: cash, gold (vori), silver (vori), business assets, debts.\nExample: /zakat 50000 2 0\nQuick form: /zakat <cash_BDT> <gold_vori> <silver_vori> [assets_BDT] [debts_BDT]. Gold/silver rates are live when reachable, otherwise approximate — the result always shows the rate used.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "prayer": "🕌 Prayer\nDaily prayer times for any city, with a beautiful card and the next prayer countdown.\n/prayer — Prayer times for Dhaka, Bangladesh.\nExample: /prayer chittagong\n/prayer <city> <country> for anywhere else. Example: /prayer london uk\nShows Fajr, Sunrise, Dhuhr, Asr, Maghrib, Isha, Imsak, the Hijri date, and which prayer is next.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "weather": "🌤️ Weather\nCurrent weather and forecast for any city in the world, with a beautiful photo card.\n/weather — Weather for Dhaka, Bangladesh.\nExample: /weather chittagong\n/weather <city> <country> for anywhere else. Example: /weather london uk\nShows temperature, feels like, humidity, wind, gusts, pressure, UV, sunrise/sunset, and a 7 or 15-day forecast — tap the buttons to switch.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "reminders": "⏰ Reminders\nVoice notes and text become tasks and reminders.\nSend a voice note like \"Friday 8pm submit assignment\" — I'll transcribe it, find the task and time, and ask you to confirm.\n/remind — Set a reminder from text. Example: /remind tomorrow 9pm study CPC\n/task — Save a plain task. Example: /task buy books\n/tasks — List your open tasks.\n/reminders — List your upcoming reminders.\nAt the due time I'll remind you here, with Done / Snooze buttons. (It only fires if the bot is running at that time.)\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "sports": "🏟️ Live Sports — Football, Cricket & WWE\n/sports — Live + upcoming, clearly separated by sport.\n/live — Same live sports menu.\n⚽ Football: Premier League, La Liga, Serie A, Bundesliga, Ligue 1, Champions League, Europa League, World Cup, Euro.\n🏏 Cricket: internationals & major leagues only — live scores, upcoming, recent.\n🤼 WWE: upcoming shows (RAW, SmackDown, NXT, premium events) with match cards + latest shows.\nTap 🔄 Refresh for the latest score, 📅 Recent for finished matches. Times in Dhaka time.\n🔔 /matchalerts on — Big Match Alerts: bot messages you before big matches with Bangladesh time; follow live score for goals/red cards/HT/FT.\n/mysubs — Your sports alert subscriptions.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "fun": "😂 Fun & Random\nJokes, facts and little games — no API key needed.\n/fun — Open the fun menu: joke, fact, dice, coin flip, 8-ball, random choice.\n/fun 8ball <question> — Ask the magic 8-ball. Example: /fun 8ball will I pass?\n/fun choose <a> <b> <c> — Pick one at random. Example: /fun choose tea coffee juice\n/8ball <question> — Same as /fun 8ball.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "games": "🎮 Games\nPlay 18 games right inside the MarsAi Mini App.\n/games — Play only: Snake, Ludo-Chase (vs 3 AI), 2048, Road Rush, Brick Breaker, Flappy Mars, Memory Match, Unicorn Dash, Street Brawl, Geo Dash, Hill Climb Mars, Hungry Shark, Guitar Mars, Falling Mars, Monkey Boxing, Doodle Army Mars, BlockCraft 2D, Road Trip Mars.\n/deals — Game deals & free games: Top Deals, Free Games, Epic Free Games, Steam Free.\n🔥 Top Deals — best discounts right now across Steam, Epic, GOG, Humble and more.\n🆓 Free Games — every free game across Epic, Steam and free-to-play.\n🎮 Epic Free Games — this week's free Epic games with time left + direct link, and what's coming next.\n💰 Steam Free — Steam games free to keep for a limited time.\n/deal <game> — Search deals for a game. Example: /deal elden ring\n🔔 /dealswatch on — Free Game Alerts: the bot messages you itself when a popular game goes FREE on Epic or any store, and reminds you before it ends until you claim it.\nPrices are in USD. Tap 🔄 Refresh for the latest deals.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "space": "🚀 Science & Space\nLive space data — no API key needed.\n/space — Open the space menu: ISS position, people in space, astronomy picture, space facts.\n🛰️ ISS Now shows the station's live latitude/longitude + a map link.\n👨‍🚀 People in Space shows who's up there right now.\n🌌 Astronomy Picture is NASA's picture of the day.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "generators": "🔧 Generators\nRandom generators — all local, no API, instant.\n/gen — Open the generator menu: password, username, UUID, color, random number.\n/gen password <length> — Strong random password (8-64 chars, default 16). Tap to copy.\n/gen number <min> <max> — Random number in a range (default 1-100).\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "rich": "✨ Rich Message Editor\nCompose a richly formatted message and send it — all local, no API.\n/rich — Open the editor. /rich <text> opens it with that text already in.\nSend plain text and each message becomes a new line. Tap Bold, Italic, Underline, Strike, Code, Spoiler or ❝ Quote to style the last line (tap again to remove). 🔗 Link turns the last line into a link — send the URL when asked.\n📤 Send posts the finished message to this chat. 🗑 Clear starts over. ❌ Close exits the editor.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "summary": "🔥 Summary\nMissed the group chat? /summary sums it up — what was discussed, what was decided, and the key messages to read, with links.\n/summary or /catchup — Summarise the recent group messages (works in groups). Needs at least 5 messages to summarise.\nThe bot quietly saves the last 200 group messages as they arrive, then 1 Groq call makes the summary. If nothing new happened since the last one, it serves the cached summary — 0 Groq calls.\nNote: it can only summarise messages sent after this feature was added — Telegram bots can't read old chat history.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "story": "📖 Story — Bengali Stories & Novels\nTop classic গল্প / উপন্যাস from the Internet Archive, free as PDF.\n/story — Open the library: search, most read, browse by author, random pick.\n/story <title or author> — Search directly. Example: /story Gora · /story গোরা · /story Tagore\nTap a book and the bot downloads its PDF and sends it to you. Books over 50 MB get a direct download link instead — Telegram bots can't send bigger files.\nOnly books the Archive offers as a free PDF can be sent (public-domain classics). Modern copyrighted bestsellers are not free anywhere legal, so they can't be sent as PDFs.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "law": "⚖️ Law — Every Law of Bangladesh\nAll 1,637 Acts from the official Laws of Bangladesh database, section by section, full text with amendments.\n/law — Complete guide: how to use it, every alias, examples.\n/law pc 302 — Penal Code section 302.\n/law cpc 151 — CPC section 151. /law crpc 561a — CrPC section 561A.\n/law evidence 102 — Evidence Act section 102. /law const 102 — Constitution Article 102.\n/law pc murder — Search section headings inside an Act.\n/law search labour — Search all Acts by name. /law list — Browse every Act.\nTap the 🇧🇩 বাংলা button under any section to read it in Bangla. Newer Acts show in Bangla exactly as enacted. Repealed Acts are marked.\n📢 Join the channel for updates: https://t.me/nmb_xD",
    "owner": "👑 Owner Panel\nOnly for Mars — broadcast, users, groups and premium approval. Private chat only.\n/forward <message> — Broadcast to every bot user + every group the bot is in.\nExample: /forward 🇧🇩 মহান বিজয় দিবস\nReply to any message (photo, video, file) with /forward to broadcast that exact message. You get a Sent / Failed report.\n/users — All users who ever opened the bot, 10 per page with Next / Back.\n/groups — All groups the bot is in, 10 per page with Next / Back.\n/approve <user id> — Give Premium (unlocks /aipro). Or reply to their message with /approve.\n/unapprove <user id> — Remove Premium.\n/approved — List Premium approved users.\n/syncusers — Sync status + harvest known users/groups (Telegram restricts bot dialog lists).\n/adduser @username — Manually add an old user (bulk: /adduser @one @two @three).\n/training — 🎓 Training Grounds: the bot learns verified answers for future instant replies.\n/training approve|reject|disable|restore <id> — Review learned Q&A.\n/training export — Export the learned bank.\n/audit — Owner action log. /mtstatus — MTProto status. /ping — Bot health check.\n💎 Premium users get /aipro; free /ai stays open for everyone.\n📢 Join the channel for updates: https://t.me/nmb_xD",
}


def _plain(text: str) -> str:
    text = re.sub(r"</?blockquote[^>]*>", "", text)
    text = re.sub(r"</?(b|i|code|pre|a)(\s[^>]*)?>", "", text)
    return html.unescape(text)


def _category_html(text: str) -> str:
    lines = html.escape(text).split("\n")
    if lines:
        lines[0] = f"<b>{lines[0]}</b>"
    out = "\n".join(lines)
    return out.replace(
        f"📢 Join the channel for updates: {CHANNEL_URL}",
        f'📢 <a href="{CHANNEL_URL}">Join Channel</a> for updates')


async def _send_html(message, text, reply_markup=None):
    try:
        await message.reply_text(text, reply_markup=reply_markup,
                                 parse_mode="HTML")
    except BadRequest:
        await message.reply_text(_plain(text), reply_markup=reply_markup)


def _edit_gone(e) -> bool:
    msg = str(e).lower()
    return ("message is not modified" in msg
            or "message to edit not found" in msg
            or "message can't be edited" in msg
            or "message_id_invalid" in msg)


async def _edit_html(query, text, reply_markup=None):
    try:
        await query.edit_message_text(text, reply_markup=reply_markup,
                                      parse_mode="HTML")
    except BadRequest as e:
        if _edit_gone(e):
            return
        try:
            await query.edit_message_text(_plain(text),
                                          reply_markup=reply_markup)
        except BadRequest as e2:
            if not _edit_gone(e2):
                raise


_BANNER_ID = {"id": None}


def _banner_path():
    assets = Path(__file__).resolve().parent.parent / "assets"
    banner, encoded = assets / "start_banner.jpg", assets / "start_banner.jpg.b64"
    try:
        if encoded.exists():
            raw = base64.b64decode(encoded.read_text(encoding="ascii"))
            if not banner.exists() or banner.read_bytes() != raw:
                tmp = banner.with_suffix(".tmp")
                tmp.write_bytes(raw)
                tmp.replace(banner)
                _BANNER_ID["id"] = None
    except Exception:
        pass
    return banner


async def _send_welcome(bot, chat_id, name, private=True):
    text = _welcome_text(name, private=private,
                         user_id=chat_id if private else None)
    kb = _welcome_keyboard(private=private)
    banner = _banner_path()
    if _BANNER_ID["id"] or banner.exists():
        try:
            photo = _BANNER_ID["id"] or banner.open("rb")
            msg = await bot.send_photo(
                chat_id, photo, caption=text, reply_markup=kb,
                parse_mode="HTML")
            if msg.photo:
                _BANNER_ID["id"] = msg.photo[-1].file_id
            return
        except Exception:
            _BANNER_ID["id"] = None
    try:
        await bot.send_message(chat_id, text, reply_markup=kb,
                               parse_mode="HTML")
    except BadRequest:
        await bot.send_message(chat_id, _plain(text), reply_markup=kb)


async def _show_text_screen(query, text, reply_markup=None):
    msg = query.message
    if msg is not None and getattr(msg, "photo", None) \
            and len(text) <= 1024:
        try:
            await query.edit_message_caption(
                caption=text, reply_markup=reply_markup,
                parse_mode="HTML")
            return
        except BadRequest as e:
            if _edit_gone(e):
                return
            try:
                await query.edit_message_caption(
                    caption=_plain(text), reply_markup=reply_markup)
                return
            except BadRequest as e2:
                if _edit_gone(e2):
                    return
    if msg is not None and getattr(msg, "photo", None):
        try:
            await query.bot.send_message(
                msg.chat_id, text, reply_markup=reply_markup,
                parse_mode="HTML")
        except BadRequest:
            await query.bot.send_message(
                msg.chat_id, _plain(text), reply_markup=reply_markup)
        try:
            await msg.delete()
        except Exception:
            pass
        return
    await _edit_html(query, text, reply_markup=reply_markup)


def _welcome_text(user_name: str, private: bool = True,
                  user_id=None) -> str:
    name = html.escape(user_name or "there")
    tail = ("Just type your question, or tap below 👇" if private
            else "Tap below to explore 👇")
    badge = ""
    if private and user_id:
        try:
            from extensions.owner import badge as _badge
            b = _badge(user_id)
            badge = f"\n{b}" if b else ""
        except Exception:
            pass
    return (
        "🔥 Mars Ai Assistant" + badge + "\n"
        f"Hey {name}! \n\n"
        "✱ AI chat\n"
        "✱ 🎵 Mars Music Galaxy — full music player\n"
        "✱ Downloaders\n"
        "✱ BD law\n"
        "✱ A total 65 tools &amp; games — সব এক bot-এ।\n"
        + tail + "\n\n"
        "Development Team:\n"
        "Creator: 𝗠𝗮𝗿𝘀 ♥️\n"
        "Assistant: 𝗦𝘁𝗮𝗿𝗢𝘀 🌠"
    )


def _abilities_text(user_id=None) -> str:
    groups = [
        ("🤖 <b>AI &amp; Chat</b>", [
            "/ai — Chat with AI + web search",
            "/aipro — Ask the Pro AI model",
            "/x — ✖️ X AI (new free providers, /ai থেকে আলাদা)",
            "/imagine — 🎨 AI image generation (photo/anime/art)",
            "/help — AI-powered help assistant",
            "/summary — Summarise recent group chat",
            "/aiclear — Forget this chat's AI history",
            "/aistatus — Check AI setup status",
            "/app — Open MarsAi Mini App · /menu — main menu",
            "⚡ Instant Answers — 10,000+ verified replies, no waiting",
            "/memory — What MarsAI remembers about you",
            "/memory clear · /forget — Erase your memory",
        ]),
        ("🎵 <b>Mars Music Galaxy</b>", [
            "🎧 Full music player — Mini App-এর প্রথম tab",
            "Search · Trending · Bangla/Hindi · Daily Mix",
            "Lyrics · Bass · playlists · liked — TG account-এ save",
            "/mmg — Library backup/restore · /song — MP3 download",
        ]),
        ("⚖️ <b>Law &amp; Study</b>", [
            "/law — Any section of any BD law, e.g. /law pc 302",
            "/pron — English pronunciation",
            "/story — Bengali গল্প / উপন্যাস PDFs",
        ]),
        ("⬇️ <b>Downloaders &amp; Media</b>", [
            "/dl — Download any media from a link",
            "/yt — YouTube video · /song — music",
            "/audio — Audio from a video · /mp3 — to MP3",
            "/flac — Song in FLAC quality",
            "/thumb — Video thumbnail · /yth — YT thumbnail",
            "/ytag — YouTube tags",
            "/fb — Facebook · /fbp — FB profile photo",
            "/ig — Instagram · /tik — TikTok · /x <link> — X download",
            "/pn — Pinterest · /li — LinkedIn · /tdl — Threads",
            "/con — Universal file converter",
            "/fdl — File details (reply to a file)",
            "/minfo — Media information &amp; hashes",
        ]),
        ("🖼️ <b>Image, PDF &amp; Stickers</b>", [
            "/img — Upscale, remove BG &amp; more",
            "/res — Resize image/GIF · /resize — to target KB",
            "/pdf — Image to PDF, merge, compress",
            "/ocr — Extract text from images",
            "/scan — Scan documents to PDF",
            "/qr — QR code generator",
            "/kang — Kang stickers to your pack",
            "/q — Quote sticker generator",
        ]),
        ("🛠️ <b>Everyday Tools</b>", [
            "/fake — Generate a fake identity",
            "/coupon — Find store coupons",
            "/mail — Temporary email · /mails — manage",
            "/id — Telegram ID · /info — user lookup",
            "/style — Fancy text styles · /rich — rich editor",
            "/tr — Translate · /de — encode &amp; decode",
            "/b64e /b64d — Base64 encode/decode",
            "/short — Shorten a URL",
            "/gen — Password, username, UUID generators",
            "/convert — Currency &amp; unit converter",
            "/dmn — Domain WHOIS · /github — GitHub lookup",
            "/git — Download GitHub repo",
            "/ip — IP lookup · /px — proxy checker",
            "/settings — Manage your preferences",
        ]),
        ("💰 <b>Money &amp; Crypto</b>", [
            "/price — Crypto price · /mkt — market overview",
            "/p2p — Binance P2P USDT · /swap — convert crypto",
            "/mfs — bKash/Nagad/Rocket cash-out fees",
            "/bkash /nagad /rocket — fee calculators",
            "/cashout — Compare all cash-out routes",
            "/zakat — Zakat calculator in Taka",
        ]),
        ("🌤️ <b>Life, Sports &amp; Fun</b>", [
            "/weather — Weather &amp; 15-day forecast",
            "/prayer — Prayer times for any city",
            "/time — World time &amp; calendar",
            "/sports — Football, Cricket & WWE live · /live — same",
            "/matchalerts on — Big Match Alerts · /mysubs — subscriptions",
            "/games — Play 18 games · /deals — deals &amp; free games",
            "/dealswatch on — Free game alerts (bot messages you)",
            "/space — ISS, people in space, space facts",
            "/fun — Jokes, facts, dice, 8-ball &amp; more",
        ]),
        ("⏰ <b>Reminders &amp; Tasks</b>", [
            "/remind — Set a reminder (or send a voice note!)",
            "/task — Save a task · /tasks — list tasks",
            "/reminders — List upcoming reminders",
        ]),
        ("👥 <b>Group Management</b>", [
            "/ban /kick /mute /unmute — moderation",
            "/warn /warns — warning system",
            "/purge — Bulk delete · /pin — pin message",
            "/rules — Group rules · /save /notes — notes",
            "/filter — Keyword auto-replies",
            "/lock — Lock content types",
            "/setwelcome — Welcome message",
            "/setcaptcha — New-member captcha",
            "/setflood — Antiflood limit",
            "/addblacklist — Blacklist words",
            "/report — Report to admins · /afk — away status",
            "/approve — Approved users bypass locks",
            "/newfed /fban — Federations (shared bans)",
            "/msettings — Group settings · /admins — admins",
            "/export — Export group settings",
        ]),
    ]
    if _is_owner(user_id):
        groups.append(("👑 <b>Owner Panel</b> — only you", [
            "/forward &lt;message&gt; — Broadcast to all users + groups",
            "/users — All bot users, 10 per page",
            "/groups — All bot groups, 10 per page",
            "/approve &lt;id&gt; — Give Premium · /unapprove — remove",
            "/approved — Premium list · /syncusers — sync status · /adduser — add user",
            "/training — 🎓 Training Grounds: learned Q&A review",
            "/audit — action log · /mtstatus — MTProto · /ping — health",
        ]))
    parts = [
        "✨ <b>What can I do?</b>\n",
        "65 tools, 100+ commands — tap any section's arrow to "
        "expand it. 👇\n",
    ]
    for title, cmds in groups:
        parts.append("<blockquote expandable>" + title + "\n"
                     + "\n".join(cmds) + "</blockquote>")
    parts.append(
        "\nOr just type <code>/</code> and pick from the list — "
        "and in private chat, plain messages and links work "
        "automatically. 🔥")
    return "\n".join(parts)


def _welcome_keyboard(private: bool = True):
    rows = []
    webapp = _webapp_url()
    if webapp and private:
        rows.append([InlineKeyboardButton(
            "🚀 Open WebApp (Ai+Music)",
            web_app=WebAppInfo(url=webapp))])
    rows.append([
        _btn("✨ What can you do?", style="success",
             callback_data="ui:abilities"),
        _btn("⚙️ Main Menu", style="success",
             callback_data="ui:menu"),
    ])
    rows.append([
        _btn("🧠 My Memory", style="success",
             callback_data="ui:memory"),
        _btn("ℹ️ About", style="success", callback_data="ui:about"),
    ])
    rows.append([
        _btn("📜 Policy", style="danger", callback_data="ui:policy"),
        _btn("📢 Join Channel", style="success", url=CHANNEL_URL),
    ])
    return InlineKeyboardMarkup(rows)


def _about_text() -> str:
    return (
        "ℹ️ <b>About Mars Ai Assistant 🔥</b>\n\n"
        "Mars Ai Assistant 🔥 is your all-in-one Telegram utilities "
        "bot — <b>Tons of powerful tools</b> in one place: AI chat, "
        "🎵 Mars Music Galaxy full music player, "
        "downloaders, live sports, games, weather, prayer, group "
        "management, and much more.\n\n"
        "<blockquote expandable>Tech Stack\n"
        "Language: <b>Python</b> 🐍\n"
        "Framework: <b>python-telegram-bot</b> 📚\n"
        "Database: <b>Persistent</b> — per-user memory + learned Q&A\n"
        "⚡ <b>Instant Answers</b> — 10,000+ verified replies\n"
        "🧠 <b>Memory</b> — the bot recognises you (/memory)\n"
        "🎵 <b>MMG</b> — music library saved to your Telegram account"
        "</blockquote>\n\n"
        "<blockquote expandable>Development Team\n"
        "Creator: <b>𝗠𝗮𝗿𝘀</b> (@zevax) ♥️\n"
        "Assistant: <b>𝗦𝘁𝗮𝗿𝗢𝘀</b> 🌠"
        "</blockquote>\n\n"
        "Join the channel for updates."
    )


def _uptime() -> str:
    secs = int(time.time() - _STARTED)
    days, secs = divmod(secs, 86400)
    hours, secs = divmod(secs, 3600)
    mins, secs = divmod(secs, 60)
    if days:
        return f"{days}d {hours}h"
    if hours:
        return f"{hours}h {mins}m"
    if mins:
        return f"{mins}m"
    return f"{secs}s"


def _stats_text() -> str:
    total_cats = sum(len(p) for p in PAGES)
    return (
        "📊 <b>Stats</b>\n\n"
        f"Categories: <b>{total_cats}</b>\n"
        f"Commands: <b>{_command_count()}</b>\n"
        f"Uptime: <b>{_uptime()}</b>"
    )


def _policy_text() -> str:
    return (
        "📝 <b>Policy &amp; Terms</b>\n\n"
        "⬇️ Downloaders are for your own and public content, for "
        "personal use only. Don't re-upload other people's content.\n"
        "🧠 AI memory is private to you — see it with /memory, "
        "erase it anytime with /forget.\n"
        "🔒 Confidential info is strictly private: owner personal "
        "info (beyond name/username), keys/tokens, system prompts, "
        "internal files and other users' data are never shared.\n"
        "🤖 AI answers come from #MarsAI — they "
        "can be wrong, so double-check important facts.\n"
        "🤝 Be kind: don't spam commands. Heavy use may be "
        "rate-limited."
    )


# Deep links auto-run whitelisted commands only; rate-limited per user.
_DEEP_RATE = {}
_DEEP_MAX_PER_MIN = 12
_DEEP_COMMANDS = {
    "/law", "/yt", "/dl", "/song", "/audio", "/fb", "/ig",
    "/tik", "/x", "/tdl", "/li", "/pn", "/thumb", "/git",
    "/mail", "/mails", "/ai", "/aipro", "/tr", "/remind", "/remindat",
    "/coupon", "/info", "/summary", "/file", "/pdf", "/storydl",
    "/reminders", "/richsend", "/fake", "/memory", "/forget",
    "/imagine", "/mmg",
}
_MAIL_USER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._%+-]{0,63}$")
_MAIL_ADDR_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
_TR_PAIR_RE = re.compile(r"^[a-z]{2,3}\|[a-z]{2,3}$")
_INFO_RE = re.compile(r"^(@[A-Za-z0-9_]{3,64}|-?\d{3,20}|"
                      r"https?://[^\s]{1,300})$")
_URL_RE = re.compile(r"^https?://[^\s]{3,1000}$", re.I)
_GIT_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(@[\w./-]+)?$")
_LAW_TOKEN_RE = re.compile(r"^[A-Za-z0-9\u09e6-\u09ef_-]{1,40}$")


def _b64url_decode(text):
    raw = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(raw.encode("ascii"))


_DICT_WORDS = ['the', 'of', 'and', 'a', 'an', 'to', 'in', 'is', 'are', 'was', 'were', 'be', 'been', 'for', 'on', 'with', 'as', 'by', 'at', 'from', 'or', 'not', 'but', 'what', 'why', 'how', 'when', 'where', 'who', 'which', 'can', 'could', 'should', 'would', 'will', 'do', 'does', 'did', 'done', 'have', 'has', 'had', 'i', 'you', 'he', 'she', 'it', 'we', 'they', 'me', 'him', 'her', 'us', 'them', 'my', 'your', 'his', 'its', 'our', 'their', 'this', 'that', 'these', 'those', 'there', 'here', 'all', 'any', 'some', 'no', 'yes', 'if', 'then', 'than', 'so', 'such', 'into', 'about', 'over', 'after', 'before', 'between', 'through', 'during', 'each', 'other', 'more', 'most', 'many', 'much', 'own', 'same', 'too', 'very', 'just', 'bangladesh', 'dhaka', 'bangla', 'english', 'law', 'section', 'act', 'court', 'penal', 'code', 'constitution', 'article', 'case', 'exam', 'study', 'question', 'answer', 'explain', 'example', 'give', 'write', 'make', 'tell', 'list', 'difference', 'meaning', 'history', 'government', 'people', 'country', 'city', 'today', 'tomorrow', 'yesterday', 'price', 'gold', 'taka', 'money', 'bank', 'bkash', 'nagad', 'download', 'video', 'song', 'music', 'link', 'file', 'photo', 'image', 'pdf', 'mail', 'email', 'reminder', 'call', 'submit', 'assignment', 'class', 'university', 'student', 'job', 'business', 'health', 'food', 'water', 'weather', 'rain', 'prayer', 'time', 'day', 'night', 'morning', 'evening', 'friday', 'saturday', 'sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'january', 'february', 'march', 'april', 'may', 'june', 'july', 'august', 'september', 'october', 'november', 'december', '/ai', '/aipro', '/remind', '/tr', '/coupon', '/info', '/law', '/mail', '/mails', '/yt', '/song', 'please', 'thanks', 'hello', 'hi', 'good', 'bad', 'new', 'first', 'last', 'long', 'short', 'big', 'small', 'high', 'low', 'free', 'best', 'top', 'latest', 'news', 'world', 'war', 'life', 'home', 'work', 'school', 'book', 'read', 'learn', 'speak', 'language', 'word', 'sentence', 'grammar', 'translate', 'summary', 'points', 'note', 'notes', 'chapter', 'topic', 'important', 'আমি', 'তুমি', 'আপনি', 'সে', 'তারা', 'আমরা', 'আমার', 'তোমার', 'তার', 'আমাদের', 'এই', 'সেই', 'কি', 'কেন', 'কিভাবে', 'কখন', 'কোথায়', 'capital', 'trade', 'economy', 'politics', 'science', 'technology', 'computer', 'internet', 'phone', 'game', 'games', 'play', 'player', 'team', 'match', 'football', 'cricket', 'teacher', 'doctor', 'hospital', 'market', 'shop', 'buy', 'sell', 'online', 'website', 'app', 'bot', 'telegram', 'youtube', 'facebook', 'already', 'এবং', 'বা', 'কিন্তু', 'যদি', 'তাহলে', 'জন্য', 'থেকে', 'সাথে', 'মধ্যে', 'উপর', 'আগে', 'পরে', 'এখন', 'আজ', 'কাল', 'আগামী', 'বাংলাদেশ', 'ঢাকা', 'বাংলা', 'ইংরেজি', 'আইন', 'ধারা', 'আদালত', 'পরীক্ষা', 'পড়া', 'প্রশ্ন', 'উত্তর', 'ব্যাখ্যা', 'উদাহরণ', 'দাও', 'বলো', 'লেখো', 'জানতে', 'চাই', 'হয়', 'হবে', 'আছে', 'নেই', 'ছিল', 'করে', 'করা', 'করতে', 'পারি', 'পারে', 'মানুষ', 'দেশ', 'শহর', 'টাকা', 'দাম', 'সোনা', 'খাবার', 'পানি', 'আবহাওয়া', 'নামাজ', 'সময়', 'দিন', 'রাত', 'সকাল', 'বিকাল', 'ভালো', 'খারাপ', 'নতুন', 'পুরনো', 'বড়', 'ছোট', 'বেশি', 'কম', 'সব', 'অনেক', 'কিছু', 'একজন', 'দুই', 'তিন', 'চার', 'পাঁচ', 'দশ', 'শত', 'হাজার', 'লাখ', 'কোটি', 'বছর', 'মাস', 'সপ্তাহ', 'ঘণ্টা', 'মিনিট', 'civil', 'criminal', 'between', 'under', 'against', 'rights', 'right', 'power', 'powers', 'public', 'private', 'national', 'local', 'general', 'special', 'legal', 'illegal', 'punishment', 'offence', 'offense', 'trial', 'judge', 'justice', 'police', 'prison', 'contract', 'property', 'family', 'marriage', 'divorce', 'land', 'tax', 'election', 'parliament', 'president', 'minister', 'article', 'chapter', 'part', 'schedule', 'amendment', 'fundamental', 'freedom', 'equality', 'citizen', 'state', 'religion', 'education', 'health', 'environment', 'human', 'child', 'women', 'worker', 'labour', 'company', 'bank', 'loan', 'interest', 'agreement', 'notice', 'application', 'order', 'decision', 'appeal', 'writ', 'petition', 'bail', 'arrest', 'evidence', 'witness', 'document', 'registration', 'licence', 'license', 'permit', 'fee', 'cost', 'amount', 'total', 'average', 'percent', 'সংবিধান', 'সংবিধানের', 'ধারার', 'করো', 'করুন', 'বলুন', 'লিখুন', 'অধিকার', 'ক্ষমতা', 'আদালতে', 'মামলা', 'বিচার', 'শাস্তি', 'অপরাধ', 'চুক্তি', 'সম্পত্তি', 'পরিবার', 'বিবাহ', 'জমি', 'কর', 'নির্বাচন', 'সংসদ', 'রাষ্ট্রপতি', 'মন্ত্রী', 'অধ্যায়', 'সংশোধনী', 'মৌলিক', 'স্বাধীনতা', 'নাগরিক', 'রাষ্ট্র', 'ধর্ম', 'শিক্ষা', 'স্বাস্থ্য', 'পরিবেশ', 'মানব', 'শিশু', 'নারী', 'শ্রমিক', 'কোম্পানি', 'ঋণ', 'সুদ', 'নোটিশ', 'আবেদন', 'আদেশ', 'সিদ্ধান্ত', 'আপিল', 'রিট', 'জামিন', 'গ্রেফতার', 'সাক্ষী', 'দলিল', 'নিবন্ধন', 'লাইসেন্স', 'ফি', 'পরিমাণ', 'মোট', 'শতাংশ', 'বাংলাদেশের', 'আইনের', 'ধারায়', 'সম্পর্কে', 'বিষয়ে', 'মতো', 'করে', 'হলে', 'থাকলে', 'যায়', 'পারেন', 'করতে', 'হয়েছে', 'ছিলেন', 'তাদের', 'তিনি', 'যিনি', 'যা', 'যে', 'এবং', 'অথবা', 'কিন্তু', 'কারণ', 'তাই', 'যদি', 'তবে', 'আর', 'ও', 'না', 'নয়', 'হ্যাঁ', 'ঠিক', 'ভালো', 'খারাপ', 'বড়', 'ছোট', 'নতুন', 'পুরনো', 'প্রথম', 'শেষ', 'সবাই', 'কেউ', 'কিছু', 'অনেক', 'কম', 'বেশি', 'আজকে', 'আগামীকাল', 'গতকাল', 'এখনই', 'পরে', 'আগে', 'মধ্যে', 'উপরে', 'নিচে', 'ভিতরে', 'বাইরে', 'কাছে', 'দূরে', 'সঙ্গে', 'ছাড়া', 'দ্বারা', 'জন্যে', 'হিসেবে', 'অনুযায়ী', 'বিরুদ্ধে', 'পক্ষে']


def _dict_decode(data):
    out = []
    i = 0
    while i < len(data):
        b = data[i]
        if b == 1 and i + 1 < len(data):
            idx = data[i + 1]
            if idx == 255:
                out.append("\x01")
            elif idx < len(_DICT_WORDS):
                out.append(_DICT_WORDS[idx] + " ")
            else:
                return None
            i += 2
        elif b == 2 and i + 2 < len(data):
            idx = (data[i + 1] << 8) | data[i + 2]
            if idx >= len(_DICT_WORDS):
                return None
            out.append(_DICT_WORDS[idx] + " ")
            i += 3
        else:
            j = i
            while j < len(data) and data[j] not in (1, 2):
                j += 1
            out.append(data[i:j].decode("utf-8"))
            i = j
    return "".join(out)


# Telegram caps start payloads at 64 chars; never decode unbounded input.
def _decode_start_payload(payload):
    if len(payload) > 64 or not re.fullmatch(r"[A-Za-z0-9_-]+", payload):
        return None
    try:
        if payload.startswith("ask_"):
            q = _b64url_decode(payload[4:]).decode("utf-8").strip()
            return "/ai " + q if q else None
        if payload.startswith("cmd_"):
            return _b64url_decode(payload[4:]).decode(
                "utf-8").strip() or None
        if payload.startswith("d_"):
            data = _b64url_decode(payload[2:])
            if len(data) > 512:
                return None
            text = _dict_decode(data)
            return text.strip() if text else None
        if payload.startswith("e_"):
            data = _b64url_decode(payload[2:])
            if len(data) > 512:
                return None
            obj = zlib.decompressobj(-15)
            raw = obj.decompress(data, 4096)
            if obj.unconsumed_tail or not obj.eof:
                return None
            text = _dict_decode(raw)
            return text.strip() if text else None
        if payload.startswith("c_"):
            data = _b64url_decode(payload[2:])
            if len(data) > 512:
                return None
            obj = zlib.decompressobj(-15)
            out = obj.decompress(data, 4096)
            if obj.unconsumed_tail or not obj.eof:
                return None
            return out.decode("utf-8").strip() or None
    except Exception:
        return None
    return None


def _validate_deep_command(command):
    if not command or not isinstance(command, str):
        return None
    command = command.strip()
    if not command or len(command) > 3600:
        return None
    if "\n" in command or "\r" in command or "\x00" in command:
        command = " ".join(command.split())
    parts = command.split()
    if not parts:
        return None
    cmd = parts[0].lower()
    if cmd not in _DEEP_COMMANDS:
        return None
    args = parts[1:]
    rest = command[len(parts[0]):].strip()
    if cmd == "/mail":
        if len(args) > 1:
            return None
        if args and not _MAIL_USER_RE.match(args[0]):
            return None
    elif cmd == "/mails":
        if len(args) > 1:
            return None
        if args and not _MAIL_ADDR_RE.match(args[0]):
            return None
    elif cmd in ("/ai", "/aipro", "/x"):
        if not rest or len(rest) > 1200:
            return None
    elif cmd == "/imagine":
        if not rest or len(rest) > 650:
            return None
    elif cmd == "/tr":
        if len(args) < 2 or not _TR_PAIR_RE.match(args[0].lower()):
            return None
        if len(rest) > 600:
            return None
        args = [args[0].lower()] + args[1:]
    elif cmd == "/remind":
        if not rest or len(rest) > 300:
            return None
    elif cmd == "/remindat":
        if len(args) < 3 or not re.fullmatch(r"\d{9,11}", args[0]) \
                or args[1] not in ("once", "daily", "weekly") \
                or len(rest) > 560:
            return None
    elif cmd == "/fake":
        if len(args) > 3 or any(
                not re.fullmatch(r"[A-Za-z]{2,20}", a) for a in args):
            return None
    elif cmd == "/coupon":
        if not rest or len(rest) > 80:
            return None
    elif cmd == "/info":
        if len(args) != 1 or not _INFO_RE.match(args[0]):
            return None
    elif cmd == "/richsend":
        if not rest or len(rest) > 3500:
            return None
        return cmd, [rest]
    elif cmd in ("/summary", "/pdf", "/reminders", "/forget"):
        if args:
            return None
    elif cmd == "/memory":
        if args and args[0].lower() not in ("clear", "forget", "delete"):
            return None
        if len(args) > 1:
            return None
    elif cmd == "/mmg":
        if args and args[0].lower() not in ("restore", "import"):
            if not (len(args) == 1 and _URL_RE.match(args[0])):
                return None
        if len(args) > 2 or (len(args) == 2 and not _URL_RE.match(args[1])):
            return None
        if args and args[0].lower() == "import" and len(args) != 2:
            return None
    elif cmd == "/file":
        if len(args) != 2:
            return None
        if not re.fullmatch(r"[A-Za-z0-9]{6,32}", args[0]):
            return None
        if not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}"
                r"\.(pdf|png|jpg|jpeg|webp)", args[1], re.I):
            return None
    elif cmd == "/storydl":
        if len(args) != 1 or not re.fullmatch(
                r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", args[0]) \
                or ".." in args[0]:
            return None
    elif cmd == "/law":
        if len(args) > 4 or any(
                not _LAW_TOKEN_RE.match(a) for a in args):
            return None
    elif cmd == "/git":
        if len(args) > 2 or not args or not (
                _URL_RE.match(args[0]) or _GIT_RE.match(args[0])):
            return None
        if len(args) == 2 and (not re.fullmatch(
                r"[\w./-]{1,100}", args[1]) or ".." in args[1]):
            return None
    elif cmd in ("/song", "/audio"):
        if args and args[0].lower() in (
                "mp3-128", "mp3-192", "mp3-320", "mp3", "opus",
                "m4a", "aac", "flac", "wav"):
            if len(args) < 2:
                return None
            args = [args[0].lower()] + args[1:]
        if not rest or len(rest) > 300:
            return None
        if args and re.fullmatch(
                r"[\w-]+(\.[\w-]+)+(/[^\s]*)?", args[-1]):
            args = args[:-1] + ["https://" + args[-1]]
    else:
        prefix = []
        if args and (args[0].lower() in ("orig", "original")
                     or re.fullmatch(
                         r"(144|240|360|480|720|1080|1440|2160)p?",
                         args[0])):
            prefix, args = [args[0].lower()], args[1:]
        if len(args) != 1:
            return None
        if not _URL_RE.match(args[0]):
            if re.fullmatch(r"[\w-]+(\.[\w-]+)+(/[^\s]*)?", args[0]):
                args = ["https://" + args[0]]
            elif cmd in ("/x", "/tik", "/ig", "/fb", "/li",
                         "/pn", "/tdl") and re.fullmatch(
                    r"[A-Za-z0-9_-]{5,32}", args[0]):
                pass
            else:
                return None
        args = prefix + args
    return cmd, args


def _deep_rate_ok(user_id):
    now = time.time()
    hits = [t for t in _DEEP_RATE.get(user_id, [])
            if now - t < 60]
    if len(hits) >= _DEEP_MAX_PER_MIN:
        _DEEP_RATE[user_id] = hits
        return False
    hits.append(now)
    _DEEP_RATE[user_id] = hits
    if len(_DEEP_RATE) > 5000:
        for uid in [u for u, ts in list(_DEEP_RATE.items())
                    if not ts or now - ts[-1] >= 60]:
            _DEEP_RATE.pop(uid, None)
    return True


async def _run_deep_command(update, command, context=None):
    checked = _validate_deep_command(command)
    if checked is None:
        await update.message.reply_text(
            "🌐 That app link didn't look right — open the app "
            "again and tap the action once more 🙂")
        return
    cmd, args = checked
    user = update.effective_user
    if user is not None and not _deep_rate_ok(user.id):
        await update.message.reply_text(
            "⏳ One moment — too many app actions at once. "
            "Try again in a minute 🙂")
        return
    ctx = SimpleNamespace(
        args=args,
        bot=getattr(context, "bot", None),
        application=getattr(context, "application", None),
        user_data=getattr(context, "user_data", {}),
        chat_data=getattr(context, "chat_data", {}),
        bot_data=getattr(context, "bot_data", {}))
    try:
        if cmd == "/storydl":
            from extensions.story import send_book
            await send_book(update.message, args[0])
        elif cmd == "/law":
            from extensions.law import law_cmd
            await law_cmd(update, ctx)
        elif cmd in ("/mail", "/mails"):
            from extensions import mail
            if cmd == "/mail" and user is not None:
                mail.set_provider(user.id)
                await mail.mail_cmd(update, ctx)
            else:
                await mail.mails_cmd(update, ctx)
        elif cmd in ("/ai", "/aipro"):
            from extensions.ai import (_ai_flow, _has_ai_key,
                                       ai_cmd, aipro_cmd)
            question = " ".join(args)
            if _has_ai_key():
                tier = "pro" if cmd == "/aipro" else "fast"
                await _ai_flow(update, question, tier)
            elif cmd == "/aipro":
                await aipro_cmd(update, ctx)
            else:
                await ai_cmd(update, ctx)
        elif cmd == "/tr":
            from extensions.text import tr_cmd
            await tr_cmd(update, ctx)
        elif cmd == "/remind":
            from extensions.reminders import remind_cmd
            await remind_cmd(update, ctx)
        elif cmd == "/remindat":
            from extensions.reminders import remindat_cmd
            await remindat_cmd(update, ctx)
        elif cmd == "/richsend":
            from extensions.richeditor import send_rich_html
            await send_rich_html(update.message, args[0])
        elif cmd == "/reminders":
            from extensions.reminders import reminders_cmd
            await reminders_cmd(update, ctx)
        elif cmd in ("/memory", "/forget"):
            from extensions.usermemory import memory_cmd
            await memory_cmd(update, ctx)
        elif cmd == "/imagine":
            from extensions.imagine import imagine_cmd
            await imagine_cmd(update, ctx)
        elif cmd == "/coupon":
            from extensions.coupon import coupon_cmd
            await coupon_cmd(update, ctx)
        elif cmd == "/fake":
            from extensions.address import fake_cmd
            await fake_cmd(update, ctx)
        elif cmd == "/info":
            from extensions.info import info_cmd
            await info_cmd(update, ctx)
        elif cmd == "/summary":
            from extensions.catchup import summary_cmd
            await summary_cmd(update, ctx)
        elif cmd == "/pdf":
            from extensions.pdf import pdf_cmd
            await pdf_cmd(update, ctx)
        elif cmd == "/file":
            from extensions.webapp import fetch_file_cmd
            await fetch_file_cmd(update, ctx)
        elif cmd == "/mmg":
            from extensions.mmg import mmg_cmd
            await mmg_cmd(update, ctx)
        elif cmd == "/git":
            from extensions.github import git_cmd
            await git_cmd(update, ctx)
        else:
            from extensions import downloaders
            if cmd == "/x":
                from extensions.xai import x_cmd as _x_router
                await _x_router(update, ctx)
            else:
                fn = {"/yt": "yt_cmd", "/dl": "dl_cmd",
                      "/song": "song_cmd", "/audio": "audio_cmd",
                      "/fb": "fb_cmd", "/ig": "ig_cmd",
                      "/tik": "tik_cmd",
                      "/tdl": "tdl_cmd", "/li": "li_cmd",
                      "/pn": "pn_cmd", "/thumb": "thumb_cmd"}[cmd]
                await getattr(downloaders, fn)(update, ctx)
    except Exception:
        logging.getLogger(__name__).exception(
            "deep-link command failed: %s", cmd)
        try:
            await update.message.reply_text(
                "❌ That app action hit a snag — try again "
                "in a moment 🙂")
        except Exception:
            pass


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    try:
        from extensions.owner import record_start
        if update.effective_user and not update.effective_user.is_bot:
            record_start(update.effective_user)
    except Exception:
        pass
    payload = (context.args[0] if context.args else "")
    chat0 = update.effective_chat
    private0 = chat0 is not None and chat0.type == "private"
    for prefix, label, mod_name in (
            ("wxsub_", "⚠️ Weather alerts", "weather"),
            ("rem_", "⏰ Reminders", "reminders"),
            ("spsub_", "🔔 Match subscriptions", "sports")):
        if payload.startswith(prefix):
            if not private0:
                await update.message.reply_text(
                    f"{label} work in private chat 🙂")
                return
            try:
                mod = importlib.import_module(
                    f"extensions.{mod_name}")
                await mod.handle_start_payload(
                    update, context, payload)
            except Exception:
                logging.getLogger(__name__).exception(
                    "start payload failed: %s", prefix)
                try:
                    await update.message.reply_text(
                        "❌ That app action hit a snag — "
                        "try again in a moment 🙂")
                except Exception:
                    pass
            return
    if payload.startswith(("ask_", "cmd_", "c_", "d_", "e_")):
        command = _decode_start_payload(payload)
        if command and not private0 and \
                command.split()[0].lower() != "/law":
            await update.message.reply_text(
                "🌐 App actions run in our private chat — "
                "open me there and tap once more 🙂")
            return
        if command:
            await _run_deep_command(update, command, context)
        else:
            await update.message.reply_text(
                "🌐 That app link didn't look right — open "
                "the app again and tap once more 🙂")
        return
    payload = payload.lower()
    if payload in CATEGORY_HELP and (
            payload != "owner"
            or _is_owner(update.effective_user.id
                         if update.effective_user else None)):
        await _send_html(update.message,
                         _category_html(CATEGORY_HELP[payload]),
                         reply_markup=category_keyboard(payload))
        return
    name = real_name(update.effective_user, "there")
    chat = update.effective_chat
    private = chat is not None and chat.type == "private"
    await _send_welcome(context.bot, update.message.chat_id, name,
                        private=private)
    if private:
        try:
            from extensions.webapp import restore_app_bar
            await restore_app_bar(context.bot, chat.id)
        except Exception:
            pass


async def ui_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    try:
        await q.answer()
    except Exception:
        pass
    data = q.data or ""
    name = real_name(q.from_user, "there")
    if data == "ui:menu":
        await _show_text_screen(
            q, "⚙️ Here are the Mars Ai Assistant 🔥 Options: 👇",
            menu_keyboard(0, q.from_user.id if q.from_user else None))
    elif data == "ui:abilities":
        await _show_text_screen(q, _abilities_text(
                q.from_user.id if q.from_user else None), InlineKeyboardMarkup([
            [_btn("🧠 My Memory", style="success",
                  callback_data="ui:memory"),
             _btn("⚙️ Main Menu", style="success",
                  callback_data="ui:menu")],
            [_btn("« Back", style="success", callback_data="ui:back")],
        ]))
    elif data in ("ui:back", "ui:start"):
        msg = q.message
        if msg is not None:
            private = msg.chat.type == "private"
            await _show_text_screen(
                q, _welcome_text(name, private=private, user_id=q.from_user.id if q.from_user else None),
                _welcome_keyboard(private=private))
    elif data == "ui:imagine":
        from extensions.imagine import _USAGE
        await _show_text_screen(
            q, _USAGE,
            InlineKeyboardMarkup([
                [_btn("🧠 My Memory", style="success",
                      callback_data="ui:memory")],
                [_btn("« Back", style="success",
                      callback_data="cat:ai")],
            ]))
    elif data == "ui:memory":
        from extensions.usermemory import memory_text
        await _show_text_screen(
            q, memory_text(q.from_user.id if q.from_user else None),
            InlineKeyboardMarkup([
                [_btn("🧹 Forget Me", style="danger",
                      callback_data="ui:forget")],
                [_btn("« Back", style="success",
                      callback_data="cat:ai")],
            ]))
    elif data == "ui:forget":
        await _show_text_screen(
            q, "🧹 <b>Erase your memory?</b>\n\n"
               "MarsAI will forget your language, style, topics "
               "and remembered facts. This cannot be undone.",
            InlineKeyboardMarkup([
                [_btn("✅ Yes, erase", style="danger",
                      callback_data="ui:forget_yes"),
                 _btn("« Cancel", style="success",
                      callback_data="cat:ai")],
            ]))
    elif data == "ui:forget_yes":
        from extensions.usermemory import clear
        if q.from_user:
            clear(q.from_user.id)
        await _show_text_screen(
            q, "🧹 <b>Memory cleared</b>\n\n"
               "আমি তোমার আগের chat preference ভুলে গেছি।",
            InlineKeyboardMarkup([[
                _btn("« Back", style="success",
                     callback_data="cat:ai")]]))
    elif data == "ui:about":
        await _show_text_screen(q, _about_text(), InlineKeyboardMarkup([
            [_btn("📢 Join Channel", style="success", url=CHANNEL_URL)],
            [_btn("📊 Stats", style="success", callback_data="ui:stats"),
             _btn("« Back", style="success", callback_data="ui:back")],
        ]))
    elif data == "ui:stats":
        await _show_text_screen(q, _stats_text(), InlineKeyboardMarkup([[
            _btn("« Back", style="success", callback_data="ui:about"),
        ]]))
    elif data == "ui:policy":
        await _show_text_screen(q, _policy_text(), InlineKeyboardMarkup([[
            _btn("« Back", style="success", callback_data="ui:back"),
        ]]))


async def menu_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    if data == "cat:owner" and not _is_owner(
            q.from_user.id if q.from_user else None):
        try:
            await q.answer("👑 Owner only", show_alert=True)
        except Exception:
            pass
        return
    try:
        await q.answer()
    except Exception:
        pass
    try:
        if data.startswith("page:"):
            try:
                page = int(data.split(":", 1)[1])
            except ValueError:
                return
            await _show_text_screen(
                q, "⚙️ Here are the Mars Ai Assistant 🔥 Options: 👇",
                menu_keyboard(page, q.from_user.id if q.from_user else None))
        elif data.startswith("cat:"):
            cat = data.split(":", 1)[1]
            text = CATEGORY_HELP.get(
                cat, f"{cat.capitalize()}\n\nComing soon.")
            await _show_text_screen(
                q, _category_html(text), category_keyboard(cat))
    except BadRequest as e:
        if not _edit_gone(e):
            logging.getLogger(__name__).warning(
                "menu callback edit failed: %s", e)


async def menu_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None:
        return
    user_id = update.effective_user.id if update.effective_user else None
    await _send_html(
        update.message,
        "⚙️ Here are the Mars Ai Assistant 🔥 Options: 👇",
        reply_markup=menu_keyboard(0, user_id))


_OWNER_COMMANDS = [
    BotCommand("start", "Start the bot"),
    BotCommand("menu", "Open the main menu"),
    BotCommand("forward", "👑 Broadcast to all users + groups"),
    BotCommand("users", "👑 All bot users"),
    BotCommand("groups", "👑 All bot groups"),
    BotCommand("approve", "👑 Give Premium to a user"),
    BotCommand("unapprove", "👑 Remove Premium from a user"),
    BotCommand("approved", "👑 Premium approved list"),
    BotCommand("syncusers", "👑 Sync status"),
    BotCommand("adduser", "👑 Add user manually"),
    BotCommand("training", "🎓 Training Grounds"),
    BotCommand("audit", "👑 Owner action log"),
    BotCommand("mtstatus", "👑 MTProto status"),
    BotCommand("ping", "👑 Bot health check"),
]


async def _set_owner_commands(bot):
    from extensions.owner import OWNER_ID
    current = list(await bot.get_my_commands())
    owner_names = {c.command for c in _OWNER_COMMANDS}
    merged = (_OWNER_COMMANDS + [c for c in current
              if c.command not in owner_names])[:100]
    await bot.set_my_commands(
        merged, scope=BotCommandScopeChat(chat_id=OWNER_ID))


def register(app):
    _STATS["app"] = app
    if app.bot_data.get("_menu_registered"):
        return
    app.bot_data["_menu_registered"] = True
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("menu", menu_cmd))
    old_post_init = getattr(app, "post_init", None)

    async def _menu_post_init(application):
        if old_post_init is not None:
            await old_post_init(application)
        try:
            from extensions.webapp import ensure_menu_button
            if not await ensure_menu_button(application.bot):
                await application.bot.set_chat_menu_button(
                    menu_button=MenuButtonDefault())
        except Exception:
            pass
        try:
            await _set_owner_commands(application.bot)
        except Exception:
            pass

    try:
        app.post_init = _menu_post_init
    except Exception:
        pass
    app.add_handler(CallbackQueryHandler(menu_callback, pattern="^(page|cat):"))
    app.add_handler(CallbackQueryHandler(ui_callback, pattern="^ui:"))
