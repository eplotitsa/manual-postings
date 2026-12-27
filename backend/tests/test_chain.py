"""Цепочки tran-кодов: несколько проводок с общим вводом, один ID операции, один чекер на всю операцию."""
import pytest
from test_inbound import setup_client, call

STEP1 = {"side": "DR", "client_account": "7001001"}


def chain_body(amt=5000, fee=50, **kw):
    return {"tran_code": "601", "purpose": "снятие с комиссией", "payment_method_id": 1,
            "legs": [{"side": "DR", "client_account": "7001001", "amount": amt}, {"side": "CR", "gl": "1001", "amount": amt}],
            "steps": [{"payment_method_id": 3, "legs": [{"side": "DR", "client_account": "7001001", "amount": fee}, {"side": "CR", "gl": "4001", "amount": fee}]}], **kw}


def make(api, user="olga", **kw):
    r = api.post("/api/postings", user, chain_body(**kw))
    assert r.status_code == 200, r.text
    return r.json()


def test_chain_requires_all_steps(api):
    b = chain_body()
    del b["steps"]
    r = api.post("/api/postings", "olga", b)
    assert r.status_code == 422 and r.json()["code"] == "STEPS_MISMATCH"
    plain = {"tran_code": "101", "legs": b["legs"], "steps": chain_body()["steps"]}
    assert api.post("/api/postings", "olga", plain).json()["code"] == "STEPS_NOT_EXPECTED"
    bad = chain_body(); bad["steps"][0]["tran_code"] = "301"
    assert api.post("/api/postings", "olga", bad).json()["code"] == "STEP_TRAN_CODE_MISMATCH"


def test_chain_without_control_transfers_all_under_one_id(api, force_random):
    force_random(0.0)
    p = make(api)
    assert p["txn_id"] == p["id"] and len(p["steps"]) == 1 and p["steps"][0]["step_no"] == 2
    r = api.post(f"/api/postings/{p['id']}/submit", "olga").json()
    assert r["status"] == "transferred" and r["steps"][0]["status"] == "transferred" and r["steps"][0]["tran_code"] == "201"
    step = api.get(f"/api/postings/{r['steps'][0]['id']}", "olga").json()
    assert step["txn_id"] == p["id"] and step["is_step"] and step["actions"] == {}
    assert [q["id"] for q in api.get("/api/queue?mode=mine", "olga").json() if q["tran_code"] in ("601", "201")] == [p["id"]]   # шаг в очереди отдельно не показывается
    assert api.post(f"/api/postings/{step['id']}/submit", "olga").json()["code"] == "STEP_OF_OPERATION"


def test_chain_one_control_for_whole_operation(api, force_random):
    force_random(0.99)
    p = make(api)
    r = api.post(f"/api/postings/{p['id']}/submit", "olga").json()
    assert r["status"] == "review" and r["steps"][0]["status"] == "review"
    q = api.get("/api/queue?mode=review", "anna").json()
    assert [x["id"] for x in q] == [p["id"]]
    sid = r["steps"][0]["id"]
    assert api.post(f"/api/postings/{sid}/open", "anna").json()["code"] == "STEP_OF_OPERATION"
    assert api.post(f"/api/postings/{p['id']}/open", "anna").status_code == 200
    assert api.get("/api/queue?mode=review", "boris").json() == []          # закреплено за Anna
    done = api.post(f"/api/postings/{p['id']}/approve", "anna").json()
    assert done["status"] == "transferred" and done["steps"][0]["status"] == "transferred"
    assert api.get(f"/api/postings/{sid}", "olga").json()["approver"] == "anna"


def test_chain_reject_rejects_all(api, force_random):
    force_random(0.99)
    p = make(api)
    api.post(f"/api/postings/{p['id']}/submit", "olga")
    api.post(f"/api/postings/{p['id']}/open", "anna")
    r = api.post(f"/api/postings/{p['id']}/reject", "anna", {"comment": "неверная комиссия"}).json()
    assert r["status"] == "rejected" and r["steps"][0]["status"] == "rejected"
    # правка возвращает всю операцию в «подготовлено»
    upd = api.put(f"/api/postings/{p['id']}", "olga", {"steps": [{"legs": [{"side": "DR", "client_account": "7001001", "amount": 40}, {"side": "CR", "gl": "4001", "amount": 40}]}]}).json()
    assert upd["status"] == "prepared" and upd["steps"][0]["status"] == "prepared"
    assert api.get(f"/api/postings/{p['id']}", "olga").json()["steps"][0]["legs"][0]["amount"] in (40, "40")


