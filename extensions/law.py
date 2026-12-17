import asyncio
import hashlib
import html
import json
import re
import time
from pathlib import Path

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import CallbackQueryHandler, CommandHandler, ContextTypes

from extensions.common import (PersistedDict, Progress,
                               save_json_state)

BASE = "https://bdlaws.minlaw.gov.bd"
_UA = {"User-Agent": "Mozilla/5.0 (Linux; Android 16) "
                     "AppleWebKit/537.36 Chrome/120 Mobile Safari/537.36"}
_DATA_FILE = Path(__file__).resolve().parent / "law_acts.json"
_CACHE_DIR = Path(__file__).resolve().parent.parent / "law_cache"

_DATA = None
_MAP_CACHE = {}
_SEARCHES = PersistedDict("law_searches.json")
_REFRESH_AT = {}

# Alias IDs verified against the official index.
ALIASES = {
    "const": 367, "constitution": 367, "sangbidhan": 367,
    "pc": 11, "penal": 11, "penalcode": 11,
    "crpc": 75, "cpc": 86,
    "evidence": 24, "ea": 24,
    "contract": 26, "sra": 36, "specific": 36, "specificrelief": 36,
    "tpa": 48, "transfer": 48,
    "limitation": 88, "la": 88,
    "registration": 90, "reg": 90,
    "barcouncil": 387, "bar": 387,
    "civilcourts": 59, "courtfees": 21, "suitsvaluation": 57,
    "stamp": 77, "ni": 46, "cheque": 46, "negotiable": 46,
    "saleofgoods": 150, "sog": 150, "partnership": 157,
    "trusts": 47, "easements": 49, "succession": 138,
    "guardians": 64,
    "mfla": 305, "muslimfamily": 305,
    "familycourts": 1444, "fc": 1444,
    "dowry": 1256, "childmarriage": 1207,
    "domesticviolence": 1063, "dv": 1063,
    "nari": 835, "narishishu": 835,
    "hindumarriage": 1105, "muslimmarriage": 476,
    "dissolution": 180, "shariat": 173,
    "children": 1119, "child": 1119,
    "companies": 788, "company": 788,
    "labour": 952, "labor": 952,
    "bankcompany": 751, "bank": 751,
    "incometax": 1429, "tax": 1429, "vat": 1106, "customs": 1476,
    "artha": 901, "artharin": 901,
    "moneylaundering": 1088, "ml": 1088,
    "arbitration": 850, "salish": 850,
    "consumer": 1014, "competition": 1098, "insurance": 1037,
    "copyright": 1452, "trademark": 1010,
    "cooperative": 876, "samabay": 876, "microcredit": 947,
    "procurement": 942, "ppa": 942,
    "cyber": 1710, "ict": 950,
    "narcotics": 1276, "madok": 1276,
    "arms": 38, "specialpowers": 462, "spa": 462,
    "acc": 914, "dudok": 914, "trafficking": 1684,
    "torture": 1133, "custodial": 1133,
    "antiterrorism": 1009, "terrorism": 1009,
    "pornography": 1091, "foodsafety": 1127,
    "environment": 791, "poribesh": 791,
    "explosives": 87, "probation": 302, "speedytrial": 896,
    "legalaid": 834, "gramadalat": 938, "rti": 1011,
    "admintribunal": 613,
    "citizenship": 242, "foreigners": 216, "passport": 445,
    "overseas": 1131, "probashi": 1131,
    "govtservice": 1271, "sarkari": 1271,
    "water": 1114, "pani": 1114,
    "landreform": 1455, "bhumi": 1455,
    "vested": 856, "arpita": 856,
    "sat": 241, "tenancy": 241, "nat": 232, "waqf": 326,
    "birthregistration": 921, "nid": 1458,
    "rpo": 424, "election": 424,
}

SHORT = {
    367: "Constitution", 11: "Penal Code", 75: "CrPC", 86: "CPC",
    24: "Evidence Act", 26: "Contract Act", 36: "Specific Relief Act",
    48: "Transfer of Property Act", 88: "Limitation Act",
    90: "Registration Act", 305: "Muslim Family Laws Ordinance",
    835: "Nari O Shishu Nirjatan Daman Ain", 952: "Labour Act",
    788: "Companies Act", 1710: "Cyber Surokkha Ain",
}

POPULAR = {
    367: ["7", "26", "31", "32", "33", "35", "39", "44", "70", "93",
          "102", "104", "116", "141"],
    11: ["34", "109", "120b", "302", "304", "307", "323", "341",
         "354", "376", "406", "420", "498a", "506"],
    75: ["154", "161", "164", "167", "173", "200", "265", "342",
         "435", "439", "497", "498", "561a"],
    86: ["9", "11", "75", "89", "94", "107", "115", "148", "149",
         "151", "152"],
    24: ["3", "6", "8", "25", "27", "30", "32", "45", "58", "101",
         "102", "114", "118", "145"],
    26: ["2", "10", "11", "13", "14", "23", "37", "56", "73", "74"],
    88: ["3", "5", "12", "18", "19", "29"],
    36: ["8", "12", "21", "42", "52", "54", "56"],
    48: ["3", "5", "41", "43", "52", "53", "54", "58", "105", "106",
         "122"],
    90: ["17", "18", "23", "32", "47", "49", "50", "77"],
    305: ["4", "5", "6", "7", "8", "9", "10", "11", "12", "13"],
    835: ["4", "7", "9", "11", "13", "27", "31", "32"],
    952: ["27", "45", "100", "115", "195", "264", "279", "307",
          "354"],
    788: ["31", "36", "76", "79", "85", "90", "99", "193"],
}

