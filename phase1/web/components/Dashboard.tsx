import React, { useState } from "react";
import {
  ArrowDownRight,
  ArrowUpRight,
  Check,
  Play,
  Receipt,
  ShoppingBag,
  Workflow,
} from "lucide-react";
import { api, date, link, money, project, title, useLoad } from "../api";
import type { Incident } from "../types";
import { CompatibilityPanel } from "./CompatibilityPanel";
import { HistoryTable } from "./HistoryTable";
import { Notice } from "./Primitives";

export function Dashboard({ enabled }: { enabled: boolean }) {
  const [paid, setPaid] = useState(false);
  const hybrid = paid && enabled;
  const { value: list, error } = useLoad<Incident[]>("/v1/projects");
  const [index, select] = useState(0);
  const [route, setRoute] = useState("team");
  const [busy, setBusy] = useState(false);
  const [failure, fail] = useState("");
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
  async function start(item: Incident) {
    setBusy(true);
    fail("");
    try {
      const created = await api<{ incident_id: string }>("/v1/incidents", {
        preset: item.preset,
        project_version: item.project_version,
      });
      const r = await api<{ run_id: string }>(
        "/v1/incidents/" + created.incident_id + "/runs",
        route === "timeout"
          ? { route: "team", timeout_worker: "pipeline" }
          : { route, mode: hybrid ? "hybrid" : "offline" },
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
          <div
            className="switcher"
            role="group"
            aria-label="Investigation mode"
          >
            <button
              aria-pressed={!hybrid}
              disabled={busy}
              onClick={() => setPaid(false)}
            >
              Offline
            </button>
            <button
              aria-pressed={hybrid}
              disabled={busy || !enabled}
              onClick={() => {
                setPaid(true);
                setRoute("auto");
              }}
            >
              Live AI
            </button>
          </div>
          {hybrid ? (
            <div className="billing">
              GPT-5.4 mini · Up to 8 calls · $0.06 limit per run. Selected
              evidence is sent to OpenAI.
            </div>
          ) : (
            <div className="billing">
              Local simulation · No API charges
              {!enabled && (
                <details>
                  <summary>Enable Live AI</summary>Restart the API and workers
                  with DII_ENABLE_HYBRID=1 and configure OPENAI_API_KEY in
                  phase1/.env.
                </details>
              )}
            </div>
          )}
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
              {!hybrid && <option value="rules">Rules only</option>}
              {!hybrid && (
                <option value="timeout">
                  Team · Simulate pipeline timeout
                </option>
              )}
            </select>
          </label>
          <p>
            {
              {
                team: hybrid
                  ? "Investigate source and pipeline changes in parallel."
                  : "Run two agents in parallel with one targeted recheck if needed.",
                auto: hybrid
                  ? "Data and Pipeline investigate independently and share evidence on request."
                  : "Choose rules, one agent or a team based on available evidence.",
                single: "One agent checks both sources of change.",
                rules: "Use deterministic attribution only.",
                timeout:
                  "Simulate an unavailable Pipeline worker and inspect the unresolved change.",
              }[route]
            }
          </p>
          <button className="primary" disabled={busy} onClick={() => start(p)}>
            <Play size={16} />
            {busy
              ? "Starting…"
              : hybrid
                ? "Start Live AI run"
                : "Start investigation"}
          </button>
          {failure && <Notice text={failure} />}
        </div>
      </section>
      <CompatibilityPanel />
      <HistoryTable />
    </>
  );
}
