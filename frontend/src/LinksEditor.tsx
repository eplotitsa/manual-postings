import { useEffect, useState } from "react";
import { api, ApiError } from "./api";

type Step = { id: number | null; parent_code: string; child_code: string; name: string; reverse_with: boolean; active: boolean };
const BLANK = (parent: string): Step => ({ id: null, parent_code: parent, child_code: "", name: "", reverse_with: true, active: true });

// Цепочка tran-кодов: шаг 1 — сам код, дальше шаги по порядку. Все проводки операции вводятся вместе, идут к одному чекеру под одним ID.
export default function LinksEditor({ code, tranCodes, canWrite, isNew, onDraft, composite }: { code: string; tranCodes: { code: string; description: string }[]; canWrite: boolean; isNew?: boolean; onDraft?: (s: Step[]) => void; composite?: boolean }) {
  const off = composite ? 1 : 2;      // у чистой цепочки шаг 1 — первая из добавленных проводок
  const [steps, setSteps] = useState<Step[]>([]);
  const [err, setErr] = useState(""); const [msg, setMsg] = useState("");
  const load = () => api("GET", "/api/admin/catalogs/tran_links").then((all: Step[]) => setSteps(all.filter((l) => l.parent_code === code)
    .map((l) => ({ id: l.id, parent_code: l.parent_code, child_code: l.child_code, name: l.name || "", reverse_with: l.reverse_with, active: l.active })))).catch((e) => setErr((e as ApiError).message));
  useEffect(() => { setErr(""); setMsg(""); if (!isNew) load(); }, [code, isNew]);
  // новая запись: шаги копятся в форме и сохраняются вместе с кодом
  useEffect(() => { if (isNew) onDraft?.(steps); }, [steps, isNew]);
  const upd = (i: number, patch: Partial<Step>) => setSteps(steps.map((l, k) => (k === i ? { ...l, ...patch } : l)));
  const save = async (i: number) => {
    setErr(""); setMsg(""); const l = steps[i];
    try {
      if (l.id) await api("PUT", `/api/admin/catalogs/tran_links/${l.id}`, l); else await api("POST", "/api/admin/catalogs/tran_links", l);
      setMsg(`Шаг ${i + off} цепочки сохранён`); load();
    } catch (e) { setErr((e as ApiError).message); }
  };
  const remove = async (i: number) => {
    const l = steps[i];
    if (!l.id) return setSteps(steps.filter((_, k) => k !== i));
    if (!window.confirm(`Удалить шаг ${i + off} цепочки (${l.child_code})?`)) return;
    try { await api("DELETE", `/api/admin/catalogs/tran_links/${l.id}`); load(); } catch (e) { setErr((e as ApiError).message); }
  };
  return (
    <div data-testid="links-editor" style={{ marginTop: 14 }}>
      <h3 style={{ margin: "0 0 4px", fontSize: 14 }}>Цепочка проводок <span className="muted" style={{ fontWeight: 400 }}>— если у кода есть шаги, мейкер (или внешняя система через API) вводит все проводки сразу: общие дата и доп. поля, один ID операции, один чекер на всю операцию</span></h3>
      {err && <div className="err" data-testid="links-error">{err}</div>}
      {msg && <div className="info">{msg}</div>}
      {steps.length > 0 && !composite && <div className="sub"><b>Шаг 1</b> · {code || "этот код"} · {tranCodes.find((t) => t.code === code)?.description || ""}</div>}
      {steps.map((l, i) => (
        <div className="sub" key={l.id ?? `n${i}`} data-testid="link-card" style={{ opacity: l.active ? 1 : 0.7 }}>
          <b>Шаг {i + off}</b> {!l.active && <span className="muted">(выключен)</span>}
          <div className="row" style={{ gridTemplateColumns: "2fr 2fr 1fr 1fr" }}>
            <div><label className="req">Tran-код проводки</label><select value={l.child_code} onChange={(e) => upd(i, { child_code: e.target.value })} data-testid="lk-child">
              <option value="">— выберите —</option>{tranCodes.filter((t) => t.code !== code).map((t) => <option key={t.code} value={t.code}>{t.code} · {t.description}</option>)}</select></div>
            <div><label>Название шага</label><input value={l.name} onChange={(e) => upd(i, { name: e.target.value })} data-testid="lk-name" placeholder="например: Комиссия" /></div>
            <div><label>&nbsp;</label><label className="chk"><input type="checkbox" checked={l.reverse_with} onChange={(e) => upd(i, { reverse_with: e.target.checked })} /> с реверсалом</label></div>
            <div><label>&nbsp;</label><label className="chk"><input type="checkbox" checked={l.active} onChange={(e) => upd(i, { active: e.target.checked })} /> действует</label></div>
          </div>
          {canWrite && isNew && <div className="actions"><button className="btn danger" onClick={() => remove(i)}>Убрать шаг</button></div>}
          {canWrite && !isNew && <div className="actions"><button className="btn" onClick={() => save(i)} data-testid="lk-save">Сохранить шаг</button>
            <button className="btn danger" onClick={() => remove(i)}>Удалить</button></div>}
        </div>))}
      {steps.length === 0 && <div className="muted">{composite ? "Добавьте шаги: проводки из уже существующих кодов." : "У кода нет цепочки: он создаёт одну проводку."}</div>}
      {canWrite && <button className="btn secondary" onClick={() => setSteps([...steps, BLANK(code)])} data-testid="lk-add">+ Добавить шаг цепочки</button>}
    </div>);
}
