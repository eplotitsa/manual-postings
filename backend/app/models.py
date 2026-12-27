"""Модели данных прототипа. Источник требований: файлы проекта (обзор v4)."""
from __future__ import annotations
import datetime as dt
from decimal import Decimal
from sqlalchemy import JSON, Boolean, LargeBinary, UniqueConstraint, Date, DateTime, ForeignKey, Integer, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from .db import Base

# Статусы проводки (очередь задач)
PREPARED = "prepared"          # подготовлено (черновик мейкера)
REVIEW = "review"              # на проверке
TRANSFERRED = "transferred"    # передано (в CBS)
ERROR = "error"                # ошибка
REJECTED = "rejected"          # отклонено чекером
AUTO_REJECTED = "auto_rejected"  # автоотклонено в 24:00
REVERSED = "reversed"          # реверсировано
STATUSES = [PREPARED, REVIEW, TRANSFERRED, ERROR, REJECTED, AUTO_REJECTED, REVERSED]


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(50), unique=True)
    full_name: Mapped[str] = mapped_column(String(200))
    email: Mapped[str] = mapped_column(String(200), default="")
    department: Mapped[str] = mapped_column(String(100))            # подразделение
    controlled_departments: Mapped[list] = mapped_column(JSON, default=list)  # подконтрольные подразделения
    role: Mapped[str] = mapped_column(String(20))                   # maker|checker|both|controller|admin|admin
    limit_php: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)
    account_rules: Mapped[list] = mapped_column(JSON, default=list)  # «Права на счета»
    tran_codes: Mapped[list] = mapped_column(JSON, default=list)
    force_posting: Mapped[bool] = mapped_column(Boolean, default=False)
    novice_until: Mapped[dt.date | None] = mapped_column(Date, nullable=True)
    special_permissions: Mapped[list] = mapped_column(JSON, default=list)
    admin_rights: Mapped[list] = mapped_column(JSON, default=list)
    work_start: Mapped[str] = mapped_column(String(5), default="00:00")
    work_end: Mapped[str] = mapped_column(String(5), default="23:59")

    @property
    def rights(self) -> list:
        """Права администрирования действуют только у роли «администратор»."""
        return list(self.admin_rights or []) if self.role == "admin" else []
    @property
    def is_maker(self): return self.role in ("maker", "both")
    @property
    def is_checker(self): return self.role in ("checker", "both")


class Account(Base):  # План счетов
    __tablename__ = "accounts"
    number: Mapped[str] = mapped_column(String(30), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    is_client: Mapped[bool] = mapped_column(Boolean, default=False)
    currency: Mapped[str] = mapped_column(String(3), default="PHP")
    hierarchy: Mapped[str] = mapped_column(String(10), default="detail")      # root | header | detail
    parent: Mapped[str | None] = mapped_column(String(30), nullable=True)      # номер вышестоящего счёта
    account_type: Mapped[str] = mapped_column(String(20), default="")          # Asset / Liability / Equity / Income / Expense
    subledger_type: Mapped[str] = mapped_column(String(30), default="")
    head_office_only: Mapped[bool] = mapped_column(Boolean, default=False)
    cash_relevant: Mapped[bool] = mapped_column(Boolean, default=False)


class Currency(Base):
    __tablename__ = "currencies"
    code: Mapped[str] = mapped_column(String(3), primary_key=True)
    iso_numeric: Mapped[str] = mapped_column(String(3))
    name: Mapped[str] = mapped_column(String(100), default="")


class Rate(Base):  # Справочник курсов
    __tablename__ = "rates"
    id: Mapped[int] = mapped_column(primary_key=True)
    rate_date: Mapped[dt.date] = mapped_column(Date)
    currency: Mapped[str] = mapped_column(String(3))
    buy: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    sell: Mapped[Decimal] = mapped_column(Numeric(18, 6))
    cross: Mapped[Decimal] = mapped_column(Numeric(18, 6))


class FieldSet(Base):    # набор доп. полей: собирается из общего списка полей
    __tablename__ = "field_sets"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    items: Mapped[list["FieldSetItem"]] = relationship(back_populates="field_set", cascade="all, delete-orphan", order_by="FieldSetItem.sort, FieldSetItem.id")


class FieldDef(Base):    # общий список полей
    __tablename__ = "field_defs"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)       # имя переменной, extra.<name>
    label: Mapped[str] = mapped_column(String(200))
    mask: Mapped[str] = mapped_column(String(100), default="")
    default: Mapped[str] = mapped_column(String(100), default="")  # допускает функции, напр. now()
    regex: Mapped[str] = mapped_column(String(300), default="")
    description: Mapped[str] = mapped_column(String(500), default="")
    ftype: Mapped[str] = mapped_column(String(10), default="string")       # string — строка, list — выбор из списка
    options: Mapped[list] = mapped_column(JSON, default=list)              # варианты для типа list
    rule: Mapped[str] = mapped_column(String(300), default="")             # правило валидации (описание)
    source: Mapped[str] = mapped_column(String(300), default="")           # как вычисляется


