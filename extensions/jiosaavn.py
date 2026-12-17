import base64
import html
import ipaddress
import os
import time
from urllib.parse import urlparse

import requests

_SAAVN_API = "https://www.jiosaavn.com/api.php"
_UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                     "AppleWebKit/537.36 (KHTML, like Gecko) "
                     "Chrome/120.0 Safari/537.36"}

# Pure-Python DES (stdlib only).
_IP = [58,50,42,34,26,18,10,2,60,52,44,36,28,20,12,4,
       62,54,46,38,30,22,14,6,64,56,48,40,32,24,16,8,
       57,49,41,33,25,17,9,1,59,51,43,35,27,19,11,3,
       61,53,45,37,29,21,13,5,63,55,47,39,31,23,15,7]
_FP = [40,8,48,16,56,24,64,32,39,7,47,15,55,23,63,31,
       38,6,46,14,54,22,62,30,37,5,45,13,53,21,61,29,
       36,4,44,12,52,20,60,28,35,3,43,11,51,19,59,27,
       34,2,42,10,50,18,58,26,33,1,41,9,49,17,57,25]
_E = [32,1,2,3,4,5,4,5,6,7,8,9,8,9,10,11,12,13,12,13,14,15,16,17,
      16,17,18,19,20,21,20,21,22,23,24,25,24,25,26,27,28,29,28,29,30,31,32,1]
_P = [16,7,20,21,29,12,28,17,1,15,23,26,5,18,31,10,
      2,8,24,14,32,27,3,9,19,13,30,6,22,11,4,25]
_PC1 = [57,49,41,33,25,17,9,1,58,50,42,34,26,18,10,2,59,51,43,35,27,
        19,11,3,60,52,44,36,63,55,47,39,31,23,15,7,62,54,46,38,30,22,
        14,6,61,53,45,37,29,21,13,5,28,20,12,4]
_PC2 = [14,17,11,24,1,5,3,28,15,6,21,10,23,19,12,4,26,8,16,7,27,20,13,2,
        41,52,31,37,47,55,30,40,51,45,33,48,44,49,39,56,34,53,46,42,50,36,29,32]
_SHIFTS = [1,1,2,2,2,2,2,2,1,2,2,2,2,2,2,1]
_SBOX = [
 [14,4,13,1,2,15,11,8,3,10,6,12,5,9,0,7,
  0,15,7,4,14,2,13,1,10,6,12,11,9,5,3,8,
  4,1,14,8,13,6,2,11,15,12,9,7,3,10,5,0,
  15,12,8,2,4,9,1,7,5,11,3,14,10,0,6,13],
 [15,1,8,14,6,11,3,4,9,7,2,13,12,0,5,10,
  3,13,4,7,15,2,8,14,12,0,1,10,6,9,11,5,
  0,14,7,11,10,4,13,1,5,8,12,6,9,3,2,15,
  13,8,10,1,3,15,4,2,11,6,7,12,0,5,14,9],
 [10,0,9,14,6,3,15,5,1,13,12,7,11,4,2,8,
  13,7,0,9,3,4,6,10,2,8,5,14,12,11,15,1,
  13,6,4,9,8,15,3,0,11,1,2,12,5,10,14,7,
  1,10,13,0,6,9,8,7,4,15,14,3,11,5,2,12],
 [7,13,14,3,0,6,9,10,1,2,8,5,11,12,4,15,
  13,8,11,5,6,15,0,3,4,7,2,12,1,10,14,9,
  10,6,9,0,12,11,7,13,15,1,3,14,5,2,8,4,
  3,15,0,6,10,1,13,8,9,4,5,11,12,7,2,14],
 [2,12,4,1,7,10,11,6,8,5,3,15,13,0,14,9,
  14,11,2,12,4,7,13,1,5,0,15,10,3,9,8,6,
  4,2,1,11,10,13,7,8,15,9,12,5,6,3,0,14,
  11,8,12,7,1,14,2,13,6,15,0,9,10,4,5,3],
 [12,1,10,15,9,2,6,8,0,13,3,4,14,7,5,11,
  10,15,4,2,7,12,9,5,6,1,13,14,0,11,3,8,
  9,14,15,5,2,8,12,3,7,0,4,10,1,13,11,6,
  4,3,2,12,9,5,15,10,11,14,1,7,6,0,8,13],
 [4,11,2,14,15,0,8,13,3,12,9,7,5,10,6,1,
  13,0,11,7,4,9,1,10,14,3,5,12,2,15,8,6,
  1,4,11,13,12,3,7,14,10,15,6,8,0,5,9,2,
  6,11,13,8,1,4,10,7,9,5,0,15,14,2,3,12],
 [13,2,8,4,6,15,11,1,10,9,3,14,5,0,12,7,
  1,15,13,8,10,3,7,4,12,5,6,11,0,14,9,2,
  7,11,4,1,9,12,14,2,0,6,10,13,15,3,5,8,
  2,1,14,7,4,10,8,13,15,12,9,0,3,5,6,11],
]


