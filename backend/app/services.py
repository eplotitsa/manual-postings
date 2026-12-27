"""Бизнес-логика: проводки, контроль, очередь, реверсал, отправка в CBS."""
from __future__ import annotations
import copy
import datetime as dt
import random
import uuid
from decimal import Decimal, InvalidOperation

from sqlalchemy import select, or_
from sqlalchemy.orm import Session

from . import models as m
from . import registry, rules


class DomainError(Exception):
    def __init__(self, code: str, message: str, status: int = 422, extra: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.status, self.extra = code, message, status, extra or {}


# ---------------------------------------------------------------- вспомогательное
def get_setting(db: Session, key: str, default=None):
    s = db.get(m.Setting, key)
    return s.value.get("v") if s else default


def set_setting(db: Session, key: str, value):
    s = db.get(m.Setting, key)
    if s: s.value = {"v": value}
    else: db.add(m.Setting(key=key, value={"v": value}))


def audit(db: Session, user: str, action: str, obj: str = "", before=None, after=None):
    db.add(m.Audit(ts=dt.datetime.utcnow(), user=user, action=action, obj=obj, before=before, after=after))


def is_novice(user: m.User, today: dt.date | None = None) -> bool:
    today = today or dt.date.today()
    return bool(user.novice_until and user.novice_until >= today)


def user_in_work_hours(user: m.User, now_utc: dt.datetime | None = None) -> bool:
    t = rules.manila_now(now_utc).strftime("%H:%M")
    return user.work_start <= t <= user.work_end


def rates_for(db: Session, ccy: str) -> dict[dt.date, Decimal]:
    return {r.rate_date: Decimal(r.cross) for r in db.scalars(select(m.Rate).where(m.Rate.currency == ccy))}


def to_php(db: Session, amount: Decimal, ccy: str, on: dt.date) -> Decimal:
    if ccy == "PHP":
        return rules.q2(amount)
    try:
        return rules.q2(Decimal(amount) * rules.find_rate(rates_for(db, ccy), on))
    except rules.RateNotFound as e:
        raise DomainError("RATE_NOT_FOUND", f"{ccy}: {e}")


def client_gls(db: Session) -> list[str]:
    cached = db.info.get("client_gls")       # батч проверяет тысячи операций: список клиентских GL берётся один раз
    if cached is not None:
        return cached
    return [a.number for a in db.scalars(select(m.Account).where(m.Account.is_client == True))]  # noqa: E712


# ---------------------------------------------------------------- запреты по клиентским счетам
RESTRICTIONS = {"debit_block": "Запрет дебета", "credit_block": "Запрет кредита", "arrest": "Арест счёта (запрет всех операций)"}
BLOCKING = {"DR": ("debit_block", "arrest"), "CR": ("credit_block", "arrest")}


def leg_violation(db: Session, leg: dict) -> str:
    """Код статуса клиентского счёта, запрещающего это плечо, или пустая строка."""
    acc = db.get(m.ClientAccount, leg["client_account"]) if leg.get("client_account") else None
    code = (acc.restriction or "") if acc else ""
    return code if code in BLOCKING.get(leg.get("side"), ()) else ""


def shown_restriction(db: Session, p: m.Posting, leg: dict) -> str:
    """Что подсвечивать у строки: пока проводка не отправлена — текущий статус счёта; дальше — отметка, поставленная при отправке."""
    if p.status in (m.PREPARED, m.REJECTED, m.AUTO_REJECTED):
        return leg_violation(db, leg)
    if p.status in (m.REVIEW, m.ERROR):
        return leg_violation(db, leg) or leg.get("restriction", "")
    return leg.get("restriction", "")


def is_restricted(db: Session, p: m.Posting, steps: list[m.Posting]) -> bool:
    return any(shown_restriction(db, x, l) for x in [p] + steps for l in x.legs or [])


def restriction_text(leg: dict, code: str) -> str:
    return f"счёт {leg.get('client_account')}: {RESTRICTIONS[code].lower()}, {'дебет' if leg['side'] == 'DR' else 'кредит'} запрещён"


def apply_restrictions(db: Session, p: m.Posting, user: m.User) -> None:
    """Проверка на стороне мейкера. С force posting запрет обходится, а строка помечается для чекера и контролёра."""
    legs, hits = copy.deepcopy(p.legs), []
    for leg in legs:
        leg.pop("restriction", None)
        code = leg_violation(db, leg)
        if code:
            leg["restriction"] = code
            hits.append(restriction_text(leg, code))
    p.legs = legs
    if hits and not (p.force and user.force_posting):
        hint = " Чтобы провести в обход запрета, включите Force posting: проводка уйдёт чекеру." if user.force_posting else " Обойти запрет может только мейкер с правом force posting."
        raise DomainError("ACCOUNT_RESTRICTED", "; ".join(hits).capitalize() + "." + hint)


def check_restrictions_before_execute(db: Session, postings: list[m.Posting]) -> None:
    """Статус мог появиться после отправки: без force posting такая проводка в АБС не уходит."""
    for x in postings:
        if x.status == m.TRANSFERRED or x.force:
            continue
        for leg in x.legs:
            code = leg_violation(db, leg)
            if code:
                raise DomainError("ACCOUNT_RESTRICTED", f"Проводка №{x.id}: {restriction_text(leg, code)} (статус установлен после отправки). Отклоните операцию или дождитесь снятия запрета.", 409)


# ---------------------------------------------------------------- проверка и расчёт проводки
def prepare_legs(db: Session, p: m.Posting) -> None:
    """Нормализует плечи: валюта счёта, GL клиентского счёта, суммы в PHP, баланс."""
    if not p.legs:
        raise DomainError("NO_LEGS", "В проводке нет плеч")
    c_gls = set(client_gls(db))
    deb = cred = Decimal(0)
    legs = []
    for leg in copy.deepcopy(p.legs):     # копия: иначе SQLAlchemy не заметит изменения JSON
        side = leg.get("side")
        if side not in ("DR", "CR"):
            raise DomainError("BAD_LEG", "Плечо должно быть DR или CR")
        ca = leg.get("client_account")
        if ca:
            acc = db.get(m.ClientAccount, ca)
            if not acc:
                raise DomainError("CLIENT_ACCOUNT_NOT_FOUND", f"Клиентский счёт {ca} не найден")
            leg["gl"] = acc.gl        # GL клиентского счёта подставляется и не редактируется
        gl = db.get(m.Account, leg.get("gl"))
        if not gl:
            raise DomainError("ACCOUNT_NOT_FOUND", f"Счёт {leg.get('gl')} не найден в плане счетов")
        if gl.hierarchy != "detail":
            raise DomainError("HEADER_ACCOUNT", f"Счёт {gl.number} — группировочный (header), проводки делаются только по лицевым счетам")
        raw = str(leg.get("amount") if leg.get("amount") is not None else "").strip().replace(" ", "").replace(",", ".")
        where = f"{'дебета' if side == 'DR' else 'кредита'} (счёт {leg.get('client_account') or leg.get('gl')})"
        if raw == "":
            raise DomainError("BAD_AMOUNT", f"Не указана сумма для {where}")
        try:
            amount = Decimal(raw)
        except InvalidOperation:
            raise DomainError("BAD_AMOUNT", f"Сумма «{leg.get('amount')}» для {where} не является числом")
        if not amount.is_finite() or amount <= 0:
            raise DomainError("BAD_AMOUNT", f"Сумма для {where} должна быть положительным числом")
        leg["ccy"] = gl.currency
        leg["amount"] = str(amount)
        leg["amount_php"] = str(to_php(db, amount, gl.currency, p.value_date))
        leg["is_client_gl"] = gl.number in c_gls
        leg.pop("restriction", None)
        legs.append(leg)
        if side == "DR": deb += Decimal(leg["amount_php"])
        else: cred += Decimal(leg["amount_php"])
    if abs(deb - cred) > Decimal("0.01"):
        raise DomainError("NOT_BALANCED", f"Проводка не сбалансирована: дебет {deb} ≠ кредит {cred} (PHP)")
    p.legs = legs
    p.total_php = rules.q2(cred)       # лимит считается как сумма кредитов


def check_tran_code_rules(db: Session, p: m.Posting) -> m.TranCode:
    tc = db.get(m.TranCode, p.tran_code)
    if not tc:
        raise DomainError("TRAN_CODE_NOT_FOUND", f"Tran code {p.tran_code} не найден")
    for leg in p.legs:
        rule = tc.dr_rule if leg["side"] == "DR" else tc.cr_rule
        if not rules.rule_matches(rule, leg["gl"]):
            raise DomainError("ACCOUNT_NOT_ALLOWED",
                              f"Счёт {leg['gl']} не допускается правилом tran-кода {tc.code} ({leg['side']}: {rule})")
    return tc


def check_user_rights(p: m.Posting, user: m.User, as_checker: bool = False) -> None:
    if p.chain_code and p.chain_code not in (user.tran_codes or []):
        raise DomainError("TRAN_CODE_NOT_ALLOWED", f"У пользователя нет доступа к tran-коду {p.chain_code}", 403)
    if p.tran_code not in (user.tran_codes or []):
        raise DomainError("TRAN_CODE_NOT_ALLOWED", f"У пользователя нет доступа к tran-коду {p.tran_code}", 403)
    for leg in p.legs:
        if not rules.any_pattern_matches(user.account_rules or [], leg["gl"]):
            raise DomainError("ACCOUNT_NOT_ALLOWED_FOR_USER", f"Нет права на счёт {leg['gl']}", 403)
    needs_special = any(l.get("is_client_gl") and not l.get("client_account") for l in p.legs)
    if needs_special and "client_gl_without_account" not in (user.special_permissions or []):
        raise DomainError("SPECIAL_PERMISSION_REQUIRED",
                          "Клиентский GL без клиентского счёта: нужно специальное разрешение", 403)


def match_payment_methods(db: Session, legs: list[dict]) -> list[m.PaymentMethod]:
    """Метод подходит, если все дебеты входят в его DR-список, а все кредиты в CR-список."""
    out = []
    for pm in db.scalars(select(m.PaymentMethod)):
        if all(rules.any_pattern_matches(pm.dr_gls if l["side"] == "DR" else pm.cr_gls, l["gl"]) for l in legs):
            out.append(pm)
    return out


def resolve_payment_method(db: Session, p: m.Posting) -> None:
    if not any(l.get("is_client_gl") for l in p.legs):
        p.payment_method_id = None   # без клиентских GL платёжных методов не бывает
        return
    if all(l.get("is_client_gl") and not l.get("client_account") for l in p.legs if l.get("is_client_gl")) and \
            not any(l.get("client_account") for l in p.legs):
        # клиентский GL без клиентского счёта (по спец. разрешению): метода нет
        p.payment_method_id = None
        return
    cands = match_payment_methods(db, p.legs)
    if not cands:
        raise DomainError("PAYMENT_METHOD_NOT_FOUND",
                          "Платёжный метод для этой проводки не найден (клиентские счета участвуют)")
    if len(cands) == 1:
        p.payment_method_id = cands[0].id
        return
    ids = [c.id for c in cands]
    if p.payment_method_id not in ids:
        raise DomainError("PAYMENT_METHOD_CHOICE_REQUIRED", "Выберите платёжный метод",
                          extra={"candidates": [{"id": c.id, "name": c.name} for c in cands]})


def validate_extra(db: Session, p: m.Posting) -> None:
    import re
    tc = db.get(m.TranCode, p.chain_code or p.tran_code)
    if not tc or not tc.field_set_id:
        return
    fs = db.get(m.FieldSet, tc.field_set_id)
    for it in fs.items:
        f = it.field
        if it.mode == "display":
            continue
        if p.batch_id and f.name == "channel":
            continue                    # канал проводки из батча ставит система (Batch), даже если в списке вариантов поля его нет
        v = (p.extra or {}).get(f.name, "")
        if it.mode == "required" and v in ("", None):
            raise DomainError("FIELD_REQUIRED", f"Поле «{f.label}» обязательно")
        if v and f.ftype in ("date", "datetime"):
            try: (dt.date if f.ftype == "date" else dt.datetime).fromisoformat(str(v))
            except ValueError:
                raise DomainError("FIELD_INVALID", f"Поле «{f.label}»: введите {'дату' if f.ftype == 'date' else 'дату и время'} в формате {'ГГГГ-ММ-ДД' if f.ftype == 'date' else 'ГГГГ-ММ-ДД ЧЧ:ММ'}")
        elif v and f.ftype == "list" and v not in (f.options or []):
            raise DomainError("FIELD_INVALID", f"Поле «{f.label}»: выберите значение из списка ({', '.join(f.options or [])})")
        if v and f.regex and f.ftype in (None, "", "string") and not re.fullmatch(f.regex, str(v)):
            raise DomainError("FIELD_INVALID", f"Поле «{f.label}»: значение не соответствует формату {f.mask or f.regex}")


# ---------------------------------------------------------------- создание и правка
def check_leg_amounts(legs: list[dict]):
    """Черновик с пустой или нечисловой суммой не сохраняем: иначе в очереди появляются «пустые» проводки."""
    for leg in legs or []:
        raw = str(leg.get("amount") if leg.get("amount") is not None else "").strip().replace(" ", "").replace(",", ".")
        where = f"{'дебета' if leg.get('side') == 'DR' else 'кредита'} (счёт {leg.get('client_account') or leg.get('gl') or 'не выбран'})"
        try:
            ok = raw != "" and Decimal(raw).is_finite() and Decimal(raw) > 0
        except InvalidOperation:
            ok = False
        if not ok:
            raise DomainError("BAD_AMOUNT", f"Не указана корректная сумма для {where}: введите положительное число. Проводка не сохранена")


def build_operation(db: Session, user: m.User, data: dict) -> tuple[m.Posting, list[m.Posting]]:
    """Собирает операцию (головная проводка и шаги цепочки) без записи в базу: используется и при создании, и при проверке батча.
    data может содержать idempotency_key и batch_id (проводки из батча)."""
    if not user.is_maker:
        raise DomainError("NOT_MAKER", "Создавать проводки может только мейкер", 403)
    check_leg_amounts(data.get("legs", []))
    chain_code = data["tran_code"]
    tc0 = db.get(m.TranCode, chain_code)
    defs = links_for(db, chain_code)
    composite = bool(tc0 and tc0.composite)
    head_code = chain_code
    if composite:          # чистая цепочка: своей проводки нет, первая проводка — шаг 1 из существующих кодов
        if not defs:
            raise DomainError("CHAIN_EMPTY", f"У tran-кода {chain_code} (чистая цепочка) нет ни одного шага: добавьте шаги в справочнике", 422)
        head_code, defs = defs[0].child_code, defs[1:]
    steps_in = data.get("steps") or []
    if defs and len(steps_in) != len(defs):
        raise DomainError("STEPS_MISMATCH", f"Tran-код {chain_code} — цепочка из {len(defs) + 1} проводок ("
                          + (f"шаг 1 — {head_code}, далее: " if composite else "шаг 1 — сам код, далее: ")
                          + ", ".join(f"{d.child_code}" for d in defs) + f"); передано проводок: {len(steps_in) + 1}", 422)
    if steps_in and not defs:
        raise DomainError("STEPS_NOT_EXPECTED", f"У tran-кода {data['tran_code']} нет цепочки: дополнительные проводки передавать не нужно", 422)
    for st in steps_in:
        check_leg_amounts(st.get("legs", []))
    key = data.get("idempotency_key") or uuid.uuid4().hex
    p = m.Posting(created_at=dt.datetime.utcnow(), maker_id=user.id, tran_code=head_code, chain_code=chain_code if composite else None,
                  purpose=data.get("purpose", ""), value_date=dt.date.fromisoformat(data["value_date"]) if data.get("value_date") else dt.date.today(),
                  legs=data.get("legs", []), extra=data.get("extra", {}), payment_method_id=data.get("payment_method_id"),
                  force=bool(data.get("force")), department=user.department, status=m.PREPARED,
                  idempotency_key=key, step_no=1, batch_id=data.get("batch_id"))
    steps = []
    for i, (d, st) in enumerate(zip(defs, steps_in)):
        if st.get("tran_code") and st["tran_code"] != d.child_code:
            raise DomainError("STEP_TRAN_CODE_MISMATCH", f"Шаг {i + 2} цепочки {chain_code} должен быть tran-кодом {d.child_code}, передан {st['tran_code']}", 422)
        steps.append(m.Posting(created_at=p.created_at, maker_id=user.id, tran_code=d.child_code, purpose=st.get("purpose") or p.purpose, value_date=p.value_date,
                               legs=st.get("legs", []), extra=dict(p.extra or {}), payment_method_id=st.get("payment_method_id"), force=p.force,
                               department=user.department, status=m.PREPARED, idempotency_key=(key + f":{i + 2}") if data.get("idempotency_key") else uuid.uuid4().hex,
                               link_id=d.id, step_no=i + 2, batch_id=data.get("batch_id")))
    return p, steps


def persist_operation(db: Session, p: m.Posting, steps: list[m.Posting]) -> None:
    db.add(p)
    db.flush()
    p.txn_id = p.id
    for c in steps:
        c.parent_id, c.txn_id = p.id, p.id
        db.add(c)
    db.flush()


def create_posting(db: Session, user: m.User, data: dict) -> m.Posting:
    p, steps = build_operation(db, user, data)
    persist_operation(db, p, steps)
    audit(db, user.username, "posting.create", f"posting:{p.id}", after={"steps": len(steps)} if steps else None)
    return p


def validate_operation(db: Session, user: m.User, p: m.Posting, steps: list[m.Posting]) -> None:
    """Проверки операции, общие для экрана, API и батча: плечи и баланс, правила tran-кода, права и лимит мейкера, платёжный метод, доп. поля.
    При ошибке в extra["step"] указан номер шага цепочки."""
    for x in [p] + steps:               # каждая проводка цепочки проверяется по правилам своего tran-кода
        try:
            prepare_legs(db, x)
            if not x.is_reversal:           # зеркальные плечи реверсала не подпадают под DR/CR-правила tran-кода
                check_tran_code_rules(db, x)
            check_user_rights(x, user)
            apply_restrictions(db, x, user)
            resolve_payment_method(db, x)
            if x is p:
                validate_extra(db, x)       # доп. поля — общий ввод цепочки, набор полей у головного tran-кода
            if not p.force and x.total_php > Decimal(user.limit_php):
                raise DomainError("LIMIT_EXCEEDED", f"Лимит превышен: {x.total_php} PHP при лимите {user.limit_php} PHP" + (f" (проводка {x.tran_code}, шаг {x.step_no})" if x is not p else ""))
        except DomainError as e:
            e.extra = {**e.extra, "step": x.step_no or 1}
            raise


def is_step(p: m.Posting) -> bool:
    """Шаг цепочки (проводка 2, 3...): вся работа с ним идёт через головную проводку операции."""
    return p.parent_id is not None and (p.step_no or 1) >= 2


def op_steps(db: Session, head: m.Posting) -> list[m.Posting]:
    return list(db.scalars(select(m.Posting).where(m.Posting.parent_id == head.id, m.Posting.step_no >= 2).order_by(m.Posting.step_no)))


def op_status(db: Session, head: m.Posting) -> str:
    """Статус операции целиком: ошибка любого шага важнее остального."""
    steps = op_steps(db, head)
    return m.ERROR if any(x.status == m.ERROR for x in steps) else head.status


def _guard_head(p: m.Posting, what: str) -> None:
    if p.batch_id:
        raise DomainError("BATCH_POSTING", f"Проводка создана из батча №{p.batch_id}: это действие выполняется на странице «Батчи» над всем батчем", 409)
    if is_step(p):
        raise DomainError("STEP_OF_OPERATION", f"Это шаг {p.step_no} операции №{p.txn_id}: {what} через головную проводку операции №{p.parent_id}", 409)


def delete_posting(db: Session, user: m.User, p: m.Posting):
    """Автор может удалить свой неотправленный черновик. Отправленные проводки (на проверке, ошибка, отклонённые, переданные) не удаляются: это след контроля."""
    if p.maker_id != user.id:
        raise DomainError("FORBIDDEN", "Удалить черновик может только его автор", 403)
    if p.status != m.PREPARED:
        raise DomainError("BAD_STATUS", "Удалять можно только проводки в статусе «Подготовлено». Проводки, которые уже отправлялись, остаются в журнале", 409)
    _guard_head(p, "удалить можно только")
    audit(db, user.username, "posting.delete", f"posting:{p.id}",
          before={"tran_code": p.tran_code, "legs": p.legs, "purpose": p.purpose, "total_php": float(p.total_php or 0)})
    for st in op_steps(db, p):
        db.delete(st)
    db.flush()
    from . import chat
    chat.remove(db, p.id)
    db.delete(p)


def update_posting(db: Session, user: m.User, p: m.Posting, data: dict) -> m.Posting:
    if p.maker_id != user.id:
        raise DomainError("FORBIDDEN", "Править проводку может только её мейкер", 403)
    if p.status not in (m.PREPARED, m.REJECTED, m.AUTO_REJECTED):
        raise DomainError("BAD_STATUS", "Проводку в этом статусе править нельзя", 409)
    _guard_head(p, "править можно только")
    if "legs" in data: check_leg_amounts(data["legs"])
    steps = op_steps(db, p)
    if "steps" in data:
        if len(data["steps"]) != len(steps):
            raise DomainError("STEPS_MISMATCH", f"В операции {len(steps) + 1} проводок, передано дополнительных: {len(data['steps'])}", 422)
        for st in data["steps"]: check_leg_amounts(st.get("legs", []))
    for k in ("tran_code", "purpose", "legs", "extra", "payment_method_id", "force"):
        if k == "tran_code" and p.chain_code: continue      # у чистой цепочки код головной проводки задают шаги
        if k in data: setattr(p, k, data[k])
    if data.get("value_date"): p.value_date = dt.date.fromisoformat(data["value_date"])
    for i, x in enumerate(steps):                 # общий ввод цепочки: дата, доп. поля, force
        x.value_date, x.extra, x.force = p.value_date, dict(p.extra or {}), p.force
        if "steps" in data:
            st = data["steps"][i]
            x.legs = st.get("legs", x.legs)
            if "payment_method_id" in st: x.payment_method_id = st["payment_method_id"]
            if st.get("purpose"): x.purpose = st["purpose"]
    if p.status in (m.REJECTED, m.AUTO_REJECTED):
        p.status = m.PREPARED   # исправленная проводка возвращается в «подготовлено»
        p.comment = p.comment
        for x in steps: x.status, x.checker_id, x.approver_id = m.PREPARED, None, None
    audit(db, user.username, "posting.update", f"posting:{p.id}")
    return p


# ---------------------------------------------------------------- отправка и контроль
def posting_context(p: m.Posting, maker: m.User, steps: list[m.Posting] | None = None) -> dict:
    """Контекст фильтра контроля. Для операции из нескольких проводок: tran_code — код цепочки (у чистой цепочки не код первой проводки),
    amount_php — самая крупная проводка (как порог контроля), счета и валюты — по всем проводкам операции."""
    allp = [p] + list(steps or [])
    legs = [l for x in allp for l in x.legs]
    return {"amount_php": max(x.total_php for x in allp), "tran_code": p.chain_code or p.tran_code, "maker": maker.username, "department": p.department,
            "debit_gl": [l["gl"] for l in legs if l["side"] == "DR"],
            "credit_gl": [l["gl"] for l in legs if l["side"] == "CR"],
            "currency": ",".join(sorted({l["ccy"] for l in legs})), "force": p.force}


def control_context(db: Session, p: m.Posting) -> dict:
    """Контекст личного фильтра контролёра: поля операции целиком (id, статус, исполнители, суммы, счета, дата создания)."""
    def login(uid):
        u = db.get(m.User, uid) if uid else None
        return u.username if u else ""
    ctx = posting_context(p, db.get(m.User, p.maker_id), op_steps(db, p))
    ctx.update({"id": p.id, "status": op_status(db, p), "checker": login(p.checker_id), "approver": login(p.approver_id),
                "reversal": bool(p.is_reversal), "error_code": p.error_code or "", "purpose": p.purpose or "",
                "created": p.created_at.isoformat(sep=" ")[:16],
                "restricted": is_restricted(db, p, op_steps(db, p))})
    return ctx


def control_search(db: Session, expr: str) -> list[m.Posting]:
    """Контролёр видит любые отправленные операции любых пользователей; пустой фильтр — все. Синтаксис как в JQL (rules.eval_filter)."""
    out = []
    if expr and expr.strip():
        rules.eval_filter(expr, {k: ("" if k not in ("force", "restricted") else False) for k in rules.FILTER_FIELDS})   # синтаксис и поля проверяются до выборки
    for p in db.scalars(select(m.Posting).order_by(m.Posting.id.desc())):
        if is_step(p) or (p.status == m.PREPARED and not p.event_timestamp):
            continue                    # шаги цепочки показываются внутри операции; неотправленные черновики операцией ещё не стали
        if not expr or not expr.strip() or rules.eval_filter(expr, control_context(db, p)):
            out.append(p)
    return out


def draw_rnd(seed_ms: int) -> float:
    return random.Random(seed_ms).random()


def routing_context(p: m.Posting, maker: m.User, steps: list[m.Posting], rnd: float) -> dict:
    """Контекст выражения маршрутизации на чекера: поля операции, признак новичка, канал (доп. поле channel) и случайное число rnd."""
    ctx = posting_context(p, maker, steps)
    ctx.update({"novice": is_novice(maker), "channel": "Batch" if p.batch_id else str((p.extra or {}).get("channel", "")), "rnd": rnd,
                "batch_size": 0, "batch_total_php": 0, "batch_max_php": 0})
    return ctx


def eligible_checkers(db: Session, p: m.Posting) -> list[m.User]:
    """Чекер операции должен иметь права на каждую проводку цепочки (tran-код, счета, подразделение)."""
    out = _eligible_one(db, p)
    if is_step(p):
        return out
    for st in op_steps(db, p):
        ok = {u.id for u in _eligible_one(db, st)}
        out = [u for u in out if u.id in ok]
    return out


def _eligible_one(db: Session, p: m.Posting) -> list[m.User]:
    out = []
    for u in db.scalars(select(m.User)):
        if not u.is_checker or u.id == p.maker_id:
            continue
        if p.tran_code not in (u.tran_codes or []) or (p.chain_code and p.chain_code not in (u.tran_codes or [])):
            continue
        if not all(rules.any_pattern_matches(u.account_rules or [], l["gl"]) for l in p.legs):
            continue
        if any(l.get("is_client_gl") and not l.get("client_account") for l in p.legs) and \
                "client_gl_without_account" not in (u.special_permissions or []):
            continue
        if p.department != u.department and p.department not in (u.controlled_departments or []):
            continue
        out.append(u)
    return out


def submit_posting(db: Session, user: m.User, p: m.Posting, rnd: float | None = None,
                   now_utc: dt.datetime | None = None, checker: m.User | None = None) -> m.Posting:
    _guard_head(p, "отправить можно только")
    if p.maker_id != user.id:
        raise DomainError("FORBIDDEN", "Отправить проводку может только её мейкер", 403)
    if p.status not in (m.PREPARED, m.ERROR):
        raise DomainError("BAD_STATUS", "Проводку в этом статусе отправить нельзя", 409)
    if not user_in_work_hours(user, now_utc):
        raise DomainError("OUTSIDE_WORK_HOURS", "Рабочий режим нарушен", 403)
    if p.force and not user.force_posting:
        raise DomainError("FORCE_NOT_ALLOWED", "У пользователя нет права force posting", 403)
    steps = op_steps(db, p)
    validate_operation(db, user, p, steps)
    p.event_timestamp = (now_utc or dt.datetime.utcnow())
    maker = user
    seed_ms = int((now_utc or dt.datetime.utcnow()).timestamp() * 1000)     # начальное значение генератора: время отправки
    rnd = draw_rnd(seed_ms) if rnd is None else rnd                          # одно число 0..1 на всю операцию
    ctx = routing_context(p, maker, steps, rnd)
    expr = get_setting(db, "routing_expr", "")
    try:
        routed = rules.routes_to_checker(expr, ctx)
    except rules.FilterError:
        routed = True                   # ошибка в выражении не должна пропускать проводку без контроля
    p.needs_control = bool(p.force or routed)
    p.checker_id = None
    p.approver_id = None
    if checker is not None:             # чекер назван явно (входящий API): всегда на контроль, закреплена за ним
        if checker.id not in [u.id for u in eligible_checkers(db, p)]:
            raise DomainError("CHECKER_NOT_ELIGIBLE", f"Чекер «{checker.username}» не может проверить эту проводку: проверьте его tran-коды, права на счета и подразделение", 422)
        p.needs_control = True
        p.checker_id = checker.id
    if p.needs_control:
        if not eligible_checkers(db, p):
            raise DomainError("NO_CHECKER", "Нет подходящего чекера для этой проводки: проверьте tran-код, права на счета и подразделение у чекеров")
        p.status = m.REVIEW
        audit(db, user.username, "posting.submit", f"posting:{p.id}", after={"status": p.status, "control": True, "steps": len(steps), "rnd": rnd, "rnd_seed_ms": seed_ms})
    else:
        audit(db, user.username, "posting.submit", f"posting:{p.id}", after={"control": False, "steps": len(steps), "rnd": rnd, "rnd_seed_ms": seed_ms})
    for x in steps:
        x.status, x.needs_control = (m.REVIEW if p.needs_control else m.PREPARED), p.needs_control
        x.checker_id, x.approver_id, x.event_timestamp, x.error_code, x.error_text = p.checker_id, None, p.event_timestamp, "", ""
    if not p.needs_control:
        execute_operation(db, p, user)
    return p


def execute_operation(db: Session, head: m.Posting, maker: m.User, checker: m.User | None = None) -> None:
    """Передаёт проводки операции в АБС по порядку. На первой неудаче останавливается: выполненные шаги остаются,
    упавший получает статус «ошибка», остальные ждут; повтор идёт с упавшего шага (retry_operation)."""
    for x in [head] + op_steps(db, head):
        if x.status == m.TRANSFERRED:
            continue
        send_to_cbs(db, x, maker, checker=checker)
        if x.status != m.TRANSFERRED:
            break


def retry_operation(db: Session, user: m.User, head: m.Posting) -> m.Posting:
    _guard_head(head, "повторить можно только")
    steps = op_steps(db, head)
    if user.id not in (head.maker_id, head.approver_id):
        raise DomainError("FORBIDDEN", "Повторить может мейкер операции или её чекер", 403)
    if head.status != m.TRANSFERRED or not any(x.status == m.ERROR for x in steps):
        raise DomainError("BAD_STATUS", "Повторять нечего: нет шага операции в ошибке", 409)
    check_restrictions_before_execute(db, steps)
    audit(db, user.username, "operation.retry", f"posting:{head.id}")
    execute_operation(db, head, db.get(m.User, head.maker_id), checker=db.get(m.User, head.approver_id) if head.approver_id else None)
    return head


def claim_posting(db: Session, user: m.User, p: m.Posting) -> m.Posting:
    """Первый открывший закрепляет проводку за собой; у остальных она исчезает из очереди."""
    _guard_head(p, "открыть для проверки можно только")
    if p.status != m.REVIEW:
        raise DomainError("BAD_STATUS", "Проводка не на проверке", 409)
    if p.checker_id and p.checker_id != user.id:
        raise DomainError("CLAIMED", "Проводку уже открыл другой чекер", 409)
    if not p.checker_id:
        if user.id not in [u.id for u in eligible_checkers(db, p)]:
            raise DomainError("NOT_ELIGIBLE", "Вы не можете проверять эту проводку", 403)
        p.checker_id = user.id
        for x in op_steps(db, p): x.checker_id = user.id
        audit(db, user.username, "posting.claim", f"posting:{p.id}")
    return p


def approve_posting(db: Session, user: m.User, p: m.Posting) -> m.Posting:
    _guard_head(p, "подтвердить можно только")
    if p.status != m.REVIEW or p.checker_id != user.id:
        raise DomainError("FORBIDDEN", "Подтвердить может только чекер, закрепивший проводку", 403)
    check_restrictions_before_execute(db, [p] + op_steps(db, p))
    p.approver_id = user.id
    for x in op_steps(db, p): x.approver_id = user.id
    audit(db, user.username, "posting.approve", f"posting:{p.id}")
    execute_operation(db, p, db.get(m.User, p.maker_id), checker=user)
    return p


def reject_posting(db: Session, user: m.User, p: m.Posting, comment: str) -> m.Posting:
    _guard_head(p, "отклонить можно только")
    if p.status != m.REVIEW or p.checker_id != user.id:
        raise DomainError("FORBIDDEN", "Отклонить может только чекер, закрепивший проводку", 403)
    from . import chat
    if comment.strip():
        chat.add(db, user, p, comment, kind="reject")
    else:           # причиной служит то, что этот чекер уже написал по текущей отправке
        mine = [c for c in chat._all(db, p.id) if c.author_id == user.id and (not p.event_timestamp or c.ts >= p.event_timestamp)]
        if not mine:
            raise DomainError("COMMENT_REQUIRED", "Укажите причину отклонения")
        comment = mine[-1].text[:1000]
        mine[-1].kind = "reject"
    p.status, p.comment, p.checker_id = m.REJECTED, comment, user.id
    for x in op_steps(db, p): x.status, x.comment, x.checker_id = m.REJECTED, comment, user.id
    audit(db, user.username, "posting.reject", f"posting:{p.id}", after={"comment": comment})
    return p


def auto_reject_expired(db: Session) -> int:
    """В 24:00 по Маниле все проводки на проверке автоотклоняются (архив мейкера)."""
    n = 0
    for p in db.scalars(select(m.Posting).where(m.Posting.status == m.REVIEW)):
        if is_step(p):          # шаги отклоняются вместе с головной проводкой, в счёт не идут
            p.status = m.AUTO_REJECTED
            continue
        p.status = m.AUTO_REJECTED
        p.comment = "Автоотклонено: не проверено до конца банковского дня"
        audit(db, "system", "posting.auto_reject", f"posting:{p.id}")
        n += 1
    for b in db.scalars(select(m.Batch).where(m.Batch.status == m.B_REVIEW)):     # батч на проверке в 24:00 истекает целиком
        b.status, b.finished_at = m.B_EXPIRED, dt.datetime.utcnow()
        b.comment = "Автоотклонено: не проверено до конца банковского дня"
        audit(db, "system", "batch.expire", f"batch:{b.id}")
    return n


# ---------------------------------------------------------------- CBS
def api_variables(p: m.Posting, maker: m.User, checker: m.User | None = None, db: Session | None = None) -> dict:
    client_leg = next((l for l in p.legs if l.get("client_account")), None)
    v = {
        "tran_code": p.tran_code, "purpose": p.purpose, "value_date": p.value_date.isoformat(),
        "amount_php": float(p.total_php), "payment_method": p.payment_method_id,
        "debit_gl": [l["gl"] for l in p.legs if l["side"] == "DR"][0] if any(l["side"] == "DR" for l in p.legs) else "",
        "credit_gl": [l["gl"] for l in p.legs if l["side"] == "CR"][0] if any(l["side"] == "CR" for l in p.legs) else "",
        "client_account": client_leg["client_account"] if client_leg else "",
        "client_gl": client_leg["gl"] if client_leg else "",
        "client_side": client_leg["side"] if client_leg else "",
        "maker": maker.username, "checker": checker.username if checker else "", "branch": p.department,
        "idempotency_key": p.idempotency_key,
        "event_timestamp": p.event_timestamp.isoformat() if p.event_timestamp else "",
        "reversal_flag": p.is_reversal, "original_transaction_id": p.original_id or "",
        "legs": p.legs,
    }
    for k, val in (p.extra or {}).items():
        v[f"extra.{k}"] = val
    return v


def send_to_cbs(db: Session, p: m.Posting, maker: m.User, checker: m.User | None = None,
                transport=None) -> m.Posting:
    pm = db.get(m.PaymentMethod, p.payment_method_id) if p.payment_method_id else None
    method_id = (pm.api_method_id if pm else None) or get_setting(db, "default_api_method", "CBS_POST_GL")
    method = db.get(m.ApiMethod, method_id)
    if not method or not method.active:
        p.status, p.error_code, p.error_text = m.ERROR, "API_METHOD_MISSING", f"Метод API {method_id} не найден или не активен"
        return p
    p.recorded_at = dt.datetime.utcnow()
    try:
        res = registry.call_method(method, api_variables(p, maker, checker), transport=transport)
    except registry.TemplateError as e:
        p.status, p.error_code, p.error_text = m.ERROR, "TEMPLATE_ERROR", str(e)
        audit(db, "system", "cbs.error", f"posting:{p.id}", after={"error": str(e)})
        return p
    audit(db, "system", "cbs.call", f"posting:{p.id}",
          after={"method": method.id, "attempts": res.attempts, "ok": res.ok, "error_code": res.error_code})
    if res.ok:
        p.status, p.error_code, p.error_text = m.TRANSFERRED, "", ""
        p.cbs_txn_id = str(res.variables.get("cbs_txn_id", ""))
        if p.is_reversal and p.original_id:
            orig = db.get(m.Posting, p.original_id)
            if orig: orig.status = m.REVERSED
    else:
        p.status, p.error_code, p.error_text = m.ERROR, res.error_code or "CBS_ERROR", res.error_text
    return p


# ---------------------------------------------------------------- дополнительные проводки (связи tran-кодов)
def linked_postings(db: Session, p: m.Posting) -> list[m.Posting]:
    """Старые связанные проводки (до цепочек): создавались автоматически после основной, шагами не являются."""
    return list(db.scalars(select(m.Posting).where(m.Posting.parent_id == p.id, m.Posting.step_no < 2).order_by(m.Posting.id)))


def links_for(db: Session, code: str, only_active: bool = True) -> list[m.TranLink]:
    q = select(m.TranLink).where(m.TranLink.parent_code == code).order_by(m.TranLink.id)
    return [l for l in db.scalars(q) if l.active or not only_active]


def safe_eval(expr: str, variables: dict) -> Decimal:
    """Арифметика для формул суммы: + - * / ( ), числа, переменные и max/min/round/abs. Ничего другого не выполняется."""
    import ast
    funcs = {"max": max, "min": min, "round": round, "abs": abs}

    def ev(n):
        if isinstance(n, ast.Expression): return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float)) and not isinstance(n.value, bool): return Decimal(str(n.value))
        if isinstance(n, ast.Name):
            if n.id in variables: return Decimal(str(variables[n.id]))
            raise ValueError(f"неизвестная переменная {n.id}")
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = ev(n.operand); return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp) and isinstance(n.op, (ast.Add, ast.Sub, ast.Mult, ast.Div)):
            l, r = ev(n.left), ev(n.right)
            return l + r if isinstance(n.op, ast.Add) else l - r if isinstance(n.op, ast.Sub) else l * r if isinstance(n.op, ast.Mult) else l / r
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id in funcs and not n.keywords:
            return Decimal(str(funcs[n.func.id](*[ev(a) for a in n.args])))
        raise ValueError("недопустимая конструкция в формуле")
    try:
        return ev(ast.parse(expr.strip(), mode="eval"))
    except (SyntaxError, ValueError, ZeroDivisionError, ArithmeticError, TypeError) as e:
        raise ValueError(f"формула «{expr}»: {e}")


