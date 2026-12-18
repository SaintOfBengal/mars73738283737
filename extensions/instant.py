import json
import os
import re
import threading
import unicodedata
from collections import Counter, defaultdict
from datetime import date, datetime
from difflib import SequenceMatcher
from pathlib import Path
from zoneinfo import ZoneInfo

__all__ = ["lookup", "stats", "reload", "set_data_path"]
try:
    from extensions import privacy as _privacy
except ImportError:
    import privacy as _privacy

_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT = _ROOT / "data" / "instant_answers.jsonl"
_lock = threading.Lock()
_override = None
_loaded = False
_records = []
_exact = {}
_token_index = defaultdict(set)
_trigram_index = defaultdict(set)
_alias_count = 0

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_STOP = set(
    "what when where who whom whose why how which is are was were do does did "
    "the a an of in on at for to from by with about tell me please kindly give show "
    "ki kobe kothay keno kivabe konta koto kokhon ke er e te o ebong ar hoy holo "
    "bolo bolen bolun jante chai "
    "কি কবে কোথায় কেন কীভাবে কিভাবে কোন কোনটি কত কখন কে এর এ তে ও এবং আর হয় হলো বলো বলুন জানতে চাই".split()
)
_NEG = set(
    "not no never neither nor cannot cant dont doesnt didnt isnt arent wasnt werent "
    "wont wouldnt couldnt shouldnt havent hasnt hadnt prohibited forbidden "
    "na noy nei nai nishedh "
    "না নয় নয় নেই নাই নিষেধ হয়নি হয়না যাবেনা হবেনা পারবেনা চলবেনা করবেনা".split()
)
_FRESH_WORDS = set(
    "today now latest current currently live tonight tomorrow recent recently "
    "ajke ekhon bortoman sorboshesh taja live "
    "আজ আজকে আজকের এখন এখনকার বর্তমান বর্তমানে সর্বশেষ তাজা লাইভ চলতি সম্প্রতি".split()
)
_FRESH_PHRASES = (
    "right now", "at the moment", "as of now", "up to date", "up-to-date",
    "verify again", "re verify", "reverify", "check again", "new source",
    "fresh source", "latest source", "আবার যাচাই", "নতুন সূত্র", "আবার চেক",
    "আবার দেখে বলো", "notun sutro", "abar jachai",
)
_CURRENT_TOPICS = set(
    "price prices weather temperature score scores news headline headlines "
    "dam abhawa khobor "
    "দাম মূল্য আবহাওয়া তাপমাত্রা স্কোর খবর সংবাদ".split()
)
_DEFINITION = set("meaning definition define মানে অর্থ কাকে".split())
_BANK = set("bank ব্যাংক".split())
_OPEN_CLOSED = set("open closed khola bondho খোলা বন্ধ".split())
_SCHEDULE = set("when কখন kokhon koytay কয়টায় time সময়".split())
_COUNTRIES = {
    "bangladesh": ("bangladesh", "বাংলাদেশ"),
    "india": ("india", "bharat", "ভারত"),
    "pakistan": ("pakistan", "পাকিস্তান"),
    "nepal": ("nepal", "নেপাল"),
    "bhutan": ("bhutan", "ভুটান"),
    "sri lanka": ("sri lanka", "শ্রীলঙ্কা"),
    "myanmar": ("myanmar", "burma", "মিয়ানমার"),
    "china": ("china", "চীন"),
    "japan": ("japan", "জাপান"),
    "usa": ("usa", "united states", "america", "আমেরিকা", "যুক্তরাষ্ট্র"),
    "uk": ("uk", "united kingdom", "england", "britain", "ইংল্যান্ড", "যুক্তরাজ্য"),
    "canada": ("canada", "কানাডা"),
    "australia": ("australia", "অস্ট্রেলিয়া"),
    "germany": ("germany", "জার্মানি"),
    "france": ("france", "ফ্রান্স"),
    "italy": ("italy", "ইতালি"),
    "spain": ("spain", "স্পেন"),
    "russia": ("russia", "রাশিয়া"),
    "ukraine": ("ukraine", "ইউক্রেন"),
    "israel": ("israel", "ইসরায়েল"),
    "palestine": ("palestine", "ফিলিস্তিন"),
    "saudi arabia": ("saudi arabia", "সৌদি আরব"),
    "uae": ("uae", "united arab emirates", "আমিরাত"),
    "qatar": ("qatar", "কাতার"),
    "malaysia": ("malaysia", "মালয়েশিয়া"),
    "singapore": ("singapore", "সিঙ্গাপুর"),
    "thailand": ("thailand", "থাইল্যান্ড"),
    "indonesia": ("indonesia", "ইন্দোনেশিয়া"),
    "south korea": ("south korea", "korea", "কোরিয়া"),
}
_COUNTRY_CODES = {
    "bd": "bangladesh", "in": "india", "pk": "pakistan", "np": "nepal",
    "bt": "bhutan", "lk": "sri lanka", "mm": "myanmar", "cn": "china",
    "jp": "japan", "us": "usa", "gb": "uk", "ca": "canada", "au": "australia",
    "de": "germany", "fr": "france", "it": "italy", "es": "spain",
    "ru": "russia", "ua": "ukraine", "il": "israel", "ps": "palestine",
    "sa": "saudi arabia", "ae": "uae", "qa": "qatar", "my": "malaysia",
    "sg": "singapore", "th": "thailand", "id": "indonesia", "kr": "south korea",
}
_BANGLISH_STRONG = set(
    "kobe kivabe kothay keno ache ase hobe bolo bolen ajke ekhon bangladesher "
    "dibosh dibos sarkar shorkar ain dhara mamla porikkha chakri koto lagbe "
    "kokhon konta kader kivabe janen jani chai".split()
)
_BANGLISH_WEAK = set("ki na nei noy eta oita seta ami tumi apni amar tomar taka kar".split())
_FOLLOWUP = set(
    "it that this those these eta oita seta etar otar tar er সেটা এটা ওটা তার এর এটি সেটি".split()
)
_NUM_RE = re.compile(r"\d+(?:\.\d+)?(?:[a-z\u0980-\u09ff](?![a-z\u0980-\u09ff]))?")
_BN_RE = re.compile(r"[\u0980-\u09ff]")


