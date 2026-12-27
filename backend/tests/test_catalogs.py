"""Справочники: создание, правка, удаление, поиск, проверки и использование в проводках."""
import datetime as dt

A = "/api/admin/catalogs"
TODAY = dt.date.today().isoformat()


def ok(r, code=200):
    assert r.status_code == code, r.text
    return r.json()


def test_rights_and_listing(api):
    cats = ok(api.get(A, "admin"))
    assert {c["id"] for c in cats} >= {"tran_codes", "accounts", "rates", "currencies", "payment_methods", "field_sets",
                                       "field_defs", "clients", "client_accounts", "users"}
    for who in ("olga", "boris", "carl"):                                 # раздел администрирования — только админу
        assert api.get(A, who).status_code == 403 and api.get(f"{A}/tran_codes", who).status_code == 403
        assert api.get("/api/admin/settings", who).status_code == 403 and api.get("/api/admin/api-methods", who).status_code == 403
    for who in ("olga", "boris", "carl"):                                 # журнал аудита — тоже только администратору
        assert api.get("/api/admin/audit", who).status_code == 403
    assert api.get("/api/admin/audit", "admin").status_code == 200
    assert api.post(f"{A}/tran_codes", "carl", {"code": "9", "description": "x", "dr_rule": "1*", "cr_rule": "1*"}).status_code == 403
    assert api.get(f"{A}/nope", "admin").status_code == 404


def test_search(api):
    all_rows = ok(api.get(f"{A}/accounts", "admin"))
    found = ok(api.get(f"{A}/accounts?q=касса", "admin"))
    assert 0 < len(found) < len(all_rows) and all("касс" in r["name"].lower() for r in found)
    assert [r["number"] for r in ok(api.get(f"{A}/accounts?q=5001", "admin"))] == ["5001"]
    assert ok(api.get(f"{A}/accounts?q=zzzz", "admin")) == []


def test_tran_code_crud_and_validation(api):
    r = api.post(f"{A}/tran_codes", "admin", {"code": "701", "description": "Новый", "dr_rule": "1001", "cr_rule": "re:[(", })
    assert r.status_code == 422 and "регуляр" in r.json()["message"]
    assert api.post(f"{A}/tran_codes", "admin", {"code": "701", "description": "", "dr_rule": "1001", "cr_rule": "5001"}).status_code == 422
    ok(api.post(f"{A}/tran_codes", "admin", {"code": "701", "description": "Новый", "dr_rule": "1001", "cr_rule": "5001"}))
    assert api.post(f"{A}/tran_codes", "admin", {"code": "701", "description": "Дубль", "dr_rule": "1*", "cr_rule": "1*"}).json()["code"] == "DUPLICATE"
    assert ok(api.put(f"{A}/tran_codes/701", "admin", {"description": "Правка"}))["description"] == "Правка"
    assert api.put(f"{A}/tran_codes/701", "admin", {"field_set_id": 99}).status_code == 422
    assert api.put(f"{A}/tran_codes/999", "admin", {"description": "x"}).status_code == 404
    ok(api.delete(f"{A}/tran_codes/701", "admin"))
    assert api.delete(f"{A}/tran_codes/701", "admin").status_code == 404
    acts = [a["action"] for a in ok(api.get("/api/admin/audit", "admin"))]
    assert {"catalog.create", "catalog.update", "catalog.delete"} <= set(acts)


