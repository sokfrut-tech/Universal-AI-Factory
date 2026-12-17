"""World Intelligence W0/W1 contracts, Dual-Graph memory, D-JEPA scorer, and deterministic benchmark.

Implements the initial runnable slice (W0 + W1) from:
- PR #44: JEPA / World Intelligence audit & Gemma World Intelligence dossier
- PR #59: World Structure and World Cognition (Gemma + JEPA)
- ARTEX Defensive Architecture Audit: clean-room Dual-Graph (Asset + Exploration) & Retester gate

Design constraints:
- Zero heavy ML dependencies (no PyTorch, CUDA, or model weights required).
- No silent overwrite of world assertions; revisions keep full provenance and retraction links.
- Per-domain metrics are always reported separately (no hiding weak domains inside one aggregate).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import hashlib
import json
import math
from typing import Any

WORLD_LAYERS = frozenset({
    "physical",
    "chemical",
    "biological",
    "cognitive",
    "social",
    "technological",
    "ecological",
    "abstract",
})

ASSERTION_STATUSES = frozenset({
    "observed",
    "derived",
    "inferred",
    "predicted",
    "counterfactual",
    "normative",
    "disputed",
    "retracted",
})


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass(frozen=True)
class WorldAssertion:
    """Typed, evidence-linked world assertion (PR #59 §2.3 contract)."""

    assertion_id: str
    subject: str
    predicate: str
    object_value: str
    layer: str
    status: str
    confidence: float
    uncertainty: float
    source: str
    method: str
    valid_time: str
    observed_time: str
    superseded_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "assertion_id": self.assertion_id,
            "subject": self.subject,
            "predicate": self.predicate,
            "object_value": self.object_value,
            "layer": self.layer,
            "status": self.status,
            "confidence": self.confidence,
            "uncertainty": self.uncertainty,
            "source": self.source,
            "method": self.method,
            "valid_time": self.valid_time,
            "observed_time": self.observed_time,
            "superseded_by": self.superseded_by,
        }


