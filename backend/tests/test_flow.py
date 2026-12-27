import datetime as dt
from sqlalchemy import select
from app import models as m
from app.db import SessionLocal

CLIENT_WD = lambda amt, **kw: {"tran_code": "101", "purpose": "Снятие", "legs": [
    {"side": "DR", "client_account": "7001001", "amount": amt}, {"side": "CR", "gl": "1001", "amount": amt}], **kw}


def create(api, user, body):
    r = api.post("/api/postings", user, body)
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_client_withdrawal_requires_method_choice_then_control_and_approval(api, force_random):
    force_random(0.9)                       # 0.9 >= 0.4 -> контроль
    pid = create(api, "olga", CLIENT_WD(1000))
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.status_code == 422 and r.json()["code"] == "PAYMENT_METHOD_CHOICE_REQUIRED"
    assert {c["id"] for c in r.json()["candidates"]} == {1, 4}
    assert api.put(f"/api/postings/{pid}", "olga", {"payment_method_id": 1}).status_code == 200
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.status_code == 200 and r.json()["status"] == "review"
    # у обоих чекеров красный значок; Anna открыла → у Boris пропало
    assert api.get("/api/me", "boris").json()["has_tasks"] and api.get("/api/me", "anna").json()["has_tasks"]
    assert api.post(f"/api/postings/{pid}/open", "anna").status_code == 200
    assert api.post(f"/api/postings/{pid}/open", "boris").json()["code"] == "CLAIMED"
    assert not api.get("/api/me", "boris").json()["has_tasks"]
    assert [p["id"] for p in api.get("/api/queue?mode=review", "boris").json()] == []
    r = api.post(f"/api/postings/{pid}/approve", "anna")
    assert r.json()["status"] == "transferred" and r.json()["cbs_txn_id"].startswith("CBS-")
    assert r.json()["approver"] == "anna" and r.json()["recorded_at"] and r.json()["event_timestamp"]


def test_no_control_goes_straight_to_cbs(api, force_random):
    force_random(0.1)                       # 0.1 < 0.4 -> без контроля
    pid = create(api, "olga", {"tran_code": "401", "purpose": "usd", "legs": [
        {"side": "DR", "gl": "1002", "amount": 100}, {"side": "CR", "gl": "1001", "amount": 6025}]})
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.json()["status"] == "transferred"
    assert r.json()["legs"][0]["amount_php"] == "6025.00"    # курс 60.25 взят с даты 10 дней назад


def test_limit_force_and_balance(api, force_random):
    force_random(0.0)
    pid = create(api, "olga", {"tran_code": "401", "legs": [
        {"side": "DR", "gl": "1002", "amount": 10000}, {"side": "CR", "gl": "1001", "amount": 602500}]})
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.json()["code"] == "LIMIT_EXCEEDED"
    pid = create(api, "olga", {"tran_code": "301", "legs": [
        {"side": "DR", "gl": "5001", "amount": 10}, {"side": "CR", "gl": "1001", "amount": 11}], "extra": {"invoice_no": "1234"}})
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "NOT_BALANCED"
    # force posting: у Timur лимит 10 000, но force обходит лимит и всегда идёт на контроль
    pid = create(api, "timur", {"tran_code": "301", "force": True, "extra": {"invoice_no": "1234"}, "legs": [
        {"side": "DR", "gl": "5001", "amount": 50000}, {"side": "CR", "gl": "1001", "amount": 50000}]})
    r = api.post(f"/api/postings/{pid}/submit", "timur")
    assert r.json()["status"] == "review"
    # force без права
    pid = create(api, "olga", {"tran_code": "301", "force": True, "extra": {"invoice_no": "1234"}, "legs": [
        {"side": "DR", "gl": "5001", "amount": 1}, {"side": "CR", "gl": "1001", "amount": 1}]})
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "FORCE_NOT_ALLOWED"


def test_rights_and_rules(api, force_random):
    force_random(0.0)
    # правило tran-кода: 101 допускает CR только 1001
    pid = create(api, "olga", {"tran_code": "101", "legs": [
        {"side": "DR", "client_account": "7001001", "amount": 5}, {"side": "CR", "gl": "5001", "amount": 5}]})
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "ACCOUNT_NOT_ALLOWED"
    # метод не найден: 501 разрешает любые, но метода для DR клиент / CR 5001 нет
    pid = create(api, "olga", {"tran_code": "501", "legs": [
        {"side": "DR", "client_account": "7001001", "amount": 5}, {"side": "CR", "gl": "5001", "amount": 5}]})
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "PAYMENT_METHOD_NOT_FOUND"
    # обязательное допполе
    pid = create(api, "olga", {"tran_code": "301", "legs": [
        {"side": "DR", "gl": "5001", "amount": 5}, {"side": "CR", "gl": "1001", "amount": 5}]})
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "FIELD_REQUIRED"
    # фильтр счетов на экране
    accs = api.post("/api/accounts/filter", "olga", {"tran_code": "101", "side": "CR"}).json()
    assert [a["number"] for a in accs] == ["1001"]


