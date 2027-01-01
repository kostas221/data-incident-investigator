export type Incident = {
  preset: string;
  project_id: string;
  case_id: string;
  metric: string;
  project_version: string;
  baseline_period: string;
  current_period: string;
  baseline_cents: number;
  observed_cents: number;
};

export type Report = {
  verdict: string;
  affected_keys_count: number;
  row_reasons?: Record<string, number>;
  residual_cents: number;
  decision: { route: string };
  budget: {
    settled_micro_usd: number;
    committed_tokens?: number;
    limit_micro_usd?: number;
  };
  model?: string;
  calls?: { slot: string; input: number; output: number; cost: number }[];
  hybrid?: {
    verified: boolean;
    reason?: string;
    issues?: string[];
    calculation?: {
      source_cents: number | null;
      impact_cents: number;
      residual_cents: number;
      control_status: string;
    };
    trace: Record<
      string,
      {
        tool: string;
        rows?: number;
        sha256?: string;
        from?: string;
        citations?: string[];
      }[]
    >;
  };
  attribution?: Record<string, number>;
  accepted_effects: { kind: string; cents: number }[];
  unresolved: string[];
};

export type Validation = {
  singular: { status: string };
  unit: { status: string };
};

export type Proposal = {
  source?: {
    mode: string;
    run_id: string;
    model?: string;
    source_cents: number;
    report_hash: string;
    evidence_hash: string;
  };
  sandbox_snapshot_sha256?: string;
  id: string;
  sql_diff: string;
  ast_diff?: { node: string; before: string; after: string };
  tests: Record<string, string>;
  predicted_change_cents: number;
  reason: string;
  expires_at: string;
  base_sha: string;
  patch_hash: string;
  test_hash: string;
  evidence_refs: { snapshot: string };
  red_green_results: {
    red: Validation;
    green: Validation;
    checks: { stage: string; cents: number; status: string }[];
    full_rows_verified: number;
    mutations: Record<string, { status: string }>;
  };
};

export type Run = {
  id: string;
  incident: Incident;
  kind: string;
  state: string;
  options: { route: string; mode?: string };
  created_at: string;
  finished_at?: string;
  started_at?: string;
  parent_run_id?: string;
  report?: Report;
  proposal?: Proposal;
  decision?: { actor: string; timestamp: string };
  destination?: { repository: string; base_sha: string; reviewer: string };
  configured_hash?: string;
  destination_hash?: string;
  publication?: {
    repository: string;
    branch: string;
    pr_url?: string;
    attempts: number;
    error?: string;
  };
  error?: string;
  allowed_actions: string[];
};

export type Log = {
  sequence: number;
  kind: string;
  role: string;
  occurred_at: string;
  payload: Record<string, string | number>;
};

export type Row = {
  key: string[];
  expected_count: number;
  observed_count: number;
  reason: string;
  current_delta_cents: number | null;
};

export type Page<T> = {
  rows: T[];
  snapshot_hash: string;
  row_count: number;
  sql?: { before: string; after: string };
};
