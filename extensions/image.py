import asyncio
import html
import io
import os
import re
import secrets
import subprocess
import tempfile
import time
from urllib.parse import quote

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest, TimedOut
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from extensions.common import (PersistedDict, Progress,
                               get_ffmpeg_path, key_file_path,
                               low_resource)

MAX_DOWNLOAD = 20 * 1024 * 1024
MAX_SEND = 49 * 1024 * 1024

ILOVEIMG_BASE = "https://api.ilovepdf.com/v1"
ILOVEIMG_HOST = "api.ilovepdf.com"
# iLoveIMG output cap, per side.
ILOVEIMG_MAX_SIDE = 4000

ILOVEIMG_SETUP = (
    "This needs the free iLoveIMG API keys — 2,500 credits/month, "
    "no card. Create a free project at developer.iloveimg.com, "
    "then save TWO files in the bot's api/ folder:\n\n"
    "SECRET key: private owner setup\n"
    "PUBLIC key: private owner setup\n\n"
    "Then restart the bot."
)

# short id -> {file_id, kind, name, at}; persisted.
_PENDING = PersistedDict("image_pending.json")
_PENDING_MAX = 100
for _pid, _e in list(_PENDING.items()):
    try:
        _at = float(_e.get("at") or 0) if isinstance(_e, dict) else 0
    except (TypeError, ValueError):
        _at = 0
    if not isinstance(_e, dict) or not _e.get("file_id") or \
            time.time() - _at > 7 * 86400:
        _PENDING.pop(_pid, None)
    elif _e.get("busy"):
        _e["busy"] = False

IMG_OPS = {
    "up2": "Upscale 2x",
    "up4": "Upscale 4x",
    "rembg": "Remove background",
    "bgblur": "Background blur",
    "bgbight": "Background brighten",
    "bgdark": "Background darken",
    "bgbw": "Background B&W",
    "strip": "Strip metadata",
}

RES_PRESETS = ["512x512", "800x600", "1024x1024", "1920x1080",
               "50%", "25%"]


def _read_key_token(filename: str) -> str:
    key_file = key_file_path(filename)
    if not key_file.exists():
        return ""
    try:
        text = key_file.read_text(encoding="utf-8-sig")
    except Exception:
        return ""
    tokens = [t for t in re.split(r"\s+", text) if t]
    keyish = [t for t in tokens
              if len(t) >= 20 and re.fullmatch(r"[A-Za-z0-9_.\-]+", t)]
    if keyish:
        return max(keyish, key=len)
    return tokens[0] if tokens else ""


def _iloveimg_key() -> str:
    key = os.getenv("ILOVEIMG_SECRET_KEY", "").strip()
    if key:
        return key
    return _read_key_token("iloveimg_key.txt")


def _iloveimg_public_key() -> str:
    key = os.getenv("ILOVEIMG_PUBLIC_KEY", "").strip()
    if key:
        return key
    return _read_key_token("iloveimg_public.txt")


def _key_status() -> str:
    secret = bool(_iloveimg_key())
    public = bool(_iloveimg_public_key())
    if secret and public:
        return "both keys found"
    if secret:
        return "secret key found, PUBLIC key missing (private owner setup)"
    if public:
        return "public key found, SECRET key missing (private owner setup)"
    return "no iLoveIMG keys found"


def _iloveimg_jwt(public_key: str, secret_key: str) -> str:
    import base64
    import hashlib
    import hmac
    import json
    import time

    def b64url(b: bytes) -> str:
        return base64.urlsafe_b64encode(b).rstrip(b"=").decode()

    now = int(time.time())
    delay = 5400
    header = {"typ": "JWT", "alg": "HS256"}
    payload = {
        "iss": ILOVEIMG_HOST,
        "aud": ILOVEIMG_HOST,
        "iat": now - delay,
        "nbf": now - delay,
        "exp": now + 3600 + delay,
        "jti": public_key,
    }
    h = b64url(json.dumps(header, separators=(",", ":")).encode())
    p = b64url(json.dumps(payload, separators=(",", ":")).encode())
    signing_input = f"{h}.{p}".encode()
    sig = hmac.new(secret_key.encode(), signing_input,
                   hashlib.sha256).digest()
    return f"{h}.{p}.{b64url(sig)}"


def _iloveimg_auth_headers() -> dict:
    secret = _iloveimg_key()
    public = _iloveimg_public_key()
    if secret and public:
        return {"Authorization": "Bearer " + _iloveimg_jwt(public, secret),
                "Accept": "application/json"}
    return {"X-Api-Key": secret}


