"""План счетов банка: загрузка иерархии (header → detailed) из coa.json и лёгкая миграция SQLite."""
import json, pathlib
from sqlalchemy import inspect, text, select
from . import models as m
from .db import engine, Base, SessionLocal

NEW_COLS = {"hierarchy": "VARCHAR(10) DEFAULT 'detail'", "parent": "VARCHAR(30)", "account_type": "VARCHAR(20) DEFAULT ''",
            "subledger_type": "VARCHAR(30) DEFAULT ''", "head_office_only": "BOOLEAN DEFAULT 0", "cash_relevant": "BOOLEAN DEFAULT 0"}


def migrate():
    if "tran_links" in inspect(engine).get_table_names():
        lcols = {c["name"] for c in inspect(engine).get_columns("tran_links")}
        with engine.begin() as cx:
            for n, ddl in {"name": "VARCHAR(200) DEFAULT ''", "debit": "VARCHAR(300) DEFAULT ''", "credit": "VARCHAR(300) DEFAULT ''",
                           "amount_mode": "VARCHAR(10) DEFAULT 'pct'", "pct_base": "VARCHAR(20) DEFAULT 'client'", "max_amount": "NUMERIC(18,2)",
                           "expr": "VARCHAR(300) DEFAULT ''", "field_name": "VARCHAR(100) DEFAULT ''", "purpose_tpl": "VARCHAR(300) DEFAULT ''",
                           "reverse_with": "BOOLEAN DEFAULT 1"}.items():
                if n not in lcols: cx.execute(text(f"ALTER TABLE tran_links ADD COLUMN {n} {ddl}"))
    fcols = {c["name"] for c in inspect(engine).get_columns("field_defs")}
    if "set_id" in fcols:    # старая схема: поле принадлежало одному набору → общий список + состав наборов
        with engine.begin() as cx:
            for n, ddl in {"editable": "BOOLEAN DEFAULT 1", "requirement": "VARCHAR(30) DEFAULT ''", "description": "VARCHAR(500) DEFAULT ''",
                           "rule": "VARCHAR(300) DEFAULT ''", "source": "VARCHAR(300) DEFAULT ''"}.items():
                if n not in fcols: cx.execute(text(f"ALTER TABLE field_defs ADD COLUMN {n} {ddl}"))
            rows = [dict(r) for r in cx.execute(text("SELECT * FROM field_defs ORDER BY id")).mappings()]
            cx.execute(text("ALTER TABLE field_defs RENAME TO field_defs_old"))
        Base.metadata.create_all(engine)
        with SessionLocal() as db:
            by_name: dict[str, int] = {}
            for i, r in enumerate(rows):
                if r["name"] not in by_name:
                    f = m.FieldDef(name=r["name"], label=r["label"], mask=r.get("mask") or "", default=r.get("default") or "", regex=r.get("regex") or "",
                                   description=r.get("description") or "", rule=r.get("rule") or "", source=r.get("source") or "")
                    db.add(f); db.flush(); by_name[r["name"]] = f.id
                mode = "display" if r.get("editable") in (0, False) else "required" if r.get("required") else "optional"
                db.add(m.FieldSetItem(set_id=r["set_id"], field_id=by_name[r["name"]], mode=mode, sort=i))
            db.commit()
        with engine.begin() as cx:
            cx.execute(text("DROP TABLE field_defs_old"))
    if "reversible" not in {c["name"] for c in inspect(engine).get_columns("tran_codes")}:
        with engine.begin() as cx:      # у существующих tran-кодов реверсал остаётся разрешённым (как было до появления опции)
            cx.execute(text("ALTER TABLE tran_codes ADD COLUMN reversible BOOLEAN DEFAULT 1"))
            cx.execute(text("UPDATE tran_codes SET reversible = 1"))
    if "composite" not in {c["name"] for c in inspect(engine).get_columns("tran_codes")}:
        with engine.begin() as cx:
            cx.execute(text("ALTER TABLE tran_codes ADD COLUMN composite BOOLEAN DEFAULT 0"))
            cx.execute(text("UPDATE tran_codes SET composite = 0"))
    fcols = {c["name"] for c in inspect(engine).get_columns("field_defs")}
    with engine.begin() as cx:
        if "ftype" not in fcols: cx.execute(text("ALTER TABLE field_defs ADD COLUMN ftype VARCHAR(10) DEFAULT 'string'"))
        if "options" not in fcols: cx.execute(text("ALTER TABLE field_defs ADD COLUMN options JSON"))
    if "restriction" not in {c["name"] for c in inspect(engine).get_columns("client_accounts")}:
        with engine.begin() as cx:
            cx.execute(text("ALTER TABLE client_accounts ADD COLUMN restriction VARCHAR(20) DEFAULT ''"))
    pcols = {c["name"] for c in inspect(engine).get_columns("postings")}
    with engine.begin() as cx:
        for n in ("parent_id", "link_id", "txn_id"):
            if n not in pcols: cx.execute(text(f"ALTER TABLE postings ADD COLUMN {n} INTEGER"))
        if "chain_code" not in pcols: cx.execute(text("ALTER TABLE postings ADD COLUMN chain_code VARCHAR(20)"))
        if "step_no" not in pcols: cx.execute(text("ALTER TABLE postings ADD COLUMN step_no INTEGER DEFAULT 1"))
        if "batch_id" not in pcols: cx.execute(text("ALTER TABLE postings ADD COLUMN batch_id INTEGER"))
        cx.execute(text("UPDATE postings SET step_no = 1 WHERE step_no IS NULL"))
        cx.execute(text("UPDATE postings SET txn_id = COALESCE(parent_id, id) WHERE txn_id IS NULL"))   # старые связанные проводки объединяются с основной в операцию
    have = {c["name"] for c in inspect(engine).get_columns("accounts")}
    with engine.begin() as cx:
        for n, ddl in NEW_COLS.items():
            if n not in have: cx.execute(text(f"ALTER TABLE accounts ADD COLUMN {n} {ddl}"))