def test_chain_checker_needs_rights_on_every_step(api, force_random):
    force_random(0.99)
    boris = next(u for u in api.get("/api/admin/catalogs/users", "admin").json() if u["username"] == "boris")
    anna = next(u for u in api.get("/api/admin/catalogs/users", "admin").json() if u["username"] == "anna")
    vera = next(u for u in api.get("/api/admin/catalogs/users", "admin").json() if u["username"] == "vera")
    for u in (boris, anna, vera):      # у обоих убираем 201: проверять шаг 2 некому
        api.put(f"/api/admin/catalogs/users/{u['id']}", "admin", {"tran_codes": [c for c in u["tran_codes"] if c != "201"]})
    p = make(api)
    r = api.post(f"/api/postings/{p['id']}/submit", "olga")
    assert r.json()["code"] == "NO_CHECKER"


def test_chain_step_failure_and_retry(api, force_random, monkeypatch):
    force_random(0.0)
    from app import services as svc
    real, state = svc.send_to_cbs, {"fail": True}

    def fake(db, p, maker, checker=None, transport=None):
        if p.tran_code == "201" and state["fail"]:
            p.status, p.error_code, p.error_text = "error", "CBS_DOWN", "АБС недоступна"
            return p
        return real(db, p, maker, checker=checker, transport=transport)
    monkeypatch.setattr(svc, "send_to_cbs", fake)
    p = make(api)
    r = api.post(f"/api/postings/{p['id']}/submit", "olga").json()
    assert r["status"] == "transferred" and r["op_status"] == "error" and r["steps"][0]["status"] == "error" and r["actions"]["retry"] is True
    state["fail"] = False
    r = api.post(f"/api/postings/{p['id']}/retry", "olga").json()
    assert r["op_status"] == "transferred" and r["steps"][0]["status"] == "transferred" and r["actions"]["retry"] is False
    assert api.post(f"/api/postings/{p['id']}/retry", "olga").json()["code"] == "BAD_STATUS"


def test_chain_reversal_is_one_operation_in_reverse_order(api, force_random):
    force_random(0.0)
    p = make(api)
    api.post(f"/api/postings/{p['id']}/submit", "olga")
    rv = api.post(f"/api/postings/{p['id']}/reverse", "olga")
    assert rv.status_code == 200, rv.text
    rv = rv.json()
    assert rv["tran_code"] == "201" and rv["is_reversal"] and rv["steps"][0]["tran_code"] == "601" and rv["txn_id"] == rv["id"]
    assert rv["steps"][0]["legs"][0]["side"] == "DR" and rv["steps"][0]["legs"][0]["gl"] == "1001"     # стороны зеркальны
    r = api.post(f"/api/postings/{rv['id']}/submit", "olga")
    assert r.status_code == 200, r.text
    r = r.json()
    assert r["status"] == "transferred" and r["steps"][0]["status"] == "transferred"
    orig = api.get(f"/api/postings/{p['id']}", "olga").json()
    assert orig["status"] == "reversed" and orig["steps"][0]["status"] == "reversed"
    assert api.post(f"/api/postings/{p['id']}/reverse", "olga").status_code == 409


def test_chain_delete_draft_removes_steps(api):
    p = make(api)
    assert api.delete(f"/api/postings/{p['id']}", "olga").status_code == 200
    assert api.get(f"/api/postings/{p['steps'][0]['id']}", "olga").status_code == 404


def test_step_limit_checked_per_posting(api, force_random):
    force_random(0.0)
    p = make(api, "timur", amt=5000, fee=20000)       # лимит Timur 10000: комиссия-шаг его превышает
    r = api.post(f"/api/postings/{p['id']}/submit", "timur")
    assert r.status_code == 422 or r.json().get("code") == "LIMIT_EXCEEDED"
    assert r.json()["code"] == "LIMIT_EXCEEDED"


