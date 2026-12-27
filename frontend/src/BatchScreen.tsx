import { useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, download, fmt, STATUS_LABEL, uploadFile } from "./api";
import type { Route } from "./App";
import { Icon, matches, PageHead, Search } from "./ui";

type BatchRow = {
  row_no: number; ref: string; step: number; data: Record<string, string>; status: string; error_code: string; error_text: string; warning: string;
  posting_id: number | null; posting_status: string | null; comments: string[];
};
type Batch = {
  id: number; number: string; name: string; file_name: string; status: string; status_label: string; maker: string; maker_name: string; checker: string | null; approver: string | null;
  explicit_checker: boolean; created_at: string; submitted_at: string | null; finished_at: string | null; row_count: number; op_count: number; error_rows: number; warn_rows: number;
  total_php: number; max_php: number; expected_count: number | null; expected_total: number | null; batch_errors: { code: string; message: string }[]; needs_control: boolean;
  comment: string; parent_batch_id: number | null; parent_number: string | null; next_batch: { id: number; number: string; status_label: string } | null;
  changes?: { changed: string[]; added: string[]; removed: string[] } | null; progress: { stage: string; done: number; total: number }; counts: Record<string, number>;
  actions: { submit: boolean; cancel: boolean; claim: boolean; approve: boolean; reject: boolean; retry: boolean; comment: boolean; reupload: boolean };
  comments: Msg[];
  rows_page?: { total: number; offset: number; rows: BatchRow[] };
};
type Msg = { id: number; author: string; author_name: string; role: string; ts: string; text: string; refs: string[]; kind: string; mine: boolean; batch_number: string; earlier: boolean };
type List = { batches: Batch[]; can_upload: boolean; can_review: boolean };

const BUSY = ["validating", "submitting", "processing"];
const Badge = ({ b }: { b: Batch }) => <span className={`badge ${b.status}`} data-testid="batch-status">{b.status_label}</span>;
const when = (s: string | null) => (s ? s.slice(0, 16).replace("T", " ") : "—");
const PAGE = 200;

function Progress({ b }: { b: Batch }) {
  if (!BUSY.includes(b.status) || !b.progress.total) return null;
  const pct = Math.min(100, Math.round((b.progress.done / b.progress.total) * 100));
  return <div data-testid="batch-progress"><div className="progress"><div style={{ width: `${pct}%` }} /></div>
    <span className="muted">{b.progress.stage || b.status_label}: {b.progress.done} из {b.progress.total}</span></div>;
}

