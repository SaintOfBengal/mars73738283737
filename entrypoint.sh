#!/bin/sh
set -e
DATA="${MARS_DATA_DIR:-/data}"
if mkdir -p "$DATA/others" "$DATA/law_cache" 2>/dev/null && [ -w "$DATA" ]; then
  # Root state JSONs -> volume (save_json_state follows symlinks)
  for f in ai_history.json ai_summaries.json bot_heartbeat.json catchup.json collecting_state.json coupon_searches.json download_jobs.json games_watch.json image_pending.json imagine_state.json law_searches.json mail_state.json management_state.json pdf_menu.json pdf_sessions.json progress_registry.json qrcode_sessions.json reminders.json richeditor_sessions.json scanner_sessions.json sports_watch.json sticker_state.json story_awaiting.json story_picks.json story_sessions.json style_sessions.json time_favs.json time_sessions.json weather_alerts.json weather_pending.json webapp_state.json xai_history.json zakat_sessions.json; do
    [ -e "$DATA/$f" ] || echo '{}' > "$DATA/$f"
    ln -sf "$DATA/$f" "/app/$f"
  done
  for f in user.txt groups.txt approved_users.txt audit.log; do
    [ -e "$DATA/others/$f" ] || : > "$DATA/others/$f"
  done
  rm -rf /app/others && ln -s "$DATA/others" /app/others
  rm -rf /app/law_cache && ln -s "$DATA/law_cache" /app/law_cache
  [ -e "$DATA/telethon.session" ] && ln -sf "$DATA/telethon.session" /app/telethon.session || true
  export MARS_TRAINING_DB="${MARS_TRAINING_DB:-$DATA/training.db}"
  export MARS_USER_MEMORY_DB="${MARS_USER_MEMORY_DB:-$DATA/user_memory.db}"
  export MARS_LEARNED_DATA="${MARS_LEARNED_DATA:-$DATA/learned_answers.jsonl}"
  echo "[marsai] persistent state: $DATA"
else
  echo "[marsai] WARNING: $DATA not writable - state will NOT survive restart. Attach a Northflank volume at /data"
fi
if [ ! -s /app/data/instant_answers.jsonl ] && [ -s /app/data/instant_answers.jsonl.gz.b64 ]; then
  python3 -c "import base64,gzip;open('/app/data/instant_answers.jsonl','wb').write(gzip.decompress(base64.b64decode(open('/app/data/instant_answers.jsonl.gz.b64').read())))" && echo "[marsai] instant answers unpacked"
fi
exec "$@"
