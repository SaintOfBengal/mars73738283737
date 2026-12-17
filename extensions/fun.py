import asyncio
import html
import io
import random

import requests
from telegram import (InlineKeyboardButton, InlineKeyboardMarkup,
                      InputMediaPhoto, Update)
from telegram.error import BadRequest
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from extensions.common import render_card

JOKE_URL = "https://official-joke-api.appspot.com/random_joke"
FACT_URL = "https://uselessfacts.jsph.pl/api/v2/facts/random"

FALLBACK_JOKES = [
    ("Why do programmers prefer dark mode?",
     "Because light attracts bugs!"),
    ("Why did the developer go broke?",
     "Because he used up all his cache!"),
    ("Why do Java developers wear glasses?",
     "Because they don't C#!"),
    ("How many programmers does it take to change a light bulb?",
     "None — that's a hardware problem!"),
    ("Why did the programmer quit his job?",
     "Because he didn't get arrays!"),
    ("There are only 10 types of people in the world:",
     "those who understand binary and those who don't."),
    ("Why did the database administrator leave his wife?",
     "She had one too many relationships."),
    ("A SQL query walks into a bar, sees two tables and asks...",
     "\"Mind if I join you?\""),
    ("Why do programmers always mix up Halloween and Christmas?",
     "Because Oct 31 == Dec 25!"),
    ("What do you call a fish without eyes?",
     "A fsh!"),
    ("Why did the scarecrow win an award?",
     "Because he was outstanding in his field!"),
    ("I told my wife she was drawing her eyebrows too high.",
     "She looked surprised."),
    ("Why don't scientists trust atoms?",
     "Because they make up everything!"),
    ("What did the ocean say to the beach?",
     "Nothing, it just waved!"),
    ("Why did the coffee file a police report?",
     "It got mugged!"),
    ("How does a penguin build its house?",
     "Igloos it together!"),
]

FALLBACK_FACTS = [
    "Honey never spoils. Archaeologists found pots of honey in "
    "ancient Egyptian tombs over 3,000 years old that were still "
    "perfectly edible.",
    "Octopuses have three hearts.",
    "Bananas are berries, but strawberries are not.",
    "A day on Venus is longer than a year on Venus.",
    "The first computer bug was a real moth, found taped into a "
    "logbook in 1947.",
    "There are more possible chess games than atoms in the "
    "observable universe.",
    "The dot over the letters \"i\" and \"j\" is called a tittle.",
    "Wombat poop is cube-shaped.",
    "The Eiffel Tower grows about 15 cm taller in summer, because "
    "the iron expands in the heat.",
    "Hot water can freeze faster than cold water — the Mpemba effect.",
    "The Moon is drifting away from Earth at about 3.8 cm per year.",
    "A single cloud can weigh more than a million pounds.",
    "The oldest known living tree, a bristlecone pine, is nearly "
    "5,000 years old.",
    "Sharks existed before trees.",
    "Your body produces about 25 million new cells every second.",
    "The first oranges weren't orange — they were green.",
]

EIGHT_BALL_ANSWERS = [
    "It is certain.",
    "It is decidedly so.",
    "Without a doubt.",
    "Yes definitely.",
    "You may rely on it.",
    "As I see it, yes.",
    "Most likely.",
    "Outlook good.",
    "Yes.",
    "Signs point to yes.",
    "Reply hazy, try again.",
    "Ask again later.",
    "Better not tell you now.",
    "Cannot predict now.",
    "Concentrate and ask again.",
    "Don't count on it.",
    "My reply is no.",
    "My sources say no.",
    "Outlook not so good.",
    "Very doubtful.",
]

DICE_FACES = ["⚀", "⚁", "⚂", "⚃", "⚄", "⚅"]


def _get_json(url, timeout=15):
    r = requests.get(url, timeout=timeout)
    if r.status_code != 200:
        raise RuntimeError(f"API returned {r.status_code}")
    return r.json()


def _fetch_joke():
    try:
        d = _get_json(JOKE_URL)
        setup = str(d.get("setup") or "").strip()[:500]
        punch = str(d.get("punchline") or "").strip()[:500]
        if setup and punch:
            return setup, punch
    except Exception:
        pass
    return random.choice(FALLBACK_JOKES)


