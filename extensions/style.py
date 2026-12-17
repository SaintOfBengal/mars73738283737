import html
import time

from telegram import InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import CallbackQueryHandler, CommandHandler

from extensions.common import PersistedDict

# Button style (PTB 22.7+); plain buttons on older PTB.
try:
    InlineKeyboardButton("x", callback_data="x", style="primary")
    _STYLE_OK = True
except TypeError:
    _STYLE_OK = False


def _btn(text, data, style=None):
    if style and _STYLE_OK:
        try:
            return InlineKeyboardButton(text, callback_data=data, style=style)
        except TypeError:
            pass
    return InlineKeyboardButton(text, callback_data=data)


# Unmapped chars pass through, so Bangla/emoji survive.
def _block(caps, lower, digits=None, exceptions=None):
    def fn(text):
        out = []
        for ch in text:
            if "A" <= ch <= "Z":
                out.append(exceptions.get(ch) if exceptions and ch in exceptions
                           else chr(caps + ord(ch) - 65))
            elif "a" <= ch <= "z":
                out.append(chr(lower + ord(ch) - 97))
            elif digits is not None and "0" <= ch <= "9":
                out.append(chr(digits + ord(ch) - 48))
            else:
                out.append(ch)
        return "".join(out)
    return fn


def _map(mapping):
    def fn(text):
        return "".join(mapping.get(ch, ch) for ch in text)
    return fn


def _decorator(combining):
    def fn(text):
        return "".join(ch + combining if ch != " " else ch for ch in text)
    return fn


SCRIPT_EXC = {"B": "ℬ", "E": "ℰ", "F": "ℱ", "H": "ℋ",
              "I": "ℐ", "L": "ℒ", "M": "ℳ", "R": "ℛ"}
FRAKTUR_EXC = {"C": "ℭ", "H": "ℌ", "I": "ℑ", "R": "ℜ", "Z": "ℨ"}
DOUBLE_EXC = {"C": "ℂ", "H": "ℍ", "N": "ℕ", "P": "ℙ",
              "Q": "ℚ", "R": "ℝ", "Z": "ℤ"}

BOLD = _block(0x1D400, 0x1D41A, 0x1D7CE)
ITALIC = _block(0x1D434, 0x1D44E)
BOLD_ITALIC = _block(0x1D468, 0x1D482)
SCRIPT = _block(0x1D49C, 0x1D4B6, exceptions=SCRIPT_EXC)
BOLD_SCRIPT = _block(0x1D4D0, 0x1D4EA)
FRAKTUR = _block(0x1D504, 0x1D51E, exceptions=FRAKTUR_EXC)
DOUBLE = _block(0x1D538, 0x1D552, 0x1D7D8, exceptions=DOUBLE_EXC)
BOLD_FRAKTUR = _block(0x1D56C, 0x1D586)
SANS = _block(0x1D5A0, 0x1D5BA, 0x1D7E2)
SANS_BOLD = _block(0x1D5D4, 0x1D5EE, 0x1D7EC)
SANS_ITALIC = _block(0x1D608, 0x1D622)
SANS_BOLD_ITALIC = _block(0x1D63C, 0x1D656)
MONO = _block(0x1D670, 0x1D68A, 0x1D7F6)

_SMALL = {"a": "ᴀ", "b": "ʙ", "c": "ᴄ", "d": "ᴅ", "e": "ᴇ", "f": "ғ",
          "g": "ɢ", "h": "ʜ", "i": "ɪ", "j": "ᴊ", "k": "ᴋ", "l": "ʟ",
          "m": "ᴍ", "n": "ɴ", "o": "ᴏ", "p": "ᴘ", "q": "ǫ", "r": "ʀ",
          "s": "ꜱ", "t": "ᴛ", "u": "ᴜ", "v": "ᴠ", "w": "ᴡ", "x": "x",
          "y": "ʏ", "z": "ᴢ"}
_SMALL.update({k.upper(): v for k, v in _SMALL.items()})
SMALL_CAPS = _map(_SMALL)