export function BatchesScreen({ go, mode }: { go: (r: Route) => void; mode: "all" | "mine" | "review" }) {
  const [data, setData] = useState<List | null>(null);
  const [find, setFind] = useState("");
  const [err, setErr] = useState("");
  const [showUpload, setShowUpload] = useState(false);
  const load = useCallback(() => api<List>("GET", "/api/batches").then(setData).catch((e) => setErr(e.message)), []);
  useEffect(() => { load(); }, [load]);
  const busy = !!data?.batches.some((b) => BUSY.includes(b.status));
  useEffect(() => { const t = setInterval(load, busy ? 1500 : 5000); return () => clearInterval(t); }, [load, busy]);
  if (!data) return <div className="card">{err || "Загрузка…"}</div>;
  const me = currentLogin();
  const shown = data.batches.filter((b) => (mode === "all" || (mode === "mine" ? b.maker === me : b.maker !== me && (b.status === "review" || b.actions.claim || b.actions.approve)))
    && matches(find, b.number, b.name, b.file_name, b.maker, b.checker ?? "", b.status_label));
  const title = { all: "Все батчи", mine: "Мои загрузки", review: "На проверку" }[mode];
  return (
    <div data-testid="batches">
      <PageHead crumbs={["Батчи", title]} title="Батчи" right={<Search value={find} onChange={setFind} placeholder="Поиск по номеру и названию" testid="batch-search" />}>
        {data.can_upload && <button className="btn primary" onClick={() => setShowUpload(!showUpload)} data-testid="batch-new">{!showUpload && <Icon name="plus" size={18} />}{showUpload ? "Скрыть форму" : "Загрузить файл"}</button>}
      </PageHead>
      <div className="tabs">
        {([["all", "Все"], ["mine", "Мои загрузки"], ["review", "На проверку"]] as ["all" | "mine" | "review", string][]).map(([m, l]) => (
          <button key={m} className={mode === m ? "active" : ""} onClick={() => go({ page: "batches", mode: m })} data-testid={`btab-${m}`}>{l}</button>))}
      </div>
      {showUpload && data.can_upload && <UploadForm go={go} />}
      <div className="tablecard"><table data-testid="batch-table">
        <thead><tr><th>Номер</th><th>Название</th><th>Загрузил</th><th>Загружен</th><th>Операций</th><th>Строк</th><th>Сумма, PHP</th><th>Чекер</th><th>Статус</th></tr></thead>
        <tbody>
          {shown.map((b) => (
            <tr key={b.id} className="click" onClick={() => go({ page: "batch", id: b.id })} data-testid="batch-row">
              <td>{b.number}</td><td>{b.name}</td><td>{b.maker}</td><td>{when(b.created_at)}</td><td className="num">{b.op_count || ""}</td><td className="num">{b.row_count}</td>
              <td className="num">{b.total_php ? fmt(b.total_php) : ""}</td><td>{b.checker || ""}</td>
              <td><Badge b={b} />{b.error_rows > 0 && <span className="muted"> · ошибок: {b.error_rows}</span>}</td>
            </tr>))}
          {shown.length === 0 && <tr><td colSpan={9} className="muted">{find ? "Ничего не найдено" : "Батчей нет"}</td></tr>}
        </tbody>
      </table></div>
    </div>
  );
}

function currentLogin() { return localStorage.getItem("user") || "olga"; }

