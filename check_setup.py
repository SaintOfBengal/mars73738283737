"""Preflight check for Wispbyte. Prints status only, never secret values."""
import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ok = True


def line(label, good, detail=""):
    global ok
    print(f"{'OK ' if good else 'FAIL'} {label}" + (f" - {detail}" if detail else ""))
    if not good:
        ok = False


print(f"Python {sys.version.split()[0]}")
line("main.py", (ROOT / "main.py").is_file())
line("requirements.txt", (ROOT / "requirements.txt").is_file())
line("extensions", len(list((ROOT / "extensions").glob("*.py"))) >= 40,
     f"{len(list((ROOT / 'extensions').glob('*.py')))} modules")
bank = ROOT / "data" / "instant_answers.jsonl"
line("instant answers", bank.is_file() and bank.stat().st_size > 1_000_000,
     f"{bank.stat().st_size // 1024} KB" if bank.exists() else "missing")

for mod, pkg in [("telegram", "python-telegram-bot"), ("yt_dlp", "yt-dlp"),
                 ("PIL", "Pillow"), ("qrcode", "qrcode[pil]"),
                 ("requests", "requests"), ("pypdf", "pypdf")]:
    line(f"package {pkg}", importlib.util.find_spec(mod) is not None)
# Slim Wispbyte build: telethon + imageio-ffmpeg intentionally absent
# (68MB wheel filled the free disk). Optional, never a FAIL.
for mod in ("telethon", "imageio_ffmpeg"):
    print(f"INFO optional {mod}:",
          "present" if importlib.util.find_spec(mod) else "absent (slim build, ok)")

token_env = bool(os.environ.get("TELEGRAM_BOT_TOKEN", "").strip())
token_file = ROOT / "api" / "token.txt"
token_filled = token_file.is_file() and bool(token_file.read_text(errors="ignore").strip())
line("bot token (env or api/token.txt)", token_env or token_filled,
     "set" if token_env or token_filled else "EMPTY - fill it before Start")

api_dir = ROOT / "api"
filled = sorted(p.name for p in api_dir.glob("*.txt")
                if p.name != "webapp_url.txt" and p.read_text(errors="ignore").strip())
empty = sorted(p.name for p in api_dir.glob("*.txt")
               if p.name not in ("webapp_url.txt", "token.txt")
               and not p.read_text(errors="ignore").strip())
print("API files filled:", ", ".join(filled) or "none")
print("API files empty (optional features off):", ", ".join(empty) or "none")

ffmpeg = shutil.which("ffmpeg")
source = "system"
if not ffmpeg:
    try:
        import imageio_ffmpeg
        ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
        source = "imageio-ffmpeg (pip)"
    except Exception:
        ffmpeg = None
version = ""
if ffmpeg:
    try:
        r = subprocess.run([ffmpeg, "-version"], capture_output=True,
                           text=True, timeout=15)
        version = (r.stdout or "").splitlines()[0] if r.stdout else ""
        if r.returncode != 0:
            ffmpeg = None
    except Exception:
        ffmpeg = None
print("INFO ffmpeg:", f"{source}: {version}" if ffmpeg else
      "absent (slim build, ok - single-file downloads, no conversion)")

try:
    probe = ROOT / ".write_test"
    probe.write_text("ok")
    probe.unlink()
    line("writable folder", True)
except Exception as e:
    line("writable folder", False, str(e))

print("\nREADY - set startup file main.py and Start." if ok else
      "\nNOT READY - fix FAIL lines above, then run this again.")
sys.exit(0 if ok else 1)