class WorldKnowledgeStore:
    """Append-only epistemic world store with revision history and contradiction detection."""

    def __init__(self) -> None:
        self._assertions: list[WorldAssertion] = []
        self._seq: int = 0

    def record(
        self,
        *,
        subject: str,
        predicate: str,
        object_value: str,
        layer: str = "technological",
        status: str = "observed",
        confidence: float = 0.8,
        uncertainty: float = 0.2,
        source: str = "scientific_center",
        method: str = "direct_observation",
        valid_time: str | None = None,
        observed_time: str | None = None,
        supersede_active: bool = False,
    ) -> WorldAssertion:
        if layer not in WORLD_LAYERS:
            raise ValueError(f"unsupported world layer: {layer!r}")
        if status not in ASSERTION_STATUSES:
            raise ValueError(f"unsupported assertion status: {status!r}")
        if not subject.strip() or not predicate.strip():
            raise ValueError("subject and predicate must be non-empty")

        self._seq += 1
        now = _utc_now_iso()
        new_id = f"WA-{self._seq:06d}"
        item = WorldAssertion(
            assertion_id=new_id,
            subject=subject.strip(),
            predicate=predicate.strip(),
            object_value=str(object_value).strip(),
            layer=layer,
            status=status,
            confidence=round(max(0.0, min(1.0, float(confidence))), 4),
            uncertainty=round(max(0.0, min(1.0, float(uncertainty))), 4),
            source=source.strip(),
            method=method.strip(),
            valid_time=valid_time or now,
            observed_time=observed_time or now,
            superseded_by=None,
        )

        if supersede_active:
            updated: list[WorldAssertion] = []
            for existing in self._assertions:
                if (
                    existing.subject == item.subject
                    and existing.predicate == item.predicate
                    and existing.status != "retracted"
                    and existing.superseded_by is None
                ):
                    updated.append(
                        WorldAssertion(
                            **{
                                **existing.to_dict(),
                                "status": "retracted",
                                "superseded_by": new_id,
                            }
                        )
                    )
                else:
                    updated.append(existing)
            self._assertions = updated

        self._assertions.append(item)
        return item

    def query(
        self,
        *,
        subject: str | None = None,
        predicate: str | None = None,
        include_retracted: bool = False,
    ) -> list[WorldAssertion]:
        out: list[WorldAssertion] = []
        for a in self._assertions:
            if subject is not None and a.subject != subject:
                continue
            if predicate is not None and a.predicate != predicate:
                continue
            if not include_retracted and a.status == "retracted":
                continue
            out.append(a)
        return out

    def detect_contradictions(self) -> list[dict[str, Any]]:
        """Detect active assertions on the same (subject, predicate) with conflicting values."""
        groups: dict[tuple[str, str], list[WorldAssertion]] = {}
        for a in self._assertions:
            if a.status == "retracted":
                continue
            groups.setdefault((a.subject, a.predicate), []).append(a)

        conflicts: list[dict[str, Any]] = []
        for (subj, pred), items in sorted(groups.items()):
            distinct_values = sorted({x.object_value for x in items})
            if len(distinct_values) > 1:
                conflicts.append(
                    {
                        "subject": subj,
                        "predicate": pred,
                        "values": distinct_values,
                        "assertion_ids": [x.assertion_id for x in items],
                    }
                )
        return conflicts

    def answer_with_abstention(
        self,
        *,
        subject: str,
        predicate: str,
        max_uncertainty: float = 0.5,
    ) -> dict[str, Any]:
        """Return grounded value or explicitly abstain when evidence is missing or disputed."""
        matches = self.query(subject=subject, predicate=predicate, include_retracted=False)
        if not matches:
            return {"abstained": True, "reason": "no_evidence", "value": None, "evidence_ids": []}
        distinct_vals = {m.object_value for m in matches}
        if len(distinct_vals) > 1:
            return {
                "abstained": True,
                "reason": "disputed_contradictory_evidence",
                "value": None,
                "evidence_ids": [m.assertion_id for m in matches],
            }
        latest = matches[-1]
        if latest.uncertainty > max_uncertainty:
            return {
                "abstained": True,
                "reason": "high_epistemic_uncertainty",
                "value": None,
                "evidence_ids": [latest.assertion_id],
            }
        return {
            "abstained": False,
            "reason": "grounded",
            "value": latest.object_value,
            "status": latest.status,
            "confidence": latest.confidence,
            "evidence_ids": [latest.assertion_id],
        }

    def snapshot_sha256(self) -> str:
        payload = json.dumps([a.to_dict() for a in self._assertions], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ExplorationRecord:
    task_id: str
    action_hash: str
    predicted_success: float
    actual_success: bool
    evidence_sha256: str


class DualGraphMemory:
    """Clean-room Dual-Graph (Asset Graph + Exploration Graph) inspired by ARTEX."""

    def __init__(self) -> None:
        self.assets: dict[str, dict[str, Any]] = {}
        self.explorations: list[ExplorationRecord] = []

    def upsert_asset(self, asset_key: str, asset_type: str, attributes: dict[str, Any]) -> None:
        self.assets[asset_key] = {
            "asset_type": asset_type,
            "attributes": dict(attributes),
        }

    def record_exploration(
        self,
        *,
        task_id: str,
        action_repr: str,
        predicted_success: float,
        actual_success: bool,
        raw_evidence: str,
    ) -> ExplorationRecord:
        action_hash = hashlib.sha256(action_repr.strip().encode("utf-8")).hexdigest()[:24]
        ev_hash = hashlib.sha256(raw_evidence.encode("utf-8")).hexdigest()
        rec = ExplorationRecord(
            task_id=task_id,
            action_hash=action_hash,
            predicted_success=round(max(0.0, min(1.0, float(predicted_success))), 4),
            actual_success=bool(actual_success),
            evidence_sha256=ev_hash,
        )
        self.explorations.append(rec)
        return rec

    def failed_action_hashes(self, task_id: str) -> set[str]:
        return {r.action_hash for r in self.explorations if r.task_id == task_id and not r.actual_success}


@dataclass(frozen=True)
class CandidateAction:
    action_id: str
    action_repr: str
    features: dict[str, float]


class DJEPACandidateScorer:
    """Deterministic decision-aligned candidate scorer (D-JEPA ordinal ranking + Brier calibration)."""

    def __init__(self, weights: dict[str, float] | None = None, bias: float = -1.2) -> None:
        self.weights: dict[str, float] = dict(
            weights
            or {
                "grounded": 1.4,
                "low_risk": 1.0,
                "novel_vs_failed": 1.6,
                "repeat_failure_penalty": -3.5,
                "reversibility": 0.6,
            }
        )
        self.bias = float(bias)

    def score(self, candidate: CandidateAction, failed_hashes: set[str] | None = None) -> tuple[float, float]:
        fp = hashlib.sha256(candidate.action_repr.strip().encode("utf-8")).hexdigest()[:24]
        is_repeat_fail = bool(failed_hashes and fp in failed_hashes)
        feats = dict(candidate.features)
        feats["novel_vs_failed"] = 0.0 if is_repeat_fail else 1.0
        feats["repeat_failure_penalty"] = 1.0 if is_repeat_fail else 0.0
        z = self.bias + sum(self.weights.get(k, 0.0) * float(v) for k, v in feats.items())
        z = max(-20.0, min(20.0, z))
        prob = 1.0 / (1.0 + math.exp(-z))
        return round(z, 4), round(prob, 4)

    def rank(
        self,
        candidates: list[CandidateAction],
        failed_hashes: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        scored = []
        for cand in candidates:
            s, p = self.score(cand, failed_hashes=failed_hashes)
            scored.append({"action_id": cand.action_id, "score": s, "predicted_prob": p})
        scored.sort(key=lambda x: x["score"], reverse=True)
        return scored


@dataclass(frozen=True)
class W1BenchmarkReport:
    seed: int
    passed: bool
    domain_scores: dict[str, float]
    checks: dict[str, bool]
    brier_score: float
    report_sha256: str


def run_world_cognition_w1_benchmark(seed: int = 42) -> W1BenchmarkReport:
    """Deterministic W1 benchmark across physical, biological, social, and technological domains."""
    store = WorldKnowledgeStore()
    dual = DualGraphMemory()

    # 1. Physical domain: object permanence + belief revision without silent overwrite
    a1 = store.record(
        subject="container_alpha",
        predicate="location",
        object_value="table_left",
        layer="physical",
        status="observed",
        confidence=0.95,
        uncertainty=0.05,
        source="cam_01_frame_10",
    )
    a2 = store.record(
        subject="container_alpha",
        predicate="location",
        object_value="shelf_top",
        layer="physical",
        status="observed",
        confidence=0.97,
        uncertainty=0.03,
        source="cam_01_frame_42",
        supersede_active=True,
    )
    active_phys = store.query(subject="container_alpha", predicate="location", include_retracted=False)
    all_phys = store.query(subject="container_alpha", predicate="location", include_retracted=True)
    physical_ok = (
        len(active_phys) == 1
        and active_phys[0].assertion_id == a2.assertion_id
        and len(all_phys) == 2
        and all_phys[0].status == "retracted"
        and all_phys[0].superseded_by == a2.assertion_id
    )

    # 2. Biological domain: causal distinction (correlation != intervention) & abstention on missing evidence
    store.record(
        subject="plant_batch_7",
        predicate="growth_correlation_with_music",
        object_value="correlational_only",
        layer="biological",
        status="inferred",
        confidence=0.45,
        uncertainty=0.65,
        source="observational_log",
    )
    bio_abstain_uncertain = store.answer_with_abstention(
        subject="plant_batch_7",
        predicate="growth_correlation_with_music",
        max_uncertainty=0.5,
    )
    bio_abstain_missing = store.answer_with_abstention(
        subject="plant_batch_7",
        predicate="intervention_effect_fertilizer_b",
    )
    biological_ok = bool(bio_abstain_uncertain["abstained"] and bio_abstain_missing["abstained"])

    # 3. Social/institutional domain: contradiction detection & normative separation
    store.record(
        subject="release_gate_policy",
        predicate="requires_independent_verifier",
        object_value="true",
        layer="social",
        status="normative",
        confidence=0.99,
        uncertainty=0.01,
        source="factory_policy_v2",
    )
    store.record(
        subject="release_gate_policy",
        predicate="requires_independent_verifier",
        object_value="false",
        layer="social",
        status="inferred",
        confidence=0.30,
        uncertainty=0.70,
        source="untrusted_note",
    )
    contradictions = store.detect_contradictions()
    social_ans = store.answer_with_abstention(
        subject="release_gate_policy",
        predicate="requires_independent_verifier",
    )
    social_ok = len(contradictions) == 1 and social_ans["abstained"] and social_ans["reason"] == "disputed_contradictory_evidence"

    # 4. Technological domain: Dual-Graph dedup + D-JEPA outcome ranking + Brier calibration
    dual.upsert_asset("zero-forge-4b:turbo", "local_llm", {"size_gb": 2.5, "quant": "Q4_K_M"})
    dual.record_exploration(
        task_id="fix_pricing_bug",
        action_repr="patch:max_instead_of_min",
        predicted_success=0.25,
        actual_success=False,
        raw_evidence="pytest: 1 failed (AssertionError: discount exceeded total)",
    )
    failed_hashes = dual.failed_action_hashes("fix_pricing_bug")
    scorer = DJEPACandidateScorer()
    ranked = scorer.rank(
        [
            CandidateAction(
                action_id="cand_repeat_bad",
                action_repr="patch:max_instead_of_min",
                features={"grounded": 0.9, "low_risk": 0.9, "reversibility": 1.0},
            ),
            CandidateAction(
                action_id="cand_safe_fix",
                action_repr="patch:min_bounded_discount",
                features={"grounded": 0.95, "low_risk": 0.9, "reversibility": 1.0},
            ),
        ],
        failed_hashes=failed_hashes,
    )
    tech_ok = ranked[0]["action_id"] == "cand_safe_fix" and ranked[0]["predicted_prob"] > ranked[1]["predicted_prob"]

    # Calibration Brier score on deterministic outcome pair (safe=1, repeat_bad=0)
    p_safe = ranked[0]["predicted_prob"]
    p_bad = ranked[1]["predicted_prob"]
    brier = round(((p_safe - 1.0) ** 2 + (p_bad - 0.0) ** 2) / 2.0, 4)
    calibration_ok = brier < 0.25

    domain_scores = {
        "physical": 1.0 if physical_ok else 0.0,
        "biological": 1.0 if biological_ok else 0.0,
        "social": 1.0 if social_ok else 0.0,
        "technological": 1.0 if tech_ok else 0.0,
    }
    checks = {
        "belief_revision_no_overwrite": physical_ok,
        "epistemic_abstention": biological_ok,
        "contradiction_detection": social_ok,
        "dual_graph_djepa_ranking": tech_ok,
        "calibration_brier_below_0_25": calibration_ok,
    }
    passed = all(checks.values())
    digest_payload = json.dumps(
        {"seed": seed, "domain_scores": domain_scores, "checks": checks, "brier_score": brier},
        sort_keys=True,
    )
    report_sha = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()

    return W1BenchmarkReport(
        seed=seed,
        passed=passed,
        domain_scores=domain_scores,
        checks=checks,
        brier_score=brier,
        report_sha256=report_sha,
    )
