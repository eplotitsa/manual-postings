import { useEffect, useState } from "react";
import { api, ApiError } from "./api";

const MODES: [string, string][] = [["required", "обязательное"], ["optional", "необязательное"], ["display", "только отображение"]];

export default function SetItemsEditor({ setId, canWrite }: { setId: number; canWrite: boolean }) {
  const [items, setItems] = useState<any[]>([]);
  const [fields, setFields] = useState<any[]>([]);
  const [pick, setPick] = useState(""); const [mode, setMode] = useState("optional");
  const [err, setErr] = useState("");
  const load = async () => {
    try {
      const [its, fs] = await Promise.all([api("GET", "/api/admin/catalogs/field_set_items"), api("GET", "/api/admin/catalogs/field_defs")]);
      setFields(fs); setItems(its.filter((i: any) => i.set_id === setId).sort((a: any, b: any) => a.sort - b.sort || a.id - b.id));
    } catch (e) { setErr((e as ApiError).message); }
  };
  useEffect(() => { load(); }, [setId]);
  const byId = Object.fromEntries(fields.map((f) => [f.id, f]));
  const free = fields.filter((f) => !items.some((i) => i.field_id === f.id));
  const run = async (fn: () => Promise<any>) => { setErr(""); try { await fn(); await load(); } catch (e) { setErr((e as ApiError).message); } };
  return (
    <div data-testid="set-items" style={{ marginTop: 14 }}>
      <h3 style={{ margin: "0 0 4px", fontSize: 14 }}>Поля набора <span className="muted" style={{ fontWeight: 400 }}>— берутся из списка полей; режим задаётся для этого набора отдельно</span></h3>
      {err && <div className="err" data-testid="items-error">{err}</div>}
      <table><thead><tr><th>Поле</th><th>Подпись</th><th>Режим в этом наборе</th><th></th></tr></thead>
        <tbody>{items.map((i) => <tr key={i.id} data-testid="set-item">
          <td>{byId[i.field_id]?.name}</td><td>{byId[i.field_id]?.label}</td>
          <td>{canWrite ? <select value={i.mode} onChange={(e) => run(() => api("PUT", `/api/admin/catalogs/field_set_items/${i.id}`, { mode: e.target.value }))} data-testid="item-mode">
            {MODES.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select> : MODES.find(([k]) => k === i.mode)?.[1]}</td>
          <td>{canWrite && <button className="btn danger" onClick={() => run(() => api("DELETE", `/api/admin/catalogs/field_set_items/${i.id}`))} data-testid="item-del">Убрать</button>}</td></tr>)}
          {items.length === 0 && <tr><td colSpan={4} className="muted">В наборе пока нет полей</td></tr>}</tbody></table>
      {canWrite && <div className="row" style={{ gridTemplateColumns: "2fr 1fr auto", marginTop: 8 }}>
        <div><label>Добавить поле из списка</label><select value={pick} onChange={(e) => setPick(e.target.value)} data-testid="item-pick">
          <option value="">— выберите поле —</option>{free.map((f) => <option key={f.id} value={f.id}>{f.name} · {f.label}</option>)}</select></div>
        <div><label>Режим</label><select value={mode} onChange={(e) => setMode(e.target.value)} data-testid="item-newmode">{MODES.map(([k, t]) => <option key={k} value={k}>{t}</option>)}</select></div>
        <div><label>&nbsp;</label><button className="btn" disabled={!pick} data-testid="item-add"
          onClick={() => run(async () => { await api("POST", "/api/admin/catalogs/field_set_items", { set_id: setId, field_id: Number(pick), mode, sort: items.length }); setPick(""); })}>Добавить</button></div>
      </div>}
    </div>);
}