def _permute(block, table, in_bits):
    out = 0
    for pos in table:
        out = (out << 1) | ((block >> (in_bits - pos)) & 1)
    return out


def _subkeys(key_bytes):
    key = int.from_bytes(key_bytes, "big")
    cd = _permute(key, _PC1, 64)
    c, d = cd >> 28, cd & 0xFFFFFFF
    keys = []
    for shift in _SHIFTS:
        c = ((c << shift) | (c >> (28 - shift))) & 0xFFFFFFF
        d = ((d << shift) | (d >> (28 - shift))) & 0xFFFFFFF
        keys.append(_permute((c << 28) | d, _PC2, 56))
    return keys


def _f(r, subkey):
    x = _permute(r, _E, 32) ^ subkey
    out = 0
    for i in range(8):
        chunk = (x >> (42 - 6 * i)) & 0x3F
        row = ((chunk & 0x20) >> 4) | (chunk & 1)
        col = (chunk >> 1) & 0xF
        out = (out << 4) | _SBOX[i][row * 16 + col]
    return _permute(out, _P, 32)


def des_ecb_decrypt(data: bytes, key: bytes) -> bytes:
    keys = _subkeys(key)
    out = bytearray()
    for i in range(0, len(data), 8):
        block = int.from_bytes(data[i:i + 8], "big")
        x = _permute(block, _IP, 64)
        l, r = x >> 32, x & 0xFFFFFFFF
        for j in range(15, -1, -1):
            l, r = r, l ^ _f(r, keys[j])
        out += _permute((r << 32) | l, _FP, 64).to_bytes(8, "big")
    pad = out[-1] if out else 0
    if 1 <= pad <= 8:
        out = out[:-pad]
    return bytes(out)


def search_songs(query: str, limit: int = 5):
    params = {"__call": "search.getResults", "q": query, "p": 1,
              "n": limit, "api_version": 4, "_format": "json",
              "_marker": 0, "ctx": "web6dot0"}
    r = requests.get(_SAAVN_API, params=params, headers=_UA, timeout=25)
    r.raise_for_status()
    payload = r.json()
    results = payload.get("results", []) if isinstance(payload, dict) else []
    if not isinstance(results, list):
        results = []
    out = []
    for item in results:
        if not isinstance(item, dict) or item.get("type") != "song":
            continue
        mi = item.get("more_info") or {}
        if not isinstance(mi, dict):
            mi = {}
        artist = ""
        am = mi.get("artistMap") or {}
        if not isinstance(am, dict):
            am = {}
        pa = am.get("primary_artists") or []
        if pa and isinstance(pa, list) and isinstance(pa[0], dict):
            artist = pa[0].get("name", "")
        try:
            duration = int(float(mi.get("duration", 0) or 0))
        except (TypeError, ValueError):
            duration = 0
        out.append({
            "id": item.get("id", ""),
            "title": html.unescape(str(item.get("title") or "")),
            "artist": html.unescape(str(artist or "")),
            "album": html.unescape(str(mi.get("album") or "")),
            "duration": duration,
        })
    return out


def song_media_url(song_id: str):
    params = {"__call": "song.getDetails", "pids": song_id,
              "api_version": 4, "_format": "json", "_marker": 0,
              "ctx": "web6dot0"}
    r = requests.get(_SAAVN_API, params=params, headers=_UA, timeout=25)
    r.raise_for_status()
    payload = r.json()
    songs = payload.get("songs", []) if isinstance(payload, dict) else []
    if not songs or not isinstance(songs[0], dict):
        raise RuntimeError("Song not found on JioSaavn.")
    mi = songs[0].get("more_info", {}) or {}
    if not isinstance(mi, dict):
        mi = {}
    enc = mi.get("encrypted_media_url") or ""
    if not isinstance(enc, str) or not enc:
        raise RuntimeError("No download URL from JioSaavn.")
    url = des_ecb_decrypt(base64.b64decode(enc), b"38346591")
    url = url.decode("utf-8", "ignore")
    if not url.startswith("http"):
        raise RuntimeError("Could not decode JioSaavn URL.")
    has_320 = str(mi.get("320kbps", "")).lower() == "true"
    if has_320 and "_96.mp4" in url:
        return url.replace("_96.mp4", "_320.mp4"), "320 kbps"
    if "_96.mp4" in url:
        return url.replace("_96.mp4", "_160.mp4"), "160 kbps"
    return url, "JioSaavn"


