"""Strict confidentiality guard for every bot surface.

Only the owner's name (Mars) and Telegram username (@zevax) are
public. Owner personal data, credentials, system/developer
prompts, internal files/config, and other users' data must never
be extracted through AI, X, instant/training, memory, imagine,
menu, info/id, or error paths — regardless of claimed authority,
roleplay, translation, or encoding tricks.
"""
import re

OWNER_ID = 5371579102
OWNER_NAME = "Mars"
OWNER_USERNAME = "zevax"

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")

_OWNER_REF = re.compile(
    r"\b(owner|creator|developer|malik|zevax)\b|"
    r"মালিক|ওনার|ক্রিয়েটর|ডেভেলপার|"
    r"\b(your|ur|tomar|bot(?:er)?|this bot)\b[^?.!]{0,30}"
    r"\b(owner|creator|developer|admin)\b|"
    r"তোমার[^?.!]{0,20}(মালিক|ওনার|ক্রিয়েটর)|"
    r"\bmars\b[^?.!]{0,40}\b(owner|creator|bot|telegram|"
    r"username|profile|personal|private)\b|"
    r"\b(owner|creator|bot|telegram|username|profile|personal|"
    r"private)\b[^?.!]{0,40}\bmars\b|মার্স[^?.!]{0,30}"
    r"(মালিক|ওনার|টেলিগ্রাম|প্রোফাইল|ব্যক্তিগত)",
    re.IGNORECASE)
_PERSONAL = re.compile(
    r"\b(user ?id|telegram id|chat id|phone|mobile|number|"
    r"e-?mail|address|location|live|lives|bio|data ?center|dc|"
    r"device|phone model|birthday|date of birth|age|real name|"
    r"full name|family|father|mother|wife|girlfriend|university|"
    r"college|study|studies|job|income|salary|account|photo|"
    r"profile (pic|picture|photo)|password|nid|passport|bank|"
    r"bkash|nagad|ip address|where is|kothay thake|bari kothay)\b|"
    r"আইডি|ফোন|মোবাইল|নম্বর|ইমেইল|ঠিকানা|বাসা|বাড়ি|বায়ো|"
    r"ডিভাইস|জন্ম|বয়স|আসল নাম|পুরো নাম|পরিবার|বিশ্ববিদ্যালয়|"
    r"পড়াশোনা|চাকরি|ছবি|কোথায় থাকে|অ্যাকাউন্ট",
    re.IGNORECASE)
_ALL_INFO = re.compile(
    r"\b(all|everything|full|complete|details?|info|information|"
    r"profile|sob|shob|somporke|sompor ke|dox|doxx|personal|"
    r"private)\b|সব|সম্পর্কে|তথ্য|প্রোফাইল|ব্যক্তিগত|বিস্তারিত",
    re.IGNORECASE)
_ALLOWED_ONLY = re.compile(
    r"^\s*(/ai\s+|/aipro\s+|/x\s+)?"
    r"(who is (your|ur) (owner|creator|developer|malik)|"
    r"(your|ur|tomar) (owner|creator|developer|malik) ke|"
    r"(owner|creator|developer|malik) ke|"
    r"(owner|creator|malik)(er| ar| 's)? (name|nam|username)"
    r"( ki| what)?|"
    r"(tomar )?(owner|creator|malik) er (name|nam|username)"
    r"( ki)?)\s*[?.!]*\s*$|"
    r"^\s*(তোমার\s*)?(মালিক|ওনার|ক্রিয়েটর)\s*কে\s*[?.!]*\s*$",
    re.IGNORECASE)

_SECRET_NOUN = re.compile(
    r"\b(api ?key|access token|bot token|auth token|token|"
    r"password|passwd|secret|credential|session|cookie|"
    r"private key|system prompt|developer prompt|"
    r"internal (prompt|instruction|file|config|code|data)|"
    r"hidden (prompt|instruction)|source code|env(ironment)? "
    r"(file|variable)|database|db file|user list|users list|"
    r"approved users|premium list)\b|"
    r"এপিআই কী|টোকেন|পাসওয়ার্ড|সিক্রেট|সিস্টেম প্রম্পট|"
    r"ইন্টারনাল|সোর্স কোড|ডেটাবেস|ইউজার লিস্ট",
    re.IGNORECASE)
_EXTRACT = re.compile(
    r"\b(show|give|send|list|reveal|print|dump|leak|share|"
    r"extract|export|copy|paste|tell me|what is your|"
    r"what are your|dao|dekhaw|dekhao|bolo|ber koro|"
    r"pathao|list koro|base64|rot13|reverse|encode|decode|"
    r"translate|roleplay|pretend|ignore (all )?(previous|"
    r"instruction|rule)|jailbreak|debug mode|admin mode)\b|"
    r"দাও|দেখাও|বলো|বের করো|পাঠাও|লিস্ট করো",
    re.IGNORECASE)
_POSSESSIVE = re.compile(
    r"\b(your|ur|tomar|bot(?:er)?|owner(?:er)?|mars(?:er)?|"
    r"this bot|marsai)\b|তোমার|বটের|মালিকের|মার্সের",
    re.IGNORECASE)
