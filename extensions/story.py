import asyncio
import html
import io
import re
import time
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import TimedOut
from telegram.ext import (
    CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler,
    filters,
)

from extensions.common import PersistedDict, Progress


SEARCH_URL = "https://archive.org/advancedsearch.php"
META_URL = "https://archive.org/metadata/{ident}"
DL_URL = "https://archive.org/download/{ident}/{fname}"

MAX_PDF = 49 * 1024 * 1024
ROWS = 6


# (slug, Bengali label, Archive creator search term)
AUTHORS = [
    ("tagore", "রবীন্দ্রনাথ ঠাকুর", "Tagore, Rabindranath"),
    ("sarat", "শরৎচন্দ্র চট্টোপাধ্যায়", "Chattopadhyay, Sarat Chandra"),
    ("bankim", "বঙ্কিমচন্দ্র চট্টোপাধ্যায়", "Chatterjee, Bankim Chandra"),
    ("bibhuti", "বিভূতিভূষণ বন্দ্যোপাধ্যায়", "Bandopadhyay, Bibhutibhushan"),
    ("nazrul", "কাজী নজরুল ইসলাম", "Nazrul Islam, Kazi"),
    ("madhusudan", "মাইকেল মধুসূদন দত্ত", "Dutt, Michael Madhusudan"),
    ("rokeya", "বেগম রোকেয়া", "Hossain, Rokeya Sakhawat"),
    ("sukumar", "সুকুমার রায়", "Ray, Sukumar"),
    ("vidyasagar", "ঈশ্বরচন্দ্র বিদ্যাসাগর", "Vidyasagar, Ishwar Chandra"),
    ("dinabandhu", "দীনবন্ধু মিত্র", "Mitra, Dinabandhu"),
    ("tarashankar", "তারাশঙ্কর বন্দ্যোপাধ্যায়", "Bandopadhyay, Tarashankar"),
    ("manik", "মানিক বন্দ্যোপাধ্যায়", "Bandopadhyay, Manik"),
    ("bibhutimukh", "বিভূতিভূষণ মুখোপাধ্যায়", "Mukhopadhyay, Bibhutibhushan"),
    ("annada", "অন্নদাশঙ্কর রায়", "Ray, Annada Shankar"),
    ("premendra", "প্রেমেন্দ্র মিত্র", "Mitra, Premendra"),
    ("achintya", "অচিন্ত্যকুমার সেনগুপ্ত", "Sengupta, Achintya Kumar"),
    ("buddhadeb", "বুদ্ধদেব বসু", "Bosu, Buddhadeb"),
    ("jibanananda", "জীবনানন্দ দাশ", "Das, Jibanananda"),
    ("sudhindra", "সুধীন্দ্রনাথ দত্ত", "Dutta, Sudhindranath"),
    ("amiya", "অমিয় চক্রবর্তী", "Chakravarty, Amiya"),
    ("bishnudey", "বিষ্ণু দে", "Dey, Bishnu"),
    ("samarsen", "সমর সেন", "Sen, Samar"),
    ("subhas", "সুভাষ মুখোপাধ্যায়", "Mukhopadhyay, Subhas"),
    ("shakti", "শক্তি চট্টোপাধ্যায়", "Chattopadhyay, Shakti"),
    ("sunil", "সুনীল গঙ্গোপাধ্যায়", "Gangopadhyay, Sunil"),
    ("samareshmaj", "সমরেশ মজুমদার", "Majumdar, Samaresh"),
    ("shirshendu", "শীর্ষেন্দু মুখোপাধ্যায়", "Mukhopadhyay, Shirshendu"),
    ("mahasweta", "মহাশ্বেতা দেবী", "Devi, Mahasweta"),
    ("ashapurna", "আশাপূর্ণা দেবী", "Devi, Ashapurna"),
    ("leela", "লীলা মজুমদার", "Majumdar, Leela"),
    ("satyajit", "সত্যজিৎ রায়", "Ray, Satyajit"),
    ("upendra", "উপেন্দ্রকিশোর রায়চৌধুরী", "Ray Chowdhury, Upendrakishore"),
    ("dakshin", "দক্ষিণারঞ্জন মিত্র মজুমদার", "Majumder, Dakshinaranjan Mitra"),
    ("hemendra", "হেমেন্দ্রকুমার রায়", "Roy, Hemendra Kumar"),
    ("sharadindu", "শরদিন্দু বন্দ্যোপাধ্যায়", "Bandyopadhyay, Sharadindu"),
    ("nihar", "নীহাররঞ্জন গুপ্ত", "Gupta, Nihar Ranjan"),
    ("bimalmitra", "বিমল মিত্র", "Mitra, Bimal"),
    ("narayan", "নারায়ণ সান্যাল", "Sanyal, Narayan"),
    ("sanjib", "সঞ্জীব চট্টোপাধ্যায়", "Chattopadhyay, Sanjib"),
    ("atin", "অতীন বন্দ্যোপাধ্যায়", "Bandyopadhyay, Atin"),
    ("dibyendu", "দিব্যেন্দু পালিত", "Palit, Dibyendu"),
    ("amarm", "অমর মিত্র", "Mitra, Amar"),
    ("abulbashar", "আবুল বাশার", "Bashar, Abul"),
    ("siraj", "সৈয়দ মোস্তফা সিরাজ", "Siraj, Syed Mustafa"),
    ("motinandi", "মতি নন্দী", "Nandi, Moti"),
    ("santosh", "সন্তোষকুমার ঘোষ", "Ghosh, Santosh Kumar"),
    ("nabaneeta", "নবনীতা দেব সেন", "Dev Sen, Nabaneeta"),
    ("suchitra", "সুচিত্রা ভট্টাচার্য", "Bhattacharya, Suchitra"),
    ("banibasu", "বাণী বসু", "Basu, Bani"),
    ("tilottama", "তিলোত্তমা মজুমদার", "Majumdar, Tilottama"),
    ("anita", "অনিতা অগ্নিহোত্রী", "Agnihotri, Anita"),
    ("taslima", "তসলিমা নাসরিন", "Nasrin, Taslima"),
    ("humayun", "হুমায়ূন আহমেদ", "Ahmed, Humayun"),
    ("zafar", "মুহম্মদ জাফর ইকবাল", "Iqbal, Muhammad Zafar"),
    ("anisul", "আনিসুল হক", "Hoque, Anisul"),
    ("milan", "ইমদাদুল হক মিলন", "Milan, Imdadul Haq"),
    ("selina", "সেলিনা হোসেন", "Hossain, Selina"),
    ("shawkat", "শওকত ওসমান", "Osman, Shawkat"),
    ("shamsulhaq", "সৈয়দ শামসুল হক", "Haq, Syed Shamsul"),
    ("almahmud", "আল মাহমুদ", "Mahmud, Al"),
    ("shamsur", "শামসুর রহমান", "Rahman, Shamsur"),
    ("nirmalendu", "নির্মলেন্দু গুণ", "Goon, Nirmalendu"),
    ("rafiqazad", "রফিক আজাদ", "Azad, Rafiq"),
    ("abulhasan", "আবুল হাসান", "Hasan, Abul"),
    ("hasanazizul", "হাসান আজিজুল হক", "Huq, Hasan Azizul"),
    ("elias", "আখতারুজ্জামান ইলিয়াস", "Elias, Akhtaruzzaman"),
    ("shahidul", "শহীদুল জহির", "Zahir, Shahidul"),
    ("rashidkarim", "রশীদ করীম", "Karim, Rashid"),
    ("abuishaq", "আবু ইসহাক", "Ishaq, Abu"),
    ("abulmansur", "আবুল মনসুর আহমদ", "Ahmad, Abul Mansur"),
    ("wadud", "কাজী আবদুল ওদুদ", "Wadud, Kazi Abdul"),
    ("jasimuddin", "জসীমউদ্দীন", "Jasimuddin"),
    ("farrukh", "ফররুখ আহমদ", "Ahmad, Farrukh"),
    ("golammostafa", "গোলাম মোস্তফা", "Mostafa, Golam"),
    ("sufia", "সুফিয়া কামাল", "Kamal, Sufia"),
    ("jahanara", "জাহানারা ইমাম", "Imam, Jahanara"),
    ("nilima", "নীলিমা ইব্রাহিম", "Ibrahim, Nilima"),
    ("rabeya", "রাবেয়া খাতুন", "Khatun, Rabeya"),
    ("rizia", "রিজিয়া রহমান", "Rahman, Rizia"),
    ("moinul", "মইনুল আহসান সাবের", "Saber, Moinul Ahsan"),
    ("haripada", "হরিপদ দত্ত", "Datta, Haripada"),
    ("bimalkar", "বিমল কর", "Kar, Bimal"),
    ("ramapada", "রমাপদ চৌধুরী", "Chowdhury, Ramapada"),
    ("sagarmoy", "সাগরময় ঘোষ", "Ghosh, Sagarmoy"),
    ("gajendra", "গজেন্দ্রকুমার মিত্র", "Mitra, Gajendra Kumar"),
    ("narendra", "নরেন্দ্রনাথ মিত্র", "Mitra, Narendra Nath"),
    ("jyotirindra", "জ্যোতিরিন্দ্র নন্দী", "Nandi, Jyotirindra"),
    ("manoj", "মনোজ বসু", "Basu, Manoj"),
    ("subodh", "সুবোধ ঘোষ", "Ghosh, Subodh"),
    ("samareshbasu", "সমরেশ বসু", "Basu, Samaresh"),
    ("prafulla", "প্রফুল্ল রায়", "Roy, Prafulla"),
    ("amitav", "অমিতাভ ঘোষ", "Ghosh, Amitav"),
    ("jhumpa", "ঝুম্পা লাহিড়ী", "Lahiri, Jhumpa"),
    ("dinesh", "দীনেশচন্দ্র সেন", "Sen, Dinesh Chandra"),
    ("ramesh", "রমেশচন্দ্র মজুমদার", "Majumdar, Ramesh Chandra"),
    ("suniti", "সুনীতিকুমার চট্টোপাধ্যায়", "Chatterji, Suniti Kumar"),
    ("sukumarsen", "সুকুমার সেন", "Sen, Sukumar"),
    ("jagadish", "জগদীশচন্দ্র বসু", "Bose, Jagadish Chandra"),
    ("prafullach", "প্রফুল্লচন্দ্র রায়", "Ray, Prafulla Chandra"),
    ("kaliprasanna", "কালীপ্রসন্ন সিংহ", "Singha, Kaliprasanna"),
    ("peary", "প্যারীচাঁদ মিত্র", "Mitra, Peary Chand"),
    ("bhudeb", "ভূদেব মুখোপাধ্যায়", "Mukhopadhyay, Bhudeb"),
    ("rajnarayan", "রাজনারায়ণ বসু", "Basu, Rajnarayan"),
    ("akshay", "অক্ষয়কুমার দত্ত", "Dutta, Akshay Kumar"),
    ("debendra", "দেবেন্দ্রনাথ ঠাকুর", "Tagore, Debendranath"),
    ("keshab", "কেশবচন্দ্র সেন", "Sen, Keshab Chandra"),
    ("shibnath", "শিবনাথ শাস্ত্রী", "Shastri, Shibnath"),
    ("rammohun", "রামমোহন রায়", "Roy, Rammohun"),
    ("girish", "গিরিশচন্দ্র ঘোষ", "Ghosh, Girish Chandra"),
    ("dwijendra", "দ্বিজেন্দ্রলাল রায়", "Ray, Dwijendralal"),
    ("kshirod", "ক্ষীরোদপ্রসাদ বিদ্যাবিনোদ", "Vidyabinod, Kshirodprasad"),
    ("amritlal", "অমৃতলাল বসু", "Basu, Amritlal"),
    ("nabin", "নবীনচন্দ্র সেন", "Sen, Nabinchandra"),
]