function UploadForm({ go, parent, onClose }: { go: (r: Route) => void; parent?: Batch; onClose?: () => void }) {
  const [codes, setCodes] = useState<{ code: string; description: string }[]>([]);
  const [checkers, setCheckers] = useState<{ username: string; full_name: string }[]>([]);
  const [tc, setTc] = useState("");
  const [name, setName] = useState(""); const [checker, setChecker] = useState(parent?.checker || "");
  const [cnt, setCnt] = useState(""); const [total, setTotal] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [over, setOver] = useState(false);
  const [err, setErr] = useState(""); const [dupId, setDupId] = useState<number | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => {
    api("GET", "/api/meta").then((r) => setCodes(r.tran_codes)).catch(() => {});
    api("GET", "/api/batches/checkers").then(setCheckers).catch(() => {});
  }, []);
  const submit = async () => {
    if (!file) { setErr("Выберите файл .xlsx"); return; }
    setErr(""); setDupId(null); setBusy(true);
    const q = new URLSearchParams({ filename: file.name, name, checker, expected_total: total });
    if (cnt) q.set("expected_count", cnt);
    if (parent) q.set("parent", String(parent.id));
    try { const b = await uploadFile<Batch>(`/api/batches?${q}`, file); go({ page: "batch", id: b.id }); }
    catch (e) { const x = e as ApiError; setErr(x.message); setDupId(x.extra?.batch_id ?? null); }
    finally { setBusy(false); }
  };
  return (
    <div className="sub" data-testid="batch-upload-form">
      {parent && <p style={{ margin: "0 0 8px" }} data-testid="fix-hint"><b>Исправленный файл взамен батча {parent.number}.</b> Исправьте строки в том же Excel-файле (ошибки и замечания чекера видны в таблице ниже и в отчёте) и загрузите его сюда. Новый батч продолжит переписку, чекер по умолчанию тот же, а изменённые операции будут отмечены, чтобы чекер проверил их в первую очередь.</p>}
      <div className="row">
        {!parent && <><div><label>Шаблон под tran-код</label>
          <select value={tc} onChange={(e) => setTc(e.target.value)} data-testid="bu-tc"><option value="">общий шаблон (без доп. полей)</option>
            {codes.map((c) => <option key={c.code} value={c.code}>{c.code} · {c.description}</option>)}</select></div>
        <div><label>&nbsp;</label><button className="btn secondary" onClick={() => download(`/api/batches/template${tc ? `?tran_code=${tc}` : ""}`, "batch-template.xlsx").catch((e) => setErr(e.message))} data-testid="bu-template">Скачать шаблон</button></div></>}
        <div><label>Название батча (необязательно)</label><input value={name} maxLength={100} onChange={(e) => setName(e.target.value)} placeholder={parent ? `по умолчанию «${parent.name}»` : "по умолчанию имя файла"} data-testid="bu-name" /></div>
        <div><label>Чекер (необязательно)</label>
          <select value={checker} onChange={(e) => setChecker(e.target.value)} data-testid="bu-checker"><option value="">{parent?.checker ? "тот же, что у прежней версии" : "определит система"}</option>
            {checkers.map((c) => <option key={c.username} value={c.username}>{c.full_name}</option>)}</select></div>
        <div><label>Контрольно: число операций</label><input value={cnt} onChange={(e) => setCnt(e.target.value.replace(/\D/g, ""))} data-testid="bu-count" /></div>
        <div><label>Контрольно: сумма дебетов, PHP</label><input value={total} onChange={(e) => setTotal(e.target.value)} data-testid="bu-total" /></div>
      </div>
      <div className={`drop${over ? " over" : ""}`} style={{ marginTop: 12 }}
           onDragOver={(e) => { e.preventDefault(); setOver(true); }} onDragLeave={() => setOver(false)}
           onDrop={(e) => { e.preventDefault(); setOver(false); const f = e.dataTransfer.files?.[0]; if (f) setFile(f); }}>
        {file ? <b data-testid="bu-file-name">{file.name}</b> : "Перетащите файл .xlsx сюда или"}{" "}
        <button className="btn secondary" onClick={() => input.current?.click()}>Выбрать файл</button>
        <input ref={input} type="file" accept=".xlsx" style={{ display: "none" }} data-testid="bu-file" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
      </div>
      {!parent && <p className="muted" style={{ margin: "8px 0 0" }}>Один лист; строка файла = пара «дебет → кредит» с суммой; строки с одним ref образуют одну операцию (многоплечевую или цепочку по колонке step). Канал у всех проводок батча: Batch. Все проверки выполняются от вашего имени, как при вводе на экране проводок; при любой ошибке батч не принимается целиком.</p>}
      {err && <div className="err" data-testid="bu-error">{err}{dupId && <> <a href="#" onClick={(e) => { e.preventDefault(); go({ page: "batch", id: dupId }); }}>Открыть прежний батч</a></>}</div>}
      <div className="actions"><button className="btn" onClick={submit} disabled={busy} data-testid="bu-submit">{busy ? "Загрузка…" : parent ? "Загрузить исправленный файл и проверить" : "Загрузить и проверить"}</button>
        {onClose && <button className="btn secondary" onClick={onClose}>Закрыть</button>}</div>
    </div>
  );
}

