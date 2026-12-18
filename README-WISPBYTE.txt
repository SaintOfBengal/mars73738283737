Mars Ai Assistant - Wispbyte FULL latest zip
=============================================

INSTALL (existing server - keys/users are PRESERVED)
1) Stop the server in the Wispbyte panel.
2) Files -> Upload marsai-wispbyte-FULL-latest.zip -> Extract/Unarchive
   in the ROOT folder (main.py must sit directly in Files, not in a
   sub-folder). Overwrite when asked.
3) Delete the .zip after extracting (saves disk).
4) Start the server. requirements.txt (slim) is in the zip root and
   overwrites the old one - Wispbyte reinstalls from it on start.

This zip deliberately contains NO api/*.txt key files and NO
others/*.txt user lists, so extracting it can never wipe your filled
token/keys or your users/groups/premium lists. It also has no state
files, no session, no secrets.

SLIM BUILD (why)
requirements.txt has NO imageio-ffmpeg (its 68MB wheel filled the
free disk: "No space left on device") and NO telethon. The bot runs
without ffmpeg: downloaders pick single-file formats; audio
conversion/merging and MTProto /info flags are off. Everything else
works, including plain-link auto-download.

FRESH SERVER ONLY
Create api/token.txt with ONLY the bot token, plus any api/*_key.txt
files you use (gemini, groq, tavily, cloudflare, huggingface...).
api/webapp_url.txt = <mini-app-url — owner setup only, never share>
Startup file: main.py

RULES
- ONE polling instance only. Termux bot must stay stopped while
  Wispbyte runs (409 Conflict otherwise).
- Log in to the Wispbyte panel at least once every 14 days or the
  server stops. (Reminder is set.)
- Test after start: /start, plain Facebook share link (auto
  download), plain news link (AI reply), /ai, /imagine, /users.
