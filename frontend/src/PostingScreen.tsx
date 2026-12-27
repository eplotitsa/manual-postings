import { useEffect, useMemo, useState } from "react";
import { api, ApiError, fmt, Leg, Me, Posting } from "./api";
import type { Route } from "./App";
import { Icon, PageHead } from "./ui";

type Acc = { number: string; name: string; currency: string; is_client: boolean };
type Field = { name: string; label: string; mask: string; required: boolean; default: string; display?: boolean; type?: string; options?: string[] };
type Hit = { client: string; account: string; type: string; gl: string; restriction?: string; restriction_label?: string };

const blocks = (code: string | undefined, side: "DR" | "CR") => code === "arrest" || code === (side === "DR" ? "debit_block" : "credit_block");
// строка проводки по счёту с запретом: по выбранному клиенту или по отметке сервера (при правке)
const legBlock = (l: Leg, client: Hit | null) => client && l.client_account === client.account ? (blocks(client.restriction, l.side) ? client.restriction_label : "") : l.restriction_label;
const Blocked = ({ label, side }: { label?: string; side: "DR" | "CR" }) =>
  label ? <div className="restrict" data-testid="leg-restriction">⛔ {label}: {side === "DR" ? "дебет" : "кредит"} этого счёта запрещён</div> : null;
type Pm = { id: number; name: string; description: string };

type StepState = { tran_code: string; name: string; legs: Leg[]; pmId: number | null; purpose: string };