# Fiction only: blocklist on title+subject (not creator); imperfect filter.
FICTION_BLOCK = [
    # Bengali script: Islam / religion
    "কুরআন", "কোরআন", "কোরান", "হাদিস", "হাদীস", "তাফসির", "তাফসীর",
    "ফিকহ", "ফিকাহ", "মাদ্রাসা", "মাদরাসা", "ইসলাম", "ইসলামী", "মুসলিম",
    "নামাজ", "নামায", "রোজা", "রোযা", "হজ", "যাকাত", "জালালাইন",
    "তিরমিজি", "তিরমিযী", "বুখারি", "বুখারী", "সহিহ", "সহীহ",
    "সুন্নাহ", "সুন্নত", "শরিয়া", "শরীয়া", "আকিদা", "আকীদা",
    "তাওহিদ", "তাওহীদ", "দেওবন্দ", "কওমি", "কওমী", "তাবলিগ", "তাবলীগ",
    "দরস", "ফাজিল", "কামিল", "হিফজ", "হিফয", "মক্তব", "খুতবা",
    "তাসাউফ", "সুফি", "ওয়াজ", "বয়ান", "দোয়া", "জিকির", "যিকির",
    "আলিম", "সিরাত", "সীরাত", "নবী", "রাসুল", "মুফতি", "আল্লামা",
    "নাস্তিক", "নাস্তিকতা", "তন্ত্র", "পুরোহিত", "কামসূত্র",
    "মনোবিজ্ঞান", "সাইকোলজি", "সহজ পাঠ", "সঞ্চয়িতা",
    # Bengali script: Hindu religion
    "গীতা", "ভগবদ", "রামায়ণ", "রামায়ন", "মহাভারত", "পুরাণ", "পুরান",
    "বেদ", "উপনিষদ", "ধর্ম", "পূজা", "পুজা", "মন্দির", "ভক্তি",
    # Bengali script: academic / documents / non-fiction
    "প্রশ্ন", "পরীক্ষা", "সিলেবাস", "পাঠ্যবই", "ব্যাকরণ", "ইতিহাস",
    "জীবনী", "আত্মজীবনী", "প্রবন্ধ", "অভিধান", "বিজ্ঞান", "গণিত",
    "ভূগোল", "অর্থনীতি", "রাজনীতি", "আইন", "চিকিৎসা", "কৃষি",
    # Bengali script: poetry / drama (not story/novel)
    "কবিতা", "কাব্য", "নাটক", "নাটিকা", "যাত্রা",
    # Latin: Islam / religion
    "quran", "qur'an", "koran", "hadith", "hadis", "hadees", "tafsir",
    "tafseer", "fiqh", "madrasa", "madrasha", "madrasah", "madrassa",
    "islam", "islami", "islamic", "muslim", "namaz", "namaaz", "salat",
    "salah", "roza", "sawm", "hajj", "zakat", "zakah", "jalalain",
    "jalalayn", "tirmizi", "tirmidhi", "bukhari", "sahih", "saheeh",
    "sunnah", "sunna", "sunnat", "sharia", "shariah", "aqidah",
    "aqeedah", "tawhid", "tauhid", "deoband", "qawmi", "tabligh",
    "tablighi", "dars", "fazil", "kamil", "hifz", "maktab", "khutba",
    "khutbah", "tasawwuf", "sufi", "bayan", "dhikr", "alim", "sirat",
    "seerat", "nabi", "rasul", "mufti", "allama", "atheist", "atheism",
    "tantra", "tantrasar", "purohit", "kamasutra", "kam-sutra",
    "kama sutra", "kamsutram", "psychology", "self-help", "self help",
    "sahaj path", "sanchayita",
    # Latin: Hindu religion
    "gita", "geeta", "bhagavad", "ramayan", "ramayana", "mahabharat",
    "mahabharata", "puran", "purana", "veda", "upanishad", "dharma",
    "puja", "pooja", "mandir", "bhakti",
    # Latin: academic / documents / non-fiction
    "question", "exam", "syllabus", "textbook", "grammar", "byakaran",
    "itihas", "history", "jiboni", "biography", "attajiboni",
    "autobiography", "probandha", "probandho", "essay", "abhidhan",
    "dictionary", "biggan", "bigyan", "science", "gonit", "mathematics",
    "bhugol", "geography", "arthaniti", "economics", "rajniti",
    "politics", "chikitsha", "medicine", "krishi", "agriculture",
    # Latin: poetry / drama
    "kabita", "kobita", "kabbo", "kabya", "kavya", "natok", "drama",
    "natika", "jatra", "poem", "poetry",
]


