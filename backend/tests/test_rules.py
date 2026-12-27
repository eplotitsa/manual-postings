import datetime as dt
from decimal import Decimal
import pytest
from app import rules as r


def test_patterns():
    assert r.pattern_matches("1001", "1001")
    assert not r.pattern_matches("1001", "10010")
    assert r.pattern_matches("20*", "2045")
    assert r.pattern_matches("20??", "2045")
    assert not r.pattern_matches("20??", "20456")
    assert r.pattern_matches("re:2[0-9]{3}", "2999")
    assert not r.pattern_matches("re:2[0-9]{3}", "3999")
    assert r.rule_matches("1001, 2*", "2500")


def test_find_rate_previous_dates():
    rates = {dt.date(2026, 2, 20): Decimal("60.25")}
    assert r.find_rate(rates, dt.date(2026, 2, 21)) == Decimal("60.25")
    assert r.find_rate(rates, dt.date(2026, 2, 25)) == Decimal("60.25")
    with pytest.raises(r.RateNotFound):
        r.find_rate(rates, dt.date(2026, 2, 19), max_back_days=30)


def test_routing_legacy_expression_reproduces_old_scale():
    # пример из спецификации: новичок 0.2, общее 0.4, случайное 0.3 -> контроль у новичка, у опытного без контроля
    expr = r.routing_from_legacy(500000, 0.2, 0.4)
    ctx = lambda **kw: {"amount_php": Decimal(100), "novice": False, "rnd": 0.3, **kw}
    assert r.routes_to_checker(expr, ctx(novice=True)) is True
    assert r.routes_to_checker(expr, ctx()) is False
    assert r.routes_to_checker(r.routing_from_legacy(500000, 0.0, 0.4), ctx(novice=True, rnd=0.0)) is True      # 0 = всегда
    assert r.routes_to_checker(expr, ctx(amount_php=Decimal(500000), rnd=0.0)) is True                          # выше порога всегда
    assert r.routes_to_checker("", ctx()) is True                                                               # пустое выражение: всегда к чекеру
    assert r.routes_to_checker("channel = Web AND rnd < 0.5", ctx(channel="Web")) is True
    with pytest.raises(r.FilterError):
        r.check_routing_syntax("nofield = 1")


def test_filter_jql():
    ctx = {"amount_php": Decimal("600000"), "tran_code": "101", "maker": "igor", "department": "Retail",
           "debit_gl": ["1001"], "credit_gl": ["2001", "2002"], "currency": "PHP", "force": False}
    assert r.eval_filter("amount_php > 500000 AND tran_code IN (101, 102)", ctx)
    assert not r.eval_filter("amount_php > 700000 OR tran_code = 999", ctx)
    assert r.eval_filter("credit_gl = 2002", ctx)            # список: любой элемент
    assert r.eval_filter("department ~ 'Ret*'", ctx)
    assert r.eval_filter("tran_code NOT IN (1, 2) AND (maker = 'igor' OR maker = 'x')", ctx)
    assert not r.eval_filter("", ctx)
    with pytest.raises(r.FilterError):
        r.eval_filter("unknown_field > 1", ctx)
    with pytest.raises(r.FilterError):
        r.eval_filter("amount_php >>> 1", ctx)