def migrate_admin_role():
    """0.15.4: права администрирования только у роли «администратор». Мейкер с лимитом 0 и правами (демо-пользователь admin)
    и контролёр с правами становятся администраторами; у остальных ролей права очищаются, а список выводится в консоль."""
    with engine.begin() as cx:
        rows = cx.execute(text("SELECT id, username, role, limit_php, admin_rights FROM users")).fetchall()
        for uid, uname, role, lim, rights in rows:
            if role == "admin" or not rights or rights in ("[]", "null"): continue
            if (role == "maker" and not lim) or role == "controller":
                cx.execute(text("UPDATE users SET role = 'admin' WHERE id = :i"), {"i": uid})
                print(f"[миграция] {uname}: роль {role} -> admin (права администрирования сохранены)", flush=True)
            else:
                print(f"[миграция] ВНИМАНИЕ: у {uname} (роль {role}) были права администрирования {rights}: они больше не действуют. "
                      f"Заведите отдельного пользователя с ролью «администратор»", flush=True)


def migrate_role_fields(db):
    """0.18.1: поля, которые роли не нужны (лимит и force posting у чекера, подконтрольные подразделения у мейкера и т.д.), обнуляются:
    раньше они оставались в справочнике от прежней роли и сбивали с толку, хотя ни на что не влияли."""
    from . import catalogs
    for u in db.scalars(select(m.User)):
        vals = {n: getattr(u, n) for n in catalogs.ROLE_FIELDS}
        cleared = catalogs.clear_role_fields(vals, u.role)
        if cleared:
            for n in cleared:
                setattr(u, n, vals[n])
            print(f"[миграция] {u.username} ({u.role}): обнулены поля, которые этой роли не нужны: {', '.join(cleared)}", flush=True)
    db.commit()


def migrate_routing(db):
    """0.17.0: три поля (порог, вероятность, значение для новичка) заменены выражением routing_expr; старые значения переводятся в равносильное выражение."""
    from . import rules
    from .services import get_setting, set_setting
    if db.get(m.Setting, "routing_expr"):
        return
    expr = rules.routing_from_legacy(get_setting(db, "threshold_php", 500000), get_setting(db, "novice_p", 0.0), get_setting(db, "default_p", 0.4))
    set_setting(db, "routing_expr", expr)
    db.commit()
    print(f"[миграция] выражение маршрутизации на чекера: {expr}", flush=True)


def _done(db, key: str, already_present: bool) -> bool:
    """Начальная загрузка выполняется один раз за всю жизнь базы. Отметка хранится в базе, поэтому после обновления версии
    удалённые пользователем записи не возвращаются. Если данные уже есть (база от прошлой версии), просто ставим отметку."""
    if db.get(m.Setting, key):
        return True
    if already_present:
        _mark(db, key)
        return True
    return False


