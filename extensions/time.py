import asyncio
import calendar as _cal
import html
import io
import math
import threading
import time as _time
from datetime import date as _date
from functools import lru_cache
from datetime import datetime
from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, InputMediaPhoto
from telegram.error import TimedOut
from telegram.ext import CallbackQueryHandler, CommandHandler

from extensions.common import PersistedDict

# Pillow/requests optional: without them extension must still load + answer
# text/calendar (top-level PIL import used to kill it on phone).
try:
    import requests
except Exception:  # pragma: no cover
    requests = None
try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover
    Image = ImageDraw = ImageFont = None

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

COUNTRIES = {
    "AD": ("Andorra", "Europe/Andorra", 1),
    "AE": ("United Arab Emirates", "Asia/Dubai", 1),
    "AF": ("Afghanistan", "Asia/Kabul", 1),
    "AG": ("Antigua and Barbuda", "America/Antigua", 1),
    "AI": ("Anguilla", "America/Anguilla", 1),
    "AL": ("Albania", "Europe/Tirane", 1),
    "AM": ("Armenia", "Asia/Yerevan", 1),
    "AO": ("Angola", "Africa/Luanda", 1),
    "AQ": ("Antarctica", "Antarctica/McMurdo", 10),
    "AR": ("Argentina", "America/Argentina/Buenos_Aires", 12),
    "AS": ("American Samoa", "Pacific/Pago_Pago", 1),
    "AT": ("Austria", "Europe/Vienna", 1),
    "AU": ("Australia", "Australia/Sydney", 12),
    "AW": ("Aruba", "America/Aruba", 1),
    "AX": ("Åland Islands", "Europe/Mariehamn", 1),
    "AZ": ("Azerbaijan", "Asia/Baku", 1),
    "BA": ("Bosnia and Herzegovina", "Europe/Sarajevo", 1),
    "BB": ("Barbados", "America/Barbados", 1),
    "BD": ("Bangladesh", "Asia/Dhaka", 1),
    "BE": ("Belgium", "Europe/Brussels", 1),
    "BF": ("Burkina Faso", "Africa/Ouagadougou", 1),
    "BG": ("Bulgaria", "Europe/Sofia", 1),
    "BH": ("Bahrain", "Asia/Bahrain", 1),
    "BI": ("Burundi", "Africa/Bujumbura", 1),
    "BJ": ("Benin", "Africa/Porto-Novo", 1),
    "BL": ("Saint Barthélemy", "America/St_Barthelemy", 1),
    "BM": ("Bermuda", "Atlantic/Bermuda", 1),
    "BN": ("Brunei", "Asia/Brunei", 1),
    "BO": ("Bolivia", "America/La_Paz", 1),
    "BQ": ("Bonaire, Sint Eustatius and Saba", "America/Kralendijk", 1),
    "BR": ("Brazil", "America/Sao_Paulo", 16),
    "BS": ("Bahamas", "America/Nassau", 1),
    "BT": ("Bhutan", "Asia/Thimphu", 1),
    "BW": ("Botswana", "Africa/Gaborone", 1),
    "BY": ("Belarus", "Europe/Minsk", 1),
    "BZ": ("Belize", "America/Belize", 1),
    "CA": ("Canada", "America/Toronto", 23),
    "CC": ("Cocos (Keeling) Islands", "Indian/Cocos", 1),
    "CD": ("DR Congo", "Africa/Kinshasa", 2),
    "CF": ("Central African Republic", "Africa/Bangui", 1),
    "CG": ("Congo", "Africa/Brazzaville", 1),
    "CH": ("Switzerland", "Europe/Zurich", 1),
    "CI": ("Ivory Coast", "Africa/Abidjan", 1),
    "CK": ("Cook Islands", "Pacific/Rarotonga", 1),
    "CL": ("Chile", "America/Santiago", 4),
    "CM": ("Cameroon", "Africa/Douala", 1),
    "CN": ("China", "Asia/Shanghai", 2),
    "CO": ("Colombia", "America/Bogota", 1),
    "CR": ("Costa Rica", "America/Costa_Rica", 1),
    "CU": ("Cuba", "America/Havana", 1),
    "CV": ("Cabo Verde", "Atlantic/Cape_Verde", 1),
    "CW": ("Curaçao", "America/Curacao", 1),
    "CX": ("Christmas Island", "Indian/Christmas", 1),
    "CY": ("Cyprus", "Asia/Nicosia", 2),
    "CZ": ("Czechia", "Europe/Prague", 1),
    "DE": ("Germany", "Europe/Berlin", 2),
    "DJ": ("Djibouti", "Africa/Djibouti", 1),
    "DK": ("Denmark", "Europe/Copenhagen", 1),
    "DM": ("Dominica", "America/Dominica", 1),
    "DO": ("Dominican Republic", "America/Santo_Domingo", 1),
    "DZ": ("Algeria", "Africa/Algiers", 1),
    "EC": ("Ecuador", "America/Guayaquil", 2),
    "EE": ("Estonia", "Europe/Tallinn", 1),
    "EG": ("Egypt", "Africa/Cairo", 1),
    "EH": ("Western Sahara", "Africa/El_Aaiun", 1),
    "ER": ("Eritrea", "Africa/Asmara", 1),
    "ES": ("Spain", "Europe/Madrid", 3),
    "ET": ("Ethiopia", "Africa/Addis_Ababa", 1),
    "FI": ("Finland", "Europe/Helsinki", 1),
    "FJ": ("Fiji", "Pacific/Fiji", 1),
    "FK": ("Falkland Islands (Malvinas)", "Atlantic/Stanley", 1),
    "FM": ("Micronesia, Federated States of", "Pacific/Chuuk", 3),
    "FO": ("Faroe Islands", "Atlantic/Faroe", 1),
    "FR": ("France", "Europe/Paris", 1),
    "GA": ("Gabon", "Africa/Libreville", 1),
    "GB": ("United Kingdom", "Europe/London", 1),
    "GD": ("Grenada", "America/Grenada", 1),
    "GE": ("Georgia", "Asia/Tbilisi", 1),
    "GF": ("French Guiana", "America/Cayenne", 1),
    "GG": ("Guernsey", "Europe/Guernsey", 1),
    "GH": ("Ghana", "Africa/Accra", 1),
    "GI": ("Gibraltar", "Europe/Gibraltar", 1),
    "GL": ("Greenland", "America/Nuuk", 4),
    "GM": ("Gambia", "Africa/Banjul", 1),
    "GN": ("Guinea", "Africa/Conakry", 1),
    "GP": ("Guadeloupe", "America/Guadeloupe", 1),
    "GQ": ("Equatorial Guinea", "Africa/Malabo", 1),
    "GR": ("Greece", "Europe/Athens", 1),
    "GS": ("South Georgia and the South Sandwich Islands", "Atlantic/South_Georgia", 1),
    "GT": ("Guatemala", "America/Guatemala", 1),
    "GU": ("Guam", "Pacific/Guam", 1),
    "GW": ("Guinea-Bissau", "Africa/Bissau", 1),
    "GY": ("Guyana", "America/Guyana", 1),
    "HK": ("Hong Kong", "Asia/Hong_Kong", 1),
    "HN": ("Honduras", "America/Tegucigalpa", 1),
    "HR": ("Croatia", "Europe/Zagreb", 1),
    "HT": ("Haiti", "America/Port-au-Prince", 1),
    "HU": ("Hungary", "Europe/Budapest", 1),
    "ID": ("Indonesia", "Asia/Jakarta", 4),
    "IE": ("Ireland", "Europe/Dublin", 1),
    "IL": ("Israel", "Asia/Jerusalem", 1),
    "IM": ("Isle of Man", "Europe/Isle_of_Man", 1),
    "IN": ("India", "Asia/Kolkata", 1),
    "IO": ("British Indian Ocean Territory", "Indian/Chagos", 1),
    "IQ": ("Iraq", "Asia/Baghdad", 1),
    "IR": ("Iran", "Asia/Tehran", 1),
    "IS": ("Iceland", "Atlantic/Reykjavik", 1),
    "IT": ("Italy", "Europe/Rome", 1),
    "JE": ("Jersey", "Europe/Jersey", 1),
    "JM": ("Jamaica", "America/Jamaica", 1),
    "JO": ("Jordan", "Asia/Amman", 1),
    "JP": ("Japan", "Asia/Tokyo", 1),
    "KE": ("Kenya", "Africa/Nairobi", 1),
    "KG": ("Kyrgyzstan", "Asia/Bishkek", 1),
    "KH": ("Cambodia", "Asia/Phnom_Penh", 1),
    "KI": ("Kiribati", "Pacific/Tarawa", 3),
    "KM": ("Comoros", "Indian/Comoro", 1),
    "KN": ("Saint Kitts and Nevis", "America/St_Kitts", 1),
    "KP": ("North Korea", "Asia/Pyongyang", 1),
    "KR": ("South Korea", "Asia/Seoul", 1),
    "KW": ("Kuwait", "Asia/Kuwait", 1),
    "KY": ("Cayman Islands", "America/Cayman", 1),
    "KZ": ("Kazakhstan", "Asia/Almaty", 7),
    "LA": ("Laos", "Asia/Vientiane", 1),
    "LB": ("Lebanon", "Asia/Beirut", 1),
    "LC": ("Saint Lucia", "America/St_Lucia", 1),
    "LI": ("Liechtenstein", "Europe/Vaduz", 1),
    "LK": ("Sri Lanka", "Asia/Colombo", 1),
    "LR": ("Liberia", "Africa/Monrovia", 1),
    "LS": ("Lesotho", "Africa/Maseru", 1),
    "LT": ("Lithuania", "Europe/Vilnius", 1),
    "LU": ("Luxembourg", "Europe/Luxembourg", 1),
    "LV": ("Latvia", "Europe/Riga", 1),
    "LY": ("Libya", "Africa/Tripoli", 1),
    "MA": ("Morocco", "Africa/Casablanca", 1),
    "MC": ("Monaco", "Europe/Monaco", 1),
    "MD": ("Moldova", "Europe/Chisinau", 1),
    "ME": ("Montenegro", "Europe/Podgorica", 1),
    "MF": ("Saint Martin (French part)", "America/Marigot", 1),
    "MG": ("Madagascar", "Indian/Antananarivo", 1),
    "MH": ("Marshall Islands", "Pacific/Majuro", 2),
    "MK": ("North Macedonia", "Europe/Skopje", 1),
    "ML": ("Mali", "Africa/Bamako", 1),
    "MM": ("Myanmar", "Asia/Yangon", 1),
    "MN": ("Mongolia", "Asia/Ulaanbaatar", 2),
    "MO": ("Macao", "Asia/Macau", 1),
    "MP": ("Northern Mariana Islands", "Pacific/Saipan", 1),
    "MQ": ("Martinique", "America/Martinique", 1),
    "MR": ("Mauritania", "Africa/Nouakchott", 1),
    "MS": ("Montserrat", "America/Montserrat", 1),
    "MT": ("Malta", "Europe/Malta", 1),
    "MU": ("Mauritius", "Indian/Mauritius", 1),
    "MV": ("Maldives", "Indian/Maldives", 1),
    "MW": ("Malawi", "Africa/Blantyre", 1),
    "MX": ("Mexico", "America/Mexico_City", 12),
    "MY": ("Malaysia", "Asia/Kuala_Lumpur", 2),
    "MZ": ("Mozambique", "Africa/Maputo", 1),
    "NA": ("Namibia", "Africa/Windhoek", 1),
    "NC": ("New Caledonia", "Pacific/Noumea", 1),
    "NE": ("Niger", "Africa/Niamey", 1),
    "NF": ("Norfolk Island", "Pacific/Norfolk", 1),
    "NG": ("Nigeria", "Africa/Lagos", 1),
    "NI": ("Nicaragua", "America/Managua", 1),
    "NL": ("Netherlands", "Europe/Amsterdam", 1),
    "NO": ("Norway", "Europe/Oslo", 1),
    "NP": ("Nepal", "Asia/Kathmandu", 1),
    "NR": ("Nauru", "Pacific/Nauru", 1),
    "NU": ("Niue", "Pacific/Niue", 1),
    "NZ": ("New Zealand", "Pacific/Auckland", 2),
    "OM": ("Oman", "Asia/Muscat", 1),
    "PA": ("Panama", "America/Panama", 1),
    "PE": ("Peru", "America/Lima", 1),
    "PF": ("French Polynesia", "Pacific/Tahiti", 3),
    "PG": ("Papua New Guinea", "Pacific/Port_Moresby", 2),
    "PH": ("Philippines", "Asia/Manila", 1),
    "PK": ("Pakistan", "Asia/Karachi", 1),
    "PL": ("Poland", "Europe/Warsaw", 1),
    "PM": ("Saint Pierre and Miquelon", "America/Miquelon", 1),
    "PN": ("Pitcairn", "Pacific/Pitcairn", 1),
    "PR": ("Puerto Rico", "America/Puerto_Rico", 1),
    "PS": ("Palestine", "Asia/Gaza", 2),
    "PT": ("Portugal", "Europe/Lisbon", 3),
    "PW": ("Palau", "Pacific/Palau", 1),
    "PY": ("Paraguay", "America/Asuncion", 1),
    "QA": ("Qatar", "Asia/Qatar", 1),
    "RE": ("Réunion", "Indian/Reunion", 1),
    "RO": ("Romania", "Europe/Bucharest", 1),
    "RS": ("Serbia", "Europe/Belgrade", 1),
    "RU": ("Russia", "Europe/Moscow", 26),
    "RW": ("Rwanda", "Africa/Kigali", 1),
    "SA": ("Saudi Arabia", "Asia/Riyadh", 1),
    "SB": ("Solomon Islands", "Pacific/Guadalcanal", 1),
    "SC": ("Seychelles", "Indian/Mahe", 1),
    "SD": ("Sudan", "Africa/Khartoum", 1),
    "SE": ("Sweden", "Europe/Stockholm", 1),
    "SG": ("Singapore", "Asia/Singapore", 1),
    "SH": ("Saint Helena, Ascension and Tristan da Cunha", "Atlantic/St_Helena", 1),
    "SI": ("Slovenia", "Europe/Ljubljana", 1),
    "SJ": ("Svalbard and Jan Mayen", "Arctic/Longyearbyen", 1),
    "SK": ("Slovakia", "Europe/Bratislava", 1),
    "SL": ("Sierra Leone", "Africa/Freetown", 1),
    "SM": ("San Marino", "Europe/San_Marino", 1),
    "SN": ("Senegal", "Africa/Dakar", 1),
    "SO": ("Somalia", "Africa/Mogadishu", 1),
    "SR": ("Suriname", "America/Paramaribo", 1),
    "SS": ("South Sudan", "Africa/Juba", 1),
    "ST": ("Sao Tome and Principe", "Africa/Sao_Tome", 1),
    "SV": ("El Salvador", "America/El_Salvador", 1),
    "SX": ("Sint Maarten (Dutch part)", "America/Lower_Princes", 1),
    "SY": ("Syria", "Asia/Damascus", 1),
    "SZ": ("Eswatini", "Africa/Mbabane", 1),
    "TC": ("Turks and Caicos Islands", "America/Grand_Turk", 1),
    "TD": ("Chad", "Africa/Ndjamena", 1),
    "TF": ("French Southern Territories", "Indian/Kerguelen", 1),
    "TG": ("Togo", "Africa/Lome", 1),
    "TH": ("Thailand", "Asia/Bangkok", 1),
    "TJ": ("Tajikistan", "Asia/Dushanbe", 1),
    "TK": ("Tokelau", "Pacific/Fakaofo", 1),
    "TL": ("Timor-Leste", "Asia/Dili", 1),
    "TM": ("Turkmenistan", "Asia/Ashgabat", 1),
    "TN": ("Tunisia", "Africa/Tunis", 1),
    "TO": ("Tonga", "Pacific/Tongatapu", 1),
    "TR": ("Türkiye", "Europe/Istanbul", 1),
    "TT": ("Trinidad and Tobago", "America/Port_of_Spain", 1),
    "TV": ("Tuvalu", "Pacific/Funafuti", 1),
    "TW": ("Taiwan", "Asia/Taipei", 1),
    "TZ": ("Tanzania", "Africa/Dar_es_Salaam", 1),
    "UA": ("Ukraine", "Europe/Simferopol", 2),
    "UG": ("Uganda", "Africa/Kampala", 1),
    "UM": ("United States Minor Outlying Islands", "Pacific/Midway", 2),
    "US": ("United States", "America/New_York", 29),
    "UY": ("Uruguay", "America/Montevideo", 1),
    "UZ": ("Uzbekistan", "Asia/Tashkent", 2),
    "VA": ("Vatican City", "Europe/Vatican", 1),
    "VC": ("Saint Vincent and the Grenadines", "America/St_Vincent", 1),
    "VE": ("Venezuela", "America/Caracas", 1),
    "VG": ("Virgin Islands, British", "America/Tortola", 1),
    "VI": ("Virgin Islands, U.S.", "America/St_Thomas", 1),
    "VN": ("Vietnam", "Asia/Ho_Chi_Minh", 1),
    "VU": ("Vanuatu", "Pacific/Efate", 1),
    "WF": ("Wallis and Futuna", "Pacific/Wallis", 1),
    "WS": ("Samoa", "Pacific/Apia", 1),
    "YE": ("Yemen", "Asia/Aden", 1),
    "YT": ("Mayotte", "Indian/Mayotte", 1),
    "ZA": ("South Africa", "Africa/Johannesburg", 1),
    "ZM": ("Zambia", "Africa/Lusaka", 1),
    "ZW": ("Zimbabwe", "Africa/Harare", 1),
}

