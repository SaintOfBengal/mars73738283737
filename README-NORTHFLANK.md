# Mars Ai Assistant — Northflank deploy

WebApp stays on GitHub Pages. Only the polling bot moves here. No public port.

## 1. Private repo (do this first)
- GitHub -> New repository -> name `marsai-bot` -> **Private** -> create.
- Upload the CONTENTS of this folder (main.py, extensions/, data/, Dockerfile, entrypoint.sh, requirements.txt...) to that private repo. Never upload `api/`, token, *.session, .env, state json/db.
- In Northflank, connect GitHub and grant access to ONLY this private repo if asked.

## 2. Northflank service
- Project -> Create service -> **Combined service** -> connect private repo `marsai-bot`, branch `main`.
- Build: **Dockerfile** (path `Dockerfile`, context `.`).
- Resources: start smallest that fits Sandbox (0.5 vCPU / 1 GB if available; 1 vCPU / 2 GB if downloads OOM). Instances: **1 only** (polling conflict if 2).
- Ports: **none / no public port** (polling bot). Health check: none / process only — do not add HTTP health check.
- Restart policy: always / on failure.

## 3. Secrets
- Service -> Environment / Secret group: add every name from `env.example` that Mars has a value for. Required: `TELEGRAM_BOT_TOKEN`, `WEBAPP_URL`.
- Note duplicates are intentional: `GEMINI_API_KEY`+`GEMINI_KEY`, `GROQ_API_KEY`+`GROQ_KEY` (different modules read different names) — paste same value in both.
- Values come from Mars's phone `Pyroid/api/*.txt` files. Never paste them in chat/git.

## 4. Persistent volume (critical)
- Add a Volume to the service, mount path **`/data`** (1-2 GB enough to start; law_cache + downloads cache grow).
- Without it, users/premium/memory/training/reminders reset on every restart/deploy. Entrypoint logs a WARNING if /data is not writable.
- Sandbox note: if volume creation asks for payment method / is not included, stop and report — do not deploy stateless as final.

## 5. State migration from Termux (before cutover)
Copy from phone Pyroid into the volume (Northflank volume file manager / exec shell if available, or temporary upload):
- `others/user.txt`, `others/groups.txt`, `others/approved_users.txt` -> `/data/others/`
- root state `*.json` (reminders, mail_state, management_state, catchup, ai_history...) -> `/data/`
- `data/training.db`, `data/user_memory.db`, `data/learned_answers.jsonl` -> `/data/`
- `telethon.session` -> `/data/` (optional, MTProto)
- `law_cache/` -> `/data/law_cache/` (optional cache)
Keep a full phone backup zip before cutover. mail_state.json contains mail credentials — private volume only.

## 6. Cutover checklist
1. Deploy on Northflank, watch logs: `[marsai] persistent state: /data`, extensions registered, no token error.
2. BEFORE it polls successfully, stop Termux bot: `pkill -f 'python main.py'` — one instance only, otherwise Telegram 409 Conflict.
   Practical order: pause/stop Northflank service -> stop Termux -> start Northflank -> test immediately.
3. Test: /start (owner badge), /menu, /ai question, /imagine small prompt, /memory, /users, /law pc 302, Mini App button opens, a download.
4. Restart Northflank service once -> /users + /memory still there = persistence proven.
5. Keep Termux copy untouched 2-3 days as rollback: stop Northflank, start Termux.
6. After stable: rotate any key that was ever in the public SaintOfBengal/MarsAi repo, and make that repo private / remove api files.

## Updating later
Push changed bot files to private repo `main` -> Northflank rebuilds. State in /data survives. Never edit state files in git.
