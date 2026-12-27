# Сквозные проверки интерфейса (Playwright)

Запуск при работающем сервере на чистой базе (удалите `backend/proto.db`, запустите `bash run.sh`):

    npm i -D playwright && npx playwright install chromium
    node e2e/ui_scenario_1.js   # справочники → проводка → контроль → реверсал → админка
    node e2e/ui_scenario_2.js   # правка всех справочников, ошибка CBS, лимит, force, очередь, автоотклонение

Каждая проверка печатается как OK/FAIL; в конце — список FAILS.
