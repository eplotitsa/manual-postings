"""Запреты по клиентским счетам и переписка по обычным проводкам."""

LEGS = lambda side, amt=100: [{"side": side, "client_account": "7002001", "amount": amt},
                              {"side": "CR" if side == "DR" else "DR", "gl": "1001", "amount": amt}]
WD = {"tran_code": "101", "purpose": "Снятие", "legs": LEGS("DR"), "payment_method_id": 1}
DEP = {"tran_code": "102", "purpose": "Взнос", "legs": LEGS("CR")}


def restrict(api, code):
    r = api.put("/api/admin/catalogs/client_accounts/7002001", "admin", {"restriction": code})
    assert r.status_code == 200, r.text
    assert r.json()["restriction"] == code


def send(api, user, body):
    p = api.post("/api/postings", user, body)
    assert p.status_code == 200, p.text
    return p.json()["id"], api.post(f"/api/postings/{p.json()['id']}/submit", user)


def test_each_status_blocks_its_side_only(api, force_random):
    force_random(0.9)
    for code, dr_ok, cr_ok in [("debit_block", False, True), ("credit_block", True, False), ("arrest", False, False), ("", True, True)]:
        restrict(api, code)
        for body, ok in ((WD, dr_ok), (DEP, cr_ok)):
            _, r = send(api, "olga", body)
            assert (r.status_code == 200) is ok, (code, body["tran_code"], r.text)
            if not ok:
                assert r.json()["code"] == "ACCOUNT_RESTRICTED"


def test_force_without_right_does_not_bypass(api, force_random):
    restrict(api, "arrest")
    _, r = send(api, "olga", {**WD, "force": True})
    assert r.status_code == 403 and r.json()["code"] == "FORCE_NOT_ALLOWED"


def test_force_posting_goes_to_checker_with_marked_lines(api, force_random):
    force_random(0.0)                                       # без force проводка ушла бы мимо контроля
    restrict(api, "arrest")
    _, r = send(api, "timur", WD)                           # право есть, но force не включён
    assert r.json()["code"] == "ACCOUNT_RESTRICTED"
    pid, r = send(api, "timur", {**WD, "force": True})
    p = r.json()
    assert p["status"] == "review" and p["restricted"] and p["legs"][0]["restriction"] == "arrest" and "restriction" not in p["legs"][1]
    assert any("Обход запрета" in t["detail"] for t in api.get("/api/tasks", "anna").json())
    assert [x["id"] for x in api.get("/api/control/search?q=restricted = true", "carl").json()] == [pid]
    api.post(f"/api/postings/{pid}/open", "anna")
    r = api.post(f"/api/postings/{pid}/approve", "anna")
    assert r.status_code == 200 and r.json()["status"] == "transferred"
    restrict(api, "")                                       # запрет сняли: отметка на проведённой строке остаётся
    assert api.get(f"/api/postings/{pid}", "carl").json()["legs"][0]["restriction"] == "arrest"


def test_restriction_set_after_submit_blocks_approval(api, force_random):
    force_random(0.9)
    pid, r = send(api, "olga", WD)
    assert r.json()["status"] == "review" and not r.json()["restricted"]
    restrict(api, "arrest")
    api.post(f"/api/postings/{pid}/open", "anna")
    assert api.get(f"/api/postings/{pid}", "anna").json()["restricted"]
    r = api.post(f"/api/postings/{pid}/approve", "anna")
    assert r.status_code == 409 and r.json()["code"] == "ACCOUNT_RESTRICTED"
    assert api.get(f"/api/postings/{pid}", "anna").json()["status"] == "review"


def test_reversal_can_be_sent_with_force_from_card(api, force_random):
    force_random(0.0)
    pid, r = send(api, "timur", DEP)
    assert r.json()["status"] == "transferred", r.text
    restrict(api, "arrest")
    rid = api.post(f"/api/postings/{pid}/reverse", "timur").json()["id"]
    assert api.post(f"/api/postings/{rid}/submit", "timur").status_code == 422
    r = api.post(f"/api/postings/{rid}/submit", "timur", {"force": True})
    if r.json().get("code") == "PAYMENT_METHOD_CHOICE_REQUIRED":
        api.put(f"/api/postings/{rid}/payment-method", "timur", {"payment_method_id": r.json()["candidates"][0]["id"]})
        r = api.post(f"/api/postings/{rid}/submit", "timur", {"force": True})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "review" and r.json()["restricted"]


def test_chat_between_maker_and_checker(api, force_random):
    force_random(0.9)
    pid, _ = send(api, "olga", WD)
    url = f"/api/postings/{pid}/comments"
    assert api.post(url, "anna", {"text": "?"}).status_code == 403        # чекер ещё не открыл проводку
    api.post(f"/api/postings/{pid}/open", "anna")
    assert api.post(url, "boris", {"text": "?"}).status_code == 403
    assert api.post(url, "anna", {"text": "Чем подтверждается сумма?"}).status_code == 200
    task = [t for t in api.get("/api/tasks", "olga").json() if t["kind"] == "posting_message"]
    assert task and "anna" in task[0]["title"]
    assert api.get(f"/api/postings/{pid}", "olga").json()["comments"][0]["role"] == "чекер"
    assert not [t for t in api.get("/api/tasks", "olga").json() if t["kind"] == "posting_message"]      # прочитано
    assert api.post(url, "olga", {"text": "Заявлением клиента"}).status_code == 200
    assert [t for t in api.get("/api/tasks", "anna").json() if t["kind"] == "posting_message"]
    assert api.get(f"/api/postings/{pid}", "boris").json()["comments"] == []
    assert len(api.get(f"/api/postings/{pid}", "carl").json()["comments"]) == 2
    r = api.post(f"/api/postings/{pid}/reject", "anna", {"comment": ""})    # причина — своё последнее сообщение
    assert r.status_code == 200 and r.json()["comment"] == "Чем подтверждается сумма?"
    assert r.json()["comments"][0]["kind"] == "reject"
    # после исправления разговор продолжается; старое сообщение причиной нового отклонения не становится
    assert api.put(f"/api/postings/{pid}", "olga", {"purpose": "Снятие по заявлению"}).status_code == 200
    assert api.post(f"/api/postings/{pid}/submit", "olga").json()["status"] == "review"
    api.post(f"/api/postings/{pid}/open", "anna")
    assert api.post(f"/api/postings/{pid}/reject", "anna", {"comment": ""}).json()["code"] == "COMMENT_REQUIRED"
    assert len(api.get(f"/api/postings/{pid}", "anna").json()["comments"]) == 2


def test_old_database_gets_restriction_column(api):
    from sqlalchemy import inspect, text
    from app import coa
    from app.db import engine
    with engine.begin() as cx:
        cx.execute(text("ALTER TABLE client_accounts DROP COLUMN restriction"))
    coa.migrate()
    assert "restriction" in {c["name"] for c in inspect(engine).get_columns("client_accounts")}
