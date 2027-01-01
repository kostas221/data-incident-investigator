import React, { useState } from "react";
import {
  Check,
  CodeXml,
  Download,
  ExternalLink,
  FileCode2,
  GitPullRequest,
  ShieldCheck,
  X,
} from "lucide-react";
import { human, money } from "../api";
import type { Proposal, Run } from "../types";
import { Badge, Notice } from "./Primitives";

export function Review({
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
  const [actor, set] = useState("");
  const [choice, choose] = useState("");
  const v = p.red_green_results;
  const stale = run.state === "stale" || Date.parse(p.expires_at) <= Date.now();
  return (
    <>
      {p.source && (
        <section className="panel">
          <h3>
            <ShieldCheck />
            Verified investigation
          </h3>
          <p>
            {p.source.model || human(p.source.mode)} · Run{" "}
            {p.source.run_id.slice(0, 8)}
          </p>
          <div className="meters">
            <div>
              Before<b>{money(v.checks[0].cents)}</b>Recorded KPI
            </div>
            <div>
              Corrected<b>{money(v.checks[1].cents)}</b>Sandbox KPI
            </div>
            <div>
              Source change<b>{money(p.source.source_cents, true)}</b>Preserved
            </div>
          </div>
        </section>
      )}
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
                sandbox: p.sandbox_snapshot_sha256,
                investigation: p.source,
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
        {Object.entries(p.tests).map(([k, content]) => (
          <details key={k}>
            <summary>
              <FileCode2 size={16} /> {k}
            </summary>
            <pre>{content}</pre>
            <a
              download={k.split("/").pop()}
              href={
                "data:text/plain;charset=utf-8," + encodeURIComponent(content)
              }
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
