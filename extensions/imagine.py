import asyncio
import base64
import html
import io
import json
import os
import re
import secrets
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests
from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.error import BadRequest
from telegram.ext import (CallbackQueryHandler, CommandHandler,
                          ContextTypes)

from extensions.common import PersistedDict, Progress, key_file_path
try:
    from extensions import privacy as _privacy
except ImportError:
    import privacy as _privacy

DHAKA = ZoneInfo("Asia/Dhaka")
_STATE = PersistedDict("imagine_state.json")
_SEM = asyncio.Semaphore(2)
_gemini_dead = {}
# Gemini image models, cheapest/most-likely-free first. Nano Banana 2
# Lite / 2 / original per ai.google.dev model list. Free-tier image
# quota is not guaranteed (2.5 was paid-only), so a 429/403 on one
# model cools only that model down and Cloudflare takes over.
_GEMINI_MODELS = ("gemini-3.1-flash-lite-image",
                  "gemini-3.1-flash-image",
                  "gemini-2.5-flash-image")
_ASPECT = {"square": "1:1", "wide": "16:9", "tall": "9:16"}
_last_errors = {}
_last_success = {}

STYLES = {
    "auto": ("🎨 Auto", ""),
    "photo": ("📷 Photo",
              ", candid unedited photograph, crisp natural daylight "
              "or light overcast, clean contrast, true-to-life white "
              "balance, realistic shadows, relaxed natural pose with "
              "hands at ease, authentic skin texture and fabric "
              "creases, realistic background depth, 35mm lens, "
              "moderate depth of field, subtle sensor grain"),
    "anime": ("🎌 Anime",
              ", anime illustration, clean line art, cel shading, "
              "expressive character design, painted background"),
    "art": ("🖼️ Art",
            ", digital painting, visible brushwork, balanced "
            "composition, natural color harmony, soft directional "
            "light"),
    "logo": ("🔷 Logo",
             ", minimalist logo design, flat vector, clean shapes, "
             "plain background, centered"),
}
SIZES = {
    "square": ("⬛ Square", 1024, 1024),
    "wide": ("▭ Wide", 1280, 704),
    "tall": ("▯ Tall", 704, 1280),
}
_BLOCKED = re.compile(
    r"\b(nude|naked|porn|xxx|sex|erotic|hentai|nsfw|"
    r"child|kid|minor|underage)\b|নগ্ন|পর্ন", re.I)
_USAGE = (
    "🎨 <b>AI Image</b>\n\n"
    "Just describe it — best photo quality is automatic, "
    "no flags needed.\n\n"
    "<code>/imagine boy standing on Dhaka street</code>\n"
    "<code>/imagine young man in black suit, Dhaka street</code>\n"
    "<code>/imagine ঢাকার রিকশা, বৃষ্টির দিন</code>\n\n"
    "Optional: <code>--anime</code> <code>--art</code> "
    "<code>--logo</code> <code>--wide</code> <code>--tall</code>\n\n"
    "💎 Premium: faster, more images per day."
)


class ImagineError(Exception):
    def __init__(self, msg, retry_after=0):
        super().__init__(msg)
        self.retry_after = retry_after


def _key(*names):
    for name in names:
        env = os.environ.get(name.upper().replace(".TXT", ""), "")
        if env.strip():
            return env.strip()
        path = key_file_path(name)
        try:
            if path.exists():
                tokens = [t for t in re.split(
                    r"\s+", path.read_text(encoding="utf-8-sig")) if t]
                if tokens:
                    return max(tokens, key=len)
        except Exception:
            pass
    return ""


def _is_premium(uid):
    try:
        from extensions.owner import is_approved, is_owner
        return is_owner(uid), is_approved(uid)
    except Exception:
        return False, False


_INTENT = (
    ("anime", ("anime", "manga", "cartoon", "অ্যানিমে", "কার্টুন")),
    ("logo", ("logo", "লোগো")),
    ("art", ("painting", "watercolor", "oil painting", "sketch",
             "drawing", "পেইন্টিং", "আঁকা ছবি")),
)


