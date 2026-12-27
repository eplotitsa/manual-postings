"""Загрузка батчей проводок из Excel.

Один лист; строка файла = пара «дебет → кредит» с суммой; строки с одним ref образуют операцию (многоплечевую или цепочку по полю step).
Каждая операция проверяется теми же правилами, что на экране проводок и в API (services.validate_operation), от имени мейкера, загрузившего файл.
Режим «всё или ничего»: ошибка в любой строке или на уровне батча не пропускает файл дальше. Весь файл проверяет один чекер.
Проверка работает «вхолостую»: проводки создаются только после подтверждения мейкера.
"""
from __future__ import annotations
import datetime as dt
import hashlib
import io
import os
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal, InvalidOperation

from fastapi import APIRouter, Depends, Header, Request, Response
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from . import models as m, rules, services as svc
from .db import SessionLocal, get_db

BASE_COLS = ["ref", "step", "tran_code", "dr_account", "cr_account", "amount", "ccy", "value_date", "purpose", "payment_method"]
REQUIRED_COLS = ["ref", "tran_code", "dr_account", "cr_account", "amount"]
COL_HELP = {
    "ref": "Номер операции в файле (обязательно, уникальный, до 40 символов). Строки с одним ref образуют одну операцию",
    "step": "Номер шага цепочки tran-кодов, по умолчанию 1",
    "tran_code": "Tran-код этого шага (обязательно)",
    "dr_account": "Счёт дебета: номер клиентского счёта или GL (обязательно)",
    "cr_account": "Счёт кредита: номер клиентского счёта или GL (обязательно)",
    "amount": "Сумма, положительное число, не более 2 знаков после запятой (обязательно)",
    "ccy": "Валюта счетов (необязательно; если указана, должна совпадать с валютой счетов)",
    "value_date": "Дата валютирования ГГГГ-ММ-ДД, по умолчанию сегодня",
    "purpose": "Назначение платежа",
    "payment_method": "Название платёжного метода (нужно, если подходит несколько)",
}
DEFAULT_MAX_ROWS = 5000
MAX_BYTES = 10 * 1024 * 1024
STATUS_LABEL = {
    m.B_VALIDATING: "Идёт проверка", m.B_VALIDATED: "Проверен, ждёт подтверждения", m.B_INVALID: "Есть ошибки, нужен новый файл",
    m.B_SUBMITTING: "Создаются проводки", m.B_REVIEW: "На проверке у чекера", m.B_PROCESSING: "Передаётся в АБС",
    m.B_COMPLETED: "Выполнен", m.B_PROCESSING_ERROR: "Остановлен: отказ АБС", m.B_REJECTED: "Отклонён чекером",
    m.B_CANCELLED: "Отменён", m.B_EXPIRED: "Истёк (не проверен до конца дня)",
}


class BatchFormatError(svc.DomainError):
    def __init__(self, message: str, code: str = "BATCH_FORMAT"):
        super().__init__(code, message, 422)


def number_of(b: m.Batch) -> str:
    return f"B-{(b.created_at or dt.datetime.utcnow()).year}-{b.id:06d}"


# ------------------------------------------------------------------ разбор файла
def _cell(v) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if v.time() == dt.time(0) else v.isoformat(sep=" ")[:16]
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() else repr(v)
    return str(v).strip()


def parse_xlsx(content: bytes, max_rows: int) -> tuple[list[str], list[tuple[int, dict]]]:
    """Возвращает колонки и непустые строки [(номер строки Excel, {колонка: текст})]. Ошибки файла целиком — BatchFormatError."""
    if len(content) > MAX_BYTES:
        raise BatchFormatError(f"Файл больше {MAX_BYTES // 1024 // 1024} МБ", "BATCH_TOO_LARGE")
    if not content.startswith(b"PK"):
        raise BatchFormatError("Нужен файл Excel в формате .xlsx")
    from openpyxl import load_workbook
    try:
        wb = load_workbook(io.BytesIO(content), read_only=True, data_only=False)
    except Exception:
        raise BatchFormatError("Не удалось прочитать файл: это не .xlsx или файл повреждён")
    try:
        if len(wb.sheetnames) != 1:
            raise BatchFormatError(f"В файле должен быть один лист, найдено листов: {len(wb.sheetnames)}")
        ws = wb[wb.sheetnames[0]]
        it = ws.iter_rows(values_only=True)
        head_raw = next(it, None)
        if not head_raw:
            raise BatchFormatError("Лист пустой: в первой строке должны быть названия колонок")
        cols: list[str] = []
        for h in head_raw:
            t = _cell(h)
            cols.append(("f:" + t[2:].strip()) if t.lower().startswith("f:") else t.lower())
        while cols and cols[-1] == "":
            cols.pop()
        if len(set(cols)) != len(cols) or "" in cols:
            raise BatchFormatError("В заголовке есть пустые или повторяющиеся колонки")
        missing = [c for c in REQUIRED_COLS if c not in cols]
        if missing:
            raise BatchFormatError(f"Не хватает обязательных колонок: {', '.join(missing)}")
        unknown = [c for c in cols if c not in BASE_COLS and not (c.startswith("f:") and len(c) > 2)]
        if unknown:
            raise BatchFormatError(f"Неизвестные колонки: {', '.join(unknown)}. Допустимы: {', '.join(BASE_COLS)} и f:<имя поля>")
        rows: list[tuple[int, dict]] = []
        for n, r in enumerate(it, start=2):
            vals = [_cell(x) for x in list(r)[:len(cols)]]
            vals += [""] * (len(cols) - len(vals))
            if not any(vals):
                continue
            rows.append((n, dict(zip(cols, vals))))
            if len(rows) > max_rows:
                raise BatchFormatError(f"В файле больше {max_rows} строк", "BATCH_TOO_LARGE")
        if not rows:
            raise BatchFormatError("В файле нет строк с данными")
        return cols, rows
    finally:
        wb.close()


# ------------------------------------------------------------------ разбор строк в операции
class Op:
    def __init__(self, ref: str, rows: list[m.BatchRow]):
        self.ref, self.rows = ref, rows
        self.data: dict | None = None
        self.failed = False
        self.p: m.Posting | None = None
        self.steps: list[m.Posting] = []


def _fail(row: m.BatchRow, code: str, text: str):
    if row.status != "invalid":
        row.status, row.error_code, row.error_text = "invalid", code, text[:500]