_GUIDE_ALIASES = [
    ("⚖️ Core codes",
     "const — Constitution (Articles)\n"
     "pc — Penal Code, 1860\n"
     "crpc — Code of Criminal Procedure, 1898\n"
     "cpc — Code of Civil Procedure, 1908\n"
     "evidence — Evidence Act, 1872\n"
     "contract — Contract Act, 1872\n"
     "sra — Specific Relief Act, 1877\n"
     "tpa — Transfer of Property Act, 1882\n"
     "limitation — Limitation Act, 1908\n"
     "registration — Registration Act, 1908\n"
     "barcouncil — Bar Council Order, 1972"),
    ("👨‍👩‍👧 Family",
     "mfla — Muslim Family Laws Ordinance, 1961\n"
     "familycourts — Family Courts Act, 2023\n"
     "nari — Nari O Shishu Nirjatan Daman Ain, 2000\n"
     "dowry — Dowry Prohibition Act, 2018\n"
     "childmarriage — Child Marriage Restraint Act, 2017\n"
     "domesticviolence — Domestic Violence Act, 2010\n"
     "children — Children Act, 2013"),
    ("💼 Business & money",
     "companies — Companies Act, 1994\n"
     "labour — Labour Act, 2006\n"
     "bank — Bank Company Act, 1991\n"
     "artha — Artha Rin Adalat Ain, 2003\n"
     "ni — Negotiable Instruments Act, 1881 (cheque)\n"
     "tax — Income Tax Act, 2023 · vat — VAT Act, 2012\n"
     "customs — Customs Act, 2023\n"
     "consumer — Consumer Rights Act, 2009\n"
     "copyright — Copyright Act, 2023"),
    ("🚨 Crime & special",
     "cyber — Cyber Surokkha Ain, 2026\n"
     "ict — ICT Act, 2006\n"
     "narcotics — Narcotics Control Act, 2018\n"
     "acc — Anti-Corruption Commission Act, 2004\n"
     "moneylaundering — Money Laundering Prevention Act, 2012\n"
     "arms — Arms Act, 1878 · spa — Special Powers Act, 1974\n"
     "rti — Right to Information Act, 2009"),
]


