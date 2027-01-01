import React from "react";
import { Download, ScanSearch } from "lucide-react";
import { url, human, useLoad } from "../api";

type InsightsData = {
  exports?: string[];
  summary: {
    total_rows: number;
    population_rows?: number;
    failing_rows: number;
    predicates: {
      column: string;
      operator: string;
      value: string;
      precision: number;
      recall: number;
    }[];
    hints: { code: string; action: string; evidence: string }[];
  };
  join: {
    safe: boolean;
    status: string;
    right_key_columns: string[];
    duplicate_key_groups: number;
    left_null_key_rows: number;
    right_null_key_rows: number;
    extra_rows?: number;
    lost_rows?: number;
    unmatched_left_rows?: number;
    explanation: string;
  };
};
const percent = (f: number) => Math.round(f * 100) + "%";

export function Insights({ id }: { id: string }) {
  const { value, error } = useLoad<InsightsData>(url(id) + "/insights");
  if (!value)
    return (
      <section className="panel">
        <p>{error || "Loading diagnostic evidence…"}</p>
      </section>
    );
  const { summary, join } = value;
  return (
    <section className="panel insights">
      <h3>
        <ScanSearch />
        Causal summary
      </h3>
      <h2>
        {summary.failing_rows} of {summary.total_rows} source rows affected
      </h2>
      {summary.population_rows != null && summary.population_rows > summary.total_rows && (
        <p>Summary covers the first {summary.total_rows} of {summary.population_rows} rows in the selected order.</p>
      )}
      <p>
        These patterns describe the failing rows. They do not prove causation.
      </p>
      {summary.predicates.length > 0 && (
        <div className="scroll">
          <table>
            <thead>
              <tr>
                <th>Pattern</th>
                <th title="Affected share of matching rows">Precision</th>
                <th title="Share of affected rows covered">Recall</th>
              </tr>
            </thead>
            <tbody>
              {summary.predicates.map((p, i) => (
                <tr key={i}>
                  <td>
                    <code>
                      {p.column} {p.operator}{" "}
                      {p.operator === "IS NULL" ? "" : p.value}
                    </code>
                  </td>
                  <td>{percent(p.precision)}</td>
                  <td>{percent(p.recall)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h4>Join safety proof · deployed SQL</h4>
      <strong className={join.safe ? "" : "warn"}>{human(join.status)}</strong>
      <p>{join.explanation}</p>
      {join.status !== "unknown" && <p>
        {join.duplicate_key_groups} duplicate key groups ·{" "}
        {join.left_null_key_rows} left and {join.right_null_key_rows} right null
        keys
      </p>}
      {join.extra_rows != null && (
        <p>{join.extra_rows} extra rows · {join.lost_rows} lost rows · {join.unmatched_left_rows} unmatched left rows</p>
      )}
      {join.status === "unknown" && <p>Patch generation requires manual review for this SQL.</p>}
      {summary.hints.map((h) => (
        <div className="hint" key={h.code}>
          <strong>QR hint · {human(h.code)}</strong>
          <p>{h.action}</p>
          <p>{h.evidence}</p>
        </div>
      ))}
      <div className="downloads">
        <a download href={url(id) + "/exports/odcs"}>
          <Download size={15} />
          ODCS · YAML
        </a>
        {(!value.exports || value.exports.includes("openlineage")) && <a download href={url(id) + "/exports/openlineage"}>
          <Download size={15} />
          OpenLineage · JSON
        </a>}
      </div>
    </section>
  );
}