class RowParser:
    def __init__(self, db: Session, user: m.User):
        self.db, self.user = db, user
        self._acct: dict[str, tuple | None] = {}
        self.pm_by_name: dict[str, list[int]] = {}
        for pm in db.scalars(select(m.PaymentMethod)):
            self.pm_by_name.setdefault(pm.name, []).append(pm.id)

    def acct(self, num: str):
        if num not in self._acct:
            res = None
            ca = self.db.get(m.ClientAccount, num)
            if ca:
                gl = self.db.get(m.Account, ca.gl)
                res = ({"client_account": num}, gl.currency if gl else None) if gl else None
            else:
                a = self.db.get(m.Account, num)
                if a:
                    res = ({"gl": num}, a.currency)
            self._acct[num] = res
        return self._acct[num]

    def parse_row(self, row: m.BatchRow) -> dict | None:
        """Проверка одной строки (форматы, счета, сумма). Возвращает нормализованные значения или None, если строка с ошибкой."""
        d = row.data
        for k, v in d.items():
            if isinstance(v, str) and v.startswith("="):
                _fail(row, "FORMULA_NOT_ALLOWED", f"Колонка {k}: формулы не принимаются, введите значение")
                return None
        ref = d.get("ref", "")
        if not ref:
            _fail(row, "FIELD_REQUIRED", "Колонка ref: не заполнена")
            return None
        if len(ref) > 40:
            _fail(row, "FIELD_INVALID", "Колонка ref: не более 40 символов")
            return None
        step_raw = d.get("step", "") or "1"
        if not re.fullmatch(r"\d{1,2}", step_raw) or int(step_raw) < 1:
            _fail(row, "FIELD_INVALID", f"Колонка step: «{step_raw}» не номер шага (1, 2, 3...)")
            return None
        for c in ("tran_code", "dr_account", "cr_account", "amount"):
            if not d.get(c):
                _fail(row, "FIELD_REQUIRED", f"Колонка {c}: не заполнена")
                return None
        try:
            amount = Decimal(d["amount"].replace(" ", "").replace(",", "."))
        except InvalidOperation:
            _fail(row, "BAD_AMOUNT", f"Сумма «{d['amount']}» не является числом")
            return None
        if not amount.is_finite() or amount <= 0:
            _fail(row, "BAD_AMOUNT", "Сумма должна быть положительным числом")
            return None
        if amount.as_tuple().exponent < -2:
            _fail(row, "BAD_AMOUNT", f"Сумма «{d['amount']}»: не более 2 знаков после запятой")
            return None
        dr, cr = self.acct(d["dr_account"]), self.acct(d["cr_account"])
        for label, num, a in (("дебета", d["dr_account"], dr), ("кредита", d["cr_account"], cr)):
            if a is None:
                _fail(row, "ACCOUNT_NOT_FOUND", f"Счёт {label} {num} не найден (ни клиентский счёт, ни счёт плана счетов)")
                return None
        ccy = d.get("ccy", "").upper()
        if ccy and (dr[1] != ccy or cr[1] != ccy):
            _fail(row, "CCY_MISMATCH", f"Валюта {ccy} не совпадает с валютой счетов (дебет {dr[1]}, кредит {cr[1]})")
            return None
        vd = d.get("value_date", "")
        if vd:
            try:
                dt.date.fromisoformat(vd[:10])
            except ValueError:
                _fail(row, "FIELD_INVALID", f"Колонка value_date: «{vd}», нужна дата ГГГГ-ММ-ДД")
                return None
        pm = d.get("payment_method", "")
        pm_id = None
        if pm:
            ids = self.pm_by_name.get(pm, [])
            if len(ids) != 1:
                _fail(row, "PAYMENT_METHOD_UNKNOWN", f"Платёжный метод «{pm}» " + ("не найден" if not ids else "неоднозначен"))
                return None
            pm_id = ids[0]
        return {"ref": ref, "step": int(step_raw), "tran_code": d["tran_code"], "dr": dr[0], "cr": cr[0], "amount": amount,
                "value_date": vd[:10] if vd else "", "purpose": d.get("purpose", ""), "pm_id": pm_id,
                "extra": {k[2:]: v for k, v in d.items() if k.startswith("f:") and v != ""}}


def _agg_legs(norms: list[dict]) -> list[dict]:
    """Строки шага → плечи; одинаковые счета с одной стороны складываются."""
    acc: dict[tuple, dict] = {}
    for n in norms:
        for side, spec in (("DR", n["dr"]), ("CR", n["cr"])):
            key = (side, spec.get("client_account") or spec.get("gl"))
            if key in acc:
                acc[key]["amount"] = acc[key]["amount"] + n["amount"]
            else:
                acc[key] = {"side": side, **spec, "amount": n["amount"]}
    return [{**l, "amount": str(l["amount"])} for l in acc.values()]


def build_ops(db: Session, user: m.User, rows: list[m.BatchRow]) -> list[Op]:
    """Разбирает строки и собирает операции: данные для build_operation. Ошибки раскладываются по строкам."""
    parser = RowParser(db, user)
    norm: dict[int, dict] = {}
    for r in rows:
        r.status, r.error_code, r.error_text, r.warning = "parsed", "", "", ""
        n = parser.parse_row(r)
        if n:
            norm[r.id] = n
            r.ref, r.step = n["ref"], n["step"]
        else:
            r.ref = (r.data.get("ref") or "")[:60]
    groups: list[Op] = []
    closed: set[str] = set()
    for r in rows:
        ref = r.ref
        if groups and groups[-1].ref == ref:
            groups[-1].rows.append(r)
            continue
        if ref and ref in closed:
            _fail(r, "ROW_REF_SCATTERED", f"Строки операции {ref} должны идти подряд, а эта строка стоит отдельно")
        if groups:
            closed.add(groups[-1].ref)
        groups.append(Op(ref, [r]))
    for op in groups:
        if any(r.status == "invalid" for r in op.rows):
            op.failed = True
            continue
        ns = [(r, norm[r.id]) for r in op.rows]
        by_step: dict[int, list] = {}
        for r, n in ns:
            by_step.setdefault(n["step"], []).append((r, n))
        if sorted(by_step) != list(range(1, len(by_step) + 1)):
            _fail(op.rows[0], "STEP_SEQUENCE", f"Шаги операции {op.ref} должны идти без пропусков: 1, 2, 3... Найдены: {', '.join(map(str, sorted(by_step)))}")
            op.failed = True
            continue

        def pick(items, key, what):
            val, first = "", None
            for r, n in items:
                v = n[key]
                if v in ("", None):
                    continue
                if first is None:
                    val, first = v, r
                elif v != val:
                    _fail(r, "ROW_CONFLICT", f"{what}: значение «{v}» отличается от строки {first.row_no} той же операции")
                    return None, True
            return val, False

        head_items = by_step[1]
        bad = False
        tc, c1 = pick(head_items, "tran_code", "tran_code")
        vd, c2 = pick(head_items, "value_date", "value_date")
        pur, c3 = pick(head_items, "purpose", "purpose")
        pmid, c4 = pick(head_items, "pm_id", "payment_method")
        bad = c1 or c2 or c3 or c4
        extra: dict = {}
        for r, n in head_items:
            for k, v in n["extra"].items():
                if k in extra and extra[k] != v:
                    _fail(r, "ROW_CONFLICT", f"Поле f:{k}: значение «{v}» отличается от другой строки той же операции")
                    bad = True
                extra.setdefault(k, v)
        steps_in = []
        for sn in range(2, len(by_step) + 1):
            items = by_step[sn]
            stc, e1 = pick(items, "tran_code", f"tran_code шага {sn}")
            spur, e2 = pick(items, "purpose", f"purpose шага {sn}")
            spm, e3 = pick(items, "pm_id", f"payment_method шага {sn}")
            _, e4 = pick(items, "value_date", f"value_date шага {sn}")
            bad = bad or e1 or e2 or e3 or e4
            for r, n in items:                       # дата и доп. поля общие для всей операции: на шагах 2+ допускаются только те же значения
                if (n["value_date"] and vd and n["value_date"] != vd) or any(extra.get(k) not in (None, v) for k, v in n["extra"].items()):
                    _fail(r, "ROW_CONFLICT", "Дата валютирования и доп. поля общие для всей операции: они должны совпадать со строкой шага 1")
                    bad = True
                extra.update({k: v for k, v in n["extra"].items() if k not in extra})
            steps_in.append({"tran_code": stc or None, "legs": _agg_legs([n for _, n in items]), "purpose": spur or None, "payment_method_id": spm or None})
        if bad:
            op.failed = True
            continue
        op.data = {"tran_code": tc, "purpose": pur, "value_date": vd or None, "legs": _agg_legs([n for _, n in head_items]),
                   "extra": extra, "payment_method_id": pmid or None, "steps": steps_in}
        if not op.data["value_date"]:
            op.data.pop("value_date")
    return groups


def _mark_pending(op: Op):
    for r in op.rows:
        if r.status != "invalid":
            r.status, r.error_text = "pending", "Не проверена: в другой строке этой операции есть ошибка"


def _first_row_of_step(op: Op, step: int) -> m.BatchRow:
    for r in op.rows:
        if (r.step or 1) == step:
            return r
    return op.rows[0]


# ------------------------------------------------------------------ проверка (без записи проводок)
def _setting_int(db: Session, key: str, default: int) -> int:
    try:
        v = int(svc.get_setting(db, key, default) or default)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _eligible_ids(db: Session, op: Op, cache: dict) -> set[int]:
    ids: set[int] | None = None
    for x in [op.p] + op.steps:
        key = (x.tran_code, x.chain_code, x.department, x.maker_id, tuple(sorted({l["gl"] for l in x.legs})),
               any(l.get("is_client_gl") and not l.get("client_account") for l in x.legs))
        if key not in cache:
            cache[key] = {u.id for u in svc._eligible_one(db, x) if "batch_review" in (u.special_permissions or [])}
        ids = cache[key] if ids is None else ids & cache[key]
    return ids or set()


