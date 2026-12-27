import { useEffect, useState } from "react";
import { api, fmt, Posting, STATUS_LABEL } from "./api";
import type { Route } from "./App";
import { Icon, PageHead, Search } from "./ui";

type Mode = "all" | "mine" | "review";
const COLS: { key: string; label: string }[] = [
  { key: "id", label: "№" },
  { key: "created_at", label: "Дата создания" },
  { key: "maker", label: "Исполнитель" },
  { key: "checker", label: "Чекер" },
  { key: "tran_code", label: "Операция" },
  { key: "total_php", label: "Сумма, PHP" },
  { key: "department", label: "Подразделение" },
  { key: "purpose", label: "Назначение" },
  { key: "error_code", label: "Код ошибки" },
  { key: "is_reversal", label: "Реверсал" },
  { key: "status", label: "Статус" },
];
type History = { rows: Posting[]; total: number; page: number; page_size: number };

export default function QueueScreen({ go, mode }: { go: (r: Route) => void; mode: Mode }) {
  const [find, setFind] = useState("");
  const [names, setNames] = useState<Record<string, string>>({});
  useEffect(() => { api("GET", "/api/meta").then((m) => setNames(Object.fromEntries(m.tran_codes.map((t: any) => [t.code, t.description])))).catch(() => {}); }, []);
  const [data, setData] = useState<History | null>(null);
  const [err, setErr] = useState("");
  // при каждом открытии экрана снова «только в работе»
  const [onlyActive, setOnlyActive] = useState(true);
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [sort, setSort] = useState<{ key: string; dir: 1 | -1 }>({ key: "id", dir: -1 });
  const [size, setSize] = useState(20);
  const [page, setPage] = useState(1);
  useEffect(() => { setPage(1); }, [mode]);

  const active = mode === "review" || onlyActive;      // «На проверку» — это всегда проводки в работе
  const query = new URLSearchParams({ mode, only_active: String(active), q: find, sort: sort.key, desc: String(sort.dir === -1), page: String(page), page_size: String(size),
    ...(!active && from ? { date_from: from } : {}), ...(!active && to ? { date_to: to } : {}) }).toString();
  useEffect(() => {
    let stale = false;     // ответ на прежний фильтр не должен затирать новый
    const load = () => api<History>("GET", `/api/postings?${query}`)
      .then((d) => { if (!stale) { setData(d); setErr(""); if (d.page !== page) setPage(d.page); } })
      .catch((e) => { if (!stale) { setData(null); setErr(e.message); } });
    load(); const t = setInterval(load, 4000);
    return () => { stale = true; clearInterval(t); };
  }, [query]);

  const shown = data?.rows ?? [];
  const total = data?.total ?? 0;
  const pages = Math.max(Math.ceil(total / size), 1);
  const reset = <T,>(set: (v: T) => void) => (v: T) => { set(v); setPage(1); };
  const title = { all: "Все проводки", mine: "Мои проводки", review: "На проверку" }[mode];
  return (
    <>
      <PageHead crumbs={["Проводки", title]} title="Проводки" right={<Search value={find} onChange={reset(setFind)} placeholder="Поиск по №, операции, назначению" testid="queue-search" />}>
        <button className="btn primary" onClick={() => go({ page: "posting" })} data-testid="queue-new"><Icon name="plus" size={18} />Новая проводка</button>
      </PageHead>
      <div className="tabs">
        {([["all", "Все"], ["mine", "Мои проводки"], ["review", "На проверку"]] as [Mode, string][]).map(([m, l]) => (
          <button key={m} className={mode === m ? "active" : ""} onClick={() => go({ page: "queue", mode: m })} data-testid={`tab-${m}`}>{l}</button>))}
      </div>
      <div className="histbar">
        {mode !== "review" && <label className="check"><input type="checkbox" checked={onlyActive} onChange={(e) => reset(setOnlyActive)(e.target.checked)} data-testid="only-active" />Только в работе</label>}
        {!active && <>
          <label className="period">Дата с<input type="date" value={from} max={to || undefined} onChange={(e) => reset(setFrom)(e.target.value)} data-testid="date-from" /></label>
          <label className="period">по<input type="date" value={to} min={from || undefined} onChange={(e) => reset(setTo)(e.target.value)} data-testid="date-to" /></label>
          {(from || to) && <button className="btn secondary" onClick={() => { setFrom(""); setTo(""); setPage(1); }} data-testid="date-clear">Сбросить даты</button>}
        </>}
      </div>
      {err && <div className="err" data-testid="history-error">{err}</div>}
      <div className="tablecard"><table data-testid="queue">
        <thead><tr>{COLS.map((c) => (
          <th key={c.key} className={c.key === "total_php" ? "num" : ""} onClick={() => { setSort({ key: c.key, dir: sort.key === c.key ? (-sort.dir as 1 | -1) : 1 }); setPage(1); }}>
            {c.label}{sort.key === c.key ? (sort.dir === 1 ? " ▲" : " ▼") : ""}</th>))}</tr></thead>
        <tbody>
          {shown.map((p) => (
            <tr key={p.id} className={`click${p.restricted ? " row-restricted" : ""}`} onDoubleClick={() => go({ page: "card", id: p.id })} onClick={() => go({ page: "card", id: p.id })} data-testid="queue-row">
              <td className="id">{p.id}{p.restricted && <span title="Обход запрета по счёту" data-testid="restricted-mark"> ⛔</span>}</td><td><div className="nowrap">{p.created_at.slice(0, 10)}</div><div className="sub2">{p.created_at.slice(11, 16)}</div></td><td>{p.maker}</td><td>{p.checker || ""}</td>
              <td><div>{p.tran_code}{p.steps?.length ? <span className="muted" title="Операция из нескольких проводок под одним ID"> +{p.steps.length}</span> : ""}</div><div className="sub2">{names[p.tran_code]}</div></td><td className="num strong">{fmt(p.total_php)}</td><td>{p.department}</td><td>{p.purpose}</td>
              <td>{p.error_code}</td><td>{p.is_reversal ? "да" : "нет"}</td>
              <td><span className={`badge ${p.op_status || p.status}`}>{STATUS_LABEL[p.op_status || p.status]}</span></td>
            </tr>))}
          {shown.length === 0 && <tr><td colSpan={COLS.length} className="muted">{!data ? (err ? "" : "Загрузка…") : find || from || to ? "Ничего не найдено" : active ? "Проводок в работе нет" : "Проводок нет"}</td></tr>}
        </tbody>
      </table></div>
      <div className="pager" data-testid="pager">
        <span className="muted" data-testid="pager-info">{total ? `${(page - 1) * size + 1}–${(page - 1) * size + shown.length} из ${total}` : "0 проводок"}</span>
        <button className="btn secondary" disabled={page <= 1} onClick={() => setPage(page - 1)} data-testid="page-prev" aria-label="Предыдущая страница"><Icon name="left" size={16} /></button>
        <span>стр. {page} из {pages}</span>
        <button className="btn secondary" disabled={page >= pages} onClick={() => setPage(page + 1)} data-testid="page-next" aria-label="Следующая страница"><Icon name="right" size={16} /></button>
        <label>на странице<select value={size} onChange={(e) => reset(setSize)(Number(e.target.value))} data-testid="page-size">{[20, 50, 100].map((n) => <option key={n}>{n}</option>)}</select></label>
      </div>
    </>
  );
}
