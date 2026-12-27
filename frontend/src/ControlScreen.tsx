import { useEffect, useMemo, useRef, useState } from "react";
import { api, fmt, Posting, STATUS_LABEL } from "./api";
import type { Route } from "./App";
import { PageHead } from "./ui";

const FIELDS: [string, string, string][] = [
  ["id", "номер операции", "id = 15"],
  ["status", "статус: prepared, review, transferred, error, rejected, auto_rejected, reversed", "status IN (review, error)"],
  ["tran_code", "tran-код (у цепочки — код цепочки)", "tran_code = 301"],
  ["amount_php", "сумма в PHP (у цепочки — самая крупная проводка)", "amount_php >= 250000"],
  ["maker", "логин мейкера", "maker = olga"],
  ["checker", "логин чекера", "checker = anna"],
  ["approver", "логин того, кто подтвердил", "approver ~ \"an*\""],
  ["department", "подразделение", "department = \"Manila Central\""],
  ["debit_gl / credit_gl", "счета GL по дебету и кредиту (по всем проводкам операции)", "debit_gl ~ 20*"],
  ["currency", "валюты проводок через запятую", "currency ~ USD"],
  ["force", "force posting: true / false", "force = true"],
  ["restricted", "есть строка по счёту с запретом или арестом: true / false", "restricted = true"],
  ["reversal", "это реверсал: true / false", "reversal = true"],
  ["error_code", "код ошибки", "error_code != \"\""],
  ["purpose", "назначение платежа", "purpose ~ \"*invoice*\""],
  ["created", "дата и время создания, строка ГГГГ-ММ-ДД ЧЧ:ММ", "created >= \"2026-12-01\""],
];

function Help() {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };   // закрывается только щелчком вне окна
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <span className="help" ref={ref} data-testid="filter-help-icon">
      <span className={`help-icon${open ? " on" : ""}`} onClick={() => setOpen(!open)} title="Справка по фильтру" role="button" aria-label="Справка по фильтру">?</span>
      {open && <div className="help-pop" data-testid="filter-help">
        <h3>Как писать фильтр</h3>
        <p>Условие — <code>поле оператор значение</code>. Условия соединяются через <code>AND</code>, <code>OR</code>, <code>NOT</code> и скобки. Пустой фильтр показывает все операции.</p>
        <b>Операторы</b>
        <p><code>=</code> <code>!=</code> равно / не равно · <code>&gt;</code> <code>&gt;=</code> <code>&lt;</code> <code>&lt;=</code> больше / меньше (числа и даты) · <code>~</code> совпадает с маской, где <code>*</code> — любые символы · <code>IN (a, b)</code> / <code>NOT IN (a, b)</code> — одно из значений.</p>
        <p>Текст с пробелами или пустое значение берите в кавычки: <code>"Manila Central"</code>, <code>""</code>.</p>
        <b>Поля</b>
        <table><tbody>{FIELDS.map(([f, d, e]) => <tr key={f}><td><code>{f}</code></td><td>{d}</td><td><code>{e}</code></td></tr>)}</tbody></table>
        <b>Примеры</b>
        <ul>
          <li><code>status = review AND amount_php &gt;= 100000</code> — крупные операции на проверке</li>
          <li><code>maker = olga AND tran_code IN (101, 201)</code> — операции Olga по двум кодам</li>
          <li><code>force = true OR reversal = true</code> — force posting и реверсалы</li>
          <li><code>NOT (department = "Cebu") AND error_code != ""</code> — ошибки вне Cebu</li>
        </ul>
      </div>}
    </span>
  );
}

type Named = { name: string; q: string };
type Col = { key: string; label: string; num?: boolean; get: (p: Posting) => string | number };
const COLS: Col[] = [
  { key: "id", label: "№", num: true, get: (p) => p.id },
  { key: "created_at", label: "Создана", get: (p) => p.created_at },
  { key: "maker", label: "Мейкер", get: (p) => p.maker },
  { key: "checker", label: "Чекер", get: (p) => p.checker || "" },
  { key: "tran_code", label: "Tran code", get: (p) => p.tran_code },
  { key: "total_php", label: "Сумма, PHP", num: true, get: (p) => p.total_php },
  { key: "department", label: "Подразделение", get: (p) => p.department },
  { key: "purpose", label: "Назначение", get: (p) => p.purpose },
  { key: "error_code", label: "Ошибка", get: (p) => p.error_code },
  { key: "status", label: "Статус", get: (p) => STATUS_LABEL[p.op_status || p.status] },
];

