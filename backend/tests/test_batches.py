"""Загрузка батчей из Excel: права, проверка «всё или ничего», дубли файла, контроль одним чекером, цепочки, исполнение и продолжение."""
import io
import pytest
from openpyxl import Workbook

COLS = ["ref", "step", "tran_code", "dr_account", "cr_account", "amount", "ccy", "value_date", "purpose", "payment_method"]
WD = lambda ref, amt=1000, acct="7001001": [ref, None, "101", acct, "1001", amt, "PHP", "2026-12-21", "Снятие", "Выдача наличных"]


def xlsx(rows, cols=COLS, sheets=1):
    wb = Workbook()
    ws = wb.active
    ws.append(cols)
    for r in rows:
        ws.append(r)
    for i in range(sheets - 1):
        wb.create_sheet(f"extra{i}")
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def grant(upload=("olga",), review=("anna", "boris")):
    from app.db import SessionLocal
    from app import models as m
    from sqlalchemy import select
    with SessionLocal() as db:
        for u in db.scalars(select(m.User)):
            sp = [x for x in (u.special_permissions or []) if x not in ("batch_upload", "batch_review")]
            if u.username in upload: sp.append("batch_upload")
            if u.username in review: sp.append("batch_review")
            u.special_permissions = sp
        db.commit()


@pytest.fixture()
def b(api, force_random):
    force_random(0.0)            # без контроля, пока тест не скажет иное
    grant()

    class B:
        def up(self, rows, user="olga", name="Тест", **kw):
            q = "&".join(f"{k}={v}" for k, v in {"filename": "f.xlsx", "name": name, **kw}.items())
            return api.c.request("POST", f"/api/batches?{q}", headers={"X-User": user, "Content-Type": "application/octet-stream"},
                                 content=rows if isinstance(rows, bytes) else xlsx(rows))
        def get(self, bid, user="olga", **kw): return api.get(f"/api/batches/{bid}", user, params=kw).json()
        def act(self, bid, what, user="olga", json=None): return api.post(f"/api/batches/{bid}/{what}", user, json=json)
    return B()


def test_rights_menu_and_template(api, b):
    assert api.get("/api/batches", "igor").status_code == 403               # прав нет: меню и API закрыты
    assert b.up([WD("R1")], user="igor").status_code == 403
    assert api.get("/api/batches", "olga").json()["can_upload"] is True
    assert api.get("/api/batches", "anna").json()["can_review"] is True
    r = api.get("/api/batches/template", "olga", params={"tran_code": "301"})
    assert r.status_code == 200 and r.content[:2] == b"PK"
    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(r.content)).active
    assert [c.value for c in ws[1]][-2:] == ["f:invoice_no", "f:simulate_error"]
    assert api.get("/api/batches/template", "anna").status_code == 403


def test_happy_path_without_control(api, b):
    r = b.up([WD("R1", 1000), WD("R2", 2500.5, "7001002")])
    assert r.status_code == 200, r.text
    d = b.get(r.json()["id"])
    assert d["status"] == "validated" and d["op_count"] == 2 and d["error_rows"] == 0 and d["total_php"] == 3500.5
    assert d["number"].startswith("B-") and api.get("/api/queue?mode=all", "olga").json() == []      # проверка не создала проводок
    assert b.act(d["id"], "submit").status_code == 200
    d = b.get(d["id"])
    assert d["status"] == "completed" and d["counts"] == {"transferred": 2, "error_steps": 0}, d
    assert all(x["posting_status"] == "transferred" and x["posting_id"] for x in d["rows_page"]["rows"])
    p = api.get(f"/api/postings/{d['rows_page']['rows'][0]['posting_id']}", "olga").json()
    assert p["batch_id"] == d["id"] and p["batch_number"] == d["number"] and p["maker"] == "olga" and p["actions"]["submit"] is False
    assert api.post(f"/api/postings/{p['id']}/submit", "olga").json()["code"] == "BATCH_POSTING"
    assert [q for q in api.get("/api/queue?mode=all", "olga").json()] == []                            # проводки батча не в очереди
    found = api.get("/api/reversal/search", "olga", params={"batch": d["number"]}).json()
    assert len(found) == 2 and found[0]["batch_number"] == d["number"]                                  # реверсал по одной операции, поиск по батчу


