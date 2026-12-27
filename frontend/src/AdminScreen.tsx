import { useEffect, useMemo, useRef, useState } from "react";
import { api, ApiError, Me } from "./api";
import { createPortal } from "react-dom";
import { Icon, PageHead, Search } from "./ui";
import LinksEditor from "./LinksEditor";
import SetItemsEditor from "./SetItemsEditor";
import TagInput from "./TagInput";

type Tab = "settings" | "catalogs" | "api" | "audit";

// Поля пользователя, которые влияют только на некоторые роли: у остальных ролей они не показываются в форме,
// в таблице выводятся как «—», а на сервере обнуляются при сохранении (серверная константа ROLE_FIELDS)
const USER_FIELD_ROLES: Record<string, string[]> = {
  limit_php: ["maker", "both"], force_posting: ["maker", "both"], novice_until: ["maker", "both"], work_start: ["maker", "both"], work_end: ["maker", "both"],
  controlled_departments: ["checker", "both"], admin_rights: ["admin"],
  account_rules: ["maker", "checker", "both"], tran_codes: ["maker", "checker", "both"], special_permissions: ["maker", "checker", "both"],
};

const TAB_TITLE: Record<Tab, string> = { settings: "Настройки контроля", catalogs: "Справочники", api: "Реестр API-методов", audit: "Журнал аудита" };

export default function AdminScreen({ me, tab, menuSlot }: { me: Me | null; tab: Tab; menuSlot: HTMLElement | null }) {
  const isAdmin = !!me && me.admin_rights.length > 0;
  if (!isAdmin) return null;
  if (tab === "catalogs") return <Catalogs me={me} menuSlot={menuSlot} />;
  return (<>
    <PageHead crumbs={["Администрирование", TAB_TITLE[tab]]} title={TAB_TITLE[tab]} />
    <div className="card">
      {tab === "settings" && <Settings />}
      {tab === "api" && <ApiMethods />}
      {tab === "audit" && <Audit />}
    </div>
  </>);
}

const errText = (e: unknown) => (e as ApiError).message || String(e);

// ---------------------------------------------------------------- настройки контроля
function Settings() {
  const [s, setS] = useState<any>(null);
  const [methods, setMethods] = useState<any[]>([]);
  const [msg, setMsg] = useState(""); const [err, setErr] = useState("");
  useEffect(() => { api("GET", "/api/admin/settings").then(setS); api("GET", "/api/admin/api-methods").then(setMethods).catch(() => setMethods([])); }, []);
  const [t, setT] = useState<any>({ amount_php: "100", tran_code: "", maker: "", department: "", currency: "PHP", channel: "", novice: false, force: false, rnd: "0.5", posting_id: "", batch_size: "0", batch_total_php: "0", batch_max_php: "0" });
  const [testRes, setTestRes] = useState<any>(null);
  if (!s) return null;
  const set = (k: string, v: any) => setS({ ...s, [k]: v });
  const save = async () => {
    setMsg(""); setErr("");
    try {
      const r = await api("PUT", "/api/admin/settings", { routing_expr: s.routing_expr ?? "", default_api_method: s.default_api_method,
        batch_limit_php: Number(String(s.batch_limit_php ?? 0).replace(",", ".")) || 0, batch_max_rows: Number(s.batch_max_rows || 5000) });
      setS(r); setMsg("Сохранено");
    } catch (e) { setErr(errText(e)); }
  };
  const runTest = async () => {
    setTestRes(null); setErr("");
    try {
      const r = await api("POST", "/api/admin/routing-test", { expr: s.routing_expr ?? "", posting_id: t.posting_id ? Number(t.posting_id) : null,
        amount_php: Number(t.amount_php || 0), tran_code: t.tran_code, maker: t.maker, department: t.department, currency: t.currency, channel: t.channel,
        novice: t.novice, force: t.force, rnd: Number(String(t.rnd).replace(",", ".")),
        batch_size: Number(t.batch_size || 0), batch_total_php: Number(t.batch_total_php || 0), batch_max_php: Number(t.batch_max_php || 0) });
      setTestRes(r);
    } catch (e) { setErr(errText(e)); }
  };
  const tset = (k: string, v: any) => setT({ ...t, [k]: v });
  const autoReject = async () => { setMsg(""); setErr(""); try { const r = await api("POST", "/api/admin/auto-reject"); setMsg(`Автоотклонено проводок: ${r.rejected}`); } catch (e) { setErr(errText(e)); } };
  return (<>
    <label className="req">Маршрутизация на чекера (4eyes): логическое выражение; 1 — проводка уходит к чекеру, 0 — нет <RoutingHelp /></label>
    <textarea className="expr" value={s.routing_expr ?? ""} rows={10} spellCheck={false} onChange={(e) => set("routing_expr", e.target.value)} data-testid="set-routing"
              placeholder="amount_php >= 500000 OR (novice = true AND rnd >= 0) OR rnd >= 0.4" />
    <details className="routing-test" open>
      <summary>Проверить выражение на примерной проводке</summary>
      <div className="row">
        <div><label>Сумма, PHP</label><input value={t.amount_php} onChange={(e) => tset("amount_php", e.target.value)} data-testid="rt-amount" /></div>
        <div><label>Tran code</label><input value={t.tran_code} onChange={(e) => tset("tran_code", e.target.value)} /></div>
        <div><label>Мейкер (логин)</label><input value={t.maker} onChange={(e) => tset("maker", e.target.value)} /></div>
        <div><label>Подразделение</label><input value={t.department} onChange={(e) => tset("department", e.target.value)} /></div>
        <div><label>Валюта</label><input value={t.currency} onChange={(e) => tset("currency", e.target.value)} /></div>
        <div><label>Канал (channel)</label><input value={t.channel} onChange={(e) => tset("channel", e.target.value)} data-testid="rt-channel" /></div>
        <div><label>rnd, 0–1</label><input value={t.rnd} onChange={(e) => tset("rnd", e.target.value)} data-testid="rt-rnd" /></div>
        <div><label>Батч: операций</label><input value={t.batch_size} onChange={(e) => tset("batch_size", e.target.value)} /></div>
        <div><label>Батч: сумма, PHP</label><input value={t.batch_total_php} onChange={(e) => tset("batch_total_php", e.target.value)} /></div>
        <div><label>Батч: макс. проводка, PHP</label><input value={t.batch_max_php} onChange={(e) => tset("batch_max_php", e.target.value)} /></div>
        <div><label>или № проводки (берутся её данные)</label><input value={t.posting_id} onChange={(e) => tset("posting_id", e.target.value)} /></div>
      </div>
      <div className="actions" style={{ alignItems: "center" }}>
        <label style={{ margin: 0 }}><input type="checkbox" checked={t.novice} onChange={(e) => tset("novice", e.target.checked)} /> новичок</label>
        <label style={{ margin: 0 }}><input type="checkbox" checked={t.force} onChange={(e) => tset("force", e.target.checked)} /> force</label>
        <button className="btn secondary" onClick={runTest} data-testid="rt-run">Проверить</button>
        {testRes && <b data-testid="rt-result" style={{ color: testRes.result ? "var(--ok)" : "var(--bad)" }}>Результат: {testRes.result} ({testRes.result ? "к чекеру" : "без чекера"})</b>}
      </div>
    </details>
    <h3 style={{ margin: "18px 0 0", fontSize: 14 }}>Загрузка батчей из Excel</h3>
    <div className="row">
      <div><label>Лимит суммы батча, PHP (0 — без лимита)</label><input value={s.batch_limit_php ?? 0} onChange={(e) => set("batch_limit_php", e.target.value)} data-testid="set-batch-limit" /></div>
      <div><label>Максимум строк в файле</label><input value={s.batch_max_rows ?? 5000} onChange={(e) => set("batch_max_rows", e.target.value)} data-testid="set-batch-rows" /></div>
    </div>
    <p className="muted">Лимит батча сравнивается с суммой дебетов всех проводок файла и проверяется всегда, вместе с лимитом мейкера на каждую операцию. Загружать батчи могут пользователи со спец. разрешением <code>batch_upload</code>, проверять — со спец. разрешением <code>batch_review</code> (Справочники → Пользователи).</p>
    <label>API-метод по умолчанию (для проводок без клиентских счетов)</label>
    <select value={s.default_api_method ?? ""} onChange={(e) => set("default_api_method", e.target.value)} data-testid="set-default-api">
      {methods.map((m) => <option key={m.id} value={m.id}>{m.id} · {m.name}</option>)}</select>
    {err && <div className="err" data-testid="error">{err}</div>}{msg && <div className="good" data-testid="msg">{msg}</div>}
    <div className="actions"><button className="btn" onClick={save} data-testid="set-save">Сохранить</button>
      <button className="btn secondary" onClick={autoReject} data-testid="auto-reject">Запустить автоотклонение сейчас</button></div>
    <p className="muted">По расписанию автоотклонение работает в 24:00 по Маниле (16:00 UTC): проводки «на проверке» уходят в архив мейкера.</p>
  </>);
}