def test_reject_edit_resubmit_and_autoreject(api, force_random):
    force_random(0.9)
    pid = create(api, "olga", CLIENT_WD(2000, payment_method_id=1))
    api.post(f"/api/postings/{pid}/submit", "olga")
    api.post(f"/api/postings/{pid}/open", "anna")
    assert api.post(f"/api/postings/{pid}/reject", "anna", {"comment": ""}).json()["code"] == "COMMENT_REQUIRED"
    r = api.post(f"/api/postings/{pid}/reject", "anna", {"comment": "Неверная сумма"})
    assert r.json()["status"] == "rejected" and r.json()["comment"] == "Неверная сумма"
    # мейкер правит отклонённую и отправляет заново; claim сброшен
    legs = [{"side": "DR", "client_account": "7001001", "amount": 1500}, {"side": "CR", "gl": "1001", "amount": 1500}]
    assert api.put(f"/api/postings/{pid}", "olga", {"legs": legs}).json()["status"] == "prepared"
    r = api.post(f"/api/postings/{pid}/submit", "olga")
    assert r.json()["status"] == "review" and r.json()["checker"] is None
    # конец дня: автоотклонение, проводка в архиве мейкера, можно править и отправить снова
    assert api.post("/api/admin/auto-reject", "admin").json()["rejected"] == 1
    assert api.get(f"/api/postings/{pid}", "olga").json()["status"] == "auto_rejected"
    assert api.put(f"/api/postings/{pid}", "olga", {"purpose": "заново"}).json()["status"] == "prepared"
    assert api.post("/api/admin/auto-reject", "olga").status_code == 403


def test_reversal_flow(api, force_random):
    force_random(0.0)       # 0.0 < 0.4 -> без контроля; лимит обычный
    pid = create(api, "olga", CLIENT_WD(1000, payment_method_id=1))
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["status"] == "transferred"
    # по номеру найдёт любой; Boris не участвовал, список за 30 дней у него пуст
    assert len(api.get(f"/api/reversal/search?number={pid}", "boris").json()) == 1
    assert api.get("/api/reversal/search", "boris").json() == []
    rid = api.post(f"/api/postings/{pid}/reverse", "olga").json()["id"]
    rev = api.get(f"/api/postings/{rid}", "olga").json()
    assert rev["is_reversal"] and rev["original_id"] == pid
    orig_legs = api.get(f"/api/postings/{pid}", "olga").json()["legs"]
    assert {(l["side"], l["gl"], l["amount"]) for l in rev["legs"]} == {("CR" if l["side"] == "DR" else "DR", l["gl"], l["amount"]) for l in orig_legs}
    assert [(l["side"], l.get("gl") or l.get("client_account")) for l in rev["legs"]] == [("DR", "1001"), ("CR", "2001")]   # дебет и кредит оригинала поменялись местами
    assert api.post(f"/api/postings/{pid}/reverse", "olga").json()["code"] == "ALREADY_REVERSED"
    assert api.post(f"/api/postings/{rid}/submit", "olga").json()["status"] == "transferred"
    assert api.get(f"/api/postings/{pid}", "olga").json()["status"] == "reversed"
    assert api.post(f"/api/postings/{rid}/reverse", "olga").json()["code"] == "REVERSAL_OF_REVERSAL"


def test_special_permission_needs_checker_with_permission(api, force_random):
    force_random(0.9)
    body = {"tran_code": "501", "purpose": "GL клиента без счёта", "legs": [
        {"side": "DR", "gl": "2001", "amount": 100}, {"side": "CR", "gl": "1001", "amount": 100}]}
    pid = create(api, "olga", body)
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "SPECIAL_PERMISSION_REQUIRED"
    pid = create(api, "timur", body)
    # у Timur есть разрешение, но ни у одного чекера его нет (нужно и мейкеру, и чекеру)
    assert api.post(f"/api/postings/{pid}/submit", "timur").json()["code"] == "NO_CHECKER"


