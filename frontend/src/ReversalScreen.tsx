import { useState } from "react";
import { api, ApiError, fmt, Posting, STATUS_LABEL } from "./api";
import type { Route } from "./App";
import { PageHead } from "./ui";

export default function ReversalScreen({ go }: { go: (r: Route) => void }) {
  const [num, setNum] = useState("");
  const [batch, setBatch] = useState("");
  const [rows, setRows] = useState<Posting[] | null>(null);
  const [err, setErr] = useState("");
  const search = async () => {
    setErr("");
    try { const q = [num && `number=${encodeURIComponent(num)}`, batch && `batch=${encodeURIComponent(batch)}`].filter(Boolean).join("&"); setRows(await api<Posting[]>("GET", `/api/reversal/search${q ? `?${q}` : ""}`)); }
    catch (e) { setErr((e as ApiError).message); }
  };
  const reverse = async (id: number) => {
    setErr("");
    try { const r = await api<Posting>("POST", `/api/postings/${id}/reverse`); go({ page: "card", id: r.id }); }
    catch (e) { setErr((e as ApiError).message); }
  };
  return (
    <>
      <PageHead crumbs={["Проводки", "Реверсал"]} title="Реверсал проводки" />
      <div className="card">
      <p className="muted">Введите номер (код) проводки или оставьте поле пустым — покажем ваши операции за 30 дней. Реверсал полный; реверсал реверсала невозможен. Проводки из батча реверсируются по одной; найти их можно по номеру батча.</p>
      <div className="actions" style={{ marginTop: 0 }}>
        <input style={{ maxWidth: 220 }} value={num} placeholder="№ проводки" onChange={(e) => setNum(e.target.value)} data-testid="rev-number" />
        <input style={{ maxWidth: 220 }} value={batch} placeholder="или № батча (B-2026-000012)" onChange={(e) => setBatch(e.target.value)} data-testid="rev-batch" />
        <button className="btn" onClick={search} data-testid="rev-search">Найти</button>
      </div>
      </div>
      {err && <div className="err" data-testid="error">{err}</div>}
      {rows && <div className="tablecard"><table data-testid="rev-table"><thead><tr><th>№</th><th>Дата</th><th>Исполнитель</th><th>Батч</th><th>Tran code</th><th>Сумма, PHP</th><th>Статус</th><th></th></tr></thead>
        <tbody>{rows.map((p) => <tr key={p.id}><td>{p.id}</td><td>{p.created_at.slice(0, 10)}</td><td>{p.maker}</td><td>{p.batch_number ? `${p.batch_number}${p.batch_name ? " · " + p.batch_name : ""}` : ""}</td><td>{p.tran_code}</td><td className="num">{fmt(p.total_php)}</td>
          <td><span className={`badge ${p.status}`}>{STATUS_LABEL[p.status]}</span></td>
          <td>{p.actions.reverse ? <button className="btn" onClick={() => reverse(p.id)} data-testid="rev-do">Реверсировать</button> : <span className="muted" data-testid="rev-na">{(p as any).reversible === false ? "реверсал запрещён для tran-кода" : "недоступно"}</span>}</td></tr>)}
          {rows.length === 0 && <tr><td colSpan={8} className="muted">Ничего не найдено</td></tr>}</tbody></table></div>}
    </>
  );
}
