import { useEffect, useMemo, useRef, useState } from "react";

export type Opt = { value: string; label: string };
const split = (v: string) => v.split(",").map((x) => x.trim()).filter(Boolean);

// Поле-метки, как label в Jira: выбранные значения видны с крестиком, выпадающий список показывает только ещё не выбранные.
// Значение хранится строкой через запятую (как у остальных списковых полей справочников).
export default function TagInput({ value, onChange, options, disabled, testid, placeholder }:
  { value: string; onChange: (v: string) => void; options?: Opt[]; disabled?: boolean; testid?: string; placeholder?: string }) {
  const tags = split(value);
  const [text, setText] = useState("");
  const [open, setOpen] = useState(false);
  const [hi, setHi] = useState(0);
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, []);
  const left = useMemo(() => {
    const n = text.trim().toLowerCase();
    return (options || []).filter((o) => !tags.includes(o.value) && (!n || o.label.toLowerCase().includes(n) || o.value.toLowerCase().includes(n)));
  }, [options, tags.join(","), text]);
  useEffect(() => setHi(0), [text, open]);
  const set = (t: string[]) => onChange(t.join(", "));
  const add = (v: string) => { v = v.trim(); if (v && !tags.includes(v)) set([...tags, v]); setText(""); };
  const commit = () => {
    if (options) { if (left[hi]) add(left[hi].value); }
    else add(text);
  };
  const onKey = (e: React.KeyboardEvent<HTMLInputElement>) => {
    if (e.key === "Enter") { e.preventDefault(); commit(); }
    else if (e.key === "," && !options) { e.preventDefault(); add(text); }
    else if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setHi((h) => Math.min(h + 1, left.length - 1)); }
    else if (e.key === "ArrowUp") { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)); }
    else if (e.key === "Backspace" && !text && tags.length) set(tags.slice(0, -1));
    else if (e.key === "Escape") setOpen(false);
  };
  const label = (t: string) => options?.find((o) => o.value === t)?.label ?? t;
  return (
    <div className={`tags${disabled ? " disabled" : ""}`} ref={ref} data-testid={testid ? `${testid}-tags` : undefined}>
      <div className="tags-box" onClick={() => { if (!disabled) setOpen(true); }}>
        {tags.map((t) => (
          <span className="tag" key={t} title={label(t)}>{options ? t : label(t)}
            {!disabled && <button type="button" className="tag-x" aria-label={`Убрать ${t}`} data-testid={testid ? `${testid}-remove-${t}` : undefined}
              onClick={(e) => { e.stopPropagation(); set(tags.filter((x) => x !== t)); }}>×</button>}</span>))}
        {!disabled && <input value={text} onChange={(e) => { setText(e.target.value); setOpen(true); }} onKeyDown={onKey} onFocus={() => setOpen(true)}
          onBlur={() => { if (!options && text.trim()) add(text); }}
          placeholder={tags.length ? "" : placeholder ?? (options ? "Выберите из списка…" : "Введите и нажмите Enter")} data-testid={testid} />}
      </div>
      {open && !disabled && options && (
        <div className="tags-list" data-testid={testid ? `${testid}-list` : undefined}>
          {left.length === 0 ? <div className="muted tags-empty">{options.length && tags.length >= options.length ? "Все значения уже добавлены" : "Ничего не найдено"}</div>
            : left.map((o, i) => <div key={o.value} className={i === hi ? "hi" : ""} onMouseEnter={() => setHi(i)} onMouseDown={(e) => { e.preventDefault(); add(o.value); }}>{o.label}</div>)}
        </div>)}
    </div>
  );
}
