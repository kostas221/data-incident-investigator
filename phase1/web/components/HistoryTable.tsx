import React, { useEffect, useState } from "react";
import { ArrowRight, ChevronRight } from "lucide-react";
import { clock, date, link, title, useLoad } from "../api";
import type { Run } from "../types";
import { Badge, Notice } from "./Primitives";

export function HistoryTable({ full = false }: { full?: boolean }) {
  const [offset, setOffset] = useState(0);
  const [tick, refresh] = useState(0);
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
                  <td>
                    {r.kind === "run"
                      ? r.options.mode === "hybrid"
                        ? "Live AI"
                        : "Offline"
                      : r.kind}
                  </td>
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
