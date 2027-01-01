import React, { useEffect, useRef, useState } from "react";
import { GitPullRequest, Radio, RefreshCcw, Square } from "lucide-react";
import {
  active,
  api,
  clock,
  human,
  link,
  project,
  title,
  url,
  useLoad,
} from "../api";
import type { Log, Run } from "../types";
import { Badge, Notice } from "./Primitives";
import { ReportView } from "./ReportView";
import { Review } from "./Review";

import { LiveRun, describe } from "./LiveRun";
const SSE_EVENTS = [
  "llm_reserved",
  "llm_completed",
  "llm_unconfirmed",
  "tool_read",
  "evidence_handoff",
  "checkpoint_saved",
  "checkpoint_restored",
  "abstained_evidence",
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
  "remediation_planned",
  "sql_replayed",
  "sandbox_check",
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
];

const TERMINAL_EVENTS = [
  "complete",
  "failed",
  "partial",
  "abstained",
  "cancelled",
  "ready_for_review",
  "rejected",
  "approved",
  "stale",
];

export function Detail({ id }: { id: string }) {
  const timeline = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const [tick, refresh] = useState(0);
  const [events, log] = useState<Log[]>([]);
  const [busy, setBusy] = useState(false);
  const [failure, fail] = useState("");
  const { value: r, error } = useLoad<Run>(url(id), tick);
  const live = r ? active(r) : true;
  useEffect(() => {
    const list = timeline.current;
    if (list && r && live && follow.current) list.scrollTop = list.scrollHeight;
  }, [events, r, live]);
  useEffect(() => {
    if (r?.state !== "publishing") return;
    const timer = setInterval(() => refresh((t) => t + 1), 4000);
    return () => clearInterval(timer);
  }, [r?.state]);
  useEffect(() => {
    let stopped = false;
    let cursor = 0;
    let source: EventSource | undefined;
    let timer: number;
    function add(e: Log) {
      if (!stopped && e.sequence > cursor) {
        cursor = e.sequence;
        log((xs) =>
          xs.some((row) => row.sequence === e.sequence) ? xs : [...xs, e],
        );
      }
    }
    async function poll() {
      try {
        const p = await api<{
          events: Log[];
          terminal: boolean;
          version?: number;
        }>(url(id) + "/events?poll=true&after=" + cursor);
        if (stopped) return;
        p.events.forEach(add);
        if (p.terminal && cursor >= (p.version ?? 0)) {
          refresh((t) => t + 1);
          return;
        }
      } catch {
        if (stopped) return;
      }
      timer = window.setTimeout(poll, 1200);
    }
    if (!live || !window.EventSource) {
      poll();
    } else {
      source = new EventSource(url(id) + "/events");
      for (const kind of SSE_EVENTS)
        source.addEventListener(kind, (e) => {
          add(JSON.parse((e as MessageEvent).data));
          if (TERMINAL_EVENTS.includes(kind)) {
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
  const hybrid = r.kind === "run" && r.options.mode === "hybrid";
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
          {hybrid && <LiveRun run={r} events={events} />}
          {live && !hybrid && (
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
                r.error === "UncertainCharge"
                  ? "Provider outcome unknown. The cost reservation remains held. Check provider usage for this run before starting a new Live AI investigation."
                  : human(r.state) + " · " + (r.error || "No report was produced.")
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
          <div
            className="eventList"
            ref={timeline}
            onScroll={(e) => {
              const el = e.currentTarget;
              follow.current =
                el.scrollHeight - el.scrollTop - el.clientHeight < 45;
            }}
            tabIndex={0}
            aria-label="Run events"
          >
            {events.map((e) => (
              <div className="event" data-kind={e.kind} key={e.sequence}>
                <i />
                <div>
                  <strong>{describe(e)[0]}</strong>
                  <p>{describe(e)[1]}</p>
                </div>
                <time>{clock(e.occurred_at)}</time>
              </div>
            ))}
          </div>
          {report && !hybrid && (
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
