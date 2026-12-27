"""Справочники: единое описание для просмотра, поиска, создания, правки и удаления в админ-экране."""
from __future__ import annotations
import datetime as dt
import re
from decimal import Decimal, InvalidOperation
from sqlalchemy import select
from sqlalchemy.orm import Session
from . import models as m, rules
from .services import DomainError, audit
from .services import RESTRICTIONS, resolve_account as svc_resolve, safe_eval as svc_eval

ROLES = ["maker", "checker", "both", "controller", "admin"]
ADMIN_RIGHTS = ["users", "trancodes", "accounts", "rates", "payment_methods_api", "control_settings", "special_permissions"]
SPECIAL = ["client_gl_without_account", "batch_upload", "batch_review"]

# Поля пользователя, которые действуют только у некоторых ролей. У остальных ролей они не показываются в форме
# и обнуляются при сохранении, чтобы в справочнике не оставалось значений, которые ни на что не влияют
# (например, лимит у чекера: лимит проверяется только у мейкера проводки).
ROLE_FIELDS = {
    "limit_php": ["maker", "both"], "force_posting": ["maker", "both"], "novice_until": ["maker", "both"],
    "work_start": ["maker", "both"], "work_end": ["maker", "both"],
    "controlled_departments": ["checker", "both"], "admin_rights": ["admin"],
    "account_rules": ["maker", "checker", "both"], "tran_codes": ["maker", "checker", "both"],
    "special_permissions": ["maker", "checker", "both"],
}
EMPTY_BY_FIELD = {"limit_php": 0, "force_posting": False, "novice_until": None, "work_start": "00:00", "work_end": "23:59"}


def clear_role_fields(vals: dict, role: str) -> list[str]:
    """Обнуляет поля, которые роли не нужны. Возвращает имена очищенных полей (для журнала аудита)."""
    cleared = []
    for name, roles in ROLE_FIELDS.items():
        if role in roles:
            continue
        empty = EMPTY_BY_FIELD.get(name, [])
        if vals.get(name) not in (None, "", [], 0, False) or name in vals:
            if vals.get(name) != empty:
                cleared.append(name)
        vals[name] = empty
    return cleared
# поле: (имя, тип, обязательное, подпись)
F = lambda n, t="str", req=False, label=None: (n, t, req, label or n)  # noqa: E731