class FieldSetItem(Base):    # поле в наборе: режим задаётся для каждого набора отдельно
    __tablename__ = "field_set_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    set_id: Mapped[int] = mapped_column(ForeignKey("field_sets.id"))
    field_id: Mapped[int] = mapped_column(ForeignKey("field_defs.id"))
    mode: Mapped[str] = mapped_column(String(10), default="optional")   # required | optional | display
    sort: Mapped[int] = mapped_column(Integer, default=0)
    field_set: Mapped[FieldSet] = relationship(back_populates="items")
    field: Mapped[FieldDef] = relationship()


class TranCode(Base):
    __tablename__ = "tran_codes"
    code: Mapped[str] = mapped_column(String(20), primary_key=True)
    description: Mapped[str] = mapped_column(String(300))
    field_set_id: Mapped[int | None] = mapped_column(ForeignKey("field_sets.id"), nullable=True)
    dr_rule: Mapped[str] = mapped_column(String(300), default="*")
    cr_rule: Mapped[str] = mapped_column(String(300), default="*")
    reversible: Mapped[bool] = mapped_column(Boolean, default=True)     # разрешён ли реверсал проводок с этим tran-кодом
    composite: Mapped[bool] = mapped_column(Boolean, default=False)     # чистая цепочка: собственной проводки нет, все проводки — шаги из существующих кодов


class PaymentMethod(Base):
    __tablename__ = "payment_methods"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(500), default="")
    dr_gls: Mapped[list] = mapped_column(JSON, default=list)
    cr_gls: Mapped[list] = mapped_column(JSON, default=list)
    api_method_id: Mapped[str | None] = mapped_column(String(100), nullable=True)


class Client(Base):
    __tablename__ = "clients"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(200))


class ClientAccount(Base):
    __tablename__ = "client_accounts"
    number: Mapped[str] = mapped_column(String(30), primary_key=True)
    client_id: Mapped[int] = mapped_column(ForeignKey("clients.id"))
    account_type: Mapped[str] = mapped_column(String(50), default="current")
    gl: Mapped[str] = mapped_column(String(30))
    restriction: Mapped[str] = mapped_column(String(20), default="")   # "" | debit_block | credit_block | arrest
    client: Mapped[Client] = relationship()


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)


class ApiMethod(Base):
    __tablename__ = "api_methods"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(String(500), default="")
    direction: Mapped[str] = mapped_column(String(10), default="outbound")
    version: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    mode: Mapped[str] = mapped_column(String(10), default="stub")   # stub|live
    url: Mapped[str] = mapped_column(String(500), default="")
    http_method: Mapped[str] = mapped_column(String(10), default="POST")
    request_template: Mapped[str] = mapped_column(Text, default="{}")
    response_rules: Mapped[list] = mapped_column(JSON, default=list)   # [{path, var}]
    error_table: Mapped[list] = mapped_column(JSON, default=list)      # [{code, action}]
    stub_response: Mapped[str] = mapped_column(Text, default="{}")     # шаблон фиктивного ответа
    retries: Mapped[int] = mapped_column(Integer, default=2)


