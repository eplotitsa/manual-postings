"""Демо-данные прототипа (вымышленные)."""
import datetime as dt
from decimal import Decimal
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import models as m
from .services import set_setting

CBS_OK = ('{"result": {"txnId": "CBS-{{idempotency_key}}"}, '
          '"error": {"code": "{{coalesce(extra.simulate_error, \'0\')}}", "message": "Имитация ошибки CBS"}}')
RESP_RULES = [{"path": "$.result.txnId", "var": "cbs_txn_id"}, {"path": "$.error.code", "var": "error_code"},
              {"path": "$.error.message", "var": "error_text"}]
ERRORS = [{"code": "0", "action": "success"}, {"code": "E_TIMEOUT", "action": "retry"},
          {"code": "E_LIMIT", "action": "fail"}]
REQ_CLIENT = ('{"account": "{{client_account}}", "direction": "{{client_side}}", "amount": {{amount_php}}, '
              '"valueDate": "{{format_date(value_date, \'yyyy-MM-dd\')}}", "reference": "{{idempotency_key}}", '
              '"purpose": "{{purpose}}", "maker": "{{maker}}", "checker": "{{checker}}", "fields": {{extra.*}}}')
REQ_GL = ('{"debit": "{{debit_gl}}", "credit": "{{credit_gl}}", "amount": {{amount_php}}, '
          '"valueDate": "{{format_date(value_date, \'yyyy-MM-dd\')}}", "reference": "{{idempotency_key}}", '
          '"purpose": "{{purpose}}", "fields": {{extra.*}}}')


