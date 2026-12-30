"""DII v1.1 Reference Kit — Drop-in core modules aligned with 30/12/2026 standards."""

from .ast_sql_guard import (
    JoinDescriptor,
    LeftJoinCollapseFinding,
    detect_left_join_null_rejection,
    extract_joins,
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
from .dbt_sandbox import build_duckdb_2_hardening_sql, isolated_dbt_env
from .evidence_visibility import (
    EvidenceRecord,
    FindingRecord,
    HandoffPacket,
    TurnVisibilityGuard,
    merge_worker_findings,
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
    "CounterfactualMatrix",
    "EffectClaim",
    "EvidenceRecord",
    "FindingRecord",
    "GenAISpanRecorder",
    "HandoffPacket",
    "JoinDescriptor",
    "LeftJoinCollapseFinding",
    "ModelPricing",
    "ReservationLedger",
    "TokenReservationRequest",
    "TurnVisibilityGuard",
    "VerificationReport",
    "build_duckdb_2_hardening_sql",
    "compute_counterfactual_attribution",
    "detect_left_join_null_rejection",
    "extract_joins",
    "generate_dbt_unit_test_yaml",
    "isolated_dbt_env",
    "merge_worker_findings",
    "minimize_witness_rows",
    "verify_incident_claims",
    "verify_patch_is_join_only",
]