def _normalize(text):
    s = unicodedata.normalize("NFKC", str(text or "")).casefold()
    s = s.translate(_BN_DIGITS).replace("\u200c", "").replace("\u200d", "").replace("\ufeff", "")
    s = re.sub(r"\b(section|article|ধারা|অনুচ্ছেদ)\s+(\d+)\s+([a-z])\b", r"\1 \2\3", s)
    s = re.sub(r"(\d)-([a-z])\b", r"\1\2", s)
    s = s.replace("'", "").replace("’", "")
    s = re.sub(r"[^\w\s]", " ", s, flags=re.UNICODE)
    return re.sub(r"[\s_]+", " ", s).strip()


def _tokens(norm):
    return norm.split() if norm else []


def _content(norm):
    return [t for t in _tokens(norm) if t not in _STOP]


def _numbers(norm):
    return set(_NUM_RE.findall(norm))


def _has_neg(norm):
    toks = set(_tokens(norm))
    return bool(toks & _NEG) or "not allowed" in norm or "যাবে না" in norm


def _countries_in(norm):
    padded = f" {norm} "
    return {name for name, aliases in _COUNTRIES.items()
            if any(f" {a} " in padded for a in aliases)}


def _scope_country(record):
    scope = record.get("scope") if isinstance(record.get("scope"), dict) else {}
    raw = scope.get("country")
    if isinstance(raw, (list, tuple)):
        raw = raw[0] if raw else None
    if not raw:
        return None
    key = _normalize(raw)
    if key in _COUNTRY_CODES:
        return _COUNTRY_CODES[key]
    found = _countries_in(key)
    return next(iter(found)) if found else key


def _is_fresh(norm):
    toks = set(_tokens(norm))
    if toks & _FRESH_WORDS:
        return True
    if any(p in norm for p in _FRESH_PHRASES):
        return True
    if toks & _BANK and toks & _OPEN_CLOSED and not (toks & _SCHEDULE):
        return True
    if toks & _CURRENT_TOPICS and not (toks & _DEFINITION):
        years = [int(n) for n in _numbers(norm) if re.fullmatch(r"(?:19|20)\d\d", n)]
        today_year = datetime.now(ZoneInfo("Asia/Dhaka")).year
        if not years or max(years) >= today_year:
            return True
    return False


def _expired(record, today):
    raw = record.get("expires")
    if raw in (None, ""):
        return False
    try:
        return date.fromisoformat(str(raw)[:10]) < today
    except ValueError:
        return True


def _path():
    if _override:
        return Path(_override)
    env = os.environ.get("MARS_INSTANT_DATA")
    return Path(env) if env else _DEFAULT


def _learned_path():
    env = os.environ.get("MARS_LEARNED_DATA")
    return Path(env) if env else _ROOT / "data" / "learned_answers.jsonl"