def _inbound_names(db: Session, op: Op):
    """Доп. поля из файла должны входить в набор доп. полей tran-кода (как в API): неизвестные и «только отображение» отклоняются."""
    from .inbound import _check_extra_names
    tc = db.get(m.TranCode, op.data["tran_code"])
    if "channel" in op.data["extra"]:
        raise svc.DomainError("CHANNEL_RESERVED", "Канал у проводок батча всегда Batch и заполняется системой: уберите колонку f:channel из файла")
    _check_extra_names(db, tc, op.data["extra"])
    if tc and tc.field_set_id and any(it.field.name == "channel" for it in db.get(m.FieldSet, tc.field_set_id).items):
        op.data["extra"]["channel"] = "Batch"       # поле «Канал» в наборе tran-кода (в том числе обязательное) заполняется значением Batch


def validate_batch(db: Session, batch_id: int) -> None:
    b = db.get(m.Batch, batch_id)
    user = db.get(m.User, b.maker_id)
    db.info["client_gls"] = [a.number for a in db.scalars(select(m.Account).where(m.Account.is_client == True))]  # noqa: E712
    rows = list(db.scalars(select(m.BatchRow).where(m.BatchRow.batch_id == b.id).order_by(m.BatchRow.row_no)))
    b.stage, b.progress_total, b.progress_done = "Проверка строк", len(rows), 0
    db.commit()
    ops = build_ops(db, user, rows)
    elig_cache: dict = {}
    eligible: set[int] | None = None
    total = Decimal(0)
    max_php = Decimal(0)
    seen: dict[tuple, m.BatchRow] = {}
    done = 0
    for op in ops:
        done += len(op.rows)
        if op.failed:
            _mark_pending(op)
            continue
        try:
            _inbound_names(db, op)
            op.p, op.steps = svc.build_operation(db, user, {**op.data, "batch_id": b.id})     # в базу не пишется: только проверка
            svc.validate_operation(db, user, op.p, op.steps)
        except svc.DomainError as e:
            op.failed = True
            _fail(_first_row_of_step(op, int(e.extra.get("step", 1))), e.code, e.message)
            _mark_pending(op)
            continue
        for r in op.rows:
            r.status = "valid"
        allp = [op.p] + op.steps
        total += sum((x.total_php for x in allp), Decimal(0))
        max_php = max(max_php, max(x.total_php for x in allp))
        ids = _eligible_ids(db, op, elig_cache)
        eligible = ids if eligible is None else eligible & ids
        if len(op.rows) == 1:                        # подозрение на дубль: те же счета, сумма, дата и назначение в другой операции
            n = op.rows[0].data
            key = (n.get("tran_code"), n.get("dr_account"), n.get("cr_account"), n.get("amount"), n.get("value_date"), n.get("purpose"))
            if key in seen:
                op.rows[0].warning = f"Похоже на строку {seen[key].row_no}: те же счета, сумма, дата и назначение"
            else:
                seen[key] = op.rows[0]
        if done % 200 < len(op.rows):
            b.progress_done = done
            db.commit()
    errs: list[dict] = []
    if b.expected_count is not None and b.expected_count != len(ops):
        errs.append({"code": "BATCH_TOTALS_MISMATCH", "message": f"Контрольные итоги не сходятся: ожидалось операций {b.expected_count}, в файле {len(ops)}"})
    bad_rows = sum(1 for r in rows if r.status == "invalid")
    all_valid = not bad_rows
    if b.expected_total is not None and all_valid and abs(b.expected_total - total) > Decimal("0.01"):
        errs.append({"code": "BATCH_TOTALS_MISMATCH", "message": f"Контрольные итоги не сходятся: ожидалась сумма дебетов {b.expected_total} PHP, в файле {total} PHP"})
    limit = Decimal(str(svc.get_setting(db, "batch_limit_php", 0) or 0))
    if limit > 0 and total > limit:
        errs.append({"code": "BATCH_LIMIT_EXCEEDED", "message": f"Лимит суммы батча превышен: {total} PHP при лимите {limit} PHP"})
    eligible = eligible or set()
    if any(not o.failed for o in ops):
        if b.explicit_checker:
            if b.checker_id not in eligible:
                chk = db.get(m.User, b.checker_id)
                errs.append({"code": "CHECKER_NOT_ELIGIBLE", "message": f"Чекер «{chk.username if chk else '?'}» не может проверить весь файл: проверьте его право «Проверка батчей», tran-коды, права на счета и подразделение"})
        elif not eligible:
            errs.append({"code": "NO_CHECKER", "message": "Нет чекера, который может проверить весь файл целиком (право «Проверка батчей», tran-коды, права на счета и подразделение по всем строкам). Разделите файл или обратитесь к администратору"})
    b.row_count, b.op_count = len(rows), len(ops)
    b.error_rows = bad_rows
    b.warn_rows = sum(1 for r in rows if r.warning)
    b.total_php, b.max_php = total, max_php
    b.batch_errors = errs
    b.eligible = sorted(eligible)
    b.status = m.B_INVALID if (bad_rows or errs) else m.B_VALIDATED
    b.stage, b.progress_done = "", len(rows)
    svc.audit(db, "system", "batch.validate", f"batch:{b.id}", after={"status": b.status, "rows": len(rows), "ops": len(ops), "error_rows": bad_rows, "errors": [e["code"] for e in errs]})
    db.info.pop("client_gls", None)


# ------------------------------------------------------------------ подтверждение: создание проводок и маршрутизация
def submit_batch(db: Session, batch_id: int) -> None:
    b = db.get(m.Batch, batch_id)
    user = db.get(m.User, b.maker_id)
    db.info["client_gls"] = [a.number for a in db.scalars(select(m.Account).where(m.Account.is_client == True))]  # noqa: E712
    rows = list(db.scalars(select(m.BatchRow).where(m.BatchRow.batch_id == b.id).order_by(m.BatchRow.row_no)))
    if db.scalar(select(func.count()).select_from(m.Posting).where(m.Posting.batch_id == b.id)):
        raise svc.DomainError("BATCH_ALREADY_CREATED", "Проводки этого батча уже созданы", 409)
    b.stage, b.progress_total, b.progress_done = "Создание проводок", len(rows), 0
    db.commit()
    ops = build_ops(db, user, rows)
    built: list[Op] = []
    problem = None
    for op in ops:
        try:
            if op.failed:
                raise svc.DomainError("ROW_INVALID", next((r.error_text for r in op.rows if r.status == "invalid"), "Ошибка в строке"))
            _inbound_names(db, op)
            op.p, op.steps = svc.build_operation(db, user, {**op.data, "idempotency_key": f"batch:{b.id}:{op.ref}", "batch_id": b.id})
            svc.validate_operation(db, user, op.p, op.steps)
            built.append(op)
        except svc.DomainError as e:
            _fail(_first_row_of_step(op, int(e.extra.get("step", 1))), e.code, e.message)
            problem = problem or f"Строка {_first_row_of_step(op, int(e.extra.get('step', 1))).row_no}: {e.message}"
    if problem:
        db.rollback()
        b = db.get(m.Batch, batch_id)
        b.status, b.stage = m.B_INVALID, ""
        b.batch_errors = [{"code": "STATE_CHANGED", "message": f"Данные изменились с момента проверки: {problem}. Исправьте файл и загрузите заново"}]
        b.error_rows = 1
        svc.audit(db, "system", "batch.submit_failed", f"batch:{b.id}", after={"problem": problem})
        db.info.pop("client_gls", None)
        return
    now = dt.datetime.utcnow()
    seed_ms = int(now.timestamp() * 1000)
    rnd = svc.draw_rnd(seed_ms)
    all_p = [x for op in built for x in [op.p] + op.steps]
    ctx = {"amount_php": max(x.total_php for x in all_p), "tran_code": sorted({op.p.chain_code or op.p.tran_code for op in built}),
           "maker": user.username, "department": user.department, "debit_gl": [l["gl"] for x in all_p for l in x.legs if l["side"] == "DR"],
           "credit_gl": [l["gl"] for x in all_p for l in x.legs if l["side"] == "CR"], "currency": ",".join(sorted({l["ccy"] for x in all_p for l in x.legs})),
           "force": False, "novice": svc.is_novice(user), "channel": "Batch", "rnd": rnd,
           "batch_size": len(built), "batch_total_php": b.total_php, "batch_max_php": b.max_php}
    try:
        routed = rules.routes_to_checker(svc.get_setting(db, "routing_expr", ""), ctx)
    except rules.FilterError:
        routed = True                                   # ошибка в выражении не должна пропускать батч без контроля
    needs = bool(routed or b.explicit_checker)
    b.needs_control, b.rnd = needs, rnd
    by_ref_row: dict[tuple, m.BatchRow] = {}
    for r in rows:
        by_ref_row.setdefault((r.ref, r.step or 1), r)
    for op in built:
        for x in [op.p] + op.steps:
            x.event_timestamp, x.needs_control = now, needs
            x.status = m.REVIEW if needs else m.PREPARED
            x.checker_id = b.checker_id if b.explicit_checker else None
        svc.persist_operation(db, op.p, op.steps)
        for x in [op.p] + op.steps:
            by_ref_row[(op.ref, x.step_no or 1)].posting_id = x.id
    for r in rows:
        if r.posting_id is None:                        # дополнительные строки шага: проводка шага та же
            r.posting_id = by_ref_row[(r.ref, r.step or 1)].posting_id
    b.submitted_at = now
    b.status = m.B_REVIEW if needs else m.B_PROCESSING
    b.stage, b.progress_done = "", len(rows)
    svc.audit(db, user.username, "batch.submit", f"batch:{b.id}", after={"control": needs, "ops": len(built), "rnd": rnd, "rnd_seed_ms": seed_ms,
                                                                        "total_php": float(b.total_php)})
    db.info.pop("client_gls", None)


