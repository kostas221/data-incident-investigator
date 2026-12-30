import React, { useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import {
  Activity,
  Layers3,
  History,
  GitPullRequest,
  BookOpen,
  ShoppingBag,
  Receipt,
  ArrowRight,
  ArrowDownRight,
  ArrowUpRight,
  Database,
  Workflow,
  CodeXml,
  ChevronRight,
  ChartNoAxesCombined,
  Play,
  Square,
  RefreshCcw,
  Download,
  Check,
  X,
  Search,
  ShieldCheck,
  Clock3,
  Radio,
  FileCode2,
  ExternalLink,
} from "lucide-react";
import "./style.css";

type Incident = {
  preset: string;
  project_id: string;
  case_id: string;
  metric: string;
  project_version: string;
  baseline_period: string;
  current_period: string;
  baseline_cents: number;
  observed_cents: number;
};
type Report = {
  verdict: string;
  affected_keys_count: number;
  row_reasons?: Record<string, number>;
  residual_cents: number;
  decision: { route: string };
  budget: { settled_micro_usd: number; committed_tokens: number };
  attribution?: Record<string, number>;
  accepted_effects: { kind: string; cents: number }[];
  unresolved: string[];
};
type Validation = { singular: { status: string }; unit: { status: string } };
type Proposal = {
  id: string;
  sql_diff: string;
  ast_diff?: { node: string; before: string; after: string };
  tests: Record<string, string>;
  predicted_change_cents: number;
  reason: string;
  expires_at: string;
  base_sha: string;
  patch_hash: string;
  test_hash: string;
  evidence_refs: { snapshot: string };
  red_green_results: {
    red: Validation;
    green: Validation;
    checks: { stage: string; cents: number; status: string }[];
    full_rows_verified: number;
    mutations: Record<string, { status: string }>;
  };
};
type Run = {
  id: string;
  incident: Incident;
  kind: string;
  state: string;
  options: { route: string };
  created_at: string;
  finished_at?: string;
  started_at?: string;
  parent_run_id?: string;
  report?: Report;
  proposal?: Proposal;
  decision?: { actor: string; timestamp: string };
  destination?: { repository: string; base_sha: string; reviewer: string };
  configured_hash?: string;
  destination_hash?: string;
  publication?: {
    repository: string;
    branch: string;
    pr_url?: string;
    attempts: number;
    error?: string;
  };
  error?: string;
  allowed_actions: string[];
};
type Log = {
  sequence: number;
  kind: string;
  role: string;
  occurred_at: string;
  payload: Record<string, string>;
};
type Row = {
  key: string[];
  expected_count: number;
  observed_count: number;
  reason: string;
  current_delta_cents: number | null;
};
type Page<T> = {
  rows: T[];
  snapshot_hash: string;
  row_count: number;
  sql?: { before: string; after: string };
};
const human = (s: string) => s.replaceAll("_", " ");
const money = (n: number, signed = false) =>
  new Intl.NumberFormat("en-IE", {
    style: "currency",
    currency: "EUR",
    minimumFractionDigits: n % 100 ? 2 : 0,
    signDisplay: signed ? "exceptZero" : "auto",
  }).format(n / 100);
const date = (s: string) =>
  new Date(s).toLocaleDateString("en-GB", {
    day: "numeric",
    month: "short",
    year: "numeric",
    timeZone: "UTC",
  });
const clock = (s: string) => new Date(s).toLocaleTimeString("en-GB");
const title = (p: Incident) =>
  human(p.metric)
    .replace(" cents", "")
    .replace(/^./, (x) => x.toUpperCase());
const project = (p: Incident) => (p.preset === "shop" ? "Shop" : "Invoices");
const active = (r: Run) => ["queued", "running"].includes(r.state);
const link = (id: string) => "#run/" + id;
const url = (id: string) => "/v1/runs/" + id;
const key = () => crypto.randomUUID();
async function api<T>(path: string, body?: object, id = key()): Promise<T> {
  const res = await fetch(
    path,
    body
      ? {
          method: "POST",
          headers: {
            "Content-Type": "application/json",
            "Idempotency-Key": id,
          },
          body: JSON.stringify(body),
        }
      : { cache: "no-store" },
  );
  const data = await res.json();
  if (!res.ok)
    throw Error(
      typeof data.detail === "string"
        ? data.detail
        : "Request failed (" + res.status + ")",
    );
  return data;
}
function useLoad<T>(path: string, tick = 0) {
  const [state, set] = useState<{ path: string; value?: T; error?: string }>({
    path: "",
  });
  useEffect(() => {
    let ignore = false;
    if (path)
      api<T>(path)
        .then((value) => {
          if (!ignore) set({ path, value });
        })
        .catch((e) => {
          if (!ignore) set({ path, error: e.message });
        });
    return () => {
      ignore = true;
    };
  }, [path, tick]);
  return state.path === path ? state : { path };
}
function Badge({ state }: { state: string }) {
  return <span className={"badge " + state}>{human(state)}</span>;
}
function Notice({ text }: { text?: string }) {
  return (
    <div className="notice" role="status">
      {text || "Loading…"}
    </div>
  );
}
function App() {
  const [hash, setHash] = useState(location.hash);
  useEffect(() => {
    const move = () => {
      setHash(location.hash);
      window.scrollTo(0, 0);
    };
    window.addEventListener("hashchange", move);
    return () => window.removeEventListener("hashchange", move);
  }, []);
  const [page, id] = hash.slice(1).split("/");
  const health = useLoad<{ backend: string; workers: number }>("/health");
  const name =
    page === "run"
      ? "Investigation"
      : page === "history"
        ? "Run history"
        : "Incidents";
  return (
    <>
      <aside>
        <a className="brand" href="#home">
          <span>
            <Activity size={24} />
          </span>
          Investigator
        </a>
        <nav>
          <small>Workspace</small>
          {[
            ["home", "Incidents", Layers3],
            ["history", "Run history", History],
          ].map(([path, label, Icon]) => (
            <a
              key={String(path)}
              href={"#" + path}
              className={(page || "home") === path ? "selected" : ""}
            >
              <Icon size={18} />
              {String(label)}
            </a>
          ))}
          <a href="/docs" target="_blank" rel="noreferrer">
            <BookOpen size={18} />
            API docs <ExternalLink size={13} />
          </a>
        </nav>
        <div className="infra">
          <Database size={17} />
          <div>
            {health.value?.backend.toUpperCase() || "Local API"}
            <p>
              {health.value
                ? health.value.workers +
                  (health.value.workers === 1
                    ? " local worker"
                    : " local workers")
                : health.error || "Connecting"}
            </p>
          </div>
        </div>
      </aside>
      <main>
        <header>
          <span>Workspace</span>
          <ChevronRight size={14} />
          {name}
          <span className="mode">
            <i /> Offline simulation
          </span>
        </header>
        <article>
          {page === "run" && id ? (
            <Detail key={id} id={id} />
          ) : page === "history" ? (
            <HistoryTable full />
          ) : (
            <Dashboard />
          )}
        </article>
      </main>
    </>
  );
}
function Dashboard() {
  const { value: list, error } = useLoad<Incident[]>("/v1/projects");
  const [index, select] = useState(0),
    [route, setRoute] = useState("team"),
    [busy, setBusy] = useState(false),
    [failure, fail] = useState("");
  const p = list?.[index];
  if (!p)
    return (
      <Notice
        text={
          error || (list ? "No registered incidents." : "Loading projects…")
        }
      />
    );
  const delta = p.observed_cents - p.baseline_cents;
  async function start(p: Incident) {
    setBusy(true);
    fail("");
    try {
      const item = await api<{ incident_id: string }>("/v1/incidents", {
        preset: p.preset,
        project_version: p.project_version,
      });
      const r = await api<{ run_id: string }>(
        "/v1/incidents/" + item.incident_id + "/runs",
        route === "timeout"
          ? { route: "team", timeout_worker: "pipeline" }
          : { route },
      );
      location.hash = link(r.run_id);
    } catch (e) {
      fail(String(e));
      setBusy(false);
    }
  }
  return (
    <>
      <h1>Incidents</h1>
      <p>
        Choose a recorded alert and investigate the change using local data.
      </p>
      <div className="cards">
        {list?.map((q, i) => (
          <button
            disabled={busy}
            key={q.preset}
            className={"project " + (index === i ? "chosen" : "")}
            onClick={() => select(i)}
            aria-pressed={i === index}
          >
            <span className="icon">{i ? <Receipt /> : <ShoppingBag />}</span>
            <div>
              <strong>{project(q)}</strong>
              <p>{title(q)}</p>
            </div>
            <span className="radio">{i === index && <Check size={14} />}</span>
          </button>
        ))}
      </div>
      <section className="setup">
        <div>
          <div className="row">
            <small>{p.case_id}</small>
            <span className="chip">Recorded alert</span>
          </div>
          <h2>{title(p)}</h2>
          <div className="row">
            <b className="amount">{money(p.observed_cents)}</b>
            <span className="delta">
              {delta < 0 ? <ArrowDownRight /> : <ArrowUpRight />}
              {(Math.abs(delta / p.baseline_cents) * 100).toFixed(1)}%
            </span>
          </div>
          <p>{money(delta, true)} from baseline</p>
          {[p.baseline_cents, p.observed_cents].map((n, i) => (
            <div key={i} className="barrow">
              <span>{date(i ? p.current_period : p.baseline_period)}</span>
              <div className="track">
                <div
                  style={{
                    width:
                      (100 * n) / Math.max(p.observed_cents, p.baseline_cents) +
                      "%",
                  }}
                />
              </div>
              <b>{money(n)}</b>
            </div>
          ))}
        </div>
        <div className="config">
          <h3>
            <Workflow /> Investigation
          </h3>
          <label>
            Agent routing
            <select
              disabled={busy}
              value={route}
              onChange={(e) => setRoute(e.target.value)}
            >
              <option value="team">Team · Data + Pipeline</option>
              <option value="auto">Auto · Rule-first</option>
              <option value="single">Single agent</option>
              <option value="rules">Rules only</option>
              <option value="timeout">Team · Simulate pipeline timeout</option>
            </select>
          </label>
          <p>
            {
              {
                team: "Run two agents in parallel with one targeted recheck if needed.",
                auto: "Let the router choose rules or a single agent.",
                single: "One agent checks both sources of change.",
                rules: "Use deterministic attribution only.",
                timeout:
                  "Simulate an unavailable Pipeline worker and inspect the unresolved change.",
              }[route]
            }
          </p>
          <button className="primary" disabled={busy} onClick={() => start(p)}>
            <Play size={16} />
            {busy ? "Starting…" : "Start investigation"}
          </button>
          {failure && <Notice text={failure} />}
        </div>
      </section>
      <HistoryTable />
    </>
  );
}
function HistoryTable({ full = false }: { full?: boolean }) {
  const [offset, setOffset] = useState(0),
    [tick, refresh] = useState(0);
  const size = full ? 15 : 5;
  const { value: rows, error } = useLoad<Run[]>(
    "/v1/runs?limit=" + (size + 1) + "&offset=" + offset,
    tick,
  );
  useEffect(() => {
    const id = setInterval(() => refresh((t) => t + 1), 5000);
    return () => clearInterval(id);
  }, []);
  return (
    <>
      <div className="row spread">
        {full ? <h1>Run history</h1> : <h2>Recent activity</h2>}
        {full ? (
          <a className="btn" href="#home">
            New investigation
          </a>
        ) : (
          <a href="#history">
            View all <ArrowRight size={15} />
          </a>
        )}
      </div>
      <section className="scroll">
        {!rows?.length ? (
          <Notice
            text={
              error ||
              (rows
                ? "No runs yet. Start an investigation to see its timeline here."
                : undefined)
            }
          />
        ) : (
          <table>
            <thead>
              <tr>
                {[
                  "Incident",
                  "Type",
                  "Route",
                  "Started",
                  "Duration",
                  "Status",
                  "",
                ].map((n) => (
                  <th key={n}>{n}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.slice(0, size).map((r) => (
                <tr key={r.id} onClick={() => (location.hash = link(r.id))}>
                  <td>
                    <a href={link(r.id)}>{title(r.incident)}</a>
                    <p>
                      {r.incident.case_id} · {r.id.slice(0, 7)}
                    </p>
                  </td>
                  <td>{r.kind}</td>
                  <td>{r.kind === "run" ? r.options.route : "—"}</td>
                  <td>
                    {date(r.created_at)}
                    <p>{clock(r.created_at)}</p>
                  </td>
                  <td>
                    {r.finished_at && r.started_at
                      ? (
                          (Date.parse(r.finished_at) -
                            Date.parse(r.started_at)) /
                          1000
                        ).toFixed(2) + "s"
                      : "—"}
                  </td>
                  <td>
                    <Badge state={r.state} />
                  </td>
                  <td>
                    <ChevronRight size={16} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
      {full && (
        <div className="row">
          <button disabled={!offset} onClick={() => setOffset(offset - size)}>
            Previous
          </button>
          <button
            disabled={!rows || rows.length <= size}
            onClick={() => setOffset(offset + size)}
          >
            Next
          </button>
        </div>
      )}
    </>
  );
}
function Detail({ id }: { id: string }) {
  const [tick, refresh] = useState(0),
    [events, log] = useState<Log[]>([]),
    [busy, setBusy] = useState(false),
    [failure, fail] = useState("");
  const { value: r, error } = useLoad<Run>(url(id), tick);
  const live = r ? active(r) : true;
  useEffect(() => {
    if (r?.state !== "publishing") return;
    const timer = setInterval(() => refresh((t) => t + 1), 4000);
    return () => clearInterval(timer);
  }, [r?.state]);
  useEffect(() => {
    let stopped = false,
      cursor = 0,
      source: EventSource | undefined,
      timer: number;
    function add(e: Log) {
      if (!stopped && e.sequence > cursor) {
        cursor = e.sequence;
        log((xs) => [...xs, e]);
      }
    }
    async function poll() {
      try {
        const p = await api<{ events: Log[]; terminal: boolean }>(
          url(id) + "/events?poll=true&after=" + cursor,
        );
        if (stopped) return;
        p.events.forEach(add);
        if (p.terminal) {
          refresh((t) => t + 1);
          return;
        }
      } catch {
        if (stopped) return;
      }
      timer = window.setTimeout(poll, 1200);
    }
    if (!live || !window.EventSource) {
      log([]);
      poll();
    } else {
      source = new EventSource(url(id) + "/events");
      for (const kind of [
        "queued",
        "running",
        "resumed",
        "collecting",
        "routed",
        "worker_started",
        "worker_finished",
        "recheck",
        "verified",
        "validating",
        "replayed",
        "complete",
        "failed",
        "partial",
        "abstained",
        "cancelled",
        "ready_for_review",
        "rejected",
        "approved",
        "stale",
      ])
        source.addEventListener(kind, (e) => {
          add(JSON.parse((e as MessageEvent).data));
          if (
            [
              "complete",
              "failed",
              "partial",
              "abstained",
              "cancelled",
              "ready_for_review",
              "rejected",
              "approved",
              "stale",
            ].includes(kind)
          ) {
            source?.close();
            refresh((t) => t + 1);
          }
        });
      source.onerror = () => {
        source?.close();
        poll();
      };
    }
    return () => {
      stopped = true;
      source?.close();
      clearTimeout(timer);
    };
  }, [
    id,
    live,
    r?.decision?.timestamp,
    r?.state,
    r?.publication?.attempts,
    r?.publication?.error,
  ]);
  async function action(path: string, body = {}) {
    setBusy(true);
    fail("");
    try {
      const out = await api<{ run_id?: string; proposal_id?: string }>(
        path,
        body,
      );
      const next = out.run_id || out.proposal_id;
      if (next) location.hash = link(next);
    } catch (e) {
      fail(String(e));
    } finally {
      refresh((t) => t + 1);
      setBusy(false);
    }
  }
  if (!r) return <Notice text={error} />;
  const report = r.report;
  return (
    <>
      <div className="row spread">
        <a href={r.parent_run_id ? link(r.parent_run_id) : "#home"}>
          ← {r.parent_run_id ? "Original run" : "Incidents"}
        </a>
        <Badge state={r.state} />
      </div>
      <h1>{r.kind === "proposal" ? "Review correction" : title(r.incident)}</h1>
      <p>
        {project(r.incident)} · {r.incident.case_id} · {r.id.slice(0, 8)} ·{" "}
        {r.kind === "replay"
          ? "Stored replay"
          : r.kind === "proposal"
            ? "dbt validation"
            : (report?.decision.route || r.options.route) + " routing"}
      </p>
      <div className="row actions">
        {r.allowed_actions.map((a) => (
          <button
            key={a}
            className={a === "proposals" ? "primary" : ""}
            disabled={busy}
            onClick={() => action(url(id) + "/" + a)}
          >
            {a === "cancel" ? (
              <Square />
            ) : a === "replay" ? (
              <RefreshCcw />
            ) : (
              <GitPullRequest />
            )}
            {
              {
                cancel: "Cancel",
                replay: "Replay",
                proposals: "Validate correction",
              }[a]
            }
          </button>
        ))}
      </div>
      {failure && <Notice text={failure} />}
      <div className="details">
        <div>
          {live && (
            <section className="panel">
              <h3>
                <RefreshCcw className="spin" />
                {r.kind === "proposal"
                  ? "Validating SQL and running dbt tests…"
                  : "Investigating change…"}
              </h3>
              <p>
                Safe to leave this page. The job continues in the background.
              </p>
            </section>
          )}
          {!live && !report && !r.proposal && (
            <Notice
              text={
                human(r.state) + " · " + (r.error || "No report was produced.")
              }
            />
          )}
          {report && <ReportView r={r} report={report} />}
          {r.proposal && (
            <Review
              run={r}
              p={r.proposal}
              busy={busy}
              publish={() =>
                action("/v1/proposals/" + id + "/draft-pr", {
                  proposal_hash: r.proposal?.id,
                  destination_hash: r.destination_hash,
                })
              }
              decide={(body) =>
                action("/v1/proposals/" + id + "/decisions", body)
              }
            />
          )}
        </div>
        <section className="panel timeline">
          <h3>
            <Radio /> {live ? "Live timeline" : "Timeline"}
          </h3>
          {events.map((e) => (
            <div className="event" key={e.sequence}>
              <i />
              <div>
                <strong>{human(e.kind)}</strong>
                <p>
                  {e.role}{" "}
                  {e.payload.route ||
                    (e.payload.axis === e.role ? "" : e.payload.axis)}{" "}
                  {e.payload.status}
                </p>
              </div>
              <time>{clock(e.occurred_at)}</time>
            </div>
          ))}
          {report && (
            <p>
              {r.kind === "replay"
                ? "Stored replay · no new calls"
                : "Offline simulation · no billed usage"}
            </p>
          )}
          {r.decision && (
            <p>
              {r.state} by {r.decision.actor} · {clock(r.decision.timestamp)}
            </p>
          )}
        </section>
      </div>
    </>
  );
}
function ReportView({ r, report }: { r: Run; report: Report }) {
  const [tab, set] = useState("Keys");
  const a = report.attribution;
  const full = r.state === "complete";
  return (
    <>
      <section className="panel">
        <h3>
          <ChartNoAxesCombined /> Change attribution
        </h3>
        <h2>
          {money(r.incident.observed_cents - r.incident.baseline_cents, true)}{" "}
          across {report.affected_keys_count} affected keys
        </h2>
        {full ? (
          <p>
            {report.accepted_effects
              .map(
                (e) =>
                  (e.kind === "source_change"
                    ? "Source change"
                    : "SQL version effect") +
                  " " +
                  money(e.cents, true),
              )
              .join(" · ") || "No verified metric change."}
            {Object.entries(report.row_reasons ?? {}).map(([reason, n]) => (
              <span key={reason}>
                {" "}
                · {n}{" "}
                {reason === "missing_key"
                  ? "missing keys"
                  : reason === "fanout"
                    ? "duplicated keys"
                    : human(reason)}
              </span>
            ))}
          </p>
        ) : (
          <Notice
            text={
              report.accepted_effects
                .map((e) => human(e.kind) + " " + money(e.cents, true))
                .join(", ") +
              " · Unresolved " +
              money(report.residual_cents) +
              " · " +
              report.unresolved.join(", ") +
              ". Correction disabled until verification is complete."
            }
          />
        )}
        {a && full && (
          <>
            <div className="effects">
              {[
                ["Data", a.input_shift_under_old_sql_cents, "Source"],
                ["Code", a.code_effect_on_baseline_cents, "SQL"],
                ["Interaction", a.interaction_cents, "Keys"],
              ].map(([label, n, t]) => (
                <button key={label} onClick={() => set(String(t))}>
                  {label}
                  <b>{money(Number(n), true)}</b>
                </button>
              ))}
            </div>
            <p>
              Data uses the previous SQL. Code uses baseline data. Interaction
              measures how the SQL effect changed on current data.
            </p>
          </>
        )}
      </section>
      <section className="panel">
        <h3>
          <Search /> Evidence explorer
        </h3>
        <div className="tabs">
          {["Keys", "Source", "SQL"].map((t) => (
            <button key={t} aria-pressed={tab === t} onClick={() => set(t)}>
              {t}
            </button>
          ))}
        </div>
        <Evidence id={r.id} tab={tab} key={tab} />
      </section>
    </>
  );
}
function Evidence({ id, tab }: { id: string; tab: string }) {
  const [offset, set] = useState(0);
  const base = url(id) + "/evidence/";
  const rows = useLoad<Page<Row>>(
    tab === "Keys" ? base + "affected_keys?limit=8&offset=" + offset : "",
  );
  const source = useLoad<Page<number[]>>(
    tab === "Source" ? base + "source_control" : "",
  );
  const sql = useLoad<Page<Record<string, number>>>(
    tab === "SQL" ? base + "version_comparison" : "",
  );
  const data = rows.value || source.value || sql.value;
  if (!data) return <Notice text={rows.error || source.error || sql.error} />;
  const m = sql.value?.rows[0];
  return (
    <>
      <div className="scroll">
        {rows.value && (
          <>
            <table>
              <thead>
                <tr>
                  <th>Business key</th>
                  <th>Expected → actual</th>
                  <th>Reason</th>
                  <th>Change</th>
                </tr>
              </thead>
              <tbody>
                {rows.value.rows.map((row) => (
                  <tr key={JSON.stringify(row.key)}>
                    <td>
                      <code>{row.key.join(" / ")}</code>
                    </td>
                    <td>
                      {row.expected_count} → {row.observed_count}
                    </td>
                    <td>{human(row.reason)}</td>
                    <td>
                      {row.current_delta_cents === null
                        ? "Unknown"
                        : money(row.current_delta_cents, true)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
            <div className="row spread">
              <button disabled={!offset} onClick={() => set(offset - 8)}>
                Previous
              </button>
              {offset + 1}–{Math.min(offset + 8, data.row_count)} of{" "}
              {data.row_count}
              <button
                disabled={offset + 8 >= data.row_count}
                onClick={() => set(offset + 8)}
              >
                Next
              </button>
            </div>
          </>
        )}
        {source.value && (
          <table>
            <thead>
              <tr>
                <th>Source control</th>
                <th>Amount</th>
              </tr>
            </thead>
            <tbody>
              {source.value.rows[0]?.map((n, i) => (
                <tr key={i}>
                  <td>{i ? "Current" : "Baseline"}</td>
                  <td>{money(n)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {m && (
          <>
            <table>
              <thead>
                <tr>
                  <th>SQL version</th>
                  <th>Baseline</th>
                  <th>Current</th>
                </tr>
              </thead>
              <tbody>
                {["old", "new"].map((k) => (
                  <tr key={k}>
                    <td>{k}</td>
                    <td>{money(m[k + "_on_baseline_cents"])}</td>
                    <td>{money(m[k + "_on_current_cents"])}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            {Object.entries(sql.value?.sql || {}).map(([k, v]) => (
              <div key={k}>
                <h4>{k} deployment</h4>
                <pre>{v}</pre>
              </div>
            ))}
          </>
        )}
      </div>
      <p>
        Snapshot{" "}
        <code title={data.snapshot_hash}>
          {data.snapshot_hash.slice(0, 16)}
        </code>
      </p>
    </>
  );
}
function Review({
  run,
  p,
  busy,
  decide,
  publish,
}: {
  run: Run;
  p: Proposal;
  busy: boolean;
  decide: (body: object) => void;
  publish: () => void;
}) {
  const [actor, set] = useState(""),
    [choice, choose] = useState("");
  const v = p.red_green_results;
  const stale = run.state === "stale" || Date.parse(p.expires_at) <= Date.now();
  return (
    <>
      <section className="panel">
        <h3>
          <CodeXml /> SQL diff
        </h3>
        <p>
          Expected change {money(p.predicted_change_cents, true)} ·{" "}
          {human(p.reason)}
        </p>
        <pre>
          {p.sql_diff
            .trimEnd()
            .split("\n")
            .map((line, i) => (
              <span
                className={
                  line.startsWith("+")
                    ? "plus"
                    : line.startsWith("-")
                      ? "minus"
                      : ""
                }
                key={i}
              >
                {line || " "}
              </span>
            ))}
        </pre>
        {p.ast_diff && (
          <>
            <h4>AST · {p.ast_diff.node}</h4>
            <pre>
              <span className="minus">{p.ast_diff.before}</span>
              <span className="plus">{p.ast_diff.after}</span>
            </pre>
          </>
        )}
        <details>
          <summary>Validation inputs and hashes</summary>
          <pre>
            {JSON.stringify(
              {
                snapshot: p.evidence_refs.snapshot,
                base: p.base_sha,
                patch: p.patch_hash,
                tests: p.test_hash,
                proposal: p.id,
              },
              null,
              2,
            )}
          </pre>
        </details>
      </section>
      <section className="panel">
        <h3>
          <ShieldCheck /> dbt validation
        </h3>
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Stage</th>
                <th>Metric</th>
                <th>Singular</th>
                <th>Unit</th>
              </tr>
            </thead>
            <tbody>
              {v.checks.map((c) => {
                const test = c.stage === "green" ? v.green : v.red;
                return (
                  <tr key={c.stage}>
                    <td>{c.stage}</td>
                    <td>{money(c.cents)}</td>
                    <td>
                      <Badge state={test.singular.status} />
                    </td>
                    <td>
                      <Badge state={test.unit.status} />
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
        <p>
          {v.full_rows_verified} rows verified. The test detected both
          offsetting amounts and a null date. Validation covers the local
          fixture only.
        </p>
        {Object.entries(p.tests).map(([k, v]) => (
          <details key={k}>
            <summary>
              <FileCode2 size={16} /> {k}
            </summary>
            <pre>{v}</pre>
            <a
              download={k.split("/").pop()}
              href={"data:text/plain;charset=utf-8," + encodeURIComponent(v)}
            >
              <Download size={15} />
              Download {k.endsWith(".sql") ? "singular test" : "unit test"}
            </a>
          </details>
        ))}
      </section>
      <section className="panel">
        <h3>
          <GitPullRequest /> Reviewer decision
        </h3>
        {stale ? (
          <Notice text="Validation expired or changed. Return to the original run and validate again." />
        ) : run.decision ? (
          <>
            <p>
              {run.state === "rejected" ? "Rejected" : "Approved"} by{" "}
              {run.decision.actor} ·{" "}
              {new Date(run.decision.timestamp).toLocaleString()}
            </p>
            {["approved", "publishing", "published"].includes(run.state) && (
              <>
                <h4>Git export</h4>
                <p>
                  Apply the patch with git am on the broken incident base.
                  Includes the SQL model and both dbt tests.
                </p>
                <div className="row actions">
                  <a
                    className="btn"
                    href={"/v1/proposals/" + run.id + "/patch"}
                    download
                  >
                    <Download size={16} />
                    Download Git patch
                  </a>
                  <a
                    href={"/v1/proposals/" + run.id + "/patch?format=base"}
                    download
                  >
                    Incident base ZIP
                  </a>
                  <a
                    href={"/v1/proposals/" + run.id + "/patch?format=diff"}
                    download
                  >
                    Download approved diff
                  </a>
                </div>
                <h4>GitHub draft</h4>
                {run.publication ? (
                  <>
                    <p>
                      {run.publication.repository} ·{" "}
                      <code>{run.publication.branch}</code>
                    </p>
                    <p>
                      Request ID <code>{run.id}</code>
                    </p>
                    {run.publication.pr_url ? (
                      <a
                        href={run.publication.pr_url}
                        target="_blank"
                        rel="noreferrer"
                      >
                        Open draft PR <ExternalLink size={16} />
                      </a>
                    ) : (
                      <p>
                        {run.publication.error
                          ? "Publisher stopped. Retry from the trusted terminal."
                          : "Waiting for the separate publisher to confirm this request."}{" "}
                        Attempts: {run.publication.attempts}
                      </p>
                    )}
                  </>
                ) : run.destination_hash && run.destination ? (
                  <>
                    <p>
                      {run.destination.repository} · main @{" "}
                      {run.destination.base_sha.slice(0, 12)}
                    </p>
                    {choice === "draft" ? (
                      <div className="row actions">
                        <button onClick={() => choose("")}>Back</button>
                        <button
                          disabled={busy}
                          className="primary"
                          onClick={publish}
                        >
                          Confirm draft request
                        </button>
                      </div>
                    ) : (
                      <button onClick={() => choose("draft")}>
                        Request draft PR
                      </button>
                    )}
                  </>
                ) : (
                  <p>
                    Local export only. No authorized demo destination is bound
                    to this review.
                  </p>
                )}
              </>
            )}
          </>
        ) : (
          run.state === "ready_for_review" && (
            <>
              {run.destination && (
                <p>
                  Optional draft target: {run.destination.repository} · main @{" "}
                  <code>{run.destination.base_sha}</code>. Publication requires
                  a separate request.
                </p>
              )}
              <label>
                Reviewer name
                <input
                  value={actor}
                  maxLength={80}
                  onChange={(e) => {
                    set(e.target.value);
                    choose("");
                  }}
                  placeholder="Enter your name"
                />
              </label>
              <p>
                Enter a name to record a local decision. Approval does not apply
                or publish SQL.
              </p>
              {choice ? (
                <>
                  <p>
                    Confirm {choice === "approve" ? "approval" : "rejection"} of
                    proposal <code>{p.id.slice(0, 16)}</code>?
                  </p>
                  <div className="row">
                    <button disabled={busy} onClick={() => choose("")}>
                      Back
                    </button>
                    <button
                      className="primary"
                      disabled={busy || !actor.trim()}
                      onClick={() =>
                        decide({
                          actor: actor.trim(),
                          proposal_hash: p.id,
                          destination_hash:
                            choice === "approve"
                              ? run.configured_hash
                              : undefined,
                          decision: choice,
                        })
                      }
                    >
                      Confirm {choice === "approve" ? "approval" : "rejection"}
                    </button>
                  </div>
                </>
              ) : (
                <div className="row">
                  <button
                    disabled={busy || !actor.trim()}
                    onClick={() => choose("reject")}
                  >
                    <X />
                    Reject
                  </button>
                  <button
                    className="primary"
                    disabled={busy || !actor.trim()}
                    onClick={() => choose("approve")}
                  >
                    <Check />
                    Approve correction
                  </button>
                </div>
              )}
            </>
          )
        )}
      </section>
    </>
  );
}
createRoot(document.getElementById("root")!).render(<App />);
