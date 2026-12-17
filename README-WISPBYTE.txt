Mars Ai Assistant - Wispbyte upload guide
=========================================

This zip has NO secrets, NO user lists, NO session. api/*.txt files are
EMPTY placeholders. You fill them yourself on Wispbyte. Never send the
filled values to anyone.

1) UPLOAD + EXTRACT
   Wispbyte server -> Files -> Upload -> marsai-wispbyte.zip
   Then extract/unarchive it in the root folder, so you see main.py,
   requirements.txt, extensions/, data/, api/ directly in Files.
   (Not inside an extra sub-folder.) Delete the .zip after extracting
   to save disk.

2) FILL KEYS (pick ONE way)
   Way A - api files (easiest, same as Termux):
     Open api/token.txt, paste ONLY the bot token, save.
     Same for the keys you have: gemini_key.txt, groq_key.txt,
     tavily_key.txt, cloudflare_account.txt, cloudflare_key.txt,
     huggingface_key.txt, ocrspace_key.txt, iloveimg_key.txt,
     iloveimg_public.txt, telegram_api.txt (line1 api_id, line2 api_hash).
     Copy each value from the same file in Pyroid/api/ on your phone.
     Empty optional files are fine - that feature just stays off.
     api/webapp_url.txt is already filled (Mini App stays on GitHub).
   Way B - environment variables:
     Startup -> Environment variables, add names from env.example
     (TELEGRAM_BOT_TOKEN is the required one).

3) STARTUP
   Startup file: main.py
   Startup command (if asked): python3 -u main.py
   requirements.txt is in the root - Wispbyte installs it on start
   (first start takes a while). It includes imageio-ffmpeg, which
   provides the ffmpeg binary - no apt/pkg install needed. The bot
   finds it automatically (system ffmpeg first, pip ffmpeg fallback).

4) CHECK BEFORE / AFTER FIRST START (optional but recommended)
   If the panel console lets you run a command:
     python3 check_setup.py
   It prints OK/FAIL for packages, token present (never the value),
   api files filled/empty, and ffmpeg version.

5) CUTOVER - ONE INSTANCE ONLY
   Stop the Termux bot first:  pkill -f 'python main.py'
   Then Start on Wispbyte. Two polling instances with the same token
   fight each other (409 Conflict) and replies break.
   Test in Telegram: /start, /ping, /ai, /imagine, /menu.
   Rollback: Stop Wispbyte, run python main.py in Termux again.

NOTES / HONEST LIMITS
- Fresh state: users/groups/premium lists and AI memory start empty
  here (they were not put in this zip). Old Termux state can be
  migrated later by copying others/*.txt + state files manually.
- Free tier: log in to the Wispbyte panel at least once every
  14 days or the server stops (files move to storage after 30 days).
- 512MB RAM / small disk: big video downloads may fail or be slow.
  Keep an eye on disk usage; downloaded temp files are cleaned by
  the bot, but law_cache and state grow slowly.
- Your token/keys will live on Wispbyte's server. If anything ever
  looks wrong, revoke the token in BotFather and make a new one.
