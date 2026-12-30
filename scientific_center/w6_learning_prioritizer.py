"""W6-C: Segregated Uncertainty Calibration, Experiment Prioritizer, LearningReviewGate & W5-S5 Handoff Adapter.

Implements Stage C (PR 4 of 5) of `docs/W6_0_COGNITIVE_EXPERIENCE_AND_LEARNING_CORE_SPEC_2026-12-30.md`
under the binding pre-implementation architectural decisions in Issue #16 (`W6-ADR-01`, Contract Reconciliation
Addendum, and Final Stage 3 Verdict/Abort Clarification):

1. **Single-Store `W6ExperienceStore` Event-Stream Persistence (`W6-ADR-01`, Zero New SQLite DB/Tables):**
   - Preserves 100% freeze on `W6-A` (`w6_episode_graph.py`, closed 6-table `_W6_EXPECTED_TABLES`), `W6-B`
     (`w6_experience_memory.py`), and `W5-S0`–`W5-S5`.
   - `w6_calibration_snapshots` (W6-0 Section 5.2) is implemented as a logical record specification whose canonical
     physical storage is an immutable hash-chained event inside `W6ExperienceStore.w6_episode_events` persisted
     exclusively via `W6ExperienceStore.run_atomic_event_tx()`.
   - Stage C records (`W6CalibrationSnapshot`, `ExperimentPriorityPlan`, `W6LessonDraft`, `W6LessonCriticReview`,
     `CandidateLesson v1`) are read, cryptographically verified, and crash-recovered strictly via deterministic
     event replay over `W6ExperienceStore.w6_episode_events` after `W6ExperienceStore._verify_integrity_on_conn()`.
   - Preserves honest persistence reporting from `W6ExperienceStore.verify_integrity()`
     (`full_store_rollback_protected = False`, `external_anti_rollback = False`, `trust_tier = "ci_same_host_supervisor"`).
2. **Strictly Segregated `UncertaintyCalibrator` (`W6-13`, `W6-14`, `W6-I08`, `W6-I10`):**
   - Mode A (`binary_event_probability`): Brier Score, 5-bin equal-width ECE, overconfidence gap; continuous fields `None`.
   - Mode B (`continuous_metric_interval`): stratified per-nominal sufficiency over `VALID_NOMINAL_COVERAGES =
     {0.50, 0.80, 0.90, 0.95}` (`n_g >= min_group_samples`), MAE, RMSE, empirical coverage, weighted
     `aggregate_interval_calibration_error`, `max_group_interval_error`; binary fields `None`.
   - Verifies full signed `PreRegisteredPrediction v1` from `W6ExperienceStore` + full verified indexed episode from
     `W6MemoryStore`; rejects mixed-kind inputs fail-closed; excludes `CLOSED_OPERATIONAL_FAILURE` unconditionally;
     forces `status = "INSUFFICIENT_EVIDENCE"` with ALL numeric metrics `None` on insufficient samples, `< 2`
     independence groups, OOD/leakage, under-sampled stratum, or unresolved `HIGH` contradictions.
   - Signs every snapshot with pinned `experience_synthesizer` (`DOMAIN_W6_CALIBRATION_SNAPSHOT_V1`) and re-verifies
     on every downstream read.
3. **Deterministic `ExperimentPrioritizer` (`W6-15`, `W6-16`, `W6-I05`):**
   - Bayesian binary-entropy `VoI` (`expected_posterior_entropy`), verified `+0.25` unresolved-`HIGH`-contradiction
     bonus from `W6MemoryStore`, zero-budget-safe cost normalization, over-budget exclusion, anti-repeat guard against
     `CLOSED_REFUTED` (never misclassifying `CLOSED_OPERATIONAL_FAILURE`) requiring grounded `new_rationale` +
     `rationale_change_refs`, deterministic tie-breaking, and `abstain_recommended = True` when zero executable
     candidates remain. Zero execution authority.
4. **4-Role Cryptographic `LearningReviewGate` (`W6-17`, `W6-I02`, `W6-I09`):**
   - 3-stage append-only review lifecycle (`W6_LESSON_DRAFT_SYNTHESIZED` -> `W6_LESSON_CRITIC_REVIEWED` ->
     `W6_CANDIDATE_LESSON_VERIFIED`) chained by `draft_digest` and `critic_review_digest` with distinct pinned
     Ed25519 keys & canonical IDs across `episode_author`, `experience_synthesizer`, `learning_critic`,
     `learning_verifier`, enforcing the exact 5-row Stage 3 Verdict/Abort table. Always emits
     `authoritative_upkb_committed = False`, `active_weights_mutated = False`.
5. **Read-Only `CandidateLesson -> Frozen W5-S5` Handoff Adapter (`W6-18`, Section 5.3):**
   - `build_w5_s5_proposal_inputs_from_candidate_lesson(...)` enforces all 6 Section 5.3.2 preconditions, exact
     Section 5.3.3 segregated `confidence`/`uncertainty` & `EPISTEMIC_STATUS_TO_CATEGORY`/`W5-C15` rules, and exact
     Section 5.3.4 verbatim mapping to frozen `KnowledgeProposalEngine.create_proposal()` with zero direct UPKB writes.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from types import MappingProxyType
from typing import Any, Callable, Mapping, Sequence

from .ed25519_pure import public_key_from_seed as _ed25519_public_key_from_seed
from .w5_execution_auth import (
    _domain_signing_bytes,
    _ed25519_sign_payload,
    _ed25519_verify_payload,
    _load_w5_contract_validator,
    _parse_iso_utc,
    _validate_exact_keys,
    _validate_finite_num,
    _validate_lower_hex,
    _validate_nonempty_trimmed,
    build_verified_artifact_bundle,
    jcs_sha256,
    parse_strict_json,
)
from .w5_independent_critic import (
    _ED25519_SIG_LOWER_RE,
    _SHA256_LOWER_RE,
    _unfreeze_for_json,
    _utc_now_iso,
    derive_key_id,
    validate_canonical_agent_id,
)
from .w5_knowledge_proposal import (
    EPISTEMIC_STATUS_TO_CATEGORY,
    VALID_EMPIRICAL_BASES,
    VALID_WORLD_LAYERS,
)
from .w6_episode_graph import (
    VALID_BINARY_OBSERVABLES,
    VALID_CONTINUOUS_OBSERVABLES,
    VALID_NOMINAL_COVERAGES,
    VALID_W6_DOMAINS,
    W6ExperienceStore,
    W6TrustBundle,
    _AtomicEventPlan,
    _validate_node_id,
    _validate_w6_id,
    assert_disjoint_w6_roles,
    verify_cognitive_episode,
    verify_outcome_provenance,
    verify_preregistered_prediction,
)
from .w6_experience_memory import (
    ContradictionEngine,
    EvidenceMemoryIndex,
    _compute_approach_signature,
    _linux_fd_guard,
)

# ---------------------------------------------------------------------------
# Constants, Domain Separation Tags & Draft 2020-12 Schema Validation
# ---------------------------------------------------------------------------

DOMAIN_W6_CALIBRATION_SNAPSHOT_V1 = b"factory.w6.calibration-snapshot.v1"
DOMAIN_W6_PROTOCOL_REVISION_V1 = b"factory.w6.protocol-revision.v1"
DOMAIN_W6_LESSON_DRAFT_V1 = b"factory.w6.lesson-draft.v1"
DOMAIN_W6_LESSON_CRITIC_REVIEW_V1 = b"factory.w6.lesson-critic-review.v1"
DOMAIN_W6_CANDIDATE_LESSON_VERIFIER_V1 = b"factory.w6.candidate-lesson-verifier.v1"

TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED = "W6_CALIBRATION_SNAPSHOT_RECORDED"
TRANSITION_W6_PROTOCOL_REVISION_RECORDED = "W6_PROTOCOL_REVISION_RECORDED"
TRANSITION_W6_PRIORITY_PLAN_RECORDED = "W6_PRIORITY_PLAN_RECORDED"
TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED = "W6_LESSON_DRAFT_SYNTHESIZED"
TRANSITION_W6_LESSON_CRITIC_REVIEWED = "W6_LESSON_CRITIC_REVIEWED"
TRANSITION_W6_CANDIDATE_LESSON_VERIFIED = "W6_CANDIDATE_LESSON_VERIFIED"

VALID_PREDICTION_KINDS: frozenset[str] = frozenset(
    {"binary_event_probability", "continuous_metric_interval"}
)
VALID_CALIBRATION_STATUSES: frozenset[str] = frozenset({"CALIBRATED", "INSUFFICIENT_EVIDENCE"})
VALID_ANTI_REPEAT_STATUSES: frozenset[str] = frozenset(
    {
        "CLEAR",
        "BLOCKED_REFUTED_NO_NEW_RATIONALE",
        "ALLOWED_WITH_NEW_RATIONALE",
    }
)
VALID_LESSON_REVIEW_VERDICTS: frozenset[str] = frozenset(
    {"APPROVED_CANDIDATE_ONLY", "REJECTED", "ABSTAIN"}
)
VALID_LESSON_CRITIC_RECOMMENDATIONS: frozenset[str] = frozenset(
    {"APPROVE_CANDIDATE", "REJECT", "ABSTAIN"}
)
VALID_LESSON_LIFECYCLE_STATES: frozenset[str] = frozenset(
    {"DRAFT_PENDING_CRITIC", "CRITIC_REVIEWED_PENDING_VERIFIER", "FINALIZED"}
)

_FORBIDDEN_RATIONALE_PLACEHOLDERS: frozenset[str] = frozenset(
    {
        "retry",
        "try again",
        "n/a",
        "na",
        "tbd",
        "none",
        "null",
        "same",
        "re-run",
        "rerun",
        "unknown",
        "pending",
    }
)

_W6C_SCHEMA_FILES: Mapping[str, str] = MappingProxyType(
    {
        "factory.w6.experiment-priority-plan": "w6/experiment_priority_plan.schema.json",
        "factory.w6.candidate-lesson": "w6/candidate_lesson.schema.json",
    }
)

_W6C_VALIDATOR_CACHE: dict[str, Any] = {}

_CALIBRATION_SNAPSHOT_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "snapshot_id",
        "project_id",
        "prediction_kind",
        "sample_count",
        "independence_group_count",
        "status",
        "abstain",
        "insufficiency_reasons",
        "brier_score",
        "ece",
        "overconfidence_gap",
        "mae",
        "rmse",
        "empirical_coverage",
        "per_nominal_coverage_stats",
        "aggregate_interval_calibration_error",
        "max_group_interval_error",
        "matched_episode_digests",
        "computed_at",
        "synthesizer_id",
        "synthesizer_key_id",
        "signature_algorithm",
        "signature",
        "calibration_snapshot_digest",
    }
)

_LESSON_DRAFT_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "lesson_id",
        "project_id",
        "target_hypothesis_id",
        "target_subject",
        "target_predicate",
        "target_layer",
        "statement",
        "applicability_scope",
        "supporting_episode_digests",
        "primary_verified_episode_id",
        "refuting_or_caveat_episode_digests",
        "unresolved_contradiction_ids",
        "unresolved_high_contradiction_count",
        "primary_calibration_kind",
        "binary_calibration_snapshot_digest",
        "continuous_calibration_snapshot_digest",
        "episode_author_id",
        "episode_author_key_id",
        "experience_synthesizer_id",
        "synthesizer_key_id",
        "w6_trust_bundle_digest",
        "signature_algorithm",
        "synthesized_at",
        "synthesizer_sig",
        "draft_digest",
    }
)

_LESSON_CRITIC_REVIEW_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "lesson_id",
        "project_id",
        "draft_digest",
        "critic_recommendation",
        "findings",
        "learning_critic_id",
        "critic_key_id",
        "w6_trust_bundle_digest",
        "signature_algorithm",
        "reviewed_at",
        "critic_sig",
        "critic_review_digest",
    }
)


def _repo_upkb_schema_dir() -> Path:
    env_root = os.environ.get("UPKB_SQL_CORE_ROOT", "").strip()
    if env_root:
        cand = Path(env_root).resolve() / "UPKB" / "SCHEMA"
        if cand.is_dir():
            return cand
    return Path(__file__).resolve().parents[1] / "UPKB" / "SCHEMA"


def _get_w6c_validator(schema_key: str) -> Any:
    if schema_key in _W6C_VALIDATOR_CACHE:
        return _W6C_VALIDATOR_CACHE[schema_key]
    from jsonschema import Draft202012Validator, FormatChecker

    rel = _W6C_SCHEMA_FILES.get(schema_key)
    if rel is None:
        raise ValueError(f"unknown_w6c_schema_key: {schema_key!r}")
    schema_path = _repo_upkb_schema_dir() / rel
    schema_doc = json.loads(schema_path.read_text(encoding="utf-8"))
    Draft202012Validator.check_schema(schema_doc)
    validator = Draft202012Validator(schema_doc, format_checker=FormatChecker())
    _W6C_VALIDATOR_CACHE[schema_key] = validator
    return validator


def validate_w6c_contract(document: Mapping[str, Any], *, schema_key: str | None = None) -> dict[str, Any]:
    """Validate a W6-C contract strictly against its closed Draft 2020-12 JSON Schema."""
    if not isinstance(document, Mapping):
        raise ValueError("w6c_contract_invalid: document must be a JSON object")
    plain = _unfreeze_for_json(document)
    json.dumps(plain, sort_keys=True, separators=(",", ":"), allow_nan=False)
    key = schema_key or str(plain.get("contract", ""))
    validator = _get_w6c_validator(key)
    errors = sorted(validator.iter_errors(plain), key=lambda e: list(e.path))
    if errors:
        first = errors[0]
        loc = ".".join(str(p) for p in first.path) or "<root>"
        raise ValueError(f"w6c_contract_schema_invalid ({key} at {loc}): {first.message}")
    return plain


def _pubkey_hex_from_seed_hex(seed_hex: str) -> str:
    seed_norm = _validate_lower_hex(seed_hex, _SHA256_LOWER_RE, "private_key_seed_hex")
    return _ed25519_public_key_from_seed(bytes.fromhex(seed_norm)).hex()


def _sign_obj(domain: bytes, unsigned_obj: Mapping[str, Any], seed_hex: str) -> str:
    return _ed25519_sign_payload(seed_hex, _domain_signing_bytes(domain, unsigned_obj))


def _verify_obj(domain: bytes, unsigned_obj: Mapping[str, Any], sig_hex: str, pub_hex: str) -> bool:
    return _ed25519_verify_payload(pub_hex, _domain_signing_bytes(domain, unsigned_obj), sig_hex)


def _validate_unit_float(val: Any, label: str) -> float:
    f = float(_validate_finite_num(val, label, allow_zero=True))
    if f < 0.0 or f > 1.0:
        raise ValueError(f"{label} must be within [0.0, 1.0], got {f!r}")
    return f


def _validate_non_negative_int(val: Any, label: str) -> int:
    if not isinstance(val, int) or isinstance(val, bool) or val < 0:
        raise ValueError(f"{label} must be a non-negative integer, got {val!r}")
    return int(val)


def _validate_positive_int(val: Any, label: str) -> int:
    if not isinstance(val, int) or isinstance(val, bool) or val < 1:
        raise ValueError(f"{label} must be a positive integer, got {val!r}")
    return int(val)


# ---------------------------------------------------------------------------
# 1. W6ExperienceStore Event-Stream Replay Helpers (W6-ADR-01)
# ---------------------------------------------------------------------------


def _replay_stage_c_events_on_conn(
    conn: sqlite3.Connection,
    *,
    experience_store: W6ExperienceStore,
    project_id: str,
    transition_id: str | None = None,
    episode_id: str | None = None,
) -> list[dict[str, Any]]:
    """Verify `W6ExperienceStore` integrity on `conn` and deterministically replay Stage C events."""
    experience_store._verify_integrity_on_conn(conn, project_id=project_id)
    clauses = ["project_id = ?"]
    params: list[Any] = [project_id]
    if transition_id is not None:
        clauses.append("transition_id = ?")
        params.append(transition_id)
    if episode_id is not None:
        clauses.append("episode_id = ?")
        params.append(episode_id)
    sql = (
        "SELECT sequence_no, event_id, project_id, episode_id, transition_id, occurred_at, payload_json "
        f"FROM w6_episode_events WHERE {' AND '.join(clauses)} ORDER BY sequence_no ASC"
    )
    rows = conn.execute(sql, tuple(params)).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        out.append(
            {
                "sequence_no": int(r[0]),
                "event_id": str(r[1]),
                "project_id": str(r[2]),
                "episode_id": str(r[3]),
                "transition_id": str(r[4]),
                "occurred_at": str(r[5]),
                "payload": json.loads(str(r[6])),
            }
        )
    return out


def _replay_stage_c_events(
    *,
    experience_store: W6ExperienceStore,
    project_id: str,
    transition_id: str | None = None,
    episode_id: str | None = None,
) -> list[dict[str, Any]]:
    """Open verified `W6ExperienceStore` connection under `BEGIN IMMEDIATE` and replay Stage C events."""
    with _linux_fd_guard():
        conn = experience_store._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                events = _replay_stage_c_events_on_conn(
                    conn,
                    experience_store=experience_store,
                    project_id=project_id,
                    transition_id=transition_id,
                    episode_id=episode_id,
                )
                conn.execute("COMMIT")
                return events
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()


# ---------------------------------------------------------------------------
# 2. W6CalibrationSnapshot & Strictly Segregated UncertaintyCalibrator (W6-13, W6-14)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W6CalibrationSnapshot:
    """Typed, Ed25519-signed, strictly segregated calibration snapshot (W6-0 Section 5.2 & W6-ADR-01)."""

    snapshot_id: str
    project_id: str
    prediction_kind: str
    sample_count: int
    independence_group_count: int
    status: str
    abstain: bool
    insufficiency_reasons: tuple[str, ...]
    # Binary-only fields (`None` for continuous or INSUFFICIENT_EVIDENCE)
    brier_score: float | None
    ece: float | None
    overconfidence_gap: float | None
    # Continuous-only fields (`None` for binary or INSUFFICIENT_EVIDENCE)
    mae: float | None
    rmse: float | None
    empirical_coverage: float | None
    per_nominal_coverage_stats: tuple[Mapping[str, Any], ...] | None
    aggregate_interval_calibration_error: float | None
    max_group_interval_error: float | None
    matched_episode_digests: tuple[str, ...]
    computed_at: str
    synthesizer_id: str
    synthesizer_key_id: str
    signature_algorithm: str
    signature: str
    calibration_snapshot_digest: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "contract": "factory.w6.calibration-snapshot",
            "contract_version": 1,
            "snapshot_id": self.snapshot_id,
            "project_id": self.project_id,
            "prediction_kind": self.prediction_kind,
            "sample_count": self.sample_count,
            "independence_group_count": self.independence_group_count,
            "status": self.status,
            "abstain": self.abstain,
            "insufficiency_reasons": list(self.insufficiency_reasons),
            "brier_score": self.brier_score,
            "ece": self.ece,
            "overconfidence_gap": self.overconfidence_gap,
            "mae": self.mae,
            "rmse": self.rmse,
            "empirical_coverage": self.empirical_coverage,
            "per_nominal_coverage_stats": (
                [dict(s) for s in self.per_nominal_coverage_stats]
                if self.per_nominal_coverage_stats is not None
                else None
            ),
            "aggregate_interval_calibration_error": self.aggregate_interval_calibration_error,
            "max_group_interval_error": self.max_group_interval_error,
            "matched_episode_digests": list(self.matched_episode_digests),
            "computed_at": self.computed_at,
            "synthesizer_id": self.synthesizer_id,
            "synthesizer_key_id": self.synthesizer_key_id,
            "signature_algorithm": self.signature_algorithm,
            "signature": self.signature,
            "calibration_snapshot_digest": self.calibration_snapshot_digest,
        }


def verify_calibration_snapshot(
    snapshot: Mapping[str, Any] | W6CalibrationSnapshot,
    *,
    trust_bundle: W6TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
    expected_prediction_kind: str | None = None,
    expected_digest: str | None = None,
    require_calibrated: bool = False,
) -> W6CalibrationSnapshot:
    """Cryptographically & semantically verify a `W6CalibrationSnapshot` (strictly segregated, zero fallback)."""
    raw = snapshot.to_dict() if isinstance(snapshot, W6CalibrationSnapshot) else _unfreeze_for_json(snapshot)
    if not isinstance(raw, dict):
        raise PermissionError("w6_calibration_snapshot_invalid: must be JSON object")
    try:
        _validate_exact_keys(raw, _CALIBRATION_SNAPSHOT_KEYS, "W6CalibrationSnapshot")
    except ValueError as exc:
        raise PermissionError(f"w6_calibration_snapshot_invalid: {exc}") from exc
    json.dumps(raw, sort_keys=True, separators=(",", ":"), allow_nan=False)

    if raw["contract"] != "factory.w6.calibration-snapshot" or raw["contract_version"] != 1:
        raise PermissionError("w6_calibration_snapshot_invalid: wrong contract/version")
    sid = _validate_w6_id(raw["snapshot_id"], "snapshot_id")
    proj = _validate_nonempty_trimmed(raw["project_id"], "project_id")
    if expected_project_id is not None and proj != expected_project_id:
        raise PermissionError("w6_project_isolation_violation: calibration snapshot project_id mismatch")
    pkind = str(raw["prediction_kind"])
    if pkind not in VALID_PREDICTION_KINDS:
        raise PermissionError(f"w6_calibration_snapshot_invalid: unsupported prediction_kind {pkind!r}")
    if expected_prediction_kind is not None and pkind != expected_prediction_kind:
        raise PermissionError(
            f"w6_calibration_kind_mismatch: expected {expected_prediction_kind!r}, got {pkind!r}"
        )

    status = str(raw["status"])
    if status not in VALID_CALIBRATION_STATUSES:
        raise PermissionError(f"w6_calibration_snapshot_invalid: invalid status {status!r}")
    if not isinstance(raw["abstain"], bool):
        raise PermissionError("w6_calibration_snapshot_invalid: abstain must be boolean")
    if (status == "INSUFFICIENT_EVIDENCE") != raw["abstain"]:
        raise PermissionError("w6_calibration_snapshot_invalid: abstain flag inconsistent with status")
    reasons = raw["insufficiency_reasons"]
    if not isinstance(reasons, list) or not all(isinstance(r, str) and r.strip() for r in reasons):
        raise PermissionError("w6_calibration_snapshot_invalid: insufficiency_reasons invalid")
    if status == "INSUFFICIENT_EVIDENCE" and not reasons:
        raise PermissionError("w6_calibration_snapshot_invalid: INSUFFICIENT_EVIDENCE requires reasons")
    if status == "CALIBRATED" and reasons:
        raise PermissionError("w6_calibration_snapshot_invalid: CALIBRATED must have empty insufficiency_reasons")

    sample_count = _validate_non_negative_int(raw["sample_count"], "sample_count")
    indep_count = _validate_non_negative_int(raw["independence_group_count"], "independence_group_count")
    matched_digs = raw["matched_episode_digests"]
    if not isinstance(matched_digs, list) or not all(
        isinstance(d, str) and _SHA256_LOWER_RE.fullmatch(d) for d in matched_digs
    ):
        raise PermissionError("w6_calibration_snapshot_invalid: matched_episode_digests invalid")
    if len(matched_digs) != sample_count:
        raise PermissionError("w6_calibration_snapshot_invalid: sample_count != len(matched_episode_digests)")
    _parse_iso_utc(str(raw["computed_at"]), "computed_at")

    # Strict metric segregation & INSUFFICIENT_EVIDENCE nullability invariants (`W6-I08`, `W6-I10`)
    bin_fields = (raw["brier_score"], raw["ece"], raw["overconfidence_gap"])
    cont_fields = (
        raw["mae"],
        raw["rmse"],
        raw["empirical_coverage"],
        raw["per_nominal_coverage_stats"],
        raw["aggregate_interval_calibration_error"],
        raw["max_group_interval_error"],
    )
    if status == "INSUFFICIENT_EVIDENCE":
        if any(v is not None for v in bin_fields) or any(v is not None for v in cont_fields):
            raise PermissionError(
                "w6_calibration_snapshot_invalid: INSUFFICIENT_EVIDENCE must have ALL numeric metrics set to None"
            )
    elif pkind == "binary_event_probability":
        if any(v is None for v in bin_fields) or any(v is not None for v in cont_fields):
            raise PermissionError(
                "w6_calibration_segregation_violation: binary snapshot must populate ONLY binary metrics"
            )
        _validate_unit_float(raw["brier_score"], "brier_score")
        _validate_unit_float(raw["ece"], "ece")
        raw_gap = raw["overconfidence_gap"]
        if isinstance(raw_gap, bool) or not isinstance(raw_gap, (int, float)) or not math.isfinite(float(raw_gap)):
            raise PermissionError("w6_calibration_snapshot_invalid: overconfidence_gap must be finite number")
        gap = float(raw_gap)
        if gap < -1.0 or gap > 1.0:
            raise PermissionError("w6_calibration_snapshot_invalid: overconfidence_gap out of [-1, 1]")
    else:
        if any(v is not None for v in bin_fields) or any(v is None for v in cont_fields):
            raise PermissionError(
                "w6_calibration_segregation_violation: continuous snapshot must populate ONLY continuous metrics"
            )
        _validate_finite_num(raw["mae"], "mae", allow_zero=True)
        _validate_finite_num(raw["rmse"], "rmse", allow_zero=True)
        _validate_unit_float(raw["empirical_coverage"], "empirical_coverage")
        _validate_unit_float(raw["aggregate_interval_calibration_error"], "aggregate_interval_calibration_error")
        _validate_unit_float(raw["max_group_interval_error"], "max_group_interval_error")
        strata = raw["per_nominal_coverage_stats"]
        if not isinstance(strata, list) or not strata:
            raise PermissionError("w6_calibration_snapshot_invalid: missing per_nominal_coverage_stats")
        prev_nom = -1.0
        for st_item in strata:
            if not isinstance(st_item, Mapping):
                raise PermissionError("w6_calibration_snapshot_invalid: stratum must be mapping")
            _validate_exact_keys(
                st_item,
                frozenset({"nominal_coverage", "count", "empirical_coverage", "abs_error"}),
                "per_nominal_coverage_stats[]",
            )
            nom = float(_validate_finite_num(st_item["nominal_coverage"], "nominal_coverage", allow_zero=False))
            if nom not in VALID_NOMINAL_COVERAGES or nom <= prev_nom:
                raise PermissionError("w6_calibration_snapshot_invalid: unsorted or invalid nominal_coverage")
            prev_nom = nom
            _validate_positive_int(st_item["count"], "stratum.count")
            _validate_unit_float(st_item["empirical_coverage"], "stratum.empirical_coverage")
            _validate_unit_float(st_item["abs_error"], "stratum.abs_error")

    # Digest & Ed25519 signature verification via W6TrustBundle
    signed_core = {k: v for k, v in raw.items() if k != "calibration_snapshot_digest"}
    recomputed_digest = jcs_sha256(signed_core)
    if str(raw["calibration_snapshot_digest"]) != recomputed_digest:
        raise PermissionError("w6_calibration_snapshot_digest_mismatch")
    if expected_digest is not None and recomputed_digest != expected_digest:
        raise PermissionError("w6_calibration_snapshot_expected_digest_mismatch")
    if raw["signature_algorithm"] != "Ed25519":
        raise PermissionError("w6_calibration_snapshot_invalid_sig_alg")
    unsigned_core = {k: v for k, v in signed_core.items() if k != "signature"}
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_CALIBRATION_SNAPSHOT_V1,
        payload=unsigned_core,
        role="experience_synthesizer",
        agent_id=str(raw["synthesizer_id"]),
        key_id=str(raw["synthesizer_key_id"]),
        signature_hex=str(raw["signature"]),
        now_iso=now_iso,
    )

    if require_calibrated and status != "CALIBRATED":
        raise PermissionError(
            f"w6_calibration_insufficient_evidence: snapshot {sid!r} has status={status!r}, reasons={reasons!r}"
        )

    return W6CalibrationSnapshot(
        snapshot_id=sid,
        project_id=proj,
        prediction_kind=pkind,
        sample_count=sample_count,
        independence_group_count=indep_count,
        status=status,
        abstain=bool(raw["abstain"]),
        insufficiency_reasons=tuple(str(r) for r in reasons),
        brier_score=float(raw["brier_score"]) if raw["brier_score"] is not None else None,
        ece=float(raw["ece"]) if raw["ece"] is not None else None,
        overconfidence_gap=float(raw["overconfidence_gap"]) if raw["overconfidence_gap"] is not None else None,
        mae=float(raw["mae"]) if raw["mae"] is not None else None,
        rmse=float(raw["rmse"]) if raw["rmse"] is not None else None,
        empirical_coverage=float(raw["empirical_coverage"]) if raw["empirical_coverage"] is not None else None,
        per_nominal_coverage_stats=(
            tuple(MappingProxyType(dict(s)) for s in raw["per_nominal_coverage_stats"])
            if raw["per_nominal_coverage_stats"] is not None
            else None
        ),
        aggregate_interval_calibration_error=(
            float(raw["aggregate_interval_calibration_error"])
            if raw["aggregate_interval_calibration_error"] is not None
            else None
        ),
        max_group_interval_error=(
            float(raw["max_group_interval_error"])
            if raw["max_group_interval_error"] is not None
            else None
        ),
        matched_episode_digests=tuple(str(d) for d in matched_digs),
        computed_at=str(raw["computed_at"]),
        synthesizer_id=str(raw["synthesizer_id"]),
        synthesizer_key_id=str(raw["synthesizer_key_id"]),
        signature_algorithm="Ed25519",
        signature=str(raw["signature"]),
        calibration_snapshot_digest=recomputed_digest,
    )


def _extract_observed_binary_outcome(
    *,
    target_observable: str,
    episode: Mapping[str, Any],
    indexed_rec: Mapping[str, Any],
) -> int:
    """Deterministically extract binary observed outcome `y in {0, 1}` from verified W5 metrics & episode outcome."""
    if target_observable not in VALID_BINARY_OBSERVABLES:
        raise PermissionError(f"w6_calibration_unsupported_binary_observable: {target_observable!r}")
    outcome_status = str(episode["outcome_status"])
    if target_observable in ("hypothesis_verified", "criterion_met"):
        return 1 if outcome_status == "VERIFIED_POSITIVE" else 0

    # `beats_negative_control`: check actual verified `experiment_metrics_output.json` primary metric vs negative control
    w5a = indexed_rec.get("w5_artifacts")
    if not isinstance(w5a, Mapping) or not isinstance(w5a.get("metrics_output_utf8"), str):
        raise PermissionError("w6_calibration_missing_verified_metrics_artifact")
    m_obj = parse_strict_json(w5a["metrics_output_utf8"])
    if not isinstance(m_obj, Mapping):
        raise PermissionError("w6_calibration_invalid_metrics_artifact")
    metrics_list = m_obj.get("metrics") or []
    ctrls_list = m_obj.get("control_observations") or []
    if not metrics_list or not ctrls_list:
        return 1 if outcome_status == "VERIFIED_POSITIVE" else 0
    m0 = metrics_list[0]
    c0 = ctrls_list[0]
    mval = float(_validate_finite_num(m0["value"], "metrics[0].value", allow_zero=True))
    cval = float(_validate_finite_num(c0["observed_value"], "control_observations[0].observed_value", allow_zero=True))
    mname = str(m0.get("name", ""))
    # Lower is better for brier_score; higher is better for holdout_f1 & other ratio metrics
    beats = (mval < cval) if mname == "brier_score" else (mval > cval)
    return 1 if (beats and outcome_status == "VERIFIED_POSITIVE") else 0


def _compute_equal_width_ece(pairs: list[tuple[float, int]], *, num_bins: int = 5) -> float:
    """Exact W6-0 Section 7.1 5-bin equal-width Expected Calibration Error over `[0.0, 0.2), ..., [0.8, 1.0]`."""
    n = len(pairs)
    bins: list[list[tuple[float, int]]] = [[] for _ in range(num_bins)]
    for p, y in pairs:
        idx = min(num_bins - 1, int(math.floor(p * num_bins)))
        bins[idx].append((p, y))
    terms: list[float] = []
    for b in bins:
        if not b:
            continue
        mean_p = math.fsum(x[0] for x in b) / len(b)
        mean_y = math.fsum(float(x[1]) for x in b) / len(b)
        terms.append((len(b) / n) * abs(mean_p - mean_y))
    return round(math.fsum(terms), 6)


class UncertaintyCalibrator:
    """Strictly segregated W6-C calibrator persisting signed snapshots in `W6ExperienceStore.w6_episode_events`."""

    def __init__(
        self,
        *,
        memory_index: EvidenceMemoryIndex,
        contradiction_engine: ContradictionEngine,
        allowed_projects: frozenset[str],
        synthesizer_id: str,
        synthesizer_private_key_seed_hex: str,
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        self._idx = memory_index
        self._exp = memory_index.experience_store
        self._mem = memory_index.memory_store
        self._w6_tb = memory_index.w6_trust_bundle
        self._contra = contradiction_engine
        self._allowed_projects = frozenset(allowed_projects)
        self._synth_id = validate_canonical_agent_id(synthesizer_id, "synthesizer_id", forbid_placeholders=True)
        self._synth_priv = synthesizer_private_key_seed_hex
        self._synth_pub = _pubkey_hex_from_seed_hex(synthesizer_private_key_seed_hex)
        self._synth_kid = derive_key_id(self._synth_pub)
        self._clock = clock or _utc_now_iso

    def _now(self) -> str:
        ts = self._clock()
        _parse_iso_utc(ts, "clock_now")
        return ts

    def _check_project(self, project_id: str) -> str:
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        return proj

    def _collect_verified_prediction_pairs(
        self,
        *,
        project_id: str,
        prediction_kind: str,
        episode_ids: tuple[str, ...] | list[str],
        target_hypothesis_id: str | None,
        now_iso: str,
    ) -> tuple[list[dict[str, Any]], set[str], list[str]]:
        """Cryptographically load & verify every (episode, PreRegisteredPrediction v1, indexed W5 record) tuple."""
        if prediction_kind not in VALID_PREDICTION_KINDS:
            raise ValueError(f"unsupported prediction_kind: {prediction_kind!r}")
        if not episode_ids:
            return [], set(), ["zero_episodes_supplied"]

        dedup_eids: list[str] = []
        seen_eids: set[str] = set()
        for raw_eid in episode_ids:
            eid = _validate_w6_id(raw_eid, "episode_id")
            if eid in seen_eids:
                raise ValueError(f"duplicate episode_id in calibration input: {eid!r}")
            seen_eids.add(eid)
            dedup_eids.append(eid)

        # Verify all indexed records in W6MemoryStore once (full W5 Telemetry v2 + artifact_manifests + Attestation check!)
        verified_indexed = {
            str(rec["episode_id"]): rec
            for rec in self._idx.list_verified_episodes(project_id=project_id)
        }
        unresolved_contras = self._contra.list_contradictions(project_id=project_id, only_unresolved=True)
        unresolved_high_by_hyp: dict[str, list[str]] = {}
        for uc in unresolved_contras:
            if str(uc.get("severity")) == "HIGH":
                unresolved_high_by_hyp.setdefault(str(uc["target_hypothesis_id"]), []).append(str(uc["contradiction_id"]))

        collected: list[dict[str, Any]] = []
        indep_groups: set[str] = set()
        insuff_reasons: list[str] = []
        scoped_hyps: set[str] = set()
        if target_hypothesis_id is not None:
            scoped_hyps.add(_validate_node_id(target_hypothesis_id, "target_hypothesis_id"))

        with _linux_fd_guard():
            self._exp.verify_integrity(project_id=project_id)
            conn = self._exp._connect_verified()
            try:
                for eid in dedup_eids:
                    ep_row = self._exp._get_episode_row_on_conn(conn, project_id=project_id, episode_id=eid)
                    if ep_row is None:
                        raise KeyError(f"w6_calibration_episode_not_found: {eid!r}")
                    raw_ep, _, raw_prov = ep_row
                    ep = verify_cognitive_episode(raw_ep, trust_bundle=self._w6_tb, now_iso=now_iso)

                    # Hard rule (W6-I05, W6-I10): CLOSED_OPERATIONAL_FAILURE NEVER enters calibration as y=0!
                    if ep["state"] == "CLOSED_OPERATIONAL_FAILURE" or ep["epistemic_class"] == "operational_failure_record":
                        continue

                    # Honest epistemic abstention (W6-14, W6-I08): CLOSED_ABSTAINED (OOD / INSUFFICIENT_SUPPORT / etc.)
                    # forces honest INSUFFICIENT_EVIDENCE abstention rather than pretending calibration is valid!
                    if ep["state"] == "CLOSED_ABSTAINED" or ep["outcome_status"] == "EPISTEMIC_ABSTAIN":
                        insuff_reasons.append(
                            f"ood_or_abstained_episode:{eid}:{ep.get('failure_category') or 'EPISTEMIC_ABSTAIN'}"
                        )
                        continue

                    if (
                        ep["epistemic_class"] not in ("verified_execution_evidence", "negative_experience")
                        or ep["outcome_status"] not in ("VERIFIED_POSITIVE", "SCIENTIFIC_REFUTED")
                    ):
                        raise PermissionError(
                            f"w6_calibration_unverified_episode_rejected: episode {eid!r} has state={ep['state']!r}, "
                            f"epistemic_class={ep['epistemic_class']!r}, outcome_status={ep['outcome_status']!r}"
                        )
                    if raw_prov is None:
                        raise PermissionError(f"w6_calibration_missing_outcome_provenance: {eid!r}")
                    verify_outcome_provenance(raw_prov, episode=ep, trust_bundle=self._w6_tb, now_iso=now_iso)

                    # Load and cryptographically verify the ACTUAL signed PreRegisteredPrediction v1 envelope!
                    pred_digest = ep.get("signed_prediction_digest")
                    if not isinstance(pred_digest, str) or not _SHA256_LOWER_RE.fullmatch(pred_digest):
                        raise PermissionError(f"w6_calibration_missing_preregistered_prediction: {eid!r}")
                    pred_row = conn.execute(
                        "SELECT project_id, prediction_json FROM w6_predictions WHERE signed_prediction_digest = ?",
                        (pred_digest,),
                    ).fetchone()
                    if pred_row is None or str(pred_row[0]) != project_id:
                        raise PermissionError(f"w6_calibration_prediction_not_in_experience_store: {eid!r}")
                    pred = verify_preregistered_prediction(
                        json.loads(str(pred_row[1])), trust_bundle=self._w6_tb, now_iso=now_iso
                    )
                    if str(pred["episode_id"]) != eid or str(pred["project_id"]) != project_id:
                        raise PermissionError(f"w6_calibration_prediction_episode_mismatch: {eid!r}")
                    if str(pred["signed_prediction_digest"]) != pred_digest:
                        raise PermissionError(f"w6_calibration_prediction_digest_mismatch: {eid!r}")

                    # STRICT SEGREGATION (W6-I10): NEVER mix binary_event_probability & continuous_metric_interval!
                    if str(pred["prediction_kind"]) != prediction_kind:
                        raise PermissionError(
                            f"w6_calibration_mixed_prediction_kind_rejected: requested {prediction_kind!r}, "
                            f"but episode {eid!r} has {pred['prediction_kind']!r}"
                        )

                    ix_rec = verified_indexed.get(eid)
                    if ix_rec is None:
                        raise PermissionError(
                            f"w6_calibration_episode_not_indexed_in_memory: episode {eid!r} must be verified in EvidenceMemoryIndex"
                        )
                    if str(ix_rec["episode_digest"]) != str(ep["episode_digest"]):
                        raise PermissionError(f"w6_calibration_indexed_episode_digest_mismatch: {eid!r}")

                    # Verify pre-registration timing: prediction committed strictly BEFORE execution started!
                    w5a = ix_rec.get("w5_artifacts") or {}
                    rec_w5 = w5a.get("execution_receipt") or {}
                    started_at = rec_w5.get("started_at")
                    if not isinstance(started_at, str) or not started_at:
                        raise PermissionError(f"w6_calibration_missing_execution_started_at: {eid!r}")
                    if _parse_iso_utc(str(pred["committed_at"]), "pred.committed_at") > _parse_iso_utc(started_at, "receipt.started_at"):
                        raise PermissionError(
                            f"w6_calibration_post_hoc_prediction_rejected: episode {eid!r} committed_at > started_at"
                        )

                    diag = ix_rec.get("diagnostics") or {}
                    if diag.get("out_of_distribution") is True:
                        insuff_reasons.append(f"ood_detected:{eid}")
                    if diag.get("split_leakage_detected") is True:
                        insuff_reasons.append(f"split_leakage_detected:{eid}")

                    scoped_hyps.add(str(ix_rec["target_hypothesis_id"]))
                    scoped_hyps.add(str(pred["hypothesis_id"]))
                    for fp in ix_rec.get("origin_fingerprints") or ():
                        indep_groups.add(str(fp))

                    collected.append(
                        {
                            "episode_id": eid,
                            "episode_digest": str(ep["episode_digest"]),
                            "episode": ep,
                            "prediction": pred,
                            "indexed": ix_rec,
                        }
                    )
            finally:
                conn.close()

        # Check unresolved HIGH contradictions across scoped hypotheses (W6-14, W6-I08)
        for sh in sorted(scoped_hyps):
            high_cids = unresolved_high_by_hyp.get(sh)
            if high_cids:
                insuff_reasons.append(f"unresolved_high_contradictions:{sh}:{','.join(sorted(high_cids))}")

        return collected, indep_groups, insuff_reasons

    def _persist_snapshot(self, *, snapshot: W6CalibrationSnapshot, now_iso: str) -> W6CalibrationSnapshot:
        """Persist signed `W6CalibrationSnapshot` in `W6ExperienceStore.w6_episode_events` per `W6-ADR-01`."""
        snap_dict = snapshot.to_dict()
        ent_id = f"CAL:{snapshot.snapshot_id}"

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            self._exp._verify_integrity_on_conn(conn, project_id=snapshot.project_id)
            exists = conn.execute(
                """
                SELECT 1 FROM w6_episode_events
                WHERE project_id = ? AND episode_id = ? AND transition_id = ?
                """,
                (snapshot.project_id, ent_id, TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED),
            ).fetchone()
            if exists is not None:
                raise PermissionError(f"w6_calibration_snapshot_id_already_exists: {snapshot.snapshot_id!r}")
            idem_key = hashlib.sha256(
                f"{snapshot.project_id}|CAL|{snapshot.snapshot_id}|{snapshot.calibration_snapshot_digest}".encode("utf-8")
            ).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"
            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=snapshot.project_id,
                episode_id=ent_id,
                transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
                idempotency_key=idem_key,
                actor_id=self._synth_id,
                actor_role="experience_synthesizer",
                occurred_at=now_iso,
                payload={"calibration_snapshot": snap_dict},
                apply_fn=lambda _c: None,
                result=snapshot,
            )

        with _linux_fd_guard():
            _, _, stored = self._exp.run_atomic_event_tx(_prepare)
        return stored

    def _sign_and_build_snapshot(
        self,
        *,
        snapshot_id: str,
        project_id: str,
        prediction_kind: str,
        sample_count: int,
        independence_group_count: int,
        status: str,
        insufficiency_reasons: list[str],
        brier_score: float | None,
        ece: float | None,
        overconfidence_gap: float | None,
        mae: float | None,
        rmse: float | None,
        empirical_coverage: float | None,
        per_nominal_coverage_stats: list[dict[str, Any]] | None,
        aggregate_interval_calibration_error: float | None,
        max_group_interval_error: float | None,
        matched_episode_digests: list[str],
        now_iso: str,
    ) -> W6CalibrationSnapshot:
        self._w6_tb.resolve_active_pubkey(
            role="experience_synthesizer",
            agent_id=self._synth_id,
            key_id=self._synth_kid,
            now_iso=now_iso,
        )
        unsigned = {
            "contract": "factory.w6.calibration-snapshot",
            "contract_version": 1,
            "snapshot_id": snapshot_id,
            "project_id": project_id,
            "prediction_kind": prediction_kind,
            "sample_count": sample_count,
            "independence_group_count": independence_group_count,
            "status": status,
            "abstain": status == "INSUFFICIENT_EVIDENCE",
            "insufficiency_reasons": list(insufficiency_reasons),
            "brier_score": brier_score,
            "ece": ece,
            "overconfidence_gap": overconfidence_gap,
            "mae": mae,
            "rmse": rmse,
            "empirical_coverage": empirical_coverage,
            "per_nominal_coverage_stats": per_nominal_coverage_stats,
            "aggregate_interval_calibration_error": aggregate_interval_calibration_error,
            "max_group_interval_error": max_group_interval_error,
            "matched_episode_digests": sorted(matched_episode_digests),
            "computed_at": now_iso,
            "synthesizer_id": self._synth_id,
            "synthesizer_key_id": self._synth_kid,
            "signature_algorithm": "Ed25519",
        }
        sig = _sign_obj(DOMAIN_W6_CALIBRATION_SNAPSHOT_V1, unsigned, self._synth_priv)
        signed_core = {**unsigned, "signature": sig}
        digest = jcs_sha256(signed_core)
        full = {**signed_core, "calibration_snapshot_digest": digest}
        verified = verify_calibration_snapshot(
            full,
            trust_bundle=self._w6_tb,
            now_iso=now_iso,
            expected_project_id=project_id,
            expected_prediction_kind=prediction_kind,
        )
        return self._persist_snapshot(snapshot=verified, now_iso=now_iso)

    def compute_binary_snapshot(
        self,
        *,
        project_id: str,
        snapshot_id: str,
        episode_ids: tuple[str, ...] | list[str],
        target_hypothesis_id: str | None = None,
        min_calibration_samples: int = 5,
    ) -> W6CalibrationSnapshot:
        """Compute & persist Mode A (`binary_event_probability`) calibration snapshot (Brier, 5-bin ECE, overconfidence)."""
        proj = self._check_project(project_id)
        sid = _validate_w6_id(snapshot_id, "snapshot_id")
        min_n = _validate_positive_int(min_calibration_samples, "min_calibration_samples")
        now_iso = self._now()

        items, indep_groups, reasons = self._collect_verified_prediction_pairs(
            project_id=proj,
            prediction_kind="binary_event_probability",
            episode_ids=episode_ids,
            target_hypothesis_id=target_hypothesis_id,
            now_iso=now_iso,
        )
        n = len(items)
        if n < min_n:
            reasons.append(f"insufficient_samples:{n}<{min_n}")
        if len(indep_groups) < 2:
            reasons.append(f"insufficient_independence_groups:{len(indep_groups)}<2")

        matched_digests = [it["episode_digest"] for it in items]
        if reasons:
            return self._sign_and_build_snapshot(
                snapshot_id=sid,
                project_id=proj,
                prediction_kind="binary_event_probability",
                sample_count=n,
                independence_group_count=len(indep_groups),
                status="INSUFFICIENT_EVIDENCE",
                insufficiency_reasons=sorted(set(reasons)),
                brier_score=None,
                ece=None,
                overconfidence_gap=None,
                mae=None,
                rmse=None,
                empirical_coverage=None,
                per_nominal_coverage_stats=None,
                aggregate_interval_calibration_error=None,
                max_group_interval_error=None,
                matched_episode_digests=matched_digests,
                now_iso=now_iso,
            )

        pairs: list[tuple[float, int]] = []
        for it in items:
            pred = it["prediction"]
            p = _validate_unit_float(pred["predicted_probability"], "predicted_probability")
            y = _extract_observed_binary_outcome(
                target_observable=str(pred["target_observable"]),
                episode=it["episode"],
                indexed_rec=it["indexed"],
            )
            pairs.append((p, y))

        brier = round(math.fsum((p - y) ** 2 for p, y in pairs) / n, 6)
        ece = _compute_equal_width_ece(pairs, num_bins=5)
        mean_p = math.fsum(p for p, _ in pairs) / n
        mean_y = math.fsum(float(y) for _, y in pairs) / n
        overconf = round(mean_p - mean_y, 6)

        return self._sign_and_build_snapshot(
            snapshot_id=sid,
            project_id=proj,
            prediction_kind="binary_event_probability",
            sample_count=n,
            independence_group_count=len(indep_groups),
            status="CALIBRATED",
            insufficiency_reasons=[],
            brier_score=brier,
            ece=ece,
            overconfidence_gap=overconf,
            mae=None,
            rmse=None,
            empirical_coverage=None,
            per_nominal_coverage_stats=None,
            aggregate_interval_calibration_error=None,
            max_group_interval_error=None,
            matched_episode_digests=matched_digests,
            now_iso=now_iso,
        )

    def compute_continuous_snapshot(
        self,
        *,
        project_id: str,
        snapshot_id: str,
        episode_ids: tuple[str, ...] | list[str],
        target_hypothesis_id: str | None = None,
        min_calibration_samples: int = 5,
        min_group_samples: int = 5,
    ) -> W6CalibrationSnapshot:
        """Compute & persist Mode B (`continuous_metric_interval`) stratified calibration snapshot (MAE, RMSE, coverage)."""
        proj = self._check_project(project_id)
        sid = _validate_w6_id(snapshot_id, "snapshot_id")
        min_n = _validate_positive_int(min_calibration_samples, "min_calibration_samples")
        min_g = _validate_positive_int(min_group_samples, "min_group_samples")
        now_iso = self._now()

        items, indep_groups, reasons = self._collect_verified_prediction_pairs(
            project_id=proj,
            prediction_kind="continuous_metric_interval",
            episode_ids=episode_ids,
            target_hypothesis_id=target_hypothesis_id,
            now_iso=now_iso,
        )
        n = len(items)
        if n < min_n:
            reasons.append(f"insufficient_samples:{n}<{min_n}")
        if len(indep_groups) < 2:
            reasons.append(f"insufficient_independence_groups:{len(indep_groups)}<2")

        # Extract & validate continuous observations and partition into exact nominal strata
        tuples_obs: list[tuple[float, float, float, float, float]] = []
        strata_map: dict[float, list[tuple[float, float, float, float, float]]] = {}
        for it in items:
            pred = it["prediction"]
            obs_name = str(pred["target_observable"])
            if obs_name not in VALID_CONTINUOUS_OBSERVABLES:
                raise PermissionError(f"w6_calibration_unsupported_continuous_observable: {obs_name!r}")
            point = float(_validate_finite_num(pred["predicted_point"], "predicted_point", allow_zero=True))
            lower = float(_validate_finite_num(pred["predicted_lower"], "predicted_lower", allow_zero=True))
            upper = float(_validate_finite_num(pred["predicted_upper"], "predicted_upper", allow_zero=True))
            nominal = float(_validate_finite_num(pred["nominal_coverage"], "nominal_coverage", allow_zero=False))
            if nominal not in VALID_NOMINAL_COVERAGES:
                raise PermissionError(f"w6_calibration_invalid_nominal_coverage: {nominal!r}")
            if not (lower <= point <= upper):
                raise PermissionError("w6_calibration_invalid_interval_bounds")
            metrics_map = (it["indexed"].get("diagnostics") or {}).get("metrics") or {}
            if obs_name not in metrics_map:
                raise PermissionError(
                    f"w6_calibration_missing_observed_continuous_metric: {obs_name!r} in {it['episode_id']!r}"
                )
            v_obs = float(_validate_finite_num(metrics_map[obs_name], f"observed.{obs_name}", allow_zero=True))
            row_t = (point, lower, upper, nominal, v_obs)
            tuples_obs.append(row_t)
            strata_map.setdefault(nominal, []).append(row_t)

        # Stratified per-nominal sufficiency rule (W6-0 Section 7.1 Mode B): zero cross-level cancellation!
        for nom_level in sorted(strata_map.keys()):
            g_cnt = len(strata_map[nom_level])
            if g_cnt < min_g:
                reasons.append(f"undersampled_nominal_stratum:{nom_level:.2f}:{g_cnt}<{min_g}")

        matched_digests = [it["episode_digest"] for it in items]
        if reasons:
            return self._sign_and_build_snapshot(
                snapshot_id=sid,
                project_id=proj,
                prediction_kind="continuous_metric_interval",
                sample_count=n,
                independence_group_count=len(indep_groups),
                status="INSUFFICIENT_EVIDENCE",
                insufficiency_reasons=sorted(set(reasons)),
                brier_score=None,
                ece=None,
                overconfidence_gap=None,
                mae=None,
                rmse=None,
                empirical_coverage=None,
                per_nominal_coverage_stats=None,
                aggregate_interval_calibration_error=None,
                max_group_interval_error=None,
                matched_episode_digests=matched_digests,
                now_iso=now_iso,
            )

        per_nom_stats: list[dict[str, Any]] = []
        weighted_err_terms: list[float] = []
        max_grp_err = 0.0
        for nom_level in sorted(strata_map.keys()):
            grp = strata_map[nom_level]
            n_g = len(grp)
            cov_g = round(math.fsum(1.0 for _, lo, hi, _, vo in grp if lo <= vo <= hi) / n_g, 6)
            abs_err_g = round(abs(cov_g - nom_level), 6)
            per_nom_stats.append(
                {
                    "nominal_coverage": nom_level,
                    "count": n_g,
                    "empirical_coverage": cov_g,
                    "abs_error": abs_err_g,
                }
            )
            weighted_err_terms.append((n_g / n) * abs_err_g)
            if abs_err_g > max_grp_err:
                max_grp_err = abs_err_g

        mae = round(math.fsum(abs(pt - vo) for pt, _, _, _, vo in tuples_obs) / n, 6)
        rmse = round(math.sqrt(math.fsum((pt - vo) ** 2 for pt, _, _, _, vo in tuples_obs) / n), 6)
        emp_cov = round(math.fsum(1.0 for _, lo, hi, _, vo in tuples_obs if lo <= vo <= hi) / n, 6)
        agg_ice = round(math.fsum(weighted_err_terms), 6)
        max_grp_err = round(max_grp_err, 6)

        return self._sign_and_build_snapshot(
            snapshot_id=sid,
            project_id=proj,
            prediction_kind="continuous_metric_interval",
            sample_count=n,
            independence_group_count=len(indep_groups),
            status="CALIBRATED",
            insufficiency_reasons=[],
            brier_score=None,
            ece=None,
            overconfidence_gap=None,
            mae=mae,
            rmse=rmse,
            empirical_coverage=emp_cov,
            per_nominal_coverage_stats=per_nom_stats,
            aggregate_interval_calibration_error=agg_ice,
            max_group_interval_error=max_grp_err,
            matched_episode_digests=matched_digests,
            now_iso=now_iso,
        )

    def compute_snapshot(
        self,
        *,
        project_id: str,
        snapshot_id: str,
        prediction_kind: str,
        episode_ids: tuple[str, ...] | list[str],
        target_hypothesis_id: str | None = None,
        min_calibration_samples: int = 5,
        min_group_samples: int = 5,
    ) -> W6CalibrationSnapshot:
        """Dispatch strictly to binary or continuous snapshot computation (never mixes kinds)."""
        if prediction_kind == "binary_event_probability":
            return self.compute_binary_snapshot(
                project_id=project_id,
                snapshot_id=snapshot_id,
                episode_ids=episode_ids,
                target_hypothesis_id=target_hypothesis_id,
                min_calibration_samples=min_calibration_samples,
            )
        if prediction_kind == "continuous_metric_interval":
            return self.compute_continuous_snapshot(
                project_id=project_id,
                snapshot_id=snapshot_id,
                episode_ids=episode_ids,
                target_hypothesis_id=target_hypothesis_id,
                min_calibration_samples=min_calibration_samples,
                min_group_samples=min_group_samples,
            )
        raise ValueError(f"unsupported prediction_kind: {prediction_kind!r}")

    def list_verified_snapshots(self, *, project_id: str) -> list[W6CalibrationSnapshot]:
        """Deterministically replay and cryptographically re-verify all `W6CalibrationSnapshot` events."""
        proj = self._check_project(project_id)
        now_iso = self._now()
        evs = _replay_stage_c_events(
            experience_store=self._exp,
            project_id=proj,
            transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
        )
        out: list[W6CalibrationSnapshot] = []
        for ev in evs:
            snap_raw = ev["payload"].get("calibration_snapshot")
            if not isinstance(snap_raw, Mapping):
                raise PermissionError("w6_calibration_event_replay_corrupted")
            out.append(
                verify_calibration_snapshot(
                    snap_raw,
                    trust_bundle=self._w6_tb,
                    now_iso=now_iso,
                    expected_project_id=proj,
                )
            )
        return out

    def get_verified_snapshot(
        self,
        *,
        project_id: str,
        calibration_snapshot_digest: str,
        expected_prediction_kind: str | None = None,
        require_calibrated: bool = False,
    ) -> W6CalibrationSnapshot:
        """Load & re-verify a single `W6CalibrationSnapshot` by exact digest via `W6ExperienceStore` event replay."""
        proj = self._check_project(project_id)
        dig = _validate_lower_hex(calibration_snapshot_digest, _SHA256_LOWER_RE, "calibration_snapshot_digest")
        now_iso = self._now()
        evs = _replay_stage_c_events(
            experience_store=self._exp,
            project_id=proj,
            transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
        )
        for ev in evs:
            snap_raw = ev["payload"].get("calibration_snapshot")
            if isinstance(snap_raw, Mapping) and str(snap_raw.get("calibration_snapshot_digest")) == dig:
                return verify_calibration_snapshot(
                    snap_raw,
                    trust_bundle=self._w6_tb,
                    now_iso=now_iso,
                    expected_project_id=proj,
                    expected_prediction_kind=expected_prediction_kind,
                    expected_digest=dig,
                    require_calibrated=require_calibrated,
                )
        raise KeyError(f"w6_calibration_snapshot_not_found: {dig!r} in project {proj!r}")


# ---------------------------------------------------------------------------
# 3. Deterministic ExperimentPrioritizer (W6-15, W6-16, W6-I05, P1-4)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ExperimentCandidate:
    """Typed candidate experiment input for deterministic `ExperimentPrioritizer.prioritize()`."""

    candidate_id: str
    target_hypothesis_ids: tuple[str, ...]
    domains: tuple[str, ...]
    constraints: tuple[str, ...]
    tool_id: str
    tool_version: str
    feature_schema_signature: str
    protocol_sig: str
    p_prior: float
    estimated_cost_usd: float
    risk_score: float
    resolves_contradiction_ids: tuple[str, ...] = ()
    sensitivity: float = 0.85
    specificity: float = 0.85
    new_rationale: str | None = None
    rationale_change_refs: tuple[str, ...] = ()


def _binary_entropy(p: float) -> float:
    if p <= 0.0 or p >= 1.0:
        return 0.0
    return -(p * math.log2(p) + (1.0 - p) * math.log2(1.0 - p))


def compute_expected_information_gain(
    *, p_prior: float, sensitivity: float = 0.85, specificity: float = 0.85
) -> float:
    """Exact Bayesian binary-entropy Value of Information (`VoI`) per W6-0 Section 7.2 & P1-4."""
    p = _validate_unit_float(p_prior, "p_prior")
    sens = float(_validate_finite_num(sensitivity, "sensitivity", allow_zero=False))
    spec = float(_validate_finite_num(specificity, "specificity", allow_zero=False))
    if not (0.5 <= sens <= 1.0) or not (0.5 <= spec <= 1.0):
        raise ValueError(f"sensitivity ({sens}) and specificity ({spec}) must lie in [0.5, 1.0]")
    p_obs1 = p * sens + (1.0 - p) * (1.0 - spec)
    p_obs0 = 1.0 - p_obs1
    p_h1 = (p * sens / p_obs1) if p_obs1 > 0.0 else p
    p_h0 = (p * (1.0 - sens) / p_obs0) if p_obs0 > 0.0 else p
    exp_post_ent = p_obs1 * _binary_entropy(p_h1) + p_obs0 * _binary_entropy(p_h0)
    return round(max(0.0, _binary_entropy(p) - exp_post_ent), 6)


_RATIONALE_REF_PATTERNS: Mapping[str, re.Pattern[str]] = MappingProxyType(
    {
        "refuted_episode": re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$"),
        "contradiction": re.compile(r"^[A-Z0-9][A-Z0-9._:-]{1,119}$"),
        "protocol_delta": _SHA256_LOWER_RE,
        "hypothesis_node": re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{1,127}$"),
        "calibration_snapshot": _SHA256_LOWER_RE,
    }
)


_PROTOCOL_REVISION_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "revision_id",
        "project_id",
        "refuted_episode_id",
        "refuted_episode_digest",
        "refuted_experiment_spec_digest",
        "target_hypothesis_id",
        "new_protocol_sig",
        "protocol_changes",
        "rationale",
        "author_role",
        "author_id",
        "author_key_id",
        "w6_trust_bundle_digest",
        "signature_algorithm",
        "recorded_at",
        "signature",
        "revision_digest",
    }
)


def _validate_protocol_changes(protocol_changes: Sequence[Mapping[str, Any]]) -> list[dict[str, str]]:
    """Validate structured protocol change entries (`field`, `old`, `new` with `old != new`)."""
    if not protocol_changes:
        raise ValueError("protocol_changes must be non-empty")
    out: list[dict[str, str]] = []
    seen_fields: set[str] = set()
    for ch in protocol_changes:
        if not isinstance(ch, Mapping):
            raise ValueError("each protocol_change must be a mapping")
        _validate_exact_keys(ch, frozenset({"field", "old", "new"}), "protocol_change")
        fld = _validate_nonempty_trimmed(ch["field"], "protocol_change.field")
        old_v = _validate_nonempty_trimmed(ch["old"], "protocol_change.old")
        new_v = _validate_nonempty_trimmed(ch["new"], "protocol_change.new")
        if old_v == new_v:
            raise ValueError(f"protocol_change for {fld!r} must have old != new")
        if fld in seen_fields:
            raise ValueError(f"duplicate protocol_change field: {fld!r}")
        seen_fields.add(fld)
        out.append({"field": fld, "old": old_v, "new": new_v})
    out.sort(key=lambda d: d["field"])
    return out


def verify_protocol_revision(
    revision: Mapping[str, Any],
    *,
    trust_bundle: W6TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Cryptographically verify a persisted `W6ProtocolRevision` record (Ed25519 signature + digest + non-trivial delta)."""
    raw = _unfreeze_for_json(revision)
    if not isinstance(raw, dict):
        raise PermissionError("w6_protocol_revision_invalid: must be JSON object")
    try:
        _validate_exact_keys(raw, _PROTOCOL_REVISION_KEYS, "W6ProtocolRevision")
    except ValueError as exc:
        raise PermissionError(f"w6_protocol_revision_invalid: {exc}") from exc
    if raw["contract"] != "factory.w6.protocol-revision" or raw["contract_version"] != 1:
        raise PermissionError("w6_protocol_revision_invalid: wrong contract/version")
    proj = _validate_nonempty_trimmed(raw["project_id"], "project_id")
    if expected_project_id is not None and proj != expected_project_id:
        raise PermissionError("w6_project_isolation_violation: protocol revision project_id mismatch")
    if str(raw["w6_trust_bundle_digest"]) != trust_bundle.bundle_digest:
        raise PermissionError("w6_protocol_revision_trust_bundle_digest_mismatch")
    if raw["signature_algorithm"] != "Ed25519":
        raise PermissionError("w6_protocol_revision_invalid_sig_alg")
    role = str(raw["author_role"])
    if role not in ("episode_author", "experience_synthesizer"):
        raise PermissionError(f"w6_protocol_revision_invalid_author_role: {role!r}")

    _validate_w6_id(str(raw["revision_id"]), "revision_id")
    _validate_w6_id(str(raw["refuted_episode_id"]), "refuted_episode_id")
    ref_ep_dig = _validate_lower_hex(str(raw["refuted_episode_digest"]), _SHA256_LOWER_RE, "refuted_episode_digest")
    ref_spec_dig = _validate_lower_hex(
        str(raw["refuted_experiment_spec_digest"]), _SHA256_LOWER_RE, "refuted_experiment_spec_digest"
    )
    _validate_node_id(str(raw["target_hypothesis_id"]), "target_hypothesis_id")
    new_proto = _validate_nonempty_trimmed(raw["new_protocol_sig"], "new_protocol_sig")
    if new_proto in (ref_spec_dig, ref_ep_dig):
        raise PermissionError("w6_protocol_revision_unchanged_protocol")
    rat = _validate_nonempty_trimmed(raw["rationale"], "rationale")
    if len(rat) < 24 or rat.lower() in _FORBIDDEN_RATIONALE_PLACEHOLDERS:
        raise PermissionError("w6_protocol_revision_ungrounded_rationale")
    try:
        _validate_protocol_changes(raw["protocol_changes"])
    except ValueError as exc:
        raise PermissionError(f"w6_protocol_revision_invalid_changes: {exc}") from exc

    signed_core = {k: v for k, v in raw.items() if k != "revision_digest"}
    if str(raw["revision_digest"]) != jcs_sha256(signed_core):
        raise PermissionError("w6_protocol_revision_digest_mismatch")
    unsigned_core = {k: v for k, v in signed_core.items() if k != "signature"}
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_PROTOCOL_REVISION_V1,
        payload=unsigned_core,
        role=role,
        agent_id=str(raw["author_id"]),
        key_id=str(raw["author_key_id"]),
        signature_hex=str(raw["signature"]),
        now_iso=now_iso,
    )
    return raw