def _is_fiction(doc):
    parts = []
    title = doc.get("title")
    if title:
        parts.append(str(title))
    subj = doc.get("subject")
    if subj:
        if isinstance(subj, list):
            parts.extend(str(x) for x in subj)
        else:
            parts.append(str(subj))
    text = " ".join(parts).lower()
    return not any(k.lower() in text for k in FICTION_BLOCK)


# Scan a wide raw window once, filter, then page the kept books.
SCAN = 600

# query -> (timestamp, kept_docs, raw_num_found); paging reuses the scan.
_FICTION_CACHE = {}
_CACHE_TTL = 600

# Short pick keys -> (identifier, title, creator); callback data caps at 64 bytes.
_PICKS = PersistedDict("story_picks.json")
_PICK_SEQ = [0]

# chat_id -> (kind, query, page, timestamp)
_SESSIONS = PersistedDict("story_sessions.json")

# (chat_id, user_id) -> ts, awaiting search text; consumed, never reaches AI.
_AWAITING = PersistedDict("story_awaiting.json")
_SESSION_TTL = 3600


def _prune_story_state():
    now = time.time()
    changed = False
    for k, v in list(_SESSIONS.items()):
        at = v[3] if isinstance(v, (list, tuple)) and len(v) > 3 else None
        if not isinstance(at, (int, float)) or now - at > _SESSION_TTL:
            dict.pop(_SESSIONS, k, None)
            changed = True
    while len(_SESSIONS) > 300:
        dict.pop(_SESSIONS, next(iter(_SESSIONS)), None)
        changed = True
    if changed:
        _SESSIONS.save()
    changed = False
    for k, ts in list(_AWAITING.items()):
        if not isinstance(ts, (int, float)) or now - ts > _SESSION_TTL:
            dict.pop(_AWAITING, k, None)
            changed = True
    while len(_AWAITING) > 300:
        dict.pop(_AWAITING, next(iter(_AWAITING)), None)
        changed = True
    if changed:
        _AWAITING.save()