def test_new_currency_rate_account_code_used_in_posting(api, force_random):
    force_random(0.0)
    ok(api.post(f"{A}/currencies", "admin", {"code": "EUR", "iso_numeric": "978", "name": "Euro"}))
    assert api.post(f"{A}/currencies", "admin", {"code": "eur", "iso_numeric": "978"}).status_code == 422
    # счёт в валюте, которой нет — ошибка
    assert api.post(f"{A}/accounts", "admin", {"number": "1003", "name": "Касса GBP", "currency": "GBP"}).status_code == 422
    ok(api.post(f"{A}/accounts", "admin", {"number": "1003", "name": "Касса EUR", "currency": "EUR", "parent": "1000"}))
    rate = ok(api.post(f"{A}/rates", "admin", {"rate_date": TODAY, "currency": "EUR", "buy": 64, "sell": 66, "cross": 65}))
    assert api.post(f"{A}/rates", "admin", {"rate_date": TODAY, "currency": "EUR", "buy": 1, "sell": 1, "cross": 1}).status_code == 422  # дубль даты
    ok(api.post(f"{A}/tran_codes", "admin", {"code": "701", "description": "Покупка EUR", "dr_rule": "1003", "cr_rule": "1001"}))
    # код ещё не назначен мейкеру → не виден
    assert "701" not in [t["code"] for t in ok(api.get("/api/meta", "olga"))["tran_codes"]]
    olga = next(u for u in ok(api.get(f"{A}/users", "admin")) if u["username"] == "olga")
    ok(api.put(f"{A}/users/{olga['id']}", "admin", {"tran_codes": olga["tran_codes"] + ["701"]}))
    assert "701" in [t["code"] for t in ok(api.get("/api/meta", "olga"))["tran_codes"]]
    assert [a["number"] for a in ok(api.post("/api/accounts/filter", "olga", {"tran_code": "701", "side": "DR"}))] == ["1003"]
    pid = ok(api.post("/api/postings", "olga", {"tran_code": "701", "value_date": TODAY, "legs": [
        {"side": "DR", "gl": "1003", "amount": 100}, {"side": "CR", "gl": "1001", "amount": 6500}]}))["id"]
    p = ok(api.post(f"/api/postings/{pid}/submit", "olga"))
    assert p["status"] == "transferred" and p["legs"][0]["ccy"] == "EUR" and float(p["legs"][0]["amount_php"]) == 6500
    # изменение курса меняет пересчёт следующей проводки
    ok(api.put(f"{A}/rates/{rate['id']}", "admin", {"cross": 60}))
    pid = ok(api.post("/api/postings", "olga", {"tran_code": "701", "value_date": TODAY, "legs": [
        {"side": "DR", "gl": "1003", "amount": 100}, {"side": "CR", "gl": "1001", "amount": 6000}]}))["id"]
    assert ok(api.post(f"/api/postings/{pid}/submit", "olga"))["status"] == "transferred"
    # удаление использованных записей запрещено
    assert api.delete(f"{A}/tran_codes/701", "admin").json()["code"] == "IN_USE"
    assert api.delete(f"{A}/accounts/1003", "admin").json()["code"] == "IN_USE"
    assert api.delete(f"{A}/currencies/EUR", "admin").json()["code"] == "IN_USE"
    assert api.delete(f"{A}/currencies/PHP", "admin").json()["code"] == "IN_USE"
    ok(api.delete(f"{A}/rates/{rate['id']}", "admin"))