def protocol_delta_ref_from_revision(revision: Mapping[str, Any]) -> str:
    """Return canonical `protocol_delta:<revision_digest>` reference string for a persisted `W6ProtocolRevision`."""
    dig = _validate_lower_hex(str(revision.get("revision_digest", "")), _SHA256_LOWER_RE, "revision.revision_digest")
    return f"protocol_delta:{dig}"


def _verify_grounded_new_rationale(
    *,
    new_rationale: str | None,
    rationale_change_refs: tuple[str, ...],
    matched_refuted_records: Sequence[Mapping[str, Any]],
    candidate_hyps: tuple[str, ...],
    new_protocol_sig: str,
    verified_protocol_revisions: Mapping[str, Mapping[str, Any]],
    unresolved_contra_map: Mapping[str, str],
    all_contra_map: Mapping[str, str],
    registered_node_ids: frozenset[str],
    linked_nodes_by_hyp: Mapping[str, frozenset[str]],
    verified_snapshots_by_digest: Mapping[str, W6CalibrationSnapshot],
    episode_digests_by_hyp: Mapping[str, frozenset[str]],
) -> tuple[bool, str | None, list[str]]:
    """Strictly verify grounded `new_rationale` + store-backed, subject-matter-relevant `rationale_change_refs` (P1-2).

    Every ref MUST match `<kind>:<id>` and resolve to an actual, verified, project-scoped, subject-matter-relevant
    record in `W6ExperienceStore` / `W6MemoryStore`:
      - `refuted_episode:<episode_id>`: actual matched `CLOSED_REFUTED` episode for this candidate;
      - `protocol_delta:<revision_digest>`: persisted & Ed25519-verified `W6ProtocolRevision` in `W6ExperienceStore`
        matching a matched refuted episode's ID & digest, targeting one of `candidate_hyps`, with exact
        `new_protocol_sig` distinct from the refuted spec/episode digest;
      - `contradiction:<contradiction_id>`: real `ContradictionRecord` in `W6MemoryStore` targeting one of `candidate_hyps`;
      - `calibration_snapshot:<digest>`: persisted & Ed25519-verified `W6CalibrationSnapshot` whose
        `matched_episode_digests` intersects the verified episodes targeting `candidate_hyps` / matched refuted episodes;
      - `hypothesis_node:<node_id>`: registered node in `W6ExperienceStore` distinct from `matched_hyp_ids` AND directly
        linked via an edge in `w6_hypothesis_edges` to at least one matched refuted hypothesis node.
    Requires BOTH >= 1 verified `refuted_episode` ref AND >= 1 verified concrete change ref. Fails closed if ANY ref fails.
    """
    if not isinstance(new_rationale, str):
        return False, None, []
    cleaned = new_rationale.strip()
    if len(cleaned) < 24 or cleaned.lower() in _FORBIDDEN_RATIONALE_PLACEHOLDERS:
        return False, None, []
    if not rationale_change_refs:
        return False, None, []

    matched_by_ep_id: dict[str, Mapping[str, Any]] = {
        str(rec["episode_id"]): rec for rec in matched_refuted_records
    }
    matched_hyp_ids: set[str] = {str(rec["target_hypothesis_id"]) for rec in matched_refuted_records}
    cand_hyp_set = set(candidate_hyps)

    # Forbid unchanged protocol_sig == refuted experiment_spec_digest or episode_digest unconditionally
    relevant_ep_digests: set[str] = set()
    for rec in matched_refuted_records:
        relevant_ep_digests.add(str(rec["episode_digest"]))
        ep_obj = rec.get("episode")
        if isinstance(ep_obj, Mapping):
            if new_protocol_sig in (ep_obj.get("experiment_spec_digest"), ep_obj.get("episode_digest")):
                return False, None, []
    for h in cand_hyp_set:
        relevant_ep_digests.update(episode_digests_by_hyp.get(h, frozenset()))

    linked_to_matched_hyps: set[str] = set()
    for mh in matched_hyp_ids:
        linked_to_matched_hyps.update(linked_nodes_by_hyp.get(mh, frozenset()))

    verified_refs: list[str] = []
    seen_refs: set[str] = set()
    has_refuted_ep_ref = False
    has_concrete_change_ref = False

    for raw_ref in rationale_change_refs:
        if not isinstance(raw_ref, str):
            return False, None, []
        ref = raw_ref.strip()
        if ":" not in ref:
            return False, None, []
        kind, val = ref.split(":", 1)
        pat = _RATIONALE_REF_PATTERNS.get(kind)
        if pat is None or not pat.fullmatch(val):
            return False, None, []
        if ref in seen_refs:
            continue
        seen_refs.add(ref)

        if kind == "refuted_episode":
            if val not in matched_by_ep_id:
                return False, None, []
            has_refuted_ep_ref = True
        elif kind == "protocol_delta":
            rev = verified_protocol_revisions.get(val)
            if rev is None:
                return False, None, []
            rev_ep_id = str(rev["refuted_episode_id"])
            matched_rec = matched_by_ep_id.get(rev_ep_id)
            if matched_rec is None:
                return False, None, []
            if (
                str(rev["refuted_episode_digest"]) != str(matched_rec["episode_digest"])
                or str(rev["target_hypothesis_id"]) not in cand_hyp_set
                or str(rev["new_protocol_sig"]) != new_protocol_sig
            ):
                return False, None, []
            has_concrete_change_ref = True
        elif kind == "contradiction":
            c_hyp = unresolved_contra_map.get(val) or all_contra_map.get(val)
            if c_hyp is None or c_hyp not in cand_hyp_set:
                return False, None, []
            has_concrete_change_ref = True
        elif kind == "calibration_snapshot":
            snap_obj = verified_snapshots_by_digest.get(val)
            if snap_obj is None:
                return False, None, []
            if not (set(snap_obj.matched_episode_digests) & relevant_ep_digests):
                return False, None, []
            has_concrete_change_ref = True
        elif kind == "hypothesis_node":
            if val not in registered_node_ids or val in matched_hyp_ids or val not in linked_to_matched_hyps:
                return False, None, []
            has_concrete_change_ref = True
        else:  # pragma: no cover - guarded by _RATIONALE_REF_PATTERNS
            return False, None, []

        verified_refs.append(ref)

    if not (has_refuted_ep_ref and has_concrete_change_ref):
        return False, None, []
    return True, cleaned, sorted(verified_refs)