def _next_key():
    while len(_PICKS) > 500:
        dict.pop(_PICKS, next(iter(_PICKS)), None)
    try:
        saved_seq = int(_PICKS.meta.get("seq") or 0)
    except (TypeError, ValueError):
        saved_seq = 0
    _PICK_SEQ[0] = max(_PICK_SEQ[0], saved_seq) + 1
    _PICKS.meta["seq"] = _PICK_SEQ[0]
    return f"p{_PICK_SEQ[0]}"


def _clean(text, limit=80):
    if not text:
        return "—"
    if isinstance(text, list):
        text = text[0] if text else "—"
    text = re.sub(r"\s+", " ", str(text)).strip()
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return html.escape(text)


def _fmt_dl(n):
    try:
        n = int(n or 0)
    except (TypeError, ValueError):
        return ""
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}k"
    return str(n)


def _search(query, page=0, rows=ROWS, sort="downloads desc"):
    import requests
    params = {
        "q": query,
        "fl[]": ["identifier", "title", "creator", "year",
                 "downloads", "subject"],
        "rows": rows,
        "page": page + 1,
        "sort[]": sort,
        "output": "json",
    }
    r = requests.get(SEARCH_URL, params=params, timeout=25)
    r.raise_for_status()
    payload = r.json()
    data = payload.get("response") if isinstance(payload, dict) \
        else None
    if not isinstance(data, dict):
        return [], 0
    docs = data.get("docs")
    docs = ([d for d in docs if isinstance(d, dict)]
            if isinstance(docs, list) else [])
    num = data.get("numFound")
    return docs, num if isinstance(num, int) else len(docs)


def _fiction_books(query):
    now = time.time()
    hit = _FICTION_CACHE.get(query)
    if hit and now - hit[0] < _CACHE_TTL:
        return hit[1], hit[2]
    docs, num_found = _search(query, 0, rows=SCAN)
    kept = [d for d in docs if _is_fiction(d)]
    for k in [k for k, v in list(_FICTION_CACHE.items())
              if now - v[0] >= _CACHE_TTL]:
        _FICTION_CACHE.pop(k, None)
    while len(_FICTION_CACHE) >= 20:
        _FICTION_CACHE.pop(next(iter(_FICTION_CACHE)), None)
    _FICTION_CACHE[query] = (now, kept, num_found)
    return kept, num_found