CATALOGS = {
    "tran_codes": dict(title="Tran-коды", model=m.TranCode, key="code", right="trancodes", fields=[
        F("code", "str", True, "Код"), F("description", "str", True, "Описание"), F("field_set_id", "int", False, "Набор допполей (id)"),
        F("dr_rule", "str", False, "Правило дебета (счета)"), F("cr_rule", "str", False, "Правило кредита (счета)"),
        F("reversible", "bool", False, "Разрешить реверсал"), F("composite", "bool", False, "Чистая цепочка (без своей проводки)")]),
    "accounts": dict(title="План счетов", model=m.Account, key="number", right="accounts", fields=[
        F("number", "str", True, "Номер счёта GL"), F("name", "str", True, "Название"), F("hierarchy", "str", True, "Уровень"),
        F("parent", "str", False, "Вышестоящий счёт"), F("account_type", "str", False, "Тип счёта"), F("currency", "str", True, "Валюта"),
        F("is_client", "bool", False, "Клиентский GL"), F("subledger_type", "str", False, "Тип субучёта"),
        F("head_office_only", "bool", False, "Только для Head Office"), F("cash_relevant", "bool", False, "Кассовый")]),
    "tran_links": dict(title="Шаги цепочки tran-кода", model=m.TranLink, key="id", right="trancodes", auto_key=True, hidden=True, fields=[
        F("id", "int", False, "ID"), F("parent_code", "str", True, "Tran-код цепочки (шаг 1)"), F("child_code", "str", True, "Tran-код следующей проводки"),
        F("name", "str", False, "Название шага"), F("reverse_with", "bool", False, "Реверсировать вместе с операцией"),
        F("active", "bool", False, "Действует")]),
    "rates": dict(title="Курсы валют", model=m.Rate, key="id", right="rates", auto_key=True, fields=[
        F("id", "int", False, "ID"), F("rate_date", "date", True, "Дата"), F("currency", "str", True, "Валюта"),
        F("buy", "num", True, "Покупка"), F("sell", "num", True, "Продажа"), F("cross", "num", True, "Кросс-курс")]),
    "currencies": dict(title="Валюты", model=m.Currency, key="code", right="rates", fields=[
        F("code", "str", True, "Код"), F("iso_numeric", "str", True, "ISO-номер"), F("name", "str", False, "Название")]),
    "payment_methods": dict(title="Платёжные методы", model=m.PaymentMethod, key="id", right="payment_methods_api", auto_key=True, fields=[
        F("id", "int", False, "ID"), F("name", "str", True, "Название"), F("description", "str", False, "Описание"),
        F("dr_gls", "list", True, "GL дебета (через запятую)"), F("cr_gls", "list", True, "GL кредита (через запятую)"),
        F("api_method_id", "str", False, "API-метод (id)")]),
    "field_sets": dict(title="Наборы допполей", model=m.FieldSet, key="id", right="trancodes", auto_key=True, fields=[
        F("id", "int", False, "ID"), F("name", "str", True, "Название")]),
    "field_defs": dict(title="Список полей", model=m.FieldDef, key="id", right="trancodes", auto_key=True, fields=[
        F("id", "int", False, "ID"), F("name", "str", True, "Имя переменной"), F("label", "str", True, "Подпись"),
        F("ftype", "str", True, "Тип поля"), F("options", "list", False, "Варианты списка"),
        F("mask", "str", False, "Маска (подсказка)"), F("regex", "str", False, "Регулярное выражение"),
        F("default", "str", False, "Значение по умолчанию"), F("description", "str", False, "Описание"),
        F("rule", "str", False, "Правило валидации"), F("source", "str", False, "Как вычисляется")]),
    "field_set_items": dict(title="Состав набора", model=m.FieldSetItem, key="id", right="trancodes", auto_key=True, hidden=True, fields=[
        F("id", "int", False, "ID"), F("set_id", "int", True, "Набор (id)"), F("field_id", "int", True, "Поле (id)"),
        F("mode", "str", True, "Режим"), F("sort", "int", False, "Порядок")]),
    "clients": dict(title="Клиенты", model=m.Client, key="id", right="accounts", auto_key=True, fields=[
        F("id", "int", False, "ID"), F("name", "str", True, "Имя")]),
    "client_accounts": dict(title="Клиентские счета", model=m.ClientAccount, key="number", right="accounts", fields=[
        F("number", "str", True, "Номер счёта"), F("client_id", "int", True, "Клиент (id)"), F("account_type", "str", False, "Тип"),
        F("gl", "str", True, "GL"),
        F("restriction", "enum", False, "Статус (запрет)")]),
    "api_clients": dict(title="Внешние системы (входящий API)", model=m.ApiClient, key="id", right="payment_methods_api", fields=[
        F("id", "str", True, "Код системы"), F("name", "str", True, "Название"), F("user_login", "str", True, "Мейкер (логин)"),
        F("active", "bool", False, "Активна"), F("key_hint", "str", False, "Ключ")]),
    "users": dict(title="Пользователи и права", model=m.User, key="id", right="users", auto_key=True, fields=[
        F("id", "int", False, "ID"), F("username", "str", True, "Логин"), F("full_name", "str", True, "Имя"),
        F("email", "str", False, "Email"), F("department", "str", True, "Подразделение"),
        F("controlled_departments", "list", False, "Подконтрольные подразделения"),
        F("role", "enum", True, "Роль"), F("limit_php", "num", False, "Лимит, PHP"),
        F("account_rules", "list", False, "Права на счета"), F("tran_codes", "list", False, "Tran-коды"),
        F("force_posting", "bool", False, "Force posting"), F("novice_until", "date", False, "Новичок до"),
        F("special_permissions", "list", False, "Спец. разрешения"), F("admin_rights", "list", False, "Права администрирования"),
        F("work_start", "str", False, "Работает с (ЧЧ:ММ)"), F("work_end", "str", False, "Работает до (ЧЧ:ММ)")]),
}
ENUM_LABELS = {("client_accounts", "restriction"): RESTRICTIONS}
ENUMS = {("client_accounts", "restriction"): list(RESTRICTIONS), ("field_defs", "ftype"): ["string", "list", "date", "datetime"], ("tran_links", "amount_mode"): ["pct", "fix", "expr", "field"], ("field_set_items", "mode"): ["required", "optional", "display"], ("users", "role"): ROLES, ("accounts", "hierarchy"): ["root", "header", "detail"],
         ("accounts", "account_type"): ["", "Asset", "Liability", "Equity", "Income", "Expense"]}