class ExperimentPrioritizer:
    """Deterministic VoI + anti-repeat experiment prioritizer (zero execution/authorization authority)."""

    def __init__(
        self,
        *,
        memory_index: EvidenceMemoryIndex,
        contradiction_engine: ContradictionEngine,
        allowed_projects: frozenset[str],
        actor_id: str = "W6-PRIORITIZER-1",
        cost_weight: float = 0.20,
        risk_weight: float = 0.25,
        contradiction_bonus: float = 0.25,
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        self._idx = memory_index
        self._exp = memory_index.experience_store
        self._w6_tb = memory_index.w6_trust_bundle
        self._contra = contradiction_engine
        self._allowed_projects = frozenset(allowed_projects)
        self._actor_id = validate_canonical_agent_id(actor_id, "actor_id", forbid_placeholders=True)
        self._cost_weight = _validate_unit_float(cost_weight, "cost_weight")
        self._risk_weight = _validate_unit_float(risk_weight, "risk_weight")
        self._contra_bonus = _validate_unit_float(contradiction_bonus, "contradiction_bonus")
        self._clock = clock or _utc_now_iso

    def _now(self) -> str:
        ts = self._clock()
        _parse_iso_utc(ts, "clock_now")
        return ts

    def _check_project(self, project_id: str) -> str:
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        return proj

    def _verify_bound_snapshot_in_store(
        self, *, project_id: str, calibration_snapshot_digest: str, now_iso: str
    ) -> W6CalibrationSnapshot:
        dig = _validate_lower_hex(calibration_snapshot_digest, _SHA256_LOWER_RE, "calibration_snapshot_digest")
        evs = _replay_stage_c_events(
            experience_store=self._exp,
            project_id=project_id,
            transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
        )
        for ev in evs:
            snap_raw = ev["payload"].get("calibration_snapshot")
            if isinstance(snap_raw, Mapping) and str(snap_raw.get("calibration_snapshot_digest")) == dig:
                return verify_calibration_snapshot(
                    snap_raw,
                    trust_bundle=self._w6_tb,
                    now_iso=now_iso,
                    expected_project_id=project_id,
                    expected_digest=dig,
                )
        raise PermissionError(
            f"w6_prioritizer_missing_or_unverified_calibration_snapshot: {dig!r} not found in W6ExperienceStore"
        )

    def register_protocol_revision(
        self,
        *,
        project_id: str,
        revision_id: str,
        refuted_episode_id: str,
        new_protocol_sig: str,
        protocol_changes: Sequence[Mapping[str, Any]],
        rationale: str,
        author_role: str,
        author_id: str,
        author_private_key_seed_hex: str,
    ) -> dict[str, Any]:
        """Persist an Ed25519-signed `W6ProtocolRevision` event in `W6ExperienceStore.w6_episode_events` (W6-ADR-01, P1-2).

        Grounds `protocol_delta:<revision_digest>` references in an immutable, signed store record linked to a
        real `CLOSED_REFUTED` episode rather than allowing unpersisted free-form strings.
        """
        proj = self._check_project(project_id)
        rev_id = _validate_w6_id(revision_id, "revision_id")
        ref_eid = _validate_w6_id(refuted_episode_id, "refuted_episode_id")
        clean_proto = _validate_nonempty_trimmed(new_protocol_sig, "new_protocol_sig")
        clean_changes = _validate_protocol_changes(protocol_changes)
        clean_rat = _validate_nonempty_trimmed(rationale, "rationale")
        if len(clean_rat) < 24 or clean_rat.lower() in _FORBIDDEN_RATIONALE_PLACEHOLDERS:
            raise ValueError("rationale must be >= 24 characters and non-placeholder")
        if author_role not in ("episode_author", "experience_synthesizer"):
            raise ValueError(f"unsupported author_role for protocol revision: {author_role!r}")

        aid = validate_canonical_agent_id(author_id, "author_id", forbid_placeholders=True)
        apub = _pubkey_hex_from_seed_hex(author_private_key_seed_hex)
        akid = derive_key_id(apub)
        now_iso = self._now()
        self._w6_tb.resolve_active_pubkey(role=author_role, agent_id=aid, key_id=akid, now_iso=now_iso)

        # Verify refuted_episode_id exists as a real SCIENTIFIC_REFUTED episode in W6MemoryStore for this project!
        verified_eps = self._idx.list_verified_episodes(project_id=proj)
        ref_rec = next((r for r in verified_eps if str(r["episode_id"]) == ref_eid), None)
        if ref_rec is None:
            raise KeyError(f"w6_protocol_revision_refuted_episode_not_found: {ref_eid!r}")
        if (
            ref_rec.get("epistemic_class") != "negative_experience"
            or ref_rec.get("outcome_status") != "SCIENTIFIC_REFUTED"
            or ref_rec.get("is_operational_failure") is not False
        ):
            raise PermissionError(
                f"w6_protocol_revision_episode_not_scientifically_refuted: {ref_eid!r} "
                f"(status={ref_rec.get('outcome_status')!r})"
            )
        ref_ep = ref_rec["episode"]
        ref_ep_dig = str(ref_ep["episode_digest"])
        ref_spec_dig = str(ref_ep["experiment_spec_digest"])
        target_hyp = str(ref_rec["target_hypothesis_id"])
        if clean_proto in (ref_spec_dig, ref_ep_dig):
            raise ValueError("new_protocol_sig must differ from the refuted episode's experiment_spec_digest / episode_digest")

        ent_id = f"PROTO_REV:{rev_id}"

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            self._exp._verify_integrity_on_conn(conn, project_id=proj)
            exists = conn.execute(
                """
                SELECT 1 FROM w6_episode_events
                WHERE project_id = ? AND episode_id = ? AND transition_id = ?
                """,
                (proj, ent_id, TRANSITION_W6_PROTOCOL_REVISION_RECORDED),
            ).fetchone()
            if exists is not None:
                raise PermissionError(f"w6_protocol_revision_id_already_exists: {rev_id!r}")

            ep_row = self._exp._get_episode_row_on_conn(conn, project_id=proj, episode_id=ref_eid)
            if ep_row is None:
                raise PermissionError(f"w6_protocol_revision_refuted_episode_missing_in_store: {ref_eid!r}")
            stored_ep = verify_cognitive_episode(ep_row[0], trust_bundle=self._w6_tb, now_iso=now_iso)
            if str(stored_ep["episode_digest"]) != ref_ep_dig:
                raise PermissionError("w6_protocol_revision_refuted_episode_digest_mismatch")

            unsigned_rev = {
                "contract": "factory.w6.protocol-revision",
                "contract_version": 1,
                "revision_id": rev_id,
                "project_id": proj,
                "refuted_episode_id": ref_eid,
                "refuted_episode_digest": ref_ep_dig,
                "refuted_experiment_spec_digest": ref_spec_dig,
                "target_hypothesis_id": target_hyp,
                "new_protocol_sig": clean_proto,
                "protocol_changes": clean_changes,
                "rationale": clean_rat,
                "author_role": author_role,
                "author_id": aid,
                "author_key_id": akid,
                "w6_trust_bundle_digest": self._w6_tb.bundle_digest,
                "signature_algorithm": "Ed25519",
                "recorded_at": now_iso,
            }
            sig = _sign_obj(DOMAIN_W6_PROTOCOL_REVISION_V1, unsigned_rev, author_private_key_seed_hex)
            signed_core = {**unsigned_rev, "signature": sig}
            rev_doc = {**signed_core, "revision_digest": jcs_sha256(signed_core)}
            verify_protocol_revision(rev_doc, trust_bundle=self._w6_tb, now_iso=now_iso, expected_project_id=proj)

            idem_key = hashlib.sha256(
                f"{proj}|PROTO_REV|{rev_id}|{rev_doc['revision_digest']}".encode("utf-8")
            ).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"
            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=ent_id,
                transition_id=TRANSITION_W6_PROTOCOL_REVISION_RECORDED,
                idempotency_key=idem_key,
                actor_id=aid,
                actor_role=author_role,
                occurred_at=now_iso,
                payload={"protocol_revision": rev_doc},
                apply_fn=lambda _c: None,
                result=rev_doc,
            )

        with _linux_fd_guard():
            _, _, stored_rev = self._exp.run_atomic_event_tx(_prepare)
        return stored_rev

    def prioritize(
        self,
        *,
        project_id: str,
        plan_id: str,
        calibration_snapshot_digest: str,
        candidates: tuple[ExperimentCandidate, ...] | list[ExperimentCandidate],
        max_budget_usd: float = 0.0,
    ) -> dict[str, Any]:
        """Deterministically rank candidate experiments and persist `ExperimentPriorityPlan v1` in `W6ExperienceStore`."""
        proj = self._check_project(project_id)
        pid = _validate_w6_id(plan_id, "plan_id")
        budget = float(_validate_finite_num(max_budget_usd, "max_budget_usd", allow_zero=True))
        if budget < 0.0:
            raise ValueError("max_budget_usd must be >= 0.0")
        now_iso = self._now()

        # 1. Re-verify bound W6CalibrationSnapshot & load verified snapshots, persisted signed W6ProtocolRevisions,
        #    registered hypothesis nodes, and verified hypothesis-graph edges from W6ExperienceStore (zero implicit trust!).
        bound_snap = self._verify_bound_snapshot_in_store(
            project_id=proj,
            calibration_snapshot_digest=calibration_snapshot_digest,
            now_iso=now_iso,
        )
        verified_snapshots_by_digest: dict[str, W6CalibrationSnapshot] = {
            bound_snap.calibration_snapshot_digest: bound_snap
        }
        verified_protocol_revisions: dict[str, dict[str, Any]] = {}
        registered_node_ids: set[str] = set()
        linked_nodes_mut: dict[str, set[str]] = {}
        with _linux_fd_guard():
            conn_meta = self._exp._connect_verified()
            try:
                self._exp._verify_integrity_on_conn(conn_meta, project_id=proj)
                cal_evs = _replay_stage_c_events_on_conn(
                    conn_meta,
                    experience_store=self._exp,
                    project_id=proj,
                    transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
                )
                for cev in cal_evs:
                    sr = cev["payload"].get("calibration_snapshot")
                    if isinstance(sr, Mapping):
                        vs = verify_calibration_snapshot(
                            sr, trust_bundle=self._w6_tb, now_iso=now_iso, expected_project_id=proj
                        )
                        verified_snapshots_by_digest[vs.calibration_snapshot_digest] = vs
                rev_evs = _replay_stage_c_events_on_conn(
                    conn_meta,
                    experience_store=self._exp,
                    project_id=proj,
                    transition_id=TRANSITION_W6_PROTOCOL_REVISION_RECORDED,
                )
                for rev_ev in rev_evs:
                    rr = rev_ev["payload"].get("protocol_revision")
                    if not isinstance(rr, Mapping):
                        raise PermissionError("w6_protocol_revision_event_replay_corrupted")
                    v_rev = verify_protocol_revision(
                        rr, trust_bundle=self._w6_tb, now_iso=now_iso, expected_project_id=proj
                    )
                    verified_protocol_revisions[str(v_rev["revision_digest"])] = v_rev
                for nrow in conn_meta.execute(
                    "SELECT node_id FROM w6_hypothesis_nodes WHERE project_id = ?", (proj,)
                ).fetchall():
                    registered_node_ids.add(str(nrow[0]))
                for erow in conn_meta.execute(
                    "SELECT from_node_id, to_node_id FROM w6_hypothesis_edges WHERE project_id = ?", (proj,)
                ).fetchall():
                    fn, tn = str(erow[0]), str(erow[1])
                    if fn != tn:
                        linked_nodes_mut.setdefault(fn, set()).add(tn)
                        linked_nodes_mut.setdefault(tn, set()).add(fn)
            finally:
                conn_meta.close()
        registered_node_ids_f = frozenset(registered_node_ids)
        linked_nodes_by_hyp: dict[str, frozenset[str]] = {
            k: frozenset(v) for k, v in linked_nodes_mut.items()
        }

        # 2. Load verified indexed episodes (strictly separating CLOSED_REFUTED from CLOSED_OPERATIONAL_FAILURE!)
        #    and contradictions from W6MemoryStore.
        verified_eps = self._idx.list_verified_episodes(project_id=proj)
        refuted_by_approach_sig: dict[str, list[dict[str, Any]]] = {}
        ep_digests_by_hyp_mut: dict[str, set[str]] = {}
        for rec in verified_eps:
            ep_digests_by_hyp_mut.setdefault(str(rec["target_hypothesis_id"]), set()).add(str(rec["episode_digest"]))
            # Hard invariant (W6-I05, W6-16): ONLY scientific refutation (`CLOSED_REFUTED` / `SCIENTIFIC_REFUTED`),
            # NEVER `CLOSED_OPERATIONAL_FAILURE`!
            if (
                rec.get("epistemic_class") == "negative_experience"
                and rec.get("outcome_status") == "SCIENTIFIC_REFUTED"
                and rec.get("is_operational_failure") is False
            ):
                refuted_by_approach_sig.setdefault(str(rec["approach_signature"]), []).append(rec)
        episode_digests_by_hyp: dict[str, frozenset[str]] = {
            k: frozenset(v) for k, v in ep_digests_by_hyp_mut.items()
        }

        all_contras = self._contra.list_contradictions(project_id=proj, only_unresolved=False)
        unresolved_contras = [c for c in all_contras if str(c.get("resolution_status")) == "UNRESOLVED"]
        all_contra_map: dict[str, str] = {
            str(c["contradiction_id"]): str(c["target_hypothesis_id"]) for c in all_contras
        }
        unresolved_contra_map: dict[str, str] = {
            str(c["contradiction_id"]): str(c["target_hypothesis_id"]) for c in unresolved_contras
        }
        unresolved_high_map: dict[str, str] = {
            str(c["contradiction_id"]): str(c["target_hypothesis_id"])
            for c in unresolved_contras
            if str(c.get("severity")) == "HIGH"
        }

        seen_cids: set[str] = set()
        scored_rows: list[tuple[bool, float, float, float, float, str, dict[str, Any]]] = []
        abstain_reasons: list[str] = []
        executable_count = 0
        blocked_count = 0
        over_budget_count = 0

        for cand in candidates:
            if not isinstance(cand, ExperimentCandidate):
                raise TypeError("candidates must contain ExperimentCandidate instances")
            cid = _validate_w6_id(cand.candidate_id, "candidate_id")
            if cid in seen_cids:
                raise ValueError(f"duplicate candidate_id: {cid!r}")
            seen_cids.add(cid)

            if not cand.target_hypothesis_ids:
                raise ValueError(f"candidate {cid!r} must have >= 1 target_hypothesis_ids")
            hyps = tuple(sorted({_validate_node_id(h, "target_hypothesis_id") for h in cand.target_hypothesis_ids}))
            doms = tuple(sorted(set(str(d) for d in cand.domains)))
            if not doms or any(d not in VALID_W6_DOMAINS for d in doms):
                raise ValueError(f"candidate {cid!r} has invalid domains: {cand.domains!r}")
            cons = tuple(sorted(set(_validate_nonempty_trimmed(c, "constraint") for c in cand.constraints)))
            tid = _validate_nonempty_trimmed(cand.tool_id, "tool_id")
            tver = _validate_nonempty_trimmed(cand.tool_version, "tool_version")
            fsig = _validate_lower_hex(cand.feature_schema_signature, _SHA256_LOWER_RE, "feature_schema_signature")
            clean_proto_sig = _validate_nonempty_trimmed(cand.protocol_sig, "protocol_sig")

            cost = float(_validate_finite_num(cand.estimated_cost_usd, "estimated_cost_usd", allow_zero=True))
            if cost < 0.0:
                raise ValueError(f"candidate {cid!r} estimated_cost_usd must be >= 0.0")
            risk = _validate_unit_float(cand.risk_score, "risk_score")
            voi = compute_expected_information_gain(
                p_prior=cand.p_prior,
                sensitivity=cand.sensitivity,
                specificity=cand.specificity,
            )

            # Anti-repeat check against CLOSED_REFUTED approaches (never CLOSED_OPERATIONAL_FAILURE!)
            pseudo_ep = {
                "context_profile": {
                    "tool_id": tid,
                    "tool_version": tver,
                    "feature_schema_signature": fsig,
                    "domains": list(doms),
                    "constraints": list(cons),
                }
            }
            matched_refuted_records: list[dict[str, Any]] = []
            for h in hyps:
                sig_h = _compute_approach_signature(target_hypothesis_id=h, episode=pseudo_ep)
                matched_refuted_records.extend(refuted_by_approach_sig.get(sig_h, ()))
            matches_refuted = len(matched_refuted_records) > 0
            if matches_refuted:
                grounded_ok, clean_rat, verified_refs = _verify_grounded_new_rationale(
                    new_rationale=cand.new_rationale,
                    rationale_change_refs=cand.rationale_change_refs,
                    matched_refuted_records=matched_refuted_records,
                    candidate_hyps=hyps,
                    new_protocol_sig=clean_proto_sig,
                    verified_protocol_revisions=verified_protocol_revisions,
                    unresolved_contra_map=unresolved_contra_map,
                    all_contra_map=all_contra_map,
                    registered_node_ids=registered_node_ids_f,
                    linked_nodes_by_hyp=linked_nodes_by_hyp,
                    verified_snapshots_by_digest=verified_snapshots_by_digest,
                    episode_digests_by_hyp=episode_digests_by_hyp,
                )
                if grounded_ok:
                    ar_status = "ALLOWED_WITH_NEW_RATIONALE"
                    out_rat: str | None = clean_rat
                    out_refs = verified_refs
                else:
                    ar_status = "BLOCKED_REFUTED_NO_NEW_RATIONALE"
                    out_rat = (
                        cand.new_rationale.strip()
                        if isinstance(cand.new_rationale, str) and cand.new_rationale.strip()
                        else None
                    )
                    out_refs = []
            else:
                ar_status = "CLEAR"
                out_rat = (
                    cand.new_rationale.strip()
                    if isinstance(cand.new_rationale, str) and cand.new_rationale.strip()
                    else None
                )
                out_refs = []

            # Verify unresolved HIGH contradictions actually exist in W6MemoryStore for this project & target hypotheses
            cand_contras = tuple(sorted({_validate_w6_id(x, "resolves_contradiction_id") for x in cand.resolves_contradiction_ids}))
            discriminates_verified_high = any(
                cid_ref in unresolved_high_map and unresolved_high_map[cid_ref] in hyps
                for cid_ref in cand_contras
            )
            bonus = self._contra_bonus if discriminates_verified_high else 0.0

            over_budget = cost > budget
            if over_budget:
                norm_cost = 1.0
                over_budget_count += 1
            elif budget == 0.0:
                norm_cost = 0.0
            else:
                norm_cost = round(min(1.0, cost / budget), 6)

            is_blocked = ar_status == "BLOCKED_REFUTED_NO_NEW_RATIONALE"
            if is_blocked:
                blocked_count += 1

            is_executable = (not is_blocked) and (not over_budget)
            if is_executable:
                executable_count += 1
            prio = round(voi + bonus - self._cost_weight * norm_cost - self._risk_weight * risk, 6)

            item_doc = {
                "candidate_id": cid,
                "target_hypothesis_ids": list(hyps),
                "resolves_contradiction_ids": list(cand_contras),
                "expected_info_gain": voi,
                "estimated_cost_usd": round(cost, 6),
                "risk_score": round(risk, 6),
                "priority_score": prio,
                "anti_repeat_status": ar_status,
                "new_rationale": out_rat,
                "rationale_change_refs": out_refs,
            }
            scored_rows.append((is_executable, prio, voi, cost, risk, cid, item_doc))

        # Deterministic ranking per P1-4: executable first, then (-priority_score, -expected_info_gain, cost, risk, candidate_id)
        scored_rows.sort(key=lambda r: (0 if r[0] else 1, -r[1], -r[2], r[3], r[4], r[5]))
        ranked_docs = [r[6] for r in scored_rows]

        if not candidates:
            abstain_reasons.append("no_candidates_provided")
        elif executable_count == 0:
            if blocked_count > 0:
                abstain_reasons.append("all_or_remaining_candidates_blocked_by_anti_repeat_guard")
            if over_budget_count > 0:
                abstain_reasons.append("all_or_remaining_candidates_exceed_max_budget_usd")
        abstain_rec = len(abstain_reasons) > 0

        core = {
            "contract": "factory.w6.experiment-priority-plan",
            "contract_version": 1,
            "plan_id": pid,
            "project_id": proj,
            "calibration_snapshot_digest": bound_snap.calibration_snapshot_digest,
            "ranked_candidates": ranked_docs,
            "abstain_recommended": abstain_rec,
            "abstain_reasons": abstain_reasons,
            "planned_at": now_iso,
        }
        full_plan = validate_w6c_contract(
            {**core, "plan_digest": jcs_sha256(core)},
            schema_key="factory.w6.experiment-priority-plan",
        )

        # Persist append-only in W6ExperienceStore.w6_episode_events (W6-ADR-01)
        ent_id = f"PLAN:{pid}"

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            self._exp._verify_integrity_on_conn(conn, project_id=proj)
            exists = conn.execute(
                """
                SELECT 1 FROM w6_episode_events
                WHERE project_id = ? AND episode_id = ? AND transition_id = ?
                """,
                (proj, ent_id, TRANSITION_W6_PRIORITY_PLAN_RECORDED),
            ).fetchone()
            if exists is not None:
                raise PermissionError(f"w6_priority_plan_id_already_exists: {pid!r}")
            idem_key = hashlib.sha256(
                f"{proj}|PLAN|{pid}|{full_plan['plan_digest']}".encode("utf-8")
            ).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"
            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=ent_id,
                transition_id=TRANSITION_W6_PRIORITY_PLAN_RECORDED,
                idempotency_key=idem_key,
                actor_id=self._actor_id,
                actor_role="experiment_prioritizer",
                occurred_at=now_iso,
                payload={"priority_plan": full_plan},
                apply_fn=lambda _c: None,
                result=full_plan,
            )

        with _linux_fd_guard():
            _, _, stored_plan = self._exp.run_atomic_event_tx(_prepare)
        return stored_plan


