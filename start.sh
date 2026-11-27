#!/bin/zsh
# Квиз: сервер плеера (с автоподъёмом) + сессия-судья с Telegram channel.
#   ./start.sh       запустить или продолжить (сам видит state/judge.started)
#   ./start.sh new   новая сессия судьи с нуля
cd "${0:A:h}"
if ! lsof -nP -iTCP:8777 -sTCP:LISTEN >/dev/null; then
  nohup quiz/run_server.sh >/dev/null 2>&1 &
  sleep 1
fi
pgrep -qf "caffeinate -dims" || (nohup caffeinate -dims >/dev/null 2>&1 &)   # Mac не уснёт во время квиза
open http://127.0.0.1:8777
PROMPT="Квиз идёт. Перечитай CLAUDE.md и восстанови контекст по разделу «Рестарт»: GET /api/state, хвост chat.jsonl, Monitor на state/log.jsonl. Потом жди сообщений из чата. В чат текстом не пиши."
# Сам решает: если судья здесь уже запускался, продолжает ту же сессию (со всей памятью чата).
# Начать с чистого листа: ./start.sh new
if [[ -f state/judge.started && "$1" != "new" ]]; then
  exec claude "$PROMPT" --continue --channels plugin:telegram@claude-plugins-official
fi
date > state/judge.started
exec claude "$PROMPT" --model sonnet --channels plugin:telegram@claude-plugins-official