HINTS = {("tran_codes", "dr_rule"): "Обязательно, кроме чистой цепочки", ("tran_codes", "cr_rule"): "Обязательно, кроме чистой цепочки", ("tran_codes", "composite"): "Отметьте, если код состоит только из шагов-кодов, которые уже есть: собственной проводки и правил счетов у него нет. Шаги добавляются ниже", ("field_defs", "ftype"): "string — строка, list — выбор из списка, date — дата, datetime — дата и время", ("field_defs", "options"): "Только для типа list: варианты через запятую, например: Да, Нет, Не применимо", ("api_clients", "user_login"): "Мейкер: от его имени создаются проводки; применяются его лимит, права на счета и tran-коды", ("users", "admin_rights"): "Только для роли «администратор». Пусто: кнопки «Администрирование» нет. Права: users (пользователи), trancodes (tran-коды, поля, цепочки), accounts (план счетов, клиенты), rates (курсы и валюты), payment_methods_api (платёжные методы, API-методы, внешние системы), control_settings (настройки контроля), special_permissions (спец. разрешения)", ("users", "special_permissions"): "Допустимо: " + ", ".join(SPECIAL), ("users", "limit_php"): "Только для мейкера: проверяется лимит мейкера проводки. У чекера, контролёра и администратора лимита нет, поле обнуляется при сохранении", ("users", "role"): "При смене роли поля, которые новой роли не нужны (лимит, force posting, новичок, часы работы, подконтрольные подразделения, права администрирования), обнуляются. Мейкер создаёт проводки, чекер их проверяет, контролёр только наблюдает за выборкой по фильтру контроля, администратор настраивает систему (проводки не создаёт и не проверяет)"}
DEFAULTS = {"api_clients": {"active": True}, "tran_codes": {"reversible": True, "composite": False}, "field_defs": {"ftype": "string"}, "tran_links": {"active": True, "reverse_with": True}, "field_set_items": {"mode": "optional", "sort": 0}, "accounts": {"hierarchy": "detail", "currency": "PHP"}, "users": {"role": "maker", "limit_php": 0, "work_start": "00:00", "work_end": "23:59", "force_posting": False}}


# ---------------------------------------------------------------- преобразование значений
def _out(v):
    if isinstance(v, Decimal): return float(v)
    if isinstance(v, (dt.date, dt.datetime)): return v.isoformat()
    return v


def _in(name, v, typ):
    if typ == "bool": return v in (True, "true", "1", 1, "да")
    if typ == "list": return [x.strip() for x in v.split(",") if x.strip()] if isinstance(v, str) else list(v or [])
    if typ == "date":
        if v in (None, ""): return None
        try: return dt.date.fromisoformat(str(v)[:10])
        except ValueError: raise DomainError("BAD_VALUE", f"Поле «{name}»: дата должна быть в формате ГГГГ-ММ-ДД")
    if typ in ("num", "int"):
        if v in ("", None): return None
        try:
            d = Decimal(str(v).replace(",", "."))
        except InvalidOperation:
            raise DomainError("BAD_VALUE", f"Поле «{name}»: ожидается число")
        return int(d) if typ == "int" else d
    return "" if v is None else str(v).strip()


def dto(o, c):
    return {n: _out(getattr(o, n)) for n, *_ in c["fields"]}


