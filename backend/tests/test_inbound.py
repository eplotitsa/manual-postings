"""Входящий API для внешних систем."""
import pytest

A = "/api/admin/catalogs/"


def setup_client(api, **kw):
    body = {"id": "cards", "name": "Карточный процессинг", "user_login": "olga", "active": True, **kw}
    assert api.post(A + "api_clients", "admin", body).status_code == 200
    r = api.post("/api/admin/api-clients/cards/key", "admin")
    assert r.status_code == 200
    return r.json()["key"]


def call(api, method, url, key=None, idem=None, json=None):
    h = {}
    if key: h["Authorization"] = f"Bearer {key}"
    if idem: h["Idempotency-Key"] = idem
    return api.c.request(method, url, headers=h, json=json)


WD = {"tran_code": "101", "initiator_maker": "ivanov.i", "purpose": "Снятие через API", "payment_method_id": 1,
      "legs": [{"side": "DR", "client_account": "7001001", "amount": "1000.00"}, {"side": "CR", "gl": "1001", "amount": "1000.00"}]}


def test_auth_and_key_handling(api, force_random):
    force_random(0.0)
    assert call(api, "POST", "/api/v1/postings", json=WD, idem="a1").status_code == 401
    assert call(api, "POST", "/api/v1/postings", key="cards.bad", idem="a1", json=WD).status_code == 401
    key = setup_client(api)
    assert api.get(A + "api_clients", "admin").json()[0]["key_hint"].startswith("…")
    assert api.post("/api/admin/api-clients/cards/key", "olga").status_code == 403
    r = call(api, "POST", "/api/v1/postings", key, "a1", WD)
    assert r.status_code == 200 and r.json()["status"] == "transferred", r.text
    assert call(api, "POST", "/api/v1/postings", key, None, WD).json()["code"] == "IDEMPOTENCY_KEY_REQUIRED"
    new_key = api.post("/api/admin/api-clients/cards/key", "admin").json()["key"]       # перевыпуск: старый ключ не работает
    assert call(api, "POST", "/api/v1/postings", key, "a2", WD).status_code == 401
    assert call(api, "POST", "/api/v1/postings", new_key, "a2", WD).status_code == 200
    api.put(A + "api_clients/cards", "admin", {"active": False})
    assert call(api, "POST", "/api/v1/postings", new_key, "a3", WD).json()["code"] == "CLIENT_DISABLED"
    assert api.delete(A + "api_clients/cards", "admin").status_code == 409        # были запросы: удалять нельзя


def test_idempotency(api, force_random):
    force_random(0.0)
    key = setup_client(api)
    r1 = call(api, "POST", "/api/v1/postings", key, "same", WD)
    r2 = call(api, "POST", "/api/v1/postings", key, "same", WD)
    assert r1.json()["id"] == r2.json()["id"] and r2.headers["Idempotent-Replay"] == "true"
    other = {**WD, "purpose": "другое"}
    r3 = call(api, "POST", "/api/v1/postings", key, "same", other)
    assert r3.status_code == 409 and r3.json()["code"] == "IDEMPOTENCY_KEY_REUSED"
    assert len([q for q in api.get("/api/queue?mode=mine", "olga").json() if q["tran_code"] == "101"]) == 1     # дубля нет (комиссия 201 — связанная проводка)


def test_validation_by_tran_code_rules_and_nothing_saved(api, force_random):
    force_random(0.0)
    key = setup_client(api)
    n0 = len([q for q in api.get("/api/queue?mode=all", "olga").json() if q["tran_code"] == "101"])
    bad_acc = {**WD, "legs": [{"side": "DR", "client_account": "7001001", "amount": "10"}, {"side": "CR", "gl": "5001", "amount": "10"}]}
    r = call(api, "POST", "/api/v1/postings", key, "v1", bad_acc); assert r.status_code == 422 and "правилом tran-кода" in r.json()["message"], r.text
    unbalanced = {**WD, "legs": [{"side": "DR", "client_account": "7001001", "amount": "10"}, {"side": "CR", "gl": "1001", "amount": "11"}]}
    assert call(api, "POST", "/api/v1/postings", key, "v2", unbalanced).json()["code"] == "NOT_BALANCED"
    for amt, code in (("", "BAD_AMOUNT"), ("abc", "BAD_AMOUNT"), ("-5", "BAD_AMOUNT")):
        b = {**WD, "legs": [{"side": "DR", "client_account": "7001001", "amount": amt}, {"side": "CR", "gl": "1001", "amount": amt}]}
        assert call(api, "POST", "/api/v1/postings", key, "v3" + amt, b).json()["code"] == code
    assert call(api, "POST", "/api/v1/postings", key, "v4", {**WD, "tran_code": "999"}).json()["code"] == "TRAN_CODE_NOT_ALLOWED"
    assert call(api, "POST", "/api/v1/postings", key, "v5", {**WD, "legs": [WD["legs"][0]]}).json()["code"] == "VALIDATION_ERROR"
    big = {**WD, "legs": [{"side": "DR", "client_account": "7001001", "amount": "999999999"}, {"side": "CR", "gl": "1001", "amount": "999999999"}]}
    assert call(api, "POST", "/api/v1/postings", key, "v6", big).json()["code"] == "LIMIT_EXCEEDED"
    nm = {k: v for k, v in WD.items() if k != "payment_method_id"}
    r = call(api, "POST", "/api/v1/postings", key, "v7", nm); assert r.json()["code"] == "PAYMENT_METHOD_CHOICE_REQUIRED" and r.json()["candidates"]
    r = call(api, "POST", "/api/v1/postings", key, "v8", {**nm, "payment_method": "Выдача наличных"}); assert r.status_code == 200, r.text
    # после всех отказов в очереди только одна новая проводка (успешная)
    assert len([q for q in api.get("/api/queue?mode=all", "olga").json() if q["tran_code"] == "101"]) == n0 + 1