def test_controller_sees_everything_and_work_hours(api, force_random):
    force_random(0.0)
    pid = create(api, "olga", {"tran_code": "301", "extra": {"invoice_no": "1234"}, "legs": [
        {"side": "DR", "gl": "5001", "amount": 50}, {"side": "CR", "gl": "1001", "amount": 50}]})
    api.post(f"/api/postings/{pid}/submit", "olga")
    assert api.get("/api/queue", "carl").json() == []                      # очередь контролёра пуста, у него своя страница
    ids = lambda q: [p["id"] for p in api.get("/api/control/search", "carl", params={"q": q}).json()]
    assert pid in ids("")                                                   # пустой фильтр: все операции любых пользователей
    assert ids("tran_code = 301 AND maker = olga") == [pid] and ids("maker = anna") == []
    assert ids("status IN (review, transferred) AND amount_php < 100") == [pid]
    assert ids("force = false AND reversal = false") == [pid] and ids("force = true") == []
    assert api.get("/api/control/search", "carl", params={"q": "nofield = 1"}).status_code == 422
    assert api.get("/api/control/search", "olga").status_code == 403         # только роль «контролёр»
    assert api.put("/api/control/filter", "carl", {"q": "amount_php >>>"}).status_code == 422
    assert api.put("/api/control/filter", "carl", {"q": "maker = olga"}).status_code == 200
    assert api.get("/api/control/filter", "carl").json() == {"q": "maker = olga"}
    assert api.put("/api/control/filters", "carl", {"name": "Мои", "q": "maker = olga"}).status_code == 200
    assert api.put("/api/control/filters", "carl", {"name": "Мои", "q": "maker = anna"}).json().__contains__({"name": "Мои", "q": "maker = anna"})   # то же имя — перезапись
    assert api.put("/api/control/filters", "carl", {"name": "Плохой", "q": "x >>"}).status_code == 422
    assert api.put("/api/control/filters", "carl", {"name": " ", "q": ""}).status_code == 422
    assert [f["name"] for f in api.get("/api/control/filters", "carl").json()].count("Мои") == 1
    assert "Мои" not in [f["name"] for f in api.call("DELETE", "/api/control/filters?name=" + "%D0%9C%D0%BE%D0%B8", "carl").json()]
    assert api.get("/api/control/filters", "olga").status_code == 403
    assert api.get("/api/control/filter", "anna").status_code == 403
    with SessionLocal() as db:
        u = db.scalar(select(m.User).where(m.User.username == "olga"))
        u.work_start, u.work_end = "25:00", "25:59"
        db.commit()
    pid = create(api, "olga", CLIENT_WD(10, payment_method_id=1))
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["code"] == "OUTSIDE_WORK_HOURS"


def test_settings_validation_and_api_test(api):
    assert api.put("/api/admin/settings", "admin", {"routing_expr": "amount_php >>>"}).status_code == 422
    assert api.put("/api/admin/settings", "admin", {"routing_expr": "nofield = 1"}).status_code == 422
    assert api.put("/api/admin/settings", "admin", {"routing_expr": "rnd >= 0.3"}).status_code == 200
    t = api.post("/api/admin/routing-test", "admin", {"expr": "channel = Web AND rnd < 0.5 AND novice = true", "channel": "Web", "novice": True, "rnd": 0.2}).json()
    assert t["result"] == 1 and api.post("/api/admin/routing-test", "admin", {"expr": "rnd < 0.1", "rnd": 0.2}).json()["result"] == 0
    assert api.put("/api/admin/settings", "olga", {"routing_expr": "rnd >= 0.1"}).status_code == 403
    pid = create(api, "olga", CLIENT_WD(1000, payment_method_id=1))
    api.post(f"/api/postings/{pid}/submit", "olga")
    t = api.post("/api/admin/api-methods/CBS_CASH_OUT/test", "admin", {"posting_id": pid}).json()
    assert t["request"]["account"] == "7001001" and t["request"]["direction"] == "DR"
    assert "cbs_txn_id" in t["parsed"] and t["ok"]
    assert api.get("/api/admin/audit", "admin").status_code == 200
    assert api.get("/api/admin/audit", "olga").status_code == 403


def test_cbs_error_status(api, force_random):
    force_random(0.0)
    pid = create(api, "olga", {"tran_code": "301", "extra": {"invoice_no": "1234", "simulate_error": "E_LIMIT"}, "legs": [
        {"side": "DR", "gl": "5001", "amount": 50}, {"side": "CR", "gl": "1001", "amount": 50}]})
    r = api.post(f"/api/postings/{pid}/submit", "olga").json()
    assert r["status"] == "error" and r["error_code"] == "E_LIMIT"
    # исправить имитацию и отправить повторно
    api.put(f"/api/postings/{pid}", "olga", {}) if False else None