_TINY = {"a": "ᵃ", "b": "ᵇ", "c": "ᶜ", "d": "ᵈ", "e": "ᵉ", "f": "ᶠ",
         "g": "ᵍ", "h": "ʰ", "i": "ⁱ", "j": "ʲ", "k": "ᵏ", "l": "ˡ",
         "m": "ᵐ", "n": "ⁿ", "o": "ᵒ", "p": "ᵖ", "q": "q", "r": "ʳ",
         "s": "ˢ", "t": "ᵗ", "u": "ᵘ", "v": "ᵛ", "w": "ʷ", "x": "ˣ",
         "y": "ʸ", "z": "ᶻ",
         "A": "ᴬ", "B": "ᴮ", "C": "ᶜ", "D": "ᴰ", "E": "ᴱ", "F": "ᶠ",
         "G": "ᴳ", "H": "ᴴ", "I": "ᴵ", "J": "ᴶ", "K": "ᴷ", "L": "ᴸ",
         "M": "ᴹ", "N": "ᴺ", "O": "ᴼ", "P": "ᴾ", "Q": "Q", "R": "ᴿ",
         "S": "ˢ", "T": "ᵀ", "U": "ᵁ", "V": "ⱽ", "W": "ᵂ", "X": "ˣ",
         "Y": "ʸ", "Z": "ᶻ",
         "0": "⁰", "1": "¹", "2": "²", "3": "³", "4": "⁴",
         "5": "⁵", "6": "⁶", "7": "⁷", "8": "⁸", "9": "⁹"}
TINY = _map(_TINY)

def _circled(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(0x24B6 + ord(ch) - 65))
        elif "a" <= ch <= "z":
            out.append(chr(0x24D0 + ord(ch) - 97))
        elif ch == "0":
            out.append("⓪")
        elif "1" <= ch <= "9":
            out.append(chr(0x2460 + ord(ch) - 49))
        else:
            out.append(ch)
    return "".join(out)