FLAG_DIR = Path(__file__).resolve().parent.parent / "flags"
BOT_FONTS = Path(__file__).resolve().parent.parent / "fonts"
_SESSIONS = PersistedDict("time_sessions.json")
_FAVS = PersistedDict("time_favs.json")
POPULAR = ["BD", "IN", "AE", "SA", "GB", "US", "JP", "AU", "SG", "MY"]

WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"]


# Button colours (Bot API 9.4 `style` field, PTB 22.7+).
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


def _flag_emoji(code):
    return "".join(chr(0x1F1E6 + ord(c) - 65) for c in code.upper())


def _utc_offset_str(dt):
    off = dt.utcoffset()
    if off is None:
        return "UTC"
    secs = int(off.total_seconds())
    sign = "+" if secs >= 0 else "-"
    secs = abs(secs)
    return f"UTC{sign}{secs // 3600:02d}:{secs % 3600 // 60:02d}"


def _now_in(tz_name):
    if ZoneInfo is None:
        return None
    try:
        return datetime.now(ZoneInfo(tz_name))
    except Exception:
        return None


def _is_daytime(dt):
    return 6 <= dt.hour < 18


_FLAG_CACHE = {}
_FLAG_LOCK = threading.Lock()


def _flag_image(code):
    if Image is None:
        return None
    code = code.lower()
    with _FLAG_LOCK:
        if code in _FLAG_CACHE:
            cached = _FLAG_CACHE[code]
            return cached.copy() if cached is not None else None
    FLAG_DIR.mkdir(parents=True, exist_ok=True)
    path = FLAG_DIR / f"{code}.png"
    img = None
    if path.exists():
        try:
            img = Image.open(path).convert("RGBA")
        except Exception:
            img = None
    if img is None:
        try:
            if requests is not None:
                r = requests.get(
                    f"https://flagcdn.com/w160/{code}.png",
                    timeout=15)
                if r.status_code == 200 \
                        and len(r.content) <= 300 * 1024 \
                        and r.content[:8] == b"\x89PNG\r\n\x1a\n":
                    tmp = path.with_suffix(".tmp")
                    tmp.write_bytes(r.content)
                    tmp.replace(path)
                    img = Image.open(
                        io.BytesIO(r.content)).convert("RGBA")
        except Exception:
            img = None
    with _FLAG_LOCK:
        if len(_FLAG_CACHE) >= 60:
            _FLAG_CACHE.clear()
        _FLAG_CACHE[code] = img.copy() if img is not None else None
    return img