def listing():
    return [{"id": k, "title": c["title"], "key": c["key"], "auto_key": c.get("auto_key", False), "right": c["right"], "hidden": c.get("hidden", False),
             "fields": [{"name": n, "type": t, "required": r, "label": lb, "options": ENUMS.get((k, n)), "option_labels": ENUM_LABELS.get((k, n)), "hint": HINTS.get((k, n)),
                         "default": DEFAULTS.get(k, {}).get(n)}
                        for n, t, r, lb in c["fields"]]} for k, c in CATALOGS.items()]


def _cat(cid):
    if cid not in CATALOGS: raise DomainError("NOT_FOUND", "Справочник не найден", 404)
    return CATALOGS[cid]


def _key(c, raw):
    typ = next(t for n, t, *_ in c["fields"] if n == c["key"])
    try: return int(raw) if typ == "int" else str(raw)
    except ValueError: raise DomainError("BAD_VALUE", "Некорректный ключ записи")


def _get(db, c, raw):
    o = db.get(c["model"], _key(c, raw))
    if not o: raise DomainError("NOT_FOUND", "Запись не найдена", 404)
    return o


def _check_rights(user: m.User, c, write=True):
    if write and c["right"] not in user.rights:
        raise DomainError("FORBIDDEN", f"Нужно право администрирования «{c['right']}»", 403)
    if not write and not user.rights:
        raise DomainError("FORBIDDEN", "Справочники доступны только администратору", 403)


# ---------------------------------------------------------------- чтение и поиск
def rows(db: Session, user: m.User, cid: str, q: str | None = None):
    c = _cat(cid)
    _check_rights(user, c, write=False)
    out = [dto(o, c) for o in db.scalars(select(c["model"]).order_by(getattr(c["model"], c["key"])))]
    if q and q.strip():
        needle = q.strip().lower()
        out = [r for r in out if any(needle in (", ".join(v) if isinstance(v, list) else str(v)).lower() for v in r.values() if v is not None)]
    return out


# ---------------------------------------------------------------- проверки целостности
def _exists(db, model, key):
    return key is not None and db.get(model, key) is not None


def _valid_rule(name, rule):
    parts = [p.strip() for p in rule.split(",") if p.strip()]
    if not parts:
        raise DomainError("BAD_VALUE", f"Поле «{name}»: укажите хотя бы один шаблон счёта (например 1001 или 2*)")
    for p in parts:
        if p.startswith("re:"):
            try: re.compile(p[3:])
            except re.error as e: raise DomainError("BAD_VALUE", f"Поле «{name}»: некорректное регулярное выражение «{p}»: {e}")


