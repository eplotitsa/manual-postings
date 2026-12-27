from __future__ import annotations
import datetime as dt
import os
from decimal import Decimal
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, Header, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.exceptions import RequestValidationError
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import models as m
from .version import CHANGES, VERSION
from . import catalogs, chat, registry, rules, services as svc
from .db import Base, SessionLocal, engine, get_db
from .seed import seed

STATIC = Path(__file__).resolve().parent.parent / "static"


def _autoreject_job():
    with SessionLocal() as db:
        svc.auto_reject_expired(db)
        db.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    from .db import DB_URL
    _path = DB_URL.replace("sqlite:///", "")
    _existed = os.path.exists(_path) and os.path.getsize(_path) > 0
    print(f"[БД] файл: {_path} ({'найден, данные сохраняются' if _existed else 'НЕ найден — будет создана новая демо-база'})", flush=True)
    Base.metadata.create_all(engine)
    from . import coa
    coa.migrate()
    coa.migrate_admin_role()
    with SessionLocal() as db:
        seed(db)
        coa.migrate_routing(db)
        coa.migrate_role_fields(db)
        coa.load_coa(db)
        coa.load_common_fields(db)
        coa.load_payment_methods(db)
        coa.cleanup_non_sb_methods(db)
    batches.recover()
    sched = None
    if os.environ.get("DISABLE_SCHEDULER") != "1":
        from apscheduler.schedulers.background import BackgroundScheduler
        sched = BackgroundScheduler(timezone="UTC")
        sched.add_job(_autoreject_job, "cron", hour=16, minute=0)   # 24:00 по Маниле (UTC+8)
        sched.start()
    yield
    if sched:
        sched.shutdown(wait=False)


app = FastAPI(title="Система создания проводок (прототип)", lifespan=lifespan)
from . import inbound, batches  # noqa: E402
app.include_router(inbound.router)
app.include_router(batches.router)


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    msg = "; ".join(f"{'.'.join(str(x) for x in e['loc'][1:])}: {e['msg']}" for e in exc.errors())
    return JSONResponse(status_code=422, content={"code": "VALIDATION_ERROR", "message": msg or "Некорректный запрос"})


@app.exception_handler(svc.DomainError)
async def domain_error(request: Request, exc: svc.DomainError):
    return JSONResponse(status_code=exc.status, content={"code": exc.code, "message": exc.message, **exc.extra})


@app.exception_handler(Exception)
async def unexpected_error(request: Request, exc: Exception):
    import logging, traceback
    logging.getLogger("uvicorn.error").error("Необработанная ошибка %s %s\n%s", request.method, request.url.path, traceback.format_exc())
    return JSONResponse(status_code=500, content={"code": "INTERNAL_ERROR", "message": f"Внутренняя ошибка сервера ({type(exc).__name__}: {exc}). Подробности в консоли сервера."})


@app.exception_handler(rules.FilterError)
async def filter_error(request: Request, exc: rules.FilterError):
    return JSONResponse(status_code=422, content={"code": "FILTER_ERROR", "message": str(exc)})


def current_user(x_user: str | None = Header(default=None), db: Session = Depends(get_db)) -> m.User:
    if not x_user:
        raise svc.DomainError("UNAUTHORIZED", "Не указан пользователь (заголовок X-User)", 401)
    u = db.scalar(select(m.User).where(m.User.username == x_user))
    if not u:
        raise svc.DomainError("UNAUTHORIZED", "Пользователь не найден", 401)
    return u


def need_admin(user: m.User):
    """Раздел «Администрирование» доступен только пользователям с правами администрирования."""
    if not user.rights:
        raise svc.DomainError("FORBIDDEN", "Раздел доступен только администратору", 403)


def need_right(user: m.User, right: str):
    if right not in user.rights:
        raise svc.DomainError("FORBIDDEN", f"Нужно право администрирования «{right}»", 403)


def posting_get(db: Session, pid: int) -> m.Posting:
    p = db.get(m.Posting, pid)
    if not p:
        raise svc.DomainError("NOT_FOUND", "Проводка не найдена", 404)
    return p


def user_dto(u: m.User) -> dict:
    return {"id": u.id, "username": u.username, "full_name": u.full_name, "department": u.department, "role": u.role,
            "limit_php": float(u.limit_php), "force_posting": u.force_posting, "novice": svc.is_novice(u),
            "special_permissions": u.special_permissions, "admin_rights": u.rights,
            "tran_codes": u.tran_codes, "controlled_departments": u.controlled_departments}