def resolve_account(db: Session, spec: str) -> list[m.Account]:
    return [a for a in db.scalars(select(m.Account).where(m.Account.hierarchy == "detail", m.Account.is_client == False).order_by(m.Account.number))  # noqa: E712
            if rules.rule_matches(spec, a.number)]


# ---------------------------------------------------------------- реверсал
def create_reversal(db: Session, user: m.User, original_id: int) -> m.Posting:
    orig = db.get(m.Posting, original_id)
    if not orig:
        raise DomainError("NOT_FOUND", "Исходная проводка не найдена", 404)
    if not (user.is_maker or user.is_checker):
        raise DomainError("FORBIDDEN", "Нет права на реверсал", 403)
    if orig.status != m.TRANSFERRED:
        raise DomainError("BAD_STATUS", "Реверсировать можно только переданную проводку", 409)
    otc = db.get(m.TranCode, orig.tran_code)
    if otc and not otc.reversible:
        raise DomainError("REVERSAL_NOT_ALLOWED", f"Для tran-кода {orig.tran_code} реверсал не разрешён (опция «Разрешить реверсал» в справочнике tran-кодов выключена)", 409)
    if orig.is_reversal:
        raise DomainError("REVERSAL_OF_REVERSAL", "Реверсал реверсала невозможен", 409)
    if db.scalar(select(m.Posting).where(m.Posting.original_id == orig.id, m.Posting.status.in_(
            [m.PREPARED, m.REVIEW, m.TRANSFERRED, m.ERROR]))):
        raise DomainError("ALREADY_REVERSED", "Для проводки уже есть реверсал", 409)
    swapped = []
    for l in orig.legs:
        nl = {k: v for k, v in l.items() if k in ("gl", "amount", "client_account", "ccy", "amount_php", "is_client_gl")}
        nl["side"] = "CR" if l["side"] == "DR" else "DR"
        swapped.append(nl)
    swapped.sort(key=lambda l: l["side"] != "DR")      # сначала дебет, затем кредит (порядок внутри стороны сохраняется)
    extra = dict(orig.extra or {})
    tc = db.get(m.TranCode, orig.tran_code)
    if tc and tc.field_set_id:                          # поля «сейчас» (now()) у реверсала заполняются заново
        for it in db.get(m.FieldSet, tc.field_set_id).items:
            f = it.field
            if f.default == "now()" and f.name in extra:
                extra[f.name] = dt.datetime.now().strftime("%Y-%m-%dT%H:%M") if f.ftype == "datetime" else dt.date.today().isoformat()
    p = m.Posting(created_at=dt.datetime.utcnow(), maker_id=user.id, tran_code=orig.tran_code,
                  purpose=f"Реверсал проводки №{orig.id}: {orig.purpose}"[:500], value_date=dt.date.today(),
                  legs=swapped, extra=extra, payment_method_id=None,  # метод оригинала не подходит к зеркальным плечам: выбор или автоподстановка при отправке
                  department=user.department, is_reversal=True, original_id=orig.id, status=m.PREPARED,
                  idempotency_key=uuid.uuid4().hex)
    db.add(p)
    db.flush()
    audit(db, user.username, "posting.reversal.create", f"posting:{p.id}", after={"original": orig.id})
    return p