class Posting(Base):
    __tablename__ = "postings"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime)
    maker_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    checker_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)  # закрепивший проводку
    tran_code: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), default=PREPARED)
    purpose: Mapped[str] = mapped_column(String(500), default="")
    value_date: Mapped[dt.date] = mapped_column(Date)
    department: Mapped[str] = mapped_column(String(100), default="")
    legs: Mapped[list] = mapped_column(JSON, default=list)   # [{side, gl, amount, ccy, client_account?}]
    total_php: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)  # сумма кредитов в PHP
    payment_method_id: Mapped[int | None] = mapped_column(ForeignKey("payment_methods.id"), nullable=True)
    extra: Mapped[dict] = mapped_column(JSON, default=dict)
    force: Mapped[bool] = mapped_column(Boolean, default=False)
    controller_visible: Mapped[bool] = mapped_column(Boolean, default=False)
    is_reversal: Mapped[bool] = mapped_column(Boolean, default=False)
    original_id: Mapped[int | None] = mapped_column(ForeignKey("postings.id"), nullable=True)
    comment: Mapped[str] = mapped_column(String(1000), default="")
    error_code: Mapped[str] = mapped_column(String(50), default="")
    error_text: Mapped[str] = mapped_column(String(500), default="")
    cbs_txn_id: Mapped[str] = mapped_column(String(100), default="")
    idempotency_key: Mapped[str] = mapped_column(String(64), default="")
    event_timestamp: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)  # отправка мейкером
    recorded_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)      # отправка в CBS
    approver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    needs_control: Mapped[bool] = mapped_column(Boolean, default=False)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("postings.id"), nullable=True)   # основная проводка (для связанной)
    link_id: Mapped[int | None] = mapped_column(ForeignKey("tran_links.id"), nullable=True)   # какой шаг цепочки
    txn_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)           # единый ID операции (= номер головной проводки)
    chain_code: Mapped[str | None] = mapped_column(String(20), nullable=True)                 # код чистой цепочки, по которому создана операция
    step_no: Mapped[int] = mapped_column(Integer, default=1)                                  # номер шага цепочки: 1 — головная, 2... — следующие
    batch_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)          # батч, из которого создана проводка (канал «Batch»)


class TranLink(Base):  # Связанные tran-коды: после передачи основной проводки автоматически создаётся связанная
    __tablename__ = "tran_links"
    id: Mapped[int] = mapped_column(primary_key=True)
    parent_code: Mapped[str] = mapped_column(String(20))
    child_code: Mapped[str] = mapped_column(String(20))
    pct: Mapped[Decimal | None] = mapped_column(Numeric(9, 4), nullable=True)           # % от суммы клиентского плеча
    min_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)   # минимум при расчёте по %
    fixed_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True) # фиксированная сумма (если % не задан)
    condition: Mapped[str] = mapped_column(String(300), default="")                     # фильтр в стиле JQL, пусто = всегда
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    debit: Mapped[str] = mapped_column(String(300), default="")      # "client" (клиентский счёт основной проводки) или номер/шаблон счёта
    credit: Mapped[str] = mapped_column(String(300), default="")
    amount_mode: Mapped[str] = mapped_column(String(10), default="pct")   # pct | fix | expr | field
    pct_base: Mapped[str] = mapped_column(String(20), default="client")   # client | main | link:<id>
    max_amount: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    expr: Mapped[str] = mapped_column(String(300), default="")           # формула, переменные amount, amount_php
    field_name: Mapped[str] = mapped_column(String(100), default="")     # имя доп. поля основной проводки
    purpose_tpl: Mapped[str] = mapped_column(String(300), default="")    # назначение, {id} — номер основной
    reverse_with: Mapped[bool] = mapped_column(Boolean, default=True)    # реверсировать вместе с основной