// Шаг цепочки (проводка 2, 3...): свои дебет/кредит и платёжный метод, дата и доп. поля общие с головной проводкой
function StepBlock({ n, st, onChange, client, sides }: { n: number; st: StepState; onChange: (patch: Partial<StepState>) => void; client: Hit | null; sides: ("DR" | "CR")[] }) {
  const [accs, setAccs] = useState<Record<string, Acc[]>>({ DR: [], CR: [] });
  const [pms, setPms] = useState<Pm[]>([]);
  useEffect(() => {
    Promise.all([api("POST", "/api/accounts/filter", { tran_code: st.tran_code, side: "DR" }), api("POST", "/api/accounts/filter", { tran_code: st.tran_code, side: "CR" })])
      .then(([dr, cr]) => setAccs({ DR: dr, CR: cr }));
  }, [st.tran_code]);
  // клиент выбран: клиентский счёт ставится в шаг в сторону, которую определяет tran-код (если она однозначна);
  // затем всегда показываем и дебет, и кредит. Всё в одном эффекте: раздельные эффекты затирали друг друга (клиентское плечо терялось)
  useEffect(() => {
    let next = st.legs;
    if (client && sides.length === 1 && !next.some((l) => l.client_account === client.account))
      next = [{ side: sides[0], client_account: client.account, gl: client.gl, amount: "" }, ...next.filter((l) => !l.client_account && (l.gl || l.amount))];
    for (const side of ["DR", "CR"] as const) if (!next.some((l) => l.side === side)) next = [...next, { side, gl: "", amount: "" }];
    next = [...next.filter((l) => l.side === "DR"), ...next.filter((l) => l.side === "CR")];
    if (next.length !== st.legs.length || next.some((l, i) => l !== st.legs[i])) onChange({ legs: next });
  }, [st.legs, client, sides.join(",")]);
  const clientInvolved = st.legs.some((l) => l.client_account || (l.gl && [...accs.DR, ...accs.CR].find((a) => a.number === l.gl)?.is_client));
  useEffect(() => {
    const ready = st.legs.filter((l) => l.client_account || l.gl);
    if (!clientInvolved || ready.length < 2) { setPms([]); return; }
    api<Pm[]>("POST", "/api/payment-methods/match", { legs: ready }).then((r) => {
      setPms(r);
      if (r.length === 1) onChange({ pmId: r[0].id }); else if (!r.find((x) => x.id === st.pmId)) onChange({ pmId: null });
    });
  }, [JSON.stringify(st.legs), clientInvolved]);
  const setLeg = (i: number, patch: Partial<Leg>) => onChange({ legs: st.legs.map((l, k) => (k === i ? { ...l, ...patch } : l)) });
  const sums = { DR: 0, CR: 0 };
  st.legs.forEach((l) => { sums[l.side] += Number(l.amount) || 0; });
  return (
    <div className="sub" data-testid="step-form" style={{ marginTop: 14 }}>
      <h3 style={{ margin: "0 0 6px", fontSize: 14 }}>Проводка {n} · {st.tran_code}{st.name ? ` · ${st.name}` : ""}</h3>
      {st.legs.map((l, i) => (
        <div key={i}><div className={`leg${legBlock(l, client) ? " blocked" : ""}`} data-testid="step-leg">
          <div><label>Сторона</label>
            <select value={l.side} disabled={!!l.client_account} onChange={(e) => setLeg(i, { side: e.target.value as "DR" | "CR" })}>
              <option value="DR">Дебет</option><option value="CR">Кредит</option></select></div>
          <div><label className="req">{l.client_account ? `Клиентский счёт ${l.client_account} (GL подставлен)` : "Счёт GL"}</label>
            {l.client_account ? <input value={`GL ${l.gl}`} disabled /> :
              <select value={l.gl || ""} onChange={(e) => setLeg(i, { gl: e.target.value })} data-testid="step-gl">
                <option value="">— счёт —</option>
                {accs[l.side].map((a) => <option key={a.number} value={a.number}>{a.number} · {a.name} ({a.currency})</option>)}
              </select>}</div>
          <div><label className="req">Сумма</label>
            <input value={l.amount} inputMode="decimal" onChange={(e) => setLeg(i, { amount: e.target.value })} data-testid="step-amount" /></div>
          {st.legs.filter((x) => x.side === l.side).length > 1 && !l.client_account ? <button className="btn secondary xbtn" onClick={() => onChange({ legs: st.legs.filter((_, k) => k !== i) })} title="Удалить плечо">×</button> : null}
        </div><Blocked label={legBlock(l, client)} side={l.side} /></div>))}
      <div className="actions" style={{ marginTop: 6 }}>
        <button className="btn secondary" onClick={() => onChange({ legs: [...st.legs, { side: "DR", gl: "", amount: "" }] })}>+ Дебет</button>
        <button className="btn secondary" onClick={() => onChange({ legs: [...st.legs, { side: "CR", gl: "", amount: "" }] })}>+ Кредит</button>
        <span className="muted" style={{ alignSelf: "center" }}>Дебет {fmt(sums.DR)} · Кредит {fmt(sums.CR)}</span>
      </div>
      {pms.length > 1 && <><label className="req">Платёжный метод (подходит несколько, выберите)</label>
        <select value={st.pmId ?? ""} onChange={(e) => onChange({ pmId: Number(e.target.value) || null })} data-testid="step-pm-select">
          <option value="">— выберите —</option>{pms.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}</select></>}
      {pms.length === 1 && <div className="info">Платёжный метод подставлен автоматически: {pms[0].name}</div>}
    </div>);
}