def _circled_black(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z" or "a" <= ch <= "z":
            out.append(chr(0x1F150 + ord(ch.upper()) - 65))
        elif ch == "0":
            out.append("⓪")
        elif "1" <= ch <= "9":
            out.append(chr(0x2460 + ord(ch) - 49))
        else:
            out.append(ch)
    return "".join(out)


def _squared(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z" or "a" <= ch <= "z":
            out.append(chr(0x1F130 + ord(ch.upper()) - 65))
        else:
            out.append(ch)
    return "".join(out)


def _fullwidth(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append(chr(0xFF21 + ord(ch) - 65))
        elif "a" <= ch <= "z":
            out.append(chr(0xFF41 + ord(ch) - 97))
        elif "0" <= ch <= "9":
            out.append(chr(0xFF10 + ord(ch) - 48))
        elif ch == " ":
            out.append("　")
        else:
            out.append(ch)
    return "".join(out)


def _parenthesized(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z" or "a" <= ch <= "z":
            out.append(chr(0x249C + ord(ch.lower()) - 97))
        elif ch == "0":
            out.append("⓪")
        elif "1" <= ch <= "9":
            out.append(chr(0x2474 + ord(ch) - 49))
        else:
            out.append(ch)
    return "".join(out)


STRIKETHROUGH = _decorator("̶")
UNDERLINE = _decorator("̲")
DOUBLE_UNDERLINE = _decorator("̳")
DOTTED = _decorator("̇")
SLASH = _decorator("̸")

_UPSIDE = {"a": "ɐ", "b": "q", "c": "ɔ", "d": "p", "e": "ǝ", "f": "ɟ",
           "g": "ɓ", "h": "ɥ", "i": "ᴉ", "j": "ɾ", "k": "ʞ", "l": "l",
           "m": "ɯ", "n": "u", "o": "o", "p": "d", "q": "b", "r": "ɹ",
           "s": "s", "t": "ʇ", "u": "n", "v": "ʌ", "w": "ʍ", "x": "x",
           "y": "ʎ", "z": "z",
           "A": "∀", "B": "ᗺ", "C": "Ↄ", "D": "ᗡ", "E": "Ǝ", "F": "Ⅎ",
           "G": "⅁", "H": "H", "I": "I", "J": "ſ", "K": "ʞ", "L": "˥",
           "M": "W", "N": "N", "O": "O", "P": "Ԁ", "Q": "Ό", "R": "ᴚ",
           "S": "S", "T": "⊥", "U": "∩", "V": "Λ", "W": "M", "X": "X",
           "Y": "⅄", "Z": "Z",
           "0": "0", "1": "Ɩ", "2": "ᄅ", "3": "Ɛ", "4": "ᔭ",
           "5": "ϛ", "6": "9", "7": "Ɫ", "8": "8", "9": "6"}


def _upside_down(text):
    return "".join(_UPSIDE.get(ch, ch) for ch in reversed(text))


_LEET = {"a": "4", "b": "8", "e": "3", "g": "6", "i": "1", "l": "1",
         "o": "0", "s": "5", "t": "7", "z": "2"}
_LEET.update({k.upper(): v for k, v in _LEET.items()})
LEET = _map(_LEET)

_MORSE = {"a": ".-", "b": "-...", "c": "-.-.", "d": "-..", "e": ".",
          "f": "..-.", "g": "--.", "h": "....", "i": "..", "j": ".---",
          "k": "-.-", "l": ".-..", "m": "--", "n": "-.", "o": "---",
          "p": ".--.", "q": "--.-", "r": ".-.", "s": "...", "t": "-",
          "u": "..-", "v": "...-", "w": ".--", "x": "-..-", "y": "-.--",
          "z": "--..",
          "0": "-----", "1": ".----", "2": "..---", "3": "...--",
          "4": "....-", "5": ".....", "6": "-....", "7": "--...",
          "8": "---..", "9": "----."}


def _morse(text):
    words = []
    for word in text.split(" "):
        words.append(" ".join(_MORSE.get(ch.lower(), ch) for ch in word))
    return " / ".join(words)


def _binary(text):
    return " ".join(format(b, "08b")
                    for b in text.encode("utf-8"))


def _hex(text):
    return text.encode("utf-8").hex()


_GREEK = {"a": "α", "b": "β", "c": "ς", "d": "δ", "e": "ε", "f": "φ",
          "g": "γ", "h": "η", "i": "ι", "j": "ϳ", "k": "κ", "l": "λ",
          "m": "μ", "n": "ν", "o": "ο", "p": "ρ", "q": "φ", "r": "π",
          "s": "σ", "t": "τ", "u": "υ", "v": "ν", "w": "ω", "x": "χ",
          "y": "γ", "z": "ζ",
          "A": "Α", "B": "Β", "C": "Ϲ", "D": "Δ", "E": "Ε", "F": "Φ",
          "G": "Γ", "H": "Η", "I": "Ι", "J": "ϳ", "K": "Κ", "L": "Λ",
          "M": "Μ", "N": "Ν", "O": "Ο", "P": "Ρ", "Q": "Θ", "R": "Ρ",
          "S": "Σ", "T": "Τ", "U": "Υ", "V": "Ν", "W": "Ω", "X": "Χ",
          "Y": "Υ", "Z": "Ζ"}
GREEK = _map(_GREEK)


def _vaporwave(text):
    return " ".join(_fullwidth(ch) for ch in text)


_ZALGO_UP = ["̍", "̎", "̄", "̅", "̿", "̑", "̆", "̐", "͒", "͗", "͑",
             "̇", "̈", "̊", "͂", "̓", "͊", "͋", "͌", "̃", "̂", "̌",
             "͐", "̀", "́", "̋", "̏", "̒", "̔", "̽", "̉", "ͣ", "ͤ",
             "ͥ", "ͦ", "ͧ", "ͨ", "ͩ", "ͪ", "ͫ", "ͬ", "ͭ", "ͮ", "ͯ"]
_ZALGO_DOWN = ["̖", "̗", "̘", "̙", "̜", "̝", "̞", "̟", "̠", "̤",
               "̥", "̦", "̩", "̪", "̫", "̬", "̭", "̮", "̯", "̰",
               "̱", "̲", "̳", "̹", "̺", "̻", "̼", "ͅ", "͇", "͈",
               "͉", "͍", "͎", "͓", "͔", "͕", "͖", "͙", "͚", "̣"]


def _zalgo(text):
    out = []
    for i, ch in enumerate(text):
        if ch == " ":
            out.append(ch)
            continue
        out.append(ch)
        out.append(_ZALGO_UP[i % len(_ZALGO_UP)])
        out.append(_ZALGO_DOWN[(i * 2) % len(_ZALGO_DOWN)])
    return "".join(out)


_BRAILLE = {"a": "⠁", "b": "⠃", "c": "⠉", "d": "⠙", "e": "⠑",
            "f": "⠋", "g": "⠛", "h": "⠓", "i": "⠊", "j": "⠚",
            "k": "⠅", "l": "⠇", "m": "⠍", "n": "⠝", "o": "⠕",
            "p": "⠏", "q": "⠟", "r": "⠗", "s": "⠎", "t": "⠞",
            "u": "⠥", "v": "⠧", "w": "⠺", "x": "⠭", "y": "⠽",
            "z": "⠵"}


def _braille(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z":
            out.append("⠠" + _BRAILLE[ch.lower()])
        elif "a" <= ch <= "z":
            out.append(_BRAILLE[ch])
        elif "0" <= ch <= "9":
            n = "j" if ch == "0" else chr(96 + int(ch))
            out.append("⠼" + _BRAILLE[n])
        else:
            out.append(ch)
    return "".join(out)


_RUNES = {"a": "ᚨ", "b": "ᛒ", "c": "ᚲ", "d": "ᛞ", "e": "ᛖ", "f": "ᚠ",
          "g": "ᚷ", "h": "ᚺ", "i": "ᛁ", "j": "ᛃ", "k": "ᚲ", "l": "ᛚ",
          "m": "ᛗ", "n": "ᚾ", "o": "ᛟ", "p": "ᛈ", "q": "ᛩ", "r": "ᚱ",
          "s": "ᛊ", "t": "ᛏ", "u": "ᚢ", "v": "ᚹ", "w": "ᚹ", "x": "ᛪ",
          "y": "ᛦ", "z": "ᛉ"}
_RUNES.update({k.upper(): v for k, v in _RUNES.items()})
RUNES = _map(_RUNES)

_CHEROKEE = {"a": "Ꭺ", "b": "Ᏼ", "c": "Ꮯ", "d": "Ꭰ", "e": "Ꭼ",
             "f": "Ꮀ", "g": "Ꮆ", "h": "Ꮋ", "i": "Ꭵ", "j": "Ꮰ",
             "k": "Ꮶ", "l": "Ꮮ", "m": "Ꮇ", "n": "Ꮑ", "o": "Ꮎ",
             "p": "Ꭾ", "q": "Ꮔ", "r": "Ꭱ", "s": "Ꮥ", "t": "Ꭲ",
             "u": "Ꮍ", "v": "Ꮙ", "w": "Ꮤ", "x": "Ꮵ", "y": "Ꭹ",
             "z": "Ꮓ"}
_CHEROKEE.update({k.upper(): v for k, v in _CHEROKEE.items()})
CHEROKEE = _map(_CHEROKEE)

_SUB = {"a": "ₐ", "e": "ₑ", "o": "ₒ", "x": "ₓ", "h": "ₕ", "k": "ₖ",
        "l": "ₗ", "m": "ₘ", "n": "ₙ", "p": "ₚ", "s": "ₛ", "t": "ₜ",
        "i": "ᵢ", "j": "ⱼ", "r": "ᵣ", "u": "ᵤ", "v": "ᵥ",
        "0": "₀", "1": "₁", "2": "₂", "3": "₃", "4": "₄",
        "5": "₅", "6": "₆", "7": "₇", "8": "₈", "9": "₉"}
_SUB.update({k.upper(): v for k, v in _SUB.items() if k.isalpha()})
SUBSCRIPT = _map(_SUB)


def _flags(text):
    out = []
    for ch in text:
        if "A" <= ch <= "Z" or "a" <= ch <= "z":
            out.append(chr(0x1F1E6 + ord(ch.upper()) - 65))
        else:
            out.append(ch)
    return "".join(out)


def _wide(text):
    return "  ".join(" ".join(word) for word in text.split(" "))


def _reverse(text):
    return text[::-1]


def _mocking(text):
    out = []
    upper = False
    for ch in text:
        if "A" <= ch <= "Z" or "a" <= ch <= "z":
            out.append(ch.upper() if upper else ch.lower())
            upper = not upper
        else:
            out.append(ch)
    return "".join(out)


_MIRROR = {"a": "ɒ", "b": "d", "c": "ɔ", "d": "b", "e": "ɘ", "f": "ꟻ",
           "g": "ϱ", "h": "ʜ", "i": "i", "j": "ꞁ", "k": "ʞ", "l": "l",
           "m": "m", "n": "n", "o": "o", "p": "q", "q": "p", "r": "ɿ",
           "s": "ꙅ", "t": "ƚ", "u": "u", "v": "v", "w": "w", "x": "x",
           "y": "y", "z": "z"}
_MIRROR.update({k.upper(): v for k, v in _MIRROR.items()})


def _mirror(text):
    return "".join(_MIRROR.get(ch, ch) for ch in reversed(text))


STYLES = [
    ("typewriter", "Typewriter", MONO),
    ("outline", "Outline", DOUBLE),
    ("serif", "Serif", BOLD),
    ("boldserif", "Bold Serif", BOLD_ITALIC),
    ("coolserif", "Cool Serif", ITALIC),
    ("smallcaps", "SMALL CAPS", SMALL_CAPS),
    ("script", "Script", SCRIPT),
    ("scriptbold", "Script Bold", BOLD_SCRIPT),
    ("tiny", "tiny", TINY),
    ("comic", "COMIC", SANS_BOLD_ITALIC),
    ("sans", "Sans", SANS_BOLD),
    ("sans2", "Sans 2", SANS),
    ("fraktur", "Fraktur", FRAKTUR),
    ("boldfraktur", "Bold Fraktur", BOLD_FRAKTUR),
    ("sansitalic", "Sans Italic", SANS_ITALIC),
    ("circled", "Circled", _circled),
    ("circledblack", "Circled Black", _circled_black),
    ("squared", "Squared", _squared),
    ("fullwidth", "Fullwidth", _fullwidth),
    ("parenthesized", "Parenthesized", _parenthesized),
    ("strikethrough", "Strikethrough", STRIKETHROUGH),
    ("underline", "Underline", UNDERLINE),
    ("upsidedown", "Upside Down", _upside_down),
    ("leet", "Leet", LEET),
    ("morse", "Morse", _morse),
    ("binary", "Binary", _binary),
    ("greek", "Greek", GREEK),
    ("vaporwave", "Vaporwave", _vaporwave),
    ("zalgo", "Zalgo", _zalgo),
    ("braille", "Braille", _braille),
    ("runes", "Runes", RUNES),
    ("cherokee", "Cherokee", CHEROKEE),
    ("subscript", "Subscript", SUBSCRIPT),
    ("flags", "Flags", _flags),
    ("wide", "Wide", _wide),
    ("doubleunderline", "Double Underline", DOUBLE_UNDERLINE),
    ("reverse", "Reverse", _reverse),
    ("mocking", "Mocking", _mocking),
    ("hex", "Hex", _hex),
    ("mirror", "Mirror", _mirror),
    ("bubble", "Bubble", _circled),
    ("dotted", "Dotted", DOTTED),
    ("slash", "Slash", SLASH),
    ("hearts", "Hearts", lambda t: "♥".join(t)),
]

PER_PAGE = 12
MAX_TEXT = 200
_SESSIONS = PersistedDict("style_sessions.json")


def _label(name, fn):
    try:
        lab = fn(name)
    except Exception:
        lab = name
    if len(lab) > 20:
        lab = name
    return lab


def _style_keyboard(page):
    total = (len(STYLES) + PER_PAGE - 1) // PER_PAGE
    page = page % total
    start = page * PER_PAGE
    chunk = STYLES[start:start + PER_PAGE]
    rows = []
    for i in range(0, len(chunk), 3):
        row = []
        for j, (_key, name, fn) in enumerate(chunk[i:i + 3]):
            row.append(_btn(_label(name, fn), f"sty:s:{start + i + j}",
                            style="primary"))
        rows.append(row)
    nav = []
    if page > 0:
        nav.append(_btn("« Prev", f"sty:pg:{page - 1}", style="primary"))
    if page < total - 1:
        nav.append(_btn("Next »", f"sty:pg:{page + 1}", style="primary"))
    nav.append(_btn("🗑️ Close", "sty:close", style="danger"))
    rows.append(nav)
    return InlineKeyboardMarkup(rows)


def _copyable(text):
    return f"<pre>{html.escape(text, quote=False)}</pre>"


def _prune():
    now = time.time()
    for k in [k for k, v in _SESSIONS.items()
              if now - v.get("at", 0) > 7200]:
        _SESSIONS.pop(k, None)
    while len(_SESSIONS) > 200:
        _SESSIONS.pop(next(iter(_SESSIONS)), None)


async def style_cmd(update, context):
    msg = update.message
    if not msg:
        return
    text = " ".join(context.args).strip() if context.args else ""
    if not text and msg.reply_to_message:
        src = msg.reply_to_message
        text = (src.text or src.caption or "").strip()
    if not text:
        await msg.reply_text(
            "🎭 <b>Font Styles</b>\n\n"
            f"{len(STYLES)} fancy Unicode styles for your text.\n\n"
            "Try: <code>/style Hello World</code>\n"
            "Or reply to a message with <code>/style</code>.\n\n"
            "Tap a style, then tap the result to copy it.",
            parse_mode="HTML")
        return
    if len(text) > MAX_TEXT:
        text = text[:MAX_TEXT]
    _prune()
    reply = await msg.reply_text(
        "🎭 <b>Font Styles</b>\n\n"
        f"{_copyable(text)}\n"
        "Tap a style below — then tap the result to copy it 👇",
        parse_mode="HTML", reply_markup=_style_keyboard(0))
    _SESSIONS[(reply.chat_id, reply.message_id)] = {
        "text": text, "page": 0, "at": time.time(),
        "owner": update.effective_user.id if update.effective_user
        else None}


async def style_callback(update, context):
    q = update.callback_query
    data = q.data or ""
    key = (update.effective_chat.id,
           q.message.message_id if q.message else None)
    _prune()
    session = _SESSIONS.get(key)
    if session is not None:
        session["at"] = time.time()
    if session is not None and session.get("owner") is not None \
            and q.from_user.id != session["owner"]:
        # Group: only /style caller controls picker.
        await q.answer("This style menu belongs to someone else 🙂",
                       show_alert=True)
        return
    if data == "sty:close":
        _SESSIONS.pop(key, None)
        try:
            await q.message.delete()
        except Exception:
            try:
                await q.edit_message_text("🎭 Closed. /style to "
                                          "open again.")
            except Exception:
                pass
        await q.answer()
        return
    if session is None:
        await q.answer("This style menu expired — run /style again 🙂",
                       show_alert=True)
        return
    if data.startswith("sty:pg:"):
        try:
            page = int(data.split(":")[2])
        except Exception:
            page = 0
        total = (len(STYLES) + PER_PAGE - 1) // PER_PAGE
        if not 0 <= page < total:
            await q.answer()
            return
        session["page"] = page
        try:
            await q.edit_message_reply_markup(
                reply_markup=_style_keyboard(page))
        except Exception:
            pass
        await q.answer()
        return
    if data.startswith("sty:s:"):
        try:
            idx = int(data.split(":")[2])
            if not 0 <= idx < len(STYLES):
                raise IndexError(idx)
            _key, _name, fn = STYLES[idx]
        except Exception:
            await q.answer()
            return
        styled = fn(session["text"])
        if len(styled) > 4000:
            styled = styled[:4000]
        try:
            await q.edit_message_text(
                _copyable(styled), parse_mode="HTML",
                reply_markup=_style_keyboard(session.get("page", 0)))
        except Exception:
            pass
        await q.answer()
        return
    await q.answer()


def register(app):
    app.add_handler(CommandHandler(["style", "fancy"], style_cmd))
    app.add_handler(CallbackQueryHandler(style_callback, pattern="^sty:"))