_FONT_DIRS = [
    BOT_FONTS,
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


@lru_cache(maxsize=64)
def _font(size, bold=True):
    if ImageFont is None:
        return None
    for d in _FONT_DIRS:
        for name in _FONT_FILES[bold]:
            p = d / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
    return ImageFont.load_default()


BG = (14, 26, 43)
BORDER = (30, 58, 92)
WHITE = (255, 255, 255)
MUTED = (138, 155, 176)
ACCENT = (245, 166, 35)
LAVENDER = (214, 222, 255)
FACE = (22, 40, 63)


def _text_size(draw, text, font):
    b = draw.textbbox((0, 0), text, font=font)
    return b[2] - b[0], b[3] - b[1]


def _draw_clock(draw, cx, cy, r, now):
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=FACE)
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=ACCENT, width=6)
    for i in range(60):
        ang = math.radians(i * 6)
        hour = i % 5 == 0
        r1 = r - (16 if hour else 10)
        r2 = r - 6
        w = 3 if hour else 1
        col = WHITE if hour else (120, 135, 155)
        draw.line([cx + r1 * math.sin(ang), cy - r1 * math.cos(ang),
                   cx + r2 * math.sin(ang), cy - r2 * math.cos(ang)],
                  fill=col, width=w)
    fnum = _font(28, bold=True)
    for label, ang in (("12", 0), ("3", 90), ("6", 180), ("9", 270)):
        rad = math.radians(ang)
        x = cx + (r - 34) * math.sin(rad)
        y = cy - (r - 34) * math.cos(rad)
        w, h = _text_size(draw, label, fnum)
        draw.text((x - w / 2, y - h / 2), label, font=fnum, fill=WHITE)
    hour_ang = math.radians(((now.hour % 12) + now.minute / 60.0) * 30)
    min_ang = math.radians((now.minute + now.second / 60.0) * 6)
    draw.line([cx, cy, cx + 55 * math.sin(hour_ang), cy - 55 * math.cos(hour_ang)],
              fill=ACCENT, width=9)
    draw.line([cx, cy, cx + 84 * math.sin(min_ang), cy - 84 * math.cos(min_ang)],
              fill=WHITE, width=6)
    draw.ellipse([cx - 8, cy - 8, cx + 8, cy + 8], fill=ACCENT)