function RoutingHelp() {
  const [open, setOpen] = useState(false);
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <span className="help inline" ref={ref}>
      <span className={`help-icon${open ? " on" : ""}`} onClick={() => setOpen(!open)} role="button" title="Справка" data-testid="routing-help-icon">?</span>
      {open && <div className="help-pop" data-testid="routing-help">
        <h3>Выражение маршрутизации</h3>
        <p>Выражение считается при отправке каждой проводки, с экрана или через API. Результат 1 (истина): проводка уходит к чекеру. Результат 0: к чекеру не уходит и сразу передаётся в АБС. Пустое выражение: всегда к чекеру. Force posting и проводка с явно названным чекером (API) всегда идут к чекеру независимо от выражения. Ошибка вычисления тоже отправляет проводку к чекеру.</p>
        <b>Синтаксис</b>
        <p><code>поле оператор значение</code>, условия соединяются <code>AND</code>, <code>OR</code>, <code>NOT</code> и скобками. Операторы: <code>=</code> <code>!=</code> <code>&gt;</code> <code>&gt;=</code> <code>&lt;</code> <code>&lt;=</code> <code>~</code> (маска, <code>*</code> — любые символы), <code>IN (a, b)</code>, <code>NOT IN (a, b)</code>. Текст с пробелами берите в кавычки.</p>
        <b>Поля</b>
        <table><tbody>
          {[["amount_php", "сумма в PHP (у цепочки — самая крупная проводка)"], ["tran_code", "tran-код (у цепочки — код цепочки)"], ["maker", "логин мейкера"], ["department", "подразделение"],
            ["debit_gl / credit_gl", "счета GL по дебету и кредиту"], ["currency", "валюты проводок через запятую"], ["force", "force posting: true / false"],
            ["novice", "мейкер — новичок: true / false"], ["channel", "канал: для проводок из батча всегда Batch, иначе доп. поле «Канал» операции (пустое, если не заполнено)"],
            ["batch_size / batch_total_php / batch_max_php", "для батча: число операций, сумма всех проводок и самая крупная проводка в PHP; для обычных проводок 0. Условие по сумме батча защищает от дробления: каждая проводка ниже порога, а батч в сумме выше"],
            ["rnd", "случайное число от 0 до 1, одно на операцию; начальное значение генератора — время отправки в мс (оно и rnd записываются в журнал аудита)"]]
            .map(([f, d]) => <tr key={f}><td><code>{f}</code></td><td>{d}</td></tr>)}
        </tbody></table>
        <b>Примеры</b>
        <ul>
          <li><code>amount_php &gt;= 500000 OR (novice = true AND rnd &gt;= 0) OR (novice = false AND rnd &gt;= 0.4)</code> — прежняя логика: выше порога всегда, новичок всегда, остальные с вероятностью 60%</li>
          <li><code>channel = "Batch" AND (batch_total_php &gt;= 1000000 OR novice = true OR rnd &lt; 0.2)</code> — батч уходит к одному чекеру, если сумма от миллиона, мейкер новичок, или в 20% случаев (для батча решение одно на весь файл)</li>
          <li><code>channel IN ("Web", "Mobile") AND amount_php &gt;= 10000 OR rnd &gt;= 0.8</code> — крупные платежи из каналов всегда, остальные 20%</li>
          <li><code>NOT (tran_code IN (301, 501)) OR rnd &gt;= 0.5</code> — коды 301 и 501 в половине случаев, остальные всегда</li>
        </ul>
      </div>}
    </span>
  );
}

