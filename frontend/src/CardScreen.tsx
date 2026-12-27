import { useEffect, useState } from "react";
import { api, ApiError, fmt, getUser, Leg, Me, Posting, STATUS_LABEL } from "./api";
import type { Route } from "./App";
import { PageHead } from "./ui";

const LegsTable = ({ legs }: { legs: Leg[] }) => (
  <table style={{ marginTop: 8 }}><thead><tr><th>Сторона</th><th>Счёт</th><th>Клиентский счёт</th><th>Сумма</th><th>Валюта</th><th>Сумма, PHP</th></tr></thead>
    <tbody>{legs.map((l, i) => <tr key={i} className={l.restriction ? "row-restricted" : ""} data-testid={l.restriction ? "restricted-leg" : undefined}><td>{l.side === "DR" ? "Дебет" : "Кредит"}</td><td>{l.gl}</td><td>{l.client_account || ""}{l.restriction && <div className="restrict">⛔ {l.restriction_label}</div>}</td>
      <td className="num">{fmt(l.amount)}</td><td>{l.ccy}</td><td className="num">{l.amount_php ? fmt(l.amount_php) : ""}</td></tr>)}</tbody></table>);

const when = (s: string) => new Date(s + "Z").toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
const restrictedLines = (p: Posting) => [p.legs, ...(p.steps || []).map((s) => s.legs)].flat().filter((l) => l.restriction)
  .map((l) => `${l.side === "DR" ? "дебет" : "кредит"} ${l.client_account} на ${fmt(l.amount)} ${l.ccy ?? ""} (${l.restriction_label})`);