export default function ControlScreen({ go }: { go: (r: Route) => void }) {
  const [q, setQ] = useState("");
  const [applied, setApplied] = useState("");
  const [rows, setRows] = useState<Posting[]>([]);
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const ready = useRef(false);
  const [saved, setSaved] = useState<Named[]>([]);
  const [name, setName] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 }>({ key: "id", dir: -1 });
  const run = async (expr: string) => {
    setErr("");
    try { setRows(await api<Posting[]>("GET", `/api/control/search?q=${encodeURIComponent(expr)}`)); setApplied(expr); }
    catch (e: any) { setErr(e.message); }
  };
  useEffect(() => {
    api<Named[]>("GET", "/api/control/filters").then(setSaved);
    api<{ q: string }>("GET", "/api/control/filter").then((r) => { setQ(r.q); ready.current = true; run(r.q); });
  }, []);
  useEffect(() => { const t = setInterval(() => { if (ready.current) run(applied); }, 5000); return () => clearInterval(t); }, [applied]);
  const saveNamed = async () => {
    setMsg(""); setErr("");
    try { setSaved(await api<Named[]>("PUT", "/api/control/filters", { name, q })); setMsg(`Фильтр «${name.trim()}» сохранён`); } catch (e: any) { setErr(e.message); }
  };
  const load = (n: string) => {
    setName(n); const f = saved.find((x) => x.name === n);
    if (f) { setQ(f.q); run(f.q); api("PUT", "/api/control/filter", { q: f.q }); setMsg(""); }
  };
  const del = async () => {
    if (!name || !saved.some((x) => x.name === name) || !confirm(`Удалить фильтр «${name}»?`)) return;
    setSaved(await api<Named[]>("DELETE", `/api/control/filters?name=${encodeURIComponent(name)}`)); setName(""); setMsg("Фильтр удалён");
  };
  const sorted = useMemo(() => {
    const col = COLS.find((c) => c.key === sort.key)!;
    return [...rows].sort((a, b) => (col.get(a) > col.get(b) ? 1 : col.get(a) < col.get(b) ? -1 : 0) * sort.dir);
  }, [rows, sort]);
  const total = useMemo(() => rows.reduce((a, p) => a + p.total_php, 0), [rows]);
  return (
    <>
      <PageHead crumbs={["Контроль", "Все операции"]} title="Контроль" />
      <div className="card control">
      <div className="filterbar">
        <select value={saved.some((x) => x.name === name) ? name : ""} onChange={(e) => load(e.target.value)} data-testid="control-saved" style={{ width: "16em", flex: "none" }}>
          <option value="">Сохранённые фильтры…</option>{saved.map((f) => <option key={f.name} value={f.name}>{f.name}</option>)}</select>
        <input value={q} onChange={(e) => setQ(e.target.value)} placeholder='Например: status = review AND amount_php >= 100000'
               onKeyDown={(e) => { if (e.key === "Enter") run(q); }} data-testid="control-filter" spellCheck={false} />
        <Help />
        <button className="btn" onClick={() => run(q)} data-testid="control-search">Найти</button>
        <button className="btn secondary" onClick={() => { setQ(""); setName(""); run(""); api("PUT", "/api/control/filter", { q: "" }); }}>Сбросить</button>
      </div>
      <div className="filterbar" style={{ marginTop: 8 }}>
        <input value={name} onChange={(e) => setName(e.target.value)} placeholder="Имя фильтра" data-testid="control-name" style={{ flex: "none", width: "16em", fontFamily: "inherit" }} />
        <button className="btn secondary" onClick={saveNamed} data-testid="control-save">Сохранить под этим именем</button>
        <button className="btn secondary" onClick={del} data-testid="control-delete">Удалить</button>
      </div>
      </div>
      {err && <div className="err" data-testid="error">{err}</div>}{msg && <div className="good" data-testid="msg">{msg}</div>}
      <p className="muted" data-testid="control-count">Найдено операций: {rows.length}{rows.length ? ` · сумма проводок ${fmt(total)} PHP` : ""}</p>
      <div className="tablecard"><table data-testid="control-table">
        <thead><tr>{COLS.map((c) => (
          <th key={c.key} onClick={() => setSort({ key: c.key, dir: sort.key === c.key ? (-sort.dir as 1 | -1) : 1 })} data-testid={`sort-${c.key}`} className={c.num ? "num" : ""}>
            {c.label}{sort.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}</th>))}</tr></thead>
        <tbody>
          {sorted.map((p) => (
            <tr key={p.id} className={`click${p.restricted ? " row-restricted" : ""}`} onClick={() => go({ page: "card", id: p.id })} data-testid="control-row">
              <td>{p.id}{p.restricted && <span title="Запрет по счёту (дебет, кредит или арест)"> ⛔</span>}</td><td>{p.created_at.slice(0, 16).replace("T", " ")}</td><td>{p.maker}</td><td>{p.checker || ""}</td>
              <td>{p.tran_code}{p.steps?.length ? <span className="muted"> +{p.steps.length}</span> : ""}{p.is_reversal ? " ↺" : ""}</td>
              <td className="num">{fmt(p.total_php)}</td><td>{p.department}</td><td>{p.purpose}</td><td>{p.error_code}</td>
              <td><span className={`badge ${p.op_status || p.status}`}>{STATUS_LABEL[p.op_status || p.status]}</span></td>
            </tr>))}
          {rows.length === 0 && <tr><td colSpan={10} className="muted">Операций по фильтру нет</td></tr>}
        </tbody>
      </table></div>
    </>
  );
}