def legs_dto(db: Session, x: m.Posting) -> list[dict]:
    out = []
    for l in x.legs or []:
        code = svc.shown_restriction(db, x, l)
        out.append({**{k: v for k, v in l.items() if k != "restriction"}, **({"restriction": code, "restriction_label": svc.RESTRICTIONS[code]} if code else {})})
    return out


def posting_dto(db: Session, p: m.Posting, user: m.User, with_chat: bool = True) -> dict:
    maker = db.get(m.User, p.maker_id)
    checker = db.get(m.User, p.checker_id) if p.checker_id else None
    approver = db.get(m.User, p.approver_id) if p.approver_id else None
    pm = db.get(m.PaymentMethod, p.payment_method_id) if p.payment_method_id else None
    mine = p.maker_id == user.id
    bt = db.get(m.Batch, p.batch_id) if p.batch_id else None
    can_check = not p.batch_id and p.status == m.REVIEW and user.is_checker and user.id != p.maker_id and (
        p.checker_id == user.id or (p.checker_id is None and user.id in [u.id for u in svc.eligible_checkers(db, p)]))
    return {
        "id": p.id, "status": p.status, "tran_code": p.chain_code or p.tran_code, "head_tran_code": p.tran_code, "composite": bool(p.chain_code),
        "tran_description": (db.get(m.TranCode, p.chain_code or p.tran_code).description if db.get(m.TranCode, p.chain_code or p.tran_code) else ""),
        "purpose": p.purpose, "value_date": p.value_date.isoformat(), "department": p.department,
        "maker": maker.username, "checker": checker.username if checker else None,
        "approver": approver.username if approver else None,
        "legs": legs_dto(db, p), "restricted": svc.is_restricted(db, p, [] if svc.is_step(p) else svc.op_steps(db, p)),
        "comments": chat.dto(db, p, user) if with_chat else [], "total_php": float(p.total_php), "extra": p.extra, "force": p.force,
        "payment_method_id": p.payment_method_id, "payment_method": pm.name if pm else None,
        "payment_candidates": [{"id": c.id, "name": c.name} for c in svc.payment_candidates(db, p)] if mine and p.status in (
            m.PREPARED, m.ERROR, m.REJECTED, m.AUTO_REJECTED) else [],
        "comment": p.comment, "error_code": p.error_code, "error_text": p.error_text, "cbs_txn_id": p.cbs_txn_id,
        "is_reversal": p.is_reversal, "original_id": p.original_id, "needs_control": p.needs_control,
        "batch_id": p.batch_id, "batch_number": batches.number_of(bt) if bt else None, "batch_name": bt.name if bt else None,
        "parent_id": p.parent_id, "txn_id": p.txn_id or p.id, "step_no": p.step_no or 1, "is_step": svc.is_step(p),
        "op_status": svc.op_status(db, p) if not svc.is_step(p) else p.status,
        "steps": [step_dto(db, x, mine) for x in svc.op_steps(db, p)] if not svc.is_step(p) else [],
        "linked": [{"id": c.id, "tran_code": c.tran_code, "status": c.status, "total_php": float(c.total_php), "error_text": c.error_text}
                   for c in svc.linked_postings(db, p)],
        "created_at": p.created_at.isoformat(), "event_timestamp": p.event_timestamp.isoformat() if p.event_timestamp else None,
        "recorded_at": p.recorded_at.isoformat() if p.recorded_at else None,
        "reversible": _reversible(db, p.chain_code or p.tran_code),
        "actions": {
            "delete": mine and p.status == m.PREPARED and not p.batch_id,
            "edit": mine and p.status in (m.PREPARED, m.REJECTED, m.AUTO_REJECTED) and not p.batch_id,
            "submit": mine and p.status in (m.PREPARED, m.ERROR) and not p.batch_id,
            "open": can_check and p.checker_id is None,
            "approve": can_check and p.checker_id == user.id,
            "reject": can_check and p.checker_id == user.id,
            "reverse": p.status == m.TRANSFERRED and not p.is_reversal and (user.is_maker or user.is_checker) and _reversible(db, p.chain_code or p.tran_code),
            "retry": not p.batch_id and p.status == m.TRANSFERRED and user.id in (p.maker_id, p.approver_id) and any(x.status == m.ERROR for x in svc.op_steps(db, p)),
            "comment": with_chat and chat.can_write(db, p, user),
        } if not svc.is_step(p) else {},
    }


