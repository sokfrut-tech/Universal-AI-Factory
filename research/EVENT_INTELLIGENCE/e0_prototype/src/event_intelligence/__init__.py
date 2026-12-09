"""Offline Event Intelligence E0 prototype."""
from .baseline import (
    DEFAULT_LAG_BINS,
    AssociationHypothesis,
    RegimeShiftFinding,
    deduplicate_events,
    detect_regime_shift,
    discover_delayed_associations,
)
from .evaluator import HoldoutMetrics, evaluate_scenario_holdout, run_e0_benchmark
from .generator import ScenarioBundle, generate_scenario, write_scenario
from .schema import Event, validate_event
from .splits import temporal_split

__all__ = [
    "AssociationHypothesis",
    "DEFAULT_LAG_BINS",
    "Event",
    "HoldoutMetrics",
    "RegimeShiftFinding",
    "ScenarioBundle",
    "deduplicate_events",
    "detect_regime_shift",
    "discover_delayed_associations",
    "evaluate_scenario_holdout",
    "generate_scenario",
    "run_e0_benchmark",
    "temporal_split",
    "validate_event",
    "write_scenario",
]
