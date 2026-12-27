#!/usr/bin/env bash
# Быстрый прогон входящего API на запущенной программе. Использование: KEY=cards.xxxx [URL=http://localhost:8000] bash scripts/api_smoke.sh
set -u
URL="${URL:-http://localhost:8000}"; : "${KEY:?Укажите ключ: KEY=код.секрет bash scripts/api_smoke.sh}"
RUN=$(date +%s)
req() { # метод путь [idem] [json]
  local m=$1 p=$2 idem=${3:-} body=${4:-}
  local args=(-s -w "\n  → HTTP %{http_code}\n" -X "$m" "$URL$p" -H "Authorization: Bearer $KEY")
  [ -n "$idem" ] && args+=(-H "Idempotency-Key: $idem")
  [ -n "$body" ] && args+=(-H "Content-Type: application/json" -d "$body")
  curl "${args[@]}"
}
OK='{"tran_code":"101","initiator_maker":"ivanov.i","purpose":"smoke","payment_method":"Выдача наличных","legs":[{"side":"DR","client_account":"7001001","amount":"1000.00"},{"side":"CR","gl":"1001","amount":"1000.00"}]}'
echo "== 1. Без ключа (ждём 401)"; curl -s -w "\n  → HTTP %{http_code}\n" -X POST "$URL/api/v1/postings" -H "Idempotency-Key: x" -H "Content-Type: application/json" -d "$OK"
echo "== 2. Список tran-кодов и допполей"; req GET /api/v1/tran-codes | head -c 600; echo
echo "== 3. Успешная проводка"; req POST /api/v1/postings "smoke-$RUN-1" "$OK"
echo "== 4. Повтор того же запроса (ждём тот же id)"; req POST /api/v1/postings "smoke-$RUN-1" "$OK"
echo "== 5. Тот же ключ, другое тело (ждём 409)"; req POST /api/v1/postings "smoke-$RUN-1" "${OK/smoke/другое}"
echo "== 6. Нет Idempotency-Key (ждём 400)"; req POST /api/v1/postings "" "$OK"
echo "== 7. Несбалансированные суммы (ждём 422 NOT_BALANCED)"; req POST /api/v1/postings "smoke-$RUN-2" '{"tran_code":"101","initiator_maker":"ivanov.i","legs":[{"side":"DR","client_account":"7001001","amount":"10"},{"side":"CR","gl":"1001","amount":"11"}]}'
echo "== 8. Счёт не по правилу tran-кода (ждём 422 ACCOUNT_NOT_ALLOWED)"; req POST /api/v1/postings "smoke-$RUN-3" '{"tran_code":"101","initiator_maker":"ivanov.i","legs":[{"side":"DR","client_account":"7001001","amount":"10"},{"side":"CR","gl":"5001","amount":"10"}]}'
echo "== 9. Пустая сумма (ждём 422 BAD_AMOUNT)"; req POST /api/v1/postings "smoke-$RUN-4" '{"tran_code":"101","initiator_maker":"ivanov.i","legs":[{"side":"DR","client_account":"7001001","amount":""},{"side":"CR","gl":"1001","amount":""}]}'
echo "== 10. Неизвестное доп. поле (ждём 422 UNKNOWN_EXTRA_FIELD)"; req POST /api/v1/postings "smoke-$RUN-5" '{"tran_code":"101","initiator_maker":"ivanov.i","payment_method":"Выдача наличных","extra":{"no_such":"1"},"legs":[{"side":"DR","client_account":"7001001","amount":"10"},{"side":"CR","gl":"1001","amount":"10"}]}'
echo "== 11. Цепочка 601 из двух проводок (ждём 200, operation_id и postings из двух проводок)"
req POST /api/v1/postings "smoke-$RUN-6" '{"tran_code":"601","initiator_maker":"ivanov.i","postings":[{"payment_method":"Выдача наличных","legs":[{"side":"DR","client_account":"7001001","amount":"2000"},{"side":"CR","gl":"1001","amount":"2000"}]},{"tran_code":"201","payment_method":"Списание комиссии","legs":[{"side":"DR","client_account":"7001001","amount":"20"},{"side":"CR","gl":"4001","amount":"20"}]}]}'
echo "== 12. Цепочка без второй проводки (ждём 422 STEPS_MISMATCH)"
req POST /api/v1/postings "smoke-$RUN-7" '{"tran_code":"601","initiator_maker":"ivanov.i","postings":[{"payment_method":"Выдача наличных","legs":[{"side":"DR","client_account":"7001001","amount":"2000"},{"side":"CR","gl":"1001","amount":"2000"}]}]}'
