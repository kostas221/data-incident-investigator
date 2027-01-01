import React from "react";
import { ShieldCheck, ShieldAlert } from "lucide-react";
import { useLoad } from "../api";

interface RegistryIssue {
  code: string;
  severity: string;
  message: string;
}

interface RegistryEntry {
  project_id: string;
  preset: string | null;
  case_id: string;
  origin: "builtin" | "registry";
  compatible: boolean;
  metric: string;
  currency: string;
  has_remediation_policy: boolean;
  source_control_available: boolean;
  business_key: string[];
  period_column: string;
  amount_column: string;
  contract: string;
  issues: RegistryIssue[];
}

export function CompatibilityPanel() {
  const { value: entries, error } = useLoad<RegistryEntry[]>("/v1/registry");
  if (error || !entries?.length) return null;
  return (
    <details className="panel" data-testid="compatibility-panel">
      <summary>
        Project compatibility &amp; contracts ({entries.length})
      </summary>
      <div className="evidence-grid">
        {entries.map((entry) => (
          <div key={entry.project_id + ":" + entry.case_id} className="kv">
            <div className="row">
              {entry.compatible ? (
                <ShieldCheck size={15} />
              ) : (
                <ShieldAlert size={15} color="#b44224" />
              )}
              <strong>{entry.project_id}</strong>
              <span className="chip">{entry.origin}</span>
              <span className="chip">
                {entry.compatible ? "Compatible" : "Incompatible"}
              </span>
            </div>
            <p>
              Metric: <code>{entry.metric}</code> ({entry.currency}) · Key:{" "}
              <code>({entry.business_key.join(", ")})</code> · Period:{" "}
              <code>{entry.period_column}</code> · Amount:{" "}
              <code>{entry.amount_column}</code>
            </p>
            <p>
              Contract: <code>{entry.contract}</code> · Remediation:{" "}
              {entry.has_remediation_policy ? "enabled" : "disabled"} · Source
              control:{" "}
              {entry.source_control_available ? "available" : "unavailable"}
            </p>
            {entry.issues.length > 0 && (
              <ul>
                {entry.issues.map((issue, idx) => (
                  <li key={idx}>
                    <code>{issue.code}</code> ({issue.severity}):{" "}
                    {issue.message}
                  </li>
                ))}
              </ul>
            )}
          </div>
        ))}
      </div>
    </details>
  );
}