# ---------------------------------------------------------------------------
# 4. Independent 4-Role LearningReviewGate (W6-17, W6-I02, W6-I09, P0-2, P0-3)
# ---------------------------------------------------------------------------


def compute_expected_stage3_verdict(
    *,
    critic_recommendation: str,
    unresolved_high_contradiction_count: int,
    bound_snapshots: Sequence[W6CalibrationSnapshot],
) -> str:
    """Exact 5-row deterministic Stage 3 Verdict decision table (Issue #16 #issuecomment-8235316027)."""
    if critic_recommendation not in VALID_LESSON_CRITIC_RECOMMENDATIONS:
        raise PermissionError(f"w6_invalid_critic_recommendation: {critic_recommendation!r}")
    if not bound_snapshots:
        raise PermissionError("w6_review_gate_missing_bound_calibration_snapshot")
    all_calibrated = all(s.status == "CALIBRATED" for s in bound_snapshots)
    if critic_recommendation == "REJECT":
        return "REJECTED"  # Priority 1
    if critic_recommendation == "ABSTAIN":
        return "ABSTAIN"  # Priority 2
    if int(unresolved_high_contradiction_count) > 0 or not all_calibrated:
        return "ABSTAIN"  # Priority 3 (failed scientific admission -> never escalates!)
    return "APPROVED_CANDIDATE_ONLY"  # Priority 4