def _search_fiction(query, page=0, rows=ROWS):
    kept, _num_found = _fiction_books(query)
    total_pages = max(1, -(-len(kept) // rows))
    page = max(0, min(page, total_pages - 1))
    return kept[page * rows:(page + 1) * rows], len(kept), total_pages


def _book_query(text):
    q = re.sub(r"\s+", " ", text.strip())[:200]
    safe = re.sub(r'["()\[\]{}:^~*?\\/]', " ", q)
    safe = re.sub(r"\b(AND|OR|NOT)\b", " ", safe, flags=re.I)
    safe = re.sub(r"\s+", " ", safe).strip() or "story"
    return (
        f'(title:("{safe}") OR creator:("{safe}") OR '
        f'title:({safe}) OR creator:({safe})) '
        f"AND language:(ben) AND mediatype:(texts)"
    )


def _top_query():
    return "language:(ben) AND mediatype:(texts)"


# Common first names pull in different authors; never search them alone.
_COMMON_FIRST = {
    "muhammad", "mohammad", "mohammed", "abdul", "ahmed", "rahman",
    "hossain", "islam", "kazi", "sarat", "sunil", "manik", "michael",
    "begum", "syed", "abu", "al",
}


def _author_query(term):
    # Creator strings are inconsistent; search natural, inverted and short forms.
    if "," in term:
        last, rest = [x.strip() for x in term.split(",", 1)]
        toks = rest.split() + last.split()
    else:
        toks = term.split()
    variants = [" ".join(toks), term]
    if len(toks) >= 3:
        variants.append(" ".join(toks[:2]))
    if (toks and len(toks[0]) >= 6
            and toks[0].lower() not in _COMMON_FIRST):
        variants.append(toks[0])
    ors = " OR ".join(
        f'creator:("{v}")' for v in dict.fromkeys(variants))
    return f"({ors}) AND language:(ben) AND mediatype:(texts)"


def _best_pdf(ident):
    import requests
    ident_q = quote(str(ident), safe="")
    r = requests.get(META_URL.format(ident=ident_q), timeout=25)
    r.raise_for_status()
    payload = r.json()
    files = payload.get("files") if isinstance(payload, dict) \
        else None
    pdfs = []
    for f in files if isinstance(files, list) else []:
        if not isinstance(f, dict):
            continue
        name = str(f.get("name") or "")
        if not name.lower().endswith(".pdf"):
            continue
        try:
            size = int(f.get("size", 0))
        except (TypeError, ValueError):
            size = 0
        pdfs.append((name, size))
    meta = payload.get("metadata") if isinstance(payload, dict) \
        else None
    meta = meta if isinstance(meta, dict) else {}
    if str(meta.get("access-restricted-item") or "").lower() == "true":
        return None, meta
    pdfs = [p for p in pdfs if not any(
        w in p[0].lower() for w in ("preview", "sample", "thumb"))]
    if not pdfs:
        return None, meta
    # Smallest PDF first: size is download+upload time on mobile data.
    pdfs.sort(key=lambda p: p[1] or 0)
    for name, size in pdfs:
        if 0 <= size <= MAX_PDF:
            return (name, size, DL_URL.format(
                ident=ident_q, fname=quote(name, safe=""))), meta
    name, size = pdfs[0]
    return ("", size, DL_URL.format(ident=ident_q,
                                    fname=quote(name, safe=""))), meta


def _download(url, max_bytes=MAX_PDF, deadline=180, progress=None):
    import requests
    from concurrent.futures import ThreadPoolExecutor
    import threading
    start = time.time()
    sess = requests.Session()
    sess.headers["User-Agent"] = "MarsAiAssistant/1.0"
    final, total = url, 0
    try:
        h = sess.head(url, allow_redirects=True, timeout=20)
        final = h.url
        from urllib.parse import urlparse
        _host = urlparse(final).hostname or ""
        if urlparse(final).scheme != "https" or not (
                _host == "archive.org"
                or _host.endswith(".archive.org")):
            raise RuntimeError("unexpected download host")
        total = int(h.headers.get("Content-Length") or 0)
        ranges = "bytes" in (h.headers.get("Accept-Ranges") or "")
    except Exception:
        ranges = False
    if total > max_bytes:
        raise RuntimeError("file too big")
    if progress is not None and total:
        progress.set(0, total)
    if ranges and total > 2 * 1048576:
        parts = 6
        buf = bytearray(total)
        done = [0]
        lock = threading.Lock()

        def fetch(i):
            lo = i * total // parts
            hi = (i + 1) * total // parts - 1
            got = lo
            for _ in range(3):
                if got > hi:
                    return
                if time.time() - start > deadline:
                    raise TimeoutError("download too slow")
                try:
                    r = sess.get(final, stream=True, timeout=30,
                                 headers={"Range": f"bytes={got}-{hi}"})
                    if r.status_code != 206:
                        r.close()
                        raise RuntimeError("no range")
                    for chunk in r.iter_content(chunk_size=262144):
                        if not chunk:
                            continue
                        if time.time() - start > deadline:
                            r.close()
                            raise TimeoutError("download too slow")
                        chunk = chunk[:hi - got + 1]
                        if not chunk:
                            break
                        buf[got:got + len(chunk)] = chunk
                        got += len(chunk)
                        with lock:
                            done[0] += len(chunk)
                            if progress is not None:
                                progress.set(done[0])
                    r.close()
                except TimeoutError:
                    raise
                except Exception:
                    continue
            if got <= hi:
                raise RuntimeError("part failed")

        with ThreadPoolExecutor(max_workers=parts) as ex:
            list(ex.map(fetch, range(parts)))
        return bytes(buf)
    try:
        r = sess.get(final, stream=True, timeout=30)
    except requests.exceptions.Timeout as e:
        raise TimeoutError("download stalled") from e
    try:
        r.raise_for_status()
    except Exception:
        r.close()
        raise
    if progress is not None and not total:
        try:
            progress.set(0, int(
                r.headers.get("Content-Length") or 0))
        except (TypeError, ValueError):
            pass
    buf = io.BytesIO()
    got = 0
    try:
        for chunk in r.iter_content(chunk_size=262144):
            if not chunk:
                continue
            got += len(chunk)
            if got > max_bytes:
                raise RuntimeError("file too big")
            if time.time() - start > deadline:
                raise TimeoutError(
                    f"download too slow ({got / 1048576:.1f} MB "
                    f"in {deadline}s)")
            buf.write(chunk)
            if progress is not None:
                progress.set(got)
    finally:
        r.close()
    return buf.getvalue()


def _menu_text():
    return (
        "📖 <b>Bengali Stories &amp; Novels</b>\n\n"
        "Only গল্প and উপন্যাস — classic Bengali stories and "
        "novels, free as PDF. No religious, madrasa, textbook or "
        "document books here.\n\n"
        "🔍 Search any title or author, or browse below.\n"
        "Tip: <code>/story Gora</code> · <code>/story গোরা</code> · "
        "<code>/story Tagore</code>"
    )


def _menu_keyboard():
    rows = [
        [InlineKeyboardButton("🔍 Search a book",
                              callback_data="story:ask")],
        [InlineKeyboardButton("🔥 Most read",
                              callback_data="story:top:0"),
         InlineKeyboardButton("🎲 Random pick",
                              callback_data="story:rand")],
        [InlineKeyboardButton("✍️ Browse by author",
                              callback_data="story:authors:0")],
        [InlineKeyboardButton("❌ Close",
                              callback_data="story:close")],
    ]
    return InlineKeyboardMarkup(rows)


def _authors_keyboard(page=0):
    per = 10
    total_pages = max(1, -(-len(AUTHORS) // per))
    page = max(0, min(page, total_pages - 1))
    rows = []
    chunk = AUTHORS[page * per:(page + 1) * per]
    for i in range(0, len(chunk), 2):
        pair = chunk[i:i + 2]
        rows.append([
            InlineKeyboardButton(label,
                                 callback_data=f"story:author:{slug}:0")
            for slug, label, _ in pair
        ])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"story:authors:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"story:authors:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("« Back",
                                      callback_data="story:menu")])
    return InlineKeyboardMarkup(rows), page, total_pages


def _authors_text(page, total_pages):
    return (
        "✍️ <b>Browse by author</b>\n\n"
        f"Pick a famous writer — {len(AUTHORS)} authors, their "
        "stories &amp; novels, free as PDF.\n\n"
        f"Page {page + 1} of {total_pages}"
    )


def _results_text(docs, total_kept, page, heading, total_pages=1):
    lines = [f"📖 <b>{html.escape(heading)}</b>\n"]
    if not docs:
        lines.append("Nothing found. Try another title or author — "
                     "e.g. <code>/story Gora</code> or "
                     "<code>/story Sarat Chandra</code>.")
        return "\n".join(lines)
    for i, d in enumerate(docs, 1):
        title = _clean(d.get("title"), 70)
        creator = _clean(d.get("creator"), 50)
        year = d.get("year") or ""
        dl = _fmt_dl(d.get("downloads"))
        meta = " · ".join(x for x in [creator,
                                       html.escape(str(year)[:20])
                                       if year else "",
                                       f"⬇️ {dl}" if dl else ""] if x)
        lines.append(f"{i}. <b>{title}</b>")
        if meta:
            lines.append(f"   {meta}")
    lines.append(f"\nPage {page + 1} of {total_pages} · "
                 f"{total_kept:,} stories &amp; novels")
    lines.append("Tap a number to get its PDF 👇")
    return "\n".join(lines)


def _results_keyboard(docs, page, total_pages, nav_prefix):
    rows = []
    for i, d in enumerate(docs, 1):
        ident = d.get("identifier", "")
        key = _next_key()
        dict.__setitem__(_PICKS, key,
                         (ident, d.get("title"), d.get("creator")))
        label = re.sub(r"\s+", " ", str(d.get("title") or ident)).strip()
        if len(label) > 34:
            label = label[:33] + "…"
        rows.append([InlineKeyboardButton(
            f"{i}. {label}", callback_data=f"story:dl:{key}")])
    nav = []
    if page > 0:
        nav.append(InlineKeyboardButton(
            "« Prev", callback_data=f"{nav_prefix}:{page - 1}"))
    if page + 1 < total_pages:
        nav.append(InlineKeyboardButton(
            "Next »", callback_data=f"{nav_prefix}:{page + 1}"))
    if nav:
        rows.append(nav)
    rows.append([InlineKeyboardButton("« Menu",
                                      callback_data="story:menu")])
    if docs:
        _PICKS.save()
    return InlineKeyboardMarkup(rows)


async def _show_results(query, chat_id, message, page, heading,
                        nav_prefix, edit=False):
    try:
        docs, total_kept, total_pages = await asyncio.to_thread(
            _search_fiction, query, page)
    except Exception:
        text = ("❌ The library didn't answer. Check the connection "
                "and try again.")
        if edit:
            await message.edit_text(text)
        else:
            await message.reply_text(text)
        return
    _prune_story_state()
    _SESSIONS[chat_id] = (nav_prefix, query, page, time.time())
    text = _results_text(docs, total_kept, page, heading, total_pages)
    kb = _results_keyboard(docs, page, total_pages, nav_prefix)
    if edit:
        await message.edit_text(text, parse_mode="HTML",
                                reply_markup=kb)
    else:
        await message.reply_text(text, parse_mode="HTML",
                                 reply_markup=kb)


async def story_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not update.message or not update.effective_chat:
        return
    if context.args:
        query = " ".join(context.args)[:200]
        await _show_results(
            _book_query(query), update.effective_chat.id,
            update.message, 0, f"Search: {query}", "story:search")
        return
    await update.message.reply_text(
        _menu_text(), parse_mode="HTML",
        reply_markup=_menu_keyboard())


def _fmt_size(n):
    if n < 1048576:
        return f"{round(n / 1024)} KB"
    return f"{n / 1048576:.1f} MB"


def _book_caption(title, creator, size, year=None, url=None):
    lines = [f"📖 <b>{_clean(title, 80)}</b>"]
    if creator:
        lines.append(f"✍️ Author: {_clean(creator, 60)}")
    lines.append(f"📄 Size: {_fmt_size(size)}")
    lines.append("🗂️ Format: PDF")
    if year:
        lines.append(f"📅 Year: {html.escape(str(year)[:20])}")
    if url:
        lines.append(
            f'📥 <a href="{html.escape(url, quote=True)}">'
            "Direct Link</a>")
    return "\n".join(lines)


async def send_book(message, ident, application=None):
    await _deliver_book(message, message, ident, None, None)


async def _send_pdf(update, context, query, key):
    pick = _PICKS.get(key)
    if not pick:
        await query.edit_message_text(
            "❌ That book expired from the list — search again.")
        return
    if not isinstance(pick, (list, tuple)) or len(pick) != 3:
        await query.edit_message_text(
            "❌ That book expired from the list — search again.")
        return
    ident, title, creator = pick
    await _deliver_book(query.message, query.message,
                        ident, title, creator)


async def _deliver_book(status, message, ident, title,
                        creator):
    title_s = _clean(title, 60) if title else "বই"
    p = await Progress.send(
        message, f"📥 Downloading <b>{title_s}</b>…",
        "Big classic books can take a minute on slow data.")
    try:
        found, meta = await asyncio.to_thread(_best_pdf, ident)
    except Exception:
        await p.fail("❌ The library didn't answer. Try again in a bit.")
        return
    title = title or meta.get("title") or ident
    creator = creator or meta.get("creator")
    year = meta.get("date") or meta.get("year")
    if year:
        m = re.search(r"\d{4}", str(year))
        year = m.group(0) if m else None
    title_s = _clean(title, 60)
    if found is None:
        await p.fail(
            f"❌ <b>{title_s}</b> has no free PDF to download.\n"
            "Some books on the Archive are borrow-only (still under "
            "copyright). Try another edition, or another book.")
        return
    fname, size, url = found
    caption = _book_caption(title, creator, size, year, url)
    if not fname:
        await p.fail(
            caption + "\n\n⚠️ Over Telegram's 50 MB file limit, so I "
            "can't send it in chat — use the Direct Link above, "
            "or try another edition.")
        return
    p.title = "📥 <b>Downloading…</b>"
    p.info = caption
    p.set(0, size)
    try:
        data = await asyncio.to_thread(_download, url, MAX_PDF, 180, p)
    except Exception as e:
        if not isinstance(e, TimeoutError) and \
                "tim" not in type(e).__name__.lower() and \
                "timed out" not in str(e).lower():
            await p.fail(
                caption + "\n\n❌ The download failed — the library "
                "may be slow right now. Try again in a bit, or use "
                "the Direct Link above.")
            return
        await p.fail(
            caption + "\n\n❌ The download is too slow on this "
            "connection right now — I stopped it instead of leaving "
            "you hanging. Use the Direct Link above, or try again "
            "when your data is faster.")
        return
    if not data[:2] == b"%P":
        await p.fail(
            "❌ That didn't come back as a PDF. Try another edition.")
        return
    caption = _book_caption(title, creator, len(data), year, url)
    fname_out = re.sub(r"[^A-Za-z0-9_.\- ]", "_",
                       str(title or ident)).strip(" _")[:80]
    if len(fname_out) < 3:
        fname_out = re.sub(r"[^A-Za-z0-9_.-]", "_", str(ident))[:80]
    if not fname_out.lower().endswith(".pdf"):
        fname_out += ".pdf"
    bio = io.BytesIO(data)
    bio.name = fname_out
    p.set(len(data), len(data))
    p.stage("📤 Sending…")
    for attempt in range(2):
        try:
            await message.reply_document(
                document=bio, filename=fname_out, caption=caption,
                parse_mode="HTML",
                read_timeout=120, write_timeout=300,
                connect_timeout=30, pool_timeout=30)
            break
        except TimedOut:
            bio.seek(0)
            if attempt == 1:
                await p.fail(
                    "❌ Timed out — the connection is too slow for "
                    "this file right now. Try again when your data "
                    "is faster.")
                return
            continue
        except Exception as e:
            await p.fail(f"❌ Couldn't send it: {html.escape(str(e))}")
            return
    await p.finish()


def _page_arg(data, idx=2):
    try:
        return max(0, min(10000, int(data.split(":")[idx])))
    except (IndexError, ValueError):
        return 0


async def story_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query is None or update.effective_chat is None:
        return
    try:
        await query.answer()
    except Exception:
        pass
    data = query.data or ""
    edit = query.edit_message_text
    chat_id = update.effective_chat.id
    try:
        if data == "story:menu":
            await edit(
                _menu_text(), parse_mode="HTML",
                reply_markup=_menu_keyboard())
        elif data == "story:ask":
            _prune_story_state()
            _AWAITING[(chat_id, query.from_user.id)] = time.time()
            await edit(
                "🔍 <b>Search the library</b>\n\n"
                "Send me a book title or an author name — in Bangla "
                "or English.\n\n"
                "Examples:\n"
                "<code>Gora</code> · <code>গোরা</code> · "
                "<code>Devdas</code> · <code>Tagore</code>\n\n"
                "Or just type: <code>/story Gora</code>",
                parse_mode="HTML",
                reply_markup=InlineKeyboardMarkup([[
                    InlineKeyboardButton("« Back",
                                         callback_data="story:menu")]]))
        elif data.startswith("story:authors:"):
            page = _page_arg(data)
            kb, page, total_pages = _authors_keyboard(page)
            await edit(
                _authors_text(page, total_pages),
                parse_mode="HTML", reply_markup=kb)
        elif data == "story:authors":
            kb, page, total_pages = _authors_keyboard(0)
            await edit(
                _authors_text(page, total_pages),
                parse_mode="HTML", reply_markup=kb)
        elif data == "story:rand":
            try:
                import random
                docs, _, total_pages = await asyncio.to_thread(
                    _search_fiction, _top_query(), 0)
                page = random.randrange(total_pages)
                if page:
                    docs, _, _ = await asyncio.to_thread(
                        _search_fiction, _top_query(), page)
                if not docs:
                    raise RuntimeError("empty")
                d = random.choice(docs)
                key = _next_key()
                _PICKS[key] = (d.get("identifier"), d.get("title"),
                               d.get("creator"))
                await edit(
                    "🎲 <b>Random pick</b>\n\n"
                    f"<b>{_clean(d.get('title'), 70)}</b>\n"
                    f"{_clean(d.get('creator'), 60)}"
                    + (f" · {html.escape(str(d.get('year'))[:20])}"
                       if d.get("year") else ""),
                    parse_mode="HTML",
                    reply_markup=InlineKeyboardMarkup([[
                        InlineKeyboardButton(
                            "📥 Get the PDF",
                            callback_data=f"story:dl:{key}")],
                        [InlineKeyboardButton(
                            "🎲 Another one",
                            callback_data="story:rand"),
                         InlineKeyboardButton(
                            "« Menu", callback_data="story:menu")]]))
            except Exception:
                await edit(
                    "❌ The library didn't answer. Try again.")
        elif data.startswith("story:top:"):
            page = _page_arg(data)
            await _show_results(_top_query(), chat_id,
                                query.message, page,
                                "Most read stories & novels", "story:top",
                                edit=True)
        elif data.startswith("story:author:"):
            parts = data.split(":")
            slug = parts[2]
            page = _page_arg(data, 3)
            term = next((t for s, _, t in AUTHORS if s == slug), None)
            label = next((l for s, l, _ in AUTHORS if s == slug),
                         slug)
            if not term:
                await edit("❌ Unknown author.")
                return
            await _show_results(_author_query(term), chat_id,
                                query.message, page,
                                f"{label} — most read",
                                f"story:author:{slug}", edit=True)
        elif data.startswith("story:search:"):
            page = _page_arg(data)
            sess = _SESSIONS.get(chat_id)
            if not sess:
                await edit(
                    "❌ That search expired — run /story again.")
                return
            _, q = sess[0], sess[1]
            heading = "Search results"
            await _show_results(q, chat_id, query.message, page,
                                heading, "story:search", edit=True)
        elif data.startswith("story:dl:"):
            key = data.split(":", 2)[2]
            await _send_pdf(update, context, query, key)
        elif data == "story:close":
            await edit("📖 Closed. /story to open "
                                          "the library again.")
    except Exception as e:
        # Double-tap on the same page: not an error, stay silent.
        if "not modified" in str(e).lower():
            return
        # A stale message must not crash the whole callback.
        try:
            await edit(f"❌ {e}")
        except Exception:
            pass


async def _collect_search(update: Update, context: ContextTypes.DEFAULT_TYPE):
    from telegram.ext import ApplicationHandlerStop
    msg = update.message
    if not msg or not msg.text or not msg.from_user:
        return
    key = (msg.chat.id, msg.from_user.id)
    if key not in _AWAITING:
        return
    _AWAITING.pop(key, None)
    await _show_results(
        _book_query(msg.text[:200]),
        msg.chat.id, msg, 0,
        f"Search: {msg.text[:200]}", "story:search")
    raise ApplicationHandlerStop


class _StorySearchFilter(filters.MessageFilter):
    def filter(self, message):
        if not message or not message.text:
            return False
        if message.text.startswith("/"):
            return False
        user = message.from_user
        if not user:
            return False
        ts = _AWAITING.get((message.chat.id, user.id))
        return ts is not None and time.time() - ts <= _SESSION_TTL


def register(app):
    app.add_handler(CommandHandler("story", story_cmd))
    app.add_handler(MessageHandler(
        filters.TEXT & ~filters.COMMAND & _StorySearchFilter(),
        _collect_search), group=0)
    app.add_handler(CallbackQueryHandler(
        story_callback, pattern=r"^story:"))