def _render_card(code, name, tz_name, now):
    if Image is None:
        return None
    img = Image.new("RGB", (900, 520), BG)
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle([0, 0, 899, 519], radius=28, outline=BORDER, width=2)
    flag = _flag_image(code)
    if flag is not None:
        flag.thumbnail((64, 43))
        img.paste(flag, (36, 36), flag)
    else:
        draw.rounded_rectangle([36, 36, 100, 79], radius=8, fill=(30, 58, 92))
        f = _font(22, bold=True)
        draw.text((68, 57), code.upper(), font=f, fill=WHITE, anchor="mm")
    # country + timezone (shrink long names so they never hit the clock)
    name_size = 44
    while name_size > 24:
        w, _ = _text_size(draw, name, _font(name_size, bold=True))
        if w <= 460:
            break
        name_size -= 4
    draw.text((116, 28), name, font=_font(name_size, bold=True),
              fill=LAVENDER)
    draw.text((116, 82), f"{tz_name} · {_utc_offset_str(now)}",
              font=_font(22), fill=MUTED)
    t12 = now.strftime("%I:%M")
    ampm = now.strftime("%p")
    fbig = _font(110, bold=True)
    w, _ = _text_size(draw, t12, fbig)
    draw.text((36, 165), t12, font=fbig, fill=WHITE)
    draw.text((36 + w + 14, 215), ampm, font=_font(44, bold=True), fill=ACCENT)
    sub = (f"24-hour {now.strftime('%H:%M')} · "
           f"Week {now.isocalendar()[1]} · Day {now.timetuple().tm_yday}")
    draw.text((36, 300), sub, font=_font(20), fill=MUTED)
    draw.ellipse([36, 368, 100, 432], fill=ACCENT)
    fday = _font(36, bold=True)
    draw.text((68, 400), str(now.day), font=fday, fill=WHITE, anchor="mm")
    draw.text((116, 382), now.strftime("%d %b, %Y"),
              font=_font(28, bold=True), fill=WHITE)
    draw.text((116, 418), now.strftime("%A"), font=_font(22), fill=MUTED)
    _draw_clock(draw, 700, 250, 115, now)
    day = _is_daytime(now)
    badge = "☀ DAYTIME" if day else "☾ NIGHTTIME"
    fb = _font(22, bold=True)
    bw, bh = _text_size(draw, badge, fb)
    bx0, by0 = 700 - bw // 2 - 18, 388
    bx1, by1 = 700 + bw // 2 + 18, 388 + bh + 20
    fill = ACCENT if day else (30, 58, 92)
    fg = (14, 26, 43) if day else (214, 222, 255)
    draw.rounded_rectangle([bx0, by0, bx1, by1], radius=(by1 - by0) // 2,
                           fill=fill)
    draw.text((700, (by0 + by1) // 2), badge, font=fb, fill=fg, anchor="mm")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    buf.seek(0)
    return buf


def _calendar_keyboard(code, name, tz_name, now, year, month, selected):
    flag = _flag_emoji(code)
    t12 = now.strftime("%I:%M %p")
    if isinstance(selected, str):
        try:
            selected = _date.fromisoformat(selected)
        except ValueError:
            selected = None
    shown = selected or now
    dstr = shown.strftime("%d %b, %Y")
    rows = []
    rows.append([
        _btn(f"{flag} {code.upper()} | {t12}", f"time:ref:{code.lower()}"),
        _btn(dstr, f"time:date:{code.lower()}:{shown.strftime('%Y-%m-%d')}"),
    ])
    month_name = datetime(year, month, 1).strftime("%B %Y")
    prev_y, prev_m = (year - 1, 12) if month == 1 else (year, month - 1)
    next_y, next_m = (year + 1, 1) if month == 12 else (year, month + 1)
    rows.append([
        _btn("«", f"time:nav:{code.lower()}:{prev_y}-{prev_m:02d}"),
        _btn(month_name, f"time:mon:{code.lower()}:{year}-{month:02d}",
             style="primary"),
        _btn("»", f"time:nav:{code.lower()}:{next_y}-{next_m:02d}"),
    ])
    today_wd = now.weekday()  # Monday=0
    head = []
    for i, wd in enumerate(WEEKDAYS):
        style = "success" if i == today_wd else None
        head.append(_btn(wd, "time:noop", style=style))
    rows.append(head)
    weeks = _cal.Calendar(firstweekday=0).monthdayscalendar(year, month)
    today = (now.day if (year, month) == (now.year, now.month) else None)
    for week in weeks:
        row = []
        for d in week:
            if d == 0:
                row.append(_btn(" ", "time:noop"))
            else:
                style = None
                if selected and (selected.year, selected.month, selected.day) == (year, month, d):
                    style = "success"
                elif today is not None and d == today and selected is None:
                    style = "success"
                row.append(_btn(str(d),
                                f"time:day:{code.lower()}:{year}-{month:02d}-{d:02d}",
                                style=style))
        rows.append(row)
    rows.append([_btn("⭐ Pin / unpin favorite", f"time:fav:{code.lower()}",
                      style="primary")])
    return InlineKeyboardMarkup(rows)


def _dhaka_diff(now):
    dhaka = _now_in("Asia/Dhaka")
    if dhaka is None or now.utcoffset() is None:
        return ""
    mins = int((now.utcoffset() - dhaka.utcoffset()).total_seconds() // 60)
    if not mins:
        return "🇧🇩 Dhaka-র সমান সময়"
    sign = "+" if mins > 0 else "-"
    mins = abs(mins)
    return f"🇧🇩 Dhaka থেকে {sign}{mins // 60}h{mins % 60:02d}m"


def _info_text(code, name, tz_name, now, count):
    noun = "time zone" if count == 1 else "time zones"
    city = tz_name.split("/")[-1].replace("_", " ")
    return (
        f"{_flag_emoji(code)} <b>{html.escape(city)}, {html.escape(name)}</b>\n\n"
        f"{'☀️ Day' if _is_daytime(now) else '🌙 Night'} · "
        f"Time: <code>{now.strftime('%I:%M:%S %p')}</code> "
        f"(<code>{now.strftime('%H:%M')}</code>)\n"
        f"Date: <code>{now.strftime('%A, %d %B %Y')}</code>\n"
        f"Zone: <code>{html.escape(tz_name)}</code> "
        f"(<code>{_utc_offset_str(now)}</code>)\n"
        f"{_dhaka_diff(now)}\n\n"
        f"<i>This country has {count} {noun}. Tap the time above "
        f"to refresh, « » to change month, ⭐ to pin favorite.</i>")


def _search(query):
    q = query.strip().lower()
    if not q:
        return []
    exact, hits = [], []
    for code, (name, tz_name, count) in COUNTRIES.items():
        city = tz_name.split("/")[-1].replace("_", " ").lower()
        hay = f"{name.lower()} {city} {code.lower()}"
        if q in (code.lower(), name.lower(), city):
            exact.append(code)
        elif q in hay:
            hits.append(code)
    return exact + hits


def _fav_codes(chat_id):
    raw = _FAVS.get(str(chat_id), [])
    if not isinstance(raw, list):
        return []
    return [c for c in raw if isinstance(c, str) and c in COUNTRIES]


def _line(code):
    name, tz_name, _ = COUNTRIES[code]
    now = _now_in(tz_name)
    city = tz_name.split("/")[-1].replace("_", " ")
    if now is None:
        return f"{_flag_emoji(code)} {city}, {name}"
    icon = "☀️" if _is_daytime(now) else "🌙"
    return (f"{_flag_emoji(code)} <b>{html.escape(city)}</b>, {html.escape(name)} — "
            f"<code>{now.strftime('%I:%M %p')}</code> {icon} · "
            f"{now.strftime('%a %d %b')} · {_utc_offset_str(now)}")


def _prune_sessions():
    cutoff = _time.time() - 86400
    changed = False
    for key, v in list(_SESSIONS.items()):
        at = v.get("at") if isinstance(v, dict) else None
        if not isinstance(at, (int, float)) or at < cutoff:
            dict.pop(_SESSIONS, key, None)
            changed = True
    while len(_SESSIONS) > 200:
        dict.pop(_SESSIONS, next(iter(_SESSIONS)), None)
        changed = True
    if changed:
        _SESSIONS.save()


async def _send_card_photo(msg, card):
    for attempt in range(2):
        try:
            card.seek(0)
            return await msg.reply_photo(
                card, read_timeout=120, write_timeout=300,
                connect_timeout=30, pool_timeout=30)
        except TimedOut:
            if attempt == 1:
                return None
            continue
        except Exception:
            return None
    return None


async def _send_country(msg, code):
    entry = COUNTRIES.get(code.upper())
    if entry is None:
        return False
    name, tz_name, count = entry
    now = _now_in(tz_name)
    if now is None:
        await msg.reply_text(
            "❌ Timezone data is missing on this device. "
            "In Termux run:\n<code>pkg install tzdata</code>\n"
            "then restart the bot and try again.",
            parse_mode="HTML")
        return True
    card = await asyncio.to_thread(_render_card, code, name, tz_name, now)
    photo = await _send_card_photo(msg, card) if card is not None else None
    kb = _calendar_keyboard(code, name, tz_name, now,
                            now.year, now.month, None)
    info = _info_text(code, name, tz_name, now, count)
    if card is None:
        info += ("\n\n<i>Clock card needs Pillow — run the bot from "
                 "Termux: pkg install python-pillow</i>")
    text = await msg.reply_text(info, parse_mode="HTML", reply_markup=kb)
    _prune_sessions()
    _SESSIONS[(text.chat_id, text.message_id)] = {
        "code": code.lower(), "year": now.year, "month": now.month,
        "selected": None,
        "photo_id": photo.message_id if photo else None,
        "at": _time.time()}
    return True


async def time_cmd(update, context):
    msg = update.effective_message
    if msg is None:
        return
    query = " ".join(context.args).strip() if context.args else ""
    if not query and msg.reply_to_message:
        src = msg.reply_to_message
        query = (src.text or src.caption or "").strip()
    query = query.strip(".,;:!?()[]{}<>\"'")
    chat_id = update.effective_user.id if update.effective_user else 0
    if query.lower() in ("fav", "favs", "favorites", "favourite", "⭐"):
        favs = _fav_codes(chat_id)
        if not favs:
            await msg.reply_text(
                "⭐ এখনো favorite নাই। <code>/time Japan</code> দিয়ে "
                "⭐ Pin চাপলেই এখানে থাকবে, bot off হলেও মনে থাকবে 🧠",
                parse_mode="HTML")
            return
        rows = [[_btn(f"{_flag_emoji(c)} {COUNTRIES[c][0]}",
                      f"time:show:{c.lower()}")] for c in favs]
        await msg.reply_text(
            "⭐ <b>Your favorite times</b>\n\n" +
            "\n".join(_line(c) for c in favs),
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))
        return
    if not query:
        favs = _fav_codes(chat_id)
        codes = favs or POPULAR
        title = "⭐ Your favorites" if favs else "🌍 Popular countries"
        rows = [[_btn(f"{_flag_emoji(c)} {COUNTRIES[c][0]}",
                      f"time:show:{c.lower()}")] for c in codes]
        await msg.reply_text(
            f"🕐 <b>World Time</b> — সব দেশের সময় 🌍\n\n{title}\n" +
            "\n".join(_line(c) for c in codes) +
            "\n\n🔍 Search: <code>/time Japan</code> · "
            "<code>/time London</code> · <code>/time BD</code> · "
            "<code>/time fav</code>",
            parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))
        return
    hits = _search(query)
    if not hits:
        await msg.reply_text(
            f"❌ '<code>{html.escape(query[:100])}</code>' পাওয়া যায়নি। "
            "Country/city নাম বা code লিখো — যেমন "
            "<code>/time Japan</code>, <code>/time London</code>, "
            "<code>/time BD</code>.",
            parse_mode="HTML")
        return
    _exact = query.lower() in (
        COUNTRIES[hits[0]][0].lower(),
        COUNTRIES[hits[0]][1].split("/")[-1]
        .replace("_", " ").lower()) if hits else False
    if len(hits) == 1 or _exact or query.upper() in COUNTRIES:
        await _send_country(msg, query.upper() if query.upper() in COUNTRIES
                            else hits[0])
        return
    rows = [[_btn(f"{_flag_emoji(c)} {COUNTRIES[c][0]}",
                  f"time:show:{c.lower()}")] for c in hits[:8]]
    await msg.reply_text(
        f"🔍 <b>{html.escape(query[:100])}</b> — কোনটা?\n\n" +
        "\n".join(_line(c) for c in hits[:8]),
        parse_mode="HTML", reply_markup=InlineKeyboardMarkup(rows))


async def time_callback(update, context):
    q = update.callback_query
    data = q.data or ""
    if data == "time:noop":
        await q.answer()
        return
    if q is None or update.effective_chat is None:
        return
    key = (update.effective_chat.id,
           q.message.message_id if q.message else None)
    session = _SESSIONS.get(key)
    parts = data.split(":")
    if len(parts) < 3:
        await q.answer()
        return
    code = parts[2]
    entry = COUNTRIES.get(code.upper())
    if entry is None:
        await q.answer("Unknown country — run /time again 🙂",
                       show_alert=True)
        return
    name, tz_name, count = entry
    now = _now_in(tz_name)
    if now is None:
        await q.answer("Timezone data is missing.", show_alert=True)
        return
    action = parts[1]
    if action == "show":
        await q.answer()
        await _send_country(q.message, code)
        return
    if action == "fav":
        chat_id = str(update.effective_user.id
                      if update.effective_user else 0)
        favs = _fav_codes(chat_id)
        if code.upper() in favs:
            favs.remove(code.upper())
            _FAVS[chat_id] = favs
            await q.answer(f"⭐ {_flag_emoji(code)} {name} favorite থেকে সরানো হলো")
        else:
            favs.insert(0, code.upper())
            _FAVS[chat_id] = favs[:30]
            await q.answer(f"⭐ {_flag_emoji(code)} {name} favorite-এ pin হলো — /time fav")
        return
    if action == "ref":
        card_done = False
        if session is not None and session.get("photo_id"):
            try:
                card = await asyncio.to_thread(
                    _render_card, code, name, tz_name, now)
                if card is not None:
                    await context.bot.edit_message_media(
                        chat_id=key[0], message_id=session["photo_id"],
                        media=InputMediaPhoto(card))
                    card_done = True
            except Exception:
                pass  # incl. "not modified" — card already current
                card_done = True
            dict.__setitem__(session, "year", now.year)
            dict.__setitem__(session, "month", now.month)
            dict.__setitem__(session, "selected", None)
            dict.__setitem__(session, "at", _time.time())
            _SESSIONS.save()
        kb = _calendar_keyboard(code, name, tz_name, now,
                                now.year, now.month, None)
        try:
            await q.edit_message_text(
                _info_text(code, name, tz_name, now, count),
                parse_mode="HTML", reply_markup=kb)
        except Exception:
            pass  # incl. double-tap "message is not modified"
        await q.answer(
            "Refreshed" if card_done else
            "Calendar refreshed — run /time again for a new card")
        return
    if action == "nav":
        if session is None:
            await q.answer("This calendar expired — run /time again 🙂",
                           show_alert=True)
            return
        try:
            y, m = int(parts[3].split("-")[0]), int(parts[3].split("-")[1])
            if not 1 <= m <= 12 or not 1970 <= y <= 2100:
                raise ValueError
        except Exception:
            await q.answer()
            return
        dict.__setitem__(session, "year", y)
        dict.__setitem__(session, "month", m)
        dict.__setitem__(session, "at", _time.time())
        _SESSIONS.save()
        kb = _calendar_keyboard(code, name, tz_name, now, y, m,
                                session.get("selected"))
        try:
            await q.edit_message_reply_markup(reply_markup=kb)
        except Exception:
            pass
        await q.answer(datetime(y, m, 1).strftime("%B %Y"))
        return
    if action == "date":
        try:
            d = datetime.strptime(parts[3], "%Y-%m-%d").date()
            await q.answer(d.strftime("%A, %d %B %Y"), show_alert=True)
        except Exception:
            await q.answer()
        return
    if action == "mon":
        try:
            y, m = int(parts[3].split("-")[0]), int(parts[3].split("-")[1])
            await q.answer(datetime(y, m, 1).strftime("%B %Y"),
                           show_alert=True)
        except Exception:
            await q.answer()
        return
    if action == "day":
        if session is None:
            await q.answer("This calendar expired — run /time again 🙂",
                           show_alert=True)
            return
        try:
            d = datetime.strptime(parts[3], "%Y-%m-%d").date()
            if not 1970 <= d.year <= 2100:
                raise ValueError
        except Exception:
            await q.answer()
            return
        dict.__setitem__(session, "selected", d.isoformat())
        dict.__setitem__(session, "year", d.year)
        dict.__setitem__(session, "month", d.month)
        dict.__setitem__(session, "at", _time.time())
        _SESSIONS.save()
        kb = _calendar_keyboard(code, name, tz_name, now,
                                d.year, d.month, d)
        try:
            await q.edit_message_reply_markup(reply_markup=kb)
        except Exception:
            pass
        await q.answer(d.strftime("%A, %d %B %Y"))
        return
    await q.answer()


def register(app):
    app.add_handler(CommandHandler("time", time_cmd))
    app.add_handler(CallbackQueryHandler(time_callback, pattern="^time:"))