def step_dto(db: Session, x: m.Posting, mine: bool) -> dict:
    tc = db.get(m.TranCode, x.tran_code)
    lk = db.get(m.TranLink, x.link_id) if x.link_id else None
    pm = db.get(m.PaymentMethod, x.payment_method_id) if x.payment_method_id else None
    return {"id": x.id, "step_no": x.step_no, "tran_code": x.tran_code, "tran_description": tc.description if tc else "", "name": lk.name if lk else "",
            "status": x.status, "legs": legs_dto(db, x), "total_php": float(x.total_php or 0), "purpose": x.purpose, "error_code": x.error_code, "error_text": x.error_text,
            "cbs_txn_id": x.cbs_txn_id, "payment_method_id": x.payment_method_id, "payment_method": pm.name if pm else None,
            "payment_candidates": [{"id": c.id, "name": c.name} for c in svc.payment_candidates(db, x)] if mine and x.status in (
                m.PREPARED, m.ERROR, m.REJECTED, m.AUTO_REJECTED) else []}


def _reversible(db, code: str) -> bool:
    tc = db.get(m.TranCode, code)
    return True if tc is None else bool(tc.reversible)


# ------------------------------------------------------------------ общее
_STARTED = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


@app.get("/api/version")
def version():
    from .db import DB_URL
    return {"version": VERSION, "started_at": _STARTED, "changes": CHANGES, "db": DB_URL.replace("sqlite:///", "")}


@app.get("/api/users")
def users(db: Session = Depends(get_db)):
    return [user_dto(u) for u in db.scalars(select(m.User).order_by(m.User.id))]