def create_reversal_operation(db: Session, user: m.User, original_id: int) -> m.Posting:
    """Реверсал операции целиком: зеркальные проводки всех переданных шагов в обратном порядке, под одним новым ID.
    Головной станет реверсал последнего шага; шаги с отключённой опцией «с реверсалом» не реверсируются."""
    orig = db.get(m.Posting, original_id)
    if not orig:
        raise DomainError("NOT_FOUND", "Исходная проводка не найдена", 404)
    _guard_head(orig, "реверсировать можно только")
    items = [orig]
    for x in op_steps(db, orig):
        lk = db.get(m.TranLink, x.link_id) if x.link_id else None
        if x.status == m.TRANSFERRED and (lk is None or lk.reverse_with):
            items.append(x)
    revs = [create_reversal(db, user, x.id) for x in reversed(items)]      # проверки (опция реверсала, статус, повторный реверсал) — по каждой проводке
    head = revs[0]
    head.txn_id, head.step_no = head.id, 1
    for k, r in enumerate(revs[1:]):
        r.parent_id, r.txn_id, r.step_no, r.link_id = head.id, head.id, k + 2, None
    if len(revs) > 1:
        audit(db, user.username, "operation.reversal.create", f"posting:{head.id}", after={"original": orig.id, "steps": len(revs)})
    return head