export default function PostingScreen({ editId, go, me }: { editId?: number; go: (r: Route) => void; me: Me | null }) {
  const [trans, setTrans] = useState<{ code: string; description: string; sides: ("DR" | "CR")[]; links?: { child_code: string; name: string }[]; composite?: boolean }[]>([]);
  const [client, setClient] = useState<Hit | null>(null);
  const [tran, setTran] = useState("");
  const [legs, setLegs] = useState<Leg[]>([]);
  const [steps, setSteps] = useState<StepState[]>([]);
  const [accs, setAccs] = useState<Record<string, Acc[]>>({ DR: [], CR: [] });
  const [fields, setFields] = useState<Field[]>([]);
  const [extra, setExtra] = useState<Record<string, string>>({});
  const [purpose, setPurpose] = useState("");
  const [valueDate, setValueDate] = useState(new Date().toISOString().slice(0, 10));
  const [force, setForce] = useState(false);
  const [q, setQ] = useState("");
  const [hits, setHits] = useState<Hit[]>([]);
  const [pms, setPms] = useState<Pm[]>([]);
  const [pmId, setPmId] = useState<number | null>(null);
  const [err, setErr] = useState<string>("");
  const [done, setDone] = useState<Posting | null>(null);
  const [comment, setComment] = useState("");

  useEffect(() => {
    api("GET", `/api/meta${client ? `?gl=${encodeURIComponent(client.gl)}` : editId ? "" : "?no_client=1"}`).then((m) => {
      setTrans(m.tran_codes);
      setTran((cur) => (cur && !m.tran_codes.some((t: any) => t.code === cur) ? "" : cur));
    });
  }, [client]);
  // выбран клиент и код операции: клиентский счёт ставится в подходящую сторону, остальные плечи сохраняются
  useEffect(() => {
    if (editId || !client || !tran) return;
    const t = trans.find((x) => x.code === tran);
    if (!t) return;
    setLegs((cur) => cur.some((l) => l.client_account === client.account) ? cur
      : [{ side: t.sides[0] || "DR", client_account: client.account, gl: client.gl, amount: "" }, ...cur.filter((l) => !l.client_account && (l.gl || l.amount))]);  // пустые заготовки заменяются клиентским плечом
  }, [client, tran, trans]);
  useEffect(() => {
    if (!editId) return;
    api<Posting>("GET", `/api/postings/${editId}`).then((p) => {
      setTran(p.tran_code); setLegs(p.legs); setPurpose(p.purpose); setValueDate(p.value_date); setExtra(p.extra || {});
      setPmId(p.payment_method_id); setForce(p.force); setComment(p.comment);
      const rest = (p.steps || []).map((x) => ({ tran_code: x.tran_code, name: x.name, legs: x.legs, pmId: x.payment_method_id, purpose: x.purpose }));
      // чистая цепочка: первая проводка тоже шаг, отдельного блока «своей» проводки у кода нет
      setSteps((p as any).composite ? [{ tran_code: (p as any).head_tran_code, name: "", legs: p.legs, pmId: p.payment_method_id, purpose: p.purpose }, ...rest] : rest);
    });
  }, [editId]);

  useEffect(() => {
    if (!tran) { setAccs({ DR: [], CR: [] }); setFields([]); return; }
    Promise.all([api("POST", "/api/accounts/filter", { tran_code: tran, side: "DR" }),
                 api("POST", "/api/accounts/filter", { tran_code: tran, side: "CR" })])
      .then(([dr, cr]) => setAccs({ DR: dr, CR: cr }));
    api<Field[]>("GET", `/api/tran-codes/${tran}/fields`).then((f) => {
      setFields(f);
      setExtra((cur) => { const n = { ...cur }; f.forEach((x) => { if (n[x.name] === undefined && x.default && !x.display) n[x.name] = x.default; }); return n; });
    });
  }, [tran]);

  // у кода есть цепочка: под основной проводкой сразу показываются остальные проводки операции
  useEffect(() => {
    if (editId) return;
    const t = trans.find((x) => x.code === tran);
    setSteps((cur) => {
      const want = (t?.links || []).map((l) => l.child_code).join(",");
      return cur.map((x) => x.tran_code).join(",") === want ? cur : (t?.links || []).map((l) => ({ tran_code: l.child_code, name: l.name, legs: [], pmId: null, purpose: "" }));
    });
  }, [tran, trans, editId]);
  // всегда показываем и дебет, и кредит, даже если одна сторона пока пустая
  useEffect(() => {
    if (!tran || editId) return;
    setLegs((cur) => {
      let next = cur;
      for (const side of ["DR", "CR"] as const) if (!next.some((l) => l.side === side)) next = [...next, { side, gl: "", amount: "" }];
      next = [...next.filter((l) => l.side === "DR"), ...next.filter((l) => l.side === "CR")];
      const same = next.length === cur.length && next.every((l, i) => l === cur[i]);
      return same ? cur : next;
    });
  }, [legs, tran, editId]);

  // подбор платёжного метода: показывается, только когда участвуют клиентские GL
  const clientInvolved = legs.some((l) => l.client_account || (l.gl && [...accs.DR, ...accs.CR].find((a) => a.number === l.gl)?.is_client));
  useEffect(() => {
    const ready = legs.filter((l) => l.client_account || l.gl);
    if (!clientInvolved || ready.length < 2) { setPms([]); return; }
    api<Pm[]>("POST", "/api/payment-methods/match", { legs: ready }).then((r) => {
      setPms(r);
      if (r.length === 1) setPmId(r[0].id);
      else if (!r.find((x) => x.id === pmId)) setPmId(null);
    });
  }, [JSON.stringify(legs), clientInvolved]);

  const search = async (v: string) => {
    setQ(v);
    if (v.trim().length < 2) { setHits([]); return; }
    setHits(await api("GET", `/api/clients/search?q=${encodeURIComponent(v)}`));
  };
  const pickClient = (h: Hit) => { setClient(h); setHits([]); setQ(`${h.client} · счёт ${h.account}`); setLegs((cur) => cur.filter((l) => !l.client_account)); };
  const clearClientKeep = () => { setClient(null); setLegs((cur) => cur.filter((l) => !l.client_account)); };
  const clearClient = () => { setClient(null); setQ(""); setLegs((cur) => cur.filter((l) => !l.client_account)); };
  const setLeg = (i: number, patch: Partial<Leg>) => setLegs(legs.map((l, k) => (k === i ? { ...l, ...patch } : l)));

  const sums = useMemo(() => {
    const s = { DR: 0, CR: 0 };
    legs.forEach((l) => { const a = Number(l.amount) || 0; s[l.side] += a; });
    return s;
  }, [legs]);

  const filled = legs.filter((l) => Number(l.amount));
  const ccys = filled.map((l) => [...accs.DR, ...accs.CR].find((a) => a.number === l.gl)?.currency);
  const oneCcy = filled.length > 1 && !!ccys[0] && ccys.every((c) => c === ccys[0]);
  const balanced = Math.abs(sums.DR - sums.CR) < 0.005;
  const isComposite = !!trans.find((t) => t.code === tran)?.composite;
  const clean = (ls: Leg[]) => ls.map((l) => ({ side: l.side, gl: l.gl, client_account: l.client_account, amount: l.amount }));
  const head = isComposite && steps.length ? { legs: clean(steps[0].legs), pmId: steps[0].pmId } : { legs: clean(legs), pmId };
  const tail = isComposite ? steps.slice(1) : steps;
  const body = () => ({ tran_code: tran, purpose, value_date: valueDate, legs: head.legs,
                        extra, payment_method_id: head.pmId, force,
                        ...(tail.length ? { steps: tail.map((x) => ({ legs: x.legs.map((l) => ({ side: l.side, gl: l.gl, client_account: l.client_account, amount: l.amount })), payment_method_id: x.pmId, purpose: x.purpose || undefined })) } : {}) });

  const save = async (andSubmit: boolean) => {
    setErr(""); setDone(null);
    try {
      let p: Posting = editId ? await api("PUT", `/api/postings/${editId}`, body()) : await api("POST", "/api/postings", body());
      if (andSubmit) {
        try { p = await api("POST", `/api/postings/${p.id}/submit`); }
        catch (e) {
          // «Отправить» на новой проводке атомарно: если отправка не удалась, только что созданный черновик не оставляем
          if (!editId) await api("DELETE", `/api/postings/${p.id}`).catch(() => {});
          throw e;
        }
      }
      setDone(p);
    } catch (e) {
      const ae = e as ApiError;
      if (ae.code === "PAYMENT_METHOD_CHOICE_REQUIRED") setErr("Выберите платёжный метод из списка ниже.");
      else setErr(ae.message);
    }
  };

  const sidesOf = (s: "DR" | "CR") => legs.map((l, i) => ({ l, i })).filter((x) => x.l.side === s);

  const title = editId ? `Правка проводки №${editId}` : "Новая проводка";
  return (
    <>
      <PageHead crumbs={["Проводки", title]} title={title} />
      {comment && <div className="err" data-testid="checker-comment">Комментарий чекера: {comment}</div>}
      <div className="split">
        <div className="main-col">
          <div className="card"><h2>1. Операция</h2>
          <label>Поиск клиента (имя или номер счёта)</label>
          <div className="xwrap">
            <input value={q} onChange={(e) => { if (client) clearClientKeep(); search(e.target.value); }} placeholder="Maria, 7001…" data-testid="client-search" />
            {client && <button className="btn secondary xbtn" onClick={clearClient} title="Сбросить клиента" data-testid="client-clear">×</button>}</div>
          {client && <span data-testid="client-chosen" hidden />}
          {client?.restriction && <div className="err" data-testid="client-restriction">⛔ На счёте {client.account}: <b>{client.restriction_label}</b>. {me?.force_posting ? "Провести запрещённую операцию можно только с Force posting, чекер получит предупреждение." : "Запрещённые операции провести нельзя: нужно право force posting."}</div>}
          {hits.length > 0 && <div className="hits">{hits.map((h) => (
            <div key={h.account} onClick={() => pickClient(h)} data-testid="client-hit">{h.client} · счёт {h.account} ({h.type}) · GL {h.gl}{h.restriction ? <span className="chip bad">⛔ {h.restriction_label}</span> : null}</div>))}</div>}
          <label className="req">Tran code</label>
          <select value={tran} onChange={(e) => { setTran(e.target.value); if (!editId) setLegs([]); }} data-testid="tran-select">
            <option value="">— выберите —</option>
            {trans.map((t) => <option key={t.code} value={t.code}>{t.code} · {t.description}</option>)}
          </select>
          </div>
          {tran && !isComposite && <>
            <div className="card"><h2>2. {steps.length ? `Проводка 1 · ${tran}` : "Плечи проводки"}</h2>
            {legs.map((l, i) => (
              <div key={i}><div className={`leg${legBlock(l, client) ? " blocked" : ""}`} data-testid="leg">
                <div><label>Сторона</label>
                  <select value={l.side} disabled={!!l.client_account} title={l.client_account ? "Сторона клиентского счёта определяется кодом операции" : ""} onChange={(e) => setLeg(i, { side: e.target.value as "DR" | "CR" })}>
                    <option value="DR">Дебет</option><option value="CR">Кредит</option></select></div>
                <div><label className="req">{l.client_account ? `Клиентский счёт ${l.client_account} (GL подставлен)` : "Счёт GL"}</label>
                  {l.client_account ? <input value={`GL ${l.gl}`} disabled /> :
                    <select value={l.gl || ""} onChange={(e) => setLeg(i, { gl: e.target.value })} data-testid="gl-select">
                      <option value="">— счёт —</option>
                      {accs[l.side].map((a) => <option key={a.number} value={a.number}>{a.number} · {a.name} ({a.currency})</option>)}
                    </select>}</div>
                <div><label className="req">Сумма{l.ccy && l.ccy !== "PHP" ? ` (${l.ccy})` : ""}</label>
                  <input value={l.amount} inputMode="decimal" onChange={(e) => setLeg(i, { amount: e.target.value })} data-testid="amount" /></div>
                {legs.filter((x) => x.side === l.side).length > 1 && !l.client_account ? <button className="btn secondary xbtn" onClick={() => setLegs(legs.filter((_, k) => k !== i))} title="Удалить плечо">×</button> : null}
              </div><Blocked label={legBlock(l, client)} side={l.side} /></div>))}
            <div className="actions" style={{ marginTop: 6 }}>
              <button className="btn secondary" onClick={() => setLegs([...legs, { side: "DR", gl: "", amount: "" }])}>+ Дебет</button>
              <button className="btn secondary" onClick={() => setLegs([...legs, { side: "CR", gl: "", amount: "" }])}>+ Кредит</button>
              <span className="muted" style={{ alignSelf: "center" }}>Дебет {fmt(sums.DR)} · Кредит {fmt(sums.CR)}</span>
            </div>
            {pms.length > 1 && <>
              <label className="req">Платёжный метод (подходит несколько, выберите)</label>
              <select value={pmId ?? ""} onChange={(e) => setPmId(Number(e.target.value) || null)} data-testid="pm-select">
                <option value="">— выберите —</option>{pms.map((p) => <option key={p.id} value={p.id}>{p.name}</option>)}
              </select></>}
            {pms.length === 1 && <div className="info" data-testid="pm-auto">Платёжный метод подставлен автоматически: {pms[0].name}</div>}
            {clientInvolved && legs.filter((l) => l.client_account || l.gl).length >= 2 && pms.length === 0 &&
              <div className="err">Для этих счетов платёжный метод не найден — отправка будет отклонена с ошибкой.</div>}
          </div></>}
          {tran && steps.map((st, i) => <StepBlock key={st.tran_code + i} n={i + (isComposite ? 1 : 2)} st={st} client={client} sides={trans.find((t) => t.code === st.tran_code)?.sides || []}
            onChange={(patch) => setSteps((cur) => cur.map((x, k) => (k === i ? { ...x, ...patch } : x)))} />)}
          {tran && <div className="card"><h2>Реквизиты</h2>
            <label className="req">Дата валютирования</label>
            <input type="date" value={valueDate} onChange={(e) => setValueDate(e.target.value)} />
            <label>Назначение платежа (комментарий)</label>
            <textarea className="big" rows={6} value={purpose} onChange={(e) => setPurpose(e.target.value)} data-testid="purpose" />
            {fields.length > 0 && <><h3>Дополнительные поля</h3>
              <div className="row" style={{ alignItems: "end" }}>{fields.map((f) => (
                <div key={f.name}><label className={f.required ? "req" : ""}>{f.label} <span className="muted">{f.display ? "только отображение" : f.mask || (f.type === "date" ? "дата" : f.type === "datetime" ? "дата и время" : "")}</span></label>
                  {f.type === "list"
                    ? <select value={f.display ? (f.default || "") : (extra[f.name] || "")} disabled={!!f.display} onChange={(e) => setExtra({ ...extra, [f.name]: e.target.value })} data-testid={`extra-${f.name}`}>
                        <option value="">— выберите —</option>{(f.options || []).map((o) => <option key={o} value={o}>{o}</option>)}</select>
                    : <input type={f.type === "date" ? "date" : f.type === "datetime" ? "datetime-local" : "text"} value={f.display ? (f.default || "") : (extra[f.name] || "")} disabled={!!f.display} onChange={(e) => setExtra({ ...extra, [f.name]: e.target.value })} data-testid={`extra-${f.name}`} />}</div>))}</div></>}
          </div>}
        </div>
        <div className="side-col">
          <div className="card summary">
            <h2>Итог</h2>
            {tran && !isComposite && !steps.length && <>
              <div className="kv"><span>Дебет</span><b>{fmt(sums.DR)}</b></div>
              <div className="kv"><span>Кредит</span><b>{fmt(sums.CR)}</b></div>
              {oneCcy && <div className={balanced ? "good" : "info"}>{balanced ? <><Icon name="check" size={16} /> Дебет равен кредиту</> : "Дебет и кредит не равны"}</div>}
            </>}
            {me && (me.role === "maker" || me.role === "both") && <div className="kv"><span>Ваш лимит</span><b>{me.limit_php.toLocaleString("ru-RU")} PHP</b></div>}
            {tran && <>
            <label style={{ display: "flex", gap: 6, alignItems: "center", marginTop: 12 }}>
              <input type="checkbox" style={{ width: "auto" }} checked={force} onChange={(e) => setForce(e.target.checked)} />
              Force posting (игнорировать лимиты и запреты по счетам; всегда идёт на контроль)</label>
            </>}
          {err && <div className="err" data-testid="error">{err}</div>}
          {done && <div className="good" data-testid="result">
            {done.steps?.length ? `Операция №${done.id} (${done.steps.length + 1} проводки)` : `Проводка №${done.id}`}: {(done.op_status || done.status) === "review" ? "отправлена на проверку" : (done.op_status || done.status) === "transferred" ? `передана в CBS (${done.cbs_txn_id}), проверка не потребовалась: проводка не попала в выборку контроля (шкала вероятности, порог и фильтр — в настройках контроля)` :
              (done.op_status || done.status) === "error" ? `ошибка CBS: ${done.error_code}` : "сохранена как черновик"}.{" "}
            <a href="#" onClick={(e) => { e.preventDefault(); go({ page: "card", id: done.id }); }}>Открыть карточку</a></div>}
          <div className="actions">
            <button className="btn secondary" disabled={!tran} onClick={() => save(false)} data-testid="save">Сохранить черновик</button>
            <button className="btn" disabled={!tran} onClick={() => save(true)} data-testid="submit">Отправить на проверку</button>
          </div>
          </div>
        </div>
      </div>
    </>
  );
}