def seed(db: Session):
    if db.scalar(select(m.User)):
        return
    today = dt.date.today()
    db.add_all([m.Currency(code="PHP", iso_numeric="608", name="Philippine peso"),
                m.Currency(code="USD", iso_numeric="840", name="US dollar")])
    # курс USD есть только на дату 10 дней назад: проверка правила «предыдущая дата»
    db.add(m.Rate(rate_date=today - dt.timedelta(days=10), currency="USD", buy=Decimal(60), sell=Decimal(61), cross=Decimal("60.25")))
    db.add_all([
        m.Account(number="1001", name="Касса PHP", is_client=False, currency="PHP", parent="1000", account_type="Asset"),
        m.Account(number="1002", name="Касса USD", is_client=False, currency="USD", parent="1000", account_type="Asset"),
        m.Account(number="2001", name="Текущие счета клиентов", is_client=True, currency="PHP", parent="2010", account_type="Liability"),
        m.Account(number="2002", name="Сберегательные счета клиентов", is_client=True, currency="PHP", parent="2010", account_type="Liability"),
        m.Account(number="3001", name="Расчёты с платёжной системой", is_client=False, currency="PHP", parent="1535", account_type="Asset"),
        m.Account(number="4001", name="Доход от комиссий", is_client=False, currency="PHP", parent="4015", account_type="Income"),
        m.Account(number="5001", name="Операционные расходы", is_client=False, currency="PHP", parent="4295", account_type="Expense"),
    ])
    f_ticket = m.FieldDef(name="ticket", label="Номер заявки (Jira)", mask="ABC-123", regex=r"[A-Z]+-\d+")
    f_sim = m.FieldDef(name="simulate_error", label="Имитация ошибки CBS (демо)", mask="E_LIMIT или E_TIMEOUT", regex=r"(E_LIMIT|E_TIMEOUT)?")
    f_inv = m.FieldDef(name="invoice_no", label="Номер счёта поставщика", mask="4-10 цифр", regex=r"\d{4,10}")
    db.add_all([f_ticket, f_sim, f_inv]); db.flush()
    fs1 = m.FieldSet(id=1, name="Комиссия", items=[m.FieldSetItem(field_id=f_ticket.id, mode="optional", sort=0), m.FieldSetItem(field_id=f_sim.id, mode="optional", sort=1)])
    fs2 = m.FieldSet(id=2, name="Операционные расходы", items=[m.FieldSetItem(field_id=f_inv.id, mode="required", sort=0), m.FieldSetItem(field_id=f_sim.id, mode="optional", sort=1)])
    db.add_all([fs1, fs2])
    db.add_all([
        m.TranCode(code="101", description="Снятие наличных со счёта клиента", dr_rule="2001,2002", cr_rule="1001"),
        m.TranCode(code="102", description="Внесение наличных на счёт клиента", dr_rule="1001", cr_rule="2001,2002"),
        m.TranCode(code="201", description="Комиссия со счёта клиента", field_set_id=1, dr_rule="2001,2002", cr_rule="4001"),
        m.TranCode(code="301", description="Операционные расходы", field_set_id=2, dr_rule="5001", cr_rule="1001"),
        m.TranCode(code="401", description="Покупка USD за наличные", dr_rule="1002", cr_rule="1001"),
        m.TranCode(code="601", description="Снятие наличных с комиссией (цепочка из двух проводок)", dr_rule="2001,2002", cr_rule="1001"),
        m.TranCode(code="501", description="Ручная проводка по GL (многоплечевая)", dr_rule="re:[1-5]00[1-9]", cr_rule="re:[1-5]00[1-9]"),
    ])
    db.add_all([
        m.PaymentMethod(id=1, name="Выдача наличных", description="Списание со счёта клиента, выдача в кассе",
                        dr_gls=["2001", "2002"], cr_gls=["1001"], api_method_id="CBS_CASH_OUT"),
        m.PaymentMethod(id=2, name="Внесение наличных", description="Зачисление на счёт клиента",
                        dr_gls=["1001"], cr_gls=["2001", "2002"], api_method_id="CBS_CASH_IN"),
        m.PaymentMethod(id=3, name="Списание комиссии", description="Комиссия со счёта клиента",
                        dr_gls=["2001", "2002"], cr_gls=["4001"], api_method_id="CBS_FEE"),
        m.PaymentMethod(id=5, name="Возврат комиссии", description="Реверсал комиссии: возврат на счёт клиента",
                        dr_gls=["4001"], cr_gls=["2001", "2002"], api_method_id="CBS_FEE"),
        m.PaymentMethod(id=4, name="Выдача через платёжную систему", description="Списание со счёта клиента, расчёт через 3001/1001",
                        dr_gls=["2001", "2002"], cr_gls=["1001", "3001"], api_method_id="CBS_CASH_OUT"),
    ])
    for mid, name, tmpl in [("CBS_CASH_OUT", "Выдача наличных (клиентский счёт)", REQ_CLIENT),
                            ("CBS_CASH_IN", "Внесение наличных (клиентский счёт)", REQ_CLIENT),
                            ("CBS_FEE", "Списание комиссии (клиентский счёт)", REQ_CLIENT),
                            ("CBS_POST_GL", "Проводка по GL (без клиента)", REQ_GL)]:
        db.add(m.ApiMethod(id=mid, name=name, request_template=tmpl, response_rules=RESP_RULES, error_table=ERRORS,
                           stub_response=CBS_OK, mode="stub", retries=2))
    db.add_all([
        m.Client(id=1, name="Maria Santos"), m.Client(id=2, name="Juan dela Cruz"), m.Client(id=3, name="ABC Trading Inc.")])
    db.add_all([
        m.ClientAccount(number="7001001", client_id=1, account_type="current", gl="2001"),
        m.ClientAccount(number="7001002", client_id=1, account_type="savings", gl="2002"),
        m.ClientAccount(number="7002001", client_id=2, account_type="current", gl="2001"),
        m.ClientAccount(number="7003001", client_id=3, account_type="current", gl="2001"),
    ])
    all_tc = ["101", "102", "201", "301", "401", "501", "601"]
    all_acc = ["1*", "2*", "3*", "4*", "5*"]
    mgr = dict(account_rules=all_acc, tran_codes=all_tc)
    db.add_all([
        m.User(username="igor", full_name="Igor (мейкер, новичок)", department="Manila Central", role="maker",
               limit_php=1000000, novice_until=today + dt.timedelta(days=20), **mgr),
        m.User(username="olga", full_name="Olga (мейкер, опытная)", department="Manila Central", role="maker",
               limit_php=300000, **mgr),
        m.User(username="timur", full_name="Timur (мейкер, force + спец. разрешение)", department="Manila Central", role="maker",
               limit_php=10000, force_posting=True, special_permissions=["client_gl_without_account"], **mgr),
        m.User(username="anna", full_name="Anna (чекер)", department="Manila Central", role="checker",
               controlled_departments=["Cebu"], **mgr),
        m.User(username="boris", full_name="Boris (чекер)", department="Manila Central", role="checker", **mgr),
        m.User(username="vera", full_name="Vera (мейкер и чекер, Cebu)", department="Cebu", role="both",
               controlled_departments=["Manila Central"], limit_php=500000, **mgr),
        m.User(username="carl", full_name="Carl (контролёр)", department="Manila Central", role="controller"),
        m.User(username="admin", full_name="Admin (администратор)", department="Manila Central", role="admin",
               admin_rights=["users", "trancodes", "accounts", "rates", "payment_methods_api", "control_settings", "special_permissions"],
               limit_php=0),
    ])
    set_setting(db, "control_filter:carl", "")
    set_setting(db, "control_filters:carl", [{"name": "Крупные суммы", "q": "amount_php >= 250000"}, {"name": "На проверке", "q": "status = review"},
                                             {"name": "Ошибки и отклонённые", "q": "status IN (error, rejected, auto_rejected)"}])
    set_setting(db, "default_api_method", "CBS_POST_GL")
    # демо-цепочка: платёж с удержанием комиссии — две проводки под одним ID операции (шаг 1 — сам код 601, шаг 2 — комиссия, код 201)
    db.add(m.TranLink(parent_code="601", child_code="201", name="Комиссия", reverse_with=True, active=True))
    db.commit()