def verify_lesson_draft(
    draft: Mapping[str, Any],
    *,
    trust_bundle: W6TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Cryptographically verify Stage 1 `W6LessonDraft` signature, digest & 2-role key/ID disjointness (P1-1)."""
    raw = _unfreeze_for_json(draft)
    if not isinstance(raw, dict):
        raise PermissionError("w6_lesson_draft_invalid: must be JSON object")
    try:
        _validate_exact_keys(raw, _LESSON_DRAFT_KEYS, "W6LessonDraft")
    except ValueError as exc:
        raise PermissionError(f"w6_lesson_draft_invalid: {exc}") from exc
    if raw["contract"] != "factory.w6.lesson-draft" or raw["contract_version"] != 1:
        raise PermissionError("w6_lesson_draft_invalid: wrong contract/version")
    proj = _validate_nonempty_trimmed(raw["project_id"], "project_id")
    if expected_project_id is not None and proj != expected_project_id:
        raise PermissionError("w6_project_isolation_violation: lesson draft project_id mismatch")
    if str(raw["w6_trust_bundle_digest"]) != trust_bundle.bundle_digest:
        raise PermissionError("w6_lesson_draft_trust_bundle_digest_mismatch")
    if raw["signature_algorithm"] != "Ed25519":
        raise PermissionError("w6_lesson_draft_invalid_sig_alg")

    ep_auth_kid = _validate_lower_hex(str(raw["episode_author_key_id"]), _SHA256_LOWER_RE, "episode_author_key_id")
    assert_disjoint_w6_roles(
        role_assignments={
            "episode_author": (str(raw["episode_author_id"]), ep_auth_kid),
            "experience_synthesizer": (str(raw["experience_synthesizer_id"]), str(raw["synthesizer_key_id"])),
        },
        trust_bundle=trust_bundle,
        now_iso=now_iso,
    )

    signed_core = {k: v for k, v in raw.items() if k != "draft_digest"}
    if str(raw["draft_digest"]) != jcs_sha256(signed_core):
        raise PermissionError("w6_lesson_draft_digest_mismatch")
    unsigned_core = {k: v for k, v in signed_core.items() if k != "synthesizer_sig"}
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_LESSON_DRAFT_V1,
        payload=unsigned_core,
        role="experience_synthesizer",
        agent_id=str(raw["experience_synthesizer_id"]),
        key_id=str(raw["synthesizer_key_id"]),
        signature_hex=str(raw["synthesizer_sig"]),
        now_iso=now_iso,
    )
    return raw


def verify_lesson_critic_review(
    critic_review: Mapping[str, Any],
    *,
    draft: Mapping[str, Any],
    trust_bundle: W6TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Cryptographically verify Stage 2 `W6LessonCriticReview` signature, `draft_digest` & 3-role key/ID disjointness (P1-1)."""
    v_draft = verify_lesson_draft(draft, trust_bundle=trust_bundle, now_iso=now_iso, expected_project_id=expected_project_id)
    raw = _unfreeze_for_json(critic_review)
    if not isinstance(raw, dict):
        raise PermissionError("w6_lesson_critic_review_invalid: must be JSON object")
    try:
        _validate_exact_keys(raw, _LESSON_CRITIC_REVIEW_KEYS, "W6LessonCriticReview")
    except ValueError as exc:
        raise PermissionError(f"w6_lesson_critic_review_invalid: {exc}") from exc
    if raw["contract"] != "factory.w6.lesson-critic-review" or raw["contract_version"] != 1:
        raise PermissionError("w6_lesson_critic_review_invalid: wrong contract/version")
    if (
        str(raw["lesson_id"]) != str(v_draft["lesson_id"])
        or str(raw["project_id"]) != str(v_draft["project_id"])
        or str(raw["draft_digest"]) != str(v_draft["draft_digest"])
        or str(raw["w6_trust_bundle_digest"]) != trust_bundle.bundle_digest
    ):
        raise PermissionError("w6_lesson_critic_review_binding_mismatch")
    if str(raw["critic_recommendation"]) not in VALID_LESSON_CRITIC_RECOMMENDATIONS:
        raise PermissionError("w6_lesson_critic_review_invalid_recommendation")
    if not isinstance(raw["findings"], list) or not all(isinstance(f, str) and f.strip() for f in raw["findings"]):
        raise PermissionError("w6_lesson_critic_review_invalid_findings")
    if raw["signature_algorithm"] != "Ed25519":
        raise PermissionError("w6_lesson_critic_review_invalid_sig_alg")

    # Enforce 3-role ID + Ed25519 pubkey disjointness across episode_author, experience_synthesizer & learning_critic!
    crit_id = validate_canonical_agent_id(raw["learning_critic_id"], "learning_critic_id", forbid_placeholders=True)
    assert_disjoint_w6_roles(
        role_assignments={
            "episode_author": (str(v_draft["episode_author_id"]), str(v_draft["episode_author_key_id"])),
            "experience_synthesizer": (str(v_draft["experience_synthesizer_id"]), str(v_draft["synthesizer_key_id"])),
            "learning_critic": (crit_id, str(raw["critic_key_id"])),
        },
        trust_bundle=trust_bundle,
        now_iso=now_iso,
    )

    signed_core = {k: v for k, v in raw.items() if k != "critic_review_digest"}
    if str(raw["critic_review_digest"]) != jcs_sha256(signed_core):
        raise PermissionError("w6_lesson_critic_review_digest_mismatch")
    unsigned_core = {k: v for k, v in signed_core.items() if k != "critic_sig"}
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_LESSON_CRITIC_REVIEW_V1,
        payload=unsigned_core,
        role="learning_critic",
        agent_id=crit_id,
        key_id=str(raw["critic_key_id"]),
        signature_hex=str(raw["critic_sig"]),
        now_iso=now_iso,
    )
    return raw