def _mark(db, key: str):
    if not db.get(m.Setting, key):
        db.add(m.Setting(key=key, value={"v": True}))
        db.commit()


def load_coa(db):
    """Начальная загрузка плана счетов из coa.json (один раз)."""
    if _done(db, "init.coa", bool(db.scalar(select(m.Account).where(m.Account.hierarchy == "root")))):
        return
    data = json.loads((pathlib.Path(__file__).parent / "coa.json").read_text(encoding="utf-8"))
    have = {a.number for a in db.scalars(select(m.Account))}
    for r in data:
        if r["number"] in have: continue
        ccy = "USD" if r["hierarchy"] == "detail" and r["number"][-5:-2] == "840" else "PHP"   # цифры 840 в номере — доллары
        db.add(m.Account(currency=ccy, is_client=False, **r))
    db.commit()
    _mark(db, "init.coa")


COMMON_SET = "Общие поля события"


def load_common_fields(db):
    """Общий список полей и набор «Общие поля события» из common_fields.json (один раз за жизнь базы)."""
    if _done(db, "init.common_fields", bool(db.scalar(select(m.FieldSet).where(m.FieldSet.name == COMMON_SET)))):
        return
    data = json.loads((pathlib.Path(__file__).parent / "common_fields.json").read_text(encoding="utf-8"))
    fs = m.FieldSet(name=COMMON_SET)
    db.add(fs); db.flush()
    have = {f.name: f for f in db.scalars(select(m.FieldDef))}
    for i, d in enumerate(data):
        f = have.get(d["name"])
        if not f:
            f = m.FieldDef(name=d["name"], label=d["label"], mask=d.get("mask", ""), regex=d.get("regex", ""), default=d.get("default", ""),
                           description=d.get("description", ""), rule=d.get("rule", ""), source=d.get("source", ""))
            db.add(f); db.flush()
        mode = "display" if not d.get("editable") else "required" if d.get("requirement") == "Обязательное" else "optional"
        db.add(m.FieldSetItem(set_id=fs.id, field_id=f.id, mode=mode, sort=i))
    db.commit()
    _mark(db, "init.common_fields")


def load_payment_methods(db):
    """Платёжные методы из payment_methods.json (один раз за жизнь базы; методы с уже существующим названием пропускаются)."""
    if _done(db, "init.payment_methods", False):
        return
    data = json.loads((pathlib.Path(__file__).parent / "payment_methods.json").read_text(encoding="utf-8"))
    have = {p.name for p in db.scalars(select(m.PaymentMethod))}
    for d in data:
        if d["name"] in have: continue
        db.add(m.PaymentMethod(name=d["name"], description=d["description"], dr_gls=d["dr_gls"], cr_gls=d["cr_gls"], api_method_id=None))
    db.commit()
    _mark(db, "init.payment_methods")


def cleanup_non_sb_methods(db) -> dict:
    """Один раз убирает из базы методы SFI, которые ранее загрузила программа (версия 0.11.2).
    Удаляются только записи, полностью совпадающие с загруженными из файла (название, описание, счета) и не использованные ни в одной проводке.
    Собственные и изменённые пользователем методы, а также методы, на которые ссылаются проводки, не трогаются."""
    if db.get(m.Setting, "cleanup.pm_sfi"):
        return {}
    data = json.loads((pathlib.Path(__file__).parent / "payment_methods_sfi.json").read_text(encoding="utf-8"))
    used = {i for (i,) in db.execute(select(m.Posting.payment_method_id).where(m.Posting.payment_method_id.is_not(None)).distinct())}
    removed, kept, seen = [], [], set()
    for d in data:
        for pm in db.scalars(select(m.PaymentMethod).where(m.PaymentMethod.name == d["name"])).all():
            same = pm.dr_gls == d["dr_gls"] and pm.cr_gls == d["cr_gls"] and (pm.description or "") == d["description"] and pm.api_method_id is None
            if not same or pm.id in seen:
                continue
            seen.add(pm.id)
            if pm.id in used:
                kept.append(pm.name); continue
            db.delete(pm); removed.append(pm.name)
    db.commit()
    db.add(m.Setting(key="cleanup.pm_sfi", value={"v": True, "removed": removed, "kept_used": kept}))
    db.commit()
    print(f"[БД] платёжные методы SFI убраны: {len(removed)}; оставлены, т.к. используются в проводках: {kept or 'нет'}", flush=True)
    return {"removed": removed, "kept": kept}
