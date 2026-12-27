import type { ReactNode } from "react";

// Общие элементы оформления: значки, хлебные крошки с заголовком, поле поиска
const P: Record<string, ReactNode> = {
  posting: <path d="M4 8h14M14 4l4 4-4 4M20 16H6M10 12l-4 4 4 4" />,
  batch: <path d="M12 3l9 5-9 5-9-5 9-5zM3 13l9 5 9-5" />,
  control: <path d="M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6l8-3zM8.5 12l2.5 2.5L16 9.5" />,
  books: <path d="M4 4h6a2 2 0 012 2v14a2 2 0 00-2-2H4zM20 4h-6a2 2 0 00-2 2v14a2 2 0 012-2h6z" />,
  admin: <><path d="M4 6h10M18 6h2M4 12h2M10 12h10M4 18h10M18 18h2" /><circle cx="16" cy="6" r="2" /><circle cx="8" cy="12" r="2" /><circle cx="16" cy="18" r="2" /></>,
  bell: <path d="M6 9a6 6 0 1112 0c0 6 2 7 2 7H4s2-1 2-7M10 20h4" />,
  search: <><circle cx="11" cy="11" r="7" /><path d="M20 20l-4-4" /></>,
  plus: <path d="M12 5v14M5 12h14" />,
  down: <path d="M6 9l6 6 6-6" />, right: <path d="M9 6l6 6-6 6" />, left: <path d="M15 6l-6 6 6 6" />,
  check: <path d="M5 12l5 5L19 7" />,
};

export const Icon = ({ name, size = 20 }: { name: string; size?: number }) => (
  <svg aria-hidden="true" width={size} height={size} viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round">{P[name]}</svg>);

export function PageHead({ crumbs, title, children, right }: { crumbs: string[]; title: ReactNode; children?: ReactNode; right?: ReactNode }) {
  return (<>
    <div className="crumbs">{crumbs.map((c, i) => <span key={i}>{i > 0 && <Icon name="right" size={14} />}<span className={i === crumbs.length - 1 ? "last" : ""}>{c}</span></span>)}</div>
    <div className="pagehead"><h1>{title}</h1>{children}{right && <div className="right">{right}</div>}</div>
  </>);
}

export const Search = ({ value, onChange, placeholder, testid }: { value: string; onChange: (v: string) => void; placeholder: string; testid: string }) => (
  <label className="searchbox"><Icon name="search" size={18} /><input aria-label={placeholder} placeholder={placeholder} value={value} onChange={(e) => onChange(e.target.value)} data-testid={testid} /></label>);

export const matches = (q: string, ...parts: unknown[]) => !q.trim() || parts.join(" ").toLowerCase().includes(q.trim().toLowerCase());