def _data():
    global _DATA
    if _DATA is None:
        try:
            raw = json.loads(_DATA_FILE.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("bad index")
            acts = raw.get("acts")
            maps = raw.get("maps")
            _DATA = {
                "acts": {k: v for k, v in acts.items()
                         if isinstance(v, dict) and v.get("n")}
                if isinstance(acts, dict) else {},
                "maps": maps if isinstance(maps, dict) else {}}
        except Exception:
            _DATA = {"acts": {}, "maps": {}}
    return _DATA


def _act(aid):
    return _data()["acts"].get(str(aid))


def _act_name(aid):
    a = _act(aid)
    return str(a["n"]) if a and a.get("n") else f"Act {aid}"


def _btn(text, data=None, url=None, style=None):
    kw = {}
    if url:
        kw["url"] = url
    else:
        kw["callback_data"] = data
    b = InlineKeyboardButton(text, **kw)
    if style:
        try:
            b.style = style
        except Exception:
            pass
    return b


def _fetch(url):
    chunks, total = [], 0
    with requests.get(url, headers=_UA, timeout=(10, 30),
                      stream=True) as r:
        from urllib.parse import urlparse
        if urlparse(r.url).hostname != "bdlaws.minlaw.gov.bd":
            raise RuntimeError("Official site redirected elsewhere.")
        r.raise_for_status()
        for chunk in r.iter_content(chunk_size=65536):
            total += len(chunk)
            if total > 12 * 1024 * 1024:
                raise RuntimeError("Official page is unexpectedly large.")
            chunks.append(chunk)
        encoding = r.encoding or "utf-8"
    return b"".join(chunks).decode(encoding, "replace")


_CACHE_MAX_FILES = 2000
_CACHE_MAX_BYTES = 50 * 1024 * 1024
_LAST_PRUNE = 0.0


def _prune_cache(keep):
    global _LAST_PRUNE
    now = time.time()
    if now - _LAST_PRUNE < 3600:
        return
    _LAST_PRUNE = now
    try:
        files = []
        for f in _CACHE_DIR.iterdir():
            try:
                st = f.stat()
            except Exception:
                continue
            if ".tmp" in f.name:
                if now - st.st_mtime > 86400:
                    f.unlink(missing_ok=True)
                continue
            if f.suffix == ".json":
                files.append((st.st_mtime, st.st_size, f))
        files.sort()
        total = sum(sz for _mt, sz, _f in files)
        excess = len(files) - _CACHE_MAX_FILES
        for _mt, sz, f in files:
            if excess <= 0 and total <= _CACHE_MAX_BYTES:
                break
            if f == keep:
                continue
            try:
                f.unlink(missing_ok=True)
                total -= sz
                excess -= 1
            except Exception:
                pass
    except Exception:
        pass


def _write_cache(path, obj):
    try:
        _CACHE_DIR.mkdir(parents=True, exist_ok=True)
        save_json_state(path, obj)
        _prune_cache(path)
    except Exception:
        pass


_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
_BN_SUFFIX = {"ক": "a", "খ": "b", "গ": "c", "ঘ": "d", "ঙ": "e",
              "চ": "f", "ছ": "g", "জ": "h", "ঝ": "i", "ঞ": "j",
              "ট": "k", "ঠ": "l", "ড": "m", "ঢ": "n", "ণ": "o",
              "ত": "p", "থ": "q", "দ": "r", "ধ": "s", "ন": "t"}


def _norm_num(raw):
    t = raw.strip().translate(_BN_DIGITS).lower()
    if t and t[-1] in _BN_SUFFIX and t[:-1].isdigit():
        t = t[:-1] + _BN_SUFFIX[t[-1]]
    return t


def _parse_section_list(aid, page):
    links = re.findall(
        r'href="/act-%d/section-(\d+)\.html"[^>]*>(.*?)</a>' % aid,
        page, flags=re.S)
    out, seen = [], set()
    for sid, txt in links:
        sid = int(sid)
        if sid in seen:
            continue
        seen.add(sid)
        t = html.unescape(re.sub(r"<[^>]+>", " ", txt))
        t = re.sub(r"\s+", " ", t).strip()
        m = re.match(r"^([0-9]+[A-Za-z]*)\s*\.\s*(.*)$", t) or \
            re.match(r"^([০-৯]+[ক-ন]?)\s*[।৷]\s*(.*)$", t)
        if m:
            out.append([_norm_num(m.group(1)), sid,
                        m.group(2).strip()])
        elif t:
            out.append(["", sid, t])
    return out


def _norm_secs(secs):
    out = []
    if isinstance(secs, list):
        for s in secs:
            if isinstance(s, (list, tuple)) and len(s) >= 3:
                try:
                    out.append([str(s[0]), int(s[1]), str(s[2])])
                except (TypeError, ValueError):
                    continue
    return out


def _cache_map(aid, secs):
    if len(_MAP_CACHE) >= 300:
        _MAP_CACHE.clear()
    _MAP_CACHE[aid] = secs
    return secs


def _get_map(aid):
    if aid in _MAP_CACHE:
        return _MAP_CACHE[aid]
    bundled = _norm_secs(_data()["maps"].get(str(aid)))
    if bundled:
        return _cache_map(aid, bundled)
    cache = _CACHE_DIR / f"map_{aid}.json"
    try:
        secs = _norm_secs(json.loads(cache.read_text(encoding="utf-8")))
        if secs:
            return _cache_map(aid, secs)
    except Exception:
        pass
    page = _fetch(f"{BASE}/act-{aid}.html")
    secs = _parse_section_list(aid, page)
    if secs:
        _write_cache(cache, secs)
    return _cache_map(aid, secs)


def _clean_text(fragment):
    t = re.sub(r"<span class='footnote'[^>]*>.*?</span></span>", "",
               fragment, flags=re.S)
    t = re.sub(r"<sup.*?</sup>", "", t, flags=re.S)
    t = re.sub(r"<br\s*/?>", "\n", t, flags=re.I)
    t = re.sub(r"</p\s*>", "\n\n", t, flags=re.I)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    t = re.sub(r"[ \t]+", " ", t)
    t = re.sub(r"\n\s*\n\s*\n+", "\n\n", t)
    return "\n".join(line.strip() for line in t.split("\n")).strip()


def _parse_section_page(page):
    def grab(pattern):
        m = re.search(pattern, page, flags=re.S)
        return _clean_text(m.group(1)) if m else ""

    heading = grab(r'class="col-sm-3 txt-head"[^>]*>(.*?)</div>')
    text = grab(r'class="col-sm-9 txt-details"[^>]*>(.*?)</div>')
    chapter_no = grab(r'class="act-chapter-no"[^>]*>(.*?)</p>')
    chapter_name = grab(r'class="act-chapter-name"[^>]*>(.*?)</p>')
    group = grab(r'class="act-section-head[^"]*"[^>]*>(.*?)</p>')
    title = grab(r"<title>(.*?)</title>")
    notes = []
    m = re.search(r'class="footnoteListAll">(.*?)</ul>', page, flags=re.S)
    if m:
        for item in re.findall(r"<li[^>]*>(.*?)</li>", m.group(1),
                               flags=re.S):
            note = _clean_text(item)
            note = re.sub(r"^\d+\s*", "", note).strip()
            if note:
                notes.append(note[:300])
    chapter = " — ".join(x for x in [chapter_no, chapter_name] if x)
    return {"heading": heading, "text": text, "chapter": chapter,
            "group": group, "notes": notes[:5], "act_title": title}


# Verify before sending: any mismatch sends the official link, never wrong law.

def _leading_number(text):
    m = re.match(r"^\[?\s*([0-9০-৯]+[A-Za-zক-ন]?)\s*[.।৷]", text)
    return _norm_num(m.group(1)) if m else ""


def _verify_section(aid, sid, data, secs):
    if not data.get("text"):
        return False, "empty"
    entry = next((s for s in (secs or []) if s[1] == sid), None)
    num = entry[0] if entry else ""
    if num:
        found = _leading_number(data["text"])
        if found and found != num:
            return False, f"number mismatch {found} != {num}"
    title = (data.get("act_title") or "").lower()
    act = _act(aid) or {}
    if title and act.get("y"):
        bn_year = str(act["y"]).translate(
            str.maketrans("0123456789", "০১২৩৪৫৬৭৮৯"))
        if str(act["y"]) not in title and bn_year not in title:
            years = re.findall(r"(1[7-9]\d\d|20[0-2]\d)", title)
            if years and str(act["y"]) not in years:
                return False, "act title mismatch"
    return True, ""


_AMEND_CACHE = {}


def _recent_amendments(aid):
    if aid in _AMEND_CACHE:
        return _AMEND_CACHE[aid]
    name = _act_name(aid)
    core = re.sub(r"\[.*?\]", "", name)
    core = re.sub(r",\s*(1[7-9]\d\d|20[0-2]\d|[০-৯]{4}).*$", "",
                  core)
    core = re.sub(r"^The\s+", "", core.strip(), flags=re.I)
    core = core.strip().lower()
    hits = []
    if len(core) >= 8:
        for _oid, a in _data()["acts"].items():
            n = str(a.get("n") or "").lower()
            if (("amendment" in n or "সংশোধন" in n)
                    and core in n and not a.get("r")
                    and (a.get("y") or 0)
                    >= time.localtime().tm_year - 1):
                hits.append((a["y"], a["n"]))
    hits.sort()
    _AMEND_CACHE[aid] = hits
    return hits


def _get_section(aid, sid, refresh=False, secs=None):
    cache = _CACHE_DIR / f"sec_{aid}_{sid}.json"
    if not refresh:
        try:
            data = json.loads(cache.read_text(encoding="utf-8"))
            ok, _reason = _verify_section(aid, sid, data, secs)
            if ok:
                return data
            cache.unlink(missing_ok=True)
        except Exception:
            pass
    page = _fetch(f"{BASE}/act-{aid}/section-{sid}.html")
    data = _parse_section_page(page)
    ok, reason = _verify_section(aid, sid, data, secs)
    if not ok:
        raise ValueError(f"verification failed: {reason}")
    data["fetched"] = time.strftime("%Y-%m-%d")
    _write_cache(cache, data)
    return data


# Official Bangla only for the Constitution; other Bangla is labelled AI translation.

_CONST_BN_ACT = 957


def _is_bangla(text):
    bn = sum(1 for c in text if "\u0980" <= c <= "\u09ff")
    return bn > 20 and bn / max(len(text), 1) > 0.15


_LANG_TOKENS = {"bn": "bn", "bangla": "bn", "bengali": "bn",
                "\u09ac\u09be\u0982\u09b2\u09be": "bn",
                "en": "en", "english": "en",
                "orig": "orig", "original": "orig"}


def _split_lang(rest):
    if not rest:
        return rest, "orig"
    token = rest[-1].strip().lower()
    lang = _LANG_TOKENS.get(token)
    if lang is None:
        return rest, "orig"
    if token in ("bn", "en", "orig") or len(rest) >= 2:
        return rest[:-1], lang
    return rest, "orig"


def _translate_section(aid, sid, data, secs, target):
    cache = _CACHE_DIR / f"tr_{aid}_{sid}_{target}.json"
    src_hash = hashlib.sha256(
        data.get("text", "").encode("utf-8", "ignore")).hexdigest()
    try:
        saved = json.loads(cache.read_text(encoding="utf-8"))
        if saved.get("src") == src_hash and \
                isinstance(saved.get("data"), dict) and \
                saved["data"].get("text"):
            return saved["data"], saved.get("official", False)
    except Exception:
        pass
    entry = next((s for s in secs if s[1] == sid), None)
    num = entry[0] if entry else ""
    if target == "bn" and aid == 367 and num:
        bn_secs = _get_map(_CONST_BN_ACT)
        bn_entry = next((s for s in bn_secs if s[0] == num), None)
        if bn_entry:
            bn_data = _get_section(_CONST_BN_ACT, bn_entry[1],
                                   secs=bn_secs)
            out = {"heading": bn_data["heading"],
                   "text": bn_data["text"],
                   "chapter": bn_data.get("chapter", ""),
                   "group": bn_data.get("group", ""),
                   "notes": []}
            _save_translation(cache, out, True, src_hash)
            return out, True
    from extensions.ai import GROQ_MODELS, _groq_key, ask_groq_models
    key = _groq_key()
    if not key:
        raise RuntimeError("no-ai-key")
    src = data["text"][:8000]
    if target == "bn":
        prompt = (
            "Translate this Bangladesh law section from English to "
            "Bangla (Bengali script).\n"
            "Rules: faithful legal translation, do NOT summarize, "
            "do NOT add any explanation. Keep the section number "
            "and sub-section numbering (1), (2), (a), (b) exactly. "
            "Keep words in [brackets] inside brackets. Use clear, "
            "easy Bangla with correct Bangladeshi legal terms "
            "(e.g. offence = অপরাধ, punished = দণ্ডিত, court = "
            "আদালত, suit = মোকদ্দমা). Output ONLY the translation."
            f"\n\n{src}")
    else:
        prompt = (
            "Translate this Bangladesh law section from Bangla to "
            "English.\n"
            "Rules: faithful legal translation, do NOT summarize, "
            "do NOT add any explanation. Keep the section number "
            "and sub-section numbering (1), (2), (a), (b) exactly. "
            "Keep words in [brackets] inside brackets. Use correct "
            "legal English. Output ONLY the translation."
            f"\n\n{src}")
    answer, _model = ask_groq_models(prompt, GROQ_MODELS, key, [])
    answer = (answer or "").strip()
    if not answer:
        raise RuntimeError("empty-translation")
    if target == "bn" and not _is_bangla(answer):
        raise RuntimeError("bad-translation")
    if target == "en" and _is_bangla(answer):
        raise RuntimeError("bad-translation")
    if not (0.25 * len(src) <= len(answer) <= 3.5 * len(src)):
        raise RuntimeError("bad-translation")
    src_num = _leading_number(src)
    if src_num and _leading_number(answer) not in (src_num, ""):
        raise RuntimeError("bad-translation")
    if len(data["text"]) > len(src):
        answer += ("\n\n[Translation of the first part only — "
                   "tap Original Text for the full section.]")
    out = {"heading": data.get("heading", ""), "text": answer,
           "chapter": data.get("chapter", ""),
           "group": data.get("group", ""), "notes": []}
    _save_translation(cache, out, False, src_hash)
    return out, False


def _save_translation(cache, data, official, src_hash=""):
    _write_cache(cache, {"data": data, "official": official,
                         "src": src_hash})


def _guide():
    total = len(_data()["acts"])
    if not total:
        lines = ["⚖️ <b>Law</b>", "",
                 "⚠️ The bundled Act index (law_acts.json) could "
                 "not be loaded — check it sits beside law.py in "
                 "extensions/, then restart the bot. Popular "
                 "aliases like <code>/law pc 302</code> may still "
                 "work from the official site."]
        kb = InlineKeyboardMarkup([[
            _btn("🔗 Official Source", url=BASE + "/")]])
        return "\n".join(lines), kb
    lines = [
        "⚖️ <b>Law — every law of Bangladesh</b>",
        "",
        f"All <b>{total:,}</b> Acts from the official Laws of "
        "Bangladesh database, section by section. Full text, "
        "amendments included.",
        "",
        "<b>How to use</b>",
        "<code>/law pc 302</code> — Penal Code, section 302",
        "<code>/law cpc 151</code> — CPC, section 151",
        "<code>/law crpc 561a</code> — CrPC, section 561A",
        "<code>/law evidence 102</code> — Evidence Act, section 102",
        "<code>/law const 102</code> — Constitution, Article 102",
        "<code>/law pc 302 bn</code> — same section in Bangla "
        "(<code>en</code> for English)",
        "",
        "Format: <code>/law &lt;act&gt; &lt;section&gt;</code> — "
        "letter sections work too (376a, 498a, 561a).",
        "",
        "<b>More ways</b>",
        "<code>/law pc murder</code> — search headings inside an Act",
        "<code>/law search labour</code> — search all Acts by name",
        "<code>/law list</code> — browse every Act",
        "<code>/law pc</code> — one Act's page + popular sections",
        "",
        "🇧🇩 <b>Bangla button:</b> every section card has a "
        "<b>বাংলা</b> button below — tap it to read the section "
        "in Bangla (Constitution = official Bangla text; other "
        "English Acts = AI translation, clearly labelled). "
        "Bangla Acts get an <b>English</b> button instead.",
    ]
    for title, body in _GUIDE_ALIASES:
        lines.append(
            f"<blockquote expandable>{title}\n"
            f"{html.escape(body)}</blockquote>")
    lines += [
        "",
        "Newer Acts are enacted in Bangla, so their text shows in "
        "Bangla exactly as published. Repealed Acts are marked "
        "⚠️.",
        "",
        "✅ <b>Only true law:</b> every section comes from the "
        "official Laws of Bangladesh database (Ministry of Law) "
        "and passes an integrity check — right Act, right "
        "section number — before it is sent. Anything that "
        "fails verification is never sent; you get the official "
        "link instead. Recent amendment Acts are flagged on "
        "the card. Still, verify on the official source before "
        "filing in court.",
    ]
    kb = InlineKeyboardMarkup([
        [_btn("📚 Popular Acts", "law:pop", style="primary"),
         _btn("🗂️ Browse All Acts", "law:list:0", style="primary")],
        [_btn("🔗 Official Source", url=BASE + "/")],
    ])
    return "\n".join(lines), kb


def _popular_keyboard():
    rows, row = [], []
    for alias in ["const", "pc", "crpc", "cpc", "evidence",
                  "contract", "limitation", "sra", "tpa",
                  "registration", "mfla", "nari", "labour",
                  "companies", "cyber", "barcouncil"]:
        row.append(_btn(alias, f"law:act:{ALIASES[alias]}",
                        style="primary"))
        if len(row) == 4:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append([_btn("📚 Guide", "law:guide", style="success"),
                 _btn("🗂️ Browse All Acts", "law:list:0",
                      style="primary")])
    return rows


def _act_card(aid, secs, lang="orig"):
    suffix = f":{lang}" if lang in ("bn", "en") else ""
    a = _act(aid) or {}
    name = html.escape(_act_name(aid))
    lines = [f"⚖️ <b>{name}</b>"]
    if a.get("r"):
        lines.append("⚠️ <b>Repealed</b> — no longer in force.")
    meta = []
    if a.get("y"):
        meta.append(f"Year: {a['y']}")
    if secs:
        meta.append(f"Sections: {len(secs)}")
    if meta:
        lines.append(" · ".join(meta))
    alias = next((k for k, v in ALIASES.items() if v == aid), None)
    lines.append("")
    if alias:
        lang_suffix = f" {lang}" if lang in ("bn", "en") else ""
        lines.append(f"Use: <code>/law {alias} &lt;section&gt;"
                     f"{lang_suffix}</code>"
                     f"  ·  Example: <code>/law {alias} 1"
                     f"{lang_suffix}</code>")
    else:
        lines.append("Tap a section below, or search its headings "
                     "from the guide.")
    rows = []
    popular = [p for p in POPULAR.get(aid, [])
               if any(s[0] == p for s in secs)]
    if popular:
        lines.append("")
        lines.append("<b>Popular sections</b> — tap one:")
        row = []
        by_num = {s[0]: s for s in secs}
        for p in popular:
            row.append(_btn(p.upper(),
                            f"law:sec:{aid}:{by_num[p][1]}{suffix}",
                            style="primary"))
            if len(row) == 5:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    elif secs:
        row = []
        for num, sid, _head in secs[:10]:
            label = num.upper() if num else "§"
            row.append(_btn(label, f"law:sec:{aid}:{sid}{suffix}",
                            style="primary"))
            if len(row) == 5:
                rows.append(row)
                row = []
        if row:
            rows.append(row)
    rows.append([
        _btn("🔗 Official Source", url=f"{BASE}/act-{aid}.html"),
        _btn("📚 Guide", "law:guide", style="success"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _section_card(aid, sid, data, secs, lang="orig",
                  official=False, notice=None):
    a = _act(aid) or {}
    entry = next((s for s in secs if s[1] == sid), None)
    num = entry[0] if entry else ""
    heading = data.get("heading") or (entry[2] if entry else "")
    kind = "Article" if aid == 367 else "Section"
    short = SHORT.get(aid, _act_name(aid))
    lines = [f"⚖️ <b>{html.escape(_act_name(aid)[:200])}</b>"]
    if notice:
        lines.append(notice)
    if a.get("r"):
        lines.append("⚠️ <b>Repealed</b> — no longer in force.")
    if lang == "bn" and official:
        lines.append("🇧🇩 <b>সরকারি বাংলা পাঠ</b> (official Bangla)")
    elif lang == "bn":
        lines.append("🇧🇩 <b>বাংলা অনুবাদ</b> (AI) — মূল পাঠ English")
    elif lang == "en":
        lines.append("🇬🇧 <b>English translation</b> (AI) — "
                     "মূল পাঠ বাংলা")
    title = f"{kind} <code>{html.escape(num.upper())}</code>"
    if heading:
        title += f" — {html.escape(heading[:300])}"
    lines.append(title)
    chapter = data.get("chapter") or ""
    group = data.get("group") or ""
    sub = " · ".join(x for x in [chapter, group] if x)
    if sub:
        lines.append(f"<i>{html.escape(sub[:200])}</i>")
    lines.append("")
    tail = []
    if data.get("notes"):
        notes = "\n".join(f"• {html.escape(n[:200])}"
                          for n in data["notes"][:3])
        tail.append(f"<blockquote expandable>Amendment notes\n"
                    f"{notes}</blockquote>")
    tail.append(f"Citation: <code>{html.escape(str(short)[:100])}, "
                f"{kind} {html.escape(num.upper())}</code>")
    fetched = data.get("fetched") or ""
    tail.append("✅ Verified — official Laws of Bangladesh"
                + (f" · checked {fetched}" if fetched else ""))
    for year, aname in _recent_amendments(aid)[:2]:
        tail.append(f"⚠️ A {year} amendment Act exists "
                    f"({html.escape(aname[:150])}) — the text above "
                    "is the official consolidated text; verify "
                    "the latest amendment before relying on it.")
    text = data.get("text", "")
    # Measure escaped length: & < > expand when escaped.
    budget = (4096 - sum(len(x) + 1 for x in lines + tail)
              - 80)
    shown, truncated = text, False
    while len(html.escape(shown)) > budget and shown:
        shown = shown[:max(0, int(len(shown) * 0.85))].rsplit(" ", 1)[0]
        truncated = True
    lines.append(
        f"<blockquote expandable>{html.escape(shown)}"
        f"{' …' if truncated else ''}</blockquote>")
    if truncated:
        lines.append("Full text is longer — open the official "
                     "source below.")
    lines += tail
    rows = []
    idx = next((i for i, s in enumerate(secs) if s[1] == sid), None)
    suffix = f":{lang}" if lang in ("bn", "en") else ""
    nav = []
    if idx is not None and idx > 0:
        p = secs[idx - 1]
        nav.append(_btn(f"◀️ {p[0].upper() or 'Prev'}",
                        f"law:sec:{aid}:{p[1]}{suffix}",
                        style="primary"))
    if idx is not None and idx < len(secs) - 1:
        n = secs[idx + 1]
        nav.append(_btn(f"{n[0].upper() or 'Next'} ▶️",
                        f"law:sec:{aid}:{n[1]}{suffix}",
                        style="primary"))
    if nav:
        rows.append(nav)
    if lang in ("bn", "en"):
        rows.append([_btn("📜 Original Text",
                          f"law:sec:{aid}:{sid}", style="success")])
    elif _is_bangla(data.get("text", "")):
        rows.append([_btn("🇬🇧 English",
                          f"law:lang:{aid}:{sid}:en",
                          style="success")])
    else:
        rows.append([_btn("🇧🇩 বাংলা",
                          f"law:lang:{aid}:{sid}:bn",
                          style="success")])
    rows.append([
        _btn("🔗 Official Source",
             url=f"{BASE}/act-{aid}/section-{sid}.html"),
        _btn("🔄 Refresh", f"law:refresh:{aid}:{sid}{suffix}"),
    ])
    rows.append([
        _btn("📖 This Act",
             f"law:act:{aid}{suffix}", style="primary"),
        _btn("📚 Guide", "law:guide", style="success"),
    ])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _sorted_acts():
    items = [(int(aid), a) for aid, a in _data()["acts"].items()]
    items.sort(key=lambda x: (x[1].get("r", 0),
                              str(x[1].get("n") or "").lower()))
    return items


def _list_card(page):
    items = _sorted_acts()
    per = 10
    pages = max(1, (len(items) + per - 1) // per)
    page = max(0, min(page, pages - 1))
    chunk = items[page * per:(page + 1) * per]
    lines = [f"🗂️ <b>All Acts of Bangladesh</b> — {len(items):,} "
             f"laws · page {page + 1}/{pages}",
             "Tap an Act to open it. Faster: "
             "<code>/law search &lt;name&gt;</code>"]
    rows = []
    for aid, a in chunk:
        label = str(a.get("n") or aid)
        if a.get("r"):
            label += " ⚠️"
        if len(label) > 58:
            label = label[:57] + "…"
        rows.append([_btn(label, f"law:act:{aid}", style="primary")])
    nav = []
    if page > 0:
        nav.append(_btn("◀️ Previous", f"law:list:{page - 1}",
                        style="primary"))
    if page < pages - 1:
        nav.append(_btn("Next ▶️", f"law:list:{page + 1}",
                        style="primary"))
    nav.append(_btn("📚 Guide", "law:guide", style="success"))
    rows.append(nav)
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _search_acts(query):
    q = query.lower().strip()
    if not q:
        return []
    scored = []
    for aid_s, a in _data()["acts"].items():
        name = str(a.get("n") or "").lower()
        if q in name:
            score = 0 if name.startswith(q) or \
                name.startswith("the " + q) else 1
            scored.append((score, a.get("r", 0), name, int(aid_s)))
    scored.sort()
    return [aid for _s, _r, _n, aid in scored]


def _search_card(query, results, page):
    per = 10
    pages = max(1, (len(results) + per - 1) // per)
    page = max(0, min(page, pages - 1))
    chunk = results[page * per:(page + 1) * per]
    lines = [f"🔍 <b>{len(results)}</b> Act(s) matching "
             f"<b>{html.escape(query[:120])}</b> · page {page + 1}/{pages}",
             "Tap an Act to open it."]
    key = hashlib.sha1(query.lower().encode()).hexdigest()[:12]
    now = time.time()
    changed = False
    for k in [k for k, v in list(_SEARCHES.items())
              if not isinstance(v, (list, tuple)) or len(v) < 3
              or not isinstance(v[2], (int, float))
              or now - v[2] > 3600]:
        dict.pop(_SEARCHES, k, None)
        changed = True
    while len(_SEARCHES) >= 100 and key not in _SEARCHES:
        dict.pop(_SEARCHES, next(iter(_SEARCHES)), None)
        changed = True
    _existing = _SEARCHES.get(key)
    if not (isinstance(_existing, (list, tuple))
            and len(_existing) >= 2
            and _existing[0] == query
            and list(_existing[1]) == list(results)):
        dict.__setitem__(_SEARCHES, key, (query, results, now))
        changed = True
    if changed:
        _SEARCHES.save()
    rows = []
    for aid in chunk:
        a = _act(aid) or {}
        label = a.get("n", str(aid))
        if a.get("r"):
            label += " ⚠️"
        if len(label) > 58:
            label = label[:57] + "…"
        rows.append([_btn(label, f"law:act:{aid}", style="primary")])
    nav = []
    if page > 0:
        nav.append(_btn("◀️ Previous", f"law:search:{key}:{page - 1}",
                        style="primary"))
    if page < pages - 1:
        nav.append(_btn("Next ▶️", f"law:search:{key}:{page + 1}",
                        style="primary"))
    nav.append(_btn("📚 Guide", "law:guide", style="success"))
    rows.append(nav)
    return "\n".join(lines), InlineKeyboardMarkup(rows)


def _heading_search_card(aid, query, secs, lang="orig"):
    suffix = f":{lang}" if lang in ("bn", "en") else ""
    q = query.lower()
    hits = [s for s in secs if q in s[2].lower()]
    lines = [f"🔍 <b>{html.escape(_act_name(aid))}</b>",
             f"{len(hits)} section(s) with “{html.escape(query[:120])}” "
             "in the heading. Tap one:"]
    rows = []
    for num, sid, head in hits[:15]:
        label = f"{num.upper()}. {head}" if num else head
        if len(label) > 58:
            label = label[:57] + "…"
        rows.append([_btn(label, f"law:sec:{aid}:{sid}{suffix}",
                          style="primary")])
    rows.append([_btn("📖 This Act", f"law:act:{aid}{suffix}",
                      style="primary"),
                 _btn("📚 Guide", "law:guide", style="success")])
    return "\n".join(lines), InlineKeyboardMarkup(rows)


async def _with_progress(message, coro, info=""):
    task = asyncio.ensure_future(coro)
    done, _ = await asyncio.wait({task}, timeout=1)
    if done:
        return await task
    try:
        p = await Progress.send(
            message, "⚖️ <b>Fetching official law…</b>", info)
    except Exception:
        return await task
    try:
        return await task
    finally:
        await p.finish()


async def _map_or_empty(aid):
    try:
        return await asyncio.to_thread(_get_map, aid)
    except Exception:
        return []


async def _load_section(aid, sid, refresh, lang):
    secs = await asyncio.to_thread(_get_map, aid)
    data = await asyncio.to_thread(_get_section, aid, sid,
                                   refresh, secs)
    official, notice = False, None
    if lang == "bn" and _is_bangla(data.get("text", "")):
        lang = "orig"
    elif lang == "en" and data.get("text") \
            and not _is_bangla(data["text"]):
        lang = "orig"
    if lang in ("bn", "en"):
        try:
            data, official = await asyncio.to_thread(
                _translate_section, aid, sid, data, secs, lang)
        except Exception as e:
            want = "🇧🇩 বাংলা" if lang == "bn" else "🇬🇧 English"
            if isinstance(e, RuntimeError) \
                    and str(e) == "no-ai-key":
                notice = (f"⚠️ {want} translation is unavailable "
                          "right now — showing the original text "
                          "below.")
            else:
                notice = (f"⚠️ {want} translation failed right "
                          "now — showing the original text "
                          "below. Tap the language button to "
                          "retry.")
            lang = "orig"
    return secs, data, lang, official, notice


async def _send_section(message, aid, sid, refresh=False,
                        edit_query=None, lang="orig"):
    try:
        secs, data, lang, official, notice = await _with_progress(
            message, _load_section(aid, sid, refresh, lang),
            html.escape(_act_name(aid)))
    except Exception:
        text = ("❌ Couldn't load that section from the official "
                "site right now. Check your connection and try "
                "again — or open it directly:")
        kb = InlineKeyboardMarkup([[
            _btn("🔗 Official Source",
                 url=f"{BASE}/act-{aid}/section-{sid}.html"),
            _btn("📚 Guide", "law:guide", style="success"),
        ]])
        if edit_query:
            await _safe_edit(edit_query, text, kb)
        else:
            await message.reply_text(text, reply_markup=kb)
        return
    text, kb = _section_card(aid, sid, data, secs, lang=lang,
                             official=official, notice=notice)
    if edit_query:
        await _safe_edit(edit_query, text, kb)
    else:
        await message.reply_text(text, reply_markup=kb,
                                 parse_mode="HTML")


async def _send_act(message, aid, edit_query=None, lang="orig"):
    secs = await _with_progress(message, _map_or_empty(aid),
                                html.escape(_act_name(aid)))
    text, kb = _act_card(aid, secs, lang=lang)
    if edit_query:
        await _safe_edit(edit_query, text, kb)
    else:
        await message.reply_text(text, reply_markup=kb,
                                 parse_mode="HTML")


async def _safe_edit(query, text, kb):
    try:
        await query.edit_message_text(text, reply_markup=kb,
                                      parse_mode="HTML")
    except BadRequest as e:
        if "message is not modified" not in str(e).lower():
            raise


async def law_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    msg = update.message
    if msg is None:
        return
    args = [a.strip() for a in (context.args or []) if a.strip()]
    if not args or args[0].lower() in ("help", "guide"):
        text, kb = _guide()
        await msg.reply_text(text, reply_markup=kb, parse_mode="HTML")
        return
    first = args[0].lower()
    if first == "list":
        page = 0
        if len(args) > 1 and args[1].isdigit():
            page = int(args[1]) - 1
        text, kb = _list_card(page)
        await msg.reply_text(text, reply_markup=kb, parse_mode="HTML")
        return
    if first == "search":
        query = " ".join(args[1:]).strip()
        if not query:
            await msg.reply_text(
                "🔍 Usage: <code>/law search &lt;act name&gt;</code>"
                "\nExample: <code>/law search labour</code>",
                parse_mode="HTML")
            return
        results = _search_acts(query)
        if not results:
            await msg.reply_text(
                f"❌ No Act matches “{html.escape(query[:200])}”. "
                "Try fewer words, or <code>/law list</code> to "
                "browse.", parse_mode="HTML")
            return
        text, kb = await asyncio.to_thread(_search_card, query, results, 0)
        await msg.reply_text(text, reply_markup=kb, parse_mode="HTML")
        return
    act_match = re.fullmatch(r"act([0-9]{1,5})", first)
    if act_match and _act(int(act_match.group(1))) is not None:
        aid = int(act_match.group(1))
    else:
        aid = ALIASES.get(first.replace("-", "").replace("_", ""))
    if aid is None:
        query = " ".join(args)
        results = _search_acts(query)
        if results:
            text, kb = await asyncio.to_thread(_search_card, query, results, 0)
            await msg.reply_text(text, reply_markup=kb,
                                 parse_mode="HTML")
        else:
            await msg.reply_text(
                f"❌ No Act matches “{html.escape(query[:200])}”.\n"
                "Send <code>/law</code> for the complete guide, or "
                "<code>/law search &lt;name&gt;</code>.",
                parse_mode="HTML")
        return
    rest, lang = _split_lang(args[1:])
    if rest and rest[0].lower() in ("s", "sec", "section", "art",
                                    "article"):
        rest = rest[1:]
    if not rest:
        await _send_act(msg, aid, lang=lang)
        return
    token = rest[0].lower()
    m = re.match(r"^s?([0-9০-৯]+[a-zক-ন]?)$", token)
    if m and len(rest) == 1:
        num = _norm_num(m.group(1))
        secs = await _with_progress(
            msg, _map_or_empty(aid), html.escape(_act_name(aid)))
        entry = next((s for s in secs if s[0] == num), None)
        if entry is None:
            kind = "Article" if aid == 367 else "Section"
            await msg.reply_text(
                f"❌ {kind} <code>{html.escape(num.upper())}</code> "
                f"not found in <b>{html.escape(_act_name(aid))}"
                "</b>.\nCheck the number, or tap the Act below.",
                reply_markup=InlineKeyboardMarkup([[
                    _btn("📖 This Act", f"law:act:{aid}",
                         style="primary"),
                    _btn("📚 Guide", "law:guide", style="success"),
                ]]), parse_mode="HTML")
            return
        await _send_section(msg, aid, entry[1], lang=lang)
        return
    query = " ".join(rest)
    secs = await _with_progress(
        msg, _map_or_empty(aid), html.escape(_act_name(aid)))
    hits = [s for s in secs if query.lower() in s[2].lower()]
    if not hits:
        await msg.reply_text(
            f"❌ No section heading in "
            f"<b>{html.escape(_act_name(aid))}</b> matches "
            f"“{html.escape(query[:200])}”.\nTry a section number: "
            f"<code>/law {first} 1</code>", parse_mode="HTML")
        return
    text, kb = _heading_search_card(aid, query, secs, lang=lang)
    await msg.reply_text(text, reply_markup=kb, parse_mode="HTML")


async def law_callback(update: Update,
                       context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if q is None or not q.data:
        return
    try:
        await q.answer()
    except Exception:
        pass
    parts = q.data.split(":")
    action = parts[1] if len(parts) > 1 else ""
    if action in ("act", "sec", "lang", "refresh"):
        try:
            _aid = int(parts[2])
            _sid = int(parts[3]) if action != "act" else 0
            if not (0 < _aid < 100000 and 0 <= _sid < 10000000):
                raise ValueError
        except (IndexError, ValueError):
            return
    if action == "refresh":
        _uid = q.from_user.id if q.from_user else 0
        _now = time.time()
        if _now - _REFRESH_AT.get(_uid, 0) < 10:
            try:
                await q.answer("Just refreshed — wait a few seconds 🙂",
                               show_alert=True)
            except Exception:
                pass
            return
        _REFRESH_AT[_uid] = _now
        if len(_REFRESH_AT) > 1000:
            _REFRESH_AT.clear()
    try:
        if action == "guide":
            text, kb = _guide()
            await _safe_edit(q, text, kb)
        elif action == "pop":
            text = ("📚 <b>Popular Acts</b>\nTap one to open it — "
                    "then tap a section, or type "
                    "<code>/law &lt;act&gt; &lt;section&gt;</code>.")
            await _safe_edit(q, text,
                             InlineKeyboardMarkup(_popular_keyboard()))
        elif action == "list":
            page = int(parts[2]) if len(parts) > 2 else 0
            text, kb = _list_card(page)
            await _safe_edit(q, text, kb)
        elif action == "search":
            key, page = parts[2], int(parts[3])
            saved = _SEARCHES.get(key)
            if not saved:
                await q.answer("Search expired — run /law search "
                               "again.", show_alert=True)
                return
            text, kb = await asyncio.to_thread(_search_card, saved[0], saved[1], page)
            await _safe_edit(q, text, kb)
        elif action == "act":
            lang = parts[3] if len(parts) > 3 \
                and parts[3] in ("bn", "en") else "orig"
            await _send_act(q.message, int(parts[2]),
                            edit_query=q, lang=lang)
        elif action == "sec":
            lang = parts[4] if len(parts) > 4 \
                and parts[4] in ("bn", "en") else "orig"
            await _send_section(q.message, int(parts[2]),
                                int(parts[3]), edit_query=q,
                                lang=lang)
        elif action == "lang":
            lang = parts[4] if len(parts) > 4 \
                and parts[4] in ("bn", "en") else "orig"
            await _send_section(q.message, int(parts[2]),
                                int(parts[3]), edit_query=q,
                                lang=lang)
        elif action == "refresh":
            lang = parts[4] if len(parts) > 4 \
                and parts[4] in ("bn", "en") else "orig"
            for _lg in ("bn", "en"):
                try:
                    (_CACHE_DIR /
                     f"tr_{parts[2]}_{parts[3]}_{_lg}.json"
                     ).unlink(missing_ok=True)
                except Exception:
                    pass
            await _send_section(q.message, int(parts[2]),
                                int(parts[3]), refresh=True,
                                edit_query=q, lang=lang)
    except BadRequest:
        try:
            await q.answer("Couldn't show that — try /law again.",
                           show_alert=True)
        except Exception:
            pass
    except Exception:
        try:
            await q.answer("Something went wrong — try /law again.",
                           show_alert=True)
        except Exception:
            pass


def register(app):
    _data()
    app.add_handler(CommandHandler("law", law_cmd))
    app.add_handler(CallbackQueryHandler(law_callback,
                                         pattern=r"^law:"))