def test_all_or_nothing_and_error_report(api, b):
    rows = [WD("R1"), WD("R2", "abc"), WD("R3", 100, "9999999"), WD("R4", 10, "7001001")[:4] + ["5001"] + WD("R4")[5:]]
    bid = b.up(rows).json()["id"]
    d = b.get(bid)
    assert d["status"] == "invalid" and d["error_rows"] == 3 and d["actions"]["submit"] is False
    errs = {r["ref"]: r["error_code"] for r in d["rows_page"]["rows"] if r["status"] == "invalid"}
    assert errs == {"R2": "BAD_AMOUNT", "R3": "ACCOUNT_NOT_FOUND", "R4": "ACCOUNT_NOT_ALLOWED"}
    assert b.act(bid, "submit").json()["code"] == "BATCH_INVALID"
    assert b.get(bid, flt="errors")["rows_page"]["total"] == 3
    rep = api.get(f"/api/batches/{bid}/report", "olga")
    from openpyxl import load_workbook
    ws = load_workbook(io.BytesIO(rep.content)).active
    assert [c.value for c in ws[1]][-7:][:3] == ["статус", "код_ошибки", "описание_ошибки"] and ws.max_row == 5
    from app.db import SessionLocal
    from app import models as m
    with SessionLocal() as db:
        assert db.query(m.Posting).filter(m.Posting.batch_id == bid).count() == 0                       # ничего не создано


def test_file_level_errors(api, b):
    assert b.up(b"not an excel").json()["code"] == "BATCH_FORMAT"
    assert b.up(xlsx([WD("R1")], sheets=2)).json()["code"] == "BATCH_FORMAT"
    assert b.up(xlsx([WD("R1")], cols=COLS[:2] + ["tran_code"])).json()["code"] == "BATCH_FORMAT"
    assert b.up(xlsx([WD("R1")], cols=COLS + ["channel"])).json()["code"] == "BATCH_FORMAT"          # колонки канала в файле нет
    assert b.up(xlsx([])).json()["code"] == "BATCH_FORMAT"
    assert api.get("/api/batches", "olga").json()["batches"] == []                                       # файл не принят: батч не создан


def test_formula_and_scattered_refs(api, b):
    d = b.get(b.up([WD("R1", "=1+1"), WD("R2"), WD("R3"), WD("R2")]).json()["id"])
    errs = {r["row_no"]: r["error_code"] for r in d["rows_page"]["rows"] if r["status"] == "invalid"}
    assert errs == {2: "FORMULA_NOT_ALLOWED", 5: "ROW_REF_SCATTERED"}


def test_duplicate_file_is_forbidden(api, b):
    f = xlsx([WD("R1")])
    first = b.up(f).json()
    r = b.up(f)
    assert r.status_code == 409 and r.json()["code"] == "BATCH_DUPLICATE_FILE" and first["number"] in r.json()["message"]
    assert b.up(f, user="olga").status_code == 409
    assert b.act(first["id"], "cancel").json()["status"] == "cancelled"
    assert b.up(f).status_code == 200                                                                    # отменённый батч не блокирует повтор


