import React from "react";
import {
  Activity,
  ShieldCheck,
  ArrowRightLeft,
  ShieldAlert,
  Clock3,
} from "lucide-react";
import { human, money } from "../api";
import type { Log, Run } from "../types";

const usd = (micro: number) => "$" + (micro / 1e6).toFixed(6);
const count = (n: number) => n.toLocaleString("en-US");
const tools: Record<string, string> = {
  request_staged_rows: "Data → Pipeline",
  staged_daily: "Staging totals",
  published_daily: "Published totals",
  control: "Source control",
  staged_rows: "Staged rows",
  published_rows: "Published rows",
};
export function describe(e: Log) {
  const p = e.payload;
  switch (e.kind) {
    case "llm_reserved":
      return ["Model request", e.role + " · " + p.model];
    case "llm_completed":
      return [
        "Response received",
        e.role +
          " · " +
          (Number(p.input_tokens || 0) + Number(p.output_tokens || 0)) +
          " tokens · " +
          usd(Number(p.cost_micro_usd)),
      ];
    case "checkpoint_saved":
      return ["Checkpoint saved", p.calls + " calls recorded"];
    case "checkpoint_restored":
      return [
        "Checkpoint restored",
        p.calls + " calls reused · attempt " + p.attempt,
      ];
    case "resumed":
      return ["Worker resumed", "Attempt " + p.attempt];
    case "tool_read":
      return [
        tools[p.tool] || human(String(p.tool)),
        e.role + " · " + p.rows + " rows",
      ];
    case "evidence_handoff":
      return ["Evidence handoff", "Data → Pipeline · " + p.rows + " rows"];
    case "abstained_evidence":
      return ["Verification stopped", "Insufficient or conflicting evidence"];
    case "verified":
      return [
        "Verification passed",
        p.verdict ? "SQL replay · " + p.verdict : "verifier",
      ];
    case "remediation_planned":
      return [
        "Remediation planned",
        human(String(p.change || "join")) + " · " + money(Number(p.cents || 0), true),
      ];
    case "sql_replayed":
      return ["SQL replay verified", count(Number(p.rows || 0)) + " rows checked"];
    case "sandbox_check":
      return [
        "Sandbox " + String(p.stage || "check"),
        money(Number(p.cents || 0)) + " · " + String(p.status || ""),
      ];
    default:
      return [
        human(e.kind),
        [e.role, p.route || (p.axis === e.role ? "" : p.axis), p.status]
          .filter(Boolean)
          .join(" · "),
      ];
  }
}

export function LiveRun({ run, events }: { run: Run; events: Log[] }) {
  const report = run.report,
    h = report?.hybrid;
  const calls = new Map<
    string,
    { input: number; output: number; cost: number }
  >();
  const pending = new Set<string>();
  for (const e of events) {
    const p = e.payload,
      slot = String(p.slot);
    if (e.kind === "llm_reserved") pending.add(slot);
    if (e.kind === "llm_completed") {
      pending.delete(slot);
      calls.set(slot, {
        input: Number(p.input_tokens || 0),
        output: Number(p.output_tokens || 0),
        cost: Number(p.cost_micro_usd),
      });
    }
  }
  for (const c of report?.calls || []) {
    calls.set(c.slot, c);
    pending.delete(c.slot);
  }
  const usage = [...calls.values()];
  const input = usage.reduce((n, c) => n + c.input, 0),
    output = usage.reduce((n, c) => n + c.output, 0);
  const cost =
    report?.budget.settled_micro_usd ?? usage.reduce((n, c) => n + c.cost, 0);
  const limit = report?.budget.limit_micro_usd ?? 60000;
  const checkpoint = events.filter((e) => e.kind === "checkpoint_saved").at(-1);
  const restored = events
    .filter((e) => e.kind === "checkpoint_restored")
    .at(-1);
  const handoffs = events.filter((e) => e.kind === "evidence_handoff");
  const rows = h?.trace.pipeline?.filter((t) => t.from === "data").length;
  const calc = h?.calculation;
  return (
    <>
      <section className="panel telemetry">
        <h3>
          <Activity />
          Live AI{" "}
          <span className="chip">{report?.model || "GPT-5.4 mini"}</span>
        </h3>
        <div className="meters" aria-live="polite">
          <div>
            Model calls<b>{calls.size} / 8</b>
            {pending.size
              ? pending.size + " unconfirmed"
              : calls.size
                ? "Confirmed"
                : "No receipts yet"}
          </div>
          <div>
            Tokens<b>{count(input + output)}</b>
            {count(input)} in · {count(output)} out
          </div>
          <div>
            Estimated cost<b>{usd(cost)}</b>of ${(limit / 1e6).toFixed(2)} limit
          </div>
        </div>
        <progress aria-label="Estimated spending" value={cost} max={limit} />
        <p>
          {restored
            ? "Recovered · " +
              restored.payload.calls +
              " calls reused on attempt " +
              restored.payload.attempt +
              " · "
            : ""}
          {checkpoint
            ? "Last checkpoint · " + checkpoint.payload.calls + " calls"
            : report
              ? "Run stored"
              : ["failed", "cancelled"].includes(run.state)
                ? "No checkpoint recorded"
                : "Waiting for first checkpoint"}
        </p>
        {pending.size > 0 && ["failed", "cancelled"].includes(run.state) && (
          <p className="warn">
            Usage unconfirmed. Check provider billing before starting another
            run.
          </p>
        )}
        <div className="transfer">
          <ArrowRightLeft size={17} />
          {handoffs.length || rows
            ? "Data → Pipeline · Staged rows shared" +
              (handoffs.length
                ? " (" + handoffs[0].payload.rows + " rows)"
                : "")
            : "No evidence handoff recorded"}
        </div>
      </section>
      <section className="panel verification">
        <h3>
          {h?.verified ? (
            <ShieldCheck />
          ) : h || ["failed", "cancelled"].includes(run.state) ? (
            <ShieldAlert color="#b44224" />
          ) : (
            <Clock3 color="#60708a" />
          )}
          Independent verification
        </h3>
        <p>
          {h?.verified
            ? "SQL replay and cited evidence agree · " + human(report!.verdict)
            : h
              ? human(h.reason || "verification failed")
              : ["failed", "cancelled"].includes(run.state)
                ? "Not completed"
                : "Waiting for agent findings"}
        </p>
        {calc && (
          <>
            <div className="meters">
              <div>
                Source
                <b>
                  {calc.source_cents === null
                    ? "Unknown"
                    : money(calc.source_cents, true)}
                </b>
                {human(calc.control_status)} control
              </div>
              <div>
                Pipeline<b>{money(calc.impact_cents, true)}</b>SQL effect
              </div>
              <div>
                Residual<b>{money(calc.residual_cents, true)}</b>Unexplained
              </div>
            </div>
            {h?.issues?.map((issue) => (
              <p key={issue}>{human(issue)}</p>
            ))}
          </>
        )}
        {h && (
          <details>
            <summary>Agent citations</summary>
            {Object.entries(h.trace).map(([role, steps]) => (
              <div key={role}>
                <strong>{role}</strong>
                {steps
                  .filter((t) => t.citations)
                  .map((t, i) => (
                    <p key={i}>
                      {t.citations
                        ?.map((name) => tools[name] || human(name))
                        .join(" · ")}
                    </p>
                  ))}
              </div>
            ))}
          </details>
        )}
      </section>
    </>
  );
}