def _load():
    global _loaded, _records, _exact, _token_index, _trigram_index, _alias_count
    today = datetime.now(ZoneInfo("Asia/Dhaka")).date()
    records, exact, seen_ids = [], {}, set()
    token_index, trigram_index = defaultdict(set), defaultdict(set)
    alias_count = 0
    try:
        lines = _path().read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
        packed = _path().with_suffix(".jsonl.gz.b64")
        try:
            import base64, gzip
            lines = gzip.decompress(base64.b64decode(
                packed.read_text(encoding="utf-8"))).decode(
                "utf-8").splitlines()
        except Exception:
            pass
    if not _override:
        # Training Grounds learned bank merges over the base set.
        try:
            lines += _learned_path().read_text(
                encoding="utf-8").splitlines()
        except OSError:
            pass
    for line in lines:
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except ValueError:
            continue
        if not isinstance(rec, dict) or str(rec.get("status", "")).casefold() != "verified":
            continue
        if _expired(rec, today) or not rec.get("id") or not rec.get("question"):
            continue
        answers = rec.get("answers")
        if not isinstance(answers, dict) or not any(
                isinstance(v, str) and v.strip() for v in answers.values()):
            continue
        if rec["id"] in seen_ids:
            continue
        seen_ids.add(rec["id"])
        aliases = [a for a in rec.get("aliases") or [] if isinstance(a, str) and a.strip()]
        alias_count += len(aliases)
        variants = []
        for text in [rec["question"], *aliases]:
            norm = _normalize(text)
            content = _content(norm)
            if norm and content:
                variants.append({
                    "norm": norm, "tokens": content,
                    "numbers": _numbers(norm), "neg": _has_neg(norm),
                })
        if not variants:
            continue
        idx = len(records)
        records.append({
            "record": rec, "variants": variants,
            "numbers": set().union(*(v["numbers"] for v in variants)),
            "country": _scope_country(rec),
        })
        for variant in variants:
            key = variant["norm"]
            if key in exact and exact[key] != idx:
                exact[key] = -1
            elif exact.get(key) != -1:
                exact[key] = idx
            for tok in set(variant["tokens"]):
                token_index[tok].add(idx)
                if len(tok) >= 4:
                    for i in range(len(tok) - 2):
                        trigram_index[tok[i:i + 3]].add(idx)
    _records = records
    _exact = {k: v for k, v in exact.items() if v >= 0}
    _token_index, _trigram_index = token_index, trigram_index
    _alias_count = alias_count
    _loaded = True


def _ensure():
    if not _loaded:
        with _lock:
            if not _loaded:
                _load()


def set_data_path(path):
    global _override, _loaded
    with _lock:
        _override = str(path) if path else None
        _loaded = False


def reload(path=None):
    global _override
    with _lock:
        if path:
            _override = str(path)
        _load()
    return stats()


def stats():
    _ensure()
    return {"entries": len(_records), "aliases": _alias_count, "loaded": _loaded}


def _fold(tok):
    for a, b in (("ph", "f"), ("sh", "s"), ("ch", "c"), ("kh", "k"), ("gh", "g"),
                 ("bh", "b"), ("dh", "d"), ("th", "t"), ("jh", "j")):
        tok = tok.replace(a, b)
    return re.sub(r"(.)\1+", r"\1", tok)


def _token_sim(a, b):
    if a == b:
        return 1.0
    if any(c.isdigit() for c in a) or any(c.isdigit() for c in b):
        return 0.0
    if min(len(a), len(b)) < 3 or abs(len(a) - len(b)) > 3:
        return 0.0
    sim = max(SequenceMatcher(None, a, b).ratio(),
              SequenceMatcher(None, _fold(a), _fold(b)).ratio())
    return sim if sim >= 0.80 else 0.0


def _score(query_tokens, variant_tokens):
    pairs = []
    for i, q in enumerate(query_tokens):
        for j, v in enumerate(variant_tokens):
            sim = _token_sim(q, v)
            if sim:
                pairs.append((sim, i, j))
    pairs.sort(reverse=True)
    used_q, used_v, matched = set(), set(), 0.0
    for sim, i, j in pairs:
        if i not in used_q and j not in used_v:
            used_q.add(i)
            used_v.add(j)
            matched += sim
    if not matched:
        return 0.0
    dice = 2 * matched / (len(query_tokens) + len(variant_tokens))
    containment = matched / min(len(query_tokens), len(variant_tokens))
    jaccard = matched / (len(query_tokens) + len(variant_tokens) - matched)
    return 0.55 * dice + 0.30 * containment + 0.15 * jaccard