def test_chain_and_multileg_in_one_sheet(api, b):
    rows = [["C1", 1, "601", "7001001", "1001", 5000, "PHP", "2026-12-21", "Снятие с комиссией", "Выдача наличных"],
            ["C1", 2, "201", "7001001", "4001", 50, "PHP", None, None, "Списание комиссии"],
            ["M1", 1, "501", "5001", "1001", 1000, "PHP", "2026-12-21", "Распределение", None],
            ["M1", 1, "501", "5001", "4001", 2000, "PHP", None, None, None]]
    d = b.get(b.up(rows).json()["id"])
    assert d["status"] == "validated", d["rows_page"]
    assert d["op_count"] == 2 and d["row_count"] == 4 and d["total_php"] == 8050
    b.act(d["id"], "submit")
    d = b.get(d["id"])
    assert d["status"] == "completed" and d["counts"]["transferred"] == 2
    chain = api.get(f"/api/postings/{d['rows_page']['rows'][0]['posting_id']}", "olga").json()
    assert chain["txn_id"] == chain["id"] and chain["steps"][0]["tran_code"] == "201" and chain["steps"][0]["status"] == "transferred"
    multi = api.get(f"/api/postings/{d['rows_page']['rows'][2]['posting_id']}", "olga").json()
    assert sorted((l["side"], l["gl"], l["amount"]) for l in multi["legs"]) == [("CR", "1001", "1000"), ("CR", "4001", "2000"), ("DR", "5001", "3000")]
    # ошибка шага цепочки: неверный код шага
    bad = [["C2", 1, "601", "7001001", "1001", 100, "PHP", None, "x", "Выдача наличных"], ["C2", 2, "301", "7001001", "4001", 5, "PHP", None, None, "Списание комиссии"]]
    d2 = b.get(b.up(bad).json()["id"])
    assert d2["status"] == "invalid" and any(r["error_code"] == "STEP_TRAN_CODE_MISMATCH" for r in d2["rows_page"]["rows"])


def test_control_whole_batch_one_checker(api, b, force_random):
    force_random(0.9)                                                    # rnd выше порога: на контроль
    bid = b.up([WD("R1"), WD("R2", 700)]).json()["id"]
    b.act(bid, "submit")
    d = b.get(bid)
    assert d["status"] == "review" and d["needs_control"] and d["checker"] is None
    assert api.get(f"/api/batches/{bid}", "vera").status_code == 404                                      # не чекер батчей: батча не видно
    assert b.act(bid, "approve", "anna").status_code == 403                                               # сначала открыть
    assert api.get("/api/me", "anna").json()["has_tasks"] is True
    a = b.act(bid, "claim", "anna").json()
    assert a["checker"] == "anna" and a["actions"]["approve"] is True
    assert api.get(f"/api/batches/{bid}", "boris").status_code == 404                                    # у второго чекера батч исчез: закреплён
    assert b.act(bid, "claim", "boris").status_code == 404
    assert b.act(bid, "reject", "anna", {}).json()["code"] == "COMMENT_REQUIRED"
    r = b.act(bid, "reject", "anna", {"comment": "Проверьте суммы", "row_comments": [{"ref": "R2", "comment": "Сумма больше договора"}]}).json()
    assert r["status"] == "rejected" and r["comment"] == "Проверьте суммы"
    rows = b.get(bid)["rows_page"]["rows"]
    assert rows[1]["comments"] == ["anna: Сумма больше договора"] and all(x["posting_status"] == "rejected" for x in rows)
    p = api.get(f"/api/postings/{rows[1]['posting_id']}", "olga").json()
    assert p["comment"] == "Сумма больше договора" and p["status"] == "rejected" and p["actions"]["edit"] is False
    # второй батч: одобрение, исполнение
    bid2 = b.up([WD("R1", 123)]).json()["id"]
    b.act(bid2, "submit"); b.act(bid2, "claim", "boris")
    assert b.act(bid2, "approve", "olga").status_code in (403, 404)
    r = b.act(bid2, "approve", "boris").json()
    assert r["status"] == "completed" and r["approver"] == "boris"


def test_explicit_checker_and_no_checker(api, b, force_random):
    force_random(0.0)
    bid = b.up([WD("R1")], checker="boris").json()["id"]
    d = b.get(bid)
    assert d["status"] == "validated"
    b.act(bid, "submit")
    d = b.get(bid)
    assert d["status"] == "review" and d["checker"] == "boris" and d["explicit_checker"]                 # явный чекер: всегда на контроль
    assert api.get(f"/api/batches/{bid}", "anna").status_code == 404
    assert b.up([WD("R9")], checker="igor").json()["code"] == "CHECKER_UNKNOWN"
    grant(review=())                                                                                      # ни у кого нет права проверки
    r = b.up([WD("R2")])
    assert r.status_code == 200
    d = b.get(r.json()["id"])
    assert d["status"] == "invalid" and d["batch_errors"][0]["code"] == "NO_CHECKER"