def _fetch_fact():
    try:
        d = _get_json(FACT_URL)
        text = str(d.get("text") or "").strip()[:800]
        if text:
            return text
    except Exception:
        pass
    return random.choice(FALLBACK_FACTS)


def _menu_kb():
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("😂 Joke", callback_data="fun:joke"),
         InlineKeyboardButton("💡 Fact", callback_data="fun:fact")],
        [InlineKeyboardButton("🎲 Dice", callback_data="fun:dice"),
         InlineKeyboardButton("🪙 Coin Flip", callback_data="fun:coin")],
        [InlineKeyboardButton("🎱 8-Ball", callback_data="fun:8ball"),
         InlineKeyboardButton("🎯 Choose", callback_data="fun:choose")],
    ])


def _result_kb(again_label, again_cb):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton(again_label, callback_data=again_cb)],
        [InlineKeyboardButton("« Back", callback_data="fun:menu")],
    ])


MENU_TEXT = (
    "🎉 <b>Fun &amp; Random</b>\n\n"
    "Pick something fun — jokes, facts, dice, coin flips, "
    "the magic 8-ball and more.\n\n"
    "<i>Tip: /fun 8ball &lt;question&gt; asks the 8-ball, "
    "and /fun choose &lt;a&gt; &lt;b&gt; &lt;c&gt; picks one for you.</i>"
)


def _joke_text(setup, punch):
    return (
        "😂 <b>Joke</b>\n\n"
        f"{html.escape(setup)}\n\n"
        f"<b>{html.escape(punch)}</b>"
    )


def _fact_text(fact):
    return (
        "💡 <b>Did you know?</b>\n\n"
        f"{html.escape(fact)}"
    )


def _dice_text(n):
    return (
        "🎲 <b>Dice Roll</b>\n\n"
        f"<b>{DICE_FACES[n - 1]}</b>  <code>{n}</code>\n\n"
        f"<i>You rolled a {n}!</i>"
    )


def _coin_text(heads):
    face = ("🪙 <code>Heads</code>" if heads
            else "🪙 <code>Tails</code>")
    return (
        "🪙 <b>Coin Flip</b>\n\n"
        f"{face}\n\n"
        f"<i>The coin landed on {'heads' if heads else 'tails'}.</i>"
    )


def _eightball_text(question, answer):
    return (
        "🎱 <b>Magic 8-Ball</b>\n\n"
        f"❓ <i>{html.escape(question)}</i>\n\n"
        f"🔮 <b>{html.escape(answer)}</b>"
    )


def _choose_text(options, picked):
    shown = "  ·  ".join(html.escape(o) for o in options)
    return (
        "🎯 <b>Choose</b>\n\n"
        f"Options: {shown}\n\n"
        f"👉 <code>{html.escape(picked)}</code>"
    )


def _choose_usage():
    return (
        "🎯 <b>Choose</b>\n\n"
        "Let me pick one for you!\n\n"
        "Usage:\n"
        "<code>/fun choose pizza burger pasta</code>\n"
        "or with commas:\n"
        "<code>/fun choose pizza, burger, pasta</code>"
    )


def _split_options(text):
    if "," in text:
        return [o.strip() for o in text.split(",") if o.strip()]
    return [o for o in text.split() if o]


async def _safe_edit(q, text, reply_markup=None):
    try:
        await q.edit_message_text(text, parse_mode="HTML",
                                  reply_markup=reply_markup)
    except BadRequest as e:
        if "message is not modified" not in str(e).lower():
            raise


async def _show(q, bot, text, kb, png=None):
    msg = q.message
    chat_id = msg.chat_id if msg else None
    if png:
        cap = text if len(text) <= 1000 else text[:960] + "…"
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
            cap = text if len(text) <= 1000 else text[:960] + "…"
            await q.edit_message_caption(
                caption=cap, parse_mode="HTML", reply_markup=kb)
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
    await _safe_edit(q, text, reply_markup=kb)