def _parse(text):
    style, size, raw, debug, words = "photo", "square", False, False, []
    explicit = False
    for w in (text or "").split():
        low = w.lower().strip(":")
        if low == "--raw":
            raw = True
        elif low == "--debug":
            debug = True
        elif low in ("--pro", "--doc"):
            style, explicit = "photo", True
        elif w.startswith("--") and low[2:] in STYLES:
            style = "photo" if low[2:] == "auto" else low[2:]
            explicit = True
        elif w.startswith("--") and low[2:] in SIZES:
            size = low[2:]
        elif low in STYLES and not words and w.endswith(":"):
            style = "photo" if low == "auto" else low
            explicit = True
        else:
            words.append(w)
    prompt = " ".join(words).strip()
    if not explicit and not raw:
        low = prompt.lower()
        for name, keys in _INTENT:
            if any(k in low for k in keys):
                style = name
                break
    return prompt, style, size, raw, debug


def _chat_enhance(system, prompt):
    groq = _key("groq_key.txt")
    if groq:
        try:
            r = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers={"Authorization": f"Bearer {groq}"},
                json={"model": "llama-3.1-8b-instant",
                      "temperature": 0.4, "max_tokens": 220,
                      "messages": [{"role": "system",
                                    "content": system},
                                   {"role": "user",
                                    "content": prompt}]}, timeout=(10, 25))
            if r.ok:
                out = r.json()["choices"][0]["message"]["content"]
                out = out.strip().strip('"')
                if 10 < len(out) < 1000:
                    return out
        except Exception:
            pass
    gem = _key("gemini_key.txt", "google_key.txt")
    if gem:
        for model in ("gemini-3.5-flash-lite", "gemini-2.5-flash-lite"):
            try:
                r = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/"
                    f"models/{model}:generateContent",
                    headers={"x-goog-api-key": gem},
                    json={"systemInstruction": {"parts": [
                              {"text": system}]},
                          "contents": [{"parts": [{"text": prompt}]}],
                          "generationConfig": {"temperature": 0.4,
                                               "maxOutputTokens": 220}},
                    timeout=(10, 25))
                if r.ok:
                    parts = (r.json()["candidates"][0]["content"]
                             ["parts"])
                    out = "".join(x.get("text", "") for x in parts)
                    out = out.strip().strip('"')
                    if 10 < len(out) < 1000:
                        return out
            except Exception:
                continue
    return ""


_BUZZ = re.compile(
    r"\b(photorealistic|hyper[- ]?realistic|ultra[- ]detailed|"
    r"masterpiece|8k|4k|best quality|award[- ]winning|"
    r"dusty haze|cinematic(?: glow)?|unreal engine|heavy bokeh(?: blur)?)\b[, ]*",
    re.I)


def _clean_prompt(text):
    return re.sub(r"\s{2,}", " ", _BUZZ.sub("", text or "")).strip(" ,")


_SCENES = {
    "night": ("night", "midnight", "evening street", "neon", "রাত",
              "low light", "dark street", "lamp"),
    "food": ("food", "biryani", "burger", "coffee", "tea", "cake",
             "product", "plate", "restaurant table", "খাবার", "চা"),
    "landscape": ("landscape", "mountain", "river", "building",
                  "architecture", "bridge", "skyline", "village",
                  "field", "sea", "beach", "পাহাড়", "নদী"),
}
_SCENE_SUFFIX = {
    "portrait": ", candid documentary framing slightly off-center, "
                "relaxed hands clearly in frame, real skin "
                "micro-texture with visible pores and stray hairs, "
                "clothing creases and wear, subject sharing the "
                "same light and sharpness as the surroundings, "
                "unedited 35mm photo, natural white balance, "
                "realistic shadow density, subtle sensor grain",
    "night": ", realistic high-ISO grain, natural light falloff, "
             "mixed warm and cool color temperatures, no neon "
             "bloom, slight motion in passing lights, unedited "
             "35mm night photo, true-to-life contrast",
    "food": ", authentic window side light, imperfect natural "
            "shadows, lived-in table surface with minor marks, "
            "natural sheen on food and drink, realistic depth "
            "of field, unedited 50mm photo",
    "landscape": ", crisp deep focus like f/8, natural atmospheric "
                 "depth, weathered real textures, true-to-life sky "
                 "with natural dynamic range, unedited 28mm photo, "
                 "clean contrast",
}


