import { Insights } from "./Insights";
import React, { useState } from "react";
import { ChartNoAxesCombined, Search } from "lucide-react";
import { human, money } from "../api";
import type { Report, Run } from "../types";
import { Evidence } from "./Evidence";
import { Notice } from "./Primitives";

export function ReportView({ r, report }: { r: Run; report: Report }) {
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
      <Insights id={r.id} />
    </>
  );
}