def test_field_set_and_defs_drive_posting_form(api, force_random):
    force_random(0.0)
    fs = ok(api.post(f"{A}/field_sets", "admin", {"name": "Тест"}))
    fs2 = ok(api.post(f"{A}/field_sets", "admin", {"name": "Другой"}))
    assert api.post(f"{A}/field_defs", "admin", {"name": "Bad Name", "label": "x"}).status_code == 422
    assert api.post(f"{A}/field_defs", "admin", {"name": "ref", "label": "x", "regex": "(["}).status_code == 422
    fd = ok(api.post(f"{A}/field_defs", "admin", {"name": "ref", "label": "Ссылка", "regex": r"\d{3}"}))
    assert api.post(f"{A}/field_defs", "admin", {"name": "ref", "label": "Дубль"}).status_code == 422
    # одно поле — в двух наборах с разным режимом
    it = ok(api.post(f"{A}/field_set_items", "admin", {"set_id": fs["id"], "field_id": fd["id"], "mode": "required"}))
    ok(api.post(f"{A}/field_set_items", "admin", {"set_id": fs2["id"], "field_id": fd["id"], "mode": "display"}))
    assert api.post(f"{A}/field_set_items", "admin", {"set_id": fs["id"], "field_id": fd["id"], "mode": "optional"}).status_code == 422   # дубль в наборе
    assert api.post(f"{A}/field_set_items", "admin", {"set_id": fs["id"], "field_id": fd["id"] + 99, "mode": "optional"}).status_code == 422
    assert api.delete(f"{A}/field_defs/{fd['id']}", "admin").json()["code"] == "IN_USE"      # поле в наборах
    ok(api.post(f"{A}/tran_codes", "admin", {"code": "602", "description": "С полем", "dr_rule": "5001", "cr_rule": "1001", "field_set_id": fs["id"]}))
    olga = next(u for u in ok(api.get(f"{A}/users", "admin")) if u["username"] == "olga")
    ok(api.put(f"{A}/users/{olga['id']}", "admin", {"tran_codes": olga["tran_codes"] + ["602"]}))
    fields = ok(api.get("/api/tran-codes/602/fields", "olga"))
    assert [f["name"] for f in fields] == ["ref"] and fields[0]["required"]
    body = {"tran_code": "602", "legs": [{"side": "DR", "gl": "5001", "amount": 10}, {"side": "CR", "gl": "1001", "amount": 10}]}
    pid = ok(api.post("/api/postings", "olga", body))["id"]
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "FIELD_REQUIRED"
    ok(api.put(f"/api/postings/{pid}", "olga", {"extra": {"ref": "abc"}}))
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "FIELD_INVALID"
    ok(api.put(f"/api/postings/{pid}", "olga", {"extra": {"ref": "123"}}))
    assert ok(api.post(f"/api/postings/{pid}/submit", "olga"))["status"] == "transferred"
    assert api.delete(f"{A}/field_sets/{fs['id']}", "admin").json()["code"] == "IN_USE"   # подключён к коду
    # режим «обязательное» меняется на «только отображение»: поле больше не проверяется
    ok(api.put(f"{A}/field_set_items/{it['id']}", "admin", {"mode": "display"}))
    f = ok(api.get("/api/tran-codes/602/fields", "olga"))
    assert f[0]["display"] and not f[0]["required"]
    ok(api.delete(f"{A}/field_set_items/{it['id']}", "admin"))
    assert ok(api.get("/api/tran-codes/602/fields", "olga")) == []


def test_clients_accounts_and_payment_methods(api, force_random):
    force_random(0.0)
    c = ok(api.post(f"{A}/clients", "admin", {"name": "Pedro Reyes"}))
    # не клиентский GL — отказ; несуществующий клиент — отказ
    assert api.post(f"{A}/client_accounts", "admin", {"number": "7009001", "client_id": c["id"], "gl": "1001"}).status_code == 422
    assert api.post(f"{A}/client_accounts", "admin", {"number": "7009001", "client_id": 999, "gl": "2001"}).status_code == 422
    ok(api.post(f"{A}/client_accounts", "admin", {"number": "7009001", "client_id": c["id"], "gl": "2001", "account_type": "current"}))
    assert [h["account"] for h in ok(api.get("/api/clients/search?q=Pedro", "olga"))] == ["7009001"]
    assert [h["account"] for h in ok(api.get("/api/clients/search?q=7009", "olga"))] == ["7009001"]
    assert api.delete(f"{A}/clients/{c['id']}", "admin").json()["code"] == "IN_USE"   # есть счёт
    # новый клиентский GL, его метод и API-метод
    ok(api.post(f"{A}/accounts", "admin", {"number": "2003", "name": "Депозиты", "currency": "PHP", "is_client": True, "parent": "2010"}))
    assert api.put(f"{A}/accounts/2003", "admin", {"is_client": False}).status_code == 200   # пока нет клиентских счетов
    ok(api.put(f"{A}/accounts/2003", "admin", {"is_client": True}))
    pm = ok(api.post(f"{A}/payment_methods", "admin", {"name": "Тест-метод", "dr_gls": "2003", "cr_gls": "1001, 3001", "api_method_id": "CBS_CASH_OUT"}))
    assert pm["dr_gls"] == ["2003"] and pm["cr_gls"] == ["1001", "3001"]
    assert api.post(f"{A}/payment_methods", "admin", {"name": "Плохой", "dr_gls": "2003", "cr_gls": "1001", "api_method_id": "CBS_NOPE"}).status_code == 422
    m = ok(api.post("/api/payment-methods/match", "olga", {"legs": [{"side": "DR", "gl": "2003"}, {"side": "CR", "gl": "1001"}]}))
    assert [x["id"] for x in m] == [pm["id"]]
    assert api.delete(f"{A}/accounts/2003", "admin").json()["code"] == "IN_USE"   # указан в методе
    ok(api.delete(f"{A}/payment_methods/{pm['id']}", "admin"))
    ok(api.delete(f"{A}/accounts/2003", "admin"))
    ok(api.delete(f"{A}/client_accounts/7009001", "admin"))
    ok(api.delete(f"{A}/clients/{c['id']}", "admin"))