def test_chain_via_api(api, force_random):
    force_random(0.0)
    key = setup_client(api)
    legs1 = [{"side": "DR", "client_account": "7001001", "amount": "5000"}, {"side": "CR", "gl": "1001", "amount": "5000"}]
    legs2 = [{"side": "DR", "client_account": "7001001", "amount": "50"}, {"side": "CR", "gl": "4001", "amount": "50"}]
    base = {"tran_code": "601", "initiator_maker": "ext.user", "purpose": "платёж"}
    r = call(api, "POST", "/api/v1/postings", key, "k0", {**base, "legs": legs1})
    assert r.status_code == 422 and r.json()["code"] == "POSTINGS_REQUIRED"
    r = call(api, "POST", "/api/v1/postings", key, "k1", {**base, "postings": [{"legs": legs1, "payment_method_id": 1}]})
    assert r.json()["code"] == "STEPS_MISMATCH"
    r = call(api, "POST", "/api/v1/postings", key, "k2", {**base, "postings": [{"legs": legs1, "payment_method_id": 1}, {"tran_code": "301", "legs": legs2}]})
    assert r.json()["code"] == "STEP_TRAN_CODE_MISMATCH"
    before = len(api.get("/api/queue?mode=mine", "olga").json())
    assert before == 0                                                # ошибки ничего не сохранили
    r = call(api, "POST", "/api/v1/postings", key, "k3", {**base, "postings": [{"legs": legs1, "payment_method_id": 1}, {"tran_code": "201", "legs": legs2, "payment_method": "Списание комиссии"}]})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["status"] == "transferred" and o["operation_id"] == o["id"] and [x["tran_code"] for x in o["postings"]] == ["601", "201"]
    assert o["extra"]["initiator_maker"] == "ext.user" and all(x["status"] == "transferred" for x in o["postings"])
    again = call(api, "POST", "/api/v1/postings", key, "k3", {**base, "postings": [{"legs": legs1, "payment_method_id": 1}, {"tran_code": "201", "legs": legs2, "payment_method": "Списание комиссии"}]})
    assert again.headers["Idempotent-Replay"] == "true" and again.json()["operation_id"] == o["id"]
    got = call(api, "GET", f"/api/v1/postings/{o['id']}", key).json()
    assert len(got["postings"]) == 2
    spec = {t["code"]: t for t in call(api, "GET", "/api/v1/tran-codes", key).json()}
    assert spec["601"]["chain"][0]["tran_code"] == "201" and spec["101"]["chain"] == []


def test_chain_step_catalog_validation(api):
    A = "/api/admin/catalogs/tran_links"
    assert api.post(A, "admin", {"parent_code": "601", "child_code": "601"}).status_code == 422
    assert api.post(A, "admin", {"parent_code": "201", "child_code": "101"}).status_code == 422      # 201 уже шаг цепочки 601
    assert api.post(A, "admin", {"parent_code": "101", "child_code": "999"}).status_code == 422
    r = api.post(A, "admin", {"parent_code": "101", "child_code": "301", "name": "Расход"})
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------- чистая цепочка: собственной проводки нет, шаги — существующие коды
def make_composite(api, users=("olga", "anna", "boris", "vera")):
    A = "/api/admin/catalogs/"
    r = api.post(A + "tran_codes", "admin", {"code": "901", "description": "Снятие и комиссия из готовых кодов", "composite": True})
    assert r.status_code == 200, r.text
    for cid in (("101"), ("201")):
        r = api.post(A + "tran_links", "admin", {"parent_code": "901", "child_code": cid, "name": cid})
        assert r.status_code == 200, r.text
    for u in api.get(A + "users", "admin").json():
        if u["username"] in users:
            api.put(A + f"users/{u['id']}", "admin", {"tran_codes": sorted(set(u["tran_codes"]) | {"901"})})


def comp_body(amt=5000, fee=50):
    return {"tran_code": "901", "purpose": "из готовых кодов", "payment_method_id": 1,
            "legs": [{"side": "DR", "client_account": "7001001", "amount": amt}, {"side": "CR", "gl": "1001", "amount": amt}],
            "steps": [{"payment_method_id": 3, "legs": [{"side": "DR", "client_account": "7001001", "amount": fee}, {"side": "CR", "gl": "4001", "amount": fee}]}]}


def test_composite_code_needs_no_rules_but_plain_code_does(api):
    A = "/api/admin/catalogs/"
    assert api.post(A + "tran_codes", "admin", {"code": "902", "description": "Без правил"}).status_code == 422
    assert api.post(A + "tran_codes", "admin", {"code": "902", "description": "Чистая", "composite": True}).status_code == 200
    # чистая цепочка не может быть шагом другой цепочки и наоборот
    assert api.post(A + "tran_links", "admin", {"parent_code": "101", "child_code": "902"}).status_code == 422
    assert api.post(A + "tran_links", "admin", {"parent_code": "902", "child_code": "902"}).status_code == 422
    assert api.post(A + "tran_links", "admin", {"parent_code": "902", "child_code": "201"}).status_code == 200
    # без шагов использовать нельзя
    api.post(A + "tran_codes", "admin", {"code": "903", "description": "Пустая", "composite": True})
    u = next(u for u in api.get(A + "users", "admin").json() if u["username"] == "olga")
    api.put(A + f"users/{u['id']}", "admin", {"tran_codes": sorted(set(u["tran_codes"]) | {"903"})})
    r = api.post("/api/postings", "olga", {**comp_body(), "tran_code": "903"})
    assert r.status_code == 422 and r.json()["code"] == "CHAIN_EMPTY"