def _scene_profile(prompt):
    low = (prompt or "").lower()
    for name, words in _SCENES.items():
        if any(w in low for w in words):
            return name
    return "portrait"


def _enhance_prompt(prompt, style="photo"):
    style = "photo" if style == "auto" else style
    detailed = len(prompt) > 220 and any(
        x in prompt.lower() for x in ("lens", "lighting", "texture",
                                      "line art", "brushwork"))
    if detailed:
        return _clean_prompt(prompt)
    systems = {
        "photo": (
            "Rewrite the user's idea as ONE concrete English "
            "photography prompt for an image model. Translate if "
            "needed. Preserve subject, age, identity, place, "
            "clothing, action and intent exactly; invent no "
            "unwanted person, object, text or logo. First pick "
            "the scene profile silently: portrait/street human, "
            "night/low-light, food/product/indoor, or landscape/"
            "architecture. Portrait: candid documentary framing, "
            "slight off-center rule-of-thirds, natural body angle, "
            "relaxed hands clearly in frame or cleanly cropped "
            "above the wrist, skin micro-texture with visible "
            "pores, slight unevenness, natural sheen, stray hairs, "
            "clothing creases and wear, clear headroom, never a "
            "stiff passport pose. Night: realistic high-ISO "
            "grain, true light falloff, mixed warm tungsten and "
            "cool ambient color, no artificial neon bloom, slight "
            "shutter motion on moving lights. Food/product: "
            "authentic side or window light, imperfect shadows, "
            "lived-in surface marks or crumbs, natural sheen, "
            "no sterile studio perfection. Landscape/architecture: "
            "crisp deep focus like f/8-f/11, natural atmospheric "
            "depth, weathered concrete and signage textures, "
            "true-to-life sky, no fake HDR orange-teal sky. "
            "Always: unedited candid capture on a 28mm, 35mm or "
            "50mm lens as the scene needs, natural white balance, "
            "realistic shadow density with naturally clipped "
            "bright highlights, subject sharing the environment's "
            "light direction, bounce and sharpness gradient so "
            "nothing looks pasted on a blurry background, subtle "
            "vignetting and sensor grain. Crisp daylight or light "
            "overcast by default; golden hour only if the user "
            "asks for sunset or warm evening. Never dusty haze, "
            "cinematic glow or heavy bokeh. Never use "
            "photorealistic, hyperrealistic, 8k, ultra detailed, "
            "masterpiece, cinematic or Unreal Engine. "
            "55-100 words. Prompt only."),
        "anime": (
            "Rewrite the user's idea as ONE English anime "
            "illustration prompt. Translate if needed. Preserve the "
            "subject, age, place, clothing, action and mood; invent "
            "no text or logo. Use clean line art, cel shading, "
            "expressive faces, a painted background and a clear "
            "composition. No photography or camera wording. "
            "35-70 words. Prompt only."),
        "art": (
            "Rewrite the user's idea as ONE English digital "
            "painting prompt. Translate if needed. Preserve the "
            "subject, age, place, clothing, action and mood; invent "
            "no text or logo. Describe visible brushwork, color "
            "harmony, directional light and composition. No "
            "photography or camera wording. 35-70 words. "
            "Prompt only."),
        "logo": (
            "Rewrite the user's idea as ONE English logo prompt. "
            "Translate if needed. Preserve the subject and any "
            "requested name exactly. Flat vector shapes, plain "
            "background, centered, generous negative space. "
            "25-50 words. Prompt only."),
    }
    shaped = _chat_enhance(systems.get(style, systems["photo"]), prompt)
    if shaped:
        return _clean_prompt(shaped)
    if style == "photo":
        return (_clean_prompt(prompt)
                + _SCENE_SUFFIX[_scene_profile(prompt)])
    return _clean_prompt(prompt) + STYLES[style][1]