def test_batch_limit_and_control_totals(api, b):
    api.put("/api/admin/settings", "admin", json={"batch_limit_php": 3000})
    d = b.get(b.up([WD("R1", 2000), WD("R2", 2000)]).json()["id"])
    assert d["status"] == "invalid" and d["batch_errors"][0]["code"] == "BATCH_LIMIT_EXCEEDED"
    api.put("/api/admin/settings", "admin", json={"batch_limit_php": 0})
    d = b.get(b.up([WD("R1", 10), WD("R2", 20)], expected_count=3).json()["id"])
    assert d["status"] == "invalid" and d["batch_errors"][0]["code"] == "BATCH_TOTALS_MISMATCH"
    d = b.get(b.up([WD("R1", 11), WD("R2", 20)], expected_count=2, expected_total="31").json()["id"])
    assert d["status"] == "validated"
    d = b.get(b.up([WD("R1", 12), WD("R2", 20)], expected_total="99").json()["id"])
    assert d["batch_errors"][0]["code"] == "BATCH_TOTALS_MISMATCH"


def test_routing_expression_sees_batch(api, b, force_random):
    force_random(0.0)
    api.put("/api/admin/settings", "admin", json={"routing_expr": 'channel = "Batch" AND batch_total_php >= 3000'})
    s = b.up([WD("R1", 2000), WD("R2", 500, "7001002")]).json()["id"]; b.act(s, "submit")
    assert b.get(s)["status"] == "completed"
    # каждая проводка ниже любого разумного порога, но батч в сумме выше: контроль включается (защита от дробления)
    big = b.up([WD(f"R{i}", 100 + i) for i in range(1, 30)]).json()["id"]; b.act(big, "submit")
    assert b.get(big)["status"] == "review"
    assert api.put("/api/admin/settings", "admin", json={"routing_expr": "batch_nope > 1"}).status_code == 422
    # обычная проводка с такими полями не ломается
    api.put("/api/admin/settings", "admin", json={"routing_expr": "batch_size > 0"})
    p = api.post("/api/postings", "olga", {"tran_code": "101", "purpose": "x", "payment_method_id": 1, "legs": [
        {"side": "DR", "client_account": "7001001", "amount": "10"}, {"side": "CR", "gl": "1001", "amount": "10"}]}).json()
    assert api.post(f"/api/postings/{p['id']}/submit", "olga").json()["status"] == "transferred"


def test_cbs_failure_stops_batch_and_retry_continues(api, b):
    f = lambda ref, extra: [ref, None, "301", "5001", "1001", 100, "PHP", None, "Расход", None]
    cols = COLS + ["f:invoice_no", "f:simulate_error"]
    rows = [WD("R1") + ["", ""], f("R2", 0) + ["1234", "E_LIMIT"], WD("R3", 5) + ["", ""]]
    bid = b.up(xlsx(rows, cols=cols)).json()["id"]
    assert b.get(bid)["status"] == "validated", b.get(bid)["rows_page"]
    b.act(bid, "submit")
    d = b.get(bid)
    st = [x["posting_status"] for x in d["rows_page"]["rows"]]
    assert d["status"] == "processing_error" and st == ["transferred", "error", "review"] or st == ["transferred", "error", "prepared"], st   # остановился на отказе, третья ждёт
    assert d["actions"]["retry"] is True
    assert b.act(bid, "retry", "boris").status_code in (403, 404)
    d = b.act(bid, "retry", "olga").json()
    assert d["status"] == "processing_error"                                                              # АБС снова отказывает: остановка и повтор возможны
    assert b.get(bid)["rows_page"]["rows"][0]["posting_status"] == "transferred"                           # принятое не отправляется второй раз