// ---------------------------------------------------------------- справочники
type Field = { name: string; type: string; required: boolean; label: string; options?: string[] | null; option_labels?: Record<string, string> | null; hint?: string | null; default?: any };
type Cat = { hidden?: boolean; id: string; title: string; key: string; auto_key: boolean; right: string; fields: Field[] };
// поля, которые выбираются из другого справочника: "справочник.поле" -> источник
const REFS: Record<string, string> = {
  "tran_codes.field_set_id": "field_sets", "tran_links.parent_code": "tran_codes", "tran_links.child_code": "tran_codes", "client_accounts.client_id": "clients",
  "users.tran_codes": "tran_codes", "client_accounts.gl": "accounts", "accounts.parent": "accounts", "accounts.currency": "currencies", "rates.currency": "currencies", "payment_methods.api_method_id": "api",
};

// списковые поля с фиксированным набором значений (серверные константы ADMIN_RIGHTS и SPECIAL)
const LIST_OPTS: Record<string, string[]> = {
  "users.admin_rights": ["users", "trancodes", "accounts", "rates", "payment_methods_api", "control_settings", "special_permissions"],
  "users.special_permissions": ["client_gl_without_account", "batch_upload", "batch_review"],
};

function Catalogs({ me, menuSlot }: { me: Me | null; menuSlot: HTMLElement | null }) {
  const [closed, setClosed] = useState<Record<string, boolean>>({});
  const [list, setList] = useState<Cat[]>([]);
  const [cid, setCid] = useState("tran_codes");
  const [rows, setRows] = useState<any[]>([]);
  const [q, setQ] = useState("");
  const [edit, setEdit] = useState<{ row: any; isNew: boolean } | null>(null);
  const [draftSteps, setDraftSteps] = useState<any[]>([]);
  const [refs, setRefs] = useState<Record<string, { value: string; label: string }[]>>({});
  const [err, setErr] = useState(""); const [msg, setMsg] = useState("");
  const [newKey, setNewKey] = useState("");
  const cat = list.find((c) => c.id === cid);
  const canWrite = !!cat && !!me && me.admin_rights.includes(cat.right);

  const [setItems, setSetItems] = useState<any[]>([]);
  const [fieldDefs, setFieldDefs] = useState<any[]>([]);
  const loadSetTree = () => Promise.all([api("GET", "/api/admin/catalogs/field_set_items"), api("GET", "/api/admin/catalogs/field_defs")])
    .then(([i, f]) => { setSetItems(i); setFieldDefs(f); }).catch((e) => setErr(errText(e)));
  const MODE_LABEL: Record<string, string> = { required: "обязательное", optional: "необязательное", display: "только отображение" };
  const cidRef = useRef(cid); cidRef.current = cid;
  const load = (query = q) => api("GET", `/api/admin/catalogs/${cid}${query.trim() && cid !== "accounts" && cid !== "field_sets" ? `?q=${encodeURIComponent(query.trim())}` : ""}`).then((r) => { if (cidRef.current !== cid) return; setRows(r); if (cid === "field_sets") loadSetTree(); }).catch((e) => setErr(errText(e)));
  useEffect(() => { api("GET", "/api/admin/catalogs").then(setList).catch((e) => setErr(errText(e))); }, []);
  useEffect(() => { setEdit(null); setErr(""); setMsg(""); setQ(""); setRows([]); setNewKey(""); load(""); }, [cid]);
  useEffect(() => { const t = setTimeout(() => load(q), 250); return () => clearTimeout(t); }, [q]);

  const loadRefs = async (c: Cat) => {
    const out: typeof refs = {};
    for (const f of c.fields) {
      const src = REFS[`${c.id}.${f.name}`]; if (!src) continue;
      if (src === "api") out[f.name] = (await api("GET", "/api/admin/api-methods")).map((m: any) => ({ value: m.id, label: `${m.id} · ${m.name}` }));
      else {
        const sc = list.find((x) => x.id === src)!; const data = await api("GET", `/api/admin/catalogs/${src}`);
        out[f.name] = data.filter((r: any) => src !== "accounts" || (f.name === "parent" ? r.hierarchy !== "detail" : r.is_client)).map((r: any) => ({ value: String(r[sc.key]), label: `${r[sc.key]} · ${r[(sc.fields.find((x) => ["name", "full_name", "description"].includes(x.name)) ?? sc.fields[1]).name]}` }));
      }
    }
    setRefs(out);
  };
  const [open, setOpen] = useState<Record<string, boolean>>({});
  const tree = useMemo(() => {
    if (cid !== "accounts") return [] as any[];
    const needle = q.trim().toLowerCase();
    const byNum: Record<string, any> = Object.fromEntries(rows.map((r) => [r.number, r]));
    const kids: Record<string, any[]> = {};
    for (const r of rows) (kids[r.parent && byNum[r.parent] ? r.parent : r.hierarchy === "root" ? "" : "~"] ||= []).push(r);
    const hit = (r: any) => !needle || `${r.number} ${r.name} ${r.account_type}`.toLowerCase().includes(needle);
    const keep = (r: any): boolean => hit(r) || (kids[r.number] || []).some(keep);
    const out: any[] = [];
    const walk = (r: any, depth: number) => {
      if (!keep(r)) return;
      const ch = kids[r.number] || [];
      out.push({ r, depth, n: ch.length });
      if (needle ? true : open[r.number]) ch.forEach((c) => walk(c, depth + 1));
    };
    (kids[""] || []).forEach((r) => walk(r, 0));
    const orphans = (kids["~"] || []).filter(keep);
    if (orphans.length) { out.push({ r: { number: "~", name: "Без группы", hierarchy: "group" }, depth: 0, n: orphans.length }); if (needle || open["~"]) orphans.forEach((c) => out.push({ r: c, depth: 1, n: 0 })); }
    return out;
  }, [rows, q, open, cid]);
  const setTree = useMemo(() => {
    if (cid !== "field_sets") return [] as any[];
    const needle = q.trim().toLowerCase();
    const byId: Record<number, any> = Object.fromEntries(fieldDefs.map((f) => [f.id, f]));
    const out: any[] = [];
    for (const st of rows.filter((r: any) => r.name !== undefined && r.number === undefined)) {
      const its = setItems.filter((i) => i.set_id === st.id).sort((a, b) => a.sort - b.sort || a.id - b.id);
      const setHit = !needle || st.name.toLowerCase().includes(needle);
      const shown = its.filter((i) => setHit || `${byId[i.field_id]?.name} ${byId[i.field_id]?.label}`.toLowerCase().includes(needle));
      if (!setHit && shown.length === 0) continue;
      out.push({ kind: "set", st, n: its.length });
      if (needle || open["s" + st.id]) shown.forEach((i) => out.push({ kind: "item", it: i, f: byId[i.field_id], st }));
    }
    return out;
  }, [rows, setItems, fieldDefs, q, open, cid]);
  const allNums = () => rows.filter((r) => r.hierarchy !== "detail").map((r) => r.number).concat("~");
  const show = (v: any) => Array.isArray(v) ? v.join(", ") : v === true ? "да" : v === false ? "нет" : v ?? "";
  const startEdit = async (r: any | null) => {
    if (!cat) return;
    setErr(""); setMsg(""); await loadRefs(cat);
    const row = Object.fromEntries(cat.fields.map((f) => [f.name, r ? (f.type === "list" ? (r[f.name] || []).join(", ") : r[f.name] ?? (f.type === "bool" ? false : "")) :
      (f.type === "bool" ? !!f.default : f.default ?? "")]));
    setDraftSteps([]); setEdit({ row, isNew: !r });
  };
  const save = async () => {
    if (!cat || !edit) return; setErr(""); setMsg("");
    try {
      if (edit.isNew) {
        await api("POST", `/api/admin/catalogs/${cid}`, edit.row);
        if (cid === "tran_codes") {       // шаги цепочки, заданные в форме создания, сохраняются сразу после кода
          for (const st of draftSteps.filter((x) => x.child_code)) {
            try { await api("POST", "/api/admin/catalogs/tran_links", { ...st, parent_code: edit.row.code }); }
            catch (e) { setErr(`Код создан, но шаг ${st.child_code} не сохранён: ${errText(e)}. Добавьте его, открыв код заново.`); load(); return; }
          }
        }
      }
      else await api("PUT", `/api/admin/catalogs/${cid}/${encodeURIComponent(edit.row[cat.key])}`, edit.row);
      setMsg(edit.isNew ? "Запись добавлена" : "Изменения сохранены"); setEdit(null); load();
    } catch (e) { setErr(errText(e)); }
  };
  const remove = async (r: any) => {
    if (!cat || !window.confirm(`Удалить запись «${r[cat.key]}» из справочника «${cat.title}»?`)) return false;
    setErr(""); setMsg("");
    try { await api("DELETE", `/api/admin/catalogs/${cid}/${encodeURIComponent(r[cat.key])}`); setMsg("Запись удалена"); load(); return true; }
    catch (e) { setErr(errText(e)); return false; }
  };
  useEffect(() => { if (!edit) return; const h = (e: KeyboardEvent) => { if (e.key === "Escape") { setEdit(null); setErr(""); if (cid === "field_sets") loadSetTree(); } }; window.addEventListener("keydown", h); return () => window.removeEventListener("keydown", h); }, [!!edit, cid]);
  if (!cat) return err ? <div className="err" data-testid="error">{err}</div> : null;

  const GROUPS: [string, string[]][] = [["Операции", ["tran_codes", "payment_methods", "rates", "currencies"]], ["Счета", ["accounts", "clients", "client_accounts"]],
    ["Поля", ["field_defs", "field_sets"]], ["Люди", ["users"]], ["Интеграции", ["api_clients"]]];
  const grouped = new Set(GROUPS.flatMap((g) => g[1]));
  const menuGroups = [...GROUPS.map(([t, ids]) => [t, ids.map((i) => list.find((c) => c.id === i)).filter((c) => c && !c.hidden)] as [string, Cat[]]),
    ["Прочее", list.filter((c) => !c.hidden && !grouped.has(c.id))] as [string, Cat[]]].filter(([, cs]) => cs.length);
  const selKey = edit && !edit.isNew && cat ? String(edit.row[cat.key]) : "";
  const group = menuGroups.find(([, cs]) => cs.some((c) => c.id === cid))?.[0] ?? "";
  return (<>
    {menuSlot && createPortal(<nav className="cat-menu" aria-label="Справочники">{menuGroups.map(([t, cs]) => <div key={t}>
      <button className="item group" onClick={() => setClosed({ ...closed, [t]: !closed[t] })}>{t}<Icon name={closed[t] ? "right" : "down"} size={16} /></button>
      {!closed[t] && cs.map((c) => <button key={c.id} className={`item sub-item${cid === c.id ? " active" : ""}`} onClick={() => setCid(c.id)} data-testid={`cat-${c.id}`}>{c.title}</button>)}</div>)}</nav>, menuSlot)}
    <PageHead crumbs={["Справочники", group, cat.title]} title={cat.title}
      right={<><Search value={q} onChange={setQ} placeholder="Поиск по справочнику…" testid="cat-search" /><span className="muted">Записей: {rows.length}</span></>}>
      {canWrite && !edit && <button className="btn primary" onClick={() => startEdit(null)} data-testid="cat-add"><Icon name="plus" size={18} />Добавить</button>}
    </PageHead>
    <div className="cat-main">
    {!edit && err && <div className="err sticky-msg" data-testid="error">{err}</div>}{msg && <div className="good sticky-msg" data-testid="msg">{msg}</div>}
    {!canWrite && <div className="info">Справочник только для просмотра: нужно право администрирования «{cat.right}».</div>}
    {cid === "field_sets" ? <div data-testid="sets-tree">
      <div className="actions" style={{ marginTop: 0 }}>
        <button className="btn secondary" onClick={() => setOpen(Object.fromEntries(rows.map((r) => ["s" + r.id, true])))} data-testid="sets-expand">Развернуть всё</button>
        <button className="btn secondary" onClick={() => setOpen({})}>Свернуть всё</button>
        <span className="muted">Наборов: {rows.length}, полей в наборах: {setItems.length}</span></div>
      <div className="scroll-table"><table><thead><tr><th>Набор / поле</th><th>Подпись</th><th>Режим в наборе</th><th>Описание</th></tr></thead>
        <tbody>{setTree.map((n) => n.kind === "set" ? (
          <tr key={"s" + n.st.id} className={"coa-grp" + (canWrite ? " click" : "") + (selKey === String(n.st.id) ? " sel" : "")} data-testid="set-row" onClick={() => canWrite && startEdit(n.st)}>
            <td style={{ whiteSpace: "nowrap" }}><button className="twisty" onClick={(e) => { e.stopPropagation(); setOpen({ ...open, ["s" + n.st.id]: !open["s" + n.st.id] }); }} data-testid={`set-toggle-${n.st.id}`}>{open["s" + n.st.id] || q.trim() ? "▾" : "▸"}</button>
              <b>{n.st.name}</b> <span className="muted">({n.n})</span></td><td></td><td></td><td className="muted">набор №{n.st.id}</td>
</tr>
        ) : (
          <tr key={"i" + n.it.id} data-testid="set-field-row">
            <td style={{ paddingLeft: 38 }}>{n.f?.name}</td><td>{n.f?.label}</td>
            <td>{canWrite ? <select style={{ height: 30 }} value={n.it.mode} data-testid="tree-mode" onChange={async (e) => { try { await api("PUT", `/api/admin/catalogs/field_set_items/${n.it.id}`, { mode: e.target.value }); loadSetTree(); } catch (er) { setErr(errText(er)); } }}>
              {Object.entries(MODE_LABEL).map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select> : MODE_LABEL[n.it.mode]}</td>
            <td className="cell muted" title={n.f?.description}>{n.f?.description}</td>
            {canWrite && <td className="rowx"><button className="iconbtn" title="Убрать поле из набора" data-testid="tree-del" onClick={async () => { try { await api("DELETE", `/api/admin/catalogs/field_set_items/${n.it.id}`); loadSetTree(); } catch (er) { setErr(errText(er)); } }}>✕</button></td>}</tr>))}
          {rows.length === 0 && <tr><td colSpan={4} className="muted">Наборов пока нет</td></tr>}</tbody></table></div></div> : null}
    {cid === "field_sets" ? null : cid === "accounts" ? <div data-testid="coa-tree">
      <div className="actions" style={{ marginTop: 0 }}>
        <button className="btn secondary" onClick={() => setOpen(Object.fromEntries(allNums().map((n) => [n, true])))} data-testid="coa-expand">Развернуть всё</button>
        <button className="btn secondary" onClick={() => setOpen({})}>Свернуть всё</button>
        <span className="muted">Показано строк: {tree.length}</span></div>
      <div className="scroll-table"><table><thead><tr><th>Счёт</th><th>Название</th><th>Тип</th><th>Валюта</th><th>Признаки</th></tr></thead>
        <tbody>{tree.map(({ r, depth, n }) => {
          const grp = r.hierarchy !== "detail"; const isOpen = !!open[r.number] || !!q.trim();
          return <tr key={r.number} data-testid="coa-row" className={(grp ? "coa-grp" : "") + (canWrite && r.number !== "~" ? " click" : "") + (selKey === r.number ? " sel" : "")} onClick={() => canWrite && r.number !== "~" && startEdit(r)}>
            <td style={{ paddingLeft: 8 + depth * 22, whiteSpace: "nowrap" }}>
              {grp ? <button className="twisty" onClick={(e) => { e.stopPropagation(); setOpen({ ...open, [r.number]: !open[r.number] }); }} data-testid={`coa-toggle-${r.number}`}>{isOpen ? "▾" : "▸"}</button> : <span className="twisty"> </span>}
              <span style={{ fontWeight: grp ? 700 : 400 }}>{r.number === "~" ? "" : r.number}</span> {grp && n > 0 && <span className="muted">({n})</span>}</td>
            <td>{r.name}</td><td>{r.account_type}</td><td>{r.hierarchy === "detail" ? r.currency : ""}</td>
            <td className="muted" style={{ fontSize: 12 }}>{[r.is_client && "клиентский", r.cash_relevant && "кассовый", r.head_office_only && "только HO", r.subledger_type].filter(Boolean).join(", ")}</td>
</tr>;
        })}</tbody></table></div></div> :
    <div className={"scroll-table" + (cat.auto_key ? " two-sticky" : "")}>
      <table data-testid="cat-table"><thead><tr>{cat.fields.map((f) => <th key={f.name}>{f.label}</th>)}</tr></thead>
        <tbody>{rows.map((r) => <tr key={r[cat.key]} data-testid="cat-row" className={(canWrite ? "click" : "") + (selKey === String(r[cat.key]) ? " sel" : "")} onClick={() => canWrite && startEdit(r)}>{cat.fields.map((f) => {
          const na = cid === "users" && USER_FIELD_ROLES[f.name] && !USER_FIELD_ROLES[f.name].includes(String(r.role || ""));
          return <td key={f.name} className={na ? "cell muted" : "cell"} title={na ? "Поле не действует у этой роли" : String(f.option_labels?.[r[f.name]] ?? show(r[f.name]))}>{na ? "—" : f.option_labels?.[r[f.name]] ?? show(r[f.name])}</td>;
        })}</tr>)}
          {rows.length === 0 && <tr><td colSpan={cat.fields.length} className="muted">{q ? "Ничего не найдено" : "Справочник пуст"}</td></tr>}</tbody></table>
    </div>}
    {edit && <div className="drawer-back" onMouseDown={(e) => { if (e.target === e.currentTarget) { setEdit(null); setErr(""); if (cid === "field_sets") loadSetTree(); } }}><div className="card drawer-panel" data-testid="cat-form">
      <h3 className="modal-head" style={{ margin: "0 0 6px", fontSize: 15 }}>{edit.isNew ? "Новая запись" : `Правка: ${edit.row[cat.key]}`} · {cat.title}</h3>
      <div className="row" style={{ alignItems: "start" }}>
        {cat.fields.filter((f) => !(f.name === cat.key && cat.auto_key) && !(cid === "field_defs" && f.name === "options" && edit.row.ftype !== "list") && !(cid === "api_clients" && f.name === "key_hint") && !(cid === "users" && USER_FIELD_ROLES[f.name] && !USER_FIELD_ROLES[f.name].includes(edit.row.role || "maker"))).map((f) => {
          const ro = !edit.isNew && f.name === cat.key;
          const opts = f.options ? f.options.map((o) => ({ value: o, label: f.option_labels?.[o] ?? o })) : refs[f.name];
          return <div key={f.name}><label className={f.required ? "req" : ""}>{f.label.replace(" (через запятую)", "")}</label>
            {f.type === "list" ? <TagInput value={String(edit.row[f.name] ?? "")} disabled={ro} testid={`cat-f-${f.name}`}
                options={refs[f.name] ?? (LIST_OPTS[`${cat.id}.${f.name}`] ? LIST_OPTS[`${cat.id}.${f.name}`].map((v) => ({ value: v, label: v })) : undefined)}
                onChange={(v) => setEdit({ ...edit, row: { ...edit.row, [f.name]: v } })} />
            : f.type === "bool" ? <span className="chk"><input type="checkbox" checked={!!edit.row[f.name]} onChange={(e) => setEdit({ ...edit, row: { ...edit.row, [f.name]: e.target.checked } })} data-testid={`cat-f-${f.name}`} /></span>
              : opts ? <select value={edit.row[f.name] ?? ""} onChange={(e) => setEdit({ ...edit, row: { ...edit.row, [f.name]: e.target.value } })} data-testid={`cat-f-${f.name}`} disabled={ro}>
                  <option value="">{f.required ? "— выберите —" : "— нет —"}</option>{opts.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}</select>
              : <input type={f.type === "date" ? "date" : "text"} value={edit.row[f.name] ?? ""} disabled={ro}
                  onChange={(e) => setEdit({ ...edit, row: { ...edit.row, [f.name]: e.target.value } })} data-testid={`cat-f-${f.name}`} />}
            {f.hint && <div className="muted" style={{ fontSize: 12, marginTop: 3 }}>{f.hint}</div>}
            </div>;
        })}</div>
      {err && <div className="err" data-testid="error">{err}</div>}
      {cid === "api_clients" && !edit.isNew && canWrite && <div className="info" style={{ marginTop: 12 }} data-testid="api-key-box">
        <b>Ключ доступа.</b> Сейчас: {edit.row.key_hint || "не выпущен"}. Ключ показывается один раз; новый ключ отключает прежний.
        <div style={{ marginTop: 8 }}><button className="btn secondary" data-testid="api-key-issue" onClick={async () => {
          if (edit.row.key_hint && !window.confirm("Выпустить новый ключ? Прежний ключ перестанет работать.")) return;
          try { const r = await api("POST", `/api/admin/api-clients/${encodeURIComponent(edit.row.id)}/key`); setNewKey(r.key); setEdit({ ...edit, row: { ...edit.row, key_hint: r.hint } }); load(); } catch (e) { setErr(errText(e)); }
        }}>{edit.row.key_hint ? "Выпустить новый ключ" : "Выпустить ключ"}</button></div>
        {newKey && <div style={{ marginTop: 8 }}><div className="muted">Скопируйте сейчас, потом он не будет показан:</div>
          <pre data-testid="api-key-value" style={{ userSelect: "all", wordBreak: "break-all", whiteSpace: "pre-wrap" }}>{newKey}</pre>
          <button className="btn secondary" onClick={() => navigator.clipboard?.writeText(newKey)}>Скопировать</button></div>}
        <div className="muted" style={{ marginTop: 8, fontSize: 12 }}>Вызов: <code>POST /api/v1/postings</code> с заголовками <code>Authorization: Bearer {"<ключ>"}</code> и <code>Idempotency-Key</code>. Список tran-кодов и доп. полей: <code>GET /api/v1/tran-codes</code>. Описание всех полей: <code>/docs</code>.</div></div>}
      {cid === "field_sets" && !edit.isNew && <SetItemsEditor setId={Number(edit.row.id)} canWrite={canWrite} />}
      {cid === "tran_codes" && <LinksEditor key={edit.isNew ? "new" : String(edit.row.code)} isNew={edit.isNew} onDraft={setDraftSteps} composite={!!edit.row.composite} code={String(edit.row.code || "")} canWrite={canWrite} tranCodes={rows.map((r: any) => ({ code: r.code, description: r.description }))} />}
      <div className="actions modal-foot"><button className="btn" onClick={save} data-testid="cat-save">Сохранить</button><button className="btn secondary" onClick={() => { setEdit(null); setErr(""); if (cid === "field_sets") loadSetTree(); }} data-testid="cat-cancel">Отмена</button>
        {!edit.isNew && canWrite && <button className="btn danger" style={{ marginLeft: "auto" }} onClick={async () => { const ok = await remove(edit.row); if (ok) { setEdit(null); if (cid === "field_sets") loadSetTree(); } }} data-testid="cat-delete">Удалить запись</button>}</div>
    </div></div>}
    </div>
  </>);
}

// ---------------------------------------------------------------- реестр API-методов
const NEW_METHOD = { id: "", name: "", description: "", mode: "stub", url: "", http_method: "POST", active: true, retries: 2,
  request_template: '{"reference": "{{idempotency_key}}", "amount": {{amount_php}}, "purpose": "{{purpose}}"}',
  stub_response: '{"result": {"txnId": "CBS-{{idempotency_key}}"}, "error": {"code": "0", "message": ""}}',
  response_rules: [{ path: "$.result.txnId", var: "cbs_txn_id" }, { path: "$.error.code", var: "error_code" }, { path: "$.error.message", var: "error_text" }],
  error_table: [{ code: "0", action: "success" }, { code: "E_TIMEOUT", action: "retry" }] };

function ApiMethods() {
  const [list, setList] = useState<any[]>([]);
  const [sel, setSel] = useState<any>(null);       // редактируемая копия
  const [isNew, setIsNew] = useState(false);
  const [rulesTxt, setRulesTxt] = useState(""); const [errTxt, setErrTxt] = useState("");
  const [sample, setSample] = useState("");
  const [res, setRes] = useState<any>(null);
  const [err, setErr] = useState(""); const [msg, setMsg] = useState("");
  const orig = useMemo(() => list.find((m) => m.id === sel?.id), [list, sel?.id]);

  const open = (m: any, fresh = false) => { setSel({ ...m }); setIsNew(fresh); setRulesTxt(JSON.stringify(m.response_rules ?? [], null, 1)); setErrTxt(JSON.stringify(m.error_table ?? [], null, 1)); setRes(null); setErr(""); setMsg(""); };
  const load = (pick?: string) => api("GET", "/api/admin/api-methods").then((l: any[]) => { setList(l); const m = l.find((x) => x.id === (pick ?? sel?.id)) ?? l[0]; if (m && !isNew) open(m); });
  useEffect(() => { load(); }, []);
  if (!sel) return <div className="muted">Нет методов. <button className="btn" onClick={() => open(NEW_METHOD, true)}>+ Новый метод</button></div>;
  const set = (k: string, v: any) => setSel({ ...sel, [k]: v });

  const payload = () => {
    let rr, et;
    try { rr = JSON.parse(rulesTxt); } catch { throw new Error("«Разбор ответа» — некорректный JSON"); }
    try { et = JSON.parse(errTxt); } catch { throw new Error("«Таблица ошибок» — некорректный JSON"); }
    return { id: sel.id, name: sel.name, description: sel.description, mode: sel.mode, url: sel.url, http_method: sel.http_method, active: !!sel.active,
      retries: Number(sel.retries), request_template: sel.request_template, stub_response: sel.stub_response, response_rules: rr, error_table: et };
  };
  const dirty = isNew || !orig || JSON.stringify({ ...payload0(), }) !== JSON.stringify(strip(orig));
  function payload0() { try { return payload(); } catch { return { bad: Math.random() }; } }
  function strip(m: any) { return { id: m.id, name: m.name, description: m.description, mode: m.mode, url: m.url, http_method: m.http_method, active: !!m.active, retries: Number(m.retries),
    request_template: m.request_template, stub_response: m.stub_response, response_rules: m.response_rules, error_table: m.error_table }; }

  const save = async (): Promise<boolean> => {
    setErr(""); setMsg("");
    try {
      const body = payload();
      const r = isNew ? await api("POST", "/api/admin/api-methods", body) : await api("PUT", `/api/admin/api-methods/${sel.id}`, body);
      setMsg(isNew ? `Метод создан (версия ${r.version})` : `Сохранено, версия ${r.version}`); setIsNew(false);
      await api("GET", "/api/admin/api-methods").then((l: any[]) => { setList(l); open(l.find((x) => x.id === r.id)); setMsg(`Сохранено, версия ${r.version}`); });
      return true;
    } catch (e) { setErr(errText(e)); return false; }
  };
  const test = async () => {
    setRes(null); setErr("");
    if (dirty && !(await save())) return;
    try {
      const body: any = {}; if (sample.trim()) body.posting_id = Number(sample);
      setRes(await api("POST", `/api/admin/api-methods/${sel.id}/test`, body));
    } catch (e) { setErr(errText(e)); }
  };
  const remove = async () => {
    if (!window.confirm(`Удалить метод ${sel.id}?`)) return; setErr("");
    try { await api("DELETE", `/api/admin/api-methods/${sel.id}`); setMsg("Метод удалён"); setSel(null); setIsNew(false); load(""); } catch (e) { setErr(errText(e)); }
  };
  const pretty = (v: any) => (typeof v === "string" ? v : JSON.stringify(v, null, 1));
  return (<div className="two">
    <div><div className="actions" style={{ marginTop: 0 }}><button className="btn" onClick={() => open(NEW_METHOD, true)} data-testid="api-new">+ Новый метод</button></div>
      <table><thead><tr><th>Метод</th><th>Режим</th></tr></thead><tbody>
        {list.map((m) => <tr key={m.id} className="click" onClick={() => open(m)} data-testid="api-row" style={m.id === sel.id && !isNew ? { background: "#eef3ff" } : undefined}><td>{m.id}</td><td>{m.mode}{m.active ? "" : " (выкл)"}</td></tr>)}
      </tbody></table></div>
    <div>
      <div className="row" style={{ gridTemplateColumns: "1fr 1fr" }}>
        <div><label className={isNew ? "req" : ""}>Идентификатор</label><input value={sel.id} disabled={!isNew} onChange={(e) => set("id", e.target.value)} data-testid="api-id" /></div>
        <div><label className="req">Название</label><input value={sel.name} onChange={(e) => set("name", e.target.value)} data-testid="api-name" /></div>
      </div>
      <div className="row" style={{ gridTemplateColumns: "1fr 1fr 1fr" }}>
        <div><label>Режим</label><select value={sel.mode} onChange={(e) => set("mode", e.target.value)} data-testid="api-mode"><option value="stub">stub (заглушка)</option><option value="live">live (реальный вызов)</option></select></div>
        <div><label>Повторы (0–10)</label><input value={sel.retries} onChange={(e) => set("retries", e.target.value)} /></div>
        <div><label>HTTP-метод</label><select value={sel.http_method} onChange={(e) => set("http_method", e.target.value)}><option>POST</option><option>PUT</option><option>GET</option></select></div>
      </div>
      <div className="row" style={{ gridTemplateColumns: "2fr 1fr" }}>
        <div><label>URL (для live)</label><input value={sel.url || ""} onChange={(e) => set("url", e.target.value)} /></div>
        <div><label>&nbsp;</label><label className="chk"><input type="checkbox" checked={!!sel.active} onChange={(e) => set("active", e.target.checked)} /> Активен</label></div>
      </div>
      <label>Описание</label><input value={sel.description || ""} onChange={(e) => set("description", e.target.value)} />
      <label className="req">Шаблон запроса ({"{{переменная}}"}, функции coalesce, format_date)</label><textarea rows={6} value={sel.request_template || ""} onChange={(e) => set("request_template", e.target.value)} data-testid="api-template" />
      <label>Ответ заглушки (режим stub)</label><textarea rows={4} value={sel.stub_response || ""} onChange={(e) => set("stub_response", e.target.value)} />
      <label>Разбор ответа (JSON: path — JSONPath, var — переменная)</label><textarea rows={4} value={rulesTxt} onChange={(e) => setRulesTxt(e.target.value)} data-testid="api-rules" />
      <label>Таблица ошибок (JSON: code, action = success | retry | fail)</label><textarea rows={4} value={errTxt} onChange={(e) => setErrTxt(e.target.value)} />
      {err && <div className="err" data-testid="error">{err}</div>}{msg && <div className="good" data-testid="msg">{msg}</div>}
      <div className="actions" style={{ alignItems: "center" }}>
        <button className="btn" onClick={() => save()} data-testid="api-save">Сохранить</button>
        <input style={{ maxWidth: 170 }} placeholder="№ проводки для теста" value={sample} onChange={(e) => setSample(e.target.value)} data-testid="api-sample" />
        <button className="btn secondary" onClick={test} data-testid="api-test">Тест</button>
        {!isNew && <button className="btn danger" onClick={remove} data-testid="api-delete">Удалить</button>}
      </div>
      <p className="muted" style={{ margin: "4px 0" }}>«Тест» берёт данные последней проводки (или указанной) и показывает запрос и разобранный ответ. Несохранённые изменения сохраняются перед тестом. В режиме live вызывается реальный URL.</p>
      {res && <div data-testid="api-result"><label>Запрос</label><pre>{pretty(res.request)}</pre><label>Ответ</label><pre>{pretty(res.response)}</pre>
        <label>Разобранные переменные · {res.ok ? "успех" : "ошибка"} · попыток {res.attempts}</label><pre>{JSON.stringify(res.parsed, null, 1)}</pre></div>}
    </div></div>);
}

// ---------------------------------------------------------------- журнал аудита
function Audit() {
  const [rows, setRows] = useState<any[]>([]); const [err, setErr] = useState(""); const [q, setQ] = useState("");
  const load = () => api("GET", "/api/admin/audit").then(setRows).catch((e) => setErr(errText(e)));
  useEffect(() => { load(); }, []);
  const shown = rows.filter((a) => !q.trim() || [a.user, a.action, a.obj, JSON.stringify(a.before), JSON.stringify(a.after)].join(" ").toLowerCase().includes(q.trim().toLowerCase()));
  return (<>{err && <div className="err" data-testid="error">{err}</div>}
    <div className="actions" style={{ marginTop: 0, alignItems: "center" }}>
      <input style={{ maxWidth: 320 }} placeholder="Поиск по журналу…" value={q} onChange={(e) => setQ(e.target.value)} data-testid="audit-search" />
      <button className="btn secondary" onClick={load}>Обновить</button><span className="muted">Записей: {shown.length}</span></div>
    <div style={{ overflowX: "auto" }}><table data-testid="audit"><thead><tr><th>Время</th><th>Пользователь</th><th>Действие</th><th>Объект</th><th>До</th><th>После</th></tr></thead><tbody>
      {shown.map((a, i) => <tr key={i}><td>{a.ts.slice(0, 19).replace("T", " ")}</td><td>{a.user}</td><td>{a.action}</td><td>{a.obj}</td>
        <td title={a.before ? JSON.stringify(a.before, null, 1) : ""}><code>{a.before ? JSON.stringify(a.before).slice(0, 80) : ""}</code></td>
        <td title={a.after ? JSON.stringify(a.after, null, 1) : ""}><code>{a.after ? JSON.stringify(a.after).slice(0, 80) : ""}</code></td></tr>)}</tbody></table></div></>);
}