def test_users_crud(api, force_random):
    force_random(0.9)
    u = ok(api.post(f"{A}/users", "admin", {"username": "newbie", "full_name": "Новый мейкер", "department": "Manila Central",
                                            "role": "maker", "limit_php": 5000, "tran_codes": "101, 102", "account_rules": "1*, 2*",
                                            "novice_until": (dt.date.today() + dt.timedelta(days=5)).isoformat()}))
    assert u["tran_codes"] == ["101", "102"] and u["account_rules"] == ["1*", "2*"]
    me = ok(api.get("/api/me", "newbie"))
    assert me["novice"] and me["limit_php"] == 5000
    assert api.post(f"{A}/users", "admin", {"username": "newbie", "full_name": "Дубль", "department": "X"}).status_code == 422
    assert api.post(f"{A}/users", "admin", {"username": "bad", "full_name": "x", "department": "X", "role": "boss"}).status_code == 422
    assert api.post(f"{A}/users", "admin", {"username": "bad", "full_name": "x", "department": "X", "admin_rights": "root"}).status_code == 422
    assert api.post(f"{A}/users", "admin", {"username": "bad", "full_name": "x", "department": "X", "tran_codes": "777"}).status_code == 422
    assert api.post(f"{A}/users", "admin", {"username": "bad", "full_name": "x", "department": "X", "work_start": "25:00"}).status_code == 422
    assert ok(api.put(f"{A}/users/{u['id']}", "admin", {"limit_php": 7000}))["limit_php"] == 7000
    assert ok(api.get("/api/me", "newbie"))["limit_php"] == 7000
    # новый мейкер реально может создать и отправить проводку (новичок → контроль)
    pid = ok(api.post("/api/postings", "newbie", {"tran_code": "101", "payment_method_id": 1, "legs": [
        {"side": "DR", "client_account": "7001001", "amount": 100}, {"side": "CR", "gl": "1001", "amount": 100}]}))["id"]
    assert ok(api.post(f"/api/postings/{pid}/submit", "newbie"))["status"] == "review"
    assert api.delete(f"{A}/users/{u['id']}", "admin").json()["code"] == "IN_USE"   # есть проводки
    u2 = ok(api.post(f"{A}/users", "admin", {"username": "tmp", "full_name": "Временный", "department": "Cebu"}))
    ok(api.delete(f"{A}/users/{u2['id']}", "admin"))
    admin = next(x for x in ok(api.get(f"{A}/users", "admin")) if x["username"] == "admin")
    assert api.delete(f"{A}/users/{admin['id']}", "admin").json()["code"] == "SELF_DELETE"
    assert api.put(f"{A}/users/{admin['id']}", "admin", {"admin_rights": "rates"}).json()["code"] == "SELF_LOCKOUT"