def test_extra_fields_and_allowed_tran_codes(api, force_random):
    force_random(0.0)
    fs = api.post(A + "field_sets", "admin", {"name": "API-набор"}).json()
    d = api.post(A + "field_defs", "admin", {"name": "channel_ref", "label": "Канал", "ftype": "list", "options": "Web, Mobile"}).json()
    dt_ = api.post(A + "field_defs", "admin", {"name": "doc_date", "label": "Дата", "ftype": "date"}).json()
    api.post(A + "field_set_items", "admin", {"set_id": fs["id"], "field_id": d["id"], "mode": "required", "sort": 0})
    api.post(A + "field_set_items", "admin", {"set_id": fs["id"], "field_id": dt_["id"], "mode": "optional", "sort": 1})
    api.put(A + "tran_codes/501", "admin", {"field_set_id": fs["id"]})
    olga = next(u for u in api.get(A + "users", "admin").json() if u["username"] == "olga")
    api.put(A + f"users/{olga['id']}", "admin", {"tran_codes": sorted(set(olga["tran_codes"]) | {"501"})})
    key = setup_client(api)
    body = {"tran_code": "501", "initiator_maker": "petrov.p", "purpose": "ручная", "legs": [{"side": "DR", "gl": "5001", "amount": "50"}, {"side": "CR", "gl": "1001", "amount": "50"}]}
    spec = call(api, "GET", "/api/v1/tran-codes", key).json()
    assert "501" in [t["code"] for t in spec]; spec = [t for t in spec if t["code"] == "501"]
    assert {f["name"]: (f["type"], f["required"]) for f in spec[0]["fields"]} == {"channel_ref": ("list", True), "doc_date": ("date", False)}
    assert call(api, "POST", "/api/v1/postings", key, "e1", body).json()["code"] == "FIELD_REQUIRED"
    assert call(api, "POST", "/api/v1/postings", key, "e2", {**body, "extra": {"channel_ref": "Fax"}}).json()["code"] == "FIELD_INVALID"
    assert call(api, "POST", "/api/v1/postings", key, "e3", {**body, "extra": {"channel_ref": "Web", "doc_date": "31.12.2026"}}).json()["code"] == "FIELD_INVALID"
    assert call(api, "POST", "/api/v1/postings", key, "e4", {**body, "extra": {"channel_ref": "Web", "nope": "1"}}).json()["code"] == "UNKNOWN_EXTRA_FIELD"
    ok = call(api, "POST", "/api/v1/postings", key, "e5", {**body, "extra": {"channel_ref": "Web", "doc_date": "2026-12-31"}})
    assert ok.status_code == 200 and ok.json()["extra"] == {"channel_ref": "Web", "doc_date": "2026-12-31", "initiator_maker": "petrov.p", "initiator_system": "cards"}, ok.text


def test_get_posting_only_own(api, force_random):
    force_random(0.0)
    key = setup_client(api)
    pid = call(api, "POST", "/api/v1/postings", key, "g1", WD).json()["id"]
    assert call(api, "GET", f"/api/v1/postings/{pid}", key).json()["status"] == "transferred"
    other = api.post(A + "api_clients", "admin", {"id": "other", "name": "Другая", "user_login": "olga"}).json()
    k2 = api.post("/api/admin/api-clients/other/key", "admin").json()["key"]
    assert call(api, "GET", f"/api/v1/postings/{pid}", k2).status_code == 404         # чужая проводка недоступна
    # проводка, ушедшая на контроль, возвращается со статусом review
    force_random(0.9)
    r = call(api, "POST", "/api/v1/postings", key, "g2", WD)
    assert r.json()["status"] == "review" and r.json()["needs_control"] is True


def test_initiator_maker_and_checker(api, force_random):
    force_random(0.0)
    key = setup_client(api)
    bad = {k: v for k, v in WD.items() if k != "initiator_maker"}
    r = call(api, "POST", "/api/v1/postings", key, "m1", bad)
    assert r.status_code == 422 and r.json()["code"] == "VALIDATION_ERROR"
    assert call(api, "POST", "/api/v1/postings", key, "m2", {**WD, "initiator_maker": "  "}).json()["code"] == "INITIATOR_MAKER_REQUIRED"
    r = call(api, "POST", "/api/v1/postings", key, "m3", {**WD, "extra": {"initiator_maker": "x"}})
    assert r.status_code == 422 and r.json()["code"] == "EXTRA_FIELD_RESERVED"
    ok = call(api, "POST", "/api/v1/postings", key, "m4", WD).json()
    assert ok["extra"]["initiator_maker"] == "ivanov.i" and ok["extra"]["initiator_system"] == "cards"
    # явный чекер
    r = call(api, "POST", "/api/v1/postings", key, "c1", {**WD, "checker": "no_such"})
    assert r.status_code == 422 and r.json()["code"] == "CHECKER_UNKNOWN"
    r = call(api, "POST", "/api/v1/postings", key, "c2", {**WD, "checker": "olga"})
    assert r.status_code == 422 and r.json()["code"] == "CHECKER_UNKNOWN"     # olga — мейкер, не чекер
    r = call(api, "POST", "/api/v1/postings", key, "c3", {**WD, "checker": "boris"})
    assert r.status_code == 200 and r.json()["status"] == "review", r.text
    pid = r.json()["id"]
    assert api.post(f"/api/postings/{pid}/open", "anna").status_code in (403, 404, 409)     # закреплена за boris
    assert api.get(f"/api/postings/{pid}", "boris").json()["status"] == "review"