_translate_prompt = _enhance_prompt


def _note_error(provider, msg):
    _last_errors[provider] = (str(msg)[:220], time.time())


def _cf_account():
    raw = _key("cloudflare_account.txt")
    m = re.search(r"[0-9a-fA-F]{32}", raw or "")
    return m.group(0) if m else raw.strip(" \t\r\n\"'")


def _cf_image(r):
    if r.headers.get("content-type", "").startswith("image") \
            and len(r.content) > 3000:
        return r.content
    try:
        body = r.json()
    except Exception:
        return None
    b64 = ((body.get("result") or {}).get("image")
           or body.get("image") or "")
    if isinstance(b64, str) and b64:
        if "," in b64[:64]:
            b64 = b64.split(",", 1)[1]
        try:
            data = base64.b64decode(b64, validate=False)
        except Exception:
            return None
        if len(data) > 3000:
            return data
    return None


def _cf_error(r):
    try:
        errs = r.json().get("errors") or []
        if errs:
            e = errs[0]
            return (f"HTTP {r.status_code} code {e.get('code')}: "
                    f"{e.get('message', '')}")[:220]
    except Exception:
        pass
    return f"HTTP {r.status_code}"


def _cloudflare(prompt, w, h, seed=None):
    account = _cf_account()
    token = _key("cloudflare_key.txt", "cloudflare_token.txt") \
        .strip(" \t\r\n\"'")
    if not account or not token:
        return None
    base = (f"https://api.cloudflare.com/client/v4/accounts/{account}"
            "/ai/run/@cf/black-forest-labs/")
    headers = {"Authorization": f"Bearer {token}"}
    # FLUX.2 klein: multipart form only, supports width/height.
    # FLUX.1 schnell: JSON prompt+steps only — width/height makes
    # Cloudflare reject it (error 5006), which forced the old fallback.
    def form(**fields):
        return {"files": {k: (None, str(v))
                          for k, v in fields.items()}}
    attempts = [
        ("flux-2-dev", "Cloudflare FLUX.2 Dev",
         form(prompt=prompt, steps=25, guidance=3.5, width=w, height=h,
              **({"seed": seed} if seed else {}))),
        ("flux-2-klein-4b", "Cloudflare FLUX.2",
         form(prompt=prompt, width=w, height=h)),
        ("flux-1-schnell", "Cloudflare FLUX",
         {"json": {"prompt": prompt, "steps": 6,
                   **({"seed": seed} if seed else {})}}),
    ]
    errors = []
    for model, label, kwargs in attempts:
        try:
            r = requests.post(base + model, headers=headers,
                              timeout=(10, 120), **kwargs)
        except Exception as e:
            errors.append(f"{model}: {type(e).__name__}")
            continue
        if r.ok:
            data = _cf_image(r)
            if data:
                _last_success["provider"] = label
                _last_success["at"] = time.time()
                _last_errors.pop("Cloudflare", None)
                return data, label
            errors.append(f"{model}: no image in response")
        else:
            errors.append(f"{model}: {_cf_error(r)}")
    msg = "; ".join(errors)
    _note_error("Cloudflare", msg)
    raise ImagineError(f"Cloudflare {msg}")


def _gemini_error(r):
    try:
        err = r.json().get("error") or {}
        msg = err.get("message") or err.get("status") or ""
        return f"HTTP {r.status_code} {msg}".strip()[:220]
    except Exception:
        return f"HTTP {r.status_code}"


