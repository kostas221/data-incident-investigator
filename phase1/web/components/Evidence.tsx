import React, { useState } from "react";
import { human, money, url, useLoad } from "../api";
import type { Page, Row } from "../types";
import { Notice } from "./Primitives";

export function Evidence({ id, tab }: { id: string; tab: string }) {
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