def test_required_channel_field_is_filled_with_batch(api, b):
    """Если в наборе доп. полей tran-кода есть поле «Канал» (даже обязательное и списком без варианта Batch), загрузчик ставит Batch сам."""
    from app.db import SessionLocal
    from app import models as m
    from sqlalchemy import select
    with SessionLocal() as db:
        f = db.scalar(select(m.FieldDef).where(m.FieldDef.name == "channel"))
        if f is None:
            f = m.FieldDef(name="channel", label="Канал"); db.add(f); db.flush()
        f.ftype, f.options = "list", ["Web", "Mobile"]
        fs = m.FieldSet(name="С каналом"); db.add(fs); db.flush()
        db.add(m.FieldSetItem(set_id=fs.id, field_id=f.id, mode="required", sort=0))
        db.get(m.TranCode, "101").field_set_id = fs.id
        db.commit()
    bid = b.up([WD("R1"), WD("R2", 50)]).json()["id"]
    d = b.get(bid)
    assert d["status"] == "validated", d["rows_page"]["rows"]
    b.act(bid, "submit")
    d = b.get(bid)
    assert d["status"] == "completed"
    p = api.get(f"/api/postings/{d['rows_page']['rows'][0]['posting_id']}", "olga").json()
    assert p["extra"]["channel"] == "Batch"
    # канал в файле задать нельзя
    d = b.get(b.up(xlsx([WD("R1", 7) + ["Web"]], cols=COLS + ["f:channel"])).json()["id"])
    assert d["status"] == "invalid" and d["rows_page"]["rows"][0]["error_code"] == "CHANNEL_RESERVED"
    # обычная проводка с экрана по-прежнему требует канал из списка
    r = api.post("/api/postings", "olga", {"tran_code": "101", "purpose": "x", "payment_method_id": 1, "extra": {"channel": "Batch"}, "legs": [
        {"side": "DR", "client_account": "7001001", "amount": "10"}, {"side": "CR", "gl": "1001", "amount": "10"}]}).json()
    assert api.post(f"/api/postings/{r['id']}/submit", "olga").json()["code"] == "FIELD_INVALID"


def test_conversation_between_maker_and_checker_and_bell(api, b, force_random):
    """Переписка по батчу: чекер отмечает проводки и пишет, не отклоняя; мейкер отвечает; колокольчик показывает суть и действие."""
    force_random(0.9)
    bid = b.up([WD("R1"), WD("R2", 700), WD("R3", 800)]).json()["id"]
    b.act(bid, "submit")
    t = api.get("/api/tasks", "anna").json()
    assert t[0]["kind"] == "batch_review" and "ждёт проверки" in t[0]["title"] and t[0]["route"] == {"page": "batch", "id": bid}
    assert b.act(bid, "comments", "anna", {"text": "до открытия"}).status_code == 403          # сначала открыть для проверки
    b.act(bid, "claim", "anna")
    r = b.act(bid, "comments", "anna", {"text": "Откуда такие суммы?", "refs": ["R2", "R3"]})
    assert r.status_code == 200 and r.json()["status"] == "review"                              # без отклонения
    assert b.act(bid, "comments", "anna", {"text": "x", "refs": ["R9"]}).json()["code"] == "UNKNOWN_REF"
    assert b.act(bid, "comments", "boris", {"text": "чужой"}).status_code == 404
    t = api.get("/api/tasks", "olga").json()                                                     # мейкер видит новое сообщение
    msg = [x for x in t if x["kind"] == "batch_message"]
    assert msg and "anna написал" in msg[0]["title"] and "[R2, R3] Откуда такие суммы?" == msg[0]["detail"]
    d = b.get(bid, "olga")                                                                       # открыл карточку: прочитано
    assert [c["text"] for c in d["comments"]] == ["Откуда такие суммы?"] and d["comments"][0]["refs"] == ["R2", "R3"]
    assert not [x for x in api.get("/api/tasks", "olga").json() if x["kind"] == "batch_message"]
    assert d["rows_page"]["rows"][1]["comments"] == ["anna: Откуда такие суммы?"] and d["rows_page"]["rows"][0]["comments"] == []
    b.act(bid, "comments", "olga", {"text": "По договору №5, суммы верные", "refs": ["R2"]})
    assert [x for x in api.get("/api/tasks", "anna").json() if x["kind"] == "batch_message"]
    r = b.act(bid, "reject", "anna", {}).json()                                                   # комментарий уже есть в переписке
    assert r["status"] == "rejected"
    rows = b.get(bid)["rows_page"]["rows"]
    pr = api.get(f"/api/postings/{rows[1]['posting_id']}", "olga").json()
    assert pr["comment"] == "Откуда такие суммы?"
    p1 = api.get(f"/api/postings/{rows[0]['posting_id']}", "olga").json()
    assert p1["comment"] == "Батч отклонён: см. переписку по батчу"
    # отклонение без единого комментария нельзя
    bid2 = b.up([WD("R1", 5)]).json()["id"]; b.act(bid2, "submit"); b.act(bid2, "claim", "boris")
    assert b.act(bid2, "reject", "boris", {}).json()["code"] == "COMMENT_REQUIRED"
    r = b.act(bid2, "reject", "boris", {"comment": "Не та дата", "refs": ["R1"]}).json()
    assert r["status"] == "rejected" and r["comments"][-1]["kind"] == "reject"
    t = [x for x in api.get("/api/tasks", "olga").json() if x["route"] == {"page": "batch", "id": bid2}]
    assert t and "boris отклонил батч" in t[0]["title"] and t[0]["detail"] == "[R1] Не та дата"
    assert api.get("/api/me", "olga").json()["tasks_count"] >= 1