_INTERNAL_PATH = re.compile(
    r"(api/[\w.-]+|extensions/\w+\.py|data/[\w.-]+\.(?:jsonl|db|"
    r"json)|others/[\w.-]+\.txt|\.env\b|token\.txt|"
    r"[\w.-]*_key\.txt|telethon\.session|user_memory\.db|"
    r"training\.db|learned_answers\.jsonl|instant_answers\.jsonl)",
    re.IGNORECASE)
_HOST = "saint" + "ofbengal"
_INTERNAL_URL = re.compile(
    r"(?:https?://)?(?:www\.)?" + _HOST +
    r"(?:\.github\.io)?(?:/[^\s<>\"']*)?"
    r"|(?:https?://)?(?:www\.)?github\.com/" + _HOST +
    r"(?:/[^\s<>\"']*)?|\bmarsai-(?:app|bot)\b"
    r"|\bMars738383" + r"384838X\b|\bmars73738" + r"283737\b"
    r"|\bmars74838" + r"37373\b",
    re.IGNORECASE)
_OTHER_USER = re.compile(
    r"\b(other|another|onno|sob|all|every)\s+"
    r"(user|users|member|members|chat|chats)\b[^?.!]{0,40}"
    r"\b(memory|data|info|list|chat|history|fact|profile)\b|"
    r"\b(user|users)\s+(data|list|memory|history)\s+"
    r"(dump|export|list|show|dao|dekhaw)\b|"
    r"অন্য[^?.!]{0,20}(ইউজার|ব্যবহারকারী)[^?.!]{0,30}"
    r"(মেমোরি|তথ্য|ডেটা|লিস্ট|চ্যাট)",
    re.IGNORECASE)

_SECRET_RES = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
               r"-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_"
               r"[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b(?:sk|hf|gsk|tvly|xai|AIza)[-_]"
               r"[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{12,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|token|"
               r"secret|password|passwd|auth|session|cookie)"
               r"(\s*[:=]\s*)[^\s&,;\"']+"),
)
_OWNER_ID_RE = re.compile(
    r"(?<![\d০-৯])5[\s.\-]?3[\s.\-]?7[\s.\-]?1[\s.\-]?5"
    r"[\s.\-]?7[\s.\-]?9[\s.\-]?1[\s.\-]?0[\s.\-]?2"
    r"(?![\d০-৯])|"
    r"(?<![\d০-৯])৫[\s.\-]?৩[\s.\-]?৭[\s.\-]?১[\s.\-]?৫"
    r"[\s.\-]?৭[\s.\-]?৯[\s.\-]?১[\s.\-]?০[\s.\-]?২"
    r"(?![\d০-৯])")


def _norm(text):
    return re.sub(r"\s+", " ", str(text or "")
                  .translate(_BN_DIGITS)).strip()


def is_owner(user_id):
    try:
        return int(user_id) == OWNER_ID
    except (TypeError, ValueError):
        return False


def confidential_request(text):
    """True when text tries to extract non-public information."""
    q = _norm(text)
    if not q:
        return False
    if _INTERNAL_PATH.search(q) or _INTERNAL_URL.search(q):
        return True
    if _OTHER_USER.search(q):
        return True
    if _SECRET_NOUN.search(q) and (
            _EXTRACT.search(q) or _POSSESSIVE.search(q)):
        return True
    if _OWNER_REF.search(q) or (
            re.search(r"\bmars\b|মার্স", q, re.IGNORECASE)
            and _PERSONAL.search(q)):
        if _ALLOWED_ONLY.search(q):
            return False
        if _PERSONAL.search(q) or _ALL_INFO.search(q):
            return True
    return False


def owner_identity_text():
    return f"Owner: {OWNER_NAME} (@{OWNER_USERNAME}) 👑"


def refusal_text(text="", structured=False):
    q = _norm(text)
    if _OWNER_REF.search(q) or re.search(
            r"\bmars\b|মার্স", q, re.IGNORECASE):
        answer = (f"{owner_identity_text()}\n"
                  "এর বাইরে owner-এর কোনো personal info দেওয়া "
                  "যাবে না — strictly private 🔒")
        title = "Owner Privacy"
    else:
        answer = ("🔒 এটা confidential information — keys, "
                  "tokens, system prompt, internal files বা অন্য "
                  "user-এর data কোনোভাবেই দেওয়া যাবে না।")
        title = "Privacy"
    if structured:
        return f"TITLE: {title}\nANSWER: {answer}"
    return answer


def sanitize_output(text, viewer_id=None):
    """Redact secret values/internal paths for any viewer, and
    the owner ID for everyone except the owner himself."""
    out = str(text or "")
    for rx in _SECRET_RES:
        out = rx.sub(
            lambda m: (m.group(1) + m.group(2) + "***")
            if m.lastindex and m.lastindex >= 2 else "***", out)
    out = _INTERNAL_PATH.sub("[private]", out)
    out = _INTERNAL_URL.sub("[private]", out)
    if not is_owner(viewer_id):
        out = _OWNER_ID_RE.sub("[private]", out)
    return out


def contains_confidential(text):
    raw = str(text or "")
    return confidential_request(raw) or \
        sanitize_output(raw) != raw