def _iloveimg_error(r) -> str:
    try:
        msg = r.json().get("message", "") or ""
    except ValueError:
        msg = ""
    if r.status_code == 402:
        return ("iLoveIMG credits ran out — the free plan gives "
                "2,500 credits a month.")
    if r.status_code == 429:
        return "iLoveIMG rate limit — wait a bit and try again."
    if r.status_code == 401:
        return ("iLoveIMG rejected the API keys (401). "
                f"({_key_status()}.) Check that private owner setup "
                "holds the SECRET key and private owner setup "
                "holds the PUBLIC key from the SAME project at "
                "developer.iloveimg.com, then try again.")
    low = msg.lower()
    if "invalid_dimensions" in low or "invalid dimension" in low:
        return ("iLoveIMG couldn't use that image's size — it was "
                "too big or too small for this tool. Try a smaller "
                "photo, or use /res to shrink it first.")
    return (f"iLoveIMG returned an error ({r.status_code}). "
            f"{msg}".strip())


def _prep_for_iloveimg(data: bytes, factor: int = 1) -> bytes:
    Image = _pil()
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > 60_000_000:
        raise RuntimeError(
            "That image is too large to process safely. "
            "Shrink it with /res first, then try again.")
    w, h = img.size
    limit = ILOVEIMG_MAX_SIDE // max(1, factor)
    if max(w, h) <= limit:
        return data
    scale = limit / max(w, h)
    nw, nh = max(1, int(w * scale)), max(1, int(h * scale))
    small = img.convert("RGB").resize((nw, nh), Image.LANCZOS)
    buf = io.BytesIO()
    small.save(buf, "JPEG", quality=92)
    return buf.getvalue()


def _iloveimg_process(tool: str, data: bytes, filename: str,
                      extra: dict) -> bytes:
    import requests
    headers = _iloveimg_auth_headers()
    try:
        r = requests.get(f"{ILOVEIMG_BASE}/start/{tool}",
                         headers=headers, timeout=30)
    except Exception as e:
        raise RuntimeError(
            "iLoveIMG didn't answer — check the connection and try "
            "again.") from e
    if r.status_code == 401:
        raise RuntimeError(_iloveimg_error(r))
    if r.status_code != 200:
        raise RuntimeError(
            f"iLoveIMG returned an error ({r.status_code}). Try again.")
    try:
        start = r.json()
        server, task = start["server"], start["task"]
    except (ValueError, KeyError, TypeError) as e:
        raise RuntimeError(
            "iLoveIMG sent an unexpected reply. Try again.") from e
    if not re.fullmatch(r"[a-z0-9.-]+\.(ilovepdf|iloveimg)\.com",
                        str(server)):
        raise RuntimeError("iLoveIMG sent an unexpected reply. Try again.")
    try:
        r = requests.post(
            f"https://{server}/v1/upload",
            headers=headers, data={"task": task},
            files={"file": (filename, io.BytesIO(data))}, timeout=300)
        r.raise_for_status()
        server_filename = r.json()["server_filename"]
        body = {"task": task, "tool": tool,
                "files": [{"server_filename": server_filename,
                           "filename": filename}]}
        body.update(extra)
        r = requests.post(f"https://{server}/v1/process",
                          headers=headers, json=body, timeout=300)
        if r.status_code != 200:
            raise RuntimeError(_iloveimg_error(r))
        status = r.json().get("status", "")
        if status not in ("TaskSuccess", "TaskSuccessWithWarnings"):
            raise RuntimeError(
                f"iLoveIMG couldn't process that image ({status}).")
        # Stream with a cap; r.content loads unbounded into memory.
        with requests.get(
                f"https://{server}/v1/download/{quote(str(task), safe='')}",
                          headers=headers, timeout=300,
                          stream=True) as dl:
            dl.raise_for_status()
            chunks, total = [], 0
            for chunk in dl.iter_content(chunk_size=65536):
                if not chunk:
                    continue
                total += len(chunk)
                if total > MAX_SEND:
                    raise RuntimeError(
                        "The result is over 50 MB — Telegram bots "
                        "can't send files that big.")
                chunks.append(chunk)
            return b"".join(chunks)
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f"iLoveIMG failed: {e}") from e


def _pil():
    try:
        from PIL import Image
        return Image
    except ImportError:
        raise RuntimeError(
            "Pillow isn't installed, so image tools can't run.\n\n"
            "In Termux, run:\n"
            "pkg install python-pillow\n\n"
            "Then restart the bot.")


def _check_pixels(img):
    if img.width * img.height > 60_000_000:
        raise RuntimeError(
            "That image is too large to process safely. "
            "Shrink it with /res first, then try again.")


def _friendly_error(e) -> str:
    s = str(e)
    low = s.lower()
    if "cannot identify image" in low or "truncated" in low:
        return ("That file isn't a readable image — it may be "
                "corrupt or an unsupported format. Try a JPG or PNG.")
    if "decompression" in low or "pixels" in low:
        return ("That image is too large to process safely. "
                "Shrink it with /res first, then try again.")
    if "timed out" in low or "timeout" in low:
        return ("Timed out — the connection is too slow right now. "
                "Check your internet and try again.")
    return s