# ------------------------------------------------------------------ исполнение в АБС
def execute_batch(db: Session, batch_id: int) -> None:
    b = db.get(m.Batch, batch_id)
    maker = db.get(m.User, b.maker_id)
    approver = db.get(m.User, b.approver_id) if b.approver_id else None
    heads = list(db.scalars(select(m.Posting).where(m.Posting.batch_id == b.id, (m.Posting.parent_id.is_(None)) | (m.Posting.step_no < 2)).order_by(m.Posting.id)))
    b.status, b.stage, b.progress_total = m.B_PROCESSING, "Передача в АБС", len(heads)
    db.commit()
    done = 0
    for h in heads:
        steps = svc.op_steps(db, h)
        if not (h.status == m.TRANSFERRED and all(s.status == m.TRANSFERRED for s in steps)):
            svc.execute_operation(db, h, maker, checker=approver)
            steps = svc.op_steps(db, h)
        failed = next((x for x in [h] + steps if x.status != m.TRANSFERRED), None)
        if failed:
            b.status, b.stage, b.progress_done = m.B_PROCESSING_ERROR, "", done
            b.finished_at = None
            svc.audit(db, "system", "batch.error", f"batch:{b.id}", after={"posting": h.id, "error_code": failed.error_code, "error_text": failed.error_text})
            db.commit()
            return
        done += 1
        if done % 50 == 0:
            b.progress_done = done
            db.commit()
    b.status, b.stage, b.progress_done, b.finished_at = m.B_COMPLETED, "", len(heads), dt.datetime.utcnow()
    svc.audit(db, "system", "batch.complete", f"batch:{b.id}", after={"ops": len(heads)})


# ------------------------------------------------------------------ фоновые задачи
JOBS = {"validate": validate_batch, "submit": submit_batch, "execute": execute_batch}
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="batch")


def _run(job: str, batch_id: int):
    with SessionLocal() as db:
        try:
            JOBS[job](db, batch_id)
            db.commit()
            if job == "submit" and db.get(m.Batch, batch_id).status == m.B_PROCESSING:     # контроль не нужен: сразу в АБС
                enqueue("execute", batch_id)
        except Exception as e:                           # не оставляем батч в промежуточном статусе
            db.rollback()
            import logging, traceback
            logging.getLogger("uvicorn.error").error("Ошибка батча %s (%s)\n%s", batch_id, job, traceback.format_exc())
            b = db.get(m.Batch, batch_id)
            if b:
                msg = f"Внутренняя ошибка ({type(e).__name__}: {e})"
                if job == "validate":
                    b.status, b.batch_errors = m.B_INVALID, [{"code": "INTERNAL_ERROR", "message": msg}]
                elif job == "submit":
                    b.status, b.batch_errors = m.B_INVALID, [{"code": "INTERNAL_ERROR", "message": msg + ". Проводки не созданы"}]
                else:
                    b.status = m.B_PROCESSING_ERROR
                    b.batch_errors = [{"code": "INTERNAL_ERROR", "message": msg}]
                b.stage = ""
                db.commit()


def enqueue(job: str, batch_id: int):
    if os.environ.get("BATCH_SYNC") == "1":              # тесты: без фонового потока
        _run(job, batch_id)
    else:
        _executor.submit(_run, job, batch_id)


def recover():
    """После перезапуска сервера доводит незавершённые батчи: проверка и исполнение повторяются, создание проводок откатилось вместе с процессом."""
    with SessionLocal() as db:
        for b in db.scalars(select(m.Batch).where(m.Batch.status.in_([m.B_VALIDATING, m.B_SUBMITTING, m.B_PROCESSING]))):
            job = {"validating": "validate", "processing": "execute", "submitting": "submit"}[b.status]
            if job == "submit":
                if db.scalar(select(func.count()).select_from(m.Posting).where(m.Posting.batch_id == b.id)):
                    job = "execute" if not b.needs_control else None
                    if job is None:
                        b.status = m.B_REVIEW
                else:
                    b.status = m.B_VALIDATED
                    job = None
            if job:
                enqueue(job, b.id)
        db.commit()


# ------------------------------------------------------------------ права и видимость
def can_upload(user: m.User) -> bool:
    return user.is_maker and "batch_upload" in (user.special_permissions or [])


def can_review(user: m.User) -> bool:
    return user.is_checker and "batch_review" in (user.special_permissions or [])


def has_menu(user: m.User) -> bool:
    return can_upload(user) or can_review(user)


def need_menu(user: m.User):
    if not has_menu(user):
        raise svc.DomainError("FORBIDDEN", "Нет права «Загрузка батчей» или «Проверка батчей»", 403)


def can_view(b: m.Batch, user: m.User) -> bool:
    if b.maker_id == user.id:
        return True
    if not can_review(user):
        return False
    return user.id in (b.checker_id, b.approver_id) or (b.status == m.B_REVIEW and b.checker_id is None and user.id in (b.eligible or []) and b.maker_id != user.id)


def visible_batches(db: Session, user: m.User) -> list[m.Batch]:
    return [b for b in db.scalars(select(m.Batch).order_by(m.Batch.id.desc())) if can_view(b, user) and (b.maker_id != user.id or can_upload(user) or can_review(user))]


def has_batch_tasks(db: Session, user: m.User) -> bool:
    return bool(batch_tasks(db, user))


def get_batch(db: Session, user: m.User, bid: int) -> m.Batch:
    b = db.get(m.Batch, bid)
    if not b or not can_view(b, user):
        raise svc.DomainError("NOT_FOUND", "Батч не найден", 404)
    return b


