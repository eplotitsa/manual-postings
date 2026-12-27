import httpx
from types import SimpleNamespace as NS
from app import registry as g

VARS = {"client_account": "7001", "amount_php": 1500.5, "purpose": 'Оплата "услуг"', "idempotency_key": "k1",
        "value_date": "2026-02-21", "extra.ticket": "JIRA-1", "extra.note": "x"}


def method(**kw):
    base = dict(
        mode="stub", url="http://cbs/x", http_method="POST", retries=2,
        request_template='{"account": "{{client_account}}", "amount": {{amount_php}}, "purpose": "{{purpose}}",'
                         ' "valueDate": "{{format_date(value_date, \'yyyy-MM-dd\')}}", "ref": "{{idempotency_key}}",'
                         ' "fields": {{extra.*}}}',
        response_rules=[{"path": "$.result.txnId", "var": "cbs_txn_id"}, {"path": "$.error.code", "var": "error_code"},
                        {"path": "$.error.message", "var": "error_text"}],
        error_table=[{"code": "0", "action": "success"}, {"code": "E_TIMEOUT", "action": "retry"},
                     {"code": "E_LIMIT", "action": "fail"}],
        stub_response='{"result": {"txnId": "CBS-{{idempotency_key}}"}}')
    base.update(kw)
    return NS(**base)


def test_render_types_and_escaping():
    req = g.render_template(method().request_template, VARS)
    assert req["amount"] == 1500.5            # число без кавычек
    assert req["account"] == "7001"           # строка
    assert req["purpose"] == 'Оплата "услуг"'  # экранирование
    assert req["valueDate"] == "2026-02-21"
    assert req["fields"] == {"ticket": "JIRA-1", "note": "x"}


def test_unknown_variable_is_error():
    import pytest
    with pytest.raises(g.TemplateError):
        g.render_template('{"a": "{{nope}}"}', VARS)


def test_stub_success():
    res = g.call_method(method(), VARS)
    assert res.ok and res.variables["cbs_txn_id"] == "CBS-k1" and res.attempts == 1


def test_live_retry_then_success_same_key():
    seen = []

    def handler(request):
        seen.append(request.read())
        if len(seen) < 3:
            return httpx.Response(200, json={"error": {"code": "E_TIMEOUT", "message": "t"}})
        return httpx.Response(200, json={"result": {"txnId": "T9"}})
    res = g.call_method(method(mode="live"), VARS, transport=httpx.MockTransport(handler))
    assert res.ok and res.attempts == 3 and res.variables["cbs_txn_id"] == "T9"
    assert all(b"k1" in s for s in seen)   # один idempotency_key во всех повторах


def test_live_fail_no_retry():
    def handler(request):
        return httpx.Response(200, json={"error": {"code": "E_LIMIT", "message": "limit"}})
    res = g.call_method(method(mode="live"), VARS, transport=httpx.MockTransport(handler))
    assert not res.ok and res.attempts == 1 and res.error_code == "E_LIMIT"
