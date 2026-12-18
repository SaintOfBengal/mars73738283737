import asyncio
import contextvars
import hashlib
import html as _html
import io
import ipaddress
import json
import logging
import os
import platform
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from collections import OrderedDict, deque
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlparse
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

DHAKA_TZ = ZoneInfo("Asia/Dhaka")


def real_name(user, fallback=""):
    if user is None:
        return fallback
    get = user.get if isinstance(user, dict) else (
        lambda k, d=None: getattr(user, k, d))
    name = get("full_name") or " ".join(
        x for x in (get("first_name"), get("last_name")) if x)
    return name or fallback


def state_path(name):
    return Path(__file__).resolve().parent.parent / name


def backup_corrupt_state(path):
    try:
        backup = path.with_suffix(f".corrupt-{int(time.time())}.json")
        n = 1
        while backup.exists():
            backup = path.with_suffix(
                f".corrupt-{int(time.time())}-{n}.json")
            n += 1
        path.rename(backup)
        logger.warning("corrupt %s kept as %s", path.name, backup.name)
        return backup
    except Exception:
        return None


def load_json_state(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception:
        backup_corrupt_state(path)
        return None
    if not isinstance(data, dict):
        backup_corrupt_state(path)
        return None
    return data


def save_json_state(path, data, mode=None, indent=None, fsync=True):
    if path.is_symlink():
        path = path.resolve()
    tmp = None
    try:
        text = json.dumps(data, ensure_ascii=False, indent=indent)
        tmp = path.with_name(
            f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(text)
            fh.flush()
            if fsync:
                os.fsync(fh.fileno())
        if mode is not None:
            try:
                os.chmod(tmp, mode)
            except OSError:
                pass
        os.replace(tmp, path)
        if not fsync:
            return True
        try:
            dfd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(dfd)
            finally:
                os.close(dfd)
        except OSError:
            pass
        return True
    except Exception as e:
        logger.warning("state save failed %s: %s", path.name, e)
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except Exception:
                pass
        return False


def _enc(value):
    if isinstance(value, tuple):
        return {"__t": [_enc(v) for v in value]}
    if isinstance(value, (set, frozenset)):
        return {"__s": [_enc(v) for v in value]}
    if isinstance(value, dict):
        return {str(k): _enc(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_enc(v) for v in value]
    return value


def _dec(value, save):
    if isinstance(value, dict):
        if set(value) == {"__t"} and isinstance(value["__t"], list):
            return tuple(_dec(v, save) for v in value["__t"])
        if set(value) == {"__s"} and isinstance(value["__s"], list):
            return _TrackedSet((_dec(v, save) for v in value["__s"]),
                               save)
        return _TrackedDict(
            {k: _dec(v, save) for k, v in value.items()}, save)
    if isinstance(value, list):
        return _TrackedList((_dec(v, save) for v in value), save)
    return value


class _TrackedDict(dict):
    def __init__(self, data, save):
        super().__init__(data)
        self._save = save

    def __setitem__(self, k, v):
        super().__setitem__(k, _dec(_enc(v), self._save)
                            if isinstance(v, (dict, list, set, tuple))
                            else v)
        self._save()

    def __delitem__(self, k):
        super().__delitem__(k)
        self._save()

    def pop(self, *a):
        out = super().pop(*a)
        self._save()
        return out

    def clear(self):
        super().clear()
        self._save()

    def setdefault(self, k, default=None):
        if k not in self:
            self[k] = default
        return self[k]

    def update(self, *a, **kw):
        for k, v in dict(*a, **kw).items():
            dict.__setitem__(self, k, _dec(_enc(v), self._save)
                             if isinstance(v, (dict, list, set, tuple))
                             else v)
        self._save()

    def popitem(self):
        out = super().popitem()
        self._save()
        return out

    def __ior__(self, other):
        self.update(other)
        return self


class _TrackedList(list):
    def __init__(self, data, save):
        super().__init__(data)
        self._save = save

    def _wrap(self, v):
        return (_dec(_enc(v), self._save)
                if isinstance(v, (dict, list, set, tuple)) else v)

    def append(self, v):
        super().append(self._wrap(v))
        self._save()

    def extend(self, vs):
        super().extend(self._wrap(v) for v in vs)
        self._save()

    def insert(self, i, v):
        super().insert(i, self._wrap(v))
        self._save()

    def remove(self, v):
        super().remove(v)
        self._save()

    def pop(self, i=-1):
        out = super().pop(i)
        self._save()
        return out

    def clear(self):
        super().clear()
        self._save()

    def __setitem__(self, i, v):
        if isinstance(i, slice):
            super().__setitem__(i, [self._wrap(x) for x in v])
        else:
            super().__setitem__(i, self._wrap(v))
        self._save()

    def __delitem__(self, i):
        super().__delitem__(i)
        self._save()

    def __iadd__(self, vs):
        self.extend(vs)
        return self

    def sort(self, *a, **kw):
        super().sort(*a, **kw)
        self._save()

    def reverse(self):
        super().reverse()
        self._save()


class _TrackedSet(set):
    def __init__(self, data, save):
        super().__init__(data)
        self._save = save

    def add(self, v):
        super().add(v)
        self._save()

    def discard(self, v):
        super().discard(v)
        self._save()

    def remove(self, v):
        super().remove(v)
        self._save()

    def clear(self):
        super().clear()
        self._save()

    def update(self, *a):
        super().update(*a)
        self._save()

    def pop(self):
        out = super().pop()
        self._save()
        return out

    def intersection_update(self, *a):
        super().intersection_update(*a)
        self._save()

    def difference_update(self, *a):
        super().difference_update(*a)
        self._save()

    def symmetric_difference_update(self, other):
        super().symmetric_difference_update(other)
        self._save()

    def __ior__(self, other):
        self.update(other)
        return self

    def __iand__(self, other):
        self.intersection_update(other)
        return self

    def __isub__(self, other):
        self.difference_update(other)
        return self

    def __ixor__(self, other):
        self.symmetric_difference_update(other)
        return self


class PersistedDict(dict):
    """Dict persisted to JSON beside main.py on every mutation.

    Tuple/int/str keys and tuple/set values survive a restart, so
    pending menus, sessions and awaiting-input state keep working
    on the old chat buttons after the bot comes back.
    """

    def __init__(self, filename):
        super().__init__()
        self.path = state_path(filename)
        self.meta = {}
        data = load_json_state(self.path)
        if isinstance(data, dict):
            if isinstance(data.get("meta"), dict):
                self.meta = data["meta"]
            for pair in data.get("entries") or []:
                if isinstance(pair, list) and len(pair) == 2:
                    try:
                        dict.__setitem__(
                            self, _dec(pair[0], self.save),
                            _dec(pair[1], self.save))
                    except Exception:
                        logger.warning(
                            "skipping bad entry in %s", filename)

    def save(self):
        save_json_state(self.path, {
            "entries": [[_enc(k), _enc(v)] for k, v in self.items()],
            "meta": self.meta})

    def __setitem__(self, k, v):
        dict.__setitem__(self, k, _dec(_enc(v), self.save)
                         if isinstance(v, (dict, list, set, tuple))
                         else v)
        self.save()

    def __delitem__(self, k):
        dict.__delitem__(self, k)
        self.save()

    def pop(self, *a):
        out = dict.pop(self, *a)
        self.save()
        return out

    def clear(self):
        dict.clear(self)
        self.save()

    def setdefault(self, k, default=None):
        if k not in self:
            self[k] = default
        return self[k]

    def update(self, *a, **kw):
        for k, v in dict(*a, **kw).items():
            dict.__setitem__(self, k, _dec(_enc(v), self.save)
                             if isinstance(v, (dict, list, set, tuple))
                             else v)
        self.save()

    def popitem(self):
        out = dict.popitem(self)
        self.save()
        return out

    def __ior__(self, other):
        self.update(other)
        return self


# ---------------------------------------------------------------- core ---
# Shared infrastructure: structured logging with secret redaction, TTL
# cache, per-user flood limits, pooled HTTP with bounded retries, safe
# global error handling, health diagnostics and shutdown hooks. Every
# extension may import these; nothing here sends progress/status text.

_SECRET_RES = (
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?"
               r"-----END [A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"\b\d{6,}:[A-Za-z0-9_-]{30,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|github_pat)_"
               r"[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\b(?:sk|hf|gsk|tvly|xai)[-_][A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[A-Za-z0-9_-]{20,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._-]{12,}"),
    re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|token|"
               r"secret|password|passwd|auth|session|cookie)"
               r"(\s*[:=]\s*)[^\s&,;\"']+"),
    re.compile(r"(?i)(api/[\w.-]+|extensions/\w+\.py|"
               r"data/[\w.-]+\.(?:jsonl|db|json)|"
               r"others/[\w.-]+\.txt|\.env\b|token\.txt|"
               r"[\w.-]*_key\.txt|telethon\.session)"),
    re.compile(r"(?<![\d০-৯])5371579102(?![\d০-৯])|"
               r"(?<![\d০-৯])৫৩৭১৫৭৯১০২(?![\d০-৯])"),
)


def redact_secrets(text):
    out = str(text or "")
    for rx in _SECRET_RES:
        out = rx.sub(lambda m: (m.group(1) + m.group(2) + "***")
                     if m.lastindex and m.lastindex >= 2 else "***", out)
    return out


_LOG_CTX = contextvars.ContextVar("mars_log_ctx", default=None)


@contextmanager
def log_context(**fields):
    merged = dict(_LOG_CTX.get() or {})
    merged.update({k: v for k, v in fields.items() if v is not None})
    token = _LOG_CTX.set(merged)
    try:
        yield
    finally:
        _LOG_CTX.reset(token)


class _RedactFilter(logging.Filter):
    def filter(self, record):
        try:
            record.msg = redact_secrets(record.getMessage())
            record.args = ()
        except Exception:
            pass
        return True


class _StructuredFormatter(logging.Formatter):
    def __init__(self, as_json=False):
        super().__init__()
        self.as_json = as_json

    def format(self, record):
        fields = dict(_LOG_CTX.get() or {})
        for key in ("event", "user_id", "chat_id", "update_id",
                    "fingerprint", "extension", "duration_ms"):
            if hasattr(record, key):
                fields[key] = getattr(record, key)
        message = redact_secrets(record.getMessage())
        exc = ""
        if record.exc_info and record.exc_info[0] is not None:
            exc = redact_secrets(self.formatException(record.exc_info))
        if self.as_json:
            payload = {
                "ts": datetime.fromtimestamp(
                    record.created, DHAKA_TZ).isoformat(),
                "level": record.levelname, "logger": record.name,
                "msg": message, **fields}
            if exc:
                payload["exc"] = exc
            return json.dumps(payload, ensure_ascii=False, default=str)
        stamp = datetime.fromtimestamp(
            record.created, DHAKA_TZ).strftime("%Y-%m-%d %H:%M:%S")
        ctx = " ".join(f"{k}={v}" for k, v in fields.items())
        line = f"{stamp} {record.levelname:<7} {record.name}"
        if ctx:
            line += f" [{ctx}]"
        line += f" {message}"
        return line + (f"\n{exc}" if exc else "")


_LOGGING_READY = False


def setup_logging(level=None):
    """Idempotent structured logging; JSON via MARS_LOG_JSON=1."""
    global _LOGGING_READY
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, "_mars_core", False):
            root.removeHandler(handler)
    handler = logging.StreamHandler(sys.stderr)
    handler._mars_core = True
    handler.setFormatter(_StructuredFormatter(
        as_json=os.getenv("MARS_LOG_JSON", "") == "1"))
    handler.addFilter(_RedactFilter())
    root.addHandler(handler)
    root.setLevel(level or os.getenv("MARS_LOG_LEVEL", "INFO"))
    for noisy in ("httpx", "httpcore", "telegram.ext.ExtBot"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    _LOGGING_READY = True
    return root


_METRICS = {"updates": 0, "commands": 0, "callbacks": 0,
            "rate_limited": 0, "errors": 0, "owner_alerts": 0}
_METRICS_LOCK = threading.Lock()


def _metric(name, amount=1):
    with _METRICS_LOCK:
        _METRICS[name] = _METRICS.get(name, 0) + amount


def metrics_snapshot():
    with _METRICS_LOCK:
        return dict(_METRICS)


class TTLCache:
    """Thread-safe LRU cache with per-entry TTL and hit stats."""

    def __init__(self, maxsize=512, default_ttl=300.0, name="cache"):
        self.maxsize = max(1, int(maxsize))
        self.default_ttl = float(default_ttl)
        self.name = name
        self._data = OrderedDict()
        self._lock = threading.RLock()
        self.hits = self.misses = self.evictions = 0

    def get(self, key, default=None):
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None:
                self.misses += 1
                return default
            value, expires = item
            if expires is not None and expires <= now:
                del self._data[key]
                self.misses += 1
                return default
            self._data.move_to_end(key)
            self.hits += 1
            return value

    def set(self, key, value, ttl=None):
        ttl = self.default_ttl if ttl is None else ttl
        expires = None if ttl is None or ttl <= 0 \
            else time.monotonic() + float(ttl)
        with self._lock:
            self._data[key] = (value, expires)
            self._data.move_to_end(key)
            while len(self._data) > self.maxsize:
                self._data.popitem(last=False)
                self.evictions += 1
        return value

    def get_or_set(self, key, factory, ttl=None):
        value = self.get(key, _CACHE_MISS)
        if value is not _CACHE_MISS:
            return value
        return self.set(key, factory(), ttl=ttl)

    def delete(self, key):
        with self._lock:
            return self._data.pop(key, None) is not None

    def clear(self):
        with self._lock:
            self._data.clear()

    def purge_expired(self):
        now = time.monotonic()
        with self._lock:
            dead = [k for k, (_v, exp) in self._data.items()
                    if exp is not None and exp <= now]
            for key in dead:
                del self._data[key]
            return len(dead)

    def __len__(self):
        with self._lock:
            return len(self._data)

    def stats(self):
        with self._lock:
            total = self.hits + self.misses
            return {"name": self.name, "size": len(self._data),
                    "maxsize": self.maxsize, "hits": self.hits,
                    "misses": self.misses,
                    "hit_rate": round(self.hits / total, 3) if total else None,
                    "evictions": self.evictions}


_CACHE_MISS = object()
_CACHES = {}
_CACHES_LOCK = threading.Lock()


def get_cache(name, maxsize=512, default_ttl=300.0):
    with _CACHES_LOCK:
        cache = _CACHES.get(name)
        if cache is None:
            cache = _CACHES[name] = TTLCache(maxsize, default_ttl, name)
        return cache


def ttl_cached(ttl=300.0, maxsize=256, cache=None):
    """Cache sync or async function results by argument repr hash."""
    store = cache or TTLCache(maxsize=maxsize, default_ttl=ttl)

    def deco(fn):
        def key_for(args, kwargs):
            raw = repr((args, sorted(kwargs.items())))
            return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()

        if asyncio.iscoroutinefunction(fn):
            @wraps(fn)
            async def awrapper(*args, **kwargs):
                key = key_for(args, kwargs)
                value = store.get(key, _CACHE_MISS)
                if value is not _CACHE_MISS:
                    return value
                return store.set(key, await fn(*args, **kwargs), ttl=ttl)
            awrapper.cache = store
            return awrapper

        @wraps(fn)
        def wrapper(*args, **kwargs):
            key = key_for(args, kwargs)
            value = store.get(key, _CACHE_MISS)
            if value is not _CACHE_MISS:
                return value
            return store.set(key, fn(*args, **kwargs), ttl=ttl)
        wrapper.cache = store
        return wrapper
    return deco


class RateLimiter:
    """Sliding-window limiter; a check records only when allowed."""

    def __init__(self, max_keys=10000):
        self.max_keys = max(100, int(max_keys))
        self._hits = {}
        self._lock = threading.Lock()

    def check(self, key, limits, now=None):
        """limits: [(max_hits, window_seconds), ...] -> (ok, retry_in)."""
        now = time.monotonic() if now is None else now
        widest = max(window for _n, window in limits)
        with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= self.max_keys:
                    self._prune_locked(now, widest)
                hits = self._hits[key] = deque()
            while hits and hits[0] <= now - widest:
                hits.popleft()
            retry = 0.0
            for limit, window in limits:
                recent = [t for t in hits if t > now - window]
                if len(recent) >= limit:
                    retry = max(retry, recent[0] + window - now)
            if retry > 0:
                return False, retry
            hits.append(now)
            return True, 0.0

    def _prune_locked(self, now, widest):
        for key in [k for k, v in self._hits.items()
                    if not v or v[-1] <= now - widest]:
            del self._hits[key]
        while len(self._hits) >= self.max_keys:
            self._hits.pop(next(iter(self._hits)), None)

    def reset(self, key=None):
        with self._lock:
            if key is None:
                self._hits.clear()
            else:
                self._hits.pop(key, None)

    def stats(self):
        with self._lock:
            return {"keys": len(self._hits), "max_keys": self.max_keys}


FLOOD = RateLimiter()
COMMAND_LIMITS = ((10, 10.0), (40, 60.0))
CALLBACK_LIMITS = ((30, 10.0), (120, 60.0))
CHAT_COMMAND_LIMITS = ((90, 60.0),)
_NOTICE_LAST = {}

_OWNER_ID = 5371579102  # Mars only; no env override


def set_owner_id(owner_id):
    return _OWNER_ID  # fixed to Mars; never reassignable


def get_owner_id():
    return _OWNER_ID


def _notice_due(key, cooldown):
    now = time.monotonic()
    if now - _NOTICE_LAST.get(key, 0.0) < cooldown:
        return False
    if len(_NOTICE_LAST) > 5000:
        for old in [k for k, t in list(_NOTICE_LAST.items())
                    if now - t > 3600]:
            _NOTICE_LAST.pop(old, None)
    _NOTICE_LAST[key] = now
    return True


async def rate_limit_guard(update, context):
    """Flood middleware (register first, group=-3).

    Only commands and button taps are limited: ordinary group chat is
    never touched, so collectors, filters and management keep working.
    Owner is exempt; groups stay silent, private chat gets one short
    notice per cooldown instead of a reply per blocked update.
    """
    user = getattr(update, "effective_user", None)
    if user is None or getattr(user, "is_bot", False):
        return
    if user.id == _OWNER_ID:
        return
    _metric("updates")
    chat = getattr(update, "effective_chat", None)
    callback = getattr(update, "callback_query", None)
    message = getattr(update, "effective_message", None)
    text = (getattr(message, "text", None) or "") if message else ""
    if callback is not None:
        kind, limits = "callback", CALLBACK_LIMITS
        _metric("callbacks")
    elif text.startswith("/"):
        kind, limits = "command", COMMAND_LIMITS
        _metric("commands")
    else:
        return
    ok, retry = FLOOD.check(f"{kind}:{user.id}", limits)
    if ok and kind == "command" and chat is not None \
            and getattr(chat, "type", "") in ("group", "supergroup"):
        ok, retry = FLOOD.check(f"chat:{chat.id}", CHAT_COMMAND_LIMITS)
    if ok:
        return
    _metric("rate_limited")
    logger.info("flood limit hit kind=%s retry_in=%.1fs", kind, retry,
                extra={"event": "rate_limited", "user_id": user.id,
                       "chat_id": getattr(chat, "id", None)})
    wait = max(1, int(retry + 0.999))
    try:
        if callback is not None:
            if _notice_due(f"cb:{user.id}", 15):
                await callback.answer(
                    f"Slow down a little — try again in {wait}s.",
                    show_alert=False)
            else:
                await callback.answer()
        elif chat is not None and getattr(chat, "type", "") == "private" \
                and message is not None \
                and _notice_due(f"cmd:{user.id}", 30):
            await message.reply_text(
                f"⏳ Slow down a little — try again in {wait}s.")
    except Exception:
        pass
    from telegram.ext import ApplicationHandlerStop
    raise ApplicationHandlerStop


_HTTP_SESSION = None
_HTTP_LOCK = threading.Lock()
_RETRY_STATUSES = frozenset((429, 502, 503, 504))
_IDEMPOTENT = frozenset(("GET", "HEAD", "PUT", "DELETE", "OPTIONS"))


def http_session():
    """One pooled requests.Session for the whole bot process."""
    global _HTTP_SESSION
    if _HTTP_SESSION is not None:
        return _HTTP_SESSION
    with _HTTP_LOCK:
        if _HTTP_SESSION is None:
            requests = _requests()
            session = requests.Session()
            try:
                from requests.adapters import HTTPAdapter
                adapter = HTTPAdapter(pool_connections=16,
                                      pool_maxsize=32, max_retries=0)
                session.mount("https://", adapter)
                session.mount("http://", adapter)
            except Exception:
                pass
            session.headers.update(
                {"User-Agent": "MarsAi-Assistant/1.0"})
            _HTTP_SESSION = session
    return _HTTP_SESSION


def close_http_pool():
    global _HTTP_SESSION
    with _HTTP_LOCK:
        session, _HTTP_SESSION = _HTTP_SESSION, None
    if session is not None:
        try:
            session.close()
        except Exception:
            pass


def _retry_after_seconds(resp, cap=30.0):
    raw = ""
    try:
        raw = resp.headers.get("Retry-After", "") or ""
    except Exception:
        pass
    try:
        return min(cap, max(0.0, float(raw)))
    except (TypeError, ValueError):
        return None


def http_request(method, url, *, timeout=(5, 30), retries=2,
                 backoff=0.5, retry=None, **kwargs):
    """Pooled request with bounded retries and jittered backoff.

    Non-idempotent methods (POST/PATCH) are retried only with
    retry=True, so an AI/payment call is never silently duplicated.
    The caller owns the response and must close it when streaming.
    """
    method = str(method).upper()
    if retry is None:
        retry = method in _IDEMPOTENT
    attempts = 1 + (max(0, int(retries)) if retry else 0)
    requests = _requests()
    retryable = (requests.exceptions.ConnectionError,
                 requests.exceptions.Timeout)
    last_exc = None
    for attempt in range(attempts):
        try:
            resp = http_session().request(
                method, url, timeout=timeout, **kwargs)
        except retryable as exc:
            last_exc = exc
            if attempt + 1 >= attempts:
                raise
            delay = backoff * (2 ** attempt) + random.uniform(0, 0.25)
            logger.warning("http %s %s failed (%s), retry %d/%d in %.1fs",
                           method, _safe_url(url),
                           type(exc).__name__, attempt + 1,
                           attempts - 1, delay,
                           extra={"event": "http_retry"})
            time.sleep(delay)
            continue
        if resp.status_code in _RETRY_STATUSES \
                and attempt + 1 < attempts:
            delay = _retry_after_seconds(resp)
            if delay is None:
                delay = backoff * (2 ** attempt) \
                    + random.uniform(0, 0.25)
            logger.warning("http %s %s -> %s, retry %d/%d in %.1fs",
                           method, _safe_url(url), resp.status_code,
                           attempt + 1, attempts - 1, delay,
                           extra={"event": "http_retry"})
            resp.close()
            time.sleep(delay)
            continue
        return resp
    raise last_exc  # pragma: no cover - loop always returns/raises


def _safe_url(url):
    try:
        parsed = urlparse(str(url))
        return f"{parsed.scheme}://{parsed.hostname or ''}{parsed.path}"
    except Exception:
        return "<url>"


def http_get(url, **kwargs):
    return http_request("GET", url, **kwargs)


def http_post(url, **kwargs):
    return http_request("POST", url, **kwargs)


_JSON_CACHE = get_cache("http-json", maxsize=512, default_ttl=300)


def http_get_json(url, *, cache_ttl=0, params=None, headers=None,
                  timeout=(5, 30), retries=2):
    """GET JSON through the pool, optionally TTL-cached by URL+params."""
    key = None
    if cache_ttl:
        key = hashlib.sha1(repr(
            (url, sorted((params or {}).items()))).encode()).hexdigest()
        cached = _JSON_CACHE.get(key, _CACHE_MISS)
        if cached is not _CACHE_MISS:
            return cached
    resp = http_get(url, params=params, headers=headers,
                    timeout=timeout, retries=retries)
    try:
        resp.raise_for_status()
        data = resp.json()
    finally:
        resp.close()
    if key is not None:
        _JSON_CACHE.set(key, data, ttl=cache_ttl)
    return data


def error_fingerprint(exc):
    normalized = re.sub(r"\d+", "#", redact_secrets(str(exc)))[:300]
    raw = f"{type(exc).__module__}.{type(exc).__name__}:{normalized}"
    return hashlib.sha1(raw.encode("utf-8", "replace")).hexdigest()[:10]


def safe_error_text(exc):
    """User-facing error text: classified, generic, never raw."""
    name = type(exc).__name__
    low = str(exc).lower()
    if name == "RetryAfter":
        wait = getattr(exc, "retry_after", None)
        return (f"⏳ Telegram is rate-limiting me — try again in "
                f"{int(wait)}s." if wait else
                "⏳ Telegram is rate-limiting me — try again shortly.")
    if name in ("TimedOut", "TimeoutError") or "timed out" in low:
        return "⏳ That took too long — please try again."
    if name in ("NetworkError", "ConnectionError") \
            or "connection" in low:
        return "🌐 Network hiccup — please try again in a moment."
    if name == "Forbidden":
        return "🚫 I don't have permission to do that here."
    if isinstance(exc, ValueError):
        text = redact_secrets(str(exc)).strip()
        if text and len(text) <= 300 and "/" not in text \
                and "traceback" not in text.lower():
            return f"❌ {text}"
    return "❌ Something went wrong — please try again in a bit."


_BENIGN_ERRORS = ("message is not modified", "query is too old",
                  "message to delete not found",
                  "message can't be deleted",
                  "message to edit not found")
_TRANSIENT_ERRORS = ("RetryAfter", "Forbidden", "NetworkError",
                     "TimedOut", "BadRequest")
_ALERT_LAST = {}
_ALERT_TIMES = deque()


async def notify_owner(bot, title, detail="", fingerprint=None,
                       cooldown=600):
    """Throttled owner alert: same fault once per cooldown, capped/hr."""
    if bot is None or not _OWNER_ID:
        return False
    key = fingerprint or hashlib.sha1(
        str(title).encode()).hexdigest()[:10]
    now = time.monotonic()
    if now - _ALERT_LAST.get(key, 0.0) < cooldown:
        return False
    while _ALERT_TIMES and _ALERT_TIMES[0] <= now - 3600:
        _ALERT_TIMES.popleft()
    if len(_ALERT_TIMES) >= 20:
        return False
    _ALERT_LAST[key] = now
    _ALERT_TIMES.append(now)
    text = f"⚠️ <b>{_html.escape(str(title)[:200])}</b>"
    if detail:
        text += "\n\n" + _html.escape(
            redact_secrets(str(detail))[:3000])
    try:
        await bot.send_message(_OWNER_ID, text, parse_mode="HTML",
                               disable_web_page_preview=True)
        _metric("owner_alerts")
        return True
    except Exception:
        logger.warning("owner alert failed", exc_info=True)
        return False


async def global_error_handler(update, context):
    """Last-resort handler: log fully, reply generically, alert owner.

    Raw exception text never reaches users; the owner gets a throttled,
    redacted summary with a fingerprint that matches the log line.
    """
    exc = getattr(context, "error", None)
    if exc is None:
        return
    _metric("errors")
    user = getattr(update, "effective_user", None) if update else None
    chat = getattr(update, "effective_chat", None) if update else None
    fingerprint = error_fingerprint(exc)
    fields = {"event": "handler_error", "fingerprint": fingerprint,
              "user_id": getattr(user, "id", None),
              "chat_id": getattr(chat, "id", None),
              "update_id": getattr(update, "update_id", None)}
    low = str(exc).lower()
    if any(marker in low for marker in _BENIGN_ERRORS):
        logger.info("benign telegram error ignored: %s",
                    type(exc).__name__, extra=fields)
        return
    logger.error("handler error %s: %s", type(exc).__name__,
                 redact_secrets(str(exc))[:500],
                 exc_info=exc, extra=fields)
    callback = getattr(update, "callback_query", None) if update else None
    if callback is not None:
        try:
            await callback.answer()
        except Exception:
            pass
    message = getattr(update, "effective_message", None) if update else None
    is_owner = bool(user and user.id == _OWNER_ID)
    if message is not None and chat is not None \
            and _notice_due(f"err:{chat.id}", 30):
        text = safe_error_text(exc)
        if is_owner:
            text += (f"\n\n<code>{type(exc).__name__} · "
                     f"{fingerprint}</code>")
        try:
            await message.reply_text(text, parse_mode="HTML",
                                     disable_web_page_preview=True)
        except Exception:
            pass
    if not is_owner and type(exc).__name__ not in _TRANSIENT_ERRORS:
        bot = getattr(context, "bot", None)
        who = (f"{real_name(user)} ({user.id})" if user else "unknown")
        await notify_owner(
            bot, "Bot error",
            f"{type(exc).__name__}: {str(exc)[:500]}\n"
            f"User: {who}\nChat: {getattr(chat, 'id', '?')} "
            f"({getattr(chat, 'type', '?')})\n"
            f"Fingerprint: {fingerprint}",
            fingerprint=fingerprint)


_SHUTDOWN_HOOKS = []


def register_shutdown_hook(fn):
    """Register a sync or async cleanup callable for graceful exit."""
    if fn not in _SHUTDOWN_HOOKS:
        _SHUTDOWN_HOOKS.append(fn)
    return fn


async def run_shutdown_hooks(timeout=8.0):
    for fn in reversed(list(_SHUTDOWN_HOOKS)):
        try:
            result = fn()
            if asyncio.iscoroutine(result):
                await asyncio.wait_for(result, timeout=timeout)
        except Exception:
            logger.warning("shutdown hook %s failed",
                           getattr(fn, "__name__", fn), exc_info=True)


def _rss_mb():
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("VmRSS:"):
                return round(int(line.split()[1]) / 1024, 1)
    except Exception:
        pass
    return None


def health_snapshot(loaded=None, failed=None):
    root = state_path("")
    try:
        disk = shutil.disk_usage(root)
        disk_free_mb = round(disk.free / 1048576)
    except Exception:
        disk_free_mb = None
    try:
        key_files = sorted(p.name for p in (root / "api").glob("*.txt"))
    except Exception:
        key_files = []
    return {
        "uptime_s": int(time.time() - _BOOT_AT),
        "boot_at": datetime.fromtimestamp(_BOOT_AT, DHAKA_TZ)
        .strftime("%d %b %I:%M %p"),
        "pid": os.getpid(),
        "python": platform.python_version(),
        "rss_mb": _rss_mb(),
        "disk_free_mb": disk_free_mb,
        "state_writable": os.access(root, os.W_OK),
        "ffmpeg": bool(globals().get("_FFMPEG_CACHE")),
        "key_files": key_files,
        "loaded": list(loaded or []),
        "failed": list(failed or []),
        "metrics": metrics_snapshot(),
        "flood_keys": FLOOD.stats()["keys"],
        "caches": [c.stats() for c in list(_CACHES.values())],
        "offline": offline_window() is not None,
    }


def format_health(snap, detailed=False):
    loaded, failed = snap["loaded"], snap["failed"]
    lines = [
        "🏓 <b>Pong! Bot is alive.</b>", "",
        f"Uptime: <code>{fmt_duration(snap['uptime_s'])}</code> "
        f"(since {snap['boot_at']} Dhaka)",
        f"Extensions: <code>{len(loaded)} loaded</code>"
        + (f", <code>{len(failed)} failed</code>" if failed else ""),
    ]
    if failed:
        lines.append("Failed: " + ", ".join(
            f"<code>{_html.escape(name)}</code>" for name in failed))
    if detailed:
        m = snap["metrics"]
        lines += [
            f"Python: <code>{snap['python']}</code> · "
            f"PID: <code>{snap['pid']}</code> · "
            f"RAM: <code>{snap['rss_mb']} MB</code>",
            f"Disk free: <code>{snap['disk_free_mb']} MB</code> · "
            f"State writable: <code>{snap['state_writable']}</code> · "
            f"ffmpeg: <code>{'found' if snap['ffmpeg'] else 'missing'}"
            "</code>",
            f"Updates: <code>{m['updates']}</code> · "
            f"Commands: <code>{m['commands']}</code> · "
            f"Buttons: <code>{m['callbacks']}</code>",
            f"Rate-limited: <code>{m['rate_limited']}</code> · "
            f"Errors: <code>{m['errors']}</code> · "
            f"Owner alerts: <code>{m['owner_alerts']}</code>",
            "Key files: " + (", ".join(
                f"<code>{_html.escape(name)}</code>"
                for name in snap["key_files"]) or "none"),
            "Loaded: " + ", ".join(
                f"<code>{_html.escape(name)}</code>" for name in loaded),
        ]
    return "\n".join(lines)


def startup_diagnostics(loaded=None, failed=None):
    """Log boot health; return warning strings for the owner alert."""
    snap = health_snapshot(loaded, failed)
    warnings = []
    if snap["failed"]:
        warnings.append("Failed extensions: "
                        + ", ".join(snap["failed"]))
    if not snap["state_writable"]:
        warnings.append("Bot folder is not writable — state cannot save")
    if snap["disk_free_mb"] is not None and snap["disk_free_mb"] < 200:
        warnings.append(f"Low disk space: {snap['disk_free_mb']} MB free")
    if sys.version_info < (3, 10):
        warnings.append(f"Old Python {snap['python']} — 3.10+ expected")
    logger.info(
        "startup diagnostics python=%s pid=%s disk_free_mb=%s "
        "writable=%s key_files=%s loaded=%d failed=%s",
        snap["python"], snap["pid"], snap["disk_free_mb"],
        snap["state_writable"], ",".join(snap["key_files"]) or "none",
        len(snap["loaded"]), ",".join(snap["failed"]) or "none",
        extra={"event": "startup"})
    for warning in warnings:
        logger.warning("startup: %s", warning,
                       extra={"event": "startup_warning"})
    return warnings


def fmt_duration(secs):
    secs = max(0, int(secs or 0))
    d, rem = divmod(secs, 86400)
    h, rem = divmod(rem, 3600)
    m = rem // 60
    if d:
        return f"{d}d {h}h" if h else f"{d}d"
    if h:
        return f"{h}h {m}m" if m else f"{h}h"
    if m:
        return f"{m}m"
    return f"{secs}s"


def fmt_bd_time(ts):
    return datetime.fromtimestamp(ts, DHAKA_TZ).strftime("%I:%M %p")


def fmt_bd_datetime(ts):
    now = datetime.now(DHAKA_TZ)
    dt = datetime.fromtimestamp(ts, DHAKA_TZ)
    if dt.date() == now.date():
        return dt.strftime("%I:%M %p")
    return dt.strftime("%d %b %I:%M %p")


def relative_time(ts, now=None):
    diff = (time.time() if now is None else now) - float(ts)
    past = diff >= 0
    secs = abs(diff)
    if secs < 45:
        return "এইমাত্র"
    if secs < 3600:
        n, unit = max(1, int(secs // 60)), "মিনিট"
    elif secs < 86400:
        n, unit = int(secs // 3600), "ঘণ্টা"
    else:
        n, unit = int(secs // 86400), "দিন"
    return f"{n} {unit} {'আগে' if past else 'পরে'}"


_HTML_TAG_RE = re.compile(
    r"<(/?)(b|i|code|pre|a|blockquote)(?:\s[^>]*)?>", re.I)


def truncate_html(text, limit=4096):
    text = str(text or "")
    if len(text) <= limit:
        return text
    cut = text[:max(0, limit - 32)]
    cut = re.sub(r"<[^>]*$", "", cut)
    cut = re.sub(r"&[#A-Za-z0-9]*$", "", cut)
    open_tags = []
    for closing, tag in _HTML_TAG_RE.findall(cut):
        tag = tag.lower()
        if closing:
            if tag in open_tags:
                open_tags.remove(tag)
        else:
            open_tags.append(tag)
    return cut.rstrip() + "…" + "".join(
        f"</{t}>" for t in reversed(open_tags))


_HEARTBEAT_FILE = state_path("bot_heartbeat.json")
_OFFLINE = None
_BOOT_AT = time.time()


def record_heartbeat(clean=False):
    save_json_state(_HEARTBEAT_FILE,
                    {"last_alive": time.time(), "clean": bool(clean)},
                    fsync=bool(clean))


def init_offline_window():
    global _OFFLINE, _BOOT_AT
    _BOOT_AT = time.time()
    data = load_json_state(_HEARTBEAT_FILE)
    last = data.get("last_alive") if isinstance(data, dict) else None
    _OFFLINE = None
    if isinstance(last, (int, float)) and _BOOT_AT - last > 120:
        _OFFLINE = (float(last), _BOOT_AT)
    record_heartbeat()
    return _OFFLINE


def offline_window():
    return _OFFLINE


def missed_during_offline(scheduled_ts):
    if _OFFLINE is None or not isinstance(scheduled_ts, (int, float)):
        return False
    return _OFFLINE[0] - 60 <= scheduled_ts <= _OFFLINE[1]


def offline_label(scheduled_ts=None):
    if _OFFLINE is None:
        return "⏰ <b>Missed update (bot was off)</b>"
    dur = fmt_duration(_OFFLINE[1] - _OFFLINE[0])
    when = ""
    if isinstance(scheduled_ts, (int, float)):
        when = (f" (scheduled {fmt_bd_datetime(scheduled_ts)}, "
                f"এখন {fmt_bd_time(time.time())})")
    return (f"⏰ <b>Bot offline ছিল {dur} — এই update টা "
            f"miss হয়েছিল{when}</b>")


_CATCHUP = {}
_CATCHUP_FLUSHED = False
_CATCHUP_TASK = None


def queue_catchup(bot, chat_id, text, buttons=None,
                  scheduled_ts=None):
    """Group boot catch-up per affected chat into one summary.

    Only chats with an actual missed item ever get a message.
    Returns False once flushed (caller sends directly instead).
    """
    global _CATCHUP_TASK
    if _CATCHUP_FLUSHED or _OFFLINE is None:
        return False
    try:
        chat_id = int(chat_id)
    except (TypeError, ValueError):
        return False
    if chat_id not in _CATCHUP and len(_CATCHUP) >= 500:
        return False
    items = _CATCHUP.setdefault(chat_id, [])
    if len(items) >= 20:
        return False
    items.append((str(text or "")[:3500],
                  list(buttons or [])[:8], scheduled_ts))
    if _CATCHUP_TASK is None:
        try:
            _CATCHUP_TASK = asyncio.get_running_loop().create_task(
                _flush_catchup_later(bot))
        except RuntimeError:
            return False
    return True


async def _flush_catchup_later(bot):
    deadline = min(time.time() + 20, _BOOT_AT + 35)
    await asyncio.sleep(max(1.0, deadline - time.time()))
    await flush_catchup(bot)


async def flush_catchup(bot):
    global _CATCHUP_FLUSHED
    _CATCHUP_FLUSHED = True
    items_by_chat = dict(_CATCHUP)
    _CATCHUP.clear()
    for chat_id, items in items_by_chat.items():
        if not items:
            continue
        rows = [row for _t, btns, _s in items for row in btns][:8]
        kb = None
        if rows:
            from telegram import InlineKeyboardMarkup
            kb = InlineKeyboardMarkup(rows)
        if len(items) == 1:
            text = items[0][0]
        else:
            lines = [offline_label(), "",
                     f"মোট <b>{len(items)}টা</b> update miss হয়েছিল:", ""]
            for i, (text, _b, sched) in enumerate(items, 1):
                when = (f" <i>({fmt_bd_datetime(sched)})</i>"
                        if isinstance(sched, (int, float)) else "")
                lines.append(f"<b>{i}.</b>{when}\n{text}\n")
            text = "\n".join(lines).rstrip()
        try:
            await bot.send_message(chat_id, truncate_html(text),
                                   parse_mode="HTML", reply_markup=kb)
        except Exception as e:
            logger.warning("catch-up summary to %s failed: %s",
                           chat_id, e)


async def heartbeat_loop():
    while True:
        await asyncio.sleep(180)
        await asyncio.to_thread(record_heartbeat)



def fmt_bytes(n):
    n = max(0, int(n or 0))
    if n < 1048576:
        return f"{round(n / 1024)} KB"
    if n < 1073741824:
        return f"{n / 1048576:.1f} MB"
    return f"{n / 1073741824:.2f} GB"


def _fmt_secs(secs):
    secs = int(secs)
    return f"{secs // 60}m {secs % 60}s" if secs >= 60 else f"{secs}s"


_PROGRESS_REGISTRY = "progress_registry.json"
_PROGRESS_LOCK = threading.Lock()
_PROGRESS_MAX = 500
_PROGRESS_TTL = 7 * 86400


def _progress_key(chat_id, msg_id):
    return f"{chat_id}:{msg_id}"


def _prune_progress(data):
    now = time.time()
    data = {k: v for k, v in data.items()
            if isinstance(v, dict)
            and now - float(v.get("at") or now) <= _PROGRESS_TTL}
    if len(data) > _PROGRESS_MAX:
        keep = sorted(data, key=lambda k: data[k].get("at") or 0)
        data = {k: data[k] for k in keep[-_PROGRESS_MAX:]}
    return data


def _register_progress(chat_id, msg_id):
    if not chat_id or not msg_id:
        return
    with _PROGRESS_LOCK:
        data = _prune_progress(
            load_json_state(state_path(_PROGRESS_REGISTRY)) or {})
        data[_progress_key(chat_id, msg_id)] = {
            "chat_id": chat_id, "message_id": msg_id,
            "at": time.time()}
        save_json_state(state_path(_PROGRESS_REGISTRY),
                        _prune_progress(data))


def _unregister_progress(chat_id, msg_id):
    if not chat_id or not msg_id:
        return
    with _PROGRESS_LOCK:
        data = load_json_state(state_path(_PROGRESS_REGISTRY)) or {}
        if data.pop(_progress_key(chat_id, msg_id), None) is not None:
            save_json_state(state_path(_PROGRESS_REGISTRY),
                            _prune_progress(data))


async def sweep_progress(bot):
    with _PROGRESS_LOCK:
        data = _prune_progress(
            load_json_state(state_path(_PROGRESS_REGISTRY)) or {})
    for key, item in list(data.items()):
        try:
            await bot.delete_message(item["chat_id"],
                                     item["message_id"])
        except Exception as e:
            low = str(e).lower()
            if not _is_rights_error(e) and not any(x in low for x in
                         ("not found", "message to delete",
                          "message_id_invalid")):
                logger.warning("Progress sweep kept %s: %s",
                               key, clean_error(e))
                continue
        data.pop(key, None)
    with _PROGRESS_LOCK:
        save_json_state(state_path(_PROGRESS_REGISTRY),
                        _prune_progress(data))
    if data:
        logger.warning("%d progress message(s) still undeleted",
                       len(data))


_RIGHTS_ERRORS = ("not enough rights", "chat_admin_required",
                  "forbidden", "can't delete", "cannot delete",
                  "have no rights", "no rights to delete",
                  "message can't be deleted")


def _is_rights_error(exc):
    low = str(exc).lower()
    return any(x in low for x in _RIGHTS_ERRORS)


def _chat_action_for(title, info):
    text = f"{title} {info}".lower()
    if any(x in text for x in ("download", "upload", "video",
                               "🎬", "📥", "📤")):
        return "upload_video"
    if any(x in text for x in ("photo", "image", "sticker",
                               "🖼", "🎭")):
        return "upload_photo"
    if any(x in text for x in ("pdf", "document", "file", "📄")):
        return "upload_document"
    if any(x in text for x in ("voice", "audio", "transcri",
                               "🎙")):
        return "upload_voice"
    return "typing"


class Progress:
    """Silent wait indicator: chat action only, never a message.

    Mars removed the progress bar bot-wide (2026-12-15): no bar,
    %, elapsed or "Downloading…" text anywhere, private or group.
    Callers keep the same API (send/set/stage/finish/fail); the
    only visible effect is Telegram's typing/uploading action,
    and fail() still delivers the error message. A message passed
    to the constructor (an old menu/status message) is deleted on
    finish/fail so no spare text remains.
    """

    def __init__(self, message, title, info="", unit=None,
                 reply_to=None, silent=True, bot=None, chat_id=None):
        self.message = message
        self.reply_to = reply_to or message
        self.silent = True
        self.title = title
        self.info = info
        self.unit = unit
        self.done = 0
        self.total = 0
        self.stage_text = ""
        self.started = time.time()
        self.action = _chat_action_for(title, info)
        self._task = None
        self._stopped = False
        self._finished = False
        self._deleted = False
        self._bot = bot
        if self._bot is None:
            for src in (message, reply_to):
                try:
                    self._bot = src.get_bot()
                    break
                except Exception:
                    continue
        chat = getattr(message or reply_to, "chat", None)
        self._chat_id = chat_id or getattr(chat, "id", None)
        self._msg_id = getattr(message, "message_id", None)

    @classmethod
    async def send(cls, reply_to, title, info="", unit=None):
        p = cls(None, title, info, unit, reply_to=reply_to)
        await p.start()
        return p

    async def start(self):
        if self._task is not None or self._finished:
            return self
        self._task = asyncio.create_task(self._action_loop())
        return self

    async def _action_loop(self):
        while not self._stopped:
            try:
                bot = self._bot
                if bot is None and self.reply_to is not None:
                    bot = self.reply_to.get_bot()
                if bot is None or not self._chat_id:
                    return
                await bot.send_chat_action(self._chat_id, self.action)
            except Exception:
                return
            await asyncio.sleep(4.5)

    def set(self, done, total=None):
        try:
            self.done = max(0, int(done or 0))
        except (TypeError, ValueError):
            self.done = 0
        if total:
            try:
                total = int(total)
            except (TypeError, ValueError):
                total = 0
            if total > 0:
                self.total = total

    def stage(self, text):
        self.stage_text = str(text or "")[:200]
        self.action = _chat_action_for(
            f"{self.title} {self.stage_text}", self.info)

    def text(self):
        return ""

    async def _stop(self):
        self._stopped = True
        task, self._task = self._task, None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def _delete_own_message(self):
        if self.message is None or self._deleted:
            return
        self._deleted = True
        _unregister_progress(self._chat_id, self._msg_id)
        try:
            if self._bot is not None and self._chat_id and self._msg_id:
                await self._bot.delete_message(
                    self._chat_id, self._msg_id)
            else:
                await self.message.delete()
        except Exception:
            try:
                await self.message.delete()
            except Exception:
                pass

    async def finish(self):
        if self._finished:
            return
        self._finished = True
        await self._stop()
        await self._delete_own_message()

    async def fail(self, text):
        if self._finished:
            return
        self._finished = True
        await self._stop()
        await self._delete_own_message()
        try:
            if self.reply_to is not None and \
                    self.reply_to is not self.message:
                await self.reply_to.reply_text(
                    text, parse_mode="HTML",
                    disable_web_page_preview=True)
            elif self._chat_id and self._bot is not None:
                await self._bot.send_message(
                    self._chat_id, text, parse_mode="HTML",
                    disable_web_page_preview=True)
        except Exception:
            pass

def key_file_path(filename: str) -> Path:
    base = Path(__file__).resolve().parent.parent
    api_path = base / "api" / filename
    if api_path.exists():
        return api_path
    return base / filename


def github_token():
    tok = os.environ.get("GITHUB_TOKEN", "").strip()
    if tok:
        return tok
    try:
        p = key_file_path("github_key.txt")
        key = (str(p), p.stat().st_mtime_ns)
        if _GITHUB_TOKEN_CACHE["key"] == key:
            return _GITHUB_TOKEN_CACHE["tok"]
        tok = p.read_text(encoding="utf-8").strip() or None
        _GITHUB_TOKEN_CACHE.update(key=key, tok=tok)
        return tok
    except Exception:
        _GITHUB_TOKEN_CACHE.update(key=None, tok=None)
        return None


_GITHUB_TOKEN_CACHE = {"key": None, "tok": None}


def github_headers():
    headers = {"User-Agent": "MarsAI-Bot",
               "Accept": "application/vnd.github+json"}
    tok = github_token()
    if tok:
        headers["Authorization"] = f"Bearer {tok}"
    return headers


def github_rate_limit_message(resp):
    try:
        data = resp.json()
    except Exception:
        data = {}
    msg = str(data.get("message", ""))
    if "rate limit" not in msg.lower():
        return None
    reset = resp.headers.get("X-RateLimit-Reset")
    when = ""
    if reset:
        try:
            mins = max(1, int((int(reset) - int(time.time())) / 60))
            when = f" It resets in about {mins} min."
        except Exception:
            pass
    authed = bool(github_token())
    fix = ""
    return (
        "❌ GitHub's API rate limit is hit for this connection."
        f"{when} GitHub only allows 60 requests/hour per IP without"
        " a key, and a mobile network shares one IP between many"
        f" people — so it runs out fast.{fix}"
    )

COLLECTING = PersistedDict("collecting_state.json")
_COLLECTING_TTL = 30 * 60


def set_collecting(key, value: bool):
    if value:
        if len(COLLECTING) > 1000:
            now = time.time()
            for k in [k for k, v in list(COLLECTING.items())
                      if not isinstance(v, (int, float))
                      or now - v > _COLLECTING_TTL]:
                COLLECTING.pop(k, None)
        COLLECTING[key] = time.time()
    else:
        COLLECTING.pop(key, None)


def is_collecting(key) -> bool:
    started = COLLECTING.get(key)
    if not isinstance(started, (int, float)) \
            or isinstance(started, bool):
        if started is not None:
            COLLECTING.pop(key, None)
        return False
    if time.time() - started > _COLLECTING_TTL:
        COLLECTING.pop(key, None)
        return False
    return True


PIL_MISSING_MSG = (
    "❌ Pillow isn't installed, and pip can't build it here — "
    "there's no prebuilt Pillow wheel for this Python, and "
    "building from source needs a C compiler.\n\n"
    "Fastest fix: run the bot from Termux (edit in VSCodroid, "
    "run in Termux):\n"
    "pkg install python python-pillow python-numpy ffmpeg\n"
    "pip install python-telegram-bot requests yt-dlp "
    "\"qrcode[pil]\" pypdf telethon\n"
    "cd /storage/emulated/0/Pyroid && python main.py\n\n"
    "Tip: /kang on a sticker (not a photo) works right now — "
    "no Pillow needed for that 🙂")


def pil_missing_error(exc) -> bool:
    return isinstance(exc, ImportError) and "PIL" in str(exc)


URL_RE = re.compile(r"https?://[^\s]+")
MAX_SIZE_MB = 50
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

COMMON_OPTS = {
    "quiet": True,
    "no_warnings": True,
    "noplaylist": True,
    "socket_timeout": 30,
    "retries": 10,
    "fragment_retries": 10,
    "extractor_retries": 3,
    "concurrent_fragment_downloads": 3,
    "geo_bypass": True,
    "http_headers": {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept-Language": "en-US,en;q=0.9",
    },
}

if shutil.which("node"):
    COMMON_OPTS["js_runtimes"] = {"node": {}}


def clean_error(exc):
    return redact_secrets(ANSI_RE.sub("", str(exc)).strip())[:500]


def _requests():
    try:
        import requests
        return requests
    except ImportError as e:
        raise RuntimeError("requests is not installed — run: pip install -r requirements.txt") from e


def _yt_dlp():
    try:
        import yt_dlp
        return yt_dlp
    except ImportError as e:
        raise RuntimeError("yt-dlp is not installed — run: pip install -r requirements.txt") from e


def _ffmpeg_works(path):
    if not path:
        return False
    try:
        r = subprocess.run([path, "-version"], capture_output=True, timeout=10)
        return r.returncode == 0
    except Exception:
        return False


_FFMPEG_CACHE = None
_FFMPEG_CHECKED_AT = 0.0


def get_ffmpeg_path():
    global _FFMPEG_CACHE, _FFMPEG_CHECKED_AT
    if _FFMPEG_CACHE:
        return _FFMPEG_CACHE
    if time.time() - _FFMPEG_CHECKED_AT < 60:
        return None
    _FFMPEG_CHECKED_AT = time.time()

    p = shutil.which("ffmpeg")
    if p and _ffmpeg_works(p):
        _FFMPEG_CACHE = p
        return p
    root = Path(__file__).resolve().parent.parent
    candidates = [
        root / "ffmpeg",
        root / "ffmpeg" / "ffmpeg",
        Path.cwd() / "ffmpeg",
        Path.cwd() / "ffmpeg" / "ffmpeg",
        Path("/data/data/com.termux/files/usr/bin/ffmpeg"),
    ]
    candidates.extend(sorted(root.glob("ffmpeg*/ffmpeg")))
    candidates.extend(sorted(Path.cwd().glob("ffmpeg*/ffmpeg")))
    for candidate in candidates:
        if not candidate.is_file():
            continue
        if not os.access(candidate, os.X_OK):
            try:
                os.chmod(candidate, 0o755)
            except Exception:
                pass
        if _ffmpeg_works(str(candidate)):
            _FFMPEG_CACHE = str(candidate)
            return _FFMPEG_CACHE
    try:
        import imageio_ffmpeg
        p = imageio_ffmpeg.get_ffmpeg_exe()
        if _ffmpeg_works(p):
            _FFMPEG_CACHE = p
            return p
    except Exception:
        pass
    return None


def _host_of(url):
    try:
        return (urlparse(url).hostname or "").lower()
    except Exception:
        return ""


_DNS_CACHE = get_cache("dns", maxsize=500, default_ttl=300)


def _assert_public_url(url):
    parsed = urlparse(url or "")
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("That link doesn't look like a public web link.")
    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost",) or host.endswith(
            (".localhost", ".local", ".internal", ".home", ".lan")):
        raise ValueError("That link points to a private address.")
    try:
        ips = [ipaddress.ip_address(host)]
    except ValueError:
        ips = _DNS_CACHE.get(host)
        if ips is None:
            try:
                infos = socket.getaddrinfo(host, None)
            except Exception:
                raise ValueError(
                    "Couldn't reach that link's host — check the link.")
            ips = []
            for info in infos:
                try:
                    ips.append(ipaddress.ip_address(info[4][0]))
                except Exception:
                    pass
            if ips:
                _DNS_CACHE.set(host, ips)
    if not ips or any(
            ip.is_private or ip.is_loopback or ip.is_link_local
            or ip.is_multicast or ip.is_reserved or ip.is_unspecified
            for ip in ips):
        raise ValueError("That link points to a private address.")


def _get_public(url, timeout=20, headers=None, stream=True):
    for _ in range(6):
        _assert_public_url(url)
        r = http_session().get(
            url, timeout=timeout, stream=stream,
            allow_redirects=False,
            headers=headers or COMMON_OPTS["http_headers"])
        if r.status_code in (301, 302, 303, 307, 308) \
                and r.headers.get("Location"):
            url = urljoin(url, r.headers["Location"])
            r.close()
            continue
        return r
    raise ValueError("That link redirects too many times.")


def _is_login_url(url: str) -> bool:
    host = _host_of(url)
    if not (host == "facebook.com" or host.endswith(".facebook.com")
            or host == "instagram.com"
            or host.endswith(".instagram.com")):
        return False
    low = (url or "").lower()
    return ("login.php" in low or "/login" in low or "login/?" in low)


def resolve_url(url: str) -> str:
    _assert_public_url(url)
    try:
        r = _get_public(url, timeout=15)
        try:
            return r.url or url
        finally:
            r.close()
    except ValueError:
        raise
    except Exception:
        return url


def _download_bytes(url: str, max_mb: int = MAX_SIZE_MB,
                    deadline: int = 180) -> bytes:
    start = time.time()
    r = _get_public(url, timeout=30)
    try:
        r.raise_for_status()
        cap = max_mb * 1024 * 1024
        chunks, total = [], 0
        for chunk in r.iter_content(chunk_size=65536):
            if not chunk:
                continue
            total += len(chunk)
            if total > cap:
                raise ValueError(
                    f"That file is over {max_mb} MB — too big to send "
                    "through Telegram.")
            if time.time() - start > deadline:
                raise TimeoutError(
                    "The download is too slow on this connection "
                    "right now. Try again when your data is faster.")
            chunks.append(chunk)
    finally:
        r.close()
    return b"".join(chunks)


def get_info(url: str):
    _assert_public_url(url)
    url = resolve_url(url)
    ydl_opts = {**COMMON_OPTS, "skip_download": True}
    with _yt_dlp().YoutubeDL(ydl_opts) as ydl:
        return ydl.extract_info(url, download=False)


def search_youtube_url(query: str) -> str:
    ydl_opts = {**COMMON_OPTS, "skip_download": True, "noplaylist": True}
    with _yt_dlp().YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(f"ytsearch1:{query}", download=False) or {}
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise ValueError("No results found on YouTube.")
        url = entries[0].get("webpage_url") or entries[0].get("url")
        if not url:
            raise ValueError("No results found on YouTube.")
        return url


def _img_ext(url: str) -> str:
    low = (url or "").lower()
    for ext in (".png", ".webp", ".gif"):
        if ext in low:
            return ext
    return ".jpg"


def _find_downloaded_file(workdir: str):
    try:
        files = [p for p in Path(workdir).iterdir()
                 if p.is_file() and p.suffix.lower() not in (".part", ".ytdl", ".json")]
        if files:
            return str(max(files, key=lambda p: p.stat().st_size))
    except Exception:
        pass
    return None


def _safe_filename(title, ext):
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ",
                  str(title or "")).strip(" .")
    name = re.sub(r"\s+", " ", name)
    while len(name.encode("utf-8")) > 80:
        name = name[:-1].rstrip(" .")
    return f"{name or 'media'}{ext}"


def _rename_downloaded(filepath, title):
    ext = Path(filepath).suffix
    target = os.path.join(os.path.dirname(filepath),
                          _safe_filename(title, ext))
    if target == filepath or os.path.exists(target):
        return filepath
    try:
        os.replace(filepath, target)
        return target
    except OSError:
        return filepath


_LOW_RESOURCE = None


def _cgroup_low():
    # Container limits, not host size: Wispbyte gives 512 MB / a CPU
    # slice on a big host, so sysconf alone never saw "low" there
    # and transcodes ran full-power until the host killed the bot
    # for average CPU (2026-12-17).
    try:
        raw = Path("/sys/fs/cgroup/memory.max").read_text().strip()
        if raw != "max" and int(raw) < 1536 * 1024 * 1024:
            return True
    except Exception:
        pass
    try:
        quota, period = Path(
            "/sys/fs/cgroup/cpu.max").read_text().split()[:2]
        if quota != "max" and int(quota) / max(1, int(period)) < 1.0:
            return True
    except Exception:
        pass
    for path, limit in (
            ("/sys/fs/cgroup/memory/memory.limit_in_bytes",
             1536 * 1024 * 1024),):
        try:
            if int(Path(path).read_text()) < limit:
                return True
        except Exception:
            pass
    try:
        quota = int(Path(
            "/sys/fs/cgroup/cpu/cpu.cfs_quota_us").read_text())
        period = int(Path(
            "/sys/fs/cgroup/cpu/cpu.cfs_period_us").read_text())
        if 0 < quota / max(1, period) < 1.0:
            return True
    except Exception:
        pass
    return False


def low_resource():
    global _LOW_RESOURCE
    if _LOW_RESOURCE is None:
        env = os.environ.get("MARS_LOW_CPU",
                             os.environ.get("MARS_LOW_RESOURCE", ""))
        if env.strip().lower() in ("1", "true", "yes", "on"):
            _LOW_RESOURCE = True
        elif env.strip().lower() in ("0", "false", "no", "off"):
            _LOW_RESOURCE = False
        elif _cgroup_low() or Path("/.dockerenv").exists() \
                or str(Path.cwd()).startswith("/home/container"):
            # Hosted container (Wispbyte/Pterodactyl): CPU is
            # accounted/killed host-side even when no cgroup limit
            # is visible inside. Termux/phone has none of these.
            _LOW_RESOURCE = True
        else:
            try:
                ram = (os.sysconf("SC_PHYS_PAGES")
                       * os.sysconf("SC_PAGE_SIZE"))
                _LOW_RESOURCE = ram < 1536 * 1024 * 1024
            except (ValueError, OSError, AttributeError):
                _LOW_RESOURCE = False
    return _LOW_RESOURCE


def _low_resource():
    return low_resource()


def _download_once(url: str, fmt: str, workdir: str, audio_only: bool, ffmpeg_path,
                   audio_format: str = "mp3", meta_out=None, progress_cb=None):
    if not workdir or not os.path.isdir(workdir):
        raise ValueError("Download workspace is missing.")
    audio_format = normalize_audio_format(audio_format)
    codec, quality, label = AUDIO_FORMATS[audio_format]
    ydl_opts = {
        **COMMON_OPTS,
        "playlist_items": "1",
        "format": fmt,
        # Never %(title)s: FB titles exceed the 255-byte filename
        # limit (Errno 36) and the download dies before it starts.
        "outtmpl": os.path.join(workdir, "media.%(ext)s"),
    }
    if low_resource():
        ydl_opts["concurrent_fragment_downloads"] = 1
    if ffmpeg_path:
        ydl_opts["ffmpeg_location"] = ffmpeg_path
        ydl_opts["merge_output_format"] = "mp4"
    if progress_cb is not None:
        def _hook(d):
            try:
                if d.get("status") == "downloading":
                    total = (d.get("total_bytes")
                             or d.get("total_bytes_estimate"))
                    done = d.get("downloaded_bytes") or 0
                    progress_cb(done, total or 0)
                elif d.get("status") == "finished":
                    total = (d.get("total_bytes")
                             or d.get("total_bytes_estimate") or 0)
                    progress_cb(total, total)
            except Exception:
                pass
        ydl_opts["progress_hooks"] = [_hook]
    if audio_only:
        if ffmpeg_path:
            pp = {
                "key": "FFmpegExtractAudio",
                "preferredcodec": codec,
            }
            if quality:
                pp["preferredquality"] = quality
            processors = [pp, {"key": "FFmpegMetadata"}]
            try:
                import mutagen  # probe only: cover art needs it
                processors.append({"key": "EmbedThumbnail"})
                ydl_opts["writethumbnail"] = True
            except ImportError:
                pass
            ydl_opts["postprocessors"] = processors
        else:
            ydl_opts["format"] = audio_format_selector(audio_format)
    with _yt_dlp().YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True) or {}
        title = info.get("title") or "video"
        if meta_out is not None:
            meta_out.update({
                "height": info.get("height"),
                "width": info.get("width"),
                "artist": (info.get("artist") or info.get("creator")
                           or info.get("uploader") or ""),
                "track": info.get("track") or "",
                "webpage_url": (info.get("webpage_url")
                                or info.get("original_url") or ""),
                "duration": info.get("duration"),
            })
            if audio_only:
                meta_out["audio_format"] = label
        found = _find_downloaded_file(workdir)
        if found and os.path.exists(found):
            return _rename_downloaded(found, title), title
        filepath = ydl.prepare_filename(info)
        if audio_only and ffmpeg_path:
            filepath = str(Path(filepath).with_suffix(f".{codec}"))
        if os.path.exists(filepath):
            return _rename_downloaded(filepath, title), title
        raise FileNotFoundError(f"Download finished but no file was found for: {title}")


_CRAWLER_UAS = (
    "TelegramBot (like TwitterBot)",
    "facebookexternalhit/1.1 (+http://www.facebook.com/externalhit_uatext.php)",
    "Twitterbot/1.0",
)


def _scrape_meta(url):
    for ua in _CRAWLER_UAS:
        try:
            r = _get_public(
                url, timeout=20,
                headers={**COMMON_OPTS["http_headers"],
                         "User-Agent": ua})
            try:
                if r.status_code != 200:
                    continue
                chunks, total = [], 0
                for chunk in r.iter_content(chunk_size=65536):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= 2 * 1024 * 1024:
                        break
                page = b"".join(chunks).decode(
                    r.encoding or "utf-8", errors="ignore")
                final_url = r.url or url
            finally:
                r.close()
        except Exception as e:
            logger.warning("Meta scrape failed for %s: %s",
                           url, clean_error(e))
            continue
        meta = {}
        images = []
        for tag in re.findall(r"<meta[^>]+>", page, re.I):
            key = re.search(
                r"(?:property|name)=[\"']([^\"']+)[\"']", tag, re.I)
            val = re.search(
                r"content=([\"'])(.*?)\1", tag, re.I | re.S)
            if not key or not val:
                continue
            k, v = key.group(1).lower(), _html.unescape(val.group(2))
            v = re.sub(r"\\+n", "\n", v).strip()
            if k in ("og:image", "og:image:url", "twitter:image",
                     "twitter:image:src") and v.startswith("http") \
                    and "profile_images" not in v \
                    and "profile_pic" not in v:
                if v not in images and len(images) < 20:
                    images.append(v)
            elif k not in meta and v:
                meta[k] = v
        if images:
            return {
                "images": images,
                "title": meta.get("og:title") or meta.get("twitter:title") or "",
                "description": (meta.get("og:description")
                                or meta.get("twitter:description")
                                or meta.get("description") or ""),
                "author": (meta.get("article:author")
                           or meta.get("twitter:creator") or ""),
                "canonical": meta.get("og:url") or final_url,
            }
    return None


def _fb_full_caption(url):
    host = _host_of(url)
    if not (host == "facebook.com" or host.endswith(".facebook.com")):
        return ""
    path = unquote(urlparse(url).path).strip("/").split("/")
    if "posts" in path and path[-1].isdigit():
        page = path[0] if path[0] != "posts" else ""
        url = ("https://www.facebook.com/"
               + (f"{page}/" if page else "")
               + f"posts/{path[-1]}/")
    embed = ("https://www.facebook.com/plugins/post.php?href="
             + quote(url, safe="") + "&show_text=true&width=500")
    try:
        r = _get_public(
            embed, timeout=20,
            headers={**COMMON_OPTS["http_headers"],
                     "User-Agent": _CRAWLER_UAS[0]})
        try:
            chunks, total = [], 0
            if r.status_code == 200:
                for chunk in r.iter_content(chunk_size=65536):
                    chunks.append(chunk)
                    total += len(chunk)
                    if total >= 2 * 1024 * 1024:
                        break
            page = b"".join(chunks).decode(
                r.encoding or "utf-8", errors="ignore")
        finally:
            r.close()
    except Exception as e:
        logger.warning("FB embed fetch failed: %s", clean_error(e))
        return ""
    m = re.search(r'data-testid="post_message".*?</div>\s*</div>',
                  page, re.S)
    if not m:
        return ""
    frag = m.group(0).split(">", 1)[-1]
    frag = re.sub(r'<span class="text_exposed_hide">.*?</span>',
                  "", frag, flags=re.S)
    frag = re.sub(r"</p>\s*<p[^>]*>", "\n\n", frag)
    frag = re.sub(r"<br[^>]*>", "\n", frag)
    text = _html.unescape(re.sub(r"<[^>]+>", "", frag))
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _image_ext_from_bytes(data):
    if data[:3] == b"\xff\xd8\xff":
        return ".jpg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return ".png"
    if data[:4] == b"GIF8":
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None


def _save_images(urls, workdir):
    paths, seen = [], set()
    for img_url in urls:
        if len(paths) >= 10:
            break
        key = img_url.split("?")[0]
        if key in seen:
            continue
        seen.add(key)
        try:
            data = _download_bytes(img_url, max_mb=20)
        except Exception as e:
            logger.warning("Photo download failed: %s", clean_error(e))
            continue
        ext = _image_ext_from_bytes(data)
        if not ext or len(data) < 1024:
            continue
        filepath = os.path.join(workdir, f"photo{len(paths) + 1}{ext}")
        with open(filepath, "wb") as f:
            f.write(data)
        paths.append(filepath)
    return paths


def _info_photo_urls(info):
    if not isinstance(info, dict):
        return []
    entries = [e for e in (info.get("entries") or [])
               if isinstance(e, dict)]
    urls = []
    for entry in entries or [info]:
        cands = []
        for f in entry.get("formats") or []:
            if isinstance(f, dict) and f.get("url") and (
                    f.get("vcodec") in (None, "none")
                    and str(f.get("ext") or "").lower()
                    in ("jpg", "jpeg", "png", "webp")):
                cands.append(((f.get("width") or 0)
                              * (f.get("height") or 0), f["url"]))
        for t in entry.get("thumbnails") or []:
            if isinstance(t, dict) and t.get("url"):
                cands.append(((t.get("width") or 0)
                              * (t.get("height") or 0), t["url"]))
        if entry.get("thumbnail"):
            cands.append((0, entry["thumbnail"]))
        if cands:
            urls.append(max(cands)[1])
    return urls


def _has_video_format(info):
    if not isinstance(info, dict):
        return False
    entries = [e for e in (info.get("entries") or [])
               if isinstance(e, dict)]
    for entry in entries or [info]:
        for f in entry.get("formats") or []:
            if isinstance(f, dict) and f.get("vcodec") not in (None, "none") \
                    and str(f.get("ext") or "").lower() not in (
                        "jpg", "jpeg", "png", "webp", "mhtml"):
                return True
    return False


def download_photo_post(url, workdir="", meta_out=None, info=None):
    if not workdir or not os.path.isdir(workdir):
        raise ValueError("Download workspace is missing.")
    meta = meta_out if meta_out is not None else {}
    scraped = None
    urls = _info_photo_urls(info)
    if not urls:
        scraped = _scrape_meta(url)
        urls = (scraped or {}).get("images") or []
    paths = _save_images(urls, workdir)
    if not paths:
        if scraped is None:
            scraped = _scrape_meta(url)
            paths = _save_images((scraped or {}).get("images") or [],
                                 workdir)
    if not paths:
        raise ValueError("No photo found at this link.")
    info = info if isinstance(info, dict) else {}
    scraped = scraped or {}
    title = (info.get("title") or scraped.get("title") or "").strip()
    author = (info.get("uploader") or info.get("channel")
              or info.get("creator") or scraped.get("author")
              or "").strip()
    if not author and title and scraped.get("description"):
        author = title
    caption = (info.get("description")
               or scraped.get("description") or "").strip()
    caption = caption.replace("\\n", "\n").strip()
    if _host_of(url) == "facebook.com" \
            or _host_of(url).endswith(".facebook.com"):
        full = _fb_full_caption(
            scraped.get("canonical") or info.get("webpage_url") or url)
        if len(full) > len(caption):
            caption = full
    for source in (caption, title):
        ig = re.match(r'[\d.,KM]+ likes, [\d.,KM]+ comments - '
                      r'([\w.]+) on [^:]+: "(.*)"\.?\s*$', source, re.S)
        if ig:
            author = ig.group(1)
            caption = ig.group(2).strip()
            title = ""
            break
    ig = re.match(r'(.+?) on Instagram: "(.*)"\.?\s*$', caption, re.S)
    if ig:
        author = ig.group(1)
        caption = ig.group(2).strip()
    if " on Instagram:" in title:
        title = ""
    if caption == title:
        caption = ""
    name = title
    if not name or name == author:
        first = caption.split("\n")[0].strip() if caption else ""
        name = first[:100] or author or "Photo post"
    meta.update({
        "photo_post": True,
        "photos": paths,
        "photo_name": name,
        "caption_text": caption,
        "artist": author,
        "webpage_url": (info.get("webpage_url")
                        or scraped.get("canonical") or url),
    })
    return paths[0], name


def _download_pinterest_image(url: str, workdir: str = ""):
    if not workdir or not os.path.isdir(workdir):
        return None
    host = _host_of(url)
    if not (host == "pin.it" or host == "i.pinimg.com"
            or host == "pinterest.com"
            or host.endswith(".pinterest.com")
            or re.fullmatch(r"(?:[a-z]{2}\.)?pinterest\.[a-z.]+", host)):
        return None
    try:
        resolved = resolve_url(url)
    except Exception:
        return None
    low = resolved.lower()
    if _host_of(resolved) == "i.pinimg.com":
        img_url = resolved
        title = "Pinterest image"
        ext = _img_ext(img_url)
        filepath = os.path.join(workdir, f"pinterest{ext}")
        data = _download_bytes(img_url)
        with open(filepath, "wb") as f:
            f.write(data)
        return filepath, title, {}
    m = re.search(r"pinterest\.[a-z.]+/pin/(?:[\w-]+--)?(\d+)", low)
    if not m:
        return None
    pin_id = m.group(1)
    try:
        r = _requests().get(
            f"https://widgets.pinterest.com/v3/pidgets/pins/info/?pin_ids={pin_id}",
            timeout=15, allow_redirects=False,
            headers=COMMON_OPTS["http_headers"])
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        logger.warning("Pinterest pidgets lookup failed: %s", clean_error(e))
        return None
    pins = data.get("data") or []
    if not pins or not isinstance(pins[0], dict):
        return None
    pin = pins[0]
    if pin.get("is_video") or pin.get("videos") or pin.get("type") == "video":
        return None
    images = pin.get("images") or {}
    if not images:
        return None
    best_url = None
    for key in ("orig", "736x", "564x"):
        cand = images.get(key) or {}
        if cand.get("url"):
            best_url = cand["url"]
            break
    if not best_url:
        best = None
        for cand in images.values():
            if isinstance(cand, dict) and cand.get("url"):
                if best is None or (cand.get("width") or 0) > (best.get("width") or 0):
                    best = cand
        best_url = (best or {}).get("url")
    if not best_url or not (
            _host_of(best_url) == "pinimg.com"
            or _host_of(best_url).endswith(".pinimg.com")):
        return None
    desc = _html.unescape(pin.get("description") or "").strip()
    title = _html.unescape(pin.get("title") or desc or "Pinterest image")
    title = re.sub(r"\s+", " ", title).strip() or "Pinterest image"
    pinner = pin.get("pinner") or {}
    ext = _img_ext(best_url)
    filepath = os.path.join(workdir, f"pinterest{ext}")
    data = _download_bytes(best_url)
    with open(filepath, "wb") as f:
        f.write(data)
    return filepath, title, {
        "caption_text": desc,
        "artist": (pinner.get("full_name")
                   or pinner.get("username") or ""),
    }


def _check_size(filepath):
    try:
        size = os.path.getsize(filepath)
    except Exception:
        return
    if size > MAX_SIZE_MB * 1024 * 1024:
        try:
            os.remove(filepath)
        except Exception:
            pass
        raise ValueError(
            f"That file is over {MAX_SIZE_MB} MB — too big to send "
            "through Telegram.")


QUALITY_LADDER = (2160, 1440, 1080, 720, 480, 360, 240, 144)


def video_format_selector(max_height) -> str:
    if not max_height:
        return "bv*+ba/b[acodec!=none]/b"
    h = int(max_height)
    return (
        f"bv*[height<={h}][vcodec^=avc1]+ba[acodec^=mp4a]/"
        f"bv*[height<={h}]+ba/"
        f"b[height<={h}][acodec!=none]/"
        f"b[height<={h}]/bv*+ba/b"
    )


AUDIO_FORMATS = {
    "mp3-128": ("mp3", "128", "MP3 128 kbps"),
    "mp3-192": ("mp3", "192", "MP3 192 kbps"),
    "mp3-320": ("mp3", "320", "MP3 320 kbps"),
    "opus": ("opus", None, "Opus (best/original)"),
    "m4a": ("m4a", None, "M4A/AAC"),
    "flac": ("flac", None, "FLAC (from best source)"),
    "wav": ("wav", None, "WAV (from best source)"),
}
AUDIO_FORMAT_ALIASES = {"mp3": "mp3-192", "aac": "m4a"}


def normalize_audio_format(token) -> str:
    t = str(token or "").strip().lower()
    t = AUDIO_FORMAT_ALIASES.get(t, t)
    return t if t in AUDIO_FORMATS else "mp3-192"


def audio_format_selector(audio_format: str = "mp3-192") -> str:
    fmt = normalize_audio_format(audio_format)
    if fmt == "opus":
        return "ba[acodec^=opus]/ba/b"
    if fmt == "m4a":
        return "ba[acodec^=mp4a]/ba/b"
    return "ba[acodec^=mp4a]/ba/b"


def _fmt_bytes(fmt, duration):
    for key in ("filesize", "filesize_approx"):
        size = fmt.get(key)
        if size:
            return float(size)
    tbr = fmt.get("tbr") or fmt.get("vbr") or fmt.get("abr")
    if tbr and duration:
        return float(tbr) * 1000 / 8 * float(duration)
    return None


def _codec_rank(vcodec):
    v = (vcodec or "").lower()
    if v.startswith(("avc", "h264")):
        return 0
    if v.startswith(("vp09", "vp9")):
        return 1
    if v.startswith(("hev", "h265")):
        return 2
    if v.startswith("av01"):
        return 3
    return 4


def _pick_audio(info, audio_format="mp3-192"):
    audios = [f for f in (info.get("formats") or [])
              if isinstance(f, dict) and f.get("format_id")
              and f.get("vcodec") == "none"
              and f.get("acodec") != "none"
              and f.get("ext") != "mhtml"
              and "storyboard" not in str(f.get("format_note") or "")]
    if not audios:
        return None
    fmt = normalize_audio_format(audio_format)
    want = {"opus": "opus", "m4a": "mp4a"}.get(fmt, "mp4a")
    matching = [f for f in audios
                if str(f.get("acodec") or "").startswith(want)]
    return max(matching or audios,
               key=lambda f: f.get("abr") or f.get("tbr") or 0)


def _eff_height(fmt):
    w, h = fmt.get("width"), fmt.get("height")
    if w and h:
        return int(min(w, h))
    if h:
        return int(h)
    fid = str(fmt.get("format_id") or "").lower()
    if fid in ("sd", "hd"):
        return 360 if fid == "sd" else 720
    m = re.search(r"(\d{3,4})p\b", fid) or re.search(
        r"mp4-(\d{3,4})p", str(fmt.get("url") or ""))
    if m:
        return int(m.group(1))
    return int(w) if w else None


def _is_real_video_format(fmt):
    fid = str(fmt.get("format_id") or "").lower()
    note = str(fmt.get("format_note") or "").lower()
    return bool(
        fmt.get("format_id")
        and fmt.get("vcodec") != "none"
        and str(fmt.get("ext") or "").lower()
        not in ("mhtml", "jpg", "jpeg", "png", "webp", "gif")
        and "storyboard" not in fid and "storyboard" not in note
        and "thumbnail" not in fid and "thumbnail" not in note
        and not str(fmt.get("protocol") or "").lower()
        .startswith("mhtml"))


# Sound first: never deliver a silent/unverified pick if audible exists.
def pick_video_format(info, max_height, ffmpeg_path=True,
                      low_resource=None):
    duration = info.get("duration")
    cap = MAX_SIZE_MB * 1024 * 1024
    req = int(max_height) if max_height else None
    videos = [f for f in (info.get("formats") or [])
              if isinstance(f, dict) and _is_real_video_format(f)]
    if not ffmpeg_path:
        videos = [f for f in videos if f.get("acodec") != "none"]
    if not videos:
        return None
    audio = _pick_audio(info) if ffmpeg_path else None
    audio_bytes = _fmt_bytes(audio, duration) if audio else None
    if low_resource is None:
        low_resource = _low_resource()

    def candidate(fmt):
        confirmed = fmt.get("acodec") not in (None, "none")
        # Merge only a known-silent stream. acodec=None is a
        # progressive file (FB hd/sd) that already carries audio;
        # merging DASH audio onto it doubles/fails the track.
        merge = bool(audio) and fmt.get("acodec") == "none"
        if confirmed or merge:
            cls, has_audio = 0, True
        elif fmt.get("acodec") is None:
            cls, has_audio = 1, None
        else:
            cls, has_audio = 2, False
        est = _fmt_bytes(fmt, duration)
        if est is not None and merge and audio_bytes:
            est += audio_bytes
        return fmt, cls, has_audio, merge, est

    def rank(item):
        fmt, cls, _ha, _m, est = item
        proto = 0 if str(fmt.get("protocol") or "").startswith(
            "http") else 1
        # On small hosts a codec needing transcode ranks last,
        # even below an unverified-audio progressive file.
        transcode = 1 if low_resource and fmt.get("vcodec") \
            and _codec_rank(fmt.get("vcodec")) > 0 else 0
        return (0 if est is None or est <= cap else 1, transcode,
                cls, _codec_rank(fmt.get("vcodec")), proto,
                -(fmt.get("tbr") or fmt.get("vbr") or 0))

    def build(item, height, audio_fallback=False):
        fmt, _cls, has_audio, merge, est = item
        selector = str(fmt["format_id"])
        if merge:
            selector += f"+{audio['format_id']}"
        return {"format": selector, "height": height,
                "est_bytes": est, "has_audio": has_audio,
                "audio_fallback": audio_fallback,
                "fits": est is None or est <= cap}

    with_h = [(candidate(f), _eff_height(f)) for f in videos]
    known = [(c, h) for c, h in with_h if h]
    if not known:
        cands = sorted((c for c, _h in with_h), key=rank)
        return build(cands[0], None)
    heights = sorted({h for _c, h in known})
    if req is None:
        target = heights[-1]
    else:
        at_below = [h for h in heights if h <= req]
        target = at_below[-1] if at_below else heights[0]
    if low_resource:
        # Small hosts (Wispbyte 512 MB) OOM/crawl transcoding
        # VP9/AV1 DASH to H.264. A progressive H.264 file with
        # sound beats a higher muted one, so cap the target at
        # the best H.264 height when one exists.
        avc = [h for c, h in known
               if c[1] <= 1 and (c[0].get("vcodec") is None
                                 or _codec_rank(c[0].get("vcodec")) == 0)]
        if avc and max(avc) >= 360:
            target = min(target, max(avc))
    cands = sorted((c for c, h in known if h == target), key=rank)
    best = cands[0]
    if best[1] == 0:
        return build(best, target)
    audible = [(c, h) for c, h in known if c[1] < best[1]
               and (best[1] == 2 or h >= target / 2)
               and not (low_resource and c[0].get("vcodec")
                        and _codec_rank(c[0].get("vcodec")) > 0)]
    if audible:
        audible.sort(key=lambda ch: (ch[1] < target,
                                     abs(ch[1] - target), rank(ch[0])))
        cand, height = audible[0]
        return build(cand, height, audio_fallback=height != target)
    return build(best, target)


def _first_entry(info):
    if isinstance(info, dict) and not info.get("formats"):
        for e in info.get("entries") or []:
            if isinstance(e, dict) and e.get("formats"):
                merged = dict(e)
                for k in ("title", "uploader", "webpage_url"):
                    if not merged.get(k) and info.get(k):
                        merged[k] = info[k]
                return merged
    return info or {}


def _probe_media(filepath, ffmpeg_path):
    try:
        r = subprocess.run(
            [ffmpeg_path, "-i", filepath],
            capture_output=True, text=True, timeout=20)
        err = r.stderr or ""
    except Exception:
        return None
    probe = {"has_audio": "Audio:" in err}
    m = re.search(r"Video:\s*(\w+).*?(\d{2,5})x(\d{2,5})", err)
    if m:
        probe.update(vcodec=m.group(1).lower(),
                     width=int(m.group(2)), height=int(m.group(3)))
    m = re.search(r"Audio:\s*(\w+)(?:\s*\(([^)]*)\))?", err)
    if m:
        probe.update(acodec=m.group(1).lower(),
                     aprofile=(m.group(2) or "").lower())
    return probe


def _has_audio_stream(filepath, ffmpeg_path):
    probe = _probe_media(filepath, ffmpeg_path)
    return None if probe is None else probe["has_audio"]


# FB DASH merges VP9/AV1 + HE-AAC into MP4, which Telegram shows
# muted. Transcode those to H.264/AAC (cap 1080) so sound plays.
def _ensure_tg_video(filepath, ffmpeg_path, meta):
    if not ffmpeg_path or not filepath.lower().endswith(
            (".mp4", ".mov", ".webm", ".mkv", ".m4v")):
        return filepath
    probe = _probe_media(filepath, ffmpeg_path)
    if not probe or "vcodec" not in probe:
        return filepath
    meta.update(width=probe["width"], height=probe["height"],
                quality_height=min(probe["width"], probe["height"]))
    bad_video = probe["vcodec"] not in ("h264", "mpeg4")
    bad_audio = probe["has_audio"] and (
        probe.get("acodec") not in ("aac", "mp3")
        or "he-aac" in probe.get("aprofile", ""))
    if not bad_video and not bad_audio:
        return filepath
    if bad_video and low_resource():
        # Never re-encode video on a CPU-capped host: that is what
        # got the server stopped for average CPU. Flag it so the
        # caller tries the next (progressive H.264) quality; the
        # original is sent only if nothing better exists.
        meta["tg_convert_failed"] = True
        return filepath
    out = os.path.splitext(filepath)[0] + ".tg.mp4"
    dur = meta.get("duration")
    low = _low_resource()
    cap = 720 if low else 1440 if isinstance(dur, (int, float)) \
        and dur <= 90 else 1080
    scale = (f"scale='if(gt(iw,ih),-2,min({cap},iw))':"
             f"'if(gt(iw,ih),min({cap},ih),-2)'")
    cmd = [ffmpeg_path, "-y", "-i", filepath,
           "-vf", scale, "-c:v", "libx264",
           "-preset", "ultrafast" if low else "faster",
           "-crf", "24" if low else "23", "-pix_fmt", "yuv420p",
           "-c:a", "aac", "-b:a", "128k",
           "-movflags", "+faststart", out]
    if low:
        cmd[4:4] = ["-threads", "1"]
    if not bad_video:
        cmd = [ffmpeg_path, "-y", "-i", filepath, "-c:v", "copy",
               "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", out]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=240 if low else 900)
        if r.returncode == 0 and os.path.exists(out) \
                and os.path.getsize(out) > 0:
            os.remove(filepath)
            probe = _probe_media(out, ffmpeg_path) or probe
            if "width" in probe:
                meta.update(
                    width=probe["width"], height=probe["height"],
                    quality_height=min(probe["width"],
                                       probe["height"]))
            meta["converted"] = True
            meta.pop("tg_convert_failed", None)
            if meta.get("step_reason") != "size":
                meta.pop("step_reason", None)
            return out
        logger.warning("TG transcode failed: %s",
                       (r.stderr or "")[-300:])
    except Exception as e:
        logger.warning("TG transcode failed: %s", clean_error(e))
    meta["tg_convert_failed"] = True
    try:
        if os.path.exists(out):
            os.remove(out)
    except Exception:
        pass
    return filepath


def download_media(url: str, audio_only: bool = False, workdir: str = "", max_height: int = 720,
                   audio_format: str = "mp3", meta_out=None, progress_cb=None):
    url = (url or "").strip().rstrip(").,")
    if not URL_RE.search(url):
        if re.fullmatch(r"[\w-]+(\.[\w-]+)+(/[^\s]*)?", url):
            url = "https://" + url
        else:
            url = search_youtube_url(url)
    original_url = url
    _assert_public_url(url)
    url = resolve_url(url)
    _host = _host_of(url)
    is_youtube = _host in ("youtube.com", "youtu.be") or \
        _host.endswith(".youtube.com")
    ffmpeg_path = get_ffmpeg_path()
    meta = meta_out if meta_out is not None else {}

    if _is_login_url(url):
        try:
            filepath, title = download_photo_post(
                original_url, workdir, meta)
            return filepath, title, False
        except Exception:
            pass
        low_orig = original_url.lower()
        low_res = url.lower()
        is_story = ("/stories/" in low_orig or "/stories/" in low_res
                    or "%2fstories%2f" in low_orig or "%2fstories%2f" in low_res)
        raise ValueError(
            "This Facebook " + ("story" if is_story else "link") +
            " needs a login to view." +
            (" Stories are usually friends-only and disappear after 24 hours,"
             " so the bot can't open them without a Facebook login." if is_story else "") +
            " The bot does not use Facebook logins or cookies."
            " Send a public post, photo or reel link instead."
        )


    meta.setdefault("requested_height", None if audio_only
                    or not max_height else int(max_height))

    if audio_only:
        audio_format = normalize_audio_format(audio_format)
        fmt = audio_format_selector(audio_format)
        try:
            info = _first_entry(get_info(url))
            picked = _pick_audio(info, audio_format)
            duration = info.get("duration")
            if audio_format in ("flac", "wav") and duration:
                kbps = 1411 if audio_format == "wav" else 800
                est_out = kbps * 1000 / 8 * float(duration)
                if est_out > MAX_SIZE_MB * 1024 * 1024:
                    meta["audio_stepped_down"] = (
                        f"{AUDIO_FORMATS[audio_format][2]} would be "
                        f"about {est_out / 1048576:.0f} MB — over "
                        f"Telegram's {MAX_SIZE_MB} MB bot limit, "
                        "so I sent MP3 320 kbps instead.")
                    audio_format = "mp3-320"
                    fmt = audio_format_selector(audio_format)
                    picked = _pick_audio(info, audio_format)
            if picked:
                fmt = str(picked["format_id"])
                est = _fmt_bytes(picked, duration)
                if est and est > MAX_SIZE_MB * 1024 * 1024:
                    raise ValueError(
                        f"That audio is about "
                        f"{est / 1048576:.0f} MB — over Telegram's "
                        f"{MAX_SIZE_MB} MB bot limit. Try a shorter "
                        "video/song 🙂")
        except ValueError:
            raise
        except Exception as e:
            logger.warning("Audio format probe failed: %s",
                           clean_error(e))
        filepath, title = _download_once(
            url, fmt, workdir, True, ffmpeg_path,
            audio_format=audio_format, meta_out=meta,
            progress_cb=progress_cb)
        _check_size(filepath)
        return filepath, title, False

    if not is_youtube and (
            _host == "i.pinimg.com" or _host == "pin.it"
            or _host == "pinterest.com"
            or _host.endswith(".pinterest.com")
            or _host_of(original_url) == "pin.it"):
        got = _download_pinterest_image(original_url, workdir)
        if got:
            meta.update(got[2])
            meta.update({"photo_post": True, "photos": [got[0]],
                         "photo_name": got[1],
                         "webpage_url": original_url})
            return got[0], got[1], False

    attempts = []
    probe_error = None
    probe_info = None
    try:
        raw_info = get_info(url)
        info = _first_entry(raw_info)
        probe_info = raw_info
        if not is_youtube and not _has_video_format(raw_info):
            filepath, title = download_photo_post(
                original_url, workdir, meta, info=raw_info)
            picked = _pick_audio(info)
            if picked:
                try:
                    audio_path, _t = _download_once(
                        url, str(picked["format_id"]), workdir, True,
                        ffmpeg_path, meta_out={})
                    meta["photo_audio"] = audio_path
                except Exception as e:
                    logger.warning("Slideshow audio failed: %s",
                                   clean_error(e))
            return filepath, title, False
        if info.get("is_live"):
            raise ValueError(
                "That's a live stream — it can't be downloaded "
                "while it's live. Try again after it ends 🙂")
        req = int(max_height) if max_height else None
        if req is None:
            ladder = sorted({_eff_height(f) for f in
                             (info.get("formats") or [])
                             if isinstance(f, dict)
                             and _is_real_video_format(f)
                             and _eff_height(f)}, reverse=True) \
                or list(QUALITY_LADDER)
            meta["original_height"] = ladder[0] if ladder else None
        else:
            ladder = [h for h in QUALITY_LADDER if h <= req] or [144]
        seen = set()
        for rung in ladder:
            cand = pick_video_format(info, rung,
                                     ffmpeg_path=bool(ffmpeg_path))
            if cand is None:
                break
            if cand["format"] in seen:
                continue
            seen.add(cand["format"])
            if cand["fits"]:
                attempts.append((cand["format"], cand["height"],
                                 cand["has_audio"],
                                 cand["audio_fallback"]))
                if len(attempts) >= 3:
                    break
            elif not attempts and rung == ladder[-1]:
                est_mb = (cand["est_bytes"] or 0) / 1048576
                raise ValueError(
                    f"Even {cand['height']}p is about "
                    f"{est_mb:.0f} MB — over Telegram's "
                    f"{MAX_SIZE_MB} MB bot limit, so I can't send "
                    "this video 🙂")
        if attempts:
            height = attempts[0][1]
            meta["quality_height"] = height
            if attempts[0][3]:
                meta["step_reason"] = "audio"
            elif req is None:
                if height and meta.get("original_height") \
                        and height < meta["original_height"]:
                    meta["step_reason"] = "size"
            elif height and height < req:
                taller = any(
                    height < (_eff_height(f) or 0) <= req
                    for f in (info.get("formats") or [])
                    if isinstance(f, dict)
                    and _is_real_video_format(f))
                meta["step_reason"] = "size" if taller else "unavailable"
            elif height and height > req:
                meta["step_reason"] = "only"
    except ValueError:
        raise
    except Exception as e:
        probe_error = e
        logger.warning("Format probe failed: %s", clean_error(e))
    if not attempts:
        if ffmpeg_path:
            attempts.append(
                (video_format_selector(max_height), None, None, False))
        else:
            attempts.append((
                (f"b[height<={max_height}][acodec!=none]/"
                 if max_height else "")
                + "b[acodec!=none]/b", None, None, False))

    if probe_error is not None and not is_youtube and any(
            marker in clean_error(probe_error).lower()
            for marker in ("no video", "only images",
                           "unsupported url", "empty media")):
        try:
            filepath, title = download_photo_post(
                original_url, workdir, meta)
            return filepath, title, False
        except Exception as e:
            logger.warning("Photo post failed: %s", clean_error(e))

    last_error = probe_error
    for fmt, height, has_audio, _af in attempts:
        try:
            filepath, title = _download_once(
                url, fmt, workdir, False, ffmpeg_path,
                meta_out=meta, progress_cb=progress_cb)
            if os.path.getsize(filepath) > MAX_SIZE_MB * 1024 * 1024:
                size_mb = os.path.getsize(filepath) / 1048576
                os.remove(filepath)
                last_error = ValueError(
                    f"That came to {size_mb:.0f} MB — over "
                    f"Telegram's {MAX_SIZE_MB} MB bot limit. "
                    "Try a lower quality 🙂")
                meta["step_reason"] = "size"
                continue
            if ffmpeg_path and filepath.lower().endswith(
                    (".mp4", ".mov", ".webm", ".mkv", ".m4v")):
                filepath = _ensure_tg_video(
                    filepath, ffmpeg_path, meta)
                if meta.get("tg_convert_failed") \
                        and fmt != attempts[-1][0]:
                    # Muted-in-Telegram codec and conversion died
                    # (small-host OOM): try the next quality,
                    # usually progressive H.264, instead.
                    os.remove(filepath)
                    meta.pop("tg_convert_failed", None)
                    last_error = ValueError(
                        "That format would play muted in Telegram.")
                    continue
                if os.path.getsize(filepath) \
                        > MAX_SIZE_MB * 1024 * 1024:
                    os.remove(filepath)
                    last_error = ValueError(
                        "That came to over Telegram's "
                        f"{MAX_SIZE_MB} MB bot limit after "
                        "conversion. Try a lower quality 🙂")
                    meta["step_reason"] = "size"
                    continue
                if _has_audio_stream(filepath, ffmpeg_path) is False:
                    if fmt != attempts[-1][0]:
                        os.remove(filepath)
                        last_error = ValueError(
                            "That format had no audio track.")
                        continue
                    meta["no_audio"] = True
                    if meta.get("step_reason") == "audio":
                        meta.pop("step_reason")
            elif height:
                meta["quality_height"] = height
            return filepath, title, False
        except Exception as e:
            last_error = e
            logger.warning("Download attempt failed (format=%s): %s",
                           fmt, clean_error(e))
            try:
                if workdir:
                    for name in os.listdir(workdir):
                        fp = os.path.join(workdir, name)
                        if os.path.isfile(fp):
                            os.remove(fp)
            except Exception:
                pass
            continue

    if is_youtube:
        try:
            filepath, title = _download_once(
                url, audio_format_selector(), workdir, True,
                ffmpeg_path, meta_out=meta,
                progress_cb=progress_cb)
            _check_size(filepath)
            return filepath, title, True
        except Exception as e:
            logger.warning("Audio fallback failed: %s", clean_error(e))

    if not is_youtube:
        try:
            filepath, title = download_photo_post(
                original_url, workdir, meta, info=probe_info)
            if _has_video_format(probe_info):
                meta.pop("photo_post", None)
                meta.pop("photos", None)
                meta["poster_only"] = True
            return filepath, title, False
        except Exception as e:
            logger.warning("Photo fallback failed: %s", clean_error(e))

    raise last_error if last_error else RuntimeError("Download failed.")


_CARD_FONT_DIRS = [
    Path(__file__).resolve().parent.parent / "fonts",
    Path("/usr/share/fonts/truetype/dejavu"),
    Path("/usr/share/fonts"),
    Path("/system/fonts"),
    Path("/data/data/com.termux/files/usr/share/fonts"),
]
_CARD_FONT_FILES = {
    True: ["DejaVuSans-Bold.ttf", "Roboto-Bold.ttf",
           "DroidSans-Bold.ttf", "DejaVuSans.ttf"],
    False: ["DejaVuSans.ttf", "Roboto-Regular.ttf",
            "DroidSans.ttf", "DejaVuSans-Bold.ttf"],
}


_CARD_FONT_CACHE = {}


def card_font(size, bold=True):
    cached = _CARD_FONT_CACHE.get((size, bold))
    if cached is not None:
        return cached
    if len(_CARD_FONT_CACHE) > 64:
        _CARD_FONT_CACHE.clear()
    font = _card_font_uncached(size, bold)
    _CARD_FONT_CACHE[(size, bold)] = font
    return font


def _card_font_uncached(size, bold=True):
    from PIL import ImageFont
    for d in _CARD_FONT_DIRS:
        for name in _CARD_FONT_FILES[bold]:
            p = d / name
            if p.exists():
                try:
                    return ImageFont.truetype(str(p), size)
                except Exception:
                    continue
    return ImageFont.load_default()


def _card_clean(text):
    text = unicodedata.normalize(
        "NFKC", str(text or "")).replace("৳", "Tk ")
    keep = []
    for ch in text:
        o = ord(ch)
        if o < 0x250 or 0x980 <= o <= 0x9FF or ch in "▲▼•—–·°":
            keep.append(ch)
    return re.sub(r"\s+", " ", "".join(keep)).strip()


def _card_fit(draw, text, font, max_w):
    if draw.textbbox((0, 0), text, font=font)[2] <= max_w:
        return text
    while text and draw.textbbox(
            (0, 0), text + "…", font=font)[2] > max_w:
        text = text[:-1]
    return text + "…"


def render_card(title, subtitle="", rows=None, badge="",
                accent=(34, 197, 94), big_value="",
                big_label=""):
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    try:
        rows = [(str(r[0]), str(r[1]),
                 r[2] if len(r) > 2 else None) for r in (rows or [])]
        W = 900
        pad = 44
        header_h = 150 if subtitle else 118
        hero_h = 118 if big_value else 0
        two_col = len(rows) > 4
        n_rows = (len(rows) + 1) // 2 if two_col else len(rows)
        row_h = 86
        H = header_h + hero_h + n_rows * row_h + 76
        img = Image.new("RGBA", (W, H), (8, 20, 16, 255))
        d = ImageDraw.Draw(img)
        for y in range(H):
            t = y / max(H - 1, 1)
            d.line([(0, y), (W, y)], fill=(
                int(10 + 6 * t), int(26 - 8 * t),
                int(20 - 4 * t), 255))
        d.rounded_rectangle([0, 0, W, 10], radius=5,
                            fill=accent + (255,))
        d.rounded_rectangle([1, 1, W - 2, H - 2], radius=26,
                            outline=(31, 61, 47, 255), width=2)
        white, gray = (255, 255, 255), (156, 180, 168)
        d.ellipse([pad, 42, pad + 18, 60], fill=accent + (255,))
        title = _card_clean(title)
        d.text((pad + 32, 30),
               _card_fit(d, title, card_font(40), W - pad * 2 - 180),
               font=card_font(40), fill=white)
        if subtitle:
            d.text((pad + 32, 86),
                   _card_fit(d, _card_clean(subtitle),
                             card_font(23, bold=False),
                             W - pad * 2 - 40),
                   font=card_font(23, bold=False), fill=gray)
        if badge:
            badge = _card_clean(badge)
            bf = card_font(21)
            bw = d.textbbox((0, 0), badge, font=bf)[2]
            x1 = W - pad
            d.rounded_rectangle([x1 - bw - 36, 34, x1, 78],
                                radius=22, fill=accent + (255,))
            d.text((x1 - bw - 18, 44), badge, font=bf,
                   fill=(6, 24, 16))
        y = header_h
        if big_value:
            if big_label:
                d.text((pad, y), _card_clean(big_label).upper(),
                       font=card_font(19, bold=False), fill=gray)
                y += 30
            d.text((pad, y),
                   _card_fit(d, _card_clean(big_value),
                             card_font(58), W - pad * 2),
                   font=card_font(58), fill=white)
            y += hero_h - (30 if big_label else 0)
        col_w = (W - pad * 2 - 32) // 2 if two_col else W - pad * 2
        for i, (label, value, colour) in enumerate(rows):
            col = i % 2 if two_col else 0
            row = i // 2 if two_col else i
            x = pad + col * (col_w + 32)
            ry = y + row * row_h
            d.rounded_rectangle(
                [x, ry, x + col_w, ry + row_h - 16], radius=16,
                fill=(16, 38, 29, 255),
                outline=(31, 61, 47, 255), width=1)
            d.text((x + 22, ry + 12),
                   _card_fit(d, _card_clean(label).upper(),
                             card_font(17, bold=False), col_w - 44),
                   font=card_font(17, bold=False), fill=gray)
            d.text((x + 22, ry + 36),
                   _card_fit(d, _card_clean(value), card_font(27),
                             col_w - 44),
                   font=card_font(27),
                   fill=colour or white)
        fy = H - 52
        d.text((pad, fy), "Mars Ai Assistant",
               font=card_font(20), fill=accent)
        brand = "#MarsAI"
        bw = d.textbbox((0, 0), brand, font=card_font(20))[2]
        d.text((W - pad - bw, fy), brand, font=card_font(20),
               fill=gray)
        buf = io.BytesIO()
        img.convert("RGB").save(buf, format="PNG")
        return buf.getvalue()
    except Exception:
        logger.exception("render_card failed")
        return None