def _gemini(prompt, size="square"):
    key = _key("gemini_key.txt", "google_key.txt")
    if not key:
        return None
    errors = []
    for model in _GEMINI_MODELS:
        if time.time() < _gemini_dead.get(model, 0):
            errors.append(f"{model}: cooling down")
            continue
        body = {"contents": [{"parts": [{"text": prompt}]}],
                "generationConfig": {
                    "responseModalities": ["TEXT", "IMAGE"],
                    "imageConfig": {
                        "aspectRatio": _ASPECT.get(size, "1:1")}}}
        try:
            r = requests.post(
                "https://generativelanguage.googleapis.com/v1beta/"
                f"models/{model}:generateContent",
                headers={"x-goog-api-key": key}, json=body,
                timeout=(10, 90))
            if r.status_code == 400:
                # Older model may reject imageConfig — retry bare once.
                body["generationConfig"] = {
                    "responseModalities": ["IMAGE"]}
                r = requests.post(
                    "https://generativelanguage.googleapis.com/v1beta/"
                    f"models/{model}:generateContent",
                    headers={"x-goog-api-key": key}, json=body,
                    timeout=(10, 90))
        except Exception as e:
            errors.append(f"{model}: {type(e).__name__}")
            continue
        if r.ok:
            try:
                cands = r.json().get("candidates", [])
            except Exception:
                cands = []
            for cand in cands:
                for part in cand.get("content", {}).get("parts", []):
                    inline = part.get("inlineData") or \
                        part.get("inline_data") or {}
                    data = inline.get("data")
                    if data:
                        try:
                            raw = base64.b64decode(data)
                        except Exception:
                            continue
                        if len(raw) > 3000:
                            _last_success["provider"] = "Gemini Image"
                            _last_success["at"] = time.time()
                            _last_errors.pop("Gemini", None)
                            return raw, "Gemini Image"
            errors.append(f"{model}: no image in response")
            continue
        errors.append(f"{model}: {_gemini_error(r)}")
        if r.status_code in (403, 429):
            _gemini_dead[model] = time.time() + 3600
        elif r.status_code == 404:
            _gemini_dead[model] = time.time() + 86400
    msg = "; ".join(errors)
    _note_error("Gemini", msg)
    raise ImagineError(f"Gemini {msg}")


def _huggingface(prompt, w, h, seed=None):
    token = _key("huggingface_key.txt", "hf_key.txt", "hf_token.txt")
    if not token:
        return None
    space = _key("hf_space.txt") or "black-forest-labs/FLUX.1-dev"
    host = "https://" + space.replace("/", "-").replace(".", "-") \
        .replace("_", "-").lower() + ".hf.space"
    headers = {"Authorization": f"Bearer {token}"}
    try:
        # Space schema (black-forest-labs/FLUX.1-dev app.py):
        # infer(prompt, seed, randomize_seed, width, height,
        # guidance_scale=3.5, num_inference_steps=28). It is a
        # generator: it yields a live-preview frame at EVERY
        # denoising step (first frame = pure noise) and Gradio
        # streams those as `event: generating`; only the final
        # `event: complete` frame is the finished image. Taking
        # the first data line therefore sent Mars a noise image.
        # randomize_seed=False so our fresh seed (Again/debug)
        # is the seed actually used.
        r = requests.post(
            host + "/gradio_api/call/infer", headers=headers,
            json={"data": [prompt, (seed or 0) % 2147483647, False,
                           w, h, 3.5, 28]},
            timeout=(10, 30))
        if not r.ok:
            raise ImagineError(f"HF HTTP {r.status_code}")
        event = r.json().get("event_id")
        if not event:
            raise ImagineError("HF no event_id")
        url = ""
        saw_event = generating = False
        with requests.get(host + f"/gradio_api/call/infer/{event}",
                          headers=headers, stream=True,
                          timeout=(10, 240)) as stream:
            kind = ""
            for line in stream.iter_lines(decode_unicode=True):
                if not line:
                    continue
                if line.startswith("event:"):
                    kind = line[6:].strip()
                    saw_event = True
                    generating = generating or kind == "generating"
                    continue
                if not line.startswith("data:"):
                    continue
                try:
                    data = json.loads(line[5:].strip())
                except Exception:
                    continue
                if kind == "error" or (isinstance(data, dict)
                                       and data.get("error")):
                    err = data.get("error") if isinstance(
                        data, dict) else data
                    raise ImagineError(f"HF {err}"[:220])
                if not isinstance(data, list) or not data:
                    continue
                img = data[0]
                found = img.get("url") if isinstance(img, dict) else ""
                path = img.get("path") if isinstance(img, dict) else ""
                if not found and path:
                    found = host + "/gradio_api/file=" + path
                if not found:
                    continue
                if kind == "complete" or not saw_event:
                    # Final frame (or an old non-streaming Space
                    # that sends data with no event lines).
                    url = found
                    break
                # generating/heartbeat preview: keep consuming,
                # never return an intermediate noise frame.
        if not url:
            raise ImagineError(
                "HF stream ended before the final image"
                if generating else "HF no image in response")
        got = requests.get(url, headers=headers, timeout=(10, 60))
        if got.ok and len(got.content) > 3000:
            _last_success["provider"] = "HF FLUX.1 Dev"
            _last_success["at"] = time.time()
            _last_errors.pop("HuggingFace", None)
            return got.content, "HF FLUX.1 Dev"
        raise ImagineError("HF final image download failed")
    except ImagineError as e:
        _note_error("HuggingFace", str(e))
        raise
    except Exception as e:
        msg = f"HF {type(e).__name__}"
        _note_error("HuggingFace", msg)
        raise ImagineError(msg)


