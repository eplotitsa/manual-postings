"""Входящий API для внешних систем: создание проводки по tran-коду.

Аутентификация: ключ системы в заголовке `Authorization: Bearer <код_системы>.<секрет>` (или `X-API-Key`).
Защита от повторов: обязательный заголовок `Idempotency-Key`. Повтор с тем же ключом и тем же телом возвращает ту же проводку,
с тем же ключом и другим телом — ошибка 409.
Все данные проверяются теми же правилами, что и на экране проводок: правила tran-кода, права и лимит мейкера, платёжный метод,
дополнительные поля, баланс, контроль. Ошибка проверки = ничего не сохранено.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import hmac
import json
from typing import Any
from fastapi import APIRouter, Depends, Header, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from . import models as m, services as svc
from .db import get_db

router = APIRouter(prefix="/api/v1", tags=["Входящий API"])


def hash_secret(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def authenticate(authorization: str | None = Header(default=None), x_api_key: str | None = Header(default=None),
                 db: Session = Depends(get_db)) -> tuple[m.ApiClient, m.User]:
    raw = x_api_key or (authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else "")
    cid, _, secret = (raw or "").partition(".")
    c = db.get(m.ApiClient, cid) if cid and secret else None
    ok = bool(c and c.key_hash) and hmac.compare_digest(c.key_hash, hash_secret(secret))
    if not ok:
        raise svc.DomainError("UNAUTHORIZED", "Неверный или отсутствующий ключ API (заголовок Authorization: Bearer <код>.<секрет>)", 401)
    if not c.active:
        raise svc.DomainError("CLIENT_DISABLED", "Доступ этой системы отключён", 403)
    user = db.scalar(select(m.User).where(m.User.username == c.user_login))
    if not user or not user.is_maker:
        raise svc.DomainError("CLIENT_MISCONFIGURED", "У системы не настроен мейкер: обратитесь к администратору", 403)
    c.last_used_at = dt.datetime.utcnow()
    return c, user


def allowed_codes(c: m.ApiClient, user: m.User) -> list[str]:
    return list(user.tran_codes or [])        # доступ только по правам пользователя-мейкера системы


class LegIn(BaseModel):
    side: str = Field(pattern="^(DR|CR)$", description="DR — дебет, CR — кредит")
    gl: str | None = Field(default=None, description="Номер GL счёта (для клиентского счёта подставляется автоматически)")
    client_account: str | None = Field(default=None, description="Номер клиентского счёта")
    amount: str | int | float = Field(description="Сумма в валюте счёта, положительное число; лучше строкой, например \"1000.50\"")


class StepIn(BaseModel):
    tran_code: str | None = Field(default=None, description="Tran-код проводки; необязателен, но если указан — должен совпадать с шагом цепочки")
    legs: list[LegIn] = Field(min_length=2, description="Плечи проводки: минимум дебет и кредит; суммы должны сойтись")
    purpose: str | None = Field(default=None, max_length=500, description="Назначение этой проводки (по умолчанию общее)")
    payment_method_id: int | None = None
    payment_method: str | None = None


class PostingIn(BaseModel):
    tran_code: str = Field(description="Tran-код")
    initiator_maker: str = Field(min_length=1, max_length=100, description="ОБЯЗАТЕЛЬНО: имя мейкера в системе-инициаторе (кто там создал операцию); сохраняется в проводке как доп. поле initiator_maker")
    legs: list[LegIn] | None = Field(default=None, min_length=2, description="Плечи проводки обычного tran-кода (одна проводка): минимум дебет и кредит; суммы должны сойтись. Для цепочки вместо этого передаётся postings")
    postings: list[StepIn] | None = Field(default=None, description="Для цепочки tran-кодов: ВСЕ проводки операции по порядку шагов (шаг 1 — сам tran_code, далее шаги цепочки). Каждая проверяется по правилам своего tran-кода; на контроль уходит вся операция целиком к одному чекеру, у всех проводок один ID операции")
    purpose: str = Field(default="", max_length=500, description="Назначение платежа")
    value_date: dt.date | None = Field(default=None, description="Дата валютирования ГГГГ-ММ-ДД (по умолчанию сегодня)")
    extra: dict[str, Any] = Field(default_factory=dict, description="Дополнительные поля tran-кода: {имя_поля: значение}; список полей см. GET /api/v1/tran-codes")
    payment_method_id: int | None = Field(default=None, description="ID платёжного метода (если подходит несколько)")
    payment_method: str | None = Field(default=None, description="Название платёжного метода (вместо ID)")
    checker: str | None = Field(default=None, description="Необязательно: логин одного из заведённых в системе чекеров. Проводка пойдёт на контроль именно ему (он должен иметь права на tran-код, счета и подразделение). Без параметра чекера определяет система")
    force: bool = Field(default=False, description="Force posting, только если у мейкера системы есть такое право")


def _one_out(db: Session, p: m.Posting) -> dict:
    pm = db.get(m.PaymentMethod, p.payment_method_id) if p.payment_method_id else None
    return {"id": p.id, "step": p.step_no or 1, "status": p.status, "tran_code": p.tran_code, "purpose": p.purpose, "value_date": p.value_date.isoformat() if p.value_date else None,
            "legs": [{k: l.get(k) for k in ("side", "gl", "client_account", "amount", "ccy", "amount_php")} for l in p.legs], "total_php": float(p.total_php or 0),
            "payment_method": pm.name if pm else None, "error_code": p.error_code, "error_text": p.error_text, "cbs_txn_id": p.cbs_txn_id}


def posting_out(db: Session, p: m.Posting) -> dict:
    """Операция: поля головной проводки + статус операции + все проводки (postings). Для обычного tran-кода в postings одна проводка."""
    steps = svc.op_steps(db, p)
    out = _one_out(db, p)
    out["tran_code"] = p.chain_code or p.tran_code
    out.update({"operation_id": p.txn_id or p.id, "status": svc.op_status(db, p), "extra": p.extra or {}, "needs_control": bool(p.needs_control),
                "created_at": p.created_at.isoformat(), "postings": [_one_out(db, x) for x in [p] + steps]})
    if steps:
        out["total_php"] = max(x["total_php"] for x in out["postings"])
    err = next((x for x in [p] + steps if x.status == m.ERROR), None)
    if err:
        out["error_code"], out["error_text"] = err.error_code, err.error_text
    return out


@router.get("/tran-codes", summary="Доступные системе tran-коды и их дополнительные поля")
def tran_codes(auth=Depends(authenticate), db: Session = Depends(get_db)):
    c, user = auth
    out = []
    for code in allowed_codes(c, user):
        tc = db.get(m.TranCode, code)
        if not tc: continue
        fields = []
        if tc.field_set_id:
            for it in db.get(m.FieldSet, tc.field_set_id).items:
                f = it.field
                fields.append({"name": f.name, "label": f.label, "type": f.ftype or "string", "options": f.options or [], "mode": it.mode,
                               "required": it.mode == "required", "writable": it.mode != "display", "mask": f.mask, "regex": f.regex if (f.ftype or "string") == "string" else "",
                               "default": f.default})
        all_links = svc.links_for(db, tc.code)
        first_step = 1 if tc.composite else 2         # у чистой цепочки в chain перечислены все проводки, начиная с шага 1
        chain = [{"step": i + first_step, "tran_code": l.child_code, "name": l.name,
                  "debit_accounts": (db.get(m.TranCode, l.child_code).dr_rule if db.get(m.TranCode, l.child_code) else ""),
                  "credit_accounts": (db.get(m.TranCode, l.child_code).cr_rule if db.get(m.TranCode, l.child_code) else "")} for i, l in enumerate(all_links)]
        out.append({"code": tc.code, "description": tc.description, "debit_accounts": tc.dr_rule, "credit_accounts": tc.cr_rule, "reversible": bool(tc.reversible), "fields": fields,
                    "composite": bool(tc.composite), "chain": chain})
    db.commit()
    return out


@router.post("/postings", summary="Создать проводку по tran-коду", status_code=200)
def create_posting(body: PostingIn, response: Response, idempotency_key: str | None = Header(default=None, min_length=1, max_length=100),
                   auth=Depends(authenticate), db: Session = Depends(get_db)):
    c, user = auth
    if not idempotency_key:
        raise svc.DomainError("IDEMPOTENCY_KEY_REQUIRED", "Нужен заголовок Idempotency-Key (уникальный номер запроса, до 100 символов): он защищает от дублей при повторе", 400)
    data = body.model_dump(mode="json")
    body_hash = hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    prev = db.scalar(select(m.ApiRequest).where(m.ApiRequest.client_id == c.id, m.ApiRequest.idem_key == idempotency_key))
    if prev:
        return _replay(db, prev, body_hash, response)
    if body.tran_code not in allowed_codes(c, user):
        raise svc.DomainError("TRAN_CODE_NOT_ALLOWED", f"Tran-код {body.tran_code} этой системе не разрешён", 403)
    tc = db.get(m.TranCode, body.tran_code)
    maker_name = body.initiator_maker.strip()
    if not maker_name:
        raise svc.DomainError("INITIATOR_MAKER_REQUIRED", "Не указано имя мейкера в системе-инициаторе (initiator_maker)", 422)
    for reserved in ("initiator_maker", "initiator_system"):
        if reserved in body.extra:
            raise svc.DomainError("EXTRA_FIELD_RESERVED", f"Поле «{reserved}» заполняется автоматически: имя мейкера передайте в параметре initiator_maker", 422)
    _check_extra_names(db, tc, body.extra)
    chk = None
    if body.checker:
        chk = db.scalar(select(m.User).where(m.User.username == body.checker.strip()))
        if not chk or not chk.is_checker:
            raise svc.DomainError("CHECKER_UNKNOWN", f"Чекер «{body.checker}» не найден среди чекеров системы", 422)
    pm_id = body.payment_method_id
    if pm_id is None and body.payment_method:
        found = db.scalars(select(m.PaymentMethod).where(m.PaymentMethod.name == body.payment_method)).all()
        if len(found) != 1:
            raise svc.DomainError("PAYMENT_METHOD_UNKNOWN", f"Платёжный метод «{body.payment_method}» " + ("не найден" if not found else "неоднозначен, укажите payment_method_id"), 422)
        pm_id = found[0].id
    def conv(ls):
        return [{k: v for k, v in {"side": l.side, "gl": l.gl, "client_account": l.client_account, "amount": str(l.amount)}.items() if v not in (None, "")} for l in ls]

    def pm_of(pid, name):
        if pid is None and name:
            f = db.scalars(select(m.PaymentMethod).where(m.PaymentMethod.name == name)).all()
            if len(f) != 1:
                raise svc.DomainError("PAYMENT_METHOD_UNKNOWN", f"Платёжный метод «{name}» " + ("не найден" if not f else "неоднозначен, укажите payment_method_id"), 422)
            return f[0].id
        return pid
    defs = svc.links_for(db, body.tran_code)
    composite = bool(tc and tc.composite)
    chain_len = (len(defs) - 1) if composite else len(defs)      # число проводок сверх первой
    if composite and not defs:
        raise svc.DomainError("CHAIN_EMPTY", f"У tran-кода {body.tran_code} (чистая цепочка) нет шагов", 422)
    if body.legs is not None and body.postings is not None:
        raise svc.DomainError("LEGS_AND_POSTINGS", "Передайте либо legs (одна проводка), либо postings (цепочка), но не оба параметра", 422)
    if chain_len or composite:
        if not body.postings:
            raise svc.DomainError("POSTINGS_REQUIRED", f"Tran-код {body.tran_code} — цепочка из {chain_len + 1} проводок: передайте их все в параметре postings по порядку шагов (см. GET /api/v1/tran-codes, поле chain)", 422)
        main, rest = body.postings[0], body.postings[1:]
        first = defs[0].child_code if composite else body.tran_code
        if main.tran_code and main.tran_code != first:
            raise svc.DomainError("STEP_TRAN_CODE_MISMATCH", f"Шаг 1 цепочки — tran-код {first}, передан {main.tran_code}", 422)
    else:
        if body.postings is not None and len(body.postings) != 1:
            raise svc.DomainError("STEPS_NOT_EXPECTED", f"У tran-кода {body.tran_code} нет цепочки: передайте одну проводку (legs)", 422)
        main = body.postings[0] if body.postings else None
        rest = []
        if main is None and not body.legs:
            raise svc.DomainError("LEGS_REQUIRED", "Не переданы плечи проводки (legs)", 422)
    head_legs = main.legs if main else body.legs
    head_pm = pm_of(main.payment_method_id if main else None, main.payment_method if main else None) or pm_id
    try:
        p = svc.create_posting(db, user, {"tran_code": body.tran_code, "purpose": (main.purpose if main and main.purpose else body.purpose), "legs": conv(head_legs),
                                          "value_date": (body.value_date or dt.date.today()).isoformat(),
                                          "extra": {**{k: ("" if v is None else str(v)) for k, v in body.extra.items()}, "initiator_maker": maker_name, "initiator_system": c.id},
                                          "payment_method_id": head_pm, "force": body.force,
                                          "steps": [{"tran_code": r.tran_code, "legs": conv(r.legs), "purpose": r.purpose, "payment_method_id": pm_of(r.payment_method_id, r.payment_method)} for r in rest]})
        db.add(m.ApiRequest(client_id=c.id, idem_key=idempotency_key, body_hash=body_hash, posting_id=p.id))
        db.flush()                                                  # уникальность (система, ключ): гонка двух одинаковых запросов
        svc.audit(db, f"api:{c.id}", "api.posting.create", f"posting:{p.id}", after={"idempotency_key": idempotency_key})
        svc.submit_posting(db, user, p, checker=chk)                             # правила tran-кода, права и лимит мейкера, платёжный метод, доп. поля, контроль
        db.commit()
    except IntegrityError:
        db.rollback()
        prev = db.scalar(select(m.ApiRequest).where(m.ApiRequest.client_id == c.id, m.ApiRequest.idem_key == idempotency_key))
        if prev: return _replay(db, prev, body_hash, response)
        raise
    except svc.DomainError:
        db.rollback()                                               # при ошибке проверки ничего не сохраняется
        raise
    out = posting_out(db, p)
    if p.status == m.ERROR:
        response.headers["X-Posting-Status"] = "error"
    return out


def _replay(db: Session, prev: m.ApiRequest, body_hash: str, response: Response):
    if prev.body_hash != body_hash:
        raise svc.DomainError("IDEMPOTENCY_KEY_REUSED", "Этот Idempotency-Key уже использован с другим телом запроса", 409)
    response.headers["Idempotent-Replay"] = "true"
    return posting_out(db, db.get(m.Posting, prev.posting_id))


def _check_extra_names(db: Session, tc: m.TranCode | None, extra: dict):
    names = {}
    if tc and tc.field_set_id:
        names = {it.field.name: it.mode for it in db.get(m.FieldSet, tc.field_set_id).items}
    for k in extra:
        if k not in names:
            raise svc.DomainError("UNKNOWN_EXTRA_FIELD", f"Поле «{k}» не входит в набор допполей tran-кода {tc.code if tc else ''}" + (f"; допустимые: {', '.join(n for n, md in names.items() if md != 'display')}" if names else " (у кода нет допполей)"), 422)
        if names[k] == "display":
            raise svc.DomainError("EXTRA_FIELD_READ_ONLY", f"Поле «{k}» только для отображения, передавать его не нужно", 422)


@router.get("/postings/{pid}", summary="Статус проводки, созданной этой системой")
def get_posting(pid: int, auth=Depends(authenticate), db: Session = Depends(get_db)):
    c, _ = auth
    link = db.scalar(select(m.ApiRequest).where(m.ApiRequest.client_id == c.id, m.ApiRequest.posting_id == pid))
    p = db.get(m.Posting, pid) if link else None
    if not p:
        raise svc.DomainError("NOT_FOUND", "Проводка не найдена (доступны только проводки, созданные этой системой)", 404)
    db.commit()
    return posting_out(db, p)