def find_for_reversal(db: Session, user: m.User, number: int | None = None, days: int = 30, batch_id: int | None = None) -> list[m.Posting]:
    """По номеру (любая переданная) или список операций пользователя (мейкер или чекер) за 30 дней."""
    q = select(m.Posting).where(m.Posting.status == m.TRANSFERRED, m.Posting.is_reversal == False,  # noqa: E712
                                (m.Posting.parent_id.is_(None)) | (m.Posting.step_no < 2))
    if number is not None:
        return list(db.scalars(q.where(m.Posting.id == number)))
    if batch_id is not None:            # все операции батча (доступны мейкеру батча и его чекеру)
        return [p for p in db.scalars(q.where(m.Posting.batch_id == batch_id).order_by(m.Posting.id))
                if user.id in (p.maker_id, p.approver_id)]
    since = dt.datetime.utcnow() - dt.timedelta(days=days)
    q = q.where(m.Posting.created_at >= since, (m.Posting.maker_id == user.id) | (m.Posting.approver_id == user.id))
    return list(db.scalars(q.order_by(m.Posting.id.desc())))


# ---------------------------------------------------------------- очередь
def queue_for(db: Session, user: m.User, mode: str = "all") -> list[m.Posting]:
    out = []
    for p in db.scalars(select(m.Posting).order_by(m.Posting.id.desc())):
        if is_step(p) or p.batch_id:
            continue                    # шаги цепочки в очереди не показываются: работа идёт с операцией целиком; проводки батча живут на странице «Батчи»
        mine = p.maker_id == user.id
        to_check = False
        if user.is_checker and p.status == m.REVIEW and p.maker_id != user.id:
            if p.checker_id == user.id:
                to_check = True
            elif p.checker_id is None and user.id in [u.id for u in eligible_checkers(db, p)]:
                to_check = True
        watching = False                # контролёр работает на своей странице «Контроль» (control_search)
        if mode == "mine" and not mine: continue
        if mode == "review" and not to_check: continue
        if mode == "all" and not (mine or to_check or watching): continue
        out.append(p)
    return out


