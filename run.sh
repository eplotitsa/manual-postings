#!/usr/bin/env bash
# Запуск прототипа: сборка интерфейса (если нужно) и старт сервера на http://localhost:8000
set -e
cd "$(dirname "$0")"
# Если старый сервер прототипа ещё держит порт 8000 — останавливаем его, иначе откроется старая версия
for pid in $(lsof -ti :8000 2>/dev/null || true); do
  if ps -p "$pid" -o command= | grep -q uvicorn; then echo "Останавливаю старый сервер (pid $pid)"; kill "$pid"; sleep 1
  else echo "Порт 8000 занят другой программой (pid $pid). Освободите его и запустите снова."; exit 1; fi
done
if [ ! -d backend/static ] || [ "$1" = "--rebuild" ]; then (cd frontend && npm install && npm run build); fi
cd backend
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements.txt
uvicorn app.main:app --port 8000