# ------------------------------------------------------------------ действия
def upload(db: Session, user: m.User, content: bytes, file_name: str, name: str, checker: str | None, expected_count: int | None,
           expected_total: Decimal | None, parent: int | None) -> m.Batch:
    if not can_upload(user):
        raise svc.DomainError("FORBIDDEN", "У вас нет права «Загрузка батчей»", 403)
    if not svc.user_in_work_hours(user):
        raise svc.DomainError("OUTSIDE_WORK_HOURS", "Рабочий режим нарушен", 403)
    prev = None
    if parent:
        prev = db.get(m.Batch, parent)
        if not prev or prev.maker_id != user.id:
            raise svc.DomainError("NOT_FOUND", "Исправлять можно только свой батч", 404)
        if not can_reupload(db, prev):
            raise svc.DomainError("BAD_STATUS", f"Батч {number_of(prev)} нельзя заменить исправленным файлом: это возможно для батча с ошибками, отклонённого или истёкшего, если он ещё не исправлен", 409)
    cols, parsed = parse_xlsx(content, _setting_int(db, "batch_max_rows", DEFAULT_MAX_ROWS))
    h = hashlib.sha256(content).hexdigest()
    dup = db.scalar(select(m.Batch).where(m.Batch.file_hash == h, m.Batch.status != m.B_CANCELLED).order_by(m.Batch.id))
    if dup and prev and dup.id == prev.id:
        raise svc.DomainError("BATCH_FILE_UNCHANGED", f"Файл не изменился по сравнению с батчем {number_of(prev)}. Исправьте строки и загрузите исправленный файл", 409,
                              extra={"batch_id": dup.id})
    if dup:
        raise svc.DomainError("BATCH_DUPLICATE_FILE", f"Этот файл уже загружен: батч {number_of(dup)} (статус «{STATUS_LABEL[dup.status]}»). Повторная загрузка того же файла запрещена: исправьте файл или отмените прежний батч", 409,
                              extra={"batch_id": dup.id})
    chk = None
    if checker:
        chk = db.scalar(select(m.User).where(m.User.username == checker.strip()))
        if not chk or not can_review(chk) or chk.id == user.id:
            raise svc.DomainError("CHECKER_UNKNOWN", f"Чекер «{checker}» не найден среди пользователей с правом «Проверка батчей»", 422)
    if prev and not chk and prev.checker_id:          # исправление уходит тому же чекеру, который видел замечания
        c0 = db.get(m.User, prev.checker_id)
        if c0 and can_review(c0) and c0.id != user.id:
            chk = c0
    if prev and not (name or "").strip():
        name = prev.name
    b = m.Batch(maker_id=user.id, name=(name or "").strip()[:100] or file_name[:100], file_name=file_name[:300], file_hash=h, file_blob=content,
                status=m.B_VALIDATING, created_at=dt.datetime.utcnow(), expected_count=expected_count, expected_total=expected_total,
                columns=cols, row_count=len(parsed), checker_id=chk.id if chk else None, explicit_checker=bool(chk), parent_batch_id=parent,
                stage="Проверка строк", progress_total=len(parsed))
    db.add(b)
    db.flush()
    db.add_all([m.BatchRow(batch_id=b.id, row_no=n, data=d, ref=(d.get("ref") or "")[:60]) for n, d in parsed])
    svc.audit(db, user.username, "batch.upload", f"batch:{b.id}", after={"file": file_name, "rows": len(parsed), "hash": h[:16], "replaces": parent})
    return b


REUPLOADABLE = (m.B_INVALID, m.B_REJECTED, m.B_EXPIRED)


def next_version(db: Session, b: m.Batch) -> m.Batch | None:
    """Исправленный батч, загруженный взамен этого (последний не отменённый)."""
    return db.scalar(select(m.Batch).where(m.Batch.parent_batch_id == b.id, m.Batch.status != m.B_CANCELLED).order_by(m.Batch.id.desc()))


def can_reupload(db: Session, b: m.Batch) -> bool:
    return b.status in REUPLOADABLE and next_version(db, b) is None


def chain(db: Session, b: m.Batch) -> list[m.Batch]:
    """Прежние версии батча, от самой ранней; сам батч не входит."""
    out, seen, cur = [], {b.id}, b
    while cur.parent_batch_id and cur.parent_batch_id not in seen:
        cur = db.get(m.Batch, cur.parent_batch_id)
        if not cur:
            break
        seen.add(cur.id)
        out.append(cur)
    return out[::-1]


def _ops_by_ref(db: Session, b: m.Batch) -> dict[str, list]:
    out: dict[str, list] = {}
    for r in db.scalars(select(m.BatchRow).where(m.BatchRow.batch_id == b.id).order_by(m.BatchRow.row_no)):
        out.setdefault(r.ref, []).append({k: v for k, v in (r.data or {}).items() if k != "ref"})
    return out


def changes_vs_parent(db: Session, b: m.Batch) -> dict | None:
    """Что изменилось в исправленном файле по сравнению с прежней версией: операции (ref) новые, изменённые, удалённые."""
    if not b.parent_batch_id:
        return None
    prev = db.get(m.Batch, b.parent_batch_id)
    if not prev:
        return None
    old, new = _ops_by_ref(db, prev), _ops_by_ref(db, b)
    return {"changed": [r for r in new if r in old and old[r] != new[r]], "added": [r for r in new if r not in old],
            "removed": [r for r in old if r not in new]}


def _cas(db: Session, bid: int, frm: list[str], to: str) -> bool:
    res = db.execute(update(m.Batch).where(m.Batch.id == bid, m.Batch.status.in_(frm)).values(status=to))
    return res.rowcount == 1


def submit(db: Session, user: m.User, b: m.Batch):
    if b.maker_id != user.id:
        raise svc.DomainError("FORBIDDEN", "Подтвердить отправку может только мейкер батча", 403)
    if not svc.user_in_work_hours(user):
        raise svc.DomainError("OUTSIDE_WORK_HOURS", "Рабочий режим нарушен", 403)
    if b.status == m.B_INVALID:
        raise svc.DomainError("BATCH_INVALID", "В файле есть ошибки: режим «всё или ничего» не пропускает такой батч. Исправьте файл и загрузите заново", 409)
    if not _cas(db, b.id, [m.B_VALIDATED], m.B_SUBMITTING):
        raise svc.DomainError("BAD_STATUS", "Отправить можно только проверенный батч без ошибок", 409)
    db.commit()
    enqueue("submit", b.id)


def cancel(db: Session, user: m.User, b: m.Batch):
    if b.maker_id != user.id:
        raise svc.DomainError("FORBIDDEN", "Отменить может только мейкер батча", 403)
    if not _cas(db, b.id, [m.B_VALIDATED, m.B_INVALID], m.B_CANCELLED):
        raise svc.DomainError("BAD_STATUS", "Отменить можно только батч, который ещё не отправлен", 409)
    b.finished_at = dt.datetime.utcnow()
    svc.audit(db, user.username, "batch.cancel", f"batch:{b.id}")


def claim(db: Session, user: m.User, b: m.Batch):
    if b.status != m.B_REVIEW:
        raise svc.DomainError("BAD_STATUS", "Батч не на проверке", 409)
    if b.checker_id and b.checker_id != user.id:
        raise svc.DomainError("CLAIMED", "Батч уже открыл другой чекер", 409)
    if not b.checker_id:
        if not can_review(user) or user.id == b.maker_id or user.id not in (b.eligible or []):
            raise svc.DomainError("NOT_ELIGIBLE", "Вы не можете проверять этот батч", 403)
        b.checker_id = user.id
        db.execute(update(m.Posting).where(m.Posting.batch_id == b.id).values(checker_id=user.id))
        svc.audit(db, user.username, "batch.claim", f"batch:{b.id}")


def approve(db: Session, user: m.User, b: m.Batch):
    if b.status != m.B_REVIEW or b.checker_id != user.id:
        raise svc.DomainError("FORBIDDEN", "Подтвердить может только чекер, закрепивший батч", 403)
    svc.check_restrictions_before_execute(db, list(db.scalars(select(m.Posting).where(m.Posting.batch_id == b.id))))
    if not _cas(db, b.id, [m.B_REVIEW], m.B_PROCESSING):
        raise svc.DomainError("BAD_STATUS", "Батч не на проверке", 409)
    b.approver_id = user.id
    db.execute(update(m.Posting).where(m.Posting.batch_id == b.id).values(approver_id=user.id))
    svc.audit(db, user.username, "batch.approve", f"batch:{b.id}")
    db.commit()
    enqueue("execute", b.id)


def can_comment(b: m.Batch, user: m.User) -> bool:
    """Писать в переписку батча могут мейкер и чекер, закрепивший батч (или одобривший его)."""
    return b.status != m.B_CANCELLED and (user.id == b.maker_id or (can_review(user) and user.id in (b.checker_id, b.approver_id)))