def test_api_methods_crud_validation_and_use(api, force_random):
    force_random(0.0)
    B = "/api/admin/api-methods"
    good = {"id": "CBS_TEST", "name": "Тест", "request_template": '{"ref": "{{idempotency_key}}", "amt": {{amount_php}}}',
            "stub_response": '{"txn": "T-{{idempotency_key}}", "err": "0"}',
            "response_rules": [{"path": "$.txn", "var": "cbs_txn_id"}, {"path": "$.err", "var": "error_code"}],
            "error_table": [{"code": "0", "action": "success"}]}
    assert api.post(B, "olga", good).status_code == 403
    assert api.post(B, "admin", {**good, "id": "1bad"}).status_code == 422
    assert api.post(B, "admin", {**good, "request_template": "{{unknown_var}}"}).json()["code"] == "BAD_API_METHOD"
    assert api.post(B, "admin", {**good, "request_template": '{"a": }'}).json()["code"] == "BAD_API_METHOD"
    assert api.post(B, "admin", {**good, "response_rules": [{"path": "$..[", "var": "x"}]}).json()["code"] == "BAD_API_METHOD"
    assert api.post(B, "admin", {**good, "error_table": [{"code": "1", "action": "explode"}]}).json()["code"] == "BAD_API_METHOD"
    assert api.post(B, "admin", {**good, "mode": "live", "url": ""}).json()["code"] == "BAD_API_METHOD"
    ok(api.post(B, "admin", good))
    assert api.post(B, "admin", good).json()["code"] == "DUPLICATE"
    assert any(x["id"] == "CBS_TEST" for x in ok(api.get(B, "admin")))
    t = ok(api.post(f"{B}/CBS_TEST/test", "admin", {"variables": {"idempotency_key": "k1", "amount_php": 5}}))
    assert t["ok"] and t["parsed"]["cbs_txn_id"] == "T-k1"
    assert ok(api.put(f"{B}/CBS_TEST", "admin", {"retries": 3}))["version"] == 2
    assert api.put(f"{B}/CBS_NOPE", "admin", {"retries": 3}).status_code == 404
    # платёжный метод ссылается на новый API-метод → проводка уходит через него
    ok(api.post(f"{A}/payment_methods", "admin", {"name": "Через тест", "dr_gls": "2001", "cr_gls": "1001", "api_method_id": "CBS_TEST"}))
    assert api.delete(f"{B}/CBS_TEST", "admin").json()["code"] == "IN_USE"
    pm = next(x for x in ok(api.get(f"{A}/payment_methods", "admin")) if x["name"] == "Через тест")
    pid = ok(api.post("/api/postings", "olga", {"tran_code": "101", "payment_method_id": pm["id"], "legs": [
        {"side": "DR", "client_account": "7001001", "amount": 50}, {"side": "CR", "gl": "1001", "amount": 50}]}))["id"]
    p = ok(api.post(f"/api/postings/{pid}/submit", "olga"))
    assert p["status"] == "transferred" and p["cbs_txn_id"].startswith("T-")   # ушла через новый API-метод
    # метод по умолчанию: должен существовать
    assert api.put("/api/admin/settings", "admin", {"default_api_method": "CBS_NOPE"}).json()["code"] == "BAD_SETTING"
    ok(api.put("/api/admin/settings", "admin", {"default_api_method": "CBS_POST_GL"}))
    assert api.delete(f"{A}/payment_methods/{pm['id']}", "admin").json()["code"] == "IN_USE"   # уже использован в проводке
    ok(api.post(B, "admin", {**good, "id": "CBS_UNUSED"}))
    ok(api.delete(f"{B}/CBS_UNUSED", "admin"))
    assert api.delete(f"{B}/CBS_POST_GL", "admin").json()["code"] == "IN_USE"   # метод по умолчанию


def test_chart_hierarchy(api):
    rows = ok(api.get(f"{A}/accounts", "admin"))
    by = {r["number"]: r for r in rows}
    assert by["1"]["hierarchy"] == "root" and by["1000"]["hierarchy"] == "header" and by["1000"]["parent"] == "1"
    assert len([r for r in rows if r["hierarchy"] == "detail"]) > 250
    # лицевой счёт вышестоящим быть не может, header нельзя удалить пока есть дети, проводки по header запрещены
    assert api.post(f"{A}/accounts", "admin", {"number": "9999", "name": "x", "currency": "PHP", "parent": "1001"}).status_code == 422
    assert api.delete(f"{A}/accounts/1000", "admin").json()["code"] == "IN_USE"
    assert api.post(f"{A}/accounts", "admin", {"number": "9998", "name": "x", "currency": "PHP", "hierarchy": "header", "parent": "1000"}).status_code == 422
    ok(api.post(f"{A}/accounts", "admin", {"number": "9997", "name": "Новая группа", "currency": "PHP", "hierarchy": "header", "parent": "1"}))
    ok(api.delete(f"{A}/accounts/9997", "admin"))


