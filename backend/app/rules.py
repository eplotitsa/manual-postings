"""Чистые правила предметной области (без доступа к БД), покрыты тестами."""
from __future__ import annotations
import datetime as dt
import re
from decimal import Decimal, ROUND_HALF_UP
from lark import Lark, Transformer

MANILA_OFFSET = dt.timedelta(hours=8)  # банковский день закрывается в 24:00 по Маниле


def manila_now(now_utc: dt.datetime | None = None) -> dt.datetime:
    return (now_utc or dt.datetime.utcnow()) + MANILA_OFFSET


def q2(x) -> Decimal:
    return Decimal(x).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


# ---------- правила счетов: число, wildcard (* ?) или regexp (префикс re:) ----------
def pattern_matches(pattern: str, value: str) -> bool:
    pattern = pattern.strip()
    if pattern.startswith("re:"):
        return re.fullmatch(pattern[3:], value) is not None
    if "*" in pattern or "?" in pattern:
        rx = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern)
        return re.fullmatch(rx, value) is not None
    return pattern == value


def any_pattern_matches(patterns, value: str) -> bool:
    return any(pattern_matches(p, value) for p in patterns)


def rule_matches(rule: str, value: str) -> bool:
    """Правило DR/CR tran-кода: один шаблон или несколько через запятую."""
    return any_pattern_matches([p for p in rule.split(",") if p.strip()], value)


# ---------- курсы ----------
class RateNotFound(Exception):
    pass


def find_rate(rates: dict[dt.date, Decimal], on: dt.date, max_back_days: int = 3650) -> Decimal:
    """Кросс-курс на дату; если нет, предыдущая дата, и дальше назад."""
    d = on
    for _ in range(max_back_days):
        if d in rates:
            return rates[d]
        d -= dt.timedelta(days=1)
    raise RateNotFound(f"нет курса на {on} и ранее")


# ---------- фильтр контроля в стиле JQL ----------
_GRAMMAR = r"""
?start: or_expr
?or_expr: and_expr ("OR"i and_expr)*
?and_expr: cond ("AND"i cond)*
?cond: "(" or_expr ")"            -> group
     | FIELD OP value             -> cmp
     | FIELD "IN"i "(" value ("," value)* ")"      -> in_list
     | FIELD "NOT"i "IN"i "(" value ("," value)* ")" -> not_in_list
FIELD: /[a-z_][a-z0-9_.]*/i
OP: "!=" | ">=" | "<=" | "=" | ">" | "<" | "~"
?value: NUMBER -> num
      | ESCAPED_STRING -> str1
      | SQ_STRING -> str2
      | FIELD -> bare
SQ_STRING: /'[^']*'/
%import common.NUMBER
%import common.ESCAPED_STRING
%import common.WS
%ignore WS
"""
_parser = Lark(_GRAMMAR, parser="lalr", maybe_placeholders=False)


class FilterError(ValueError):
    pass


def _tonum(v):
    try:
        return Decimal(str(v))
    except Exception:
        return None


def _eq(a, b):
    na, nb = _tonum(a), _tonum(b)
    if na is not None and nb is not None and not isinstance(a, bool):
        return na == nb
    if isinstance(a, bool):             # force = true / reversal = false
        return str(a).lower() == str(b).lower()
    return str(a) == str(b)


def _cmp_one(a, op, b):
    if op == "=": return _eq(a, b)
    if op == "!=": return not _eq(a, b)
    if op == "~": return pattern_matches(str(b), str(a))
    na, nb = _tonum(a), _tonum(b)
    if na is None and nb is None:       # даты и текст в формате ISO сравниваются как строки
        sa, sb = str(a), str(b)
        return {">": sa > sb, ">=": sa >= sb, "<": sa < sb, "<=": sa <= sb}[op]
    if na is None or nb is None:
        return False
    return {">": na > nb, ">=": na >= nb, "<": na < nb, "<=": na <= nb}[op]


def _any(ctxval, fn):
    if isinstance(ctxval, (list, tuple, set)):
        return any(fn(v) for v in ctxval)
    return fn(ctxval)


class _Eval(Transformer):
    def __init__(self, ctx):
        super().__init__()
        self.ctx = ctx

    def num(self, t): return t[0].value
    def str1(self, t): return t[0].value[1:-1]
    def str2(self, t): return t[0].value[1:-1]
    def bare(self, t): return t[0].value
    def group(self, t): return t[0]
    def or_expr(self, t): return any(t)
    def and_expr(self, t): return all(t)

    def cmp(self, t):
        field, op, val = t[0].value, t[1].value, t[2]
        if field not in self.ctx:
            raise FilterError(f"неизвестное поле: {field}")
        cv = self.ctx[field]
        if op == "!=":
            return not _any(cv, lambda x: _eq(x, val))
        return _any(cv, lambda x: _cmp_one(x, op, val))

    def in_list(self, t):
        field, vals = t[0].value, t[1:]
        if field not in self.ctx:
            raise FilterError(f"неизвестное поле: {field}")
        return _any(self.ctx[field], lambda x: any(_eq(x, v) for v in vals))

    def not_in_list(self, t):
        return not self.in_list(t)


FILTER_FIELDS = ["id", "status", "tran_code", "amount_php", "maker", "checker", "approver", "department", "debit_gl", "credit_gl", "currency",
                 "force", "reversal", "error_code", "purpose", "created", "restricted"]


def eval_filter(expr: str, ctx: dict) -> bool:
    """Пустое правило = никого не отбирает."""
    if not expr or not expr.strip():
        return False
    try:
        tree = _parser.parse(expr)
        # or_expr/and_expr с одним потомком lark схлопывает (?rule), поэтому вычисляем деревом
        res = _Eval(ctx).transform(tree)
    except FilterError:
        raise
    except Exception as e:  # синтаксис
        raise FilterError(f"ошибка в правиле: {e}") from e
    return bool(res)


# ---------- маршрутизация на чекера (4eyes) ----------
ROUTING_FIELDS = ["amount_php", "tran_code", "maker", "department", "debit_gl", "credit_gl", "currency", "force", "novice", "channel", "rnd",
                  "batch_size", "batch_total_php", "batch_max_php"]


def routing_from_legacy(threshold, novice_p, default_p) -> str:
    """Выражение, воспроизводящее прежние три поля: выше порога всегда контроль, иначе контроль при rnd >= шкалы (0 = всегда)."""
    f = lambda v: format(Decimal(str(v)).normalize(), "f")
    return f"amount_php >= {f(threshold)} OR (novice = true AND rnd >= {f(novice_p)}) OR (novice = false AND rnd >= {f(default_p)})"


def check_routing_syntax(expr: str):
    """Синтаксис и имена полей проверяются при сохранении."""
    if expr and expr.strip():
        eval_filter(expr, {k: ("" if k not in ("force", "novice") else False) for k in ROUTING_FIELDS})


def routes_to_checker(expr: str, ctx: dict) -> bool:
    """Результат выражения: 1 (истина) — проводка уходит к чекеру, 0 — нет. Пустое выражение — всегда к чекеру."""
    if not expr or not expr.strip():
        return True
    return eval_filter(expr, ctx)