def validate(db, cid, vals, obj, creating):
    """Проверки значений до записи; vals — уже приведённые значения."""
    g = lambda n: vals.get(n, getattr(obj, n, None) if obj is not None else None)  # noqa: E731
    err = lambda msg: (_ for _ in ()).throw(DomainError("BAD_VALUE", msg))  # noqa: E731
    if cid == "tran_codes":
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,20}", g("code") or ""): err("Код: до 20 символов, буквы, цифры, «_», «.», «-»")
        if g("field_set_id") is not None and not _exists(db, m.FieldSet, g("field_set_id")): err(f"Набор допполей {g('field_set_id')} не найден")
        if g("composite"):
            if db.scalar(select(m.TranLink).where(m.TranLink.child_code == g("code"))): err("Код сам является шагом другой цепочки: он не может быть чистой цепочкой")
            if obj is not None and not obj.composite and db.scalar(select(m.Posting).where(m.Posting.tran_code == g("code"))): err("По коду уже есть обычные проводки: сделать его чистой цепочкой нельзя")
        else:
            if not (g("dr_rule") or "").strip() or not (g("cr_rule") or "").strip(): err("Укажите правила дебета и кредита (или отметьте «Чистая цепочка»: тогда собственной проводки у кода нет, а все проводки задают шаги)")
        if (g("dr_rule") or "").strip(): _valid_rule("Правило дебета", g("dr_rule"))
        if (g("cr_rule") or "").strip(): _valid_rule("Правило кредита", g("cr_rule"))
    elif cid == "accounts":
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,30}", g("number") or ""): err("Номер счёта: до 30 символов, буквы, цифры, «_», «.», «-»")
        if not _exists(db, m.Currency, g("currency")): err(f"Валюта {g('currency')} не найдена в справочнике валют")
        h, par = g("hierarchy"), (g("parent") or None)
        if h not in ("root", "header", "detail"): err("Уровень: root, header или detail")
        if h == "root" and par: err("У корневого счёта не может быть вышестоящего")
        if h != "root" and not par: err("Укажите вышестоящий счёт")
        if par:
            pa = db.get(m.Account, par)
            if not pa: err(f"Вышестоящий счёт {par} не найден")
            if pa.hierarchy == "detail": err("Вышестоящим не может быть лицевой счёт")
            if h == "header" and pa.hierarchy != "root": err("Header-счёт подчиняется корневому счёту")
            if obj is not None and par == obj.number: err("Счёт не может быть вышестоящим для самого себя")
        if obj is not None and h == "detail" and obj.hierarchy != "detail" and db.scalar(select(m.Account).where(m.Account.parent == obj.number)):
            err("У счёта есть подчинённые — он не может стать лицевым")
        if h != "detail" and g("is_client"): err("Признак «клиентский GL» только у лицевых счетов")
        if obj is not None and not g("is_client") and db.scalar(select(m.ClientAccount).where(m.ClientAccount.gl == obj.number)):
            err("Нельзя снять признак «клиентский GL»: к счёту привязаны клиентские счета")
    elif cid == "tran_links":
        pc, cc = g("parent_code"), g("child_code")
        if not _exists(db, m.TranCode, pc): err(f"Основной tran-код {pc} не найден")
        if not _exists(db, m.TranCode, cc): err(f"Tran-код следующей проводки {cc} не найден")
        if _exists(db, m.TranCode, cc) and db.get(m.TranCode, cc).composite: err(f"Код {cc} сам чистая цепочка: вложенные цепочки не поддерживаются")
        if pc == cc: err("Шаг цепочки не может ссылаться на тот же tran-код, что и начало цепочки")
        if db.scalar(select(m.TranLink).where(m.TranLink.child_code == pc)): err(f"Код {pc} сам является шагом другой цепочки: вложенные цепочки не поддерживаются")
        if db.scalar(select(m.TranLink).where(m.TranLink.parent_code == cc)): err(f"У кода {cc} есть своя цепочка: вложенные цепочки не поддерживаются")
    elif cid == "currencies":
        if not re.fullmatch(r"[A-Z]{3}", g("code") or ""): err("Код валюты: три латинские буквы в верхнем регистре, например EUR")
        if not re.fullmatch(r"\d{3}", g("iso_numeric") or ""): err("ISO-номер: три цифры, например 978")
    elif cid == "rates":
        if not _exists(db, m.Currency, g("currency")): err(f"Валюта {g('currency')} не найдена в справочнике валют")
        for n in ("buy", "sell", "cross"):
            if g(n) is None or g(n) <= 0: err(f"Курс «{n}» должен быть положительным числом")
        dup = db.scalar(select(m.Rate).where(m.Rate.rate_date == g("rate_date"), m.Rate.currency == g("currency")))
        if dup and (obj is None or dup.id != obj.id): err("На эту дату курс этой валюты уже есть: отредактируйте его")
    elif cid == "payment_methods":
        if not g("dr_gls") or not g("cr_gls"): err("Укажите GL дебета и GL кредита")
        if g("api_method_id") and not _exists(db, m.ApiMethod, g("api_method_id")): err(f"API-метод {g('api_method_id')} не найден в реестре")
    elif cid == "field_defs":
        if not re.fullmatch(r"[a-z_][a-z0-9_]*", g("name") or ""): err("Имя переменной: латиница в нижнем регистре, цифры и «_», например invoice_no")
        ft = g("ftype") or "string"
        if ft not in ("string", "list", "date", "datetime"): err("Тип поля: string (строка), list (выбор из списка), date (дата) или datetime (дата и время)")
        if ft in ("date", "datetime") and g("default") and g("default") != "now()":
            try: (dt.date if ft == "date" else dt.datetime).fromisoformat(g("default"))
            except ValueError: err("Значение по умолчанию для даты: now() или " + ("ГГГГ-ММ-ДД" if ft == "date" else "ГГГГ-ММ-ДДTЧЧ:ММ"))
        if ft == "list":
            opts = g("options") or []
            if not opts: err("Для типа «выбор из списка» введите варианты (через запятую)")
            if len(set(opts)) != len(opts): err("Варианты списка не должны повторяться")
            if g("default") and g("default") != "now()" and g("default") not in opts: err("Значение по умолчанию должно быть одним из вариантов списка")
        if g("regex"):
            try: re.compile(g("regex"))
            except re.error as e: err(f"Регулярное выражение некорректно: {e}")
        dup = db.scalar(select(m.FieldDef).where(m.FieldDef.name == g("name")))
        if dup and (obj is None or dup.id != obj.id): err("Поле с таким именем уже есть в списке полей")
    elif cid == "api_clients":
        vals.pop("key_hint", None)                     # ключ выпускается отдельной кнопкой, вручную не задаётся
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{1,39}", g("id") or ""): err("Код системы: латиница в нижнем регистре, цифры, «_» и «-», 2–40 символов")
        u = db.scalar(select(m.User).where(m.User.username == g("user_login")))
        if not u: err(f"Пользователь «{g('user_login')}» не найден")
        if not u.is_maker: err(f"Пользователь «{u.username}» не мейкер: проводки через API создаёт мейкер")
    elif cid == "field_set_items":
        if not _exists(db, m.FieldSet, g("set_id")): err(f"Набор допполей {g('set_id')} не найден")
        if not _exists(db, m.FieldDef, g("field_id")): err(f"Поле {g('field_id')} не найдено в списке полей")
        if g("mode") not in ("required", "optional", "display"): err("Режим: required, optional или display")
        dup = db.scalar(select(m.FieldSetItem).where(m.FieldSetItem.set_id == g("set_id"), m.FieldSetItem.field_id == g("field_id")))
        if dup and (obj is None or dup.id != obj.id): err("Это поле уже входит в набор")
    elif cid == "client_accounts":
        if not _exists(db, m.Client, g("client_id")): err(f"Клиент {g('client_id')} не найден")
        acc = db.get(m.Account, g("gl"))
        if not acc: err(f"GL {g('gl')} не найден в плане счетов")
        if not acc.is_client: err(f"GL {g('gl')} не является клиентским счётом в плане счетов")
        if (g("restriction") or "") not in ("", *RESTRICTIONS): err(f"Статус счёта: пусто или {', '.join(RESTRICTIONS)}")
    elif cid == "users":
        if not re.fullmatch(r"[a-z0-9_.-]{2,50}", g("username") or ""): err("Логин: 2–50 символов, строчные латинские буквы, цифры, «_», «.», «-»")
        dup = db.scalar(select(m.User).where(m.User.username == g("username")))
        if dup and (obj is None or dup.id != obj.id): err("Пользователь с таким логином уже есть")
        if g("role") not in ROLES: err(f"Роль должна быть одной из: {', '.join(ROLES)}")
        if g("limit_php") is not None and g("limit_php") < 0: err("Лимит не может быть отрицательным")
        if vals.get("limit_php") and g("role") not in ("maker", "both"): err("Лимит действует только у мейкера: проводки создаёт мейкер, и проверяется его лимит. У остальных ролей лимит не заполняется")
        bad = [x for x in g("admin_rights") or [] if x not in ADMIN_RIGHTS]
        if bad: err(f"Неизвестные права администрирования: {', '.join(bad)}. Допустимы: {', '.join(ADMIN_RIGHTS)}")
        bad = [x for x in g("special_permissions") or [] if x not in SPECIAL]
        if bad: err(f"Неизвестные спец. разрешения: {', '.join(bad)}. Допустимы: {', '.join(SPECIAL)}")
        bad = [x for x in g("tran_codes") or [] if not _exists(db, m.TranCode, x)]
        if bad: err(f"Tran-коды не найдены: {', '.join(bad)}")
        for n in ("work_start", "work_end"):
            if not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", g(n) or ""): err(f"Поле «{n}»: время в формате ЧЧ:ММ")