def test_composite_flow_no_control(api, force_random):
    force_random(0.0)
    make_composite(api)
    meta = {t["code"]: t for t in api.get("/api/meta", "olga").json()["tran_codes"]}
    assert meta["901"]["composite"] is True and [l["child_code"] for l in meta["901"]["links"]] == ["101", "201"]
    r = api.post("/api/postings", "olga", comp_body())
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["tran_code"] == "901" and p["head_tran_code"] == "101" and len(p["steps"]) == 1 and p["steps"][0]["tran_code"] == "201"
    wrong = comp_body(); wrong["steps"] = []
    assert api.post("/api/postings", "olga", wrong).json()["code"] == "STEPS_MISMATCH"
    upd = api.put(f"/api/postings/{p['id']}", "olga", {"tran_code": "901", "purpose": "правка"}).json()
    assert upd["tran_code"] == "901" and upd["head_tran_code"] == "101"
    done = api.post(f"/api/postings/{p['id']}/submit", "olga").json()
    assert done["status"] == "transferred" and done["steps"][0]["status"] == "transferred"
    rows = [q for q in api.get("/api/queue?mode=mine", "olga").json()]
    assert [q["tran_code"] for q in rows] == ["901"] and rows[0]["id"] == p["id"]
    rv = api.post(f"/api/postings/{p['id']}/reverse", "olga")
    assert rv.status_code == 200, rv.text


def test_composite_control_and_rights(api, force_random):
    force_random(0.99)
    make_composite(api, users=("olga", "anna"))       # у Boris и Vera кода 901 нет
    p = api.post("/api/postings", "olga", comp_body()).json()
    r = api.post(f"/api/postings/{p['id']}/submit", "olga").json()
    assert r["status"] == "review"
    assert api.get("/api/queue?mode=review", "boris").json() == []
    assert [x["id"] for x in api.get("/api/queue?mode=review", "anna").json()] == [p["id"]]
    api.post(f"/api/postings/{p['id']}/open", "anna")
    assert api.post(f"/api/postings/{p['id']}/approve", "anna").json()["status"] == "transferred"


def test_composite_via_api(api, force_random):
    force_random(0.0)
    make_composite(api)
    key = setup_client(api)
    legs1 = [{"side": "DR", "client_account": "7001001", "amount": "1000"}, {"side": "CR", "gl": "1001", "amount": "1000"}]
    legs2 = [{"side": "DR", "client_account": "7001001", "amount": "10"}, {"side": "CR", "gl": "4001", "amount": "10"}]
    base = {"tran_code": "901", "initiator_maker": "ext"}
    spec = {t["code"]: t for t in call(api, "GET", "/api/v1/tran-codes", key).json()}
    assert spec["901"]["composite"] is True and [(c["step"], c["tran_code"]) for c in spec["901"]["chain"]] == [(1, "101"), (2, "201")]
    assert call(api, "POST", "/api/v1/postings", key, "c0", {**base, "legs": legs1}).json()["code"] == "POSTINGS_REQUIRED"
    bad = call(api, "POST", "/api/v1/postings", key, "c1", {**base, "postings": [{"tran_code": "201", "legs": legs2}, {"legs": legs1}]})
    assert bad.json()["code"] == "STEP_TRAN_CODE_MISMATCH"
    r = call(api, "POST", "/api/v1/postings", key, "c2", {**base, "postings": [{"legs": legs1, "payment_method_id": 1}, {"tran_code": "201", "legs": legs2, "payment_method_id": 3}]})
    assert r.status_code == 200, r.text
    o = r.json()
    assert o["tran_code"] == "901" and [x["tran_code"] for x in o["postings"]] == ["101", "201"] and o["status"] == "transferred"


def test_control_filter_sees_chain_code_and_whole_operation(api, force_random):
    force_random(0.0)
    make_composite(api)
    p = api.post("/api/postings", "olga", comp_body(amt=100, fee=5)).json()      # суммы малы: сработать может только код цепочки
    r = api.post(f"/api/postings/{p['id']}/submit", "olga").json()
    assert r["steps"][0]["status"] == "transferred"
    ids = lambda q: [x["id"] for x in api.get("/api/control/search", "carl", params={"q": q}).json()]
    assert ids("tran_code = 901") == [p["id"]]
    assert ids("amount_php >= 90") == [p["id"]]       # сумма — по самой крупной проводке операции