def test_common_fields_loaded(api):
    sets = ok(api.get(f"{A}/field_sets", "admin"))
    s = next(x for x in sets if x["name"] == "Общие поля события")
    defs = {d["id"]: d for d in ok(api.get(f"{A}/field_defs", "admin"))}
    items = [i for i in ok(api.get(f"{A}/field_set_items", "admin")) if i["set_id"] == s["id"]]
    mode = {defs[i["field_id"]]["name"]: i["mode"] for i in items}
    assert {"event_id", "causation_id", "external_reference", "fee_amount", "tax_code", "reversal_flag"} <= set(mode)
    assert mode["event_id"] == "display" and mode["causation_id"] == "optional"


def test_payment_methods_imported(api):
    pms = {p["name"]: p for p in ok(api.get(f"{A}/payment_methods", "admin"))}
    assert len(pms) == 20 and "Inward Cheque" in pms and "Выдача наличных" in pms and "LPFEEM01R" not in pms   # 15 методов SB + 5 демо
    assert pms["Inward Cheque"]["dr_gls"] == ["2010101060800"] and "1010090060800" in pms["Inward Cheque"]["cr_gls"]


def test_empty_amount_gives_clear_error(client=None):
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, raise_server_exceptions=False) as c:
        H = {"X-User": "igor"}
        for amt in ["", "abc", "-5"]:
            body = {"tran_code": "101", "purpose": "", "value_date": "2026-12-13", "extra": {}, "force": False,
                    "legs": [{"side": "DR", "gl": "2010101060800", "client_account": "7001001", "amount": amt}, {"side": "CR", "gl": "1000102060800", "amount": amt}]}
            r = c.post("/api/postings", json=body, headers=H)
            assert r.status_code == 422 and r.json()["code"] == "BAD_AMOUNT" and r.json()["message"], r.text


def test_delete_draft():
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app, raise_server_exceptions=False) as c:
        H = {"X-User": "igor"}
        body = {"tran_code": "101", "purpose": "", "value_date": "2026-12-13", "extra": {}, "force": False,
                "legs": [{"side": "DR", "gl": "2010101060800", "client_account": "7001001", "amount": "100"}, {"side": "CR", "gl": "1000102060800", "amount": "100"}]}
        pid = c.post("/api/postings", json=body, headers=H).json()["id"]
        assert c.delete(f"/api/postings/{pid}", headers={"X-User": "olga"}).status_code == 403
        assert c.delete(f"/api/postings/{pid}", headers=H).status_code == 200
        assert c.get(f"/api/postings/{pid}", headers=H).status_code == 404
        pid = c.post("/api/postings", json=body, headers=H).json()["id"]
        c.post(f"/api/postings/{pid}/submit", headers=H, json={})
        st = c.get(f"/api/postings/{pid}", headers=H).json()["status"]
        if st != "prepared":
            assert c.delete(f"/api/postings/{pid}", headers=H).status_code == 409


def test_cleanup_sfi_methods_is_safe(api):
    import json, pathlib
    from app import coa, models as m
    from app.db import SessionLocal
    sfi = json.loads((pathlib.Path(coa.__file__).parent / "payment_methods_sfi.json").read_text(encoding="utf-8"))
    a, b = sfi[0], sfi[1]
    with SessionLocal() as db:
        db.delete(db.get(m.Setting, "cleanup.pm_sfi"))
        for d in (a, b):
            db.add(m.PaymentMethod(name=d["name"], description=d["description"], dr_gls=d["dr_gls"], cr_gls=d["cr_gls"]))
        db.add(m.PaymentMethod(name="Мой метод", description="", dr_gls=["1"], cr_gls=["2"]))
        edited = m.PaymentMethod(name=sfi[2]["name"], description="правка", dr_gls=["9"], cr_gls=["9"]); db.add(edited)
        db.commit()
        used = db.scalar(m.select(m.PaymentMethod).where(m.PaymentMethod.name == b["name"])) if hasattr(m, "select") else None
    from sqlalchemy import select
    with SessionLocal() as db:
        pb = db.scalar(select(m.PaymentMethod).where(m.PaymentMethod.name == b["name"]))
        user = db.scalar(select(m.User).where(m.User.username == "olga"))
        db.add(m.Posting(created_at=__import__("datetime").datetime.utcnow(), value_date=__import__("datetime").date.today(), maker_id=user.id, tran_code="101", status=m.PREPARED, payment_method_id=pb.id, legs=[], department="x", idempotency_key="k-cleanup"))
        db.commit()
        res = coa.cleanup_non_sb_methods(db)
        names = {p.name for p in db.scalars(select(m.PaymentMethod))}
    assert a["name"] not in names and b["name"] in names and "Мой метод" in names and sfi[2]["name"] in names
    assert b["name"] in res["kept"]