def _used_by(db, cid, o) -> str | None:
    """Причина, по которой запись нельзя удалить (None — можно)."""
    P = m.Posting
    def legs_use(pred):
        return any(pred(l) for p in db.scalars(select(P)) for l in (p.legs or []))
    if cid == "tran_codes":
        if db.scalar(select(P).where((P.tran_code == o.code) | (P.chain_code == o.code))): return "по этому коду уже есть проводки"
        if db.scalar(select(m.TranLink).where((m.TranLink.parent_code == o.code) | (m.TranLink.child_code == o.code))): return "код участвует в цепочках tran-кодов (шаги цепочки)"
    elif cid == "tran_links":
        if db.scalar(select(P).where(P.link_id == o.id)): return "по этому шагу уже есть проводки (можно снять признак «Действует»)"
    elif cid == "accounts":
        why = []
        kids = db.scalars(select(m.Account).where(m.Account.parent == o.number)).all()
        if kids: why.append(f"у счёта есть подчинённые счета ({len(kids)})")
        n = sum(1 for p in db.scalars(select(P)) if any(l.get("gl") == o.number for l in (p.legs or [])))
        if n: why.append(f"счёт используется в проводках ({n})")
        cas = db.scalars(select(m.ClientAccount).where(m.ClientAccount.gl == o.number)).all()
        if cas: why.append(f"к счёту привязаны клиентские счета ({len(cas)})")
        pms = [pm.name for pm in db.scalars(select(m.PaymentMethod)) if o.number in (pm.dr_gls or []) + (pm.cr_gls or [])]
        if pms: why.append("счёт указан в платёжных методах: " + ", ".join(pms))
        tcs = [t.code for t in db.scalars(select(m.TranCode)) if o.number in [x.strip() for x in (t.dr_rule + "," + t.cr_rule).split(",")]]
        if tcs: why.append("счёт указан в правилах tran-кодов: " + ", ".join(tcs))
        lks = [str(l.id) for l in db.scalars(select(m.TranLink)) if o.number in [x.strip() for x in ((l.debit or "") + "," + (l.credit or "")).split(",")]]
        if lks: why.append("счёт указан в доп. проводках tran-кодов")
        if why: return "; ".join(why) + ". Сначала уберите счёт оттуда"
    elif cid == "currencies":
        if o.code == "PHP": return "PHP — базовая валюта"
        if db.scalar(select(m.Account).where(m.Account.currency == o.code)): return "есть счета в этой валюте"
        if db.scalar(select(m.Rate).where(m.Rate.currency == o.code)): return "есть курсы этой валюты (удалите их сначала)"
    elif cid == "payment_methods":
        if db.scalar(select(P).where(P.payment_method_id == o.id)): return "метод использован в проводках"
    elif cid == "api_clients":
        if db.scalar(select(m.ApiRequest).where(m.ApiRequest.client_id == o.id)): return "по этой системе уже были запросы: отключите её (снимите «Активна»), а не удаляйте, чтобы журнал остался"
    elif cid == "field_defs":
        n = db.scalar(select(m.FieldSetItem).where(m.FieldSetItem.field_id == o.id))
        if n: return f"поле входит в набор «{n.field_set.name}»: сначала уберите его из наборов"
    elif cid == "field_sets":
        if db.scalar(select(m.TranCode).where(m.TranCode.field_set_id == o.id)): return "набор подключён к tran-коду"
    elif cid == "clients":
        if db.scalar(select(m.ClientAccount).where(m.ClientAccount.client_id == o.id)): return "у клиента есть счета"
    elif cid == "client_accounts":
        if legs_use(lambda l: l.get("client_account") == o.number): return "счёт используется в проводках"
    elif cid == "users":
        if db.scalar(select(P).where((P.maker_id == o.id) | (P.checker_id == o.id) | (P.approver_id == o.id))): return "у пользователя есть проводки"
        if db.scalar(select(m.PostingComment).where(m.PostingComment.author_id == o.id)): return "пользователь участвовал в переписке по проводкам"
    return None