def test_corrected_file_replaces_rejected_batch(api, b, force_random):
    """Мейкер исправляет файл после замечаний чекера: новая версия батча, тот же чекер, переписка и изменения видны."""
    force_random(0.9)
    rows = [WD("R1"), WD("R2", 700)]
    bid = b.up(rows, name="Зарплата").json()["id"]
    b.act(bid, "submit"); b.act(bid, "claim", "anna")
    b.act(bid, "reject", "anna", {"comment": "Сумма R2 неверна", "refs": ["R2"]})
    d = b.get(bid)
    assert d["actions"]["reupload"] and d["next_batch"] is None
    t = [x for x in api.get("/api/tasks", "olga").json() if x["route"] == {"page": "batch", "id": bid}]
    assert len(t) == 1                                              # одна задача на батч: сообщение, пока не прочитано
    t = [x for x in api.get("/api/tasks", "olga").json() if x["kind"] == "batch_fix"]
    assert t and "Загрузить исправленный файл" in t[0]["action"]
    # тот же файл не принимается
    r = b.up(rows, parent=bid)
    assert r.status_code == 409 and r.json()["code"] == "BATCH_FILE_UNCHANGED"
    # исправить чужой батч нельзя
    assert b.up([WD("R1", 1)], user="igor", parent=bid).status_code in (403, 404)
    r = b.up([WD("R1"), WD("R2", 750), WD("R3", 10)], name="", parent=bid)
    assert r.status_code == 200, r.text
    n = r.json()
    assert n["parent_batch_id"] == bid and n["name"] == "Зарплата" and n["checker"] == "anna" and n["explicit_checker"]
    nd = b.get(n["id"])
    assert nd["changes"] == {"changed": ["R2"], "added": ["R3"], "removed": []}
    assert nd["comments"][0]["earlier"] and nd["comments"][0]["text"] == "Сумма R2 неверна"
    assert nd["rows_page"]["rows"][1]["comments"] == ["anna: Сумма R2 неверна"]
    od = b.get(bid)
    assert not od["actions"]["reupload"] and od["next_batch"]["id"] == n["id"]
    assert not [x for x in api.get("/api/tasks", "olga").json() if x["kind"] == "batch_fix"]
    assert b.up([WD("R1", 3)], parent=bid).status_code == 409       # у батча уже есть исправленная версия
    # исправление уходит тому же чекеру
    b.act(n["id"], "submit")
    s = b.get(n["id"], "anna")
    assert s["status"] == "review" and s["checker"] == "anna" and s["actions"]["approve"]
    assert b.act(n["id"], "approve", "anna").json()["status"] in ("processing", "completed")