def verify_candidate_lesson(
    candidate_lesson: Mapping[str, Any],
    *,
    draft: Mapping[str, Any],
    critic_review: Mapping[str, Any],
    bound_snapshots: Sequence[W6CalibrationSnapshot],
    trust_bundle: W6TrustBundle,
    now_iso: str,
    expected_project_id: str | None = None,
) -> dict[str, Any]:
    """Full 3-signature, 4-role-disjoint (IDs + keys), bound-snapshot & 5-row verdict verification of `CandidateLesson v1`."""
    v_draft = verify_lesson_draft(draft, trust_bundle=trust_bundle, now_iso=now_iso, expected_project_id=expected_project_id)
    v_crit = verify_lesson_critic_review(
        critic_review, draft=v_draft, trust_bundle=trust_bundle, now_iso=now_iso, expected_project_id=expected_project_id
    )
    lesson = validate_w6c_contract(candidate_lesson, schema_key="factory.w6.candidate-lesson")

    proj = str(lesson["project_id"])
    if expected_project_id is not None and proj != expected_project_id:
        raise PermissionError("w6_project_isolation_violation: CandidateLesson project_id mismatch")
    if lesson["authoritative_upkb_committed"] is not False or lesson["active_weights_mutated"] is not False:
        raise PermissionError("w6_authority_escalation_forbidden")
    if str(lesson["w6_trust_bundle_digest"]) != trust_bundle.bundle_digest:
        raise PermissionError("w6_candidate_lesson_trust_bundle_digest_mismatch")

    # Verify exact digest integrity of CandidateLesson v1
    core_no_dig = {k: v for k, v in lesson.items() if k != "lesson_digest"}
    if str(lesson["lesson_digest"]) != jcs_sha256(core_no_dig):
        raise PermissionError("w6_candidate_lesson_digest_mismatch")

    # P1-1: Verify ALL FOUR W6 roles (canonical IDs AND Ed25519 pubkeys) in ONE single assert_disjoint_w6_roles() call!
    rsig = lesson["review_signatures"]
    assert_disjoint_w6_roles(
        role_assignments={
            "episode_author": (str(v_draft["episode_author_id"]), str(v_draft["episode_author_key_id"])),
            "experience_synthesizer": (str(lesson["experience_synthesizer_id"]), str(rsig["synthesizer_key_id"])),
            "learning_critic": (str(lesson["learning_critic_id"]), str(rsig["critic_key_id"])),
            "learning_verifier": (str(lesson["learning_verifier_id"]), str(rsig["verifier_key_id"])),
        },
        trust_bundle=trust_bundle,
        now_iso=now_iso,
    )

    # Verify CandidateLesson fields match the signed Stage 1 Draft & Stage 2 CriticReview (zero silent mutation!)
    for fld in (
        "lesson_id",
        "project_id",
        "target_subject",
        "target_predicate",
        "target_layer",
        "statement",
        "applicability_scope",
        "supporting_episode_digests",
        "primary_verified_episode_id",
        "refuting_or_caveat_episode_digests",
        "primary_calibration_kind",
        "binary_calibration_snapshot_digest",
        "continuous_calibration_snapshot_digest",
        "episode_author_id",
        "experience_synthesizer_id",
    ):
        if lesson[fld] != v_draft[fld]:
            raise PermissionError(f"w6_candidate_lesson_draft_mismatch: field {fld!r} diverged from signed draft")
    if str(lesson["learning_critic_id"]) != str(v_crit["learning_critic_id"]):
        raise PermissionError("w6_candidate_lesson_critic_id_mismatch")

    # Verify exact signature linkage inside review_signatures
    if (
        str(rsig["synthesizer_key_id"]) != str(v_draft["synthesizer_key_id"])
        or str(rsig["synthesizer_sig"]) != str(v_draft["synthesizer_sig"])
        or str(rsig["critic_key_id"]) != str(v_crit["critic_key_id"])
        or str(rsig["critic_sig"]) != str(v_crit["critic_sig"])
    ):
        raise PermissionError("w6_candidate_lesson_review_signatures_mismatch_with_stages")

    # Verify learning_verifier Ed25519 signature over unsigned CandidateLesson + draft_digest + critic_review_digest!
    verifier_payload = {
        **{k: v for k, v in core_no_dig.items() if k != "review_signatures"},
        "review_signatures_upstream": {
            "synthesizer_key_id": str(rsig["synthesizer_key_id"]),
            "synthesizer_sig": str(rsig["synthesizer_sig"]),
            "critic_key_id": str(rsig["critic_key_id"]),
            "critic_sig": str(rsig["critic_sig"]),
            "verifier_key_id": str(rsig["verifier_key_id"]),
        },
        "draft_digest": str(v_draft["draft_digest"]),
        "critic_review_digest": str(v_crit["critic_review_digest"]),
    }
    trust_bundle.verify_role_signature(
        domain=DOMAIN_W6_CANDIDATE_LESSON_VERIFIER_V1,
        payload=verifier_payload,
        role="learning_verifier",
        agent_id=str(lesson["learning_verifier_id"]),
        key_id=str(rsig["verifier_key_id"]),
        signature_hex=str(rsig["verifier_sig"]),
        now_iso=now_iso,
    )

    # P1-3: Re-verify ALL bound W6CalibrationSnapshots & enforce the COMPLETE 5-row Stage 3 Verdict table!
    verified_by_digest: dict[str, W6CalibrationSnapshot] = {}
    for snap in bound_snapshots:
        if not isinstance(snap, W6CalibrationSnapshot):
            raise PermissionError("w6_candidate_lesson_invalid_bound_snapshot_type")
        vs = verify_calibration_snapshot(
            snap.to_dict(),
            trust_bundle=trust_bundle,
            now_iso=now_iso,
            expected_project_id=proj,
        )
        verified_by_digest[vs.calibration_snapshot_digest] = vs

    expected_refs: list[tuple[str, str]] = []
    if lesson["binary_calibration_snapshot_digest"] is not None:
        expected_refs.append(("binary_event_probability", str(lesson["binary_calibration_snapshot_digest"])))
    if lesson["continuous_calibration_snapshot_digest"] is not None:
        expected_refs.append(("continuous_metric_interval", str(lesson["continuous_calibration_snapshot_digest"])))
    if not expected_refs:
        raise PermissionError("w6_candidate_lesson_missing_bound_calibration_snapshot")

    matched_snaps: list[W6CalibrationSnapshot] = []
    for exp_kind, exp_dig in expected_refs:
        vs_match = verified_by_digest.get(exp_dig)
        if vs_match is None:
            raise PermissionError(f"w6_candidate_lesson_bound_snapshot_missing: {exp_dig!r}")
        if vs_match.prediction_kind != exp_kind:
            raise PermissionError(
                f"w6_candidate_lesson_bound_snapshot_kind_mismatch: expected {exp_kind!r}, got {vs_match.prediction_kind!r}"
            )
        matched_snaps.append(vs_match)

    expected_verdict = compute_expected_stage3_verdict(
        critic_recommendation=str(v_crit["critic_recommendation"]),
        unresolved_high_contradiction_count=int(lesson["unresolved_high_contradiction_count"]),
        bound_snapshots=matched_snaps,
    )
    if str(lesson["review_verdict"]) != expected_verdict:
        raise PermissionError(
            f"w6_candidate_lesson_verdict_table_mismatch: expected {expected_verdict!r}, got {lesson['review_verdict']!r}"
        )
    return lesson