# ---------------------------------------------------------------- история проводок
IN_WORK = (m.PREPARED, m.REVIEW, m.ERROR, m.REJECTED, m.AUTO_REJECTED)     # по проводке ещё нужно чьё-то действие
HISTORY_SORT = ("id", "created_at", "maker", "checker", "tran_code", "total_php", "department", "purpose", "error_code", "is_reversal", "status")


def history_for(db: Session, user: m.User, mode: str = "all", only_active: bool = True,
                date_from: dt.date | None = None, date_to: dt.date | None = None,
                q: str = "", sort: str = "id", desc: bool = True) -> list[m.Posting]:
    """Свои проводки пользователя: созданные им, проверенные им и ждущие его проверки. Шаги цепочек и проводки батчей не входят.
    only_active — только те, где ещё нужно действие; даты (по дате создания) действуют, только когда only_active выключен.
    mode: all — все свои, mine — созданные пользователем, review — ждущие его проверки."""
    cond = [m.Posting.batch_id.is_(None)]
    if not only_active:
        if date_from:
            cond.append(m.Posting.created_at >= dt.datetime.combine(date_from, dt.time.min))
        if date_to:
            cond.append(m.Posting.created_at < dt.datetime.combine(date_to + dt.timedelta(days=1), dt.time.min))
    who = [m.Posting.maker_id == user.id, m.Posting.checker_id == user.id, m.Posting.approver_id == user.id]
    if user.is_checker:
        who.append(m.Posting.status == m.REVIEW)
    failed = set(db.scalars(select(m.Posting.txn_id).where(m.Posting.status == m.ERROR, m.Posting.step_no > 1)))   # операции с упавшим шагом
    names = {u.id: u.username for u in db.scalars(select(m.User))}
    codes = {t.code: t.description for t in db.scalars(select(m.TranCode))}
    needle = q.strip().lower()
    rows = []
    for p in db.scalars(select(m.Posting).where(*cond, or_(*who))):
        if is_step(p):
            continue
        mine = p.maker_id == user.id
        to_check = (user.is_checker and p.status == m.REVIEW and not mine
                    and (p.checker_id == user.id or (p.checker_id is None and user.id in [u.id for u in eligible_checkers(db, p)])))
        checked = not mine and p.status != m.REVIEW and user.id in (p.checker_id, p.approver_id)
        if not (mine or to_check or checked):
            continue
        status = m.ERROR if p.id in failed else p.status
        # у чекера в работе — то, что ждёт его проверки, и цепочка с упавшим шагом, которую он одобрил (может повторить)
        if only_active and not (to_check or (mine and status in IN_WORK) or (p.approver_id == user.id and p.id in failed)):
            continue
        if (mode == "mine" and not mine) or (mode == "review" and not to_check):
            continue
        code = p.chain_code or p.tran_code
        row = {"id": p.id, "created_at": p.created_at, "maker": names.get(p.maker_id, ""), "checker": names.get(p.checker_id, ""),
               "tran_code": code, "total_php": p.total_php or 0, "department": p.department or "", "purpose": p.purpose or "",
               "error_code": p.error_code or "", "is_reversal": p.is_reversal, "status": m.STATUSES.index(status)}
        if needle and needle not in " ".join(str(row[k]) for k in ("id", "tran_code", "maker", "checker", "purpose", "department", "total_php")
                                             ).lower() + " " + codes.get(code, "").lower():
            continue
        rows.append((row, p))
    key = sort if sort in HISTORY_SORT else "id"
    rows.sort(key=lambda r: (r[0][key], r[0]["id"]), reverse=desc)
    return [p for _, p in rows]