export default function CardScreen({ id, go }: { id: number; go: (r: Route) => void }) {
  const [p, setP] = useState<Posting | null>(null);
  const [err, setErr] = useState("");
  const [text, setText] = useState("");
  const [chatOpen, setChatOpen] = useState<boolean | null>(null);       // null — по умолчанию: открыта, когда есть что читать или идёт проверка
  const [me, setMe] = useState<Me | null>(null);
  const load = () => api<Posting>("GET", `/api/postings/${id}`).then(setP).catch((e) => setErr(e.message));
  useEffect(() => { setErr(""); setText(""); setChatOpen(null); load(); api<Me[]>("GET", "/api/users").then((u) => setMe(u.find((x) => x.username === getUser()) ?? null)); }, [id]);
  useEffect(() => { const t = setInterval(() => api<Posting>("GET", `/api/postings/${id}`).then(setP).catch(() => {}), 5000); return () => clearInterval(t); }, [id]);   // новые сообщения появляются сами

  const act = async (path: string, body?: unknown) => {
    setErr("");
    try { setP(await api<Posting>("POST", `/api/postings/${id}/${path}`, body)); }
    catch (e) { setErr((e as ApiError).message); load(); }
  };
  if (!p) return <div className="card">{err || "Загрузка…"}</div>;
  const a = p.actions;
  const hits = restrictedLines(p);
  const mine = me?.username === p.maker;
  const open = chatOpen ?? (p.comments.length > 0 || !!a.reject);
  const last = p.comments[p.comments.length - 1];
  const send = async () => { setErr(""); try { setP(await api<Posting>("POST", `/api/postings/${id}/comments`, { text })); setText(""); } catch (e) { setErr((e as ApiError).message); } };
  const reject = async () => { await act("reject", { comment: text }); setText(""); };
  const approve = () => {
    if (hits.length && !window.confirm(`Внимание: проводка идёт в обход запретов по счетам:\n\n${hits.join("\n")}\n\nПодтвердить?`)) return;
    act("approve");
  };
  return (
    <div data-testid="card">
      <PageHead crumbs={["Проводки", `№ ${p.id}`]} title={`${p.steps?.length ? "Операция" : "Проводка"} №${p.id}`}>
        <span className={`badge ${p.op_status || p.status}`} data-testid="status">{STATUS_LABEL[p.op_status || p.status]}</span>
        {p.steps?.length > 0 && <span className="badge" style={{ marginLeft: 6 }} title="Все проводки операции имеют один ID, идут к одному чекеру">{p.steps.length + 1} проводки · один ID</span>}
        {p.is_reversal && <span className="badge" style={{ marginLeft: 6 }}>реверсал №{p.original_id}</span>}
        {p.is_step && <span className="muted" style={{ marginLeft: 8, fontSize: 13 }}>шаг {p.step_no} операции</span>}
        {(p as any).parent_id && <a href="#" style={{ marginLeft: 8, fontSize: 13 }} onClick={(e) => { e.preventDefault(); go({ page: "card", id: (p as any).parent_id }); }} data-testid="parent-link">{p.is_step ? `к операции №${(p as any).parent_id}` : `связана с проводкой №${(p as any).parent_id}`}</a>}
      </PageHead>
      {p.batch_id && <div className="info" data-testid="batch-link">Проводка создана из батча <a href="#" onClick={(e) => { e.preventDefault(); go({ page: "batch", id: p.batch_id! }); }}>{p.batch_number}</a>{p.batch_name ? ` · ${p.batch_name}` : ""}. Контроль, отклонение и повтор выполняются над всем батчем.</div>}
      {((p as any).linked || []).length > 0 && <div className="info" data-testid="linked-list">Связанные проводки:{" "}
        {((p as any).linked as any[]).map((c) => <span key={c.id} style={{ marginRight: 10 }}><a href="#" onClick={(e) => { e.preventDefault(); go({ page: "card", id: c.id }); }}>№{c.id}</a> · {c.tran_code} · {STATUS_LABEL[c.status]}{c.error_text ? ` (${c.error_text})` : ""}</span>)}</div>}
      {hits.length > 0 && <div className="err restrict-banner" data-testid="restriction-banner">
        <b>⛔ {["prepared", "rejected", "auto_rejected"].includes(p.status) ? "По счетам действуют запреты" : p.force ? "Force posting в обход запретов по счетам" : "На счетах действуют запреты"}</b>
        <ul>{hits.map((h, i) => <li key={i}>{h}</li>)}</ul>
        {a.approve && <div>{p.force ? "Проверьте основание для обхода запрета перед подтверждением." : "Запрет установлен после отправки: подтвердить не получится, отклоните проводку."}</div>}
      </div>}
      <div className="split"><div className="main-col">
      <div className="card facts"><h2>Реквизиты</h2>
      <div className="row">
        <div><label>Tran code</label>{p.tran_code} · {p.tran_description}</div>
        <div><label>Исполнитель (мейкер)</label>{p.maker}</div>
        <div><label>Чекер</label>{p.checker || "—"}</div>
        <div><label>Подтвердил</label>{p.approver || "—"}</div>
      </div>
      <div className="row" style={{ marginTop: 8 }}>
        <div><label>Назначение</label>{p.purpose || "—"}</div>
        <div><label>Дата валютирования</label>{p.value_date}</div>
        <div><label className={p.payment_candidates.length > 1 ? "req" : ""}>Платёжный метод</label>
          {p.payment_candidates.length > 1 ?
            <select value={p.payment_method_id ?? ""} data-testid="pm-select" onChange={async (e) => { try { setErr(""); setP(await api<Posting>("PUT", `/api/postings/${id}/payment-method`, { payment_method_id: Number(e.target.value) || null })); } catch (x) { setErr((x as ApiError).message); } }}>
              <option value="">— выберите —</option>{p.payment_candidates.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>
            : (p.payment_method || "—")}</div>
        <div><label>Контроль</label>{!p.event_timestamp && ["prepared", "rejected", "auto_rejected"].includes(p.status) ? "определится при отправке" : p.needs_control ? "требуется" : "не требуется"}{p.force ? " · force" : ""}</div>
      </div>
      {Object.keys(p.extra || {}).length > 0 && <div className="muted" style={{ marginTop: 8 }}>Доп. поля: {Object.entries(p.extra).map(([k, v]) => `${k}=${v}`).join(", ")}</div>}
      </div>
      <div className="tablecard">{p.steps?.length > 0 && <h3 className="tablehead">Шаг 1 · {p.tran_code} · {p.tran_description}</h3>}<LegsTable legs={p.legs} /></div>
      {(p.steps || []).map((st) => (
        <div className="sub" key={st.id} data-testid="step-block" style={{ marginTop: 12 }}>
          <b>Шаг {st.step_no} · {st.tran_code} · {st.name || st.tran_description}</b>{" "}
          <span className={`badge ${st.status}`} data-testid="step-status">{STATUS_LABEL[st.status]}</span>
          {st.cbs_txn_id && <span className="muted"> · CBS {st.cbs_txn_id}</span>}
          <div style={{ marginTop: 6 }}><label className={st.payment_candidates.length > 1 ? "req" : ""}>Платёжный метод</label>
            {st.payment_candidates.length > 1 ?
              <select value={st.payment_method_id ?? ""} data-testid="step-pm-select" onChange={async (e) => { try { setErr(""); await api("PUT", `/api/postings/${st.id}/payment-method`, { payment_method_id: Number(e.target.value) || null }); load(); } catch (x) { setErr((x as ApiError).message); } }}>
                <option value="">— выберите —</option>{st.payment_candidates.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}</select>
              : (st.payment_method || "—")}</div>
          <LegsTable legs={st.legs} />
          {st.error_code && <div className="err" data-testid="step-error">Ошибка {st.error_code}: {st.error_text}</div>}
        </div>))}
      {p.comment && <div className="err" data-testid="comment">Комментарий: {p.comment}</div>}
      {(p.comments.length > 0 || a.comment) && !open && <div className="sub chatbar" data-testid="posting-chat" onClick={() => setChatOpen(true)} title="Развернуть переписку">
        <b>💬 Переписка мейкера и чекера</b>
        <span className="muted"> · {p.comments.length ? `сообщений: ${p.comments.length}` : "сообщений нет"}</span>
        {last && <span className="chatlast"> · {last.author}: {last.text}</span>}
        <span className="chatmore">{a.comment ? "написать / развернуть ▾" : "развернуть ▾"}</span>
      </div>}
      {(p.comments.length > 0 || a.comment) && open && <div className="sub" data-testid="posting-chat">
        <div style={{ display: "flex", justifyContent: "space-between" }}><b>💬 Переписка мейкера и чекера</b>
          <a href="#" onClick={(e) => { e.preventDefault(); setChatOpen(false); }} data-testid="chat-collapse">свернуть ▴</a></div>
        {p.comments.length === 0 && <div className="muted" style={{ marginTop: 6 }}>Сообщений пока нет.</div>}
        <div className="chat">
          {p.comments.map((m) => <div key={m.id} className={`msg${m.mine ? " mine" : ""}${m.kind === "reject" ? " rej" : ""}`} data-testid="chat-msg">
            <div className="muted" style={{ fontSize: 12 }}>{m.author_name} · {m.role} · {when(m.ts)}{m.kind === "reject" ? " · отклонил проводку" : ""}</div>
            <div style={{ whiteSpace: "pre-wrap" }}>{m.text}</div>
          </div>)}
        </div>
        {a.comment && <>
          <textarea className="big" style={{ minHeight: 60, marginTop: 8 }} value={text} onChange={(e) => setText(e.target.value)} placeholder={a.reject ? "Вопрос или замечание мейкеру (он же причина отклонения)" : mine ? "Ответ чекеру" : "Сообщение мейкеру"} data-testid="chat-text" />
          <div className="actions" style={{ marginTop: 6 }}><button className="btn" disabled={!text.trim()} onClick={send} data-testid="chat-send">Отправить сообщение</button></div>
        </>}
      </div>}
      {p.error_code && <div className="err" data-testid="cbs-error">Ошибка {p.error_code}: {p.error_text}</div>}
      {err && <div className="err" data-testid="error">{err}</div>}
      </div><div className="side-col">
      <div className="card decide">
        <h2>Действия</h2>
      <div className="actions">
        {a.edit && <button className="btn secondary" onClick={() => go({ page: "posting", editId: p.id })}>Править</button>}
        {a.submit && me?.force_posting && hits.length > 0 && <button className="btn danger" onClick={() => act("submit", { force: true })} data-testid="act-submit-force">Отправить с force posting</button>}
        {a.submit && <button className="btn" onClick={() => act("submit")} data-testid="act-submit">{p.status === "error" || p.status === "auto_rejected" || p.status === "rejected" ? "Отправить заново" : "Отправить на проверку"}</button>}
        {a.open && <button className="btn" onClick={() => act("open")} data-testid="act-open">Открыть на проверку</button>}
        {a.approve && <button className="btn" onClick={approve} data-testid="act-approve">Подтвердить</button>}
        {a.reject && <button className="btn danger" onClick={reject} data-testid="act-reject" title="Причина берётся из поля переписки; если оно пустое, из вашего последнего сообщения">Отклонить</button>}
        {a.retry && <button className="btn" onClick={() => act("retry")} data-testid="act-retry">Повторить с упавшего шага</button>}
        {a.reverse && <button className="btn secondary" title={p.steps?.length ? "Реверсируется вся операция: зеркальные проводки всех шагов в обратном порядке" : ""} onClick={async () => { try { const r = await api<Posting>("POST", `/api/postings/${p.id}/reverse`); go({ page: "card", id: r.id }); } catch (e) { setErr((e as ApiError).message); } }} data-testid="act-reverse">Реверсал</button>}
        {a.delete && <button className="btn danger" onClick={async () => {
          if (!window.confirm(`Удалить черновик №${p.id}? Это действие нельзя отменить (запись попадёт в журнал аудита).`)) return;
          try { await api("DELETE", `/api/postings/${p.id}`); go({ page: "queue" }); } catch (e) { setErr((e as ApiError).message); }
        }} data-testid="act-delete">Удалить черновик</button>}
        <button className="btn secondary" onClick={() => go({ page: "queue" })}>К очереди</button>
      </div>
      </div>
      <div className="card history"><h2>История</h2>
        <ul>
          <li className="done"><b>Создана</b><span>{p.maker} · {p.created_at.slice(0, 19).replace("T", " ")}</span></li>
          <li className={p.event_timestamp ? "done" : ""}><b>Отправлена на проверку</b><span>{p.event_timestamp?.slice(0, 19).replace("T", " ") || "—"}</span></li>
          <li className={p.approver ? "done" : ""}><b>Подтверждена чекером</b><span>{p.approver || "—"}</span></li>
          <li className={p.recorded_at ? "done" : ""}><b>Передана в CBS</b><span>{p.recorded_at?.slice(0, 19).replace("T", " ") || "—"}{p.cbs_txn_id && ` · CBS ${p.cbs_txn_id}`}</span></li>
        </ul>
      </div>
      </div></div>
    </div>
  );
}