def add_comment(db: Session, user: m.User, b: m.Batch, text: str, refs: list[str] | None, kind: str = "comment") -> m.BatchComment:
    if not can_comment(b, user):
        raise svc.DomainError("FORBIDDEN", "Писать в переписку батча могут его мейкер и чекер, открывший батч для проверки", 403)
    text = (text or "").strip()
    if not text:
        raise svc.DomainError("COMMENT_REQUIRED", "Введите текст сообщения")
    if len(text) > 2000:
        raise svc.DomainError("VALIDATION_ERROR", "Сообщение не длиннее 2000 символов")
    refs = list(dict.fromkeys(str(r) for r in (refs or []) if str(r).strip()))
    if refs:
        known = {r.ref for r in db.scalars(select(m.BatchRow).where(m.BatchRow.batch_id == b.id))}
        unknown = [r for r in refs if r not in known]
        if unknown:
            raise svc.DomainError("UNKNOWN_REF", f"В батче нет операций: {', '.join(unknown)}", 422)
    c = m.BatchComment(batch_id=b.id, author_id=user.id, ts=dt.datetime.utcnow(), text=text, refs=refs, kind=kind)
    db.add(c)
    db.flush()
    mark_read(db, user, b, c.id)
    svc.audit(db, user.username, "batch.comment", f"batch:{b.id}", after={"refs": refs, "kind": kind})
    return c


def mark_read(db: Session, user: m.User, b: m.Batch, last_id: int | None = None):
    if last_id is None:
        last_id = db.scalar(select(func.max(m.BatchComment.id)).where(m.BatchComment.batch_id == b.id)) or 0
    r = db.scalar(select(m.BatchRead).where(m.BatchRead.batch_id == b.id, m.BatchRead.user_id == user.id))
    if r is None:
        db.add(m.BatchRead(batch_id=b.id, user_id=user.id, last_id=last_id))
    elif last_id > r.last_id:
        r.last_id = last_id


def reject(db: Session, user: m.User, b: m.Batch, comment: str, row_comments: list[dict], refs: list[str] | None = None):
    """Отклонить батч целиком. Нужен комментарий: в самом запросе или ранее написанный этим чекером в переписке батча."""
    if b.status != m.B_REVIEW or b.checker_id != user.id:
        raise svc.DomainError("FORBIDDEN", "Отклонить может только чекер, закрепивший батч", 403)
    for x in row_comments or []:                    # прежний формат: комментарии по строкам превращаются в сообщения переписки
        if str(x.get("comment", "")).strip():
            add_comment(db, user, b, str(x["comment"]), [str(x.get("ref", ""))])
    if comment.strip():
        add_comment(db, user, b, comment, refs, kind="reject")
    mine = list(db.scalars(select(m.BatchComment).where(m.BatchComment.batch_id == b.id, m.BatchComment.author_id == user.id).order_by(m.BatchComment.id)))
    if not mine:
        raise svc.DomainError("COMMENT_REQUIRED", "Перед отклонением напишите комментарий: общий к батчу или к отмеченным проводкам")
    general = next((c.text for c in reversed(mine) if not c.refs), "")
    by_ref: dict[str, str] = {}
    for c in mine:
        for r in c.refs or []:
            by_ref[r] = c.text                       # последнее сообщение по операции
    ref_of = {r.posting_id: r.ref for r in db.scalars(select(m.BatchRow).where(m.BatchRow.batch_id == b.id)) if r.posting_id}
    for p in db.scalars(select(m.Posting).where(m.Posting.batch_id == b.id)):
        head_id = p.parent_id or p.id
        ref = ref_of.get(p.id) or ref_of.get(head_id)
        p.status, p.checker_id = m.REJECTED, user.id
        p.comment = (by_ref.get(ref) or general or "Батч отклонён: см. переписку по батчу")[:1000]
    b.status, b.comment, b.finished_at = m.B_REJECTED, (comment.strip() or general or mine[-1].text)[:1000], dt.datetime.utcnow()
    svc.audit(db, user.username, "batch.reject", f"batch:{b.id}", after={"comment": b.comment, "commented_refs": sorted(by_ref)})


def comments_dto(db: Session, b: m.Batch, user: m.User) -> list[dict]:
    """Переписка батча вместе с перепиской прежних версий (исправленный файл продолжает разговор)."""
    out = []
    for v in chain(db, b) + [b]:
        for c in db.scalars(select(m.BatchComment).where(m.BatchComment.batch_id == v.id).order_by(m.BatchComment.id)):
            a = db.get(m.User, c.author_id)
            out.append({"id": c.id, "author": a.username, "author_name": a.full_name, "role": "мейкер" if c.author_id == v.maker_id else "чекер",
                        "ts": c.ts.isoformat(), "text": c.text, "refs": c.refs or [], "kind": c.kind, "mine": c.author_id == user.id,
                        "batch_id": v.id, "batch_number": number_of(v), "earlier": v.id != b.id})
    return out


def unread_for(db: Session, user: m.User) -> list[tuple[m.Batch, list[m.BatchComment]]]:
    """Батчи, где пользователь участвует (мейкер, чекер, подтвердивший), с непрочитанными сообщениями от других."""
    out = []
    q = select(m.Batch).where((m.Batch.maker_id == user.id) | (m.Batch.checker_id == user.id) | (m.Batch.approver_id == user.id))
    for b in db.scalars(q):
        last = db.scalar(select(m.BatchRead.last_id).where(m.BatchRead.batch_id == b.id, m.BatchRead.user_id == user.id)) or 0
        new = list(db.scalars(select(m.BatchComment).where(m.BatchComment.batch_id == b.id, m.BatchComment.id > last,
                                                            m.BatchComment.author_id != user.id).order_by(m.BatchComment.id)))
        if new:
            out.append((b, new))
    return out


def unread_for_batch(db: Session, user: m.User, b: m.Batch):
    last = db.scalar(select(m.BatchRead.last_id).where(m.BatchRead.batch_id == b.id, m.BatchRead.user_id == user.id)) or 0
    new = list(db.scalars(select(m.BatchComment).where(m.BatchComment.batch_id == b.id, m.BatchComment.id > last, m.BatchComment.author_id != user.id)))
    return [(b, new)] if new else []


def batch_tasks(db: Session, user: m.User) -> list[dict]:
    """Задачи по батчам для колокольчика: что случилось и что сделать."""
    out = []
    route = lambda b: {"page": "batch", "id": b.id}  # noqa: E731
    money = lambda v: f"{float(v or 0):,.2f}".replace(",", " ")  # noqa: E731
    if can_review(user):
        for b in db.scalars(select(m.Batch).where(m.Batch.status == m.B_REVIEW).order_by(m.Batch.id)):
            if b.maker_id != user.id and (b.checker_id == user.id or (b.checker_id is None and user.id in (b.eligible or []))):
                mk = db.get(m.User, b.maker_id)
                out.append({"kind": "batch_review", "title": f"Батч {number_of(b)} ждёт проверки" + (" (закреплён за вами)" if b.checker_id == user.id else ""),
                            "detail": f"{b.name} · {b.op_count} операций · {money(b.total_php)} PHP · мейкер {mk.username}",
                            "action": "Откройте батч" + (", проверьте строки и одобрите или отклоните его" if b.checker_id == user.id else " для проверки: он закрепится за вами"),
                            "route": route(b), "ts": (b.submitted_at or b.created_at).isoformat()})
    for b in db.scalars(select(m.Batch).where(m.Batch.status.in_([m.B_VALIDATED, m.B_PROCESSING_ERROR])).order_by(m.Batch.id)):
        if b.status == m.B_VALIDATED and b.maker_id == user.id:
            out.append({"kind": "batch_confirm", "title": f"Батч {number_of(b)} проверен, ошибок нет",
                        "detail": f"{b.name} · {b.op_count} операций · {money(b.total_php)} PHP. Проводки ещё не созданы",
                        "action": "Подтвердите отправку или отмените батч", "route": route(b), "ts": b.created_at.isoformat()})
        if b.status == m.B_PROCESSING_ERROR and user.id in (b.maker_id, b.approver_id):
            bad = db.scalar(select(m.Posting).where(m.Posting.batch_id == b.id, m.Posting.status == m.ERROR).order_by(m.Posting.id))
            why = f"проводка №{bad.id}: {bad.error_code} {bad.error_text}".strip() if bad else "; ".join(e["message"] for e in b.batch_errors or [])
            out.append({"kind": "batch_error", "title": f"Батч {number_of(b)} остановлен: отказ АБС",
                        "detail": why, "action": "Устраните причину и нажмите «Продолжить с упавшей строки»", "route": route(b),
                        "ts": (b.submitted_at or b.created_at).isoformat()})
    for b in db.scalars(select(m.Batch).where(m.Batch.maker_id == user.id, m.Batch.status.in_(REUPLOADABLE)).order_by(m.Batch.id)):
        if not can_reupload(db, b) or b.status == m.B_REJECTED and any(x for x, _ in unread_for_batch(db, user, b)):
            continue
        why = {m.B_INVALID: f"Файл не прошёл проверку: строк с ошибками {b.error_rows}" + (f"; {b.batch_errors[0]['message']}" if b.batch_errors else ""),
               m.B_REJECTED: f"Чекер отклонил батч: {b.comment}", m.B_EXPIRED: b.comment or "Батч не проверен до конца дня"}[b.status]
        out.append({"kind": "batch_fix", "title": f"Батч {number_of(b)} нужно исправить", "detail": f"{b.name} · {why}",
                    "action": "Исправьте строки в Excel (список ошибок и замечаний на карточке и в отчёте) и нажмите «Загрузить исправленный файл»",
                    "route": route(b), "ts": (b.finished_at or b.created_at).isoformat()})
    for b, new in unread_for(db, user):
        last = new[-1]
        a = db.get(m.User, last.author_id)
        what = {"reject": "отклонил батч", "approve": "одобрил батч"}.get(last.kind, "написал")
        out.append({"kind": "batch_message", "title": f"Батч {number_of(b)}: {a.username} {what}" + (f" (новых сообщений: {len(new)})" if len(new) > 1 else ""),
                    "detail": (f"[{', '.join(last.refs)}] " if last.refs else "") + last.text[:200],
                    "action": "Откройте батч, прочитайте переписку и ответьте" if b.status not in (m.B_REJECTED,) else "Исправьте файл и нажмите на карточке батча «Загрузить исправленный файл»",
                    "route": route(b), "ts": last.ts.isoformat()})
    return out


