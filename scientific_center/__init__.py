"""Scientific Center MVP consolidating FRA-251 and FRA-252 into runnable code."""

from .federated_query import (
    FederatedQueryEngine,
    QueryHit,
    QueryRequest,
    QueryResponse,
)
from .pipeline import (
    PipelineConfig,
    PipelineResult,
    run_scientific_center_mvp,
)

__all__ = [
    "FederatedQueryEngine",
    "PipelineConfig",
    "PipelineResult",
    "QueryHit",
    "QueryRequest",
    "QueryResponse",
    "run_scientific_center_mvp",
]