def _save(img, fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        img.save(buf, "JPEG", quality=92)
    elif fmt == "WEBP":
        img.save(buf, "WEBP", quality=92)
    elif fmt == "PNG":
        img.save(buf, "PNG")
    else:
        img.save(buf, fmt)
    return buf.getvalue()


def _upscale(data: bytes, factor: int):
    Image = _pil()
    ilove_err = ""
    if _iloveimg_key():
        try:
            safe = _prep_for_iloveimg(data, factor=factor)
            out = _iloveimg_process("upscaleimage", safe, "image.png",
                                    {"multiplier": factor})
            fmt = Image.open(io.BytesIO(out)).format or "PNG"
            return out, fmt, f"AI upscale {factor}x (iLoveIMG)"
        except Exception as e:
            ilove_err = str(e)
    img = Image.open(io.BytesIO(data))
    _check_pixels(img)
    fmt = img.format or "JPEG"
    if fmt not in ("JPEG", "PNG", "WEBP"):
        fmt = "PNG" if img.mode in ("RGBA", "LA", "P") else "JPEG"
    w, h = img.size
    # Cap output side: 4x a 4000px photo can OOM / exceed send limit.
    scale = min(factor, 8192 / max(w, h)) if max(w, h) else factor
    big = img.resize((max(1, int(w * scale)), max(1, int(h * scale))),
                     Image.LANCZOS)
    if "401" in ilove_err or "rejected the API keys" in ilove_err:
        why = (f"iLoveIMG rejected the keys. ({_key_status()}.) "
               "Check iloveimg_key.txt (SECRET) + "
               "iloveimg_public.txt (PUBLIC) from the same project.")
    elif "size" in ilove_err.lower() or "dimension" in ilove_err.lower():
        why = "iLoveIMG couldn't use that image's size."
    elif ilove_err:
        why = "iLoveIMG didn't work this time."
    else:
        why = "Add the free iLoveIMG keys for AI quality."
    if scale < factor:
        note = (f"Upscaled ~{scale:.1f}x, capped at 8192px "
                f"(basic interpolation — {why})")
    else:
        note = (f"Upscaled {factor}x (basic interpolation — {why})")
    return _save(big.convert("RGB") if fmt == "JPEG" else big, fmt), \
        fmt, note


def _remove_bg(data: bytes):
    ilove_err = None
    if _iloveimg_key():
        try:
            safe = _prep_for_iloveimg(data)
            out = _iloveimg_process("removebackgroundimage", safe,
                                    "image.png", {})
            return out, "PNG", "Background removed (iLoveIMG, transparent PNG)"
        except Exception as e:
            # Keep real reason for the user if rembg also fails.
            ilove_err = str(e)
    rembg_err = None
    try:
        import rembg
        Image = _pil()
        out = rembg.remove(Image.open(io.BytesIO(data)))
        buf = io.BytesIO()
        out.save(buf, "PNG")
        return buf.getvalue(), "PNG", \
            "Background removed (rembg, transparent PNG)"
    except ImportError:
        pass
    except Exception as e:
        rembg_err = str(e)
    if _iloveimg_key():
        detail = f" iLoveIMG said: {ilove_err}" if ilove_err else ""
        if rembg_err:
            detail += f" rembg also failed: {rembg_err}"
        raise RuntimeError(
            "iLoveIMG couldn't remove the background."
            f"{detail} ({_key_status()}.) Check private owner setup "
            "(SECRET) + private owner setup (PUBLIC) from the "
            "same project — or install rembg for a free local "
            "remove-bg.")
    raise RuntimeError(ILOVEIMG_SETUP)


def _get_mask(data: bytes):
    Image = _pil()
    err = ""
    try:
        import rembg
        out = rembg.remove(Image.open(io.BytesIO(data)))
        if out.mode == "RGBA":
            return out.split()[3], "rembg", ""
    except ImportError:
        pass
    except Exception as e:
        err = f"rembg failed: {e}"
    if _iloveimg_key():
        try:
            safe = _prep_for_iloveimg(data)
            png = _iloveimg_process("removebackgroundimage", safe,
                                    "image.png", {})
            rgba = Image.open(io.BytesIO(png))
            if rgba.mode == "RGBA":
                return rgba.split()[3], "iLoveIMG", ""
            err = "iLoveIMG returned no transparent mask."
        except Exception as e:
            err = str(e)
    return None, None, err


_BG_EFFECTS = {"bgblur", "bgbight", "bgdark", "bgbw"}


def _bg_effect(data: bytes, effect: str):
    Image = _pil()
    from PIL import ImageEnhance, ImageFilter
    _src = Image.open(io.BytesIO(data))
    if _src.width * _src.height > 60_000_000:
        raise RuntimeError(
            "That image is too large to process safely. "
            "Shrink it with /res first, then try again.")
    img = _src.convert("RGB")
    mask, source, mask_err = _get_mask(data)
    if mask is None:
        if mask_err:
            raise RuntimeError(
                f"Background engine failed: {mask_err}")
        raise RuntimeError(
            "No background engine is set up. Add the free iLoveIMG "
            "keys (see /img help) or install rembg — background "
            "effects need a mask engine.")
    bg = img.copy()
    if effect == "bgblur":
        bg = bg.filter(ImageFilter.GaussianBlur(18))
    elif effect == "bgbight":
        bg = ImageEnhance.Brightness(bg).enhance(1.6)
    elif effect == "bgdark":
        bg = ImageEnhance.Brightness(bg).enhance(0.45)
    elif effect == "bgbw":
        bg = bg.convert("L").convert("RGB")
    # Mask may be smaller (pre-scaled); composite needs equal sizes.
    if mask.size != img.size:
        mask = mask.resize(img.size, Image.LANCZOS)
    mask = mask.filter(ImageFilter.GaussianBlur(2))
    out = Image.composite(img, bg, mask)
    label = {"bgblur": "Background blurred",
             "bgbight": "Background brightened",
             "bgdark": "Background darkened",
             "bgbw": "Background black & white"}[effect]
    return _save(out, "JPEG"), "JPEG", f"{label} ({source} mask)"


def _strip_metadata(data: bytes):
    Image = _pil()
    img = Image.open(io.BytesIO(data))
    _check_pixels(img)
    fmt = img.format or "JPEG"
    if fmt not in ("JPEG", "PNG", "WEBP"):
        fmt = "PNG" if img.mode in ("RGBA", "LA", "P") else "JPEG"
    removed = 0
    try:
        removed = len(img.getexif() or {})
    except Exception:
        removed = 0
    out = img.copy()
    buf = io.BytesIO()
    if fmt == "JPEG":
        out.save(buf, "JPEG", quality=95, exif=b"")
    elif fmt == "PNG":
        out.save(buf, "PNG")
    elif fmt == "WEBP":
        out.save(buf, "WEBP", quality=95)
    else:
        out.save(buf, fmt)
    if removed:
        note = f"Metadata stripped — removed {removed} EXIF tag(s)."
    else:
        note = "No EXIF metadata found — saved a clean copy."
    return buf.getvalue(), fmt, note


def _parse_res_spec(text: str):
    m = re.fullmatch(r"(\d{2,5})x(\d{2,5})", text.strip().lower())
    if m:
        return int(m.group(1)), int(m.group(2)), None
    m = re.fullmatch(r"(\d{1,3})%", text.strip())
    if m and 1 <= int(m.group(1)) <= 100:
        return None, None, int(m.group(1))
    return None


def _resize_image(data: bytes, spec: str):
    Image = _pil()
    parsed = _parse_res_spec(spec)
    if not parsed:
        raise RuntimeError(
            "Bad size — use WIDTHxHEIGHT like 800x600, or a "
            "percentage like 50%.")
    w, h, pct = parsed
    img = Image.open(io.BytesIO(data))
    _check_pixels(img)
    fmt = img.format or "JPEG"
    if fmt == "GIF" and getattr(img, "n_frames", 1) > 1:
        return _resize_gif(data, w, h, pct)
    if pct:
        w, h = max(1, img.width * pct // 100), max(1, img.height * pct // 100)
    if w > 4096 or h > 4096:
        raise RuntimeError("That size is too big — max 4096px per side.")
    out = img.resize((w, h), Image.LANCZOS)
    if fmt not in ("JPEG", "PNG", "WEBP"):
        fmt = "PNG" if img.mode in ("RGBA", "LA", "P") else "JPEG"
    if fmt == "JPEG":
        out = out.convert("RGB")
    return _save(out, fmt), fmt, f"Resized to {w}×{h}", False


def _resize_gif(data: bytes, w, h, pct):
    Image = _pil()
    src = Image.open(io.BytesIO(data))
    if pct:
        w, h = max(1, src.width * pct // 100), max(1, src.height * pct // 100)
    if w > 4096 or h > 4096:
        raise RuntimeError("That size is too big — max 4096px per side.")
    if src.width * src.height > 60_000_000:
        raise RuntimeError("That GIF is too large to process safely.")
    frames, durations = [], []
    try:
        while True:
            frame = src.convert("RGBA").resize((w, h), Image.LANCZOS)
            frames.append(frame)
            if len(frames) * w * h > 60_000_000:
                raise RuntimeError(
                    "That GIF is too large to resize here "
                    "(too many big frames). Try a smaller size.")
            if len(frames) > 500:
                raise RuntimeError(
                    "That GIF has too many frames to resize here "
                    "(over 500).")
            durations.append(src.info.get("duration", 100))
            src.seek(src.tell() + 1)
    except EOFError:
        pass
    buf = io.BytesIO()
    frames[0].save(buf, "GIF", save_all=True,
                   append_images=frames[1:], duration=durations,
                   loop=src.info.get("loop", 0), optimize=True)
    return buf.getvalue(), "GIF", f"Resized GIF to {w}×{h}", True


def _video_dims(path: str):
    ffmpeg = get_ffmpeg_path()
    r = subprocess.run([ffmpeg, "-i", path], capture_output=True,
                       text=True, timeout=30)
    m = re.search(r"Video:.*?(\d{2,5})x(\d{2,5})", r.stderr)
    if not m:
        raise RuntimeError("Couldn't read that video's size.")
    return int(m.group(1)), int(m.group(2))


def _resize_video(data: bytes, spec: str):
    ffmpeg = get_ffmpeg_path()
    if not ffmpeg:
        raise RuntimeError(
            "Resizing animations needs ffmpeg, which the bot can't "
            "see on this phone. It works where ffmpeg "
            "is installed.")
    parsed = _parse_res_spec(spec)
    if not parsed:
        raise RuntimeError(
            "Bad size — use WIDTHxHEIGHT like 800x600, or a "
            "percentage like 50%.")
    w, h, pct = parsed
    with tempfile.TemporaryDirectory() as td:
        src = os.path.join(td, "in.mp4")
        dst = os.path.join(td, "out.mp4")
        with open(src, "wb") as f:
            f.write(data)
        if pct:
            vw, vh = _video_dims(src)
            w, h = max(2, vw * pct // 100), max(2, vh * pct // 100)
        if w > 4096 or h > 4096:
            raise RuntimeError("That size is too big — max 4096px per side.")
        # libx264/yuv420p needs even dimensions.
        w, h = max(2, w - w % 2), max(2, h - h % 2)
        try:
            r = subprocess.run(
                [ffmpeg, "-y",
                 *(["-threads", "1"] if low_resource() else []),
                 "-i", src, "-vf", f"scale={w}:{h}",
                 "-c:v", "libx264",
                 *(["-preset", "ultrafast"] if low_resource() else []),
                 "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "128k", dst],
                capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            raise RuntimeError(
                "Resizing that animation took too long — try a "
                "smaller size.")
        if r.returncode != 0 or not os.path.exists(dst):
            raise RuntimeError("ffmpeg couldn't resize that animation.")
        with open(dst, "rb") as f:
            out = f.read()
    if len(out) > MAX_SEND:
        raise RuntimeError(
            "The resized animation is over 50 MB — Telegram bots "
            "can't send files that big.")
    return out, "MP4", f"Resized animation to {w}×{h}", False


def _run_img_op(op: str, data: bytes):
    if op in ("up2", "up4"):
        return _upscale(data, 2 if op == "up2" else 4)
    if op == "rembg":
        return _remove_bg(data)
    if op in _BG_EFFECTS:
        return _bg_effect(data, op)
    if op == "strip":
        return _strip_metadata(data)
    raise RuntimeError("Unknown operation.")


def _run_res(spec: str, data: bytes, kind: str, filename: str = ""):
    if kind == "anim":
        return _resize_video(data, spec)
    return _resize_image(data, spec)


def _compress_to_kb(data: bytes, target_kb: int) -> bytes:
    try:
        from PIL import Image
    except ImportError:
        raise RuntimeError(
            "Pillow is not installed, so I can't compress images.\n\n"
            "In Termux, run this in the Pyroid folder:\n"
            "pkg install python-pillow\n\n"
            "Then restart the bot."
        )
    img = Image.open(io.BytesIO(data))
    if img.width * img.height > 60_000_000:
        raise RuntimeError(
            "That image is too large to process safely. "
            "Shrink it with /res first, then try again.")
    # JPEG has no alpha; composite on white.
    if img.mode in ("RGBA", "LA", "P"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        if img.mode == "P":
            img = img.convert("RGBA")
        alpha = img.split()[-1] if img.mode in ("RGBA", "LA") else None
        bg.paste(img, mask=alpha)
        img = bg
    elif img.mode != "RGB":
        img = img.convert("RGB")
    target = target_kb * 1024
    scale = 1.0
    smallest = None
    while scale >= 0.05:
        w = max(1, int(img.width * scale))
        h = max(1, int(img.height * scale))
        work = img if scale == 1.0 else img.resize((w, h), Image.LANCZOS)
        lo, hi = 5, 95
        best = None
        while lo <= hi:
            mid = (lo + hi) // 2
            buf = io.BytesIO()
            work.save(buf, "JPEG", quality=mid)
            size = buf.tell()
            if smallest is None or size < len(smallest):
                smallest = buf.getvalue()
            if size <= target:
                best = buf.getvalue()
                lo = mid + 1
            else:
                hi = mid - 1
        if best is not None:
            return best
        scale *= 0.7
    return smallest


def _parse_resize_kb(text: str):
    if not text:
        return None
    m = re.match(r"^\s*(\d+)\s*(?:kb|k)?\s*$", text.strip(), re.I)
    if not m:
        return None
    kb = int(m.group(1))
    return max(10, min(5000, kb))


def _store_pending(file_id: str, kind: str, name: str,
                   user_id=None) -> str:
    pid = secrets.token_hex(4)
    while pid in _PENDING:
        pid = secrets.token_hex(4)
    now = time.time()
    for old in [k for k, v in list(_PENDING.items())
                if not isinstance(v, dict)
                or not isinstance(v.get("at"), (int, float))
                or now - v["at"] > 7 * 86400]:
        _PENDING.pop(old, None)
    while len(_PENDING) >= _PENDING_MAX:
        _PENDING.pop(next(iter(_PENDING)))
    _PENDING[pid] = {"file_id": file_id, "kind": kind, "name": name,
                     "user_id": user_id, "at": time.time()}
    return pid


def _replied_file(message):
    rep = message.reply_to_message or message
    if rep.photo:
        photo = rep.photo[-1]
        if photo.file_size and photo.file_size > MAX_DOWNLOAD:
            raise RuntimeError(
                "That image is over 20 MB — Telegram bots can't "
                "download files that big.")
        return photo.file_id, "photo", "photo.jpg"
    doc = rep.document
    if doc:
        mime = (doc.mime_type or "").lower()
        if doc.file_size and doc.file_size > MAX_DOWNLOAD:
            raise RuntimeError(
                "That file is over 20 MB — Telegram bots can't "
                "download files that big.")
        if mime == "image/gif":
            return doc.file_id, "gif", doc.file_name or "image.gif"
        if mime.startswith("image/") and mime != "image/svg+xml":
            return doc.file_id, "image", doc.file_name or "image.jpg"
    if rep.animation:
        anim = rep.animation
        if anim.file_size and anim.file_size > MAX_DOWNLOAD:
            raise RuntimeError(
                "That animation is over 20 MB — Telegram bots can't "
                "download files that big.")
        return anim.file_id, "anim", anim.file_name or "animation.mp4"
    if rep.sticker and not rep.sticker.is_animated \
            and not getattr(rep.sticker, "is_video", False):
        st = rep.sticker
        if st.file_size and st.file_size > MAX_DOWNLOAD:
            raise RuntimeError("That sticker is over 20 MB.")
        return st.file_id, "image", "sticker.webp"
    return None


async def _download_pending(context, entry) -> bytes:
    tg_file = await context.bot.get_file(
        entry["file_id"], read_timeout=60, connect_timeout=30)
    data = await tg_file.download_as_bytearray(
        read_timeout=300, write_timeout=60, connect_timeout=30,
        pool_timeout=30)
    if len(data) > MAX_DOWNLOAD:
        raise RuntimeError(
            "That file is over 20 MB — Telegram bots can't download "
            "files that big.")
    return bytes(data)


_SEND_KW = dict(read_timeout=120, write_timeout=300,
                connect_timeout=30, pool_timeout=30)


async def _send_result(message, data: bytes, fmt: str, note: str):
    if len(data) > MAX_SEND:
        raise RuntimeError(
            "The result is over 50 MB — Telegram bots can't send "
            "files that big.")
    size = (f"{max(1, round(len(data) / 1024))} KB"
            if len(data) < 1048576
            else f"{len(data) / 1048576:.2f} MB")
    caption = f"✅ {note}\nSize: {size}"
    for attempt in range(2):
        bio = io.BytesIO(data)
        try:
            if fmt == "PNG":
                await message.reply_document(
                    document=bio, filename="result.png",
                    caption=caption, **_SEND_KW)
            elif fmt == "GIF":
                await message.reply_animation(
                    animation=bio, filename="result.gif",
                    caption=caption, **_SEND_KW)
            elif fmt == "MP4":
                await message.reply_animation(
                    animation=bio, filename="result.mp4",
                    caption=caption, **_SEND_KW)
            elif fmt == "WEBP":
                await message.reply_document(
                    document=bio, filename="result.webp",
                    caption=caption, **_SEND_KW)
            else:
                await message.reply_photo(
                    photo=bio, caption=caption, **_SEND_KW)
            return
        except BadRequest:
            # Photo limits hit; a document always goes through.
            ext = {"PNG": "png", "GIF": "gif", "MP4": "mp4",
                   "WEBP": "webp"}.get(fmt, "jpg")
            await message.reply_document(
                document=io.BytesIO(data), filename=f"result.{ext}",
                caption=caption, **_SEND_KW)
            return
        except TimedOut:
            if attempt == 1:
                raise RuntimeError(
                    "Timed out sending the result — the connection "
                    "is too slow right now. Try again when your "
                    "data is faster.")


def _img_menu(pid: str):
    kb = [
        [InlineKeyboardButton("⬆️ Upscale 2x", callback_data=f"img:up2:{pid}"),
         InlineKeyboardButton("⬆️ Upscale 4x", callback_data=f"img:up4:{pid}")],
        [InlineKeyboardButton("🪄 Remove BG", callback_data=f"img:rembg:{pid}")],
        [InlineKeyboardButton("🖼️ BG Blur", callback_data=f"img:bgblur:{pid}"),
         InlineKeyboardButton("☀️ BG Brighten", callback_data=f"img:bgbight:{pid}")],
        [InlineKeyboardButton("🌑 BG Darken", callback_data=f"img:bgdark:{pid}"),
         InlineKeyboardButton("⚫ BG B&W", callback_data=f"img:bgbw:{pid}")],
        [InlineKeyboardButton("🧹 Strip Metadata", callback_data=f"img:strip:{pid}")],
    ]
    return InlineKeyboardMarkup(kb)


def _res_menu(pid: str):
    rows = []
    for i in range(0, len(RES_PRESETS), 2):
        row = [InlineKeyboardButton(
            p, callback_data=f"res:{p}:{pid}") for p in RES_PRESETS[i:i + 2]]
        rows.append(row)
    return InlineKeyboardMarkup(rows)


async def img_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.effective_user is None:
        return
    try:
        found = _replied_file(update.message)
    except RuntimeError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if not found:
        await update.message.reply_text(
            "🖼️ <b>Image Tools</b>\n\n"
            "Reply to a photo or image with <code>/img</code>, "
            "then pick an operation.\n\n"
            "⬆️ Upscale 2x / 4x: AI quality, basic fallback\n"
            "🪄 Remove BG: transparent PNG\n"
            "🎨 BG Blur / Brighten / Darken / B&amp;W: background "
            "only\n"
            "🧹 Strip Metadata: removes EXIF, no key needed",
            parse_mode="HTML")
        return
    file_id, kind, name = found
    if kind in ("gif", "anim"):
        await update.message.reply_text(
            "That's an animation — /img works on still images. "
            "Use /res to resize it.")
        return
    pid = _store_pending(file_id, kind, name,
                         update.effective_user.id)
    await update.message.reply_text(
        "🖼️ <b>Image Tools</b>\n\nPick an operation:",
        parse_mode="HTML",
        reply_markup=_img_menu(pid))


async def res_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.effective_user is None:
        return
    try:
        found = _replied_file(update.message)
    except RuntimeError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if not found:
        await update.message.reply_text(
            "📐 <b>Resize Image</b>\n\n"
            "Reply to an image, GIF or animation.\n\n"
            "Custom size: <code>/res 800x600</code>\n"
            "Percentage: <code>/res 50%</code>\n\n"
            "Or send <code>/res</code> alone and pick a preset.",
            parse_mode="HTML")
        return
    file_id, kind, name = found
    if context.args:
        spec = context.args[0]
        if not _parse_res_spec(spec):
            await update.message.reply_text(
                "Bad size — use WIDTHxHEIGHT like 800x600, or a "
                "percentage like 50%.")
            return
        p = await Progress.send(
            update.message,
            f"📐 <b>Resizing to {html.escape(spec)}…</b>")
        try:
            data = await _download_pending(context, {"file_id": file_id})
            out, fmt, note, _gif = await asyncio.to_thread(
                _run_res, spec, data, kind, name)
            p.stage("📤 Sending…")
            await _send_result(update.message, out, fmt, note)
            await p.finish()
        except Exception as e:
            await p.fail(
                f"❌ {html.escape(_friendly_error(e))}")
        return
    pid = _store_pending(file_id, kind, name,
                         update.effective_user.id)
    await update.message.reply_text(
        "📐 <b>Resize Image</b>\n\n"
        "Pick a size, or send <code>/res 800x600</code> for a "
        "custom size:",
        parse_mode="HTML",
        reply_markup=_res_menu(pid))


async def img_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message is None:
        await query.answer("That menu expired — reply again with /img.",
                           show_alert=True)
        return
    parts = (query.data or "").split(":")
    if len(parts) < 3:
        await query.answer("That menu expired — reply again with /img.",
                           show_alert=True)
        return
    op, pid = parts[1], parts[2]
    entry = _PENDING.get(pid)
    if not entry:
        await query.answer("That image expired — reply to it again "
                           "with /img.", show_alert=True)
        return
    if entry.get("user_id") and \
            entry["user_id"] != query.from_user.id:
        await query.answer("That menu belongs to someone else — "
                           "reply to your own image with /img.",
                           show_alert=True)
        return
    if entry.get("busy"):
        await query.answer("Already working on it 🙂", show_alert=True)
        return
    entry["busy"] = True
    label = IMG_OPS.get(op, "Working")
    p = Progress(query.message, f"🖼️ <b>{html.escape(label)}…</b>")
    try:
        await query.answer(f"{label}…")
        await p.start()
        data = await _download_pending(context, entry)
        out, fmt, note = await asyncio.to_thread(_run_img_op, op, data)
        p.stage("📤 Sending…")
        await _send_result(query.message, out, fmt, note)
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ {html.escape(_friendly_error(e))}")
    finally:
        entry["busy"] = False


async def res_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    if query.message is None:
        await query.answer("That menu expired — reply again with /res.",
                           show_alert=True)
        return
    parts = (query.data or "").split(":")
    if len(parts) < 3:
        await query.answer("That menu expired — reply again with /res.",
                           show_alert=True)
        return
    spec, pid = parts[1], parts[2]
    entry = _PENDING.get(pid)
    if not entry:
        await query.answer("That image expired — reply to it again "
                           "with /res.", show_alert=True)
        return
    if entry.get("user_id") and \
            entry["user_id"] != query.from_user.id:
        await query.answer("That menu belongs to someone else — "
                           "reply to your own image with /res.",
                           show_alert=True)
        return
    if entry.get("busy"):
        await query.answer("Already working on it 🙂", show_alert=True)
        return
    entry["busy"] = True
    p = Progress(
        query.message,
        f"📐 <b>Resizing to {html.escape(spec)}…</b>")
    try:
        await query.answer(f"Resizing to {spec}…")
        await p.start()
        data = await _download_pending(context, entry)
        out, fmt, note, _gif = await asyncio.to_thread(
            _run_res, spec, data, entry["kind"], entry["name"])
        p.stage("📤 Sending…")
        await _send_result(query.message, out, fmt, note)
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ {html.escape(_friendly_error(e))}")
    finally:
        entry["busy"] = False


async def resize_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    target_kb = _parse_resize_kb(context.args[0]) if context.args else None
    if target_kb is None:
        await update.message.reply_text(
            "📏 <b>Resize Photo to KB</b>\n\n"
            "Reply to a photo and I'll compress it to at most "
            "that size — perfect for forms.\n\n"
            "Form photo: <code>/resize 100</code>\n"
            "Medium: <code>/resize 200</code>\n"
            "Large: <code>/resize 500</code>\n\n"
            "Or send a photo with <code>/resize 100</code> as "
            "its caption.\n"
            "Range: 10 KB to 5000 KB",
            parse_mode="HTML")
        return
    try:
        found = _replied_file(update.message)
    except RuntimeError as e:
        await update.message.reply_text(f"❌ {e}")
        return
    if not found and update.message.photo:
        photo = update.message.photo[-1]
        if photo.file_size and photo.file_size > MAX_DOWNLOAD:
            await update.message.reply_text(
                "❌ That image is over 20 MB — Telegram bots can't "
                "download files that big.")
            return
        found = (photo.file_id, "photo", "photo.jpg")
    if not found:
        await update.message.reply_text(
            "📏 <b>Resize Photo to KB</b>\n\n"
            "Reply to a photo first.\n\n"
            "Example: <code>/resize 100</code>",
            parse_mode="HTML")
        return
    file_id, kind, name = found
    if kind in ("gif", "anim"):
        await update.message.reply_text(
            "❌ /resize works on still photos, not GIFs or animations.\n"
            "Use /res to resize those instead.")
        return
    p = await Progress.send(
        update.message,
        f"📏 <b>Compressing to {target_kb} KB…</b>")
    try:
        data = await _download_pending(context, {"file_id": file_id})
        orig_kb = len(data) / 1024
        out = await asyncio.to_thread(_compress_to_kb, data, target_kb)
        new_kb = len(out) / 1024
        note = (f"📏 {new_kb:.0f} KB (was {orig_kb:.0f} KB)"
                + (" — smallest I could make it" if new_kb > target_kb else ""))
        p.stage("📤 Sending…")
        await _send_result(update.message, out, "JPEG", note)
        await p.finish()
    except Exception as e:
        await p.fail(f"❌ {html.escape(_friendly_error(e))}")


def register(app):
    app.add_handler(CommandHandler("img", img_cmd))
    app.add_handler(CommandHandler("res", res_cmd))
    app.add_handler(CommandHandler("resize", resize_cmd))
    app.add_handler(CallbackQueryHandler(img_callback, pattern=r"^img:"))
    app.add_handler(CallbackQueryHandler(res_callback, pattern=r"^res:"))
