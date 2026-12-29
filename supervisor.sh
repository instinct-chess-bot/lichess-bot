#!/bin/bash
cd /app
while true; do
  echo "=== $(date) starting bot.py ==="
  python3 /app/bot.py
  echo "=== $(date) bot exited, restarting in 5s ==="
  sleep 5
done
