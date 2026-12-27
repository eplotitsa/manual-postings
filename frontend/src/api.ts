export type Leg = { side: "DR" | "CR"; gl?: string; client_account?: string; amount: string; ccy?: string; amount_php?: string; is_client_gl?: boolean; restriction?: string; restriction_label?: string };
export type Message = { id: number; author: string; author_name: string; role: string; ts: string; text: string; kind: string; mine: boolean };
export type Posting = {
  id: number; status: string; tran_code: string; tran_description: string; purpose: string; value_date: string;
  department: string; maker: string; checker: string | null; approver: string | null; legs: Leg[]; total_php: number;
  extra: Record<string, string>; force: boolean; payment_method_id: number | null; payment_method: string | null; payment_candidates: { id: number; name: string }[];
  comment: string; error_code: string; error_text: string; cbs_txn_id: string; is_reversal: boolean; original_id: number | null;
  needs_control: boolean; created_at: string; event_timestamp: string | null; recorded_at: string | null;
  actions: { delete?: boolean; edit: boolean; submit: boolean; open: boolean; approve: boolean; reject: boolean; reverse: boolean; retry?: boolean; comment?: boolean };
  restricted?: boolean; comments: Message[];
  batch_id?: number | null; batch_number?: string | null; batch_name?: string | null;
  txn_id: number; step_no: number; is_step: boolean; op_status: string; steps: Step[];
};
export type Step = {
  id: number; step_no: number; tran_code: string; tran_description: string; name: string; status: string; legs: Leg[]; total_php: number; purpose: string;
  error_code: string; error_text: string; cbs_txn_id: string; payment_method_id: number | null; payment_method: string | null; payment_candidates: { id: number; name: string }[];
};
export type Me = {
  id: number; username: string; full_name: string; department: string; role: string; limit_php: number; force_posting: boolean;
  novice: boolean; special_permissions: string[]; admin_rights: string[]; has_tasks?: boolean; in_work_hours?: boolean;
};

export class ApiError extends Error {
  code: string; extra: any;
  constructor(code: string, message: string, extra: any) { super(message); this.code = code; this.extra = extra; }
}

let currentUser = localStorage.getItem("user") || "olga";
export const setUser = (u: string) => { currentUser = u; localStorage.setItem("user", u); };
export const getUser = () => currentUser;

export async function api<T = any>(method: string, url: string, body?: unknown): Promise<T> {
  const r = await fetch(url, {
    method, headers: { "Content-Type": "application/json", "X-User": currentUser },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const raw = await r.text();
  let data: any = {};
  try { data = raw ? JSON.parse(raw) : {}; } catch { data = { message: `Ошибка сервера ${r.status}: ${raw.slice(0, 200) || r.statusText}. Подробности в консоли сервера.` }; }
  if (!r.ok) throw new ApiError(data.code || "ERROR", data.message || (typeof data.detail === "string" ? data.detail : Array.isArray(data.detail) ? data.detail.map((d: any) => `${(d.loc || []).slice(1).join(".")}: ${d.msg}`).join("; ") : "") || `Ошибка ${r.status}`, data);
  return data as T;
}

export async function download(url: string, fallbackName: string) {
  const r = await fetch(url, { headers: { "X-User": currentUser } });
  if (!r.ok) { const d = await r.json().catch(() => ({})); throw new ApiError(d.code || "ERROR", d.message || `Ошибка ${r.status}`, d); }
  const cd = r.headers.get("Content-Disposition") || "";
  const m = /filename\*=UTF-8''([^;]+)/.exec(cd);
  const a = document.createElement("a");
  a.href = URL.createObjectURL(await r.blob());
  a.download = m ? decodeURIComponent(m[1]) : fallbackName;
  document.body.appendChild(a); a.click(); a.remove();
}

export async function uploadFile<T = any>(url: string, file: File): Promise<T> {
  const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/octet-stream", "X-User": currentUser }, body: file });
  const raw = await r.text();
  let data: any = {};
  try { data = raw ? JSON.parse(raw) : {}; } catch { data = { message: `Ошибка сервера ${r.status}` }; }
  if (!r.ok) throw new ApiError(data.code || "ERROR", data.message || `Ошибка ${r.status}`, data);
  return data as T;
}

export const STATUS_LABEL: Record<string, string> = {
  prepared: "Подготовлено", review: "На проверке", transferred: "Передано", error: "Ошибка",
  rejected: "Отклонено", auto_rejected: "Автоотклонено", reversed: "Реверсировано",
};
export const ROLE_LABEL: Record<string, string> = { maker: "мейкер", checker: "чекер", both: "мейкер и чекер", controller: "контролёр", admin: "администратор" };
export const fmt = (n: number | string) => Number(n).toLocaleString("ru-RU", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
