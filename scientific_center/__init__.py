"""Scientific Center MVP consolidating FRA-251 and FRA-252 into runnable code."""

from .federated_query import (
    FederatedQueryEngine,
    QueryHit,
    QueryRequest,
    QueryResponse,
)
from .world_intelligence import (
    ASSERTION_STATUSES,
    WORLD_LAYERS,
    CandidateAction,
    DJEPACandidateScorer,
    DualGraphMemory,
    W1BenchmarkReport,
    WorldAssertion,
    WorldKnowledgeStore,
    run_world_cognition_w1_benchmark,
)

try:
    from .pipeline import (
        PipelineConfig,
        PipelineResult,
        run_scientific_center_mvp,
    )
except ModuleNotFoundError:  # pragma: no cover - optional jsonschema in minimal envs
    PipelineConfig = None  # type: ignore[assignment]
    PipelineResult = None  # type: ignore[assignment]
    run_scientific_center_mvp = None  # type: ignore[assignment]

__all__ = [
    "ASSERTION_STATUSES",
    "WORLD_LAYERS",
    "CandidateAction",
    "DJEPACandidateScorer",
    "DualGraphMemory",
    "FederatedQueryEngine",
    "PipelineConfig",
    "PipelineResult",
    "QueryHit",
    "QueryRequest",
    "QueryResponse",
    "W1BenchmarkReport",
    "WorldAssertion",
    "WorldKnowledgeStore",
    "run_scientific_center_mvp",
    "run_world_cognition_w1_benchmark",
]