def _generate_sync(prompt, style, size, seed=None):
    _label, w, h = SIZES[size]
    errors = []
    # Cloudflare FLUX.2 Dev is the primary backend (its own chain
    # falls to Klein/schnell); Gemini and HF are reliability
    # fallbacks only. `prompt` arrives already style-shaped.
    for fn in (lambda: _cloudflare(prompt, w, h, seed),
               lambda: _gemini(prompt, size),
               lambda: _huggingface(prompt, w, h, seed)):
        try:
            got = fn()
            if got:
                return got
        except Exception as e:
            errors.append(str(e))
    raise ImagineError("; ".join(errors) or "no image provider key set")


async def _generate(prompt, style, size, seed=None):
    async with _SEM:
        return await asyncio.wait_for(
            asyncio.to_thread(_generate_sync, prompt, style, size,
                              seed),
            timeout=300)


def _quota(uid):
    owner, premium = _is_premium(uid)
    if owner:
        return None
    usage = _STATE.get("usage") or {}
    rec = usage.get(str(uid)) or {}
    today = datetime.now(DHAKA).strftime("%Y-%m-%d")
    count = rec.get("count", 0) if rec.get("date") == today else 0
    cap = 100 if premium else 20
    if count >= cap:
        return (f"🎨 Today's image limit শেষ ({cap}/day) — "
                "কাল আবার হবে" +
                ("" if premium else " · 💎 Premium-এ 100/day") + " 🙂")
    cooldown = 20 if premium else 60
    left = cooldown - (time.time() - float(rec.get("last") or 0))
    if left > 0:
        return f"🎨 একটু wait করো — {int(left) + 1}s পরে আবার 🙂"
    return None


def _record(uid):
    usage = dict(_STATE.get("usage") or {})
    today = datetime.now(DHAKA).strftime("%Y-%m-%d")
    rec = usage.get(str(uid)) or {}
    count = rec.get("count", 0) if rec.get("date") == today else 0
    usage[str(uid)] = {"date": today, "count": count + 1,
                       "last": time.time()}
    if len(usage) > 3000:
        usage = dict(sorted(usage.items(),
                            key=lambda kv: kv[1].get("last", 0))[-2000:])
    _STATE["usage"] = usage


def _store_job(prompt, style, size, uid, enhanced=None, seed=None,
               raw=False, debug=False):
    jobs = dict(_STATE.get("jobs") or {})
    jid = secrets.token_hex(4)
    jobs[jid] = {"prompt": prompt, "enhanced": enhanced or {},
                 "style": style, "size": size, "seed": seed,
                 "raw": bool(raw), "debug": bool(debug),
                 "uid": uid, "at": time.time()}
    if len(jobs) > 300:
        jobs = dict(sorted(jobs.items(),
                           key=lambda kv: kv[1].get("at", 0))[-200:])
    _STATE["jobs"] = jobs
    return jid


