"""DII v1.1 Reference Kit — Drop-in core modules aligned with 30/12/2026 standards."""

from .ast_sql_guard import (
    JoinDescriptor,
    LeftJoinCollapseFinding,
    detect_left_join_null_rejection,
    extract_column_lineage_map,
    extract_joins,
    patch_join_on_ast,
    verify_join_patch_with_lineage,
    verify_patch_is_join_only,
)
from .attribution import (
    AttributionMode,
    CounterfactualMatrix,
    EffectClaim,
    VerificationReport,
    compute_counterfactual_attribution,
    verify_incident_claims,
)
from .causal_summary import (
    CausalPredicate,
    CausalSummary,
    QrHint,
    build_qr_hints,
    summarize_failing_slice,
)
from .checksum_diff import ChecksumDiffResult, checksum_bisect_diff
from .contracts_interop import (
    ODCS_API_VERSION,
    OPENLINEAGE_COLUMN_LINEAGE_SCHEMA,
    build_openlineage_column_facet,
    odcs_to_project_spec_dict,
    odcs_to_yaml,
    project_spec_to_odcs,
)
from .dbt_sandbox import build_duckdb_2_hardening_sql, isolated_dbt_env
from .evidence_visibility import (
    EvidenceRecord,
    FindingRecord,
    HandoffPacket,
    TurnVisibilityGuard,
    merge_worker_findings,
)
from .formal_constraints import JoinSafetyProof, check_join_fanout_safety
from .mutation_engine import (
    MutantOutcome,
    MutationReport,
    SqlMutant,
    evaluate_mutants_in_duckdb,
    generate_sql_mutants,
)
from .otel_genai import GenAISpanRecorder
from .reservations import (
    BudgetExceededError,
    ModelPricing,
    ReservationLedger,
    TokenReservationRequest,
)
from .witness_minimizer import (
    generate_dbt_unit_test_yaml,
    minimize_witness_rows,
)

__all__ = [
    "AttributionMode",
    "BudgetExceededError",
    "CausalPredicate",
    "CausalSummary",
    "ChecksumDiffResult",
    "CounterfactualMatrix",
    "EffectClaim",
    "EvidenceRecord",
    "FindingRecord",
    "GenAISpanRecorder",
    "HandoffPacket",
    "JoinDescriptor",
    "JoinSafetyProof",
    "LeftJoinCollapseFinding",
    "ModelPricing",
    "MutantOutcome",
    "MutationReport",
    "ODCS_API_VERSION",
    "OPENLINEAGE_COLUMN_LINEAGE_SCHEMA",
    "QrHint",
    "ReservationLedger",
    "SqlMutant",
    "TokenReservationRequest",
    "TurnVisibilityGuard",
    "VerificationReport",
    "build_duckdb_2_hardening_sql",
    "build_openlineage_column_facet",
    "build_qr_hints",
    "check_join_fanout_safety",
    "checksum_bisect_diff",
    "compute_counterfactual_attribution",
    "detect_left_join_null_rejection",
    "evaluate_mutants_in_duckdb",
    "extract_column_lineage_map",
    "extract_joins",
    "generate_dbt_unit_test_yaml",
    "generate_sql_mutants",
    "isolated_dbt_env",
    "merge_worker_findings",
    "minimize_witness_rows",
    "odcs_to_project_spec_dict",
    "odcs_to_yaml",
    "patch_join_on_ast",
    "project_spec_to_odcs",
    "summarize_failing_slice",
    "verify_incident_claims",
    "verify_join_patch_with_lineage",
    "verify_patch_is_join_only",
]
