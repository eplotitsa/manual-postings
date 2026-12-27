"""Реестр API-методов: шаблон запроса с подстановкой {{переменная}}, разбор ответа
по JSONPath, таблица ошибок, режимы stub/live. См. «Спецификация реестра API-методов»."""
from __future__ import annotations
import datetime as dt
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

import httpx
from jsonpath_ng import parse as jp_parse

_PLACEHOLDER = re.compile(r"\{\{\s*(.+?)\s*\}\}")
_CALL = re.compile(r"^([a-z_]+)\((.*)\)$", re.S)


def _split_args(s: str) -> list[str]:
    out, cur, q = [], "", None
    for ch in s:
        if q:
            cur += ch
            if ch == q: q = None
        elif ch in "'\"":
            q = ch; cur += ch
        elif ch == ",":
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


def _fmt_date(v, pattern):
    if isinstance(v, str):
        v = dt.date.fromisoformat(v[:10])
    p = (pattern.replace("yyyy", "%Y").replace("MM", "%m").replace("dd", "%d")
         .replace("HH", "%H").replace("mm", "%M").replace("ss", "%S"))
    return v.strftime(p)


FUNCS: dict[str, Callable] = {
    "now": lambda: dt.datetime.utcnow().replace(microsecond=0).isoformat(),
    "format_date": _fmt_date,
    "round": lambda v, n=2: round(float(v), int(n)),
    "upper": lambda v: str(v).upper(),
    "coalesce": lambda *a: next((x for x in a if x not in (None, "")), None),
}


class TemplateError(ValueError):
    pass


def _lookup(name: str, variables: dict):
    if name in variables:
        return variables[name]
    raise TemplateError(f"неизвестная переменная: {name}")


def _eval_expr(expr: str, variables: dict, lenient: bool = False) -> Any:
    expr = expr.strip()
    m = _CALL.match(expr)
    if m:
        fn = FUNCS.get(m.group(1))
        if not fn:
            raise TemplateError(f"неизвестная функция: {m.group(1)}")
        args = [_eval_expr(a, variables, lenient=(m.group(1) == "coalesce")) for a in _split_args(m.group(2))]
        return fn(*args)
    if (expr.startswith("'") and expr.endswith("'")) or (expr.startswith('"') and expr.endswith('"')):
        return expr[1:-1]
    if re.fullmatch(r"-?\d+(\.\d+)?", expr):
        return float(expr) if "." in expr else int(expr)
    if lenient and expr not in variables:
        return None
    return _lookup(expr, variables)


def render_template(template: str, variables: dict) -> Any:
    """Возвращает JSON-объект. Значение внутри кавычек вставляется как строка,
    без кавычек как число/логическое. {{extra.*}} внутри объекта разворачивается построчно."""
    def repl(m):
        expr = m.group(1)
        start, end = m.span()
        before = m.string[:start]
        quoted = (before.count('"') - before.count('\\"')) % 2 == 1   # внутри строкового литерала
        val = _eval_expr(expr, variables)
        if quoted:
            return json.dumps("" if val is None else str(val), ensure_ascii=False)[1:-1]
        return json.dumps(val, ensure_ascii=False, default=str)

    # {{extra.*}} -> пары "extra.<имя>": значение не нужны в шаблоне, разворачиваем в объект
    def star(m):
        d = {k.split(".", 1)[1]: v for k, v in variables.items() if k.startswith("extra.")}
        return json.dumps(d, ensure_ascii=False, default=str)
    prepared = re.sub(r'"?\{\{\s*extra\.\*\s*\}\}"?', star, template)
    text = _PLACEHOLDER.sub(repl, prepared)
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        raise TemplateError(f"шаблон не является корректным JSON после подстановки: {e}") from e


def parse_response(body: Any, rules: list[dict]) -> dict:
    out = {}
    for r in rules:
        found = [m.value for m in jp_parse(r["path"]).find(body)]
        if found:
            out[r["var"]] = found[0]
    return out


@dataclass
class CallResult:
    ok: bool
    variables: dict = field(default_factory=dict)   # переменные ответа (cbs_txn_id, error_code, ...)
    request: Any = None
    response: Any = None
    attempts: int = 0
    action: str = "success"
    error_code: str = ""
    error_text: str = ""


def _decide(variables: dict, error_table: list[dict]) -> tuple[bool, str]:
    code = str(variables.get("error_code", "") or "")
    if code in ("", "0"):
        return True, "success"
    for row in error_table:
        if str(row.get("code")) == code:
            return row.get("action") == "success", row.get("action", "fail")
    return False, "fail"


def call_method(method, variables: dict, transport: httpx.BaseTransport | None = None) -> CallResult:
    """Выполняет метод API: stub (фиктивный ответ из записи) или live (HTTP).
    Повторы выполняются с тем же idempotency_key (он в variables)."""
    request = render_template(method.request_template, variables)
    attempts, last = 0, None
    max_attempts = 1 + max(0, int(method.retries))
    while attempts < max_attempts:
        attempts += 1
        if method.mode == "stub":
            response = render_template(method.stub_response, variables)
        else:
            try:
                with httpx.Client(transport=transport, timeout=10) as c:
                    resp = c.request(method.http_method, method.url, json=request)
                response = resp.json() if resp.content else {}
            except Exception as e:  # сеть/таймаут
                last = CallResult(False, {"error_code": "E_NETWORK", "error_text": str(e)}, request, None,
                                  attempts, "retry", "E_NETWORK", str(e))
                continue
        vars_ = parse_response(response, method.response_rules)
        ok, action = _decide(vars_, method.error_table)
        last = CallResult(ok, vars_, request, response, attempts, action,
                          str(vars_.get("error_code", "") or ""), str(vars_.get("error_text", "") or ""))
        if ok or action != "retry":
            return last
    return last