def test_list_type_field(api):
    base = {"name": "pay_src", "label": "Источник средств", "ftype": "list", "options": "Зарплата, Продажа, Подарок"}
    assert api.post(f"{A}/field_defs", "admin", {**base, "options": ""}).status_code == 422
    assert api.post(f"{A}/field_defs", "admin", {**base, "options": "а, а"}).status_code == 422
    assert api.post(f"{A}/field_defs", "admin", {**base, "default": "Другое"}).status_code == 422
    f = ok(api.post(f"{A}/field_defs", "admin", base))
    assert f["ftype"] == "list" and f["options"] == ["Зарплата", "Продажа", "Подарок"]
    s = ok(api.post(f"{A}/field_sets", "admin", {"name": "Набор со списком"}))
    ok(api.post(f"{A}/field_set_items", "admin", {"set_id": s["id"], "field_id": f["id"], "mode": "required", "sort": 0}))
    ok(api.post(f"{A}/tran_codes", "admin", {"code": "603", "description": "Со списком", "dr_rule": "5001", "cr_rule": "1001", "field_set_id": s["id"]}))
    olga = next(u for u in ok(api.get(f"{A}/users", "admin")) if u["username"] == "olga")
    ok(api.put(f"{A}/users/{olga['id']}", "admin", {"tran_codes": olga["tran_codes"] + ["603"]}))
    meta = ok(api.get("/api/tran-codes/603/fields", "olga"))[0]
    assert meta["type"] == "list" and meta["options"] == ["Зарплата", "Продажа", "Подарок"]
    body = {"tran_code": "603", "legs": [{"side": "DR", "gl": "5001", "amount": 10}, {"side": "CR", "gl": "1001", "amount": 10}]}
    pid = ok(api.post("/api/postings", "olga", {**body, "extra": {"pay_src": "Взятка"}}))["id"]
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.status_code == 422 and r.json()["code"] == "FIELD_INVALID"
    ok(api.put(f"/api/postings/{pid}", "olga", {"extra": {"pay_src": "Продажа"}}))
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.json().get("code") != "FIELD_INVALID"     # значение из списка принято (дальше — подбор чекера)


def test_date_and_datetime_fields(api):
    d = ok(api.post(f"{A}/field_defs", "admin", {"name": "doc_date", "label": "Дата документа", "ftype": "date", "default": "now()"}))
    t = ok(api.post(f"{A}/field_defs", "admin", {"name": "doc_time", "label": "Время документа", "ftype": "datetime"}))
    assert api.post(f"{A}/field_defs", "admin", {"name": "bad_d", "label": "x", "ftype": "date", "default": "вчера"}).status_code == 422
    s = ok(api.post(f"{A}/field_sets", "admin", {"name": "Даты"}))
    for i, f in enumerate((d, t)):
        ok(api.post(f"{A}/field_set_items", "admin", {"set_id": s["id"], "field_id": f["id"], "mode": "required", "sort": i}))
    ok(api.post(f"{A}/tran_codes", "admin", {"code": "604", "description": "С датами", "dr_rule": "5001", "cr_rule": "1001", "field_set_id": s["id"]}))
    olga = next(u for u in ok(api.get(f"{A}/users", "admin")) if u["username"] == "olga")
    ok(api.put(f"{A}/users/{olga['id']}", "admin", {"tran_codes": olga["tran_codes"] + ["604"]}))
    meta = {f["name"]: f for f in ok(api.get("/api/tran-codes/604/fields", "olga"))}
    assert meta["doc_date"]["type"] == "date" and len(meta["doc_date"]["default"]) == 10 and meta["doc_time"]["type"] == "datetime"
    body = {"tran_code": "604", "legs": [{"side": "DR", "gl": "5001", "amount": 10}, {"side": "CR", "gl": "1001", "amount": 10}]}
    for extra in ({"doc_date": "31.12.2026", "doc_time": "2026-12-31T10:30"}, {"doc_date": "2026-12-31", "doc_time": "завтра"}):
        pid = ok(api.post("/api/postings", "olga", {**body, "extra": extra}))["id"]
        r = api.post(f"/api/postings/{pid}/submit", "olga")
        assert r.status_code == 422 and r.json()["code"] == "FIELD_INVALID", r.text
    pid = ok(api.post("/api/postings", "olga", {**body, "extra": {"doc_date": "2026-12-31", "doc_time": "2026-12-31T10:30"}}))["id"]
    assert api.post(f"/api/postings/{pid}/submit", "olga").json().get("code") != "FIELD_INVALID"