def retry(db: Session, user: m.User, b: m.Batch):
    if user.id not in (b.maker_id, b.approver_id):
        raise svc.DomainError("FORBIDDEN", "Продолжить может мейкер батча или его чекер", 403)
    svc.check_restrictions_before_execute(db, list(db.scalars(select(m.Posting).where(m.Posting.batch_id == b.id))))
    if not _cas(db, b.id, [m.B_PROCESSING_ERROR], m.B_PROCESSING):
        raise svc.DomainError("BAD_STATUS", "Продолжать нечего: батч не остановлен на отказе АБС", 409)
    svc.audit(db, user.username, "batch.retry", f"batch:{b.id}")
    db.commit()
    enqueue("execute", b.id)


# ------------------------------------------------------------------ представление
def _counts(db: Session, b: m.Batch) -> dict:
    heads = (m.Posting.parent_id.is_(None)) | (m.Posting.step_no < 2)
    out = {s: n for s, n in db.execute(select(m.Posting.status, func.count()).where(m.Posting.batch_id == b.id, heads).group_by(m.Posting.status))}
    err_steps = db.scalar(select(func.count()).select_from(m.Posting).where(m.Posting.batch_id == b.id, m.Posting.status == m.ERROR, m.Posting.step_no >= 2)) or 0
    out["error_steps"] = err_steps
    return out


def batch_dto(db: Session, b: m.Batch, user: m.User) -> dict:
    maker = db.get(m.User, b.maker_id)
    chk = db.get(m.User, b.checker_id) if b.checker_id else None
    apr = db.get(m.User, b.approver_id) if b.approver_id else None
    mine = b.maker_id == user.id
    rev = can_review(user) and not mine
    return {
        "id": b.id, "number": number_of(b), "name": b.name, "file_name": b.file_name, "status": b.status, "status_label": STATUS_LABEL[b.status],
        "maker": maker.username, "maker_name": maker.full_name, "checker": chk.username if chk else None, "approver": apr.username if apr else None,
        "explicit_checker": b.explicit_checker, "created_at": b.created_at.isoformat(), "submitted_at": b.submitted_at.isoformat() if b.submitted_at else None,
        "finished_at": b.finished_at.isoformat() if b.finished_at else None, "row_count": b.row_count, "op_count": b.op_count, "error_rows": b.error_rows,
        "warn_rows": b.warn_rows, "total_php": float(b.total_php or 0), "max_php": float(b.max_php or 0),
        "expected_count": b.expected_count, "expected_total": float(b.expected_total) if b.expected_total is not None else None,
        "batch_errors": b.batch_errors or [], "needs_control": b.needs_control, "comment": b.comment, "parent_batch_id": b.parent_batch_id,
        "parent_number": number_of(db.get(m.Batch, b.parent_batch_id)) if b.parent_batch_id and db.get(m.Batch, b.parent_batch_id) else None,
        "next_batch": (lambda n: {"id": n.id, "number": number_of(n), "status_label": STATUS_LABEL[n.status]} if n else None)(next_version(db, b)),
        "progress": {"stage": b.stage, "done": b.progress_done, "total": b.progress_total},
        "counts": _counts(db, b) if b.status in (m.B_REVIEW, m.B_PROCESSING, m.B_COMPLETED, m.B_PROCESSING_ERROR, m.B_REJECTED, m.B_EXPIRED, m.B_SUBMITTING) else {},
        "actions": {
            "submit": mine and b.status == m.B_VALIDATED,
            "cancel": mine and b.status in (m.B_VALIDATED, m.B_INVALID),
            "claim": rev and b.status == m.B_REVIEW and b.checker_id is None and user.id in (b.eligible or []),
            "approve": rev and b.status == m.B_REVIEW and b.checker_id == user.id,
            "reject": rev and b.status == m.B_REVIEW and b.checker_id == user.id,
            "retry": b.status == m.B_PROCESSING_ERROR and user.id in (b.maker_id, b.approver_id),
            "comment": can_comment(b, user),
            "reupload": mine and can_upload(user) and can_reupload(db, b),
        },
        "comments": comments_dto(db, b, user),
    }


def _ref_comments(db: Session, b: m.Batch) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    names = {}
    ids = [v.id for v in chain(db, b)] + [b.id]       # замечания к прежним версиям тоже видны у операции
    for c in db.scalars(select(m.BatchComment).where(m.BatchComment.batch_id.in_(ids)).order_by(m.BatchComment.id)):
        if c.author_id not in names:
            names[c.author_id] = db.get(m.User, c.author_id).username
        for r in c.refs or []:
            out.setdefault(r, []).append(f"{names[c.author_id]}: {c.text}")
    return out


def rows_dto(db: Session, b: m.Batch, flt: str, offset: int, limit: int) -> dict:
    q = select(m.BatchRow).where(m.BatchRow.batch_id == b.id)
    if flt == "errors":
        q = q.where(m.BatchRow.status == "invalid")
    elif flt == "warnings":
        q = q.where(m.BatchRow.warning != "")
    total = db.scalar(select(func.count()).select_from(q.subquery())) or 0
    page = list(db.scalars(q.order_by(m.BatchRow.row_no).offset(offset).limit(limit)))
    pst = {pid: s for pid, s in db.execute(select(m.Posting.id, m.Posting.status).where(m.Posting.id.in_([r.posting_id for r in page if r.posting_id])))}
    rc = _ref_comments(db, b)
    return {"total": total, "offset": offset, "rows": [
        {"row_no": r.row_no, "ref": r.ref, "step": r.step, "data": r.data, "status": r.status, "error_code": r.error_code, "error_text": r.error_text,
         "warning": r.warning, "posting_id": r.posting_id, "posting_status": pst.get(r.posting_id), "comments": rc.get(r.ref, [])} for r in page]}


def _safe(ws, row, col, v, numeric=False):
    c = ws.cell(row=row, column=col)
    if numeric and v not in ("", None):
        try:
            c.value = float(Decimal(str(v)))
            return
        except InvalidOperation:
            pass
    c.value = v
    if isinstance(v, str):
        c.data_type = "s"        # текст, начинающийся с = + - @, не должен стать формулой


