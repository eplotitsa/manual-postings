import { useCallback, useEffect, useRef, useState } from "react";
import { api, getUser, Me, ROLE_LABEL, setUser } from "./api";
import PostingScreen from "./PostingScreen";
import QueueScreen from "./QueueScreen";
import CardScreen from "./CardScreen";
import ReversalScreen from "./ReversalScreen";
import AdminScreen from "./AdminScreen";
import ControlScreen from "./ControlScreen";
import { BatchCard, BatchesScreen } from "./BatchScreen";
import { Icon } from "./ui";

export type Route = { page: "posting"; editId?: number } | { page: "queue"; mode?: "all" | "mine" | "review" } | { page: "card"; id: number } | { page: "reversal" } | { page: "admin"; tab?: "settings" | "catalogs" | "api" | "audit" } | { page: "control" } | { page: "batches"; mode?: "all" | "mine" | "review" } | { page: "batch"; id: number };

export default function App() {
  const [route, setRoute] = useState<Route>({ page: "posting" });
  const [users, setUsers] = useState<Me[]>([]);
  const [me, setMe] = useState<Me | null>(null);
  const [user, setUserState] = useState(getUser());
  const [srv, setSrv] = useState<{ version: string; started_at: string; db?: string } | null>(null);
  useEffect(() => { api("GET", "/api/version").then(setSrv).catch(() => setSrv(null)); }, []);
  const built = new Date(__BUILD_TIME__).toLocaleString("ru-RU", { dateStyle: "short", timeStyle: "short" });
  const mismatch = srv && srv.version !== __APP_VERSION__;

  const refreshMe = useCallback(() => { api<Me>("GET", "/api/me").then(setMe).catch(() => setMe(null)); }, [user]);
  const refreshUsers = useCallback(() => { api<Me[]>("GET", "/api/users").then(setUsers).catch(() => {}); }, []);
  useEffect(() => { refreshUsers(); }, [route.page]);   // список пользователей обновляется при переходах (новые пользователи из справочника)
  useEffect(() => { refreshMe(); const t = setInterval(refreshMe, 4000); return () => clearInterval(t); }, [refreshMe]);

  const go = (r: Route) => { setRoute(r); refreshMe(); };
  const isAdmin = !!me && me.admin_rights.length > 0;
  const hasBatches = !!me && (me.special_permissions || []).some((x) => x === "batch_upload" || x === "batch_review");
  // Разделы слева (узкая полоса) и пункты выбранного раздела; видимость та же, что у прежних вкладок
  const [folded, setFolded] = useState(() => localStorage.getItem("menu-folded") === "1");
  const [slot, setSlot] = useState<HTMLDivElement | null>(null);
  const [queueOpen, setQueueOpen] = useState(true);
  const fold = () => { localStorage.setItem("menu-folded", folded ? "0" : "1"); setFolded(!folded); };
  const section = route.page === "batches" || route.page === "batch" ? "batches"
    : route.page === "control" ? "control"
    : route.page === "admin" ? (route.tab === "catalogs" ? "books" : "admin") : "posting";
  const rail = [
    { id: "posting", icon: "posting", label: "Проводки", to: { page: "queue" } as Route, show: true },
    { id: "batches", icon: "batch", label: "Батчи", to: { page: "batches" } as Route, show: hasBatches },
    { id: "control", icon: "control", label: "Контроль", to: { page: "control" } as Route, show: me?.role === "controller" },
    { id: "books", icon: "books", label: "Справочники", to: { page: "admin", tab: "catalogs" } as Route, show: isAdmin },
    { id: "admin", icon: "admin", label: "Администрирование", to: { page: "admin", tab: "settings" } as Route, show: isAdmin },
  ].filter((r) => r.show);
  const title = rail.find((r) => r.id === section)?.label ?? "Проводки";
  const item = (label: string, r: Route, active: boolean, testid: string, sub = false) => (
    <button className={`item${sub ? " sub-item" : ""}${active ? " active" : ""}`} onClick={() => go(r)} data-testid={testid}>{label}</button>);
  const queueMode = route.page === "queue" ? route.mode ?? "all" : null;
  const batchMode = route.page === "batches" ? route.mode ?? "all" : null;
  const tab = route.page === "admin" ? route.tab ?? "settings" : null;

  return (
    <div className={`shell${folded ? " folded" : ""}`}>
      <nav className="rail" aria-label="Разделы">
        <div className="logo">П</div>
        {rail.map((r) => <button key={r.id} className={section === r.id ? "active" : ""} title={r.label} aria-label={r.label} onClick={() => go(r.to)} data-testid={`rail-${r.id}`}><Icon name={r.icon} /></button>)}
      </nav>
      <aside className="side">
        <button className="fold" onClick={fold} aria-label={folded ? "Развернуть меню" : "Свернуть меню"} data-testid="menu-fold"><Icon name={folded ? "right" : "left"} size={14} /></button>
        <div className="side-body">
          <div className="brand">Проводки</div>
          <div className="side-title">{title}</div>
          <nav aria-label="Меню раздела">
            {section === "posting" && <>
              <button className="item group" onClick={() => setQueueOpen(!queueOpen)}>Проводки<Icon name={queueOpen ? "down" : "right"} size={16} /></button>
              {queueOpen && <>
                {item("Все", { page: "queue", mode: "all" }, queueMode === "all", "menu-all", true)}
                {item("Мои проводки", { page: "queue", mode: "mine" }, queueMode === "mine", "menu-mine", true)}
                {item("На проверку", { page: "queue", mode: "review" }, queueMode === "review", "menu-review", true)}
                {item("Новая проводка", { page: "posting" }, route.page === "posting", "menu-new", true)}
              </>}
              {item("Реверсал", { page: "reversal" }, route.page === "reversal", "menu-reversal")}
            </>}
            {section === "batches" && <>
              {item("Все батчи", { page: "batches", mode: "all" }, batchMode === "all", "menu-batches")}
              {item("Мои загрузки", { page: "batches", mode: "mine" }, batchMode === "mine", "menu-batches-mine")}
              {item("На проверку", { page: "batches", mode: "review" }, batchMode === "review", "menu-batches-review")}
            </>}
            {section === "control" && item("Все операции", { page: "control" }, true, "menu-control")}
            {section === "admin" && <>
              {item("Настройки контроля", { page: "admin", tab: "settings" }, tab === "settings", "admin-settings")}
              {item("Реестр API-методов", { page: "admin", tab: "api" }, tab === "api", "admin-api")}
              {item("Журнал аудита", { page: "admin", tab: "audit" }, tab === "audit", "admin-audit")}
            </>}
          </nav>
          <div ref={setSlot} />
          <span className="ver" data-testid="version" title={`Сборка интерфейса: ${built}. Сервер: v${srv?.version ?? "?"}. База данных: ${srv?.db ?? "?"}`}>Прототип · v{__APP_VERSION__} · {built}</span>
        </div>
      </aside>
      <div className="content">
        <header>
          {me && <div className="who" data-testid="whoami">
            {me.full_name} · {ROLE_LABEL[me.role]} · подразделение {me.department}
            {me.role === "maker" || me.role === "both" ? ` · лимит ${me.limit_php.toLocaleString("ru-RU")} PHP` : ""}
            {me.novice ? " · новичок" : ""}{me.force_posting ? " · force posting" : ""}
          </div>}
          <Bell count={(me as any)?.tasks_count ?? (me?.has_tasks ? 1 : 0)} go={go} />
          <select value={user} data-testid="user-select" aria-label="Пользователь"
                  onChange={(e) => { setUser(e.target.value); setUserState(e.target.value); setRoute({ page: "queue" }); }}>
            {users.map((u: any) => <option key={u.username} value={u.username}>{u.full_name}</option>)}
          </select>
          <div className="avatar" aria-hidden="true">{(me?.full_name ?? user).slice(0, 1).toUpperCase()}</div>
        </header>
        <main>
          {mismatch && <div className="err" data-testid="version-mismatch">Интерфейс v{__APP_VERSION__}, сервер v{srv!.version}: версии не совпадают. Перезапустите сервер (`bash run.sh`) и обновите страницу с очисткой кэша (Cmd+Shift+R).</div>}
          {route.page === "posting" && <PostingScreen key={route.editId ?? "new"} editId={route.editId} go={go} me={me} />}
          {route.page === "control" && me?.role === "controller" && <ControlScreen go={go} />}
          {route.page === "queue" && <QueueScreen key={user} go={go} mode={route.mode ?? "all"} />}
          {route.page === "card" && <CardScreen id={route.id} go={go} />}
          {route.page === "batches" && hasBatches && <BatchesScreen go={go} mode={route.mode ?? "all"} />}
          {route.page === "batch" && hasBatches && <BatchCard id={route.id} go={go} />}
          {route.page === "reversal" && <ReversalScreen go={go} />}
          {route.page === "admin" && isAdmin && <AdminScreen me={me} tab={route.tab ?? "settings"} menuSlot={slot} />}
        </main>
      </div>
    </div>
  );
}