# ---------------------------------------------------------------- запись
def _collect(c, cid, data, creating):
    vals = {}
    types = {n: (t, lb) for n, t, r, lb in c["fields"]}
    for n, (t, lb) in types.items():
        if n in data and not (n == c["key"] and c.get("auto_key")):
            if data[n] in ("", None) and n in DEFAULTS.get(cid, {}):
                continue            # пустое значение поля с умолчанием — берём умолчание
            vals[n] = _in(lb, data[n], t)
    if creating:
        for n, dflt in DEFAULTS.get(cid, {}).items(): vals.setdefault(n, dflt)
        for n, t, r, lb in c["fields"]:
            if t == "bool": vals.setdefault(n, False)
            if t == "list": vals.setdefault(n, [])
            if t == "str": vals.setdefault(n, "")
    for n, t, r, lb in c["fields"]:
        if r and not (n == c["key"] and c.get("auto_key")) and (n in vals or creating) and vals.get(n) in (None, "", []):
            raise DomainError("BAD_VALUE", f"Поле «{lb}» обязательно")
    return vals


def create(db: Session, user: m.User, cid: str, data: dict):
    c = _cat(cid); _check_rights(user, c)
    vals = _collect(c, cid, data, True)
    if not c.get("auto_key") and db.get(c["model"], vals[c["key"]]) is not None:
        raise DomainError("DUPLICATE", f"Запись «{vals[c['key']]}» уже есть в справочнике «{c['title']}»")
    validate(db, cid, vals, None, True)
    if cid == "users": clear_role_fields(vals, vals.get("role"))   # поля, которых роль не касается (лимит у чекера, права администрирования у мейкера...)
    o = c["model"](**vals)
    db.add(o); db.flush()
    after = dto(o, c)
    audit(db, user.username, "catalog.create", f"{cid}:{after[c['key']]}", after=after)
    db.commit()
    return after