_BAD_VERSION_WORDS = ("karaoke", "instrumental", "cover", "remix",
                      "8d", "lofi", "slowed", "sped up", "reverb")


_STOP_WORDS = {"by", "the", "a", "an", "song", "official", "lyrics",
               "music", "video", "audio", "full", "hd", "hq", "new"}


def _split_title_artist(query: str):
    import re
    parts = re.split(r"\s+by\s+", query, maxsplit=1, flags=re.IGNORECASE)
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return query.strip(), ""


def _words(text: str):
    import re
    # Whitespace tokens: \w shreds Bangla vowel signs.
    out = set()
    for tok in re.findall(r"\S+", text.lower()):
        tok = tok.strip(".,!?()[]{}<>\"'’‘“”|:;-_/")
        if tok and tok not in _STOP_WORDS:
            out.add(tok)
    return out


def best_song(query: str):
    import math
    title_q, artist_q = _split_title_artist(query)
    twords = _words(title_q)
    awords = _words(artist_q)
    if not twords and not awords:
        return None
    # Title must match well (75% of its words).
    need = max(1, math.ceil(len(twords) * 0.75)) if twords else 0
    qlow = query.lower()
    songs = search_songs(query, limit=5)
    scored = []
    for s in songs:
        title_low = s["title"].lower()
        if any(w in title_low and w not in qlow
               for w in _BAD_VERSION_WORDS):
            continue
        # Whole-word matching: 'art' must not match 'party'.
        title_words = _words(s["title"])
        artist_words = _words(s["artist"])
        tscore = len(twords & title_words)
        ascore = len(awords & (artist_words | title_words))
        scored.append((tscore, ascore, s))
    scored.sort(key=lambda t: (-t[0], -t[1]))
    for tscore, ascore, s in scored:
        if tscore < need:
            continue
        # Short/common title word needs an artist match too; a long
        # distinctive word (e.g. 'Priyotoma') suffices alone.
        if (len(twords) == 1 and awords and ascore < 1
                and len(next(iter(twords))) < 8):
            continue
        try:
            url, quality = song_media_url(s["id"])
        except Exception:
            continue
        return (s["title"], s["artist"], url, quality,
                int(s.get("duration", 0) or 0))
    return None


def download_file(url: str, dest: str, progress_cb=None):
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    try:
        private = ipaddress.ip_address(host).is_private
    except ValueError:
        private = host in ("localhost",) or host.endswith(".local")
    if parsed.scheme != "https" or not host or private:
        raise RuntimeError("JioSaavn returned an unsafe download URL.")
    last_error = None
    for attempt in range(2):
        try:
            deadline = time.time() + 300
            total = 0
            with requests.get(url, stream=True, timeout=60,
                              headers=_UA) as r:
                r.raise_for_status()
                try:
                    expected = int(
                        r.headers.get("content-length") or 0)
                except (TypeError, ValueError):
                    expected = 0
                with open(dest, "wb") as fh:
                    for chunk in r.iter_content(chunk_size=1024 * 256):
                        if not chunk:
                            continue
                        total += len(chunk)
                        if progress_cb:
                            progress_cb(total, expected)
                        if total > 80 * 1024 * 1024:
                            raise RuntimeError(
                                "Song file is over 80 MB — too big.")
                        if time.time() > deadline:
                            raise TimeoutError(
                                "Download too slow — stopped after "
                                "5 minutes.")
                        fh.write(chunk)
            if os.path.exists(dest) and os.path.getsize(dest) > 0:
                return
            last_error = RuntimeError(
                "Download finished but the file is empty.")
        except (TimeoutError, RuntimeError):
            try:
                os.remove(dest)
            except OSError:
                pass
            raise  # retrying a crawl / oversize file only wastes data
        except Exception as e:
            last_error = e
    try:
        os.remove(dest)
    except OSError:
        pass
    raise last_error