export function BatchCard({ id, go }: { id: number; go: (r: Route) => void }) {
  const [b, setB] = useState<Batch | null>(null);
  const [flt, setFlt] = useState<"all" | "errors" | "warnings">("all");
  const [offset, setOffset] = useState(0);
  const [err, setErr] = useState("");
  const [text, setText] = useState("");
  const [sel, setSel] = useState<string[]>([]);
  const [chatOpen, setChatOpen] = useState(false);
  const [fixOpen, setFixOpen] = useState(false);
  const chatRef = useRef<HTMLDivElement>(null);
  useEffect(() => {                       // переписка сворачивается, когда фокус уходит с неё (отметки строк в таблице не в счёт)
    if (!chatOpen) return;
    const h = (e: MouseEvent) => {
      const t = e.target as HTMLElement;
      if (chatRef.current?.contains(t) || t.closest("[data-chat-keep]")) return;
      setChatOpen(false);
    };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, [chatOpen]);
  const load = useCallback(() => api<Batch>("GET", `/api/batches/${id}?flt=${flt}&offset=${offset}&limit=${PAGE}`).then(setB).catch((e) => setErr(e.message)), [id, flt, offset]);
  useEffect(() => { setB(null); setErr(""); setOffset(0); setFlt("all"); setChatOpen(false); setFixOpen(false); setSel([]); setText(""); }, [id]);
  useEffect(() => { load(); }, [load]);
  const busy = !!b && BUSY.includes(b.status);
  useEffect(() => { if (!busy) return; const t = setInterval(load, 1200); return () => clearInterval(t); }, [busy, load]);

  const act = async (what: string, body?: unknown) => {
    setErr("");
    try { await api("POST", `/api/batches/${id}/${what}`, body); await load(); }
    catch (e) { setErr((e as ApiError).message); load(); }
  };
  const dl = (path: string, name: string) => download(`/api/batches/${id}/${path}`, name).catch((e) => setErr(e.message));
  if (!b) return <div className="card">{err || "Загрузка…"}</div>;
  const a = b.actions;
  const page = b.rows_page!;
  const reviewing = a.approve || a.reject;
  const toggle = (ref: string) => setSel(sel.includes(ref) ? sel.filter((x) => x !== ref) : [...sel, ref]);
  const send = async () => {
    setErr("");
    try { await api("POST", `/api/batches/${id}/comments`, { text, refs: sel }); setText(""); setSel([]); await load(); }
    catch (e) { setErr((e as ApiError).message); }
  };
  const doReject = async () => { await act("reject", { comment: text, refs: sel }); setText(""); setSel([]); };
  const last = b.comments[b.comments.length - 1];
  const ch = b.changes;
  const mark = (ref: string) => ch?.added.includes(ref) ? "новая" : ch?.changed.includes(ref) ? "изменена" : "";
  const pageRefs = Array.from(new Set(page.rows.map((r) => r.ref)));
  const c = b.counts || {};
  return (
    <div data-testid="batch-card">
      <PageHead crumbs={["Батчи", b.number]} title={`Батч ${b.number}`}>
        <Badge b={b} /> {b.name && <span className="muted">{b.name}</span>}
        {b.parent_batch_id && <a href="#" style={{ marginLeft: 8, fontSize: 13, fontWeight: 400 }} onClick={(e) => { e.preventDefault(); go({ page: "batch", id: b.parent_batch_id! }); }} data-testid="batch-parent">исправление батча {b.parent_number}</a>}
      </PageHead>
      <a href="#" onClick={(e) => { e.preventDefault(); go({ page: "batches" }); }}>← к списку батчей</a>
      <div className="card">
      <Progress b={b} />
      <div className="row">
        <div><label>Загрузил (мейкер)</label>{b.maker_name} ({b.maker})</div>
        <div><label>Файл</label>{b.file_name}</div>
        <div><label>Загружен</label>{when(b.created_at)}</div>
        <div><label>Чекер</label>{b.checker || "—"}{b.explicit_checker ? " (назначен мейкером)" : ""}</div>
        <div><label>Подтвердил</label>{b.approver || "—"}</div>
        <div><label>Контроль</label>{b.submitted_at ? (b.needs_control ? "требуется (весь файл одним чекером)" : "не требуется") : "определится при отправке"}</div>
      </div>
      <div className="kpis" data-testid="batch-kpis">
        <div><b>{b.row_count}</b><span>строк</span></div><div><b>{b.op_count}</b><span>операций</span></div>
        <div><b>{fmt(b.total_php)}</b><span>сумма, PHP</span></div><div><b>{fmt(b.max_php)}</b><span>самая крупная проводка</span></div>
        {b.error_rows > 0 && <div><b style={{ color: "var(--bad)" }}>{b.error_rows}</b><span>строк с ошибками</span></div>}
        {b.warn_rows > 0 && <div><b style={{ color: "var(--warn)" }}>{b.warn_rows}</b><span>предупреждений</span></div>}
        {c.transferred != null && <div><b>{c.transferred}</b><span>передано в АБС</span></div>}
        {(c.error || c.error_steps) ? <div><b style={{ color: "var(--bad)" }}>{(c.error || 0) + (c.error_steps || 0)}</b><span>отказов АБС</span></div> : null}
        {c.review != null && <div><b>{c.review}</b><span>на проверке</span></div>}
      </div>
      {b.expected_count != null || b.expected_total != null ? <p className="muted" style={{ margin: 0 }}>Контрольные итоги из формы: {b.expected_count != null ? `операций ${b.expected_count}` : ""}{b.expected_total != null ? ` · сумма ${fmt(b.expected_total)} PHP` : ""}</p> : null}
      </div>
      {b.batch_errors.map((e, i) => <div className="err" key={i} data-testid="batch-error"><b>{e.code}</b>: {e.message}</div>)}
      {b.status === "invalid" && !b.batch_errors.length && <div className="err">Режим «всё или ничего»: в файле есть ошибки, проводки не созданы. Исправьте строки (список ниже, отчёт можно скачать в Excel) и нажмите «Загрузить исправленный файл».</div>}
      {b.status === "validated" && <div className="good" data-testid="batch-ok">Ошибок нет. Проводки ещё не созданы: после подтверждения система создаст их от вашего имени и отправит {b.needs_control ? "чекеру" : "по правилам контроля чекеру или сразу в АБС"}.</div>}
      {b.status === "processing_error" && <div className="err">Передача остановлена на отказе АБС: принятые проводки остаются переданными, остальные ждут. Устраните причину и нажмите «Продолжить».</div>}
      {b.status === "rejected" && <div className="err" data-testid="batch-rejected">Батч отклонён чекером {b.checker}. {b.comment && <>Комментарий: <b>{b.comment}</b></>} Причины видны в переписке и в колонке 💬 таблицы. Исправьте файл и нажмите «Загрузить исправленный файл».</div>}
      {b.status === "expired" && <div className="err">{b.comment}</div>}
      {b.next_batch && <div className="good" data-testid="batch-next">Загружен исправленный файл: <a href="#" onClick={(e) => { e.preventDefault(); go({ page: "batch", id: b.next_batch!.id }); }}>батч {b.next_batch.number}</a> ({b.next_batch.status_label}).</div>}
      {err && <div className="err" data-testid="error">{err}</div>}
      <div className="actions">
        {a.reupload && <button className="btn" onClick={() => setFixOpen(!fixOpen)} data-testid="batch-reupload">Загрузить исправленный файл</button>}
        {a.submit && <button className="btn ok" onClick={() => act("submit")} data-testid="batch-submit">Подтвердить и отправить</button>}
        {a.cancel && <button className="btn secondary" onClick={() => act("cancel")} data-testid="batch-cancel">Отменить батч</button>}
        {a.claim && <button className="btn" onClick={() => act("claim")} data-testid="batch-claim">Открыть для проверки</button>}
        {a.approve && <button className="btn ok" onClick={() => act("approve")} data-testid="batch-approve">Одобрить весь батч</button>}
        {a.reject && <button className="btn danger" onClick={doReject} data-testid="batch-reject" title="Текст из поля переписки станет причиной отклонения; если поле пустое, причиной будут уже написанные вами сообщения">Отклонить батч</button>}
        {a.retry && <button className="btn" onClick={() => act("retry")} data-testid="batch-retry">Продолжить с упавшей строки</button>}
        <button className="btn secondary" onClick={() => dl("report", `report-${b.number}.xlsx`)} data-testid="batch-report">Отчёт по строкам (Excel)</button>
        <button className="btn secondary" onClick={() => dl("file", b.file_name)} data-testid="batch-file">Исходный файл</button>
      </div>
      {fixOpen && a.reupload && <UploadForm go={go} parent={b} onClose={() => setFixOpen(false)} />}
      {(b.comments.length > 0 || a.comment) && !chatOpen && <div className="sub chatbar" data-testid="batch-chat" ref={chatRef} onClick={() => setChatOpen(true)} title="Развернуть переписку">
        <b>💬 Переписка мейкера и чекера</b>
        <span className="muted"> · {b.comments.length ? `сообщений: ${b.comments.length}` : "сообщений нет"}</span>
        {last && <span className="chatlast"> · {last.author}: {last.text}</span>}
        {sel.length > 0 && <span className="chip">отмечено операций: {sel.length}</span>}
        {text.trim() && <span className="chip">есть черновик</span>}
        <span className="chatmore">{a.comment ? "написать / развернуть ▾" : "развернуть ▾"}</span>
      </div>}
      {(b.comments.length > 0 || a.comment) && chatOpen && <div className="sub" data-testid="batch-chat" ref={chatRef}>
        <div style={{ display: "flex", justifyContent: "space-between" }}><b>💬 Переписка мейкера и чекера</b>
          <a href="#" onClick={(e) => { e.preventDefault(); setChatOpen(false); }} data-testid="chat-collapse">свернуть ▴</a></div>
        {b.comments.length === 0 && <div className="muted" style={{ marginTop: 6 }}>Сообщений пока нет.</div>}
        <div className="chat">
          {b.comments.map((m, i) => <div key={m.id} style={{ display: "contents" }}>
            {(i === 0 ? m.earlier : b.comments[i - 1].batch_number !== m.batch_number) && <div className="chatsep">{m.earlier ? `Батч ${m.batch_number} (прежняя версия)` : `Батч ${m.batch_number} (исправленный файл)`}</div>}
            <div className={`msg${m.mine ? " mine" : ""}${m.kind === "reject" ? " rej" : ""}`} data-testid="chat-msg">
            <div className="muted" style={{ fontSize: 12 }}>{m.author_name} · {m.role} · {when(m.ts)}{m.kind === "reject" ? " · отклонил батч" : ""}</div>
            {m.refs.length > 0 && <div>{m.refs.map((r) => <span className="chip" key={r}>{r}</span>)}</div>}
            <div style={{ whiteSpace: "pre-wrap" }}>{m.text}</div>
          </div></div>)}
        </div>
        {a.comment && <>
          <div className="muted" style={{ fontSize: 13, margin: "8px 0 4px" }}>
            {sel.length ? <>К проводкам: {sel.map((r) => <span className="chip" key={r}>{r} <a href="#" onClick={(e) => { e.preventDefault(); toggle(r); }}>×</a></span>)} <a href="#" onClick={(e) => { e.preventDefault(); setSel([]); }}>снять отметки</a></>
              : "Сообщение ко всему батчу. Чтобы написать о конкретных проводках, отметьте их галочками в таблице."}</div>
          <textarea className="big" style={{ minHeight: 60 }} autoFocus value={text} onChange={(e) => setText(e.target.value)} placeholder={reviewing ? "Вопрос или замечание мейкеру" : "Ответ чекеру"} data-testid="chat-text" />
          <div className="actions" style={{ marginTop: 6 }}><button className="btn" disabled={!text.trim()} onClick={send} data-testid="chat-send">Отправить сообщение</button></div>
        </>}
      </div>}
      <h3 className="section">Строки файла</h3>
      {ch && <p className="muted" style={{ margin: "0 0 6px" }} data-testid="batch-changes">По сравнению с батчем {b.parent_number}: {ch.changed.length + ch.added.length + ch.removed.length === 0 ? "операции те же" : <>
        {ch.changed.length > 0 && <>изменены {ch.changed.map((r) => <span className="chip chg" key={r}>{r}</span>)}</>}
        {ch.added.length > 0 && <> новые {ch.added.map((r) => <span className="chip chg" key={r}>{r}</span>)}</>}
        {ch.removed.length > 0 && <> удалены {ch.removed.map((r) => <span className="chip" key={r}>{r}</span>)}</>}</>}</p>}
      <div className="tabs">
        {([["all", "Все"], ["errors", "Ошибки"], ["warnings", "Предупреждения"]] as ["all" | "errors" | "warnings", string][]).map(([m, l]) => (
          <button key={m} className={flt === m ? "active" : ""} onClick={() => { setFlt(m); setOffset(0); }} data-testid={`rtab-${m}`}>{l}</button>))}
        <span className="muted" style={{ alignSelf: "center" }}>{page.total} строк{page.total > PAGE ? `, показано ${page.offset + 1}–${Math.min(page.offset + PAGE, page.total)}` : ""}</span>
        {page.total > PAGE && <><button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - PAGE))}>←</button>
          <button disabled={offset + PAGE >= page.total} onClick={() => setOffset(offset + PAGE)}>→</button></>}
      </div>
      <div className="scroll-table">
        <table data-testid="batch-rows">
          <thead><tr>{a.comment && <th title="Отметить все операции на странице"><input type="checkbox" data-chat-keep="1" checked={pageRefs.length > 0 && pageRefs.every((r) => sel.includes(r))} onChange={(e) => setSel(e.target.checked ? Array.from(new Set([...sel, ...pageRefs])) : sel.filter((r) => !pageRefs.includes(r)))} /></th>}
            <th>Стр.</th><th>ref</th><th>step</th><th>Tran code</th><th>Дебет</th><th>Кредит</th><th className="num">Сумма</th><th>Назначение</th><th>Статус</th><th>Ошибка / предупреждение</th><th>Проводка</th><th title="Сообщения переписки об этой операции">💬</th></tr></thead>
          <tbody>
            {page.rows.map((r, i) => {
              const first = i === 0 || page.rows[i - 1].ref !== r.ref;
              return (
                <tr key={r.row_no} className={(sel.includes(r.ref) ? "row-sel " : "") + (r.status === "invalid" ? "row-bad" : r.warning ? "row-warn" : r.status === "pending" ? "row-pending" : "")} data-testid="brow">
                  {a.comment && <td>{first ? <input type="checkbox" data-chat-keep="1" checked={sel.includes(r.ref)} onChange={() => toggle(r.ref)} data-testid="row-check" /> : ""}</td>}
                  <td>{r.row_no}</td><td>{r.ref}{first && mark(r.ref) && <> <span className="chip chg" data-testid="row-changed">{mark(r.ref)}</span></>}</td><td>{r.step > 1 || r.data.step ? r.data.step || r.step : ""}</td><td>{r.data.tran_code}</td><td>{r.data.dr_account}</td><td>{r.data.cr_account}</td>
                  <td className="num">{r.data.amount}</td>
                  <td className="cell" style={{ maxWidth: 260 }} title={r.data.purpose}>{r.data.purpose}</td>
                  <td>{r.status === "valid" ? "✓" : r.status === "invalid" ? "ошибка" : "—"}</td>
                  <td className={r.error_text ? "errtxt" : "warntxt"}>{r.error_text ? <><b>{r.error_code}</b>: {r.error_text}</> : r.warning}</td>
                  <td>{r.posting_id ? <a href="#" onClick={(e) => { e.preventDefault(); go({ page: "card", id: r.posting_id! }); }}>№{r.posting_id}</a> : ""}
                    {r.posting_status && <> <span className={`badge ${r.posting_status}`}>{STATUS_LABEL[r.posting_status] ?? r.posting_status}</span></>}</td>
                  <td>{first && r.comments.length > 0 ? <span className="chip" title={r.comments.join("\n")} data-testid="row-comments">💬 {r.comments.length}</span> : ""}</td>
                </tr>);
            })}
            {page.rows.length === 0 && <tr><td colSpan={13} className="muted">Нет строк</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