def tasks_for(db: Session, user: m.User) -> list[dict]:
    """Список для колокольчика: суть проблемы и что сделать. Проводки на проверку, свои отклонённые и с ошибкой АБС, батчи и переписка по ним."""
    money = lambda v: f"{float(v or 0):,.2f}".replace(",", " ")  # noqa: E731
    out = []
    for p in queue_for(db, user, "review"):
        mk = db.get(m.User, p.maker_id)
        out.append({"kind": "review", "title": f"Проводка №{p.id} ждёт проверки" + (" (закреплена за вами)" if p.checker_id == user.id else ""),
                    "detail": ("⚠ Обход запрета по счёту · " if is_restricted(db, p, op_steps(db, p)) else "") + f"{p.chain_code or p.tran_code} · {money(p.total_php)} PHP · мейкер {mk.username}" + (f" · {p.purpose}" if p.purpose else ""),
                    "action": "Откройте проводку и одобрите или отклоните её", "route": {"page": "card", "id": p.id},
                    "ts": (p.event_timestamp or p.created_at).isoformat()})
    for p in db.scalars(select(m.Posting).where(m.Posting.maker_id == user.id, m.Posting.batch_id.is_(None)).order_by(m.Posting.id.desc())):
        if is_step(p):
            continue
        st = op_status(db, p)
        if st not in (m.REJECTED, m.AUTO_REJECTED, m.ERROR):
            continue
        if st == m.REJECTED:
            chk = db.get(m.User, p.checker_id) if p.checker_id else None
            t, d, a = f"Проводка №{p.id} отклонена" + (f" чекером {chk.username}" if chk else ""), f"Причина: {p.comment or '—'}", "Исправьте проводку и отправьте снова"
        elif st == m.AUTO_REJECTED:
            t, d, a = f"Проводка №{p.id} не проверена до конца дня", p.comment or "Автоотклонена в 24:00 по Маниле", "Откройте и отправьте снова"
        else:
            bad = next((x for x in [p] + op_steps(db, p) if x.status == m.ERROR), p)
            t = f"Ошибка АБС по проводке №{p.id}" + (f" (шаг {bad.step_no})" if bad is not p else "")
            d = f"{bad.error_code}: {bad.error_text}".strip(": ")
            a = "Повторите с упавшего шага" if bad is not p else "Устраните причину и отправьте снова"
        out.append({"kind": st, "title": t, "detail": d, "action": a, "route": {"page": "card", "id": p.id}, "ts": p.created_at.isoformat()})
    from . import batches
    out += batches.batch_tasks(db, user)
    from . import chat
    out += chat.tasks(db, user)
    out.sort(key=lambda x: x.get("ts") or "", reverse=True)
    return out