class Audit(Base):
    __tablename__ = "audit"
    id: Mapped[int] = mapped_column(primary_key=True)
    ts: Mapped[dt.datetime] = mapped_column(DateTime)
    user: Mapped[str] = mapped_column(String(50))
    action: Mapped[str] = mapped_column(String(100))
    obj: Mapped[str] = mapped_column(String(100), default="")
    before: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    after: Mapped[dict | None] = mapped_column(JSON, nullable=True)


class ApiClient(Base):     # внешняя система, вызывающая входящий API (создание проводок по tran-коду)
    __tablename__ = "api_clients"
    id: Mapped[str] = mapped_column(String(40), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    user_login: Mapped[str] = mapped_column(String(50))                 # мейкер, от имени которого создаются проводки: его права, лимит и подразделение
    tran_codes: Mapped[list] = mapped_column(JSON, default=list)        # разрешённые системе tran-коды (пусто = все tran-коды этого мейкера)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    key_hash: Mapped[str] = mapped_column(String(64), default="")       # SHA-256 секрета; сам ключ не хранится
    key_hint: Mapped[str] = mapped_column(String(40), default="")       # маска ключа для списка, например …a1b2
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    last_used_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)


class ApiRequest(Base):    # журнал входящих запросов: защита от повторов (Idempotency-Key)
    __tablename__ = "api_requests"
    __table_args__ = (UniqueConstraint("client_id", "idem_key", name="uq_api_request"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    client_id: Mapped[str] = mapped_column(String(40))
    idem_key: Mapped[str] = mapped_column(String(100))
    body_hash: Mapped[str] = mapped_column(String(64))
    posting_id: Mapped[int | None] = mapped_column(ForeignKey("postings.id"), nullable=True)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)


# Статусы батча (загрузка проводок из Excel)
B_VALIDATING = "validating"        # идёт проверка файла
B_VALIDATED = "validated"          # ошибок нет, ждёт подтверждения мейкера
B_INVALID = "invalid"              # есть ошибки: нужен исправленный файл («всё или ничего»)
B_SUBMITTING = "submitting"        # создаются проводки
B_REVIEW = "review"                # на проверке у чекера
B_PROCESSING = "processing"        # передача в АБС
B_COMPLETED = "completed"          # все проводки переданы
B_PROCESSING_ERROR = "processing_error"   # остановлен на отказе АБС
B_REJECTED = "rejected"            # отклонён чекером
B_CANCELLED = "cancelled"          # отменён мейкером
B_EXPIRED = "expired"              # не проверен до конца банковского дня
BATCH_STATUSES = [B_VALIDATING, B_VALIDATED, B_INVALID, B_SUBMITTING, B_REVIEW, B_PROCESSING, B_COMPLETED, B_PROCESSING_ERROR, B_REJECTED, B_CANCELLED, B_EXPIRED]


class Batch(Base):   # загрузка проводок из Excel: одна операция на ref, один чекер на весь файл
    __tablename__ = "batches"
    id: Mapped[int] = mapped_column(primary_key=True)
    maker_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    name: Mapped[str] = mapped_column(String(100), default="")
    file_name: Mapped[str] = mapped_column(String(300), default="")
    file_hash: Mapped[str] = mapped_column(String(64), index=True)
    file_blob: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default=B_VALIDATING)
    created_at: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    submitted_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[dt.datetime | None] = mapped_column(DateTime, nullable=True)
    expected_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expected_total: Mapped[Decimal | None] = mapped_column(Numeric(18, 2), nullable=True)
    columns: Mapped[list] = mapped_column(JSON, default=list)          # колонки исходного файла (для отчёта)
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    op_count: Mapped[int] = mapped_column(Integer, default=0)
    error_rows: Mapped[int] = mapped_column(Integer, default=0)
    warn_rows: Mapped[int] = mapped_column(Integer, default=0)
    total_php: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)     # сумма дебетов всех проводок в PHP
    max_php: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=0)       # самая крупная проводка
    batch_errors: Mapped[list] = mapped_column(JSON, default=list)            # ошибки уровня всего батча
    needs_control: Mapped[bool] = mapped_column(Boolean, default=False)
    rnd: Mapped[float | None] = mapped_column(nullable=True)
    checker_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)      # закрепивший батч (или назначенный мейкером)
    explicit_checker: Mapped[bool] = mapped_column(Boolean, default=False)
    approver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    eligible: Mapped[list] = mapped_column(JSON, default=list)                 # id чекеров, которые могут проверить весь файл
    comment: Mapped[str] = mapped_column(String(1000), default="")             # общий комментарий чекера при отклонении
    stage: Mapped[str] = mapped_column(String(40), default="")
    progress_done: Mapped[int] = mapped_column(Integer, default=0)
    progress_total: Mapped[int] = mapped_column(Integer, default=0)
    parent_batch_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # повтор исправленного файла


