#!/bin/zsh
# Keeps the quiz server up: if it crashes, it is back in 1 s. State lives in state/*.json.
cd "${0:A:h}/.."
while true; do
  python3 quiz/server.py >> state/server.log 2>&1
  echo "server exited $(date +%T), restarting" >> state/server.log
  sleep 1
done