def _keyboard(jid, style, size):
    def btn(text, data):
        return InlineKeyboardButton(text, callback_data=data)
    row1 = [btn("🔁 Again", f"ig:again:{jid}")]
    for s in ("photo", "anime", "art"):
        if s != style:
            row1.append(btn(STYLES[s][0], f"ig:style:{s}:{jid}"))
    row2 = [btn(SIZES[s][0], f"ig:size:{s}:{jid}")
            for s in SIZES if s != size]
    return InlineKeyboardMarkup([row1, row2])


async def _run(message, uid, prompt, style, size, enhanced=None,
               raw=False, debug=False):
    style = "photo" if style == "auto" else style
    blocked = _quota(uid)
    if blocked:
        await message.reply_text(blocked)
        return
    enhanced = dict(enhanced or {})
    p = Progress(message, "🎨 Generating image")
    await p.start()
    seed = secrets.randbelow(999_999_999) + 1
    try:
        if raw:
            # Exact user text to the model — no enhancer, no
            # style suffix, no translation. Cached per style so
            # Again/Wide/Tall reuse it; a style switch in raw
            # mode still sends the exact words.
            enhanced[style] = prompt
        elif style not in enhanced:
            enhanced[style] = await asyncio.to_thread(
                _enhance_prompt, prompt, style)
        data, provider = await _generate(
            enhanced[style], style, size, seed)
    except ImagineError as e:
        low = str(e).lower()
        if any(x in low for x in ("429", "quota", "rate", "402")):
            msg = ("🎨 Provider limit শেষ এখন — একটু পরে "
                   "আবার try করো 🙂")
        elif "timeout" in low or "timed out" in low:
            msg = "🎨 Provider slow এখন — আবার try করো 🙂"
        else:
            msg = ("🎨 Image বানানো গেল না এখন — একটু পরে "
                   "আবার try করো 🙂")
        await p.fail(msg)
        return
    except Exception:
        await p.fail("🎨 Image বানানো গেল না — আবার try করো 🙂")
        return
    await p.finish()
    _record(uid)
    jid = _store_job(prompt, style, size, uid, enhanced, seed, raw, debug)
    short = provider.replace("Cloudflare ", "")
    caption = (f"🎨 <b>{html.escape(_privacy.sanitize_output(prompt[:300], viewer_id=uid))}</b>\n"
               f"{STYLES[style][0]} · {SIZES[size][0]} · {short}"
               + (" · Raw" if raw else ""))
    try:
        await message.reply_photo(
            photo=io.BytesIO(data), caption=caption,
            parse_mode="HTML", reply_markup=_keyboard(jid, style, size))
    except BadRequest:
        await message.reply_document(
            document=io.BytesIO(data), filename="marsai-image.jpg",
            caption=caption, parse_mode="HTML",
            reply_markup=_keyboard(jid, style, size))
    if debug and _is_premium(uid)[0]:
        await message.reply_text(
            "🔍 <b>Imagine debug</b>\n"
            f"Scene: {_scene_profile(prompt)} · Style: {style} · "
            f"Size: {size} {SIZES[size][1]}×{SIZES[size][2]} · "
            f"Seed: {seed}\nProvider: {html.escape(provider)}\n\n"
            f"<pre>{html.escape(_privacy.sanitize_output(enhanced[style][:3500], viewer_id=uid))}</pre>",
            parse_mode="HTML")