def _detect_language(norm, explicit=None):
    if explicit:
        key = str(explicit).casefold()
        if key in ("bn", "bangla", "bengali"):
            return "bn"
        if key in ("banglish", "roman", "roman_bangla"):
            return "banglish"
        if key in ("en", "english"):
            return "en"
    bn = len(_BN_RE.findall(norm))
    latin = sum(c.isascii() and c.isalpha() for c in norm)
    if bn >= 3 or (bn and bn >= latin):
        return "bn"
    toks = set(_tokens(norm))
    if toks & _BANGLISH_STRONG or len(toks & _BANGLISH_WEAK) >= 2:
        return "banglish"
    return "en"


def _result(entry, score, language):
    rec = entry["record"]
    answers = rec["answers"]
    picked = None
    for key in dict.fromkeys([language, "en", "bn", "banglish", *answers]):
        value = answers.get(key)
        if isinstance(value, str) and value.strip():
            picked = key
            break
    return {
        "id": rec.get("id"),
        "category": rec.get("category"),
        "answer": _privacy.sanitize_output(answers[picked]),
        "language": picked,
        "source": rec.get("source"),
        "score": round(float(score), 4),
        "record": rec,
    }


def _eligible(entry, query_numbers, query_countries):
    if not query_numbers <= entry["numbers"]:
        return False
    country = entry["country"]
    if country and query_countries and query_countries != {country}:
        return False
    return True


def _lookup(text, language=None, fresh_text=None):
    norm = _normalize(text)
    if not norm or _is_fresh(_normalize(fresh_text) if fresh_text is not None else norm):
        return None
    _ensure()
    if not _records:
        return None
    lang = _detect_language(norm, language)
    query_numbers = _numbers(norm)
    query_countries = _countries_in(norm)
    query_neg = _has_neg(norm)

    exact_idx = _exact.get(norm)
    if exact_idx is not None:
        entry = _records[exact_idx]
        if _eligible(entry, query_numbers, query_countries):
            return _result(entry, 1.0, lang)

    content = _content(norm)
    if not content:
        return None
    overlap = Counter()
    for tok in set(content):
        for idx in _token_index.get(tok, ()):
            overlap[idx] += 3
        if len(tok) >= 4:
            hits = Counter()
            for i in range(len(tok) - 2):
                for idx in _trigram_index.get(tok[i:i + 3], ()):
                    hits[idx] += 1
            for idx, n in hits.items():
                if n >= 2:
                    overlap[idx] += 1
    shortlist = [idx for idx, _ in overlap.most_common(400)]
    scored = []
    for idx in shortlist:
        entry = _records[idx]
        if not _eligible(entry, query_numbers, query_countries):
            continue
        best = 0.0
        for variant in entry["variants"]:
            if variant["neg"] != query_neg:
                continue
            if not variant["numbers"] <= query_numbers:
                continue
            best = max(best, _score(content, variant["tokens"]))
        if best:
            scored.append((best, idx))
    if not scored:
        return None
    scored.sort(reverse=True)
    best_score, best_idx = scored[0]
    second = scored[1][0] if len(scored) > 1 else 0.0
    if best_score < 0.85 or best_score - second < 0.03:
        return None
    return _result(_records[best_idx], best_score, lang)


def _last_user(history):
    if not history:
        return None
    if isinstance(history, str):
        return history
    for item in reversed(list(history)):
        if isinstance(item, str):
            if item.strip():
                return item
        elif isinstance(item, dict):
            role = str(item.get("role") or item.get("sender") or "").casefold()
            if role and role not in ("user", "human"):
                continue
            for key in ("content", "text", "message"):
                if isinstance(item.get(key), str) and item[key].strip():
                    return item[key]
        elif isinstance(item, (list, tuple)) and len(item) >= 2:
            if str(item[0]).casefold() in ("user", "human") and isinstance(item[1], str):
                return item[1]
    return None


def lookup(question, history=None, language=None):
    if not question or not str(question).strip():
        return None
    if _privacy.confidential_request(question):
        return None
    direct = _lookup(question, language)
    if direct:
        return direct
    norm = _normalize(question)
    toks = _tokens(norm)
    short = len(toks) <= 4 or (len(toks) <= 7 and bool(set(toks) & _FOLLOWUP))
    if not short or _is_fresh(norm):
        return None
    last = _last_user(history)
    if not last or _normalize(last) == norm:
        return None
    return _lookup(f"{last} {question}", language, fresh_text=question)
