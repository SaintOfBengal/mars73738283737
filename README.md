# Mars Ai Assistant 🔥 — bot

Private repo. Wispbyte auto-pull/clone ready:
- Startup file: `main.py`
- `requirements.txt` is the SLIM Wispbyte build (no imageio-ffmpeg/telethon — free disk).
- Full Docker build: `requirements-full.txt` (Dockerfile).
- Secrets/state are NOT in git: `api/` (token + keys), `others/*.txt`, state JSON/db are gitignored, so git pull never wipes them. On a fresh clone create `api/token.txt` (+ key files) and `api/webapp_url.txt`.
- Instant Answers ship packed (`data/instant_answers.jsonl.gz.b64`) and load automatically.
- One polling instance only.