async def fun_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    args = context.args or []
    if args and args[0].lower() == "8ball":
        question = " ".join(args[1:]).strip()[:300]
        if not question:
            await update.message.reply_text(
                "🎱 <b>Magic 8-Ball</b>\n\n"
                "Ask me something!\n"
                "<code>/fun 8ball will I pass my exam?</code>",
                parse_mode="HTML")
            return
        await update.message.reply_text(
            _eightball_text(question, random.choice(EIGHT_BALL_ANSWERS)),
            parse_mode="HTML")
        return
    if args and args[0].lower() == "choose":
        options = _split_options(" ".join(args[1:])[:500])[:20]
        if len(options) < 2:
            await update.message.reply_text(
                _choose_usage(), parse_mode="HTML")
            return
        await update.message.reply_text(
            _choose_text(options, random.choice(options)),
            parse_mode="HTML")
        return
    await update.message.reply_text(
        MENU_TEXT, parse_mode="HTML", reply_markup=_menu_kb())


async def eightball_cmd(update: Update,
                        context: ContextTypes.DEFAULT_TYPE):
    question = " ".join(context.args or []).strip()[:300]
    if not question:
        await update.message.reply_text(
            "🎱 <b>Magic 8-Ball</b>\n\n"
            "Ask me something!\n"
            "<code>/8ball will I pass my exam?</code>",
            parse_mode="HTML")
        return
    await update.message.reply_text(
        _eightball_text(question, random.choice(EIGHT_BALL_ANSWERS)),
        parse_mode="HTML")


async def _card(*args, **kwargs):
    try:
        return await asyncio.to_thread(render_card, *args, **kwargs)
    except Exception:
        return None


async def _show_joke(q, bot):
    setup, punch = await asyncio.to_thread(_fetch_joke)
    png = await _card(
        "Joke", subtitle=setup[:64],
        rows=[("Punchline", punch[:64]
               + ("…" if len(punch) > 64 else ""))],
        badge="FUN", accent=(251, 146, 60))
    await _show(q, bot, _joke_text(setup, punch),
                _result_kb("😂 Another Joke", "fun:joke"), png)


async def _show_fact(q, bot):
    fact = await asyncio.to_thread(_fetch_fact)
    png = await _card(
        "Did You Know?", subtitle="Random fact",
        rows=[("Fact", fact[:64]
               + ("…" if len(fact) > 64 else ""))],
        badge="FACT", accent=(96, 165, 250))
    await _show(q, bot, _fact_text(fact),
                _result_kb("💡 Another Fact", "fun:fact"), png)


async def _show_dice(q, bot):
    n = random.randint(1, 6)
    await _show(q, bot, _dice_text(n),
                _result_kb("🎲 Roll Again", "fun:dice"))


async def _show_coin(q, bot):
    heads = random.random() < 0.5
    await _show(q, bot, _coin_text(heads),
                _result_kb("🪙 Flip Again", "fun:coin"))


async def _show_8ball(q, bot):
    await _show(
        q, bot,
        "🎱 <b>Magic 8-Ball</b>\n\n"
        "Think of a yes/no question in your mind, then tap "
        "<b>Reveal Answer</b>.\n\n"
        "Or ask properly: <code>/8ball will I pass my exam?</code>",
        _result_kb("🔮 Reveal Answer", "fun:8ball-reveal"))


async def _show_8ball_reveal(q, bot):
    await _show(
        q, bot,
        "🎱 <b>Magic 8-Ball</b>\n\n"
        f"🔮 <b>{html.escape(random.choice(EIGHT_BALL_ANSWERS))}</b>",
        _result_kb("🎱 Ask Again", "fun:8ball"))


async def fun_callback(update: Update,
                       context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    data = q.data or ""
    try:
        await q.answer()
    except Exception:
        pass
    bot = context.bot
    if data == "fun:menu":
        await _show(q, bot, MENU_TEXT, _menu_kb())
        return
    if data == "fun:joke":
        await _show_joke(q, bot)
        return
    if data == "fun:fact":
        await _show_fact(q, bot)
        return
    if data == "fun:dice":
        await _show_dice(q, bot)
        return
    if data == "fun:coin":
        await _show_coin(q, bot)
        return
    if data == "fun:8ball":
        await _show_8ball(q, bot)
        return
    if data == "fun:8ball-reveal":
        await _show_8ball_reveal(q, bot)
        return
    if data == "fun:choose":
        await _show(q, bot, _choose_usage(),
                    _result_kb("🎯 Got it", "fun:menu"))
        return


def register(app):
    app.add_handler(CommandHandler("fun", fun_cmd))
    app.add_handler(CommandHandler("8ball", eightball_cmd))
    app.add_handler(CallbackQueryHandler(
        fun_callback, pattern="^fun:"))
