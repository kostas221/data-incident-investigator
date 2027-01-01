(function () {
  const data = window.DII_VIEWER_DATA;
  const select = document.getElementById("run-select");
  const app = document.getElementById("app");

  function fmtEur(cents, signed = false) {
    if (cents === null || cents === undefined) return "n/a";
    const sign = cents < 0 ? "-" : (signed && cents > 0 ? "+" : "");
    const abs = Math.abs(cents) / 100;
    return sign + "€" + abs.toLocaleString("el-GR", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderRun(run) {
    const u = run.usage || {};
    const ev = run.evaluation || {};
    const g = run.grade || {};
    const alert = run.alert || {};
    const isTeam = run.architecture && run.architecture.startsWith("team_");

    const passBadge = g.success
      ? '<span class="badge badge-pass">Success: PASS</span>'
      : '<span class="badge badge-fail">Success: FAIL</span>';
    const diagBadge = g.diagnosis_correct
      ? '<span class="badge badge-pass">Diagnosis: Correct</span>'
      : '<span class="badge badge-warn">Diagnosis: Mismatch</span>';
    const tagBadge = run.tag === "live"
      ? '<span class="badge badge-live">LIVE RECORDED</span>'
      : '<span class="badge badge-replay">OFFLINE REPLAY</span>';

    // Build agent lanes
    let lanesHtml = "";
    if (isTeam) {
      const assignEvt = run.trace.find((e) => e.event === "assign");
      const recheckEvt = run.trace.find((e) => e.event === "recheck");
      const r1Count = assignEvt && Array.isArray(assignEvt.tasks) ? assignEvt.tasks.length : 0;
      const r1Label = r1Count > 1 ? `Parallel Round 1 (${r1Count} workers)` : r1Count === 1 ? "Single-worker Round 1" : "Fixed assignment";
      lanesHtml = `
        <div class="lane">
          <div class="lane-title"><span>Orchestrator</span><span class="badge badge-arch">No Data Tools</span></div>
          <div class="lane-meta">Rounds: <strong>${esc(run.rounds)}</strong> · ${esc(r1Label)} · Recheck: <strong>${recheckEvt ? "Yes" : "No"}</strong></div>
          <p class="desc">${esc(assignEvt ? assignEvt.reason : "Fixed assignment")}</p>
        </div>
        ${run.findings.map((f) => `
          <div class="lane">
            <div class="lane-title">
              <span>${esc(f.worker)} worker (${esc(f.finding_id)})</span>
              <span class="badge ${f.status === "ok" ? "badge-pass" : "badge-warn"}">${esc(f.status)}</span>
            </div>
            <div class="lane-meta"><em>"${esc(f.question)}"</em></div>
            <div>${(f.tool_calls || []).map((tc) => `<span class="tool-pill">${esc(tc.tool)} (${esc(tc.status)})</span>`).join("")}</div>
            <p class="desc" style="margin-top:8px;">${esc(f.finding || "No finding text")}</p>
            ${f.open_question ? `<div class="note-box"><strong>Open question:</strong> ${esc(f.open_question)}</div>` : ""}
            <div style="margin-top:8px;">${(f.evidence_ids || []).map((id) => `<span class="ev-pill">${esc(id)}</span>`).join("")}</div>
          </div>
        `).join("")}
      `;
    } else {
      const toolList = run.trace.filter((e) => e.event === "tool_call");
      lanesHtml = `
        <div class="lane">
          <div class="lane-title"><span>Single Agent</span><span class="badge badge-arch">All 6 Tools</span></div>
          <div class="lane-meta">Tool calls executed: <strong>${toolList.length}</strong></div>
          <div>${toolList.map((tc) => `<span class="tool-pill">${esc(tc.tool)} (${esc(tc.status)})</span>`).join("")}</div>
        </div>
      `;
    }

    // Timeline rows
    const timelineHtml = run.trace.map((e) => {
      let detail = "";
      if (e.event === "assign" || e.event === "recheck") {
        const names = (e.tasks || []).map((t) => `${t.worker} (${t.task_id})`).join(" ∥ ");
        detail = `<strong>${esc(e.event)}</strong> → ${esc(names)}${e.triggered_by && e.triggered_by.length ? ` [triggered by: ${esc(e.triggered_by.join(", "))}]` : ""}<br/><span class="desc">${esc(e.reason || "")}</span>`;
      } else if (e.event === "finding") {
        detail = `<strong>finding ${esc(e.finding_id)}</strong> (${esc(e.status)}) — ${esc((e.evidence_ids || []).length)} evidence record(s)`;
      } else if (e.event === "tool_call") {
        detail = `<strong>${esc(e.tool)}</strong> (${esc(e.status)}) — <code>${esc(JSON.stringify(e.input || {}))}</code>`;
      } else if (e.event === "submit" || e.event === "submitted") {
        detail = `<strong>submitted report</strong> (${esc(e.claims)} claim(s))`;
      } else if (e.event === "timeout") {
        detail = `<strong>timeout</strong> ${esc(e.finding_id || "")} (after ${esc(e.timeout_s)}s)`;
      } else if (e.event === "worker_error") {
        detail = `<strong>worker_error</strong> ${esc(e.finding_id || "")}<br/><span class="desc">${esc(e.detail || "")}</span>`;
      } else {
        detail = `<strong>${esc(e.event)}</strong>`;
      }
      return `
        <div class="event-row">
          <div class="event-seq">#${esc(e.seq)} · R${esc(e.round)}${e.elapsed_s !== undefined ? `<br/>${esc(e.elapsed_s)}s` : ""}</div>
          <div class="event-actor ${esc(e.actor)}">${esc(e.actor)}</div>
          <div>${detail}</div>
        </div>
      `;
    }).join("");

    // Verdicts table
    const verdictsHtml = (ev.verdicts || []).map((v) => `
      <tr>
        <td><span class="badge ${v.accepted ? "badge-pass" : "badge-fail"}">${v.accepted ? "accepted" : "rejected"}</span></td>
        <td><code>${esc(v.claim.claim_type)}</code></td>
        <td><code>${esc(v.claim.stage)}</code></td>
        <td><strong>${fmtEur(v.claim.amount_cents, true)}</strong></td>
        <td>${esc(v.reason || "")}${v.claim.missing_observation ? `<br/><code>missing: ${esc(v.claim.missing_observation)}</code>` : ""}</td>
        <td>${(v.claim.evidence_ids || []).map((id) => `<span class="ev-pill">${esc(id)}</span>`).join("")}</td>
      </tr>
    `).join("");

    // Evidence records table
    const evList = Object.values(run.evidence || {});
    const evidenceHtml = evList.map((e) => `
      <tr>
        <td><code>${esc(e.evidence_id)}</code></td>
        <td><code>${esc(e.kind)}</code></td>
        <td><code>${esc(e.stage)}</code></td>
        <td>${esc(e.period || "all")}</td>
        <td><span class="badge ${e.status === "ok" ? "badge-pass" : "badge-warn"}">${esc(e.status)}</span></td>
        <td><code>${esc((e.missing && e.missing.length ? "missing: " + e.missing.join(", ") : JSON.stringify(e.result)).slice(0, 140))}</code></td>
      </tr>
    `).join("");

    // Side-by-side comparison notice for case_004
    const pairRuns = data.runs.filter((r) => r.case_id === "case_004");
    const pairModels = [...new Set(pairRuns.map((r) => r.model).filter(Boolean))].join(", ") || "recorded";
    const pairHtml = run.case_id === "case_004" ? `
      <section class="card">
        <h2>Case 004 Direct Comparison (Measured Live Runs · ${esc(pairModels)})</h2>
        <table>
          <thead><tr><th>Architecture</th><th>Success</th><th>Diagnosis</th><th>Tokens</th><th>Cost (USD)</th><th>LLM Calls</th><th>Rounds</th></tr></thead>
          <tbody>
            ${data.runs.filter((r) => r.case_id === "case_004").map((r) => `
              <tr>
                <td><code>${esc(r.architecture)}</code></td>
                <td>${r.grade.success ? "PASS" : "FAIL"}</td>
                <td>${r.grade.diagnosis_correct ? "Correct" : "Mismatch"}</td>
                <td>${(r.usage.total_tokens || 0).toLocaleString()}</td>
                <td>$${Number(r.usage.cost_usd || 0).toFixed(6)}</td>
                <td>${esc(r.usage.calls)}</td>
                <td>${esc(r.rounds)}</td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </section>
    ` : "";

    app.innerHTML = `
      <section class="card">
        <div class="header-meta">
          ${tagBadge}
          <span class="badge badge-arch">${esc(run.architecture)}</span>
          ${passBadge}
          ${diagBadge}
          <span class="subtitle">Model: <code>${esc(run.model)}</code> (${esc(run.provider)})</span>
        </div>
        <h2>${esc(run.category)} — ${esc(run.case_id)}</h2>
        <p class="desc">${esc(run.description)}</p>
      </section>

      <section class="kpi-grid">
        <div class="kpi">
          <div class="kpi-label">Alert (${esc(alert.metric)})</div>
          <div class="kpi-val">${fmtEur(alert.baseline_cents)} → ${fmtEur(alert.observed_cents)}</div>
          <div class="kpi-sub">${esc(alert.baseline_period)} → ${esc(alert.current_period)}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Total Discrepancy</div>
          <div class="kpi-val">${fmtEur(ev.delta_cents, true)}</div>
          <div class="kpi-sub">Status: ${esc(ev.status)}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Explained / Unexplained</div>
          <div class="kpi-val">${fmtEur(ev.explained_cents, true)} / ${fmtEur(ev.unexplained_cents, true)}</div>
          <div class="kpi-sub">Amount error: ${fmtEur(g.amount_error_cents)}</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Tokens &amp; Cost</div>
          <div class="kpi-val">${(u.total_tokens || 0).toLocaleString()}</div>
          <div class="kpi-sub">$${Number(u.cost_usd || 0).toFixed(6)} · ${esc(u.calls)} LLM calls</div>
        </div>
        <div class="kpi">
          <div class="kpi-label">Stop &amp; Guardrails</div>
          <div class="kpi-val">${esc(run.stop)}</div>
          <div class="kpi-sub">Rejected claims: ${esc(g.rejected_claims)}</div>
        </div>
      </section>

      ${pairHtml}

      <section class="card">
        <h2>Agent Collaboration &amp; Tool Permissions</h2>
        <div class="flow-grid">${lanesHtml}</div>
      </section>

      <section class="card">
        <h2>Execution Timeline (Logical Order${run.trace.some((e) => e.elapsed_s !== undefined) ? " + Timestamps" : " — historical trace has no wall-clock timestamps"})</h2>
        <div class="timeline">${timelineHtml}</div>
      </section>

      <section class="card">
        <h2>Claims &amp; Code-Based Evaluator Verdicts</h2>
        <table>
          <thead><tr><th>Verdict</th><th>Type</th><th>Stage</th><th>Computed Amount</th><th>Reason / Missing</th><th>Evidence</th></tr></thead>
          <tbody>${verdictsHtml}</tbody>
        </table>
        ${run.notes ? `<div class="note-box"><strong>Agent Notes:</strong> ${esc(run.notes)}</div>` : ""}
      </section>

      <section class="card">
        <h2>Evidence Store (${evList.length} records)</h2>
        <table>
          <thead><tr><th>ID</th><th>Kind</th><th>Stage</th><th>Period</th><th>Status</th><th>Summary</th></tr></thead>
          <tbody>${evidenceHtml}</tbody>
        </table>
      </section>
    `;
  }

  data.runs.forEach((r) => {
    const opt = document.createElement("option");
    opt.value = r.id;
    opt.textContent = r.label;
    select.appendChild(opt);
  });

  select.addEventListener("change", () => {
    const found = data.runs.find((r) => r.id === select.value);
    if (found) renderRun(found);
  });

  if (data.runs.length) renderRun(data.runs[0]);
})();