def update(db: Session, user: m.User, cid: str, key, data: dict):
    c = _cat(cid); _check_rights(user, c)
    o = _get(db, c, key)
    before = dto(o, c)
    vals = _collect(c, cid, {k: v for k, v in data.items() if k != c["key"]}, False)
    validate(db, cid, vals, o, False)
    if cid == "users" and o.id == user.id and "users" in user.rights and (
            vals.get("role", o.role) != "admin" or "users" not in vals.get("admin_rights", o.admin_rights or [])):
        raise DomainError("SELF_LOCKOUT", "Нельзя забрать у себя право «users»: попросите другого администратора")
    cleared = clear_role_fields(vals, vals.get("role", o.role)) if cid == "users" else []
    for k, v in vals.items(): setattr(o, k, v)
    db.flush()
    after = dto(o, c)
    audit(db, user.username, "catalog.update", f"{cid}:{after[c['key']]}", before=before,
          after={**after, "cleared_by_role": cleared} if cleared else after)
    db.commit()
    return after


def delete(db: Session, user: m.User, cid: str, key):
    c = _cat(cid); _check_rights(user, c)
    o = _get(db, c, key)
    if cid == "users" and o.id == user.id:
        raise DomainError("SELF_DELETE", "Нельзя удалить самого себя")
    why = _used_by(db, cid, o)
    if why: raise DomainError("IN_USE", f"Нельзя удалить: {why}", 409)
    before = dto(o, c)
    if cid == "field_sets":
        pass  # поля набора удаляются каскадом
    db.delete(o); db.flush()
    audit(db, user.username, "catalog.delete", f"{cid}:{before[c['key']]}", before=before)
    db.commit()
    return {"deleted": before[c["key"]]}