async def imagine_cmd(update: Update,
                      context: ContextTypes.DEFAULT_TYPE):
    if update.message is None or update.effective_user is None:
        return
    text = " ".join(context.args or [])
    if not text and update.message.reply_to_message:
        text = (update.message.reply_to_message.text or
                update.message.reply_to_message.caption or "")
    uid = update.effective_user.id
    if text.strip().lower() == "status":
        owner, _premium = _is_premium(uid)
        chat = update.effective_chat
        if not owner or chat is None or chat.type != "private":
            if chat is not None and chat.type == "private":
                await update.message.reply_text(
                    "👑 This command is only for the bot owner 🙂")
            return
        lines = [
            "🎨 <b>Imagine providers</b>", "",
            "1️⃣ Cloudflare FLUX.2 Dev (primary): " +
            ("✅ key set" if _key("cloudflare_account.txt")
             and _key("cloudflare_key.txt", "cloudflare_token.txt")
             else "— no key (api/cloudflare_account.txt + "
                  "api/cloudflare_key.txt)"),
            "2️⃣ Gemini Image (fallback): " +
            ("✅ key set" if _key("gemini_key.txt") else "— no key"),
            "3️⃣ Hugging Face FLUX.1 Dev (optional): " +
            ("✅ key set" if _key("huggingface_key.txt", "hf_key.txt")
             else "— no key (api/huggingface_key.txt)"),
        ]
        if _last_success.get("provider"):
            when = datetime.fromtimestamp(
                _last_success["at"], DHAKA).strftime("%H:%M")
            lines += ["", f"Last success: {_last_success['provider']}"
                      f" · {when}"]
        for name in ("Cloudflare", "Gemini", "HuggingFace"):
            if name in _last_errors:
                msg, at = _last_errors[name]
                when = datetime.fromtimestamp(at, DHAKA) \
                    .strftime("%H:%M")
                lines.append(
                    f"⚠️ {name} last error ({when}): "
                    f"<code>{html.escape(_privacy.sanitize_output(msg, viewer_id=uid))}</code>")
        await update.message.reply_text(
            "\n".join(lines), parse_mode="HTML")
        return
    prompt, style, size, raw, debug = _parse(text)
    if not prompt:
        await update.message.reply_text(_USAGE, parse_mode="HTML")
        return
    if len(prompt) > 600:
        await update.message.reply_text(
            "🎨 Prompt টা একটু ছোট করো (600 অক্ষরের মধ্যে) 🙂")
        return
    if _privacy.confidential_request(prompt):
        await update.message.reply_text(_privacy.refusal_text(prompt))
        return
    if _BLOCKED.search(prompt):
        await update.message.reply_text(
            "🎨 এই ধরনের image বানাতে পারি না — অন্য কিছু try করো 🙂")
        return
    await _run(update.message, uid, prompt, style, size, raw=raw,
               debug=debug and _is_premium(uid)[0])


async def imagine_callback(update: Update,
                           context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    parts = (q.data or "").split(":")
    jobs = _STATE.get("jobs") or {}
    jid = parts[-1] if parts else ""
    job = jobs.get(jid)
    if not job:
        await q.answer("এই image-এর prompt আর নেই — "
                       "/imagine দিয়ে নতুন বানাও 🙂", show_alert=True)
        return
    uid = q.from_user.id if q.from_user else 0
    owner, _premium = _is_premium(uid)
    if uid != job.get("uid") and not owner:
        await q.answer("শুধু যে বানিয়েছে সে-ই আবার বানাতে পারবে 🙂",
                       show_alert=True)
        return
    await q.answer()
    style, size = job["style"], job["size"]
    if len(parts) == 4 and parts[1] == "style" and parts[2] in STYLES:
        style = parts[2]
    if len(parts) == 4 and parts[1] == "size" and parts[2] in SIZES:
        size = parts[2]
    await _run(q.message, uid, job["prompt"], style, size,
               job.get("enhanced") or {}, raw=bool(job.get("raw")),
               debug=bool(job.get("debug")) and owner)


def register(app):
    if app.bot_data.get("_imagine_registered"):
        return
    app.bot_data["_imagine_registered"] = True
    app.add_handler(CommandHandler(["imagine", "draw"], imagine_cmd))
    app.add_handler(CallbackQueryHandler(
        imagine_callback, pattern=r"^ig:"))