class LearningReviewGate:
    """3-stage append-only independent review gate persisted in `W6ExperienceStore.w6_episode_events` (W6-ADR-01)."""

    def __init__(
        self,
        *,
        memory_index: EvidenceMemoryIndex,
        contradiction_engine: ContradictionEngine,
        allowed_projects: frozenset[str],
        clock: Callable[[], str] | None = None,
    ) -> None:
        if not allowed_projects:
            raise ValueError("allowed_projects must be non-empty")
        self._idx = memory_index
        self._exp = memory_index.experience_store
        self._w6_tb = memory_index.w6_trust_bundle
        self._contra = contradiction_engine
        self._allowed_projects = frozenset(allowed_projects)
        self._clock = clock or _utc_now_iso

    def _now(self) -> str:
        ts = self._clock()
        _parse_iso_utc(ts, "clock_now")
        return ts

    def _check_project(self, project_id: str) -> str:
        proj = _validate_nonempty_trimmed(project_id, "project_id")
        if proj not in self._allowed_projects:
            raise PermissionError(f"w6_project_isolation_violation: project {proj!r} not in allowed_projects")
        return proj

    def _replay_calibration_snapshot_on_conn(
        self,
        conn: sqlite3.Connection,
        *,
        project_id: str,
        calibration_snapshot_digest: str,
        expected_prediction_kind: str,
        now_iso: str,
    ) -> W6CalibrationSnapshot:
        evs = _replay_stage_c_events_on_conn(
            conn,
            experience_store=self._exp,
            project_id=project_id,
            transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
        )
        for ev in evs:
            snap_raw = ev["payload"].get("calibration_snapshot")
            if isinstance(snap_raw, Mapping) and str(snap_raw.get("calibration_snapshot_digest")) == calibration_snapshot_digest:
                return verify_calibration_snapshot(
                    snap_raw,
                    trust_bundle=self._w6_tb,
                    now_iso=now_iso,
                    expected_project_id=project_id,
                    expected_prediction_kind=expected_prediction_kind,
                    expected_digest=calibration_snapshot_digest,
                )
        raise PermissionError(
            f"w6_review_gate_calibration_snapshot_not_found: {calibration_snapshot_digest!r} in project {project_id!r}"
        )

    def synthesize_draft(
        self,
        *,
        project_id: str,
        lesson_id: str,
        target_subject: str,
        target_predicate: str,
        target_layer: str,
        statement: str,
        domains: tuple[str, ...] | list[str],
        constraints: tuple[str, ...] | list[str],
        out_of_scope: tuple[str, ...] | list[str],
        supporting_episode_ids: tuple[str, ...] | list[str],
        primary_verified_episode_id: str,
        primary_calibration_kind: str,
        binary_calibration_snapshot_digest: str | None = None,
        continuous_calibration_snapshot_digest: str | None = None,
        refuting_or_caveat_episode_ids: tuple[str, ...] | list[str] = (),
        synthesizer_id: str,
        synthesizer_private_key_seed_hex: str,
    ) -> dict[str, Any]:
        """Stage 1: Synthesize & Ed25519-sign internal `W6LessonDraft` and append to `W6ExperienceStore.w6_episode_events`."""
        proj = self._check_project(project_id)
        lid = _validate_w6_id(lesson_id, "lesson_id")
        subj = _validate_nonempty_trimmed(target_subject, "target_subject")
        pred = _validate_nonempty_trimmed(target_predicate, "target_predicate")
        layer = _validate_nonempty_trimmed(target_layer, "target_layer")
        if layer not in VALID_WORLD_LAYERS:
            raise ValueError(f"invalid target_layer: {layer!r}")
        stmt = _validate_nonempty_trimmed(statement, "statement")
        doms = sorted({str(d) for d in domains})
        if not doms or any(d not in VALID_W6_DOMAINS for d in doms):
            raise ValueError(f"invalid applicability_scope.domains: {domains!r}")
        cons = sorted({_validate_nonempty_trimmed(c, "constraint") for c in constraints})
        oos = sorted({_validate_nonempty_trimmed(o, "out_of_scope") for o in out_of_scope})
        if primary_calibration_kind not in VALID_PREDICTION_KINDS:
            raise ValueError(f"invalid primary_calibration_kind: {primary_calibration_kind!r}")

        bin_dig = (
            _validate_lower_hex(binary_calibration_snapshot_digest, _SHA256_LOWER_RE, "binary_calibration_snapshot_digest")
            if binary_calibration_snapshot_digest is not None
            else None
        )
        cont_dig = (
            _validate_lower_hex(continuous_calibration_snapshot_digest, _SHA256_LOWER_RE, "continuous_calibration_snapshot_digest")
            if continuous_calibration_snapshot_digest is not None
            else None
        )
        if primary_calibration_kind == "binary_event_probability" and bin_dig is None:
            raise ValueError("binary_calibration_snapshot_digest required when primary_calibration_kind == binary_event_probability")
        if primary_calibration_kind == "continuous_metric_interval" and cont_dig is None:
            raise ValueError("continuous_calibration_snapshot_digest required when primary_calibration_kind == continuous_metric_interval")

        prim_eid = _validate_w6_id(primary_verified_episode_id, "primary_verified_episode_id")
        supp_eids = [_validate_w6_id(e, "supporting_episode_id") for e in supporting_episode_ids]
        if not supp_eids or prim_eid not in supp_eids:
            raise ValueError("primary_verified_episode_id must be included in non-empty supporting_episode_ids")
        cav_eids = [_validate_w6_id(e, "refuting_or_caveat_episode_id") for e in refuting_or_caveat_episode_ids]

        synth_id = validate_canonical_agent_id(synthesizer_id, "synthesizer_id", forbid_placeholders=True)
        synth_pub = _pubkey_hex_from_seed_hex(synthesizer_private_key_seed_hex)
        synth_kid = derive_key_id(synth_pub)
        now_iso = self._now()
        self._w6_tb.resolve_active_pubkey(role="experience_synthesizer", agent_id=synth_id, key_id=synth_kid, now_iso=now_iso)

        # Verify all supporting & caveat episodes from EvidenceMemoryIndex (full W5 + W6 crypto re-verification!)
        ix_by_id = {str(r["episode_id"]): r for r in self._idx.list_verified_episodes(project_id=proj)}
        supp_digests: list[str] = []
        target_hyp: str | None = None
        ep_author_id: str | None = None
        ep_author_key_id: str | None = None
        for se in supp_eids:
            rec = ix_by_id.get(se)
            if rec is None:
                raise PermissionError(f"w6_review_gate_supporting_episode_not_found: {se!r}")
            if rec["epistemic_class"] != "verified_execution_evidence" or rec["outcome_status"] != "VERIFIED_POSITIVE":
                raise PermissionError(f"w6_review_gate_supporting_episode_not_verified_positive: {se!r}")
            supp_digests.append(str(rec["episode_digest"]))
            if se == prim_eid:
                target_hyp = str(rec["target_hypothesis_id"])
                ep_author_id = str(rec["episode"]["episode_author_id"])
                ep_author_key_id = _validate_lower_hex(
                    str(rec["episode"]["episode_author_key_id"]), _SHA256_LOWER_RE, "episode_author_key_id"
                )
        assert target_hyp is not None and ep_author_id is not None and ep_author_key_id is not None

        # P1-1: Enforce BOTH canonical ID AND Ed25519 pubkey disjointness between episode_author and experience_synthesizer!
        assert_disjoint_w6_roles(
            role_assignments={
                "episode_author": (ep_author_id, ep_author_key_id),
                "experience_synthesizer": (synth_id, synth_kid),
            },
            trust_bundle=self._w6_tb,
            now_iso=now_iso,
        )

        cav_digests: list[str] = []
        for ce in cav_eids:
            rec = ix_by_id.get(ce)
            if rec is None:
                raise PermissionError(f"w6_review_gate_caveat_episode_not_found: {ce!r}")
            if rec.get("is_operational_failure") is True:
                raise PermissionError("w6_review_gate_operational_failure_cannot_be_scientific_caveat")
            cav_digests.append(str(rec["episode_digest"]))

        # Live contradiction check in W6MemoryStore (caller cannot conceal unresolved contradictions!)
        unresolved = self._contra.list_contradictions(project_id=proj, only_unresolved=True)
        rel_contras = [c for c in unresolved if str(c["target_hypothesis_id"]) == target_hyp]
        unres_ids = sorted({str(c["contradiction_id"]) for c in rel_contras})
        unres_high_cnt = sum(1 for c in rel_contras if str(c.get("severity")) == "HIGH")

        ent_id = f"LESSON:{lid}"

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            self._exp._verify_integrity_on_conn(conn, project_id=proj)
            existing = conn.execute(
                "SELECT 1 FROM w6_episode_events WHERE project_id = ? AND episode_id = ? AND transition_id = ?",
                (proj, ent_id, TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED),
            ).fetchone()
            if existing is not None:
                raise PermissionError(f"w6_lesson_draft_already_exists: {lid!r}")

            # Verify bound calibration snapshot(s) exist & have valid Ed25519 signature + exact prediction_kind (zero fallback!)
            if bin_dig is not None:
                self._replay_calibration_snapshot_on_conn(
                    conn,
                    project_id=proj,
                    calibration_snapshot_digest=bin_dig,
                    expected_prediction_kind="binary_event_probability",
                    now_iso=now_iso,
                )
            if cont_dig is not None:
                self._replay_calibration_snapshot_on_conn(
                    conn,
                    project_id=proj,
                    calibration_snapshot_digest=cont_dig,
                    expected_prediction_kind="continuous_metric_interval",
                    now_iso=now_iso,
                )

            # Verify primary CognitiveEpisode in W6ExperienceStore matches episode_author_id & episode_author_key_id
            prim_row = self._exp._get_episode_row_on_conn(conn, project_id=proj, episode_id=prim_eid)
            if prim_row is None:
                raise PermissionError(f"w6_review_gate_primary_episode_not_in_store: {prim_eid!r}")
            prim_stored_ep = verify_cognitive_episode(prim_row[0], trust_bundle=self._w6_tb, now_iso=now_iso)
            if (
                str(prim_stored_ep["episode_author_id"]) != ep_author_id
                or str(prim_stored_ep["episode_author_key_id"]) != ep_author_key_id
            ):
                raise PermissionError("w6_review_gate_primary_episode_author_key_mismatch")

            unsigned_draft = {
                "contract": "factory.w6.lesson-draft",
                "contract_version": 1,
                "lesson_id": lid,
                "project_id": proj,
                "target_hypothesis_id": target_hyp,
                "target_subject": subj,
                "target_predicate": pred,
                "target_layer": layer,
                "statement": stmt,
                "applicability_scope": {
                    "domains": doms,
                    "constraints": cons,
                    "out_of_scope": oos,
                },
                "supporting_episode_digests": sorted(set(supp_digests)),
                "primary_verified_episode_id": prim_eid,
                "refuting_or_caveat_episode_digests": sorted(set(cav_digests)),
                "unresolved_contradiction_ids": unres_ids,
                "unresolved_high_contradiction_count": unres_high_cnt,
                "primary_calibration_kind": primary_calibration_kind,
                "binary_calibration_snapshot_digest": bin_dig,
                "continuous_calibration_snapshot_digest": cont_dig,
                "episode_author_id": ep_author_id,
                "episode_author_key_id": ep_author_key_id,
                "experience_synthesizer_id": synth_id,
                "synthesizer_key_id": synth_kid,
                "w6_trust_bundle_digest": self._w6_tb.bundle_digest,
                "signature_algorithm": "Ed25519",
                "synthesized_at": now_iso,
            }
            sig = _sign_obj(DOMAIN_W6_LESSON_DRAFT_V1, unsigned_draft, synthesizer_private_key_seed_hex)
            signed_core = {**unsigned_draft, "synthesizer_sig": sig}
            draft_doc = {**signed_core, "draft_digest": jcs_sha256(signed_core)}
            verify_lesson_draft(draft_doc, trust_bundle=self._w6_tb, now_iso=now_iso, expected_project_id=proj)

            idem_key = hashlib.sha256(f"{proj}|LESSON_DRAFT|{lid}|{draft_doc['draft_digest']}".encode("utf-8")).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"
            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=ent_id,
                transition_id=TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED,
                idempotency_key=idem_key,
                actor_id=synth_id,
                actor_role="experience_synthesizer",
                occurred_at=now_iso,
                payload={"lesson_draft": draft_doc},
                apply_fn=lambda _c: None,
                result=draft_doc,
            )

        with _linux_fd_guard():
            _, _, out_draft = self._exp.run_atomic_event_tx(_prepare)
        return out_draft

    def submit_critic_review(
        self,
        *,
        project_id: str,
        lesson_id: str,
        critic_recommendation: str,
        findings: tuple[str, ...] | list[str],
        learning_critic_id: str,
        learning_critic_private_key_seed_hex: str,
    ) -> dict[str, Any]:
        """Stage 2: Independent `learning_critic` reviews replayed draft & appends signed `W6LessonCriticReview`."""
        proj = self._check_project(project_id)
        lid = _validate_w6_id(lesson_id, "lesson_id")
        if critic_recommendation not in VALID_LESSON_CRITIC_RECOMMENDATIONS:
            raise ValueError(f"invalid critic_recommendation: {critic_recommendation!r}")
        clean_findings = [_validate_nonempty_trimmed(f, "finding") for f in findings]
        crit_id = validate_canonical_agent_id(learning_critic_id, "learning_critic_id", forbid_placeholders=True)
        crit_pub = _pubkey_hex_from_seed_hex(learning_critic_private_key_seed_hex)
        crit_kid = derive_key_id(crit_pub)
        now_iso = self._now()
        self._w6_tb.resolve_active_pubkey(role="learning_critic", agent_id=crit_id, key_id=crit_kid, now_iso=now_iso)

        ent_id = f"LESSON:{lid}"

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            evs = _replay_stage_c_events_on_conn(
                conn, experience_store=self._exp, project_id=proj, episode_id=ent_id
            )
            draft_ev = next((e for e in evs if e["transition_id"] == TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED), None)
            if draft_ev is None:
                raise KeyError(f"w6_lesson_draft_not_found: {lid!r}")
            if any(e["transition_id"] == TRANSITION_W6_LESSON_CRITIC_REVIEWED for e in evs):
                raise PermissionError(f"w6_lesson_critic_review_already_exists: {lid!r}")

            v_draft = verify_lesson_draft(
                draft_ev["payload"]["lesson_draft"],
                trust_bundle=self._w6_tb,
                now_iso=now_iso,
                expected_project_id=proj,
            )
            assert_disjoint_w6_roles(
                role_assignments={
                    "episode_author": (str(v_draft["episode_author_id"]), str(v_draft["episode_author_key_id"])),
                    "experience_synthesizer": (str(v_draft["experience_synthesizer_id"]), str(v_draft["synthesizer_key_id"])),
                    "learning_critic": (crit_id, crit_kid),
                },
                trust_bundle=self._w6_tb,
                now_iso=now_iso,
            )

            unsigned_crit = {
                "contract": "factory.w6.lesson-critic-review",
                "contract_version": 1,
                "lesson_id": lid,
                "project_id": proj,
                "draft_digest": str(v_draft["draft_digest"]),
                "critic_recommendation": critic_recommendation,
                "findings": clean_findings,
                "learning_critic_id": crit_id,
                "critic_key_id": crit_kid,
                "w6_trust_bundle_digest": self._w6_tb.bundle_digest,
                "signature_algorithm": "Ed25519",
                "reviewed_at": now_iso,
            }
            sig = _sign_obj(DOMAIN_W6_LESSON_CRITIC_REVIEW_V1, unsigned_crit, learning_critic_private_key_seed_hex)
            signed_core = {**unsigned_crit, "critic_sig": sig}
            crit_doc = {**signed_core, "critic_review_digest": jcs_sha256(signed_core)}
            verify_lesson_critic_review(
                crit_doc, draft=v_draft, trust_bundle=self._w6_tb, now_iso=now_iso, expected_project_id=proj
            )

            idem_key = hashlib.sha256(
                f"{proj}|LESSON_CRITIC|{lid}|{crit_doc['critic_review_digest']}".encode("utf-8")
            ).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"
            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=ent_id,
                transition_id=TRANSITION_W6_LESSON_CRITIC_REVIEWED,
                idempotency_key=idem_key,
                actor_id=crit_id,
                actor_role="learning_critic",
                occurred_at=now_iso,
                payload={"lesson_critic_review": crit_doc},
                apply_fn=lambda _c: None,
                result=crit_doc,
            )

        with _linux_fd_guard():
            _, _, out_crit = self._exp.run_atomic_event_tx(_prepare)
        return out_crit

    def verify_and_finalize_lesson(
        self,
        *,
        project_id: str,
        lesson_id: str,
        learning_verifier_id: str,
        learning_verifier_private_key_seed_hex: str,
    ) -> dict[str, Any]:
        """Stage 3: Independent `learning_verifier` enforces exact 5-row Verdict/Abort table & emits `CandidateLesson v1`."""
        proj = self._check_project(project_id)
        lid = _validate_w6_id(lesson_id, "lesson_id")
        ver_id = validate_canonical_agent_id(learning_verifier_id, "learning_verifier_id", forbid_placeholders=True)
        ver_pub = _pubkey_hex_from_seed_hex(learning_verifier_private_key_seed_hex)
        ver_kid = derive_key_id(ver_pub)
        now_iso = self._now()

        # Priority 0 Pre-check: active pinned learning_verifier key (fail-closed abort -> zero CandidateLesson emitted!)
        self._w6_tb.resolve_active_pubkey(role="learning_verifier", agent_id=ver_id, key_id=ver_kid, now_iso=now_iso)

        # Live unresolved contradiction scan from W6MemoryStore (Priority 0 integrity check + scientific admission)
        live_unresolved = self._contra.list_contradictions(project_id=proj, only_unresolved=True)

        ent_id = f"LESSON:{lid}"

        def _prepare(conn: sqlite3.Connection) -> _AtomicEventPlan:
            # Priority 0 Pre-check: W6ExperienceStore integrity + replay Stage 1 & Stage 2 + Ed25519 re-verification!
            evs = _replay_stage_c_events_on_conn(
                conn, experience_store=self._exp, project_id=proj, episode_id=ent_id
            )
            draft_ev = next((e for e in evs if e["transition_id"] == TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED), None)
            crit_ev = next((e for e in evs if e["transition_id"] == TRANSITION_W6_LESSON_CRITIC_REVIEWED), None)
            if draft_ev is None:
                raise PermissionError(f"w6_review_gate_missing_stage1_draft: {lid!r}")
            if crit_ev is None:
                raise PermissionError(f"w6_review_gate_missing_stage2_critic_review: {lid!r}")
            if any(e["transition_id"] == TRANSITION_W6_CANDIDATE_LESSON_VERIFIED for e in evs):
                raise PermissionError(f"w6_candidate_lesson_already_finalized: {lid!r}")

            v_draft = verify_lesson_draft(
                draft_ev["payload"]["lesson_draft"],
                trust_bundle=self._w6_tb,
                now_iso=now_iso,
                expected_project_id=proj,
            )
            v_crit = verify_lesson_critic_review(
                crit_ev["payload"]["lesson_critic_review"],
                draft=v_draft,
                trust_bundle=self._w6_tb,
                now_iso=now_iso,
                expected_project_id=proj,
            )

            # Priority 0 Pre-check: Re-verify stored primary CognitiveEpisode author & key_id, then enforce
            # strict 4-role cryptographic disjointness (canonical IDs + Ed25519 pubkeys) in ONE call (P1-1)!
            prim_row = self._exp._get_episode_row_on_conn(
                conn, project_id=proj, episode_id=str(v_draft["primary_verified_episode_id"])
            )
            if prim_row is None:
                raise PermissionError("w6_review_gate_primary_episode_missing_from_store")
            prim_ep = verify_cognitive_episode(prim_row[0], trust_bundle=self._w6_tb, now_iso=now_iso)
            if (
                str(prim_ep["episode_author_id"]) != str(v_draft["episode_author_id"])
                or str(prim_ep["episode_author_key_id"]) != str(v_draft["episode_author_key_id"])
            ):
                raise PermissionError("w6_review_gate_primary_episode_author_key_mismatch")
            assert_disjoint_w6_roles(
                role_assignments={
                    "episode_author": (str(prim_ep["episode_author_id"]), str(prim_ep["episode_author_key_id"])),
                    "experience_synthesizer": (str(v_draft["experience_synthesizer_id"]), str(v_draft["synthesizer_key_id"])),
                    "learning_critic": (str(v_crit["learning_critic_id"]), str(v_crit["critic_key_id"])),
                    "learning_verifier": (ver_id, ver_kid),
                },
                trust_bundle=self._w6_tb,
                now_iso=now_iso,
            )

            # Priority 0 Pre-check: replay & cryptographically verify bound calibration snapshot(s) (zero fallback!)
            bound_snaps: list[W6CalibrationSnapshot] = []
            bin_dig = v_draft["binary_calibration_snapshot_digest"]
            cont_dig = v_draft["continuous_calibration_snapshot_digest"]
            if bin_dig is not None:
                bound_snaps.append(
                    self._replay_calibration_snapshot_on_conn(
                        conn,
                        project_id=proj,
                        calibration_snapshot_digest=str(bin_dig),
                        expected_prediction_kind="binary_event_probability",
                        now_iso=now_iso,
                    )
                )
            if cont_dig is not None:
                bound_snaps.append(
                    self._replay_calibration_snapshot_on_conn(
                        conn,
                        project_id=proj,
                        calibration_snapshot_digest=str(cont_dig),
                        expected_prediction_kind="continuous_metric_interval",
                        now_iso=now_iso,
                    )
                )
            if not bound_snaps:
                raise PermissionError("w6_review_gate_missing_bound_calibration_snapshot")

            # Live contradiction state for target hypothesis (merge with draft so newly detected HIGH blocks approval!)
            target_hyp = str(v_draft["target_hypothesis_id"])
            rel_live = [c for c in live_unresolved if str(c["target_hypothesis_id"]) == target_hyp]
            eff_unres_ids = sorted(set(v_draft["unresolved_contradiction_ids"]) | {str(c["contradiction_id"]) for c in rel_live})
            live_high_cnt = sum(1 for c in rel_live if str(c.get("severity")) == "HIGH")
            eff_high_cnt = max(int(v_draft["unresolved_high_contradiction_count"]), live_high_cnt)

            # Exact 5-row Stage 3 Deterministic Verdict Table (#issuecomment-8235316027)
            verdict = compute_expected_stage3_verdict(
                critic_recommendation=str(v_crit["critic_recommendation"]),
                unresolved_high_contradiction_count=eff_high_cnt,
                bound_snapshots=bound_snaps,
            )

            base_body = {
                "contract": "factory.w6.candidate-lesson",
                "contract_version": 1,
                "lesson_id": lid,
                "project_id": proj,
                "epistemic_class": "candidate_lesson",
                "target_subject": v_draft["target_subject"],
                "target_predicate": v_draft["target_predicate"],
                "target_layer": v_draft["target_layer"],
                "statement": v_draft["statement"],
                "applicability_scope": v_draft["applicability_scope"],
                "supporting_episode_digests": v_draft["supporting_episode_digests"],
                "primary_verified_episode_id": v_draft["primary_verified_episode_id"],
                "refuting_or_caveat_episode_digests": v_draft["refuting_or_caveat_episode_digests"],
                "unresolved_contradiction_ids": eff_unres_ids,
                "unresolved_high_contradiction_count": eff_high_cnt,
                "primary_calibration_kind": v_draft["primary_calibration_kind"],
                "binary_calibration_snapshot_digest": bin_dig,
                "continuous_calibration_snapshot_digest": cont_dig,
                "episode_author_id": v_draft["episode_author_id"],
                "experience_synthesizer_id": v_draft["experience_synthesizer_id"],
                "learning_critic_id": v_crit["learning_critic_id"],
                "learning_verifier_id": ver_id,
                "review_verdict": verdict,
                "authoritative_upkb_committed": False,
                "active_weights_mutated": False,
                "w6_trust_bundle_digest": self._w6_tb.bundle_digest,
                "reviewed_at": now_iso,
            }
            verifier_payload = {
                **base_body,
                "review_signatures_upstream": {
                    "synthesizer_key_id": str(v_draft["synthesizer_key_id"]),
                    "synthesizer_sig": str(v_draft["synthesizer_sig"]),
                    "critic_key_id": str(v_crit["critic_key_id"]),
                    "critic_sig": str(v_crit["critic_sig"]),
                    "verifier_key_id": ver_kid,
                },
                "draft_digest": str(v_draft["draft_digest"]),
                "critic_review_digest": str(v_crit["critic_review_digest"]),
            }
            ver_sig = _sign_obj(
                DOMAIN_W6_CANDIDATE_LESSON_VERIFIER_V1,
                verifier_payload,
                learning_verifier_private_key_seed_hex,
            )
            full_core = {
                **base_body,
                "review_signatures": {
                    "synthesizer_key_id": str(v_draft["synthesizer_key_id"]),
                    "synthesizer_sig": str(v_draft["synthesizer_sig"]),
                    "critic_key_id": str(v_crit["critic_key_id"]),
                    "critic_sig": str(v_crit["critic_sig"]),
                    "verifier_key_id": ver_kid,
                    "verifier_sig": ver_sig,
                },
            }
            lesson_doc = validate_w6c_contract(
                {**full_core, "lesson_digest": jcs_sha256(full_core)},
                schema_key="factory.w6.candidate-lesson",
            )
            verify_candidate_lesson(
                lesson_doc,
                draft=v_draft,
                critic_review=v_crit,
                bound_snapshots=bound_snaps,
                trust_bundle=self._w6_tb,
                now_iso=now_iso,
                expected_project_id=proj,
            )

            idem_key = hashlib.sha256(
                f"{proj}|LESSON_FINAL|{lid}|{lesson_doc['lesson_digest']}".encode("utf-8")
            ).hexdigest()
            ev_id = f"WEV-{idem_key[:16].upper()}"
            return _AtomicEventPlan(
                event_id=ev_id,
                project_id=proj,
                episode_id=ent_id,
                transition_id=TRANSITION_W6_CANDIDATE_LESSON_VERIFIED,
                idempotency_key=idem_key,
                actor_id=ver_id,
                actor_role="learning_verifier",
                occurred_at=now_iso,
                payload={
                    "candidate_lesson": lesson_doc,
                    "draft_digest": str(v_draft["draft_digest"]),
                    "critic_review_digest": str(v_crit["critic_review_digest"]),
                },
                apply_fn=lambda _c: None,
                result=lesson_doc,
            )

        with _linux_fd_guard():
            _, _, out_lesson = self._exp.run_atomic_event_tx(_prepare)
        return out_lesson

    def get_lesson_review_status(self, *, project_id: str, lesson_id: str) -> dict[str, Any]:
        """Deterministically replay & cryptographically verify a lesson's exact review state (P1-1 + P1-3).

        Runs inside ONE verified `W6ExperienceStore` transaction, re-verifying:
          1. `W6ExperienceStore` integrity (`_verify_integrity_on_conn`);
          2. Stage 1 `W6LessonDraft` signature + primary `CognitiveEpisode` (`episode_author_id` & `episode_author_key_id`);
          3. ALL bound `W6CalibrationSnapshot` (`CAL:*`) events (existence, Ed25519 signature, digest, kind);
          4. Stage 2 `W6LessonCriticReview` signature & 3-role key/ID disjointness;
          5. Stage 3 `CandidateLesson v1` 4-role key/ID disjointness, 3 signatures & COMPLETE 5-row verdict table!
        """
        proj = self._check_project(project_id)
        lid = _validate_w6_id(lesson_id, "lesson_id")
        now_iso = self._now()
        ent_id = f"LESSON:{lid}"

        with _linux_fd_guard():
            conn = self._exp._connect_verified()
            try:
                conn.execute("BEGIN IMMEDIATE")
                try:
                    self._exp._verify_integrity_on_conn(conn, project_id=proj)
                    evs = _replay_stage_c_events_on_conn(
                        conn, experience_store=self._exp, project_id=proj, episode_id=ent_id
                    )
                    draft_ev = next((e for e in evs if e["transition_id"] == TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED), None)
                    if draft_ev is None:
                        raise KeyError(f"w6_lesson_not_found: {lid!r}")
                    v_draft = verify_lesson_draft(
                        draft_ev["payload"]["lesson_draft"],
                        trust_bundle=self._w6_tb,
                        now_iso=now_iso,
                        expected_project_id=proj,
                    )

                    # P1-1: Re-verify stored primary CognitiveEpisode author & key_id on every replay!
                    prim_row = self._exp._get_episode_row_on_conn(
                        conn, project_id=proj, episode_id=str(v_draft["primary_verified_episode_id"])
                    )
                    if prim_row is None:
                        raise PermissionError("w6_lesson_replay_primary_episode_missing")
                    prim_ep = verify_cognitive_episode(prim_row[0], trust_bundle=self._w6_tb, now_iso=now_iso)
                    if (
                        str(prim_ep["episode_author_id"]) != str(v_draft["episode_author_id"])
                        or str(prim_ep["episode_author_key_id"]) != str(v_draft["episode_author_key_id"])
                    ):
                        raise PermissionError("w6_lesson_replay_primary_episode_author_key_mismatch")

                    # P1-3: Re-verify ALL bound CalibrationSnapshot events on EVERY replay (fail-closed if missing/tampered!)
                    bound_snaps: list[W6CalibrationSnapshot] = []
                    bin_dig = v_draft["binary_calibration_snapshot_digest"]
                    cont_dig = v_draft["continuous_calibration_snapshot_digest"]
                    if bin_dig is not None:
                        bound_snaps.append(
                            self._replay_calibration_snapshot_on_conn(
                                conn,
                                project_id=proj,
                                calibration_snapshot_digest=str(bin_dig),
                                expected_prediction_kind="binary_event_probability",
                                now_iso=now_iso,
                            )
                        )
                    if cont_dig is not None:
                        bound_snaps.append(
                            self._replay_calibration_snapshot_on_conn(
                                conn,
                                project_id=proj,
                                calibration_snapshot_digest=str(cont_dig),
                                expected_prediction_kind="continuous_metric_interval",
                                now_iso=now_iso,
                            )
                        )
                    if not bound_snaps:
                        raise PermissionError("w6_lesson_replay_missing_bound_calibration_snapshot")

                    crit_ev = next((e for e in evs if e["transition_id"] == TRANSITION_W6_LESSON_CRITIC_REVIEWED), None)
                    final_ev = next((e for e in evs if e["transition_id"] == TRANSITION_W6_CANDIDATE_LESSON_VERIFIED), None)

                    if crit_ev is None:
                        if final_ev is not None:
                            raise PermissionError("w6_lesson_replay_corrupted: finalized event without stage 2 critic review")
                        out_state: dict[str, Any] = {
                            "lesson_id": lid,
                            "project_id": proj,
                            "lifecycle_state": "DRAFT_PENDING_CRITIC",
                            "draft": v_draft,
                            "critic_review": None,
                            "candidate_lesson": None,
                            "bound_snapshots": bound_snaps,
                        }
                    else:
                        v_crit = verify_lesson_critic_review(
                            crit_ev["payload"]["lesson_critic_review"],
                            draft=v_draft,
                            trust_bundle=self._w6_tb,
                            now_iso=now_iso,
                            expected_project_id=proj,
                        )
                        if final_ev is None:
                            out_state = {
                                "lesson_id": lid,
                                "project_id": proj,
                                "lifecycle_state": "CRITIC_REVIEWED_PENDING_VERIFIER",
                                "draft": v_draft,
                                "critic_review": v_crit,
                                "candidate_lesson": None,
                                "bound_snapshots": bound_snaps,
                            }
                        else:
                            v_lesson = verify_candidate_lesson(
                                final_ev["payload"]["candidate_lesson"],
                                draft=v_draft,
                                critic_review=v_crit,
                                bound_snapshots=bound_snaps,
                                trust_bundle=self._w6_tb,
                                now_iso=now_iso,
                                expected_project_id=proj,
                            )
                            out_state = {
                                "lesson_id": lid,
                                "project_id": proj,
                                "lifecycle_state": "FINALIZED",
                                "draft": v_draft,
                                "critic_review": v_crit,
                                "candidate_lesson": v_lesson,
                                "bound_snapshots": bound_snaps,
                            }
                    conn.execute("COMMIT")
                    return out_state
                except Exception:
                    conn.execute("ROLLBACK")
                    raise
            finally:
                conn.close()

    def list_pending_reviews(self, *, project_id: str) -> list[dict[str, Any]]:
        """List all incomplete lesson reviews (`DRAFT_PENDING_CRITIC` / `CRITIC_REVIEWED_PENDING_VERIFIER`) via replay."""
        proj = self._check_project(project_id)
        evs = _replay_stage_c_events(
            experience_store=self._exp,
            project_id=proj,
            transition_id=TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED,
        )
        pending: list[dict[str, Any]] = []
        for ev in evs:
            lid = str(ev["payload"]["lesson_draft"]["lesson_id"])
            st = self.get_lesson_review_status(project_id=proj, lesson_id=lid)
            if st["lifecycle_state"] != "FINALIZED":
                pending.append(st)
        return pending


# ---------------------------------------------------------------------------
# 5. Read-Only CandidateLesson -> Frozen W5-S5 Handoff Adapter (W6-18, Section 5.3)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class W6PrimaryVerifiedW5Bundle:
    """Immutable bundle of real, unmodified upstream W5-S3 + W5-S4 artifacts (W6-0 Section 5.3.1)."""

    decision_envelope: Mapping[str, Any]
    verification_attestation: Mapping[str, Any]
    research_task: Mapping[str, Any]
    hypothesis_set: Mapping[str, Any]
    evidence_bundle: Mapping[str, Any]
    experiment_spec: Mapping[str, Any]
    manifest: Mapping[str, Any]
    execution_receipt: Mapping[str, Any]
    raw_provenance_receipt: str
    telemetry_envelope: Mapping[str, Any]
    source_actor_provenance: Mapping[str, Any]
    recording_provenance: Mapping[str, Any]
    critic_report: Mapping[str, Any]
    critic_review_envelope: Mapping[str, Any]
    input_artifacts: Mapping[str, bytes]
    output_artifacts: Mapping[str, bytes]