def test_admin_rights_only_for_admin_role(api):
    me = ok(api.get("/api/me", "admin"))
    assert me["role"] == "admin" and me["admin_rights"]
    # у не-администратора права при сохранении очищаются и не действуют
    u = ok(api.post(f"{A}/users", "admin", {"username": "chk2", "full_name": "Чекер", "department": "X", "role": "checker",
                                            "admin_rights": ["users", "rates"]}))
    assert u["admin_rights"] == []
    assert api.get(A, "chk2").status_code == 403
    # смена роли администратора на другую снимает права
    adm = ok(api.post(f"{A}/users", "admin", {"username": "adm2", "full_name": "Админ 2", "department": "X", "role": "admin",
                                              "admin_rights": ["rates"]}))
    assert ok(api.get("/api/me", "adm2"))["admin_rights"] == ["rates"]
    assert api.get(f"{A}/rates", "adm2").status_code == 200 and api.post(f"{A}/users", "adm2", {"username": "z", "full_name": "z", "department": "X"}).status_code == 403
    assert ok(api.put(f"{A}/users/{adm['id']}", "admin", {"role": "checker"}))["admin_rights"] == []
    assert api.get(A, "adm2").status_code == 403
    # нельзя лишить себя права users сменой роли
    me_id = next(x for x in ok(api.get(f"{A}/users", "admin")) if x["username"] == "admin")["id"]
    assert api.put(f"{A}/users/{me_id}", "admin", {"role": "maker"}).json()["code"] == "SELF_LOCKOUT"


def test_role_fields_cleared_and_limit_only_for_maker(api):
    """Лимит и другие поля мейкера не остаются у чекера: они ни на что не влияют (лимит проверяется только у мейкера проводки)."""
    U = "/api/admin/catalogs/users"
    r = api.post(U, "admin", {"username": "nina", "full_name": "Nina", "department": "Manila Central", "role": "maker",
                              "limit_php": 100000, "force_posting": True, "controlled_departments": ["Cebu"], "tran_codes": ["101"]})
    assert r.status_code == 200, r.text
    nina = r.json()
    assert nina["limit_php"] == 100000 and nina["controlled_departments"] == []        # подконтрольные подразделения — поле чекера
    r = api.put(f"{U}/{nina['id']}", "admin", {"role": "checker"})                      # смена роли: поля мейкера обнуляются
    assert r.status_code == 200, r.text
    assert r.json()["limit_php"] == 0 and r.json()["force_posting"] is False and r.json()["tran_codes"] == ["101"]
    assert api.put(f"{U}/{nina['id']}", "admin", {"limit_php": 5000}).json()["code"] == "BAD_VALUE"   # лимит чекеру задать нельзя
    assert api.put(f"{U}/{nina['id']}", "admin", {"full_name": "Nina K."}).status_code == 200          # правка других полей не блокируется
    r = api.put(f"{U}/{nina['id']}", "admin", {"role": "controller"})
    assert r.json()["tran_codes"] == [] and r.json()["account_rules"] == []             # контролёру tran-коды и счета не нужны
    r = api.put(f"{U}/{nina['id']}", "admin", {"role": "both", "limit_php": 7000})
    assert r.json()["limit_php"] == 7000