class BatchRow(Base):
    __tablename__ = "batch_rows"
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), index=True)
    row_no: Mapped[int] = mapped_column(Integer)                # номер строки в Excel
    ref: Mapped[str] = mapped_column(String(60), default="")
    step: Mapped[int] = mapped_column(Integer, default=1)
    data: Mapped[dict] = mapped_column(JSON, default=dict)      # исходные значения ячеек по названиям колонок
    status: Mapped[str] = mapped_column(String(10), default="parsed")   # parsed | pending | valid | invalid
    error_code: Mapped[str] = mapped_column(String(50), default="")
    error_text: Mapped[str] = mapped_column(String(500), default="")
    warning: Mapped[str] = mapped_column(String(300), default="")
    posting_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    checker_comment: Mapped[str] = mapped_column(String(1000), default="")


class BatchComment(Base):   # переписка мейкера и чекера по батчу; refs — номера операций (ref) из файла, к которым относится сообщение
    __tablename__ = "batch_comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(ForeignKey("batches.id"), index=True)
    author_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    ts: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    text: Mapped[str] = mapped_column(String(2000), default="")
    refs: Mapped[list] = mapped_column(JSON, default=list)
    kind: Mapped[str] = mapped_column(String(10), default="comment")     # comment | reject | approve


class BatchRead(Base):      # до какого сообщения переписки пользователь дочитал (для колокольчика)
    __tablename__ = "batch_reads"
    __table_args__ = (UniqueConstraint("batch_id", "user_id", name="uq_batch_read"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    last_id: Mapped[int] = mapped_column(Integer, default=0)


class PostingComment(Base):   # переписка мейкера и чекера по проводке (операции): сообщения привязаны к головной проводке
    __tablename__ = "posting_comments"
    id: Mapped[int] = mapped_column(primary_key=True)
    posting_id: Mapped[int] = mapped_column(Integer, index=True)
    author_id: Mapped[int] = mapped_column(Integer)
    ts: Mapped[dt.datetime] = mapped_column(DateTime, default=dt.datetime.utcnow)
    text: Mapped[str] = mapped_column(String(2000), default="")
    kind: Mapped[str] = mapped_column(String(10), default="comment")     # comment | reject


class PostingRead(Base):      # до какого сообщения пользователь дочитал переписку по проводке
    __tablename__ = "posting_reads"
    __table_args__ = (UniqueConstraint("posting_id", "user_id", name="uq_posting_read"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    posting_id: Mapped[int] = mapped_column(Integer, index=True)
    user_id: Mapped[int] = mapped_column(Integer)
    last_id: Mapped[int] = mapped_column(Integer, default=0)