@app.get("/api/me")
def me(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    n = len(svc.tasks_for(db, user))
    return {**user_dto(user), "has_tasks": n > 0, "tasks_count": n, "in_work_hours": svc.user_in_work_hours(user)}


@app.get("/api/tasks")
def tasks(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Список задач под колокольчиком: title — суть, detail — подробности, action — что сделать, route — куда перейти."""
    return svc.tasks_for(db, user)


@app.get("/api/meta")
def meta(gl: str | None = None, no_client: bool = False, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Tran-коды пользователя; no_client=1 — только коды без клиентского счёта; с параметром gl — только те, где этот счёт (GL клиента) однозначно идёт в одну сторону (дебет или кредит)."""
    out = []
    client_gls = [a.number for a in db.scalars(select(m.Account).where(m.Account.is_client == True))] if no_client else []  # noqa: E712
    for t in db.scalars(select(m.TranCode).order_by(m.TranCode.code)):
        if t.code not in (user.tran_codes or []):
            continue
        links = svc.links_for(db, t.code)
        src = t
        if t.composite:      # чистая цепочка: сторона клиентского счёта определяется первым шагом
            src = db.get(m.TranCode, links[0].child_code) if links else None
            if src is None: continue
        sides = [sd for sd, rule in (("DR", src.dr_rule), ("CR", src.cr_rule)) if gl is None or rules.rule_matches(rule, gl)]
        if gl is not None and len(sides) != 1:  # для клиентского счёта сторона должна однозначно определяться кодом
            continue
        if no_client and any(sum(rules.rule_matches(rule, g) for rule in (src.dr_rule, src.cr_rule)) == 1 for g in client_gls):
            continue    # клиент не выбран: код с клиентским счётом (дебет или кредит однозначно) не показываем, симметрично фильтру с клиентом
        out.append({"code": t.code, "description": t.description, "dr_rule": t.dr_rule, "cr_rule": t.cr_rule, "sides": sides, "composite": bool(t.composite),
                    "links": [{"child_code": l.child_code, "name": l.name} for l in links]})
    return {"tran_codes": out, "statuses": m.STATUSES}


@app.get("/api/tran-codes/{code}/fields")
def tran_fields(code: str, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    tc = db.get(m.TranCode, code)
    if not tc:
        raise svc.DomainError("NOT_FOUND", "Tran code не найден", 404)
    if not tc.field_set_id:
        return []
    fs = db.get(m.FieldSet, tc.field_set_id)
    return [{"name": it.field.name, "label": it.field.label, "mask": it.field.mask, "regex": it.field.regex, "type": it.field.ftype or "string", "options": it.field.options or [], "required": it.mode == "required",
             "display": it.mode == "display", "mode": it.mode,
             "default": ((dt.datetime.now().strftime("%Y-%m-%dT%H:%M") if it.field.ftype == "datetime" else dt.date.today().isoformat()) if it.field.default == "now()" else it.field.default)} for it in fs.items]


class AccountFilter(BaseModel):
    tran_code: str
    side: str


@app.post("/api/accounts/filter")
def accounts_filter(body: AccountFilter, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Счета для выбора: правило tran-кода пересечённое с «правами на счета» пользователя."""
    tc = db.get(m.TranCode, body.tran_code)
    if not tc:
        raise svc.DomainError("NOT_FOUND", "Tran code не найден", 404)
    rule = tc.dr_rule if body.side == "DR" else tc.cr_rule
    return [{"number": a.number, "name": a.name, "currency": a.currency, "is_client": a.is_client}
            for a in db.scalars(select(m.Account).where(m.Account.hierarchy == "detail").order_by(m.Account.number))
            if rules.rule_matches(rule, a.number) and rules.any_pattern_matches(user.account_rules or [], a.number)]


@app.get("/api/clients/search")
def clients_search(q: str, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    q = q.strip().lower()
    out = []
    for ca in db.scalars(select(m.ClientAccount)):
        if q in ca.client.name.lower() or q in ca.number:
            out.append({"client": ca.client.name, "account": ca.number, "type": ca.account_type, "gl": ca.gl,
                        "restriction": ca.restriction or "", "restriction_label": svc.RESTRICTIONS.get(ca.restriction or "", "")})
    return out


class MatchBody(BaseModel):
    legs: list[dict]


@app.post("/api/payment-methods/match")
def pm_match(body: MatchBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    legs = []
    for l in body.legs:
        gl = l.get("gl")
        if l.get("client_account"):
            ca = db.get(m.ClientAccount, l["client_account"])
            gl = ca.gl if ca else gl
        legs.append({"side": l["side"], "gl": gl})
    return [{"id": p.id, "name": p.name, "description": p.description} for p in svc.match_payment_methods(db, legs)]


# ------------------------------------------------------------------ проводки
class PostingBody(BaseModel):
    tran_code: str | None = None
    purpose: str | None = None
    value_date: str | None = None
    legs: list[dict] | None = None
    extra: dict | None = None
    payment_method_id: int | None = None
    force: bool | None = None
    steps: list[dict] | None = None       # остальные проводки цепочки: [{legs, payment_method_id?, purpose?}] по порядку шагов


@app.post("/api/postings")
def postings_create(body: PostingBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.create_posting(db, user, body.model_dump(exclude_none=True) | {"tran_code": body.tran_code or ""})
    db.commit()
    return posting_dto(db, p, user)


@app.put("/api/postings/{pid}")
def postings_update(pid: int, body: PostingBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.update_posting(db, user, posting_get(db, pid), body.model_dump(exclude_none=True))
    db.commit()
    return posting_dto(db, p, user)


@app.delete("/api/postings/{pid}")
def postings_delete(pid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    svc.delete_posting(db, user, posting_get(db, pid))
    db.commit()
    return {"deleted": pid}


class SubmitBody(BaseModel):
    force: bool = False


@app.post("/api/postings/{pid}/submit")
def postings_submit(pid: int, body: SubmitBody | None = None, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = posting_get(db, pid)
    try:
        if body and body.force and p.maker_id == user.id:   # force posting прямо с карточки (например, у реверсала по арестованному счёту)
            for x in [p] + svc.op_steps(db, p):
                x.force = True
        svc.submit_posting(db, user, p)
    except svc.DomainError:
        db.rollback()
        raise
    db.commit()
    return posting_dto(db, p, user)


class PmBody(BaseModel):
    payment_method_id: int | None = None


@app.put("/api/postings/{pid}/payment-method")
def postings_pm(pid: int, body: PmBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.set_payment_method(db, user, posting_get(db, pid), body.payment_method_id)
    db.commit()
    return posting_dto(db, p, user)


@app.post("/api/postings/{pid}/open")
def postings_open(pid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.claim_posting(db, user, posting_get(db, pid))
    db.commit()
    return posting_dto(db, p, user)


@app.post("/api/postings/{pid}/approve")
def postings_approve(pid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.approve_posting(db, user, posting_get(db, pid))
    db.commit()
    return posting_dto(db, p, user)


class RejectBody(BaseModel):
    comment: str = ""


@app.post("/api/postings/{pid}/reject")
def postings_reject(pid: int, body: RejectBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.reject_posting(db, user, posting_get(db, pid), body.comment)
    db.commit()
    return posting_dto(db, p, user)


@app.get("/api/postings/{pid}")
def postings_get(pid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = posting_get(db, pid)
    # просмотр карточки: мейкер, чекер/подходящий чекер, контролёр, либо участник реверсала
    out = posting_dto(db, p, user)
    chat.mark_read(db, user, p)          # открыл карточку: переписка прочитана
    db.commit()
    return out


class MessageBody(BaseModel):
    text: str


@app.post("/api/postings/{pid}/comments")
def postings_comment(pid: int, body: MessageBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Сообщение в переписку мейкера и чекера по проводке; писать можно и без отклонения."""
    p = posting_get(db, pid)
    chat.add(db, user, p, body.text)
    db.commit()
    return posting_dto(db, p, user)


@app.get("/api/queue")
def queue(mode: str = "all", user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    return [posting_dto(db, p, user, with_chat=False) for p in svc.queue_for(db, user, mode)]


@app.get("/api/postings")
def postings_history(mode: str = "all", only_active: bool = True, date_from: dt.date | None = None, date_to: dt.date | None = None,
                     q: str = "", sort: str = "id", desc: bool = True, page: int = 1, page_size: int = 20,
                     user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """История своих проводок постранично; по умолчанию только проводки в работе, не более 20 на странице."""
    if date_from and date_to and date_from > date_to and not only_active:
        raise svc.DomainError("VALIDATION_ERROR", "Дата «с» позже даты «по»", 422)
    size = min(max(page_size, 1), 100)
    found = svc.history_for(db, user, mode, only_active, date_from, date_to, q, sort, desc)
    page = min(max(page, 1), max((len(found) + size - 1) // size, 1))      # список мог сократиться, пока смотрели дальнюю страницу
    return {"rows": [posting_dto(db, p, user, with_chat=False) for p in found[(page - 1) * size:page * size]],
            "total": len(found), "page": page, "page_size": size}


def need_controller(user: m.User):
    if user.role != "controller":
        raise svc.DomainError("FORBIDDEN", "Страница доступна только контролёру", 403)


@app.get("/api/control/search")
def control_search(q: str = "", user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_controller(user)
    return [posting_dto(db, p, user, with_chat=False) for p in svc.control_search(db, q)]


@app.get("/api/control/filter")
def control_filter_get(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_controller(user)
    return {"q": svc.get_setting(db, f"control_filter:{user.username}", "")}


class ControlFilterBody(BaseModel):
    q: str = ""


@app.put("/api/control/filter")
def control_filter_put(body: ControlFilterBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_controller(user)
    svc.control_search(db, body.q)       # проверка синтаксиса
    svc.set_setting(db, f"control_filter:{user.username}", body.q)
    db.commit()
    return {"q": body.q}


class NamedFilterBody(BaseModel):
    name: str
    q: str = ""


@app.get("/api/control/filters")
def control_filters_list(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_controller(user)
    return svc.get_setting(db, f"control_filters:{user.username}", [])


@app.put("/api/control/filters")
def control_filters_save(body: NamedFilterBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Сохраняет именованный фильтр контролёра; имя уже есть — фильтр перезаписывается."""
    need_controller(user)
    name = body.name.strip()
    if not name or len(name) > 80:
        raise svc.DomainError("BAD_NAME", "Имя фильтра: от 1 до 80 символов")
    svc.control_search(db, body.q)
    key = f"control_filters:{user.username}"
    items = [f for f in svc.get_setting(db, key, []) if f["name"] != name] + [{"name": name, "q": body.q}]
    svc.set_setting(db, key, sorted(items, key=lambda f: f["name"].lower()))
    db.commit()
    return svc.get_setting(db, key, [])


@app.delete("/api/control/filters")
def control_filters_delete(name: str, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_controller(user)
    key = f"control_filters:{user.username}"
    svc.set_setting(db, key, [f for f in svc.get_setting(db, key, []) if f["name"] != name])
    db.commit()
    return svc.get_setting(db, key, [])


@app.get("/api/reversal/search")
def reversal_search(number: int | None = None, batch: str | None = None, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """number — номер проводки; batch — номер батча (B-2026-000012 или 12): все его операции, доступные для реверсала."""
    bid = None
    if batch and batch.strip():
        digits = batch.strip().split("-")[-1]
        if not digits.isdigit():
            raise svc.DomainError("VALIDATION_ERROR", "Номер батча: B-2026-000012 или просто число", 422)
        bid = int(digits)
    return [posting_dto(db, p, user, with_chat=False) for p in svc.find_for_reversal(db, user, number, batch_id=bid)]


@app.post("/api/postings/{pid}/reverse")
def reverse(pid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.create_reversal_operation(db, user, pid)
    db.commit()
    return posting_dto(db, p, user)


@app.post("/api/postings/{pid}/retry")
def postings_retry(pid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    p = svc.retry_operation(db, user, posting_get(db, pid))
    db.commit()
    return posting_dto(db, p, user)


# ------------------------------------------------------------------ администрирование
@app.post("/api/admin/api-clients/{cid}/key")
def issue_api_key(cid: str, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Выпускает новый ключ внешней системы. Показывается один раз; прежний ключ перестаёт работать."""
    import secrets
    need_right(user, "payment_methods_api")
    c = db.get(m.ApiClient, cid)
    if not c:
        raise svc.DomainError("NOT_FOUND", "Система не найдена", 404)
    secret = secrets.token_urlsafe(32)
    c.key_hash = inbound.hash_secret(secret)
    c.key_hint = "…" + secret[-4:]
    svc.audit(db, user.username, "api_client.key_issued", f"api_client:{cid}")
    db.commit()
    return {"key": f"{c.id}.{secret}", "hint": c.key_hint}

@app.post("/api/admin/auto-reject")
def admin_auto_reject(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_right(user, "control_settings")
    n = svc.auto_reject_expired(db)
    db.commit()
    return {"rejected": n}


@app.get("/api/admin/settings")
def get_settings(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_admin(user)
    return {s.key: s.value["v"] for s in db.scalars(select(m.Setting))}


class SettingsBody(BaseModel):
    routing_expr: str | None = None
    default_api_method: str | None = None
    batch_limit_php: float | None = None      # лимит суммы батча в PHP (0 — без лимита)
    batch_max_rows: int | None = None         # максимум строк в файле батча


@app.put("/api/admin/settings")
def put_settings(body: SettingsBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_right(user, "control_settings")
    cur = {s.key: s.value["v"] for s in db.scalars(select(m.Setting))}
    new = {**cur, **body.model_dump(exclude_none=True)}
    if body.routing_expr is not None:
        rules.check_routing_syntax(body.routing_expr)
    if body.batch_limit_php is not None and body.batch_limit_php < 0:
        raise svc.DomainError("BAD_SETTING", "Лимит батча не может быть отрицательным")
    if body.batch_max_rows is not None and not 1 <= body.batch_max_rows <= 50000:
        raise svc.DomainError("BAD_SETTING", "Максимум строк в батче: от 1 до 50 000")
    if body.default_api_method is not None and not db.get(m.ApiMethod, body.default_api_method):
        raise svc.DomainError("BAD_SETTING", f"API-метод {body.default_api_method} не найден в реестре")
    for k, v in body.model_dump(exclude_none=True).items():
        svc.set_setting(db, k, v)
    svc.audit(db, user.username, "settings.update", "settings", before=cur, after=new)
    db.commit()
    return new


class RoutingTest(BaseModel):
    expr: str
    posting_id: int | None = None
    amount_php: float = 0
    tran_code: str = ""
    maker: str = ""
    department: str = ""
    currency: str = ""
    channel: str = ""
    novice: bool = False
    force: bool = False
    rnd: float = 0.5
    batch_size: int = 0
    batch_total_php: float = 0
    batch_max_php: float = 0


@app.post("/api/admin/routing-test")
def routing_test(body: RoutingTest, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Проверка выражения на примерной проводке: возвращает 1 (к чекеру) или 0 и контекст, на котором считалось."""
    need_admin(user)
    rules.check_routing_syntax(body.expr)
    if body.posting_id:
        p = posting_get(db, body.posting_id)
        ctx = svc.routing_context(p, db.get(m.User, p.maker_id), svc.op_steps(db, p), body.rnd)
    else:
        ctx = {"amount_php": Decimal(str(body.amount_php)), "tran_code": body.tran_code, "maker": body.maker, "department": body.department,
               "debit_gl": [], "credit_gl": [], "currency": body.currency, "force": body.force, "novice": body.novice,
               "channel": body.channel, "rnd": body.rnd, "batch_size": body.batch_size,
               "batch_total_php": Decimal(str(body.batch_total_php)), "batch_max_php": Decimal(str(body.batch_max_php))}
    res = rules.routes_to_checker(body.expr, ctx)
    return {"result": 1 if res else 0, "context": {k: (float(v) if isinstance(v, Decimal) else v) for k, v in ctx.items()}}


@app.get("/api/admin/api-methods")
def api_methods(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_admin(user)
    return [_api_dump(a) for a in db.scalars(select(m.ApiMethod).order_by(m.ApiMethod.id))]


class ApiMethodBody(BaseModel):
    id: str | None = None
    name: str | None = None
    description: str | None = None
    mode: str | None = None
    url: str | None = None
    http_method: str | None = None
    active: bool | None = None
    request_template: str | None = None
    stub_response: str | None = None
    response_rules: list[dict] | None = None
    error_table: list[dict] | None = None
    retries: int | None = None


class _SampleVars(dict):
    """Пример переменных для проверки шаблона: любые extra.* считаются известными."""
    def __contains__(self, k): return dict.__contains__(self, k) or str(k).startswith("extra.")
    def __missing__(self, k): return "x"


SAMPLE_VARS = _SampleVars({
    "tran_code": "101", "purpose": "Пример", "value_date": "2026-01-01", "amount_php": 100.0, "payment_method": 1,
    "debit_gl": "2001", "credit_gl": "1001", "client_account": "7001001", "client_gl": "2001", "client_side": "DR",
    "maker": "maker", "checker": "checker", "branch": "Manila Central", "idempotency_key": "abc123",
    "event_timestamp": "2026-01-01T00:00:00", "reversal_flag": False, "original_transaction_id": "", "legs": [],
    "cbs_txn_id": "CBS-1", "error_code": "0", "error_text": ""})


def validate_api_method(vals: dict, merged: dict):
    """Проверка метода перед сохранением: режим, URL, шаблоны, правила разбора, таблица ошибок."""
    bad = lambda msg: svc.DomainError("BAD_API_METHOD", msg)  # noqa: E731
    if merged["mode"] not in ("stub", "live"):
        raise bad("Режим должен быть stub или live")
    if merged["mode"] == "live" and not str(merged["url"]).startswith(("http://", "https://")):
        raise bad("Для режима live укажите URL, начинающийся с http:// или https://")
    if not (0 <= int(merged["retries"]) <= 10):
        raise bad("Число повторов: от 0 до 10")
    for r in merged["response_rules"]:
        if not isinstance(r, dict) or not r.get("path") or not r.get("var"):
            raise bad("Каждое правило разбора ответа должно содержать path (JSONPath) и var (имя переменной)")
        try:
            registry.parse_response({}, [r])
        except Exception as e:  # noqa: BLE001
            raise bad(f"Некорректный JSONPath «{r['path']}»: {e}")
    for r in merged["error_table"]:
        if not isinstance(r, dict) or "code" not in r or r.get("action") not in ("success", "retry", "fail"):
            raise bad("Таблица ошибок: у каждой строки есть code и action (success, retry или fail)")
    for fld in ("request_template", "stub_response"):
        if fld == "stub_response" and merged["mode"] != "stub":
            continue
        try:
            registry.render_template(merged[fld], SAMPLE_VARS)
        except registry.TemplateError as e:
            raise bad(f"Шаблон «{fld}»: {e}")


API_COLS = ("id", "name", "description", "direction", "version", "active", "mode", "url", "http_method", "request_template",
            "response_rules", "error_table", "stub_response", "retries")


def _api_dump(a):
    return {k: getattr(a, k) for k in API_COLS}


@app.post("/api/admin/api-methods")
def api_method_create(body: ApiMethodBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_right(user, "payment_methods_api")
    import re as _re
    if not body.id or not _re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{1,60}", body.id):
        raise svc.DomainError("BAD_API_METHOD", "Идентификатор: латиница, цифры и «_», начинается с буквы, например CBS_LOAN_PAY")
    if db.get(m.ApiMethod, body.id):
        raise svc.DomainError("DUPLICATE", f"Метод {body.id} уже есть в реестре")
    base = dict(name=body.id, description="", mode="stub", url="", http_method="POST", active=True, retries=2,
                request_template="{}", stub_response="{}", response_rules=[], error_table=[])
    base.update({k: v for k, v in body.model_dump(exclude_none=True).items() if k != "id"})
    validate_api_method(base, base)
    a = m.ApiMethod(id=body.id, version=1, direction="outbound", **base)
    db.add(a)
    svc.audit(db, user.username, "api_method.create", f"api:{body.id}", after=base)
    db.commit()
    return _api_dump(a)


@app.put("/api/admin/api-methods/{mid}")
def api_method_put(mid: str, body: ApiMethodBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_right(user, "payment_methods_api")
    a = db.get(m.ApiMethod, mid)
    if not a:
        raise svc.DomainError("NOT_FOUND", "Метод не найден", 404)
    before = _api_dump(a)
    changes = {k: v for k, v in body.model_dump(exclude_none=True).items() if k != "id"}
    validate_api_method(changes, {**before, **changes})
    for k, v in changes.items():
        setattr(a, k, v)
    a.version = (a.version or 0) + 1
    svc.audit(db, user.username, "api_method.update", f"api:{mid}", before=before, after=changes)
    db.commit()
    return _api_dump(a)


@app.delete("/api/admin/api-methods/{mid}")
def api_method_delete(mid: str, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_right(user, "payment_methods_api")
    a = db.get(m.ApiMethod, mid)
    if not a:
        raise svc.DomainError("NOT_FOUND", "Метод не найден", 404)
    used = [pm.name for pm in db.scalars(select(m.PaymentMethod).where(m.PaymentMethod.api_method_id == mid))]
    if used or svc.get_setting(db, "default_api_method", "") == mid:
        raise svc.DomainError("IN_USE", "Нельзя удалить: метод используется " + (
            f"в платёжных методах ({', '.join(used)})" if used else "как метод по умолчанию"), 409)
    before = _api_dump(a)
    db.delete(a)
    svc.audit(db, user.username, "api_method.delete", f"api:{mid}", before=before)
    db.commit()
    return {"deleted": mid}


class TestBody(BaseModel):
    posting_id: int | None = None
    variables: dict | None = None


@app.post("/api/admin/api-methods/{mid}/test")
def api_method_test(mid: str, body: TestBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Кнопка «Тест»: подставляет пример проводки, показывает запрос и разобранный ответ."""
    need_right(user, "payment_methods_api")
    a = db.get(m.ApiMethod, mid)
    if not a:
        raise svc.DomainError("NOT_FOUND", "Метод не найден", 404)
    if body.variables is not None:
        variables = body.variables
    else:
        p = posting_get(db, body.posting_id) if body.posting_id else db.scalar(select(m.Posting).order_by(m.Posting.id.desc()))
        if not p:
            raise svc.DomainError("NO_SAMPLE", "Нет проводки для примера: укажите variables или создайте проводку")
        variables = svc.api_variables(p, db.get(m.User, p.maker_id))
    try:
        res = registry.call_method(a, variables)
    except registry.TemplateError as e:
        raise svc.DomainError("TEMPLATE_ERROR", str(e))
    return {"request": res.request, "response": res.response, "parsed": res.variables, "ok": res.ok,
            "attempts": res.attempts, "action": res.action}


@app.get("/api/admin/catalogs")
def catalogs_list(user: m.User = Depends(current_user)):
    need_admin(user)
    return catalogs.listing()


@app.get("/api/admin/catalogs/{cid}")
def catalog_rows(cid: str, q: str | None = None, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    return catalogs.rows(db, user, cid, q)


@app.post("/api/admin/catalogs/{cid}")
def catalog_create(cid: str, body: dict, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    return catalogs.create(db, user, cid, body)


@app.put("/api/admin/catalogs/{cid}/{key}")
def catalog_update(cid: str, key: str, body: dict, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    return catalogs.update(db, user, cid, key, body)


@app.delete("/api/admin/catalogs/{cid}/{key}")
def catalog_delete(cid: str, key: str, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    return catalogs.delete(db, user, cid, key)


@app.get("/api/admin/audit")
def audit_list(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_admin(user)
    rows = db.scalars(select(m.Audit).order_by(m.Audit.id.desc()).limit(200))
    return [{"ts": a.ts.isoformat(), "user": a.user, "action": a.action, "obj": a.obj, "before": a.before, "after": a.after}
            for a in rows]


# ------------------------------------------------------------------ статика (собранный интерфейс)
if STATIC.exists():
    app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/{path:path}")
    def spa(path: str):
        f = STATIC / path
        nocache = {"Cache-Control": "no-store"}   # index.html не кэшируем, файлы в /assets имеют хэш в имени
        if path and f.is_file():
            return FileResponse(f, headers=nocache)
        return FileResponse(STATIC / "index.html", headers=nocache)