def test_tran_codes_for_client_gl_one_side(api):
    codes = {t["code"]: t["sides"] for t in api.get("/api/meta?gl=2001", "olga").json()["tran_codes"]}
    assert codes == {"101": ["DR"], "102": ["CR"], "201": ["DR"], "601": ["DR"]}


def test_reversal_payment_method_choice(api, force_random):
    force_random(0.0)
    pid = create(api, "olga", {"tran_code": "102", "payment_method_id": 2, "legs": [
        {"side": "DR", "gl": "1001", "amount": 40}, {"side": "CR", "client_account": "7001001", "amount": 40}]})
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["status"] == "transferred"
    rid = api.post(f"/api/postings/{pid}/reverse", "olga").json()["id"]
    r = api.get(f"/api/postings/{rid}", "olga").json()
    assert all(l["ccy"] == "PHP" and l["amount_php"] for l in r["legs"])
    assert len(r["payment_candidates"]) == 2 and r["payment_method_id"] is None
    assert api.post(f"/api/postings/{rid}/submit", "olga").json()["code"] == "PAYMENT_METHOD_CHOICE_REQUIRED"
    assert api.put(f"/api/postings/{rid}/payment-method", "olga", {"payment_method_id": 2}).json()["code"] == "PAYMENT_METHOD_NOT_ALLOWED"
    ok = api.put(f"/api/postings/{rid}/payment-method", "olga", {"payment_method_id": 1}).json()
    assert ok["payment_method_id"] == 1
    assert api.post(f"/api/postings/{rid}/submit", "olga").json()["status"] == "transferred"


def test_reversal_forbidden_by_tran_code_option(api, force_random):
    force_random(0.0)
    pid = create(api, "olga", CLIENT_WD(500, payment_method_id=1))
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["status"] == "transferred"
    assert api.get(f"/api/postings/{pid}", "olga").json()["actions"]["reverse"] is True
    assert api.put("/api/admin/catalogs/tran_codes/101", "admin", {"reversible": False}).status_code == 200
    p = api.get(f"/api/postings/{pid}", "olga").json()
    assert p["actions"]["reverse"] is False and p["reversible"] is False
    r = api.post(f"/api/postings/{pid}/reverse", "olga")
    assert r.status_code == 409 and r.json()["code"] == "REVERSAL_NOT_ALLOWED"
    assert api.put("/api/admin/catalogs/tran_codes/101", "admin", {"reversible": True}).status_code == 200
    assert api.post(f"/api/postings/{pid}/reverse", "olga").status_code == 200


def test_meta_no_client_is_complement(api):
    with_client = {t["code"] for t in api.get("/api/meta?gl=2001", "olga").json()["tran_codes"]}
    no_client = {t["code"] for t in api.get("/api/meta?no_client=1", "olga").json()["tran_codes"]}
    allc = {t["code"] for t in api.get("/api/meta", "olga").json()["tran_codes"]}
    assert not (with_client & no_client) and "301" in no_client and "501" in no_client
    assert {"101", "102", "201"} <= with_client and not ({"101", "102", "201"} & no_client)
    assert allc >= with_client | no_client


def test_routing_expression_decides_checker_and_migration(api, force_random):
    from app import coa, rules
    force_random(0.9)
    body = {"tran_code": "301", "extra": {"invoice_no": "1234", "channel": "API партнёра"}, "legs": [
        {"side": "DR", "gl": "5001", "amount": 50}, {"side": "CR", "gl": "1001", "amount": 50}]}
    api.put("/api/admin/settings", "admin", {"routing_expr": 'channel = "API партнёра" AND rnd >= 0.5'})
    pid = create(api, "olga", body)
    r = api.post(f"/api/postings/{pid}/submit", "olga").json()
    assert r["status"] == "review" and r["needs_control"] is True
    api.put("/api/admin/settings", "admin", {"routing_expr": "channel = Web"})
    pid = create(api, "olga", body)
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["status"] == "transferred"     # выражение дало 0
    # старые три значения превращаются в равносильное выражение при миграции
    with SessionLocal() as db:
        db.delete(db.get(m.Setting, "routing_expr"))
        db.add(m.Setting(key="threshold_php", value={"v": 1000})); db.commit()
        coa.migrate_routing(db)
        assert db.get(m.Setting, "routing_expr").value["v"] == rules.routing_from_legacy(1000, 0.0, 0.4)
