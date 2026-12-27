"""История проводок: «только в работе» по умолчанию, свои проводки мейкера и чекера, даты, страницы."""
import datetime as dt
from decimal import Decimal

from app import models as m
from app.db import SessionLocal


def make(n, status, maker="olga", checker=None, approver=None, day=None, purpose="", amount=100, **extra):
    """Проводки прямо в базу: нужны разные статусы и даты."""
    with SessionLocal() as db:
        ids = {u.username: u.id for u in db.query(m.User)}
        rows = [m.Posting(created_at=day or dt.datetime.utcnow(), maker_id=ids[maker], checker_id=ids.get(checker), approver_id=ids.get(approver),
                          tran_code="101", status=status, value_date=dt.date.today(), purpose=purpose, total_php=Decimal(amount), legs=[], extra={}, **extra) for _ in range(n)]
        db.add_all(rows)
        db.commit()
        return [r.id for r in rows]


def ids(api, user, **params):
    r = api.get("/api/postings", user, params=params)
    assert r.status_code == 200, r.text
    return [x["id"] for x in r.json()["rows"]]


def test_default_only_in_work_and_full_history(api):
    work = [make(1, s)[0] for s in (m.PREPARED, m.REVIEW, m.ERROR, m.REJECTED, m.AUTO_REJECTED)]
    done = make(1, m.TRANSFERRED, approver="anna", checker="anna") + make(1, m.REVERSED)
    assert ids(api, "olga") == work[::-1]
    assert ids(api, "olga", only_active=False) == (work + done)[::-1]


def test_checker_sees_checked_in_history_only(api):
    approved = make(1, m.TRANSFERRED, checker="anna", approver="anna")
    rejected = make(1, m.REJECTED, checker="anna")
    waiting = make(1, m.REVIEW, checker="anna")
    make(1, m.TRANSFERRED, checker="boris", approver="boris")
    assert ids(api, "anna") == waiting
    assert ids(api, "anna", only_active=False) == (approved + rejected + waiting)[::-1]
    assert ids(api, "anna", only_active=False, mode="mine") == []
    assert ids(api, "anna", only_active=False, mode="review") == waiting


def test_failed_chain_step_keeps_operation_in_work(api):
    head = make(1, m.TRANSFERRED, checker="anna", approver="anna")[0]
    make(1, m.ERROR, step_no=2, txn_id=head, parent_id=head)
    for user in ("olga", "anna"):
        assert ids(api, user) == [head]
    assert api.get("/api/postings", "olga").json()["rows"][0]["op_status"] == "error"


def test_dates_apply_only_to_full_history(api):
    old = make(1, m.TRANSFERRED, day=dt.datetime(2026, 3, 1, 23, 59))
    new = make(1, m.TRANSFERRED, day=dt.datetime(2026, 3, 2, 0, 0))
    draft = make(1, m.PREPARED, day=dt.datetime(2026, 1, 1))
    assert ids(api, "olga", only_active=False, date_from="2026-03-01", date_to="2026-03-01") == old
    assert ids(api, "olga", only_active=False, date_from="2026-03-02") == new
    assert ids(api, "olga", date_from="2026-03-02") == draft          # «в работе» от дат не зависит
    r = api.get("/api/postings", "olga", params={"only_active": False, "date_from": "2026-03-02", "date_to": "2026-03-01"})
    assert r.status_code == 422


def test_pages_search_and_sort(api):
    made = make(25, m.PREPARED)
    odd = make(1, m.PREPARED, purpose="Аренда офиса", amount=5)
    first = api.get("/api/postings", "olga").json()
    assert (first["total"], len(first["rows"]), first["page_size"]) == (26, 20, 20)
    assert len(ids(api, "olga", page=2)) == 6
    assert api.get("/api/postings", "olga", params={"page": 99}).json()["page"] == 2
    assert ids(api, "olga", q="аренда") == odd
    assert ids(api, "olga", sort="total_php", desc=False)[0] == odd[0]
    assert ids(api, "olga", page_size=100) == (made + odd)[::-1]