def build_w5_s5_proposal_inputs_from_candidate_lesson(
    *,
    candidate_lesson: Mapping[str, Any],
    primary_bundle: W6PrimaryVerifiedW5Bundle,
    experience_store: W6ExperienceStore,
    w6_trust_bundle: W6TrustBundle,
    now_iso: str,
    contradiction_engine: ContradictionEngine | None = None,
    operation_kind: str = "ASSERT_NEW",
    expected_active_version: int = 0,
    expected_active_assertion_id: str | None = None,
    proposal_version: int = 1,
    supersedes_proposal_id: str | None = None,
    risk_tier: str = "low",
    affects_downstream_rules: bool = False,
    ttl_seconds: float | None = None,
    proposal_id: str | None = None,
    task_evidence_v2_context: Any = None,
) -> dict[str, Any]:
    """Read-only Section 5.3 adapter emitting exact kwargs for frozen `KnowledgeProposalEngine.create_proposal()`.

    NEVER writes to `W5S5PublicationStagingStore`, NEVER writes to authoritative UPKB (`0001–0006`), and NEVER
    mutates active weights. Enforces all 6 Section 5.3.2 fail-closed preconditions and exact Section 5.3.3–5.3.4 rules.
    """
    if not isinstance(primary_bundle, W6PrimaryVerifiedW5Bundle):
        raise TypeError("primary_bundle must be a W6PrimaryVerifiedW5Bundle")
    if operation_kind not in ("ASSERT_NEW", "SUPERSEDE_REVISION"):
        raise ValueError(f"unsupported operation_kind: {operation_kind!r}")
    _parse_iso_utc(now_iso, "now_iso")

    # Precondition 1: Schema-valid CandidateLesson v1 with APPROVED_CANDIDATE_ONLY & zero authority flags
    lesson = validate_w6c_contract(candidate_lesson, schema_key="factory.w6.candidate-lesson")
    if lesson["review_verdict"] != "APPROVED_CANDIDATE_ONLY":
        raise PermissionError(
            f"w6_handoff_lesson_not_approved: review_verdict={lesson['review_verdict']!r} != 'APPROVED_CANDIDATE_ONLY'"
        )
    if lesson["authoritative_upkb_committed"] is not False or lesson["active_weights_mutated"] is not False:
        raise PermissionError("w6_handoff_authority_escalation_forbidden")

    # Precondition 3 (early check): ZERO unresolved HIGH contradictions!
    if int(lesson["unresolved_high_contradiction_count"]) != 0:
        raise PermissionError("w6_handoff_blocked_by_unresolved_high_contradiction")

    proj = str(lesson["project_id"])
    lid = str(lesson["lesson_id"])
    prim_eid = str(lesson["primary_verified_episode_id"])

    # Precondition 2, 4, 5: Replay W6ExperienceStore events & verify all 3 role signatures, 4-role disjointness,
    # calibration snapshot(s), AND stored CognitiveEpisode digests inside ONE verified read!
    with _linux_fd_guard():
        conn = experience_store._connect_verified()
        try:
            conn.execute("BEGIN IMMEDIATE")
            try:
                experience_store._verify_integrity_on_conn(conn, project_id=proj)

                # Replay Stage 1, 2, 3 events for this lesson
                lesson_evs = _replay_stage_c_events_on_conn(
                    conn,
                    experience_store=experience_store,
                    project_id=proj,
                    episode_id=f"LESSON:{lid}",
                )
                draft_ev = next((e for e in lesson_evs if e["transition_id"] == TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED), None)
                crit_ev = next((e for e in lesson_evs if e["transition_id"] == TRANSITION_W6_LESSON_CRITIC_REVIEWED), None)
                final_ev = next((e for e in lesson_evs if e["transition_id"] == TRANSITION_W6_CANDIDATE_LESSON_VERIFIED), None)
                if draft_ev is None or crit_ev is None or final_ev is None:
                    raise PermissionError("w6_handoff_incomplete_three_stage_review_history")

                v_draft = verify_lesson_draft(
                    draft_ev["payload"]["lesson_draft"],
                    trust_bundle=w6_trust_bundle,
                    now_iso=now_iso,
                    expected_project_id=proj,
                )
                v_crit = verify_lesson_critic_review(
                    crit_ev["payload"]["lesson_critic_review"],
                    draft=v_draft,
                    trust_bundle=w6_trust_bundle,
                    now_iso=now_iso,
                    expected_project_id=proj,
                )

                # Precondition 4: Replay & strictly verify bound W6CalibrationSnapshot(s) (ALL must be CALIBRATED!)
                cal_evs = _replay_stage_c_events_on_conn(
                    conn,
                    experience_store=experience_store,
                    project_id=proj,
                    transition_id=TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED,
                )
                snaps_by_digest: dict[str, Mapping[str, Any]] = {}
                for cev in cal_evs:
                    sr = cev["payload"].get("calibration_snapshot")
                    if isinstance(sr, Mapping) and isinstance(sr.get("calibration_snapshot_digest"), str):
                        snaps_by_digest[str(sr["calibration_snapshot_digest"])] = sr

                def _load_calibrated_snap(dig: str, expected_kind: str) -> W6CalibrationSnapshot:
                    raw_s = snaps_by_digest.get(dig)
                    if raw_s is None:
                        raise PermissionError(f"w6_handoff_insufficient_calibration_evidence: snapshot {dig!r} missing")
                    snap_v = verify_calibration_snapshot(
                        raw_s,
                        trust_bundle=w6_trust_bundle,
                        now_iso=now_iso,
                        expected_project_id=proj,
                        expected_prediction_kind=expected_kind,
                        expected_digest=dig,
                    )
                    if snap_v.status != "CALIBRATED":
                        raise PermissionError(
                            f"w6_handoff_insufficient_calibration_evidence: snapshot {dig!r} status={snap_v.status!r}"
                        )
                    return snap_v

                prim_kind = str(lesson["primary_calibration_kind"])
                bin_dig = lesson["binary_calibration_snapshot_digest"]
                cont_dig = lesson["continuous_calibration_snapshot_digest"]
                bin_snap = _load_calibrated_snap(str(bin_dig), "binary_event_probability") if bin_dig is not None else None
                cont_snap = _load_calibrated_snap(str(cont_dig), "continuous_metric_interval") if cont_dig is not None else None
                bound_snaps = [s for s in (bin_snap, cont_snap) if s is not None]
                primary_snap = bin_snap if prim_kind == "binary_event_probability" else cont_snap
                if primary_snap is None:
                    raise PermissionError("w6_handoff_insufficient_calibration_evidence: primary snapshot missing")

                # Precondition 5: Load & verify stored primary CognitiveEpisode v1 & confirm episode_author_key_id!
                ep_row = experience_store._get_episode_row_on_conn(conn, project_id=proj, episode_id=prim_eid)
                if ep_row is None:
                    raise PermissionError(f"w6_handoff_primary_episode_not_found: {prim_eid!r}")
                stored_ep = verify_cognitive_episode(ep_row[0], trust_bundle=w6_trust_bundle, now_iso=now_iso)
                if (
                    str(stored_ep["episode_author_id"]) != str(v_draft["episode_author_id"])
                    or str(stored_ep["episode_author_key_id"]) != str(v_draft["episode_author_key_id"])
                ):
                    raise PermissionError("w6_handoff_primary_episode_author_key_mismatch")

                # Unified full 4-role (IDs + Ed25519 keys), 3-sig, bound-snapshot & 5-row verdict verification!
                v_lesson = verify_candidate_lesson(
                    lesson,
                    draft=v_draft,
                    critic_review=v_crit,
                    bound_snapshots=bound_snaps,
                    trust_bundle=w6_trust_bundle,
                    now_iso=now_iso,
                    expected_project_id=proj,
                )
                if str(final_ev["payload"]["candidate_lesson"]["lesson_digest"]) != str(v_lesson["lesson_digest"]):
                    raise PermissionError("w6_handoff_candidate_lesson_digest_mismatch_with_store")
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.close()

    # Optional live contradiction re-check if contradiction_engine provided (catches newly detected HIGH contradictions!)
    if contradiction_engine is not None:
        live_unres = contradiction_engine.list_contradictions(project_id=proj, only_unresolved=True)
        target_hyp = str(v_draft["target_hypothesis_id"])
        if any(str(c["target_hypothesis_id"]) == target_hyp and str(c["severity"]) == "HIGH" for c in live_unres):
            raise PermissionError("w6_handoff_blocked_by_live_unresolved_high_contradiction")

    if str(stored_ep["episode_digest"]) not in v_lesson["supporting_episode_digests"]:
        raise PermissionError("w6_handoff_primary_episode_not_in_supporting_digests")
    if stored_ep["epistemic_class"] != "verified_execution_evidence" or stored_ep["outcome_status"] != "VERIFIED_POSITIVE":
        raise PermissionError("w6_handoff_primary_episode_not_verified_positive")

    # Precondition 5 (continued): Cross-check EVERY upstream W5 digest in primary_bundle against stored CognitiveEpisode!
    w5_val = _load_w5_contract_validator()
    task_plain = _unfreeze_for_json(primary_bundle.research_task)
    hset_plain = _unfreeze_for_json(primary_bundle.hypothesis_set)
    eb_plain = _unfreeze_for_json(primary_bundle.evidence_bundle)
    spec_plain = _unfreeze_for_json(primary_bundle.experiment_spec)
    rec_plain = _unfreeze_for_json(primary_bundle.execution_receipt)
    tel_plain = _unfreeze_for_json(primary_bundle.telemetry_envelope)
    crit_plain = _unfreeze_for_json(primary_bundle.critic_report)
    dec_plain = _unfreeze_for_json(primary_bundle.decision_envelope)
    att_plain = _unfreeze_for_json(primary_bundle.verification_attestation)

    if (
        jcs_sha256(task_plain) != str(stored_ep["research_task_digest"])
        or jcs_sha256(hset_plain) != str(stored_ep["hypothesis_set_digest"])
        or w5_val.require_valid_w5_contract(spec_plain) != str(stored_ep["experiment_spec_digest"])
        or w5_val.require_valid_w5_contract(rec_plain) != str(stored_ep["execution_receipt_digest"])
        or jcs_sha256(tel_plain) != str(stored_ep["execution_telemetry_digest"])
        or w5_val.require_valid_w5_contract(crit_plain) != str(stored_ep["critic_report_digest"])
        or jcs_sha256(dec_plain) != str(stored_ep["verification_decision_digest"])
        or jcs_sha256(att_plain) != str(stored_ep["verification_attestation_digest"])
    ):
        raise PermissionError("w6_handoff_primary_bundle_digest_mismatch_with_stored_episode")
    if str(dec_plain.get("verdict")) != "VERIFIED" or str(att_plain.get("verdict")) != "VERIFIED":
        raise PermissionError("w6_handoff_primary_bundle_not_verified")
    w5_val.require_valid_w5_contract(eb_plain)
    if hashlib.sha256(primary_bundle.raw_provenance_receipt.encode("utf-8")).hexdigest() != str(
        rec_plain.get("evidence_provenance_receipt_sha256")
    ):
        raise PermissionError("w6_handoff_provenance_receipt_sha256_mismatch")

    man_plain = _unfreeze_for_json(primary_bundle.manifest)
    cre_plain = _unfreeze_for_json(primary_bundle.critic_review_envelope)
    if str(man_plain.get("execution_request_digest")) != str(tel_plain.get("execution_request_digest")):
        raise PermissionError("w6_handoff_manifest_request_digest_mismatch")
    if (
        str(cre_plain.get("critic_report_canonical_sha256")) != str(stored_ep["critic_report_digest"])
        or str(cre_plain.get("critic_report_jcs_sha256")) != jcs_sha256(crit_plain)
    ):
        raise PermissionError("w6_handoff_critic_review_envelope_digest_mismatch")

    # Verify raw input_artifacts & output_artifacts cryptographically against execution_receipt digests
    # BEFORE trusting experiment_metrics_output.json["claimed_epistemic_status"]!
    try:
        art_bundle = build_verified_artifact_bundle(
            input_artifacts=primary_bundle.input_artifacts,
            output_artifacts=primary_bundle.output_artifacts,
        )
    except Exception as exc:
        raise PermissionError(f"w6_handoff_invalid_artifact_bundle: {exc}") from exc
    if (
        art_bundle.input_digest != str(rec_plain.get("input_digest"))
        or art_bundle.output_digest != str(rec_plain.get("output_digest"))
    ):
        raise PermissionError("w6_handoff_artifact_bundle_digest_mismatch_with_receipt")

    # Precondition 6: Mandatory verified `source_epistemic_basis` extraction from `experiment_metrics_output.json` (W5-C15)
    metrics_raw = primary_bundle.output_artifacts.get("experiment_metrics_output.json")
    if not isinstance(metrics_raw, bytes) or not metrics_raw:
        raise PermissionError("w6_handoff_missing_verified_epistemic_basis: experiment_metrics_output.json missing")
    try:
        metrics_obj = parse_strict_json(metrics_raw)
    except Exception as exc:
        raise PermissionError(f"w6_handoff_missing_verified_epistemic_basis: malformed JSON ({exc})") from exc
    if not isinstance(metrics_obj, Mapping):
        raise PermissionError("w6_handoff_missing_verified_epistemic_basis: metrics output must be JSON object")
    raw_basis = metrics_obj.get("claimed_epistemic_status")
    if not isinstance(raw_basis, str) or raw_basis.strip() not in VALID_EMPIRICAL_BASES:
        raise PermissionError(
            f"w6_handoff_missing_verified_epistemic_basis: invalid claimed_epistemic_status {raw_basis!r}"
        )
    verified_artifact_basis = raw_basis.strip()

    # Section 5.3.3: Exact deterministic segregated confidence & uncertainty formula
    if prim_kind == "binary_event_probability":
        assert primary_snap.ece is not None and primary_snap.overconfidence_gap is not None
        raw_conf = round(1.0 - max(primary_snap.ece, max(primary_snap.overconfidence_gap, 0.0)), 6)
    else:
        assert primary_snap.empirical_coverage is not None and primary_snap.aggregate_interval_calibration_error is not None
        raw_conf = round(
            max(0.0, primary_snap.empirical_coverage - primary_snap.aggregate_interval_calibration_error), 6
        )

    has_caveats = bool(v_lesson["refuting_or_caveat_episode_digests"] or v_lesson["unresolved_contradiction_ids"])
    caveat_cap = 0.90 if has_caveats else 0.95
    confidence = round(min(max(raw_conf, 0.0), caveat_cap), 6)
    uncertainty = round(1.0 - confidence, 6)

    # Section 5.3.3: Exact `EPISTEMIC_STATUS_TO_CATEGORY` & `W5-C15` status/category mapping
    if len(v_lesson["unresolved_contradiction_ids"]) > 0:
        target_status = "disputed"
        target_category = "hypothesis"
    elif len(v_lesson["refuting_or_caveat_episode_digests"]) > 0 or verified_artifact_basis not in {"observed", "derived"}:
        target_status = "inferred"
        target_category = "hypothesis"
    else:
        target_status = "observed" if len(v_lesson["supporting_episode_digests"]) == 1 else "derived"
        target_category = "fact"
    if EPISTEMIC_STATUS_TO_CATEGORY[target_status] != target_category:
        raise AssertionError("internal epistemic category mapping mismatch")

    # Section 5.3.4: Exact `_ASSERTION_CANDIDATE_KEYS` + verbatim passthrough kwargs for frozen `create_proposal()`
    if operation_kind == "ASSERT_NEW":
        if expected_active_version != 0 or expected_active_assertion_id is not None:
            raise ValueError("ASSERT_NEW requires expected_active_version==0 and expected_active_assertion_id=None")
        version = 1
        supersedes_assertion_id = None
    else:
        if expected_active_version < 1 or not expected_active_assertion_id:
            raise ValueError("SUPERSEDE_REVISION requires expected_active_version>=1 and expected_active_assertion_id")
        version = expected_active_version + 1
        supersedes_assertion_id = expected_active_assertion_id

    object_value_payload = {
        "statement": v_lesson["statement"],
        "lesson_digest": v_lesson["lesson_digest"],
        "applicability_scope": v_lesson["applicability_scope"],
        "refuting_or_caveat_episode_digests": v_lesson["refuting_or_caveat_episode_digests"],
        "unresolved_contradiction_ids": v_lesson["unresolved_contradiction_ids"],
    }
    object_value_str = json.dumps(object_value_payload, sort_keys=True, separators=(",", ":"), allow_nan=False)
    finished_at = str(rec_plain["finished_at"])

    assertion_candidate = {
        "subject": str(v_lesson["target_subject"]),
        "predicate": str(v_lesson["target_predicate"]),
        "object_value": object_value_str,
        "layer": str(v_lesson["target_layer"]),
        "version": version,
        "confidence": confidence,
        "uncertainty": uncertainty,
        "valid_time": finished_at,
        "observed_time": finished_at,
        "supersedes_assertion_id": supersedes_assertion_id,
    }
    source_lineage = tuple(str(src["source_id"]) for src in eb_plain.get("sources", ()))
    if not source_lineage:
        raise PermissionError("w6_handoff_empty_source_lineage")

    extra_upstream_participants = (
        str(v_lesson["episode_author_id"]),
        str(v_lesson["experience_synthesizer_id"]),
        str(v_lesson["learning_critic_id"]),
        str(v_lesson["learning_verifier_id"]),
    )

    kwargs: dict[str, Any] = {
        "decision_envelope": primary_bundle.decision_envelope,
        "verification_attestation": primary_bundle.verification_attestation,
        "research_task": primary_bundle.research_task,
        "hypothesis_set": primary_bundle.hypothesis_set,
        "evidence_bundle": primary_bundle.evidence_bundle,
        "experiment_spec": primary_bundle.experiment_spec,
        "manifest": primary_bundle.manifest,
        "execution_receipt": primary_bundle.execution_receipt,
        "raw_provenance_receipt": primary_bundle.raw_provenance_receipt,
        "telemetry_envelope": primary_bundle.telemetry_envelope,
        "source_actor_provenance": primary_bundle.source_actor_provenance,
        "recording_provenance": primary_bundle.recording_provenance,
        "critic_report": primary_bundle.critic_report,
        "critic_review_envelope": primary_bundle.critic_review_envelope,
        "expected_input_digest": str(rec_plain["input_digest"]),
        "expected_output_digest": str(rec_plain["output_digest"]),
        "assertion_candidate": assertion_candidate,
        "target_status": target_status,
        "target_category": target_category,
        "source_lineage": source_lineage,
        "operation_kind": operation_kind,
        "expected_active_version": expected_active_version,
        "expected_active_assertion_id": expected_active_assertion_id,
        "proposal_version": proposal_version,
        "supersedes_proposal_id": supersedes_proposal_id,
        "reason": f"W6 CandidateLesson handoff lesson_id={lid} lesson_digest={v_lesson['lesson_digest']}",
        "risk_tier": risk_tier,
        "affects_downstream_rules": affects_downstream_rules,
        "ttl_seconds": ttl_seconds,
        "proposal_id": proposal_id,
        "source_epistemic_basis": verified_artifact_basis,
        "input_artifacts": primary_bundle.input_artifacts,
        "output_artifacts": primary_bundle.output_artifacts,
        "extra_upstream_participant_ids": extra_upstream_participants,
        "task_evidence_v2_context": task_evidence_v2_context,
    }
    return kwargs


__all__ = [
    "DOMAIN_W6_CALIBRATION_SNAPSHOT_V1",
    "DOMAIN_W6_CANDIDATE_LESSON_VERIFIER_V1",
    "DOMAIN_W6_LESSON_CRITIC_REVIEW_V1",
    "DOMAIN_W6_LESSON_DRAFT_V1",
    "DOMAIN_W6_PROTOCOL_REVISION_V1",
    "TRANSITION_W6_CALIBRATION_SNAPSHOT_RECORDED",
    "TRANSITION_W6_CANDIDATE_LESSON_VERIFIED",
    "TRANSITION_W6_LESSON_CRITIC_REVIEWED",
    "TRANSITION_W6_LESSON_DRAFT_SYNTHESIZED",
    "TRANSITION_W6_PRIORITY_PLAN_RECORDED",
    "TRANSITION_W6_PROTOCOL_REVISION_RECORDED",
    "VALID_ANTI_REPEAT_STATUSES",
    "VALID_CALIBRATION_STATUSES",
    "VALID_LESSON_CRITIC_RECOMMENDATIONS",
    "VALID_LESSON_LIFECYCLE_STATES",
    "VALID_LESSON_REVIEW_VERDICTS",
    "ExperimentCandidate",
    "ExperimentPrioritizer",
    "LearningReviewGate",
    "UncertaintyCalibrator",
    "W6CalibrationSnapshot",
    "W6PrimaryVerifiedW5Bundle",
    "build_w5_s5_proposal_inputs_from_candidate_lesson",
    "compute_expected_information_gain",
    "compute_expected_stage3_verdict",
    "protocol_delta_ref_from_revision",
    "validate_w6c_contract",
    "verify_calibration_snapshot",
    "verify_candidate_lesson",
    "verify_lesson_critic_review",
    "verify_lesson_draft",
    "verify_protocol_revision",
]