type Task = { kind: string; title: string; detail: string; action: string; route: Route; ts?: string };

// Колокольчик: по клику список задач — суть проблемы, подробности и что сделать; клик по задаче открывает нужный экран
function Bell({ count, go }: { count: number; go: (r: Route) => void }) {
  const [open, setOpen] = useState(false);
  const [tasks, setTasks] = useState<Task[] | null>(null);
  const ref = useRef<HTMLSpanElement>(null);
  useEffect(() => {
    if (!open) return;
    api<Task[]>("GET", "/api/tasks").then(setTasks).catch(() => setTasks([]));
    const close = (e: MouseEvent) => { if (!ref.current?.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  return (
    <span className="bellwrap" ref={ref}>
      <span className="bell" title={count ? `Задач: ${count}` : "Нет задач"} data-testid="bell" onClick={() => { setTasks(null); setOpen(!open); }}>
        <Icon name="bell" size={22} />{count > 0 && <span className="cnt" data-testid="bell-dot">{count}</span>}
      </span>
      {open && <div className="taskpop" data-testid="task-list">
        {tasks === null && <div className="t muted">Загрузка…</div>}
        {tasks?.length === 0 && <div className="t muted">Задач нет</div>}
        {tasks?.map((t, i) => <div className="t" key={i} data-testid="task" onClick={() => { setOpen(false); go(t.route); }}>
          <b>{t.title}</b>{t.detail && <div className="d">{t.detail}</div>}<div className="a">→ {t.action}</div></div>)}
      </div>}
    </span>
  );
}