def has_tasks(db: Session, user: m.User) -> bool:
    """Красный индикатор колокольчика: есть хотя бы одна задача из tasks_for."""
    return bool(tasks_for(db, user))


def payment_candidates(db: Session, p: m.Posting) -> list[m.PaymentMethod]:
    """Платёжные методы, подходящие к плечам проводки (пусто, если клиентские счета не участвуют)."""
    legs, client = [], False
    c_gls = set(client_gls(db))
    for l in p.legs or []:
        gl = l.get("gl")
        ca = db.get(m.ClientAccount, l["client_account"]) if l.get("client_account") else None
        if ca:
            gl = ca.gl
        if not gl:
            return []
        client = client or gl in c_gls
        legs.append({"side": l["side"], "gl": gl})
    return match_payment_methods(db, legs) if client and len(legs) >= 2 else []


def set_payment_method(db: Session, user: m.User, p: m.Posting, pm_id: int | None) -> m.Posting:
    if p.maker_id != user.id:
        raise DomainError("FORBIDDEN", "Выбрать платёжный метод может только мейкер проводки", 403)
    if p.status not in (m.PREPARED, m.ERROR, m.REJECTED, m.AUTO_REJECTED):
        raise DomainError("BAD_STATUS", "В этом статусе метод менять нельзя", 409)
    if pm_id is not None and pm_id not in [c.id for c in payment_candidates(db, p)]:
        raise DomainError("PAYMENT_METHOD_NOT_ALLOWED", "Этот платёжный метод не подходит к счетам проводки")
    p.payment_method_id = pm_id
    audit(db, user.username, "posting.payment_method", f"posting:{p.id}", after={"payment_method_id": pm_id})
    return p
