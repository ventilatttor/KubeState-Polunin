// Панель одного управляемого StatefulSet. Состояние операций подтверждает сервер.
import { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { Area, AreaChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import {
  Activity,
  ArrowRightLeft,
  Box,
  Boxes,
  ChartNoAxesCombined,
  ChevronRight,
  CircleCheck,
  CircleX,
  Clock,
  Cpu,
  Database,
  Download,
  FlaskConical,
  Layers,
  LayoutDashboard,
  ListChecks,
  Menu,
  RefreshCw,
  Server,
  X,
} from "lucide-react";
import "./style.css";

type Policy = {
  enabled: boolean;
  high: number;
  samples: number;
  cooldown: number;
  min?: number;
  max?: number;
  low?: number;
  target?: number;
};
type Usage = { name: string; ready: boolean; cpu: number | null; ram: number | null };
type Host = Usage & { worker: boolean; cordoned: boolean; cpu_m: number | null; ram_mib: number | null };
type Pod = Usage & {
  node: string;
  phase: string;
  uid: string;
  start: string;
  pvc: string;
  pv: string;
  pvc_uid: string;
  storage_status: string;
};
type Cluster = {
  namespace: string;
  workload: string;
  warning?: string;
  migration_remaining: number;
  scale_remaining: number;
  mode: string;
  api: boolean;
  metrics: boolean;
  time: string;
  error?: string;
  busy: boolean;
  load: string | null;
  replicas: number;
  ready: number;
  pods: Pod[];
  nodes: Host[];
  decision: string;
  scaling: Policy;
  migration: Policy;
};
type RecordData = { value: string; sha256: string; pod: string; node: string };
type Entry = {
  id: string;
  time: string;
  kind: string;
  status: string;
  source: string;
  object: string;
  reason: string;
  error: string;
  before: Record<string, unknown>;
  after: Record<string, unknown>;
  steps: { stage: string; time: string }[];
  seconds: number;
};
type Sample = { time: string; cpu: number | null; ram: number | null; replicas: number };
const pages = ["Обзор", "Приложения", "Узлы", "Масштабирование", "Миграция", "Журнал", "Демонстрация"];
const icons = [LayoutDashboard, Boxes, Server, ChartNoAxesCombined, ArrowRightLeft, ListChecks, FlaskConical];
const kinds: Record<string, string> = {
  scale: "Масштабирование",
  migrate: "Миграция",
  load: "Нагрузка",
  write: "Запись",
  policy: "Политика",
  reset: "Сброс",
};
const statuses: Record<string, string> = { success: "Успешно", running: "В процессе", failed: "Ошибка" };
const fmt = (n: number | null, unit = "%") => (n == null ? "нет данных" : Number(n.toFixed(1)) + unit);
const time = (s: string) => new Date(s).toLocaleTimeString("ru");
const date = (s: string) => (s ? new Date(s).toLocaleString("ru") : "—");
const stages: Record<string, string> = {
  preflight: "Проверка условий",
  evicting: "Выселение Pod",
  waiting_for_schedule: "Ожидание назначения",
  waiting_for_ready: "Ожидание Ready",
  verifying: "Сверка данных",
  restoring: "Восстановление узла",
  ...statuses,
};
function Evidence({ data }: { data: Record<string, unknown> }) {
  if (!data.sha256) return <pre>{JSON.stringify(data, null, 2)}</pre>;
  const fields: Record<string, string> = {
    pod: "Pod",
    node: "Узел",
    uid: "UID Pod",
    pvc: "PVC",
    pvc_uid: "UID тома",
    pv: "PV",
    value: "Запись",
    sha256: "SHA-256",
  };
  return (
    <dl>
      {Object.entries(fields)
        .filter(([k]) => k in data)
        .map(([k, label]) => (
          <div key={k}>
            <dt>{label}</dt>
            <dd>{String(data[k]) || "Пустая строка"}</dd>
          </div>
        ))}
    </dl>
  );
}
const request = async (path: string, data?: unknown, method = "POST") => {
  const res = await fetch("/api/" + path, {
    signal: AbortSignal.timeout(20000),
    ...(data === undefined
      ? {}
      : { method, body: JSON.stringify(data), headers: { "Content-Type": "application/json" } }),
  });
  const json = await res.json();
  if (!res.ok) throw Error(typeof json.detail === "string" ? json.detail : "Проверьте параметры запроса");
  return json;
};
type Run = (path: string, data: unknown, method?: string) => Promise<void>;
function PolicyForm({ policy, run, busy }: { policy: Policy; run: Run; busy: boolean }) {
  const [p, set] = useState(policy);
  const scale = p.min != null;
  function input(k: Exclude<keyof Policy, "enabled">, label: string, min = 0, max = 100) {
    return (
      <label>
        {label}
        <input
          required
          type="number"
          value={Number.isNaN(p[k]) ? "" : p[k]}
          min={min}
          max={max}
          onChange={(e) => set({ ...p, [k]: e.target.valueAsNumber })}
        />
      </label>
    );
  }
  const invalid = scale ? p.min! > p.max! || p.low! >= p.high : p.target! > p.high;
  return (
    <form
      className="card"
      onSubmit={(e) => {
        e.preventDefault();
        if (invalid) return;
        run(scale ? "scaling" : "migration", p, "PUT");
      }}
    >
      <h2>{scale ? "Автомасштабирование" : "Автоматическая миграция"}</h2>
      <label className="row">
        <input type="checkbox" checked={p.enabled} onChange={() => set({ ...p, enabled: !p.enabled })} />
        Правило включено
      </label>
      <div className="pair">
        {scale && input("min", "Минимум реплик", 1, 4)}
        {scale && input("max", "Максимум реплик", 1, 4)}
        {input("high", scale ? "CPU для роста, %" : "CPU источника, %")}
        {scale ? input("low", "CPU для снижения, %") : input("target", "Предел CPU цели, %")}
        {input("samples", "Выборок подряд", 1, 10)}
        {input("cooldown", "Пауза, с", 1, 3600)}
      </div>
      {invalid && (
        <p className="red" role="alert">
          {scale
            ? "Минимум не может превышать максимум. Порог снижения должен быть ниже порога роста."
            : "Предел CPU цели не должен превышать порог источника."}
        </p>
      )}
      {scale && p.enabled && (
        <small>
          При выходе за границы контроллер вернёт число реплик в диапазон после паузы и проверки метрик.
        </small>
      )}
      <button disabled={busy || invalid}>Сохранить</button>
    </form>
  );
}

function App() {
  const [page, go] = useState(0),
    [menu, open] = useState(false);
  const [c, setCluster] = useState<Cluster>(),
    [events, setEvents] = useState<Entry[]>([]),
    [samples, setSamples] = useState<Sample[]>([]);
  const [error, fail] = useState(""),
    [message, say] = useState(""),
    [sending, send] = useState(false);
  const [minutes, period] = useState(60),
    [days, range] = useState(1440),
    [kind, filter] = useState(""),
    [status, show] = useState("");
  const [detail, select] = useState(""),
    [pending, track] = useState(""),
    [tick, refresh] = useState(0);
  useEffect(() => {
    const escape = (event: KeyboardEvent) => {
      if (event.key === "Escape") {
        select("");
        open(false);
        say("");
      }
    };
    window.addEventListener("keydown", escape);
    return () => window.removeEventListener("keydown", escape);
  }, []);
  const [pod, choose] = useState(""),
    [load, target] = useState("app"),
    [value, edit] = useState(""),
    [record, read] = useState<RecordData>();
  const [count, resize] = useState(2);
  const query = page === 5 ? "?minutes=" + days + "&kind=" + kind + "&status=" + status : "?minutes=1440";
  useEffect(() => {
    let active = true,
      timer: number;
    async function poll() {
      try {
        const [cluster, history, log] = await Promise.all([
          request("cluster"),
          request("metrics?minutes=" + minutes),
          request("events" + query),
        ]);
        if (active) {
          setCluster(cluster);
          setSamples(history);
          setEvents(log);
          fail("");
        }
      } catch {
        if (active) fail("Нет связи с сервером. Данные могут быть устаревшими.");
      }
      if (active) timer = window.setTimeout(poll, 4000);
    }
    poll();
    return () => {
      active = false;
      clearTimeout(timer);
    };
  }, [query, minutes, tick]);
  useEffect(() => {
    if (!pending || !c) return;
    // Успешный HTTP-ответ подтверждает приём команды. Итог берём из журнала.
    request("operations/" + pending)
      .then((op: Entry) => {
        if (op.status !== "running") {
          say(op.error || statuses[op.status]);
          track("");
          refresh((n) => n + 1);
        }
      })
      .catch(() => {
        track("");
        say("Проверьте результат в журнале");
      });
  }, [pending, c]);
  const run: Run = async (path, data, method) => {
    send(true);
    say("");
    try {
      const r = await request(path, data, method);
      if (data === undefined) read(r);
      else if (r.operation_id) {
        track(String(r.operation_id));
        say("Запрос принят");
      } else say("Сохранено");
      refresh((n) => n + 1);
    } catch (e) {
      say((e as Error).message);
    } finally {
      send(false);
    }
  };
  if (!c) return <main>{error || "Подключение к KubeState…"}</main>;
  const busy = !!(error || sending || c.busy || !c.api || pending);
  const workers = c.nodes.filter((n) => n.worker);
  const current = c.pods.find((p) => p.name === pod) || c.pods[0];
  const dest = workers.filter((n) => n.name !== current?.node);
  const overview = page === 0,
    demo = page === 6,
    migration = page === 4;
  const entry = events.find((e) => e.id === detail);
  const latest = samples.at(-1);
  const topology = (
    <section className="card">
      <h2>
        <Server />
        Топология кластера
      </h2>
      <div className="hosts">
        {c.nodes.map((n) => (
          <article key={n.name}>
            <div className="between">
              <b>{n.name}</b>
              <span className={n.ready && !n.cordoned ? "ok" : "warn"}>
                {n.cordoned ? "Cordon" : n.ready ? "Ready" : "NotReady"}
              </span>
            </div>
            <small>{n.worker ? "Рабочий узел" : "Управляющий узел"}</small>
            {(["cpu", "ram"] as const).map((k) => (
              <div key={k}>
                <div className="between usage">
                  {k.toUpperCase()} · {k === "cpu" ? fmt(n.cpu_m, " mCPU") : fmt(n.ram_mib, " МиБ")}
                  <b>{fmt(n[k])}</b>
                </div>
                <div className="bar">
                  <i
                    style={{
                      width: Math.min(100, n[k] ?? 0) + "%",
                      background:
                        k === "ram" ? "#14aaa0" : (n.cpu ?? 0) > c.migration.high ? "#ec8334" : undefined,
                    }}
                  />
                </div>
              </div>
            ))}
            <div className="chips">
              {c.pods
                .filter((p) => p.node === n.name)
                .map((p) => (
                  <button
                    className="chip"
                    key={p.uid}
                    onClick={() => {
                      choose(p.name);
                      go(1);
                    }}
                  >
                    <Box />
                    {p.name}
                    <i className={p.ready ? "dot" : "dot off"} />
                    {!p.ready && p.phase}
                  </button>
                ))}
              {!c.pods.some((p) => p.node === n.name) && <small>Нет Pod приложения</small>}
            </div>
          </article>
        ))}
      </div>
      {c.pods
        .filter((p) => !p.node)
        .map((p) => (
          <p key={p.uid}>
            {p.name} · {p.phase}
          </p>
        ))}
      <small>CPU и RAM в % от доступных ресурсов узла (allocatable)</small>
    </section>
  );
  const selector = (
    <label>
      Экземпляр
      <select
        value={current?.name || ""}
        onChange={(e) => {
          choose(e.target.value);
          read(undefined);
        }}
      >
        {c.pods.map((p) => (
          <option key={p.name} value={p.name}>
            {p.name} · {p.node || p.phase}
          </option>
        ))}
      </select>
    </label>
  );
  const scale = (
    <form
      className="card"
      onSubmit={(e) => {
        e.preventDefault();
        run("scale", { replicas: count });
      }}
    >
      <h2>
        <Boxes />
        StatefulSet · {c.workload}
      </h2>
      <p>
        Готово {c.ready} из {c.replicas} реплик. Диапазон политики {c.scaling.min}–{c.scaling.max}.
      </p>
      <label>
        Число реплик
        <input
          type="number"
          min={c.scaling.min}
          max={c.scaling.max}
          required
          value={count || ""}
          onChange={(e) => resize(+e.target.value)}
        />
      </label>
      <button disabled={busy || count === c.replicas}>Изменить число реплик</button>
    </form>
  );
  const move = (
    <section className="card">
      <h2>
        <ArrowRightLeft />
        Перенос Pod
      </h2>
      {selector}
      <p>Целевой узел · {dest.length === 1 ? dest[0].name : "нет однозначной цели"}</p>
      <small>
        На время пересоздания Pod будет недоступен. Исходный узел временно закроется для планирования.
      </small>
      {c.migration_remaining > 0 && <p role="status">До следующего переноса · {c.migration_remaining} с</p>}
      <button
        disabled={
          busy ||
          c.migration_remaining > 0 ||
          !current?.ready ||
          dest.length !== 1 ||
          !dest[0].ready ||
          dest[0].cordoned
        }
        onClick={() => run("migrations", { pod: current.name, target: dest[0].name })}
      >
        Перенести и проверить
      </button>
    </section>
  );
  const rule = migration ? c.migration : c.scaling;
  const nav = (i: number) => {
    go(i);
    open(false);
    select("");
    window.scrollTo(0, 0);
  };
  return (
    <>
      <aside className={menu ? "open" : ""}>
        <h1>
          <Layers />
          KubeState{" "}
          <button className="mobile" onClick={() => open(false)} aria-label="Закрыть">
            <X />
          </button>
        </h1>
        <small>Управление</small>
        {pages.map((p, i) => {
          const Icon = icons[i];
          return (
            <button key={p} className={page === i ? "active" : ""} onClick={() => nav(i)}>
              <Icon />
              {p}
            </button>
          );
        })}
        <footer>
          <small>Подключение</small>
          {["Kubernetes API", "Metrics API"].map((a, i) => (
            <div className="row" key={a}>
              <i className={!error && (i ? c.metrics : c.api) ? "dot" : "dot off"} />
              {a}
            </div>
          ))}
        </footer>
      </aside>
      <main>
        <header className="between">
          <div className="row">
            <button className="mobile" aria-label="Меню" onClick={() => open(true)}>
              <Menu />
            </button>
            <strong>{pages[page]}</strong>
            <span className={c.mode === "REAL" ? "ok" : "warn"}>{c.mode}</span>
          </div>
          <div className="row">
            <small>Обновлено в {time(c.time)}</small>
            <button className="light" title="Обновить" onClick={() => refresh(tick + 1)}>
              <RefreshCw />
            </button>
          </div>
        </header>
        <div className="row muted">
          <Layers />
          {c.namespace} <ChevronRight /> {c.workload} {c.mode === "SIMULATION" && " · Синтетические данные"}{" "}
          {c.busy && " · Операция выполняется"}
        </div>
        {c.warning && <p className="alert">{c.warning}</p>}
        {(error || c.error || !c.metrics) && (
          <p className="alert">{error || c.error || "Metrics API недоступен. Нет свежих метрик."}</p>
        )}
        {message && (
          <button className="toast" onClick={() => say("")}>
            {message}
            <X />
          </button>
        )}
        {overview && (
          <div className="stats">
            {(
              [
                [Server, "Готовые узлы", c.nodes.filter((n) => n.ready).length + " / " + c.nodes.length],
                [Box, "Готовые Pod", c.ready + " / " + c.replicas],
                [Activity, "Автомасштабирование", c.scaling.enabled ? "Включено" : "Выключено"],
                [ArrowRightLeft, "Автомиграция", c.migration.enabled ? "Включена" : "Выключена"],
              ] as const
            ).map(([Icon, label, val], i) => (
              <button key={label} className="card stat" onClick={() => nav([2, 1, 3, 4][i])}>
                <Icon />
                <div>
                  <small>{label}</small>
                  <b>{val}</b>
                </div>
              </button>
            ))}
          </div>
        )}
        {page === 1 && (
          <div className="pair">
            {scale}
            <section className="card">
              <h2>
                <Database />
                Том и состояние
              </h2>
              {selector}
              {current && (
                <p>
                  Pod UID · {current.uid}
                  <br />
                  Запуск · {date(current.start)}
                  <br />
                  PVC · {current.pvc} ({current.storage_status})<br />
                  PVC UID · {current.pvc_uid}
                  <br />
                  PV · {current.pv}
                </p>
              )}
            </section>
          </div>
        )}
        {page === 1 && (
          <section className="card table">
            <table>
              <thead>
                <tr>
                  {["Pod", "Узел", "Фаза", "Готовность", "CPU", "RAM", "PVC"].map((t) => (
                    <th key={t}>{t}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {c.pods.map((p) => (
                  <tr key={p.uid}>
                    <td>{p.name}</td>
                    <td>{p.node}</td>
                    <td>{p.phase}</td>
                    <td>{p.ready ? "Ready" : "NotReady"}</td>
                    <td>{fmt(p.cpu)}</td>
                    <td>{fmt(p.ram)}</td>
                    <td>{p.pvc}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <small>CPU и RAM в % от requests</small>
          </section>
        )}
        {(migration || page === 3) && (
          <div className="pair">
            <PolicyForm key={page + JSON.stringify(rule)} policy={rule} run={run} busy={busy} />
            {migration ? move : scale}
          </div>
        )}
        {demo && (
          <div className="pair">
            <form
              className="card"
              onSubmit={(e) => {
                e.preventDefault();
                read(undefined);
                run("demo/data", { pod: current.name, value });
              }}
            >
              <h2>
                <Database />
                Данные на PVC
              </h2>
              {selector}
              <label>
                Контрольная строка
                <input required maxLength={256} value={value} onChange={(e) => edit(e.target.value)} />
              </label>
              <div className="row">
                <button disabled={busy || !current?.ready}>Записать</button>
                <button
                  type="button"
                  className="light"
                  disabled={busy || !current?.ready}
                  onClick={() => run("demo/data?pod=" + current.name, undefined)}
                >
                  Прочитать
                </button>
              </div>
              {record && record.pod === current?.name && (
                <p>
                  Прочитано с {record.node} · «{record.value}»<br />
                  SHA-256 · {record.sha256}
                </p>
              )}
            </form>
            <section className="card">
              <h2>
                <Cpu />
                Тестовая нагрузка
              </h2>
              <label>
                Цель
                <select value={c.load || load} disabled={!!c.load} onChange={(e) => target(e.target.value)}>
                  <option value="app">Приложение {c.workload}</option>
                  {workers.map((n) => (
                    <option key={n.name}>{n.name}</option>
                  ))}
                </select>
              </label>
              <button disabled={busy} onClick={() => run("load", { target: c.load ? null : load })}>
                {c.load ? "Остановить" : "Начать"} нагрузку
              </button>
              <button
                disabled={busy}
                className="light"
                onClick={() =>
                  confirm("Остановить нагрузку, сбросить политики и число реплик?") && run("reset", {})
                }
              >
                Сбросить демонстрацию
              </button>
              <small>
                Масштабирование {c.scaling.enabled ? "вкл." : "выкл."} · Миграция{" "}
                {c.migration.enabled ? "вкл." : "выкл."}
              </small>
            </section>
          </div>
        )}
        {(demo || migration || page === 3) && (
          <p className="note">Контроллер · {c.decision || "ожидание выборки"}</p>
        )}
        {(overview || page === 2 || demo || migration) && topology}
        {(overview || demo || page === 3) && (
          <section className="card">
            <div className="between">
              <h2>
                <Activity />
                Метрики приложения
              </h2>
              <select aria-label="Период графика" value={minutes} onChange={(e) => period(+e.target.value)}>
                {[5, 15, 60, 360, 1440].map((m) => (
                  <option key={m} value={m}>
                    {m < 60 ? m + " мин" : m / 60 + " ч"}
                  </option>
                ))}
              </select>
            </div>
            <div className="row legend">
              <b>● CPU {fmt(latest?.cpu ?? null)}</b>
              <b>● RAM {fmt(latest?.ram ?? null)}</b>
              <b>● Реплики {latest?.replicas ?? "—"}</b>
              <small>Среднее по Pod в % от requests</small>
              {latest?.cpu != null && latest.cpu > c.scaling.high && (
                <span className="warn">CPU выше {c.scaling.high}%</span>
              )}
            </div>
            {!samples.some((s) => s.cpu != null || s.ram != null) && <p>Нет данных CPU и RAM</p>}
            <ResponsiveContainer width="100%" height={215}>
              <AreaChart data={samples}>
                <CartesianGrid vertical={false} strokeDasharray="4 4" />
                <XAxis dataKey="time" tickFormatter={time} minTickGap={35} tickLine={false} />
                <YAxis width={47} unit="%" domain={[0, "auto"]} tickLine={false} />
                <YAxis width={24} yAxisId="r" orientation="right" domain={[0, 4]} allowDecimals={false} />
                <Tooltip labelFormatter={time} />
                {["cpu", "ram", "replicas"].map((key, i) => (
                  <Area
                    key={key}
                    type="stepAfter"
                    dataKey={key}
                    name={["CPU", "RAM", "Реплики"][i]}
                    unit={i < 2 ? "%" : ""}
                    yAxisId={i === 2 ? "r" : 0}
                    stroke={["#5858de", "#14aaa0", "#dc9232"][i]}
                    strokeWidth={2}
                    fill={["#5858de", "#14aaa0", "none"][i]}
                    fillOpacity={0.06}
                    isAnimationActive={false}
                    dot={samples.length < 3}
                  />
                ))}
              </AreaChart>
            </ResponsiveContainer>
          </section>
        )}
        {page !== 2 && (
          <section className="card">
            <div className="between">
              <h2>
                <Clock />
                {page === 5 ? "История операций" : "Последние операции"}
              </h2>
              {page !== 5 ? (
                <button className="light" onClick={() => nav(5)}>
                  Журнал
                  <ChevronRight />
                </button>
              ) : (
                <a href={"/api/events/export" + query}>
                  <Download /> JSON
                </a>
              )}
            </div>
            {page === 5 && (
              <div className="row filters">
                <select aria-label="Тип" value={kind} onChange={(e) => filter(e.target.value)}>
                  <option value="">Все операции</option>
                  {Object.entries(kinds).map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
                <select aria-label="Статус" value={status} onChange={(e) => show(e.target.value)}>
                  <option value="">Все статусы</option>
                  {Object.entries(statuses).map(([v, l]) => (
                    <option key={v} value={v}>
                      {l}
                    </option>
                  ))}
                </select>
                <select aria-label="Период" value={days} onChange={(e) => range(+e.target.value)}>
                  <option value={60}>Час</option>
                  <option value={1440}>Сутки</option>
                  <option value={10080}>Неделя</option>
                </select>
              </div>
            )}
            {!events.length && <p>За выбранный период операций нет</p>}
            {events.slice(0, page === 5 ? undefined : 5).map((e) => (
              <button key={e.id} className="event" onClick={() => select(e.id)}>
                {e.status === "failed" ? (
                  <CircleX className="red" />
                ) : e.status === "success" ? (
                  <CircleCheck className="green" />
                ) : (
                  <Clock />
                )}
                <b>{kinds[e.kind] || e.kind}</b>
                <span>{e.object}</span>
                <small>{e.source === "auto" ? "Авто" : "Вручную"}</small>
                <span>
                  {e.status === "running"
                    ? stages[e.steps.at(-1)?.stage || ""] || statuses.running
                    : statuses[e.status]}
                </span>
                <small>{date(e.time)}</small>
                <ChevronRight />
              </button>
            ))}
          </section>
        )}
        {entry && (
          <div className="overlay" onClick={() => select("")}>
            <section className="card" onClick={(e) => e.stopPropagation()}>
              <div className="between">
                <h2>
                  {kinds[entry.kind]} · {statuses[entry.status]}
                </h2>
                <button className="light" aria-label="Закрыть" onClick={() => select("")}>
                  <X />
                </button>
              </div>
              <p>
                {entry.object} · {date(entry.time)} · Длительность операции {entry.seconds ?? "—"} с<br />
                {entry.reason}
              </p>
              <p className="red">{entry.error}</p>
              <p>{entry.steps.map((s) => time(s.time) + " · " + (stages[s.stage] || s.stage)).join(" → ")}</p>
              {entry.after.verified === true && (
                <p className="ok">Новый Pod готов. PVC, PV, строка и SHA-256 совпадают.</p>
              )}
              <div className="pair">
                {[entry.before, entry.after].map((v, i) => (
                  <div key={i}>
                    <b>{i ? "После" : "До"}</b>
                    <Evidence data={v} />
                  </div>
                ))}
              </div>
            </section>
          </div>
        )}
      </main>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