def report_xlsx(db: Session, b: m.Batch) -> bytes:
    from openpyxl import Workbook
    from openpyxl.styles import Font
    wb = Workbook()
    ws = wb.active
    ws.title = "Отчёт"
    cols = list(b.columns or [])
    extra = ["статус", "код_ошибки", "описание_ошибки", "предупреждение", "проводка_№", "статус_проводки", "переписка_по_операции"]
    for i, c in enumerate(cols + extra, 1):
        ws.cell(row=1, column=i, value=c).font = Font(bold=True)
    rows = list(db.scalars(select(m.BatchRow).where(m.BatchRow.batch_id == b.id).order_by(m.BatchRow.row_no)))
    pst = {pid: s for pid, s in db.execute(select(m.Posting.id, m.Posting.status).where(m.Posting.batch_id == b.id))}
    rc = _ref_comments(db, b)
    label = {"valid": "корректна", "invalid": "ошибка", "pending": "не проверена", "parsed": "не проверена"}
    for n, r in enumerate(rows, 2):
        for i, c in enumerate(cols, 1):
            _safe(ws, n, i, r.data.get(c, ""), numeric=c in ("amount", "step"))
        for j, v in enumerate([label.get(r.status, r.status), r.error_code, r.error_text, r.warning, r.posting_id or "", pst.get(r.posting_id, ""), "\n".join(rc.get(r.ref, []))], len(cols) + 1):
            _safe(ws, n, j, v)
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def template_xlsx(db: Session, user: m.User, tran_code: str | None) -> bytes:
    from openpyxl import Workbook
    from openpyxl.comments import Comment
    from openpyxl.styles import Font
    cols = list(BASE_COLS)
    helps = dict(COL_HELP)
    if tran_code:
        if tran_code not in (user.tran_codes or []):
            raise svc.DomainError("TRAN_CODE_NOT_ALLOWED", f"У вас нет доступа к tran-коду {tran_code}", 403)
        tc = db.get(m.TranCode, tran_code)
        if not tc:
            raise svc.DomainError("NOT_FOUND", "Tran-код не найден", 404)
        if tc.field_set_id:
            for it in db.get(m.FieldSet, tc.field_set_id).items:
                if it.mode == "display":
                    continue
                cols.append(f"f:{it.field.name}")
                opts = f" Варианты: {', '.join(it.field.options)}." if it.field.options else ""
                helps[f"f:{it.field.name}"] = f"Доп. поле «{it.field.label}»" + (" (обязательно)" if it.mode == "required" else "") + "." + opts
    wb = Workbook()
    ws = wb.active
    ws.title = "Батч"
    for i, c in enumerate(cols, 1):
        cell = ws.cell(row=1, column=i, value=c)
        cell.font = Font(bold=True)
        if c in helps:
            cell.comment = Comment(helps[c], "Система проводок")
        ws.column_dimensions[cell.column_letter].width = max(12, len(c) + 4)
    if tran_code:
        ws.cell(row=2, column=cols.index("tran_code") + 1, value=tran_code)
    ws.freeze_panes = "A2"
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


# ------------------------------------------------------------------ HTTP
router = APIRouter(prefix="/api/batches", tags=["Батчи"])


def current_user(x_user: str | None = Header(default=None), db: Session = Depends(get_db)) -> m.User:
    if not x_user:
        raise svc.DomainError("UNAUTHORIZED", "Не указан пользователь (заголовок X-User)", 401)
    u = db.scalar(select(m.User).where(m.User.username == x_user))
    if not u:
        raise svc.DomainError("UNAUTHORIZED", "Пользователь не найден", 401)
    return u


XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@router.get("")
def list_batches(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    need_menu(user)
    return {"batches": [batch_dto(db, b, user) for b in visible_batches(db, user)], "can_upload": can_upload(user), "can_review": can_review(user)}


@router.get("/template")
def template(tran_code: str | None = None, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    if not can_upload(user):
        raise svc.DomainError("FORBIDDEN", "У вас нет права «Загрузка батчей»", 403)
    return Response(template_xlsx(db, user, tran_code or None), media_type=XLSX,
                    headers={"Content-Disposition": f"attachment; filename*=UTF-8''{'batch-template-' + (tran_code or 'general')}.xlsx"})


@router.get("/checkers")
def checkers(user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    if not can_upload(user):
        raise svc.DomainError("FORBIDDEN", "У вас нет права «Загрузка батчей»", 403)
    return [{"username": u.username, "full_name": u.full_name} for u in db.scalars(select(m.User).order_by(m.User.id)) if can_review(u) and u.id != user.id]


@router.post("")
async def upload_batch(request: Request, filename: str = "batch.xlsx", name: str = "", checker: str = "", expected_count: int | None = None,
                       expected_total: str = "", parent: int | None = None, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Тело запроса: содержимое .xlsx (application/octet-stream). Параметры: filename, name, checker, expected_count, expected_total, parent."""
    need_menu(user)
    content = await request.body()
    try:
        et = Decimal(expected_total.replace(",", ".")) if expected_total.strip() else None
    except InvalidOperation:
        raise svc.DomainError("VALIDATION_ERROR", "Ожидаемая сумма: нужно число", 422)

    def work():
        b = upload(db, user, content, filename, name, checker or None, expected_count, et, parent)
        db.commit()
        enqueue("validate", b.id)
        db.refresh(b)
        return batch_dto(db, b, user)
    return await run_in_threadpool(work)


@router.get("/{bid}")
def get_one(bid: int, flt: str = "all", offset: int = 0, limit: int = 200, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    b = get_batch(db, user, bid)
    out = {**batch_dto(db, b, user), "rows_page": rows_dto(db, b, flt, max(offset, 0), min(max(limit, 1), 500)), "changes": changes_vs_parent(db, b)}
    if b.maker_id == user.id or user.id in (b.checker_id, b.approver_id):
        mark_read(db, user, b)          # открыл карточку: переписка прочитана
        db.commit()
    return out


@router.get("/{bid}/report")
def report(bid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    b = get_batch(db, user, bid)
    return Response(report_xlsx(db, b), media_type=XLSX, headers={"Content-Disposition": f"attachment; filename*=UTF-8''report-{number_of(b)}.xlsx"})


@router.get("/{bid}/file")
def original_file(bid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    b = get_batch(db, user, bid)
    from urllib.parse import quote
    return Response(b.file_blob or b"", media_type=XLSX, headers={"Content-Disposition": "attachment; filename*=UTF-8''" + quote(b.file_name or "batch.xlsx")})


def _act(fn):
    def handler(bid: int, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
        b = get_batch(db, user, bid)
        try:
            fn(db, user, b)
        except svc.DomainError:
            db.rollback()
            raise
        db.commit()
        db.refresh(b)
        return batch_dto(db, b, user)
    return handler


router.add_api_route("/{bid}/submit", _act(submit), methods=["POST"])
router.add_api_route("/{bid}/cancel", _act(cancel), methods=["POST"])
router.add_api_route("/{bid}/claim", _act(claim), methods=["POST"])
router.add_api_route("/{bid}/approve", _act(approve), methods=["POST"])
router.add_api_route("/{bid}/retry", _act(retry), methods=["POST"])


class RejectBody(BaseModel):
    comment: str = ""
    refs: list[str] = []              # операции (ref), к которым относится комментарий отклонения
    row_comments: list[dict] = []     # прежний формат 0.18.0: [{ref, comment}]


class CommentBody(BaseModel):
    text: str
    refs: list[str] = []


@router.post("/{bid}/comments")
def post_comment(bid: int, body: CommentBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    """Сообщение в переписку мейкера и чекера; refs — отмеченные операции (ref). Писать можно и без отклонения батча."""
    b = get_batch(db, user, bid)
    add_comment(db, user, b, body.text, body.refs)
    db.commit()
    db.refresh(b)
    return batch_dto(db, b, user)


@router.post("/{bid}/reject")
def reject_batch(bid: int, body: RejectBody, user: m.User = Depends(current_user), db: Session = Depends(get_db)):
    b = get_batch(db, user, bid)
    try:
        reject(db, user, b, body.comment, body.row_comments, body.refs)
    except svc.DomainError:
        db.rollback()
        raise
    db.commit()
    db.refresh(b)
    return batch_dto(db, b, user)
