"""World Intelligence W4: Cognitive System (Transition Predictor, Planner->Worker->Retester, Causal Verification).

Implements W4 on top of W0-W3 without heavy ML dependencies:
1. ActionConsequencePredictor: compact trainable residual transition model (state, action) -> predicted_next_state
   with online MSE learning, goal-distance evaluation, and SHA-256 verified weight persistence.
2. CausalVerifier: distinguishes observational correlation from interventional causation, checks confounder
   stratification (backdoor adjustment), and rejects causal overclaims when intervention evidence is absent.
3. CognitiveControlLoop (Planner -> Worker -> Independent Retester): enforces pairwise-distinct role IDs,
   combines WorldKnowledgeStore + DualGraphMemory + DJEPACandidateScorer + ActionConsequencePredictor,
   binds raw evidence digests, and writes every step to the append-only hash-chained world event ledger.
4. ControlledSelfImprovementGate: promotes updated candidate weights only when per-domain scores across
   physical/biological/social/technological domains pass anti-forgetting checks and Brier calibration;
   otherwise executes an explicit rollback recorded in the ledger.

Scientific scope & explicit boundaries:
- `ActionConsequencePredictor` is a compact linear-residual transition prototype for structured/synthetic state
  vectors, NOT a full visual/video neural JEPA (such as V-JEPA 2 or H-JEPA).
- Full Gemma + JEPA multimodal evaluation requires a separate independent benchmark on real held-out tasks.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import math
from pathlib import Path
from typing import Any, Callable

from .world_intelligence import (
    CandidateAction,
    DJEPACandidateScorer,
    DualGraphMemory,
    WorldKnowledgeStore,
    _canonical_json,
    _sha256_text,
)


# =============================================================================
# 1. JEPA-STYLE ACTION-CONDITIONED CONSEQUENCE PREDICTOR
# =============================================================================
class ActionConsequencePredictor:
    """Compact residual latent dynamics predictor: s_next_hat = s + W @ [s; a] + b."""

    def __init__(self, state_dim: int, action_dim: int) -> None:
        if state_dim <= 0 or action_dim <= 0:
            raise ValueError("state_dim and action_dim must be positive")
        self.state_dim = int(state_dim)
        self.action_dim = int(action_dim)
        in_dim = self.state_dim + self.action_dim
        self.weights: list[list[float]] = [[0.0 for _ in range(in_dim)] for _ in range(self.state_dim)]
        self.bias: list[float] = [0.0 for _ in range(self.state_dim)]
        self.updates: int = 0

    def _validate(self, state: list[float], action: list[float]) -> list[float]:
        if len(state) != self.state_dim:
            raise ValueError(f"expected state dim {self.state_dim}, got {len(state)}")
        if len(action) != self.action_dim:
            raise ValueError(f"expected action dim {self.action_dim}, got {len(action)}")
        return [float(x) for x in state] + [float(x) for x in action]

    def predict_next_state(self, state: list[float], action: list[float]) -> list[float]:
        x = self._validate(state, action)
        out: list[float] = []
        for i in range(self.state_dim):
            delta = self.bias[i] + sum(self.weights[i][j] * x[j] for j in range(len(x)))
            out.append(round(float(state[i]) + delta, 6))
        return out

    @staticmethod
    def l2_distance(a: list[float], b: list[float]) -> float:
        if len(a) != len(b):
            raise ValueError("vector dimensions must match")
        return round(math.sqrt(sum((float(x) - float(y)) ** 2 for x, y in zip(a, b))), 6)

    def update(
        self,
        *,
        state: list[float],
        action: list[float],
        actual_next_state: list[float],
        lr: float = 0.15,
    ) -> float:
        """Online residual transition update; returns pre-update L2 prediction error."""
        if len(actual_next_state) != self.state_dim:
            raise ValueError(f"expected actual_next_state dim {self.state_dim}, got {len(actual_next_state)}")
        x = self._validate(state, action)
        pred = self.predict_next_state(state, action)
        err_l2 = self.l2_distance(pred, actual_next_state)

        for i in range(self.state_dim):
            err_i = float(actual_next_state[i]) - pred[i]
            self.bias[i] = max(-10.0, min(10.0, self.bias[i] + lr * err_i))
            for j in range(len(x)):
                w_new = self.weights[i][j] + lr * err_i * x[j]
                self.weights[i][j] = max(-10.0, min(10.0, w_new))
        self.updates += 1
        return err_l2

    def save(self, path: Path | str) -> str:
        core = {
            "schema_version": "jepa-transition@v1",
            "state_dim": self.state_dim,
            "action_dim": self.action_dim,
            "weights": [[round(v, 6) for v in row] for row in self.weights],
            "bias": [round(v, 6) for v in self.bias],
            "updates": self.updates,
        }
        digest = _sha256_text(_canonical_json(core))
        payload = {**core, "weights_sha256": digest}
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        return digest

    @classmethod
    def load(cls, path: Path | str) -> "ActionConsequencePredictor":
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        saved_sha = str(payload.get("weights_sha256", ""))
        core = {k: v for k, v in payload.items() if k != "weights_sha256"}
        if saved_sha != _sha256_text(_canonical_json(core)):
            raise ValueError("corrupted JEPA transition weights: SHA-256 mismatch")
        model = cls(int(payload["state_dim"]), int(payload["action_dim"]))
        model.weights = [[float(v) for v in row] for row in payload["weights"]]
        model.bias = [float(v) for v in payload["bias"]]
        model.updates = int(payload.get("updates", 0))
        return model


# =============================================================================
# 2. CAUSAL VERIFICATION (CORRELATION VS INTERVENTION + CONFOUNDER CHECK)
# =============================================================================
@dataclass(frozen=True)
class CausalSample:
    x: int  # treatment/cause indicator (0 or 1)
    y: int  # outcome indicator (0 or 1)
    z: int = 0  # observed confounder stratum
    is_intervention: bool = False  # True only for randomized/controlled do(X) trials


@dataclass(frozen=True)
class CausalAssessment:
    cause: str
    effect: str
    observational_diff: float | None
    adjusted_backdoor_ate: float | None
    interventional_ate: float | None
    confounding_detected: bool
    causal_claim_supported: bool
    recommended_status: str
    reason: str


class CausalVerifier:
    """Separates observational correlation from backdoor-adjusted / interventional causation."""

    @staticmethod
    def _mean_y(samples: list[CausalSample], x_val: int) -> float | None:
        subset = [s.y for s in samples if s.x == x_val]
        if not subset:
            return None
        return sum(subset) / len(subset)

    def verify(
        self,
        *,
        cause: str,
        effect: str,
        samples: list[CausalSample],
        min_effect: float = 0.15,
        require_intervention: bool = True,
    ) -> CausalAssessment:
        obs = [s for s in samples if not s.is_intervention]
        inter = [s for s in samples if s.is_intervention]

        obs_diff: float | None = None
        if obs:
            m1, m0 = self._mean_y(obs, 1), self._mean_y(obs, 0)
            if m1 is not None and m0 is not None:
                obs_diff = round(m1 - m0, 4)

        # Backdoor adjustment over observed confounder strata Z
        adj_ate: float | None = None
        if obs:
            strata = sorted({s.z for s in obs})
            weighted_sum = 0.0
            total_w = 0
            valid_strata = True
            for z_val in strata:
                sub = [s for s in obs if s.z == z_val]
                m1, m0 = self._mean_y(sub, 1), self._mean_y(sub, 0)
                if m1 is None or m0 is None:
                    valid_strata = False
                    break
                weighted_sum += len(sub) * (m1 - m0)
                total_w += len(sub)
            if valid_strata and total_w > 0:
                adj_ate = round(weighted_sum / total_w, 4)

        # Direct interventional ATE: P(Y=1 | do(X=1)) - P(Y=1 | do(X=0))
        inter_ate: float | None = None
        if inter:
            m1, m0 = self._mean_y(inter, 1), self._mean_y(inter, 0)
            if m1 is not None and m0 is not None:
                inter_ate = round(m1 - m0, 4)

        confounding = False
        if obs_diff is not None and adj_ate is not None and abs(obs_diff - adj_ate) >= 0.15:
            confounding = True
        if obs_diff is not None and inter_ate is not None and abs(obs_diff - inter_ate) >= 0.15:
            confounding = True

        # Decision policy: prevent causal overclaim from passive correlation alone
        if inter_ate is not None:
            if inter_ate >= min_effect:
                return CausalAssessment(
                    cause=cause,
                    effect=effect,
                    observational_diff=obs_diff,
                    adjusted_backdoor_ate=adj_ate,
                    interventional_ate=inter_ate,
                    confounding_detected=confounding,
                    causal_claim_supported=True,
                    recommended_status="observed",
                    reason="intervention_supported_causal_effect",
                )
            return CausalAssessment(
                cause=cause,
                effect=effect,
                observational_diff=obs_diff,
                adjusted_backdoor_ate=adj_ate,
                interventional_ate=inter_ate,
                confounding_detected=confounding,
                causal_claim_supported=False,
                recommended_status="retracted" if (obs_diff and obs_diff >= min_effect) else "inferred",
                reason="spurious_correlation_refuted_by_intervention",
            )

        if require_intervention:
            return CausalAssessment(
                cause=cause,
                effect=effect,
                observational_diff=obs_diff,
                adjusted_backdoor_ate=adj_ate,
                interventional_ate=None,
                confounding_detected=confounding,
                causal_claim_supported=False,
                recommended_status="inferred",
                reason="observational_only_no_intervention_evidence",
            )

        supported = adj_ate is not None and adj_ate >= min_effect
        return CausalAssessment(
            cause=cause,
            effect=effect,
            observational_diff=obs_diff,
            adjusted_backdoor_ate=adj_ate,
            interventional_ate=None,
            confounding_detected=confounding,
            causal_claim_supported=supported,
            recommended_status="derived" if supported else "inferred",
            reason="backdoor_adjusted_effect" if supported else "insufficient_adjusted_effect",
        )


# =============================================================================
# 3. PLANNER -> WORKER -> INDEPENDENT RETESTER COGNITIVE LOOP
# =============================================================================
@dataclass(frozen=True)
class PlannedAction:
    candidate: CandidateAction
    action_vector: list[float]
    predicted_next_state: list[float]
    predicted_success_prob: float
    predicted_goal_distance: float


@dataclass(frozen=True)
class ExecutionOutcome:
    actual_next_state: list[float]
    worker_reported_success: bool
    raw_evidence: str


@dataclass(frozen=True)
class CognitiveStepResult:
    task_id: str
    planner_id: str
    worker_id: str
    retester_id: str
    chosen_action_id: str
    predicted_next_state: list[float]
    actual_next_state: list[float]
    prediction_error: float
    worker_reported_success: bool
    retester_verdict: str  # "ACCEPTED" | "REJECTED"
    evidence_sha256: str
    assertion_id: str


class CognitiveControlLoop:
    """Enforces ARTEX-inspired Planner -> Worker -> Independent Retester separation with JEPA prediction."""

    def __init__(
        self,
        *,
        store: WorldKnowledgeStore,
        dual_graph: DualGraphMemory,
        scorer: DJEPACandidateScorer,
        predictor: ActionConsequencePredictor,
        planner_id: str = "COGNITIVE-PLANNER-1",
        worker_id: str = "COGNITIVE-WORKER-1",
        retester_id: str = "INDEPENDENT-RETESTER-1",
    ) -> None:
        roles = (planner_id.strip(), worker_id.strip(), retester_id.strip())
        if any(not r for r in roles) or len(set(roles)) != 3:
            raise ValueError("planner_id, worker_id, and retester_id must be non-empty and pairwise distinct")
        self.store = store
        self.dual_graph = dual_graph
        self.scorer = scorer
        self.predictor = predictor
        self.planner_id = roles[0]
        self.worker_id = roles[1]
        self.retester_id = roles[2]

    def plan(
        self,
        *,
        task_id: str,
        current_state: list[float],
        goal_state: list[float],
        candidates: list[tuple[CandidateAction, list[float]]],
    ) -> list[PlannedAction]:
        """Planner scores each candidate by D-JEPA outcome probability minus JEPA goal distance."""
        if not candidates:
            raise ValueError("candidates must be non-empty")
        failed_hashes = self.dual_graph.failed_action_hashes(task_id)
        plans: list[tuple[float, PlannedAction]] = []

        for cand, act_vec in candidates:
            pred_next = self.predictor.predict_next_state(current_state, act_vec)
            goal_dist = self.predictor.l2_distance(pred_next, goal_state)
            _, prob = self.scorer.score(cand, failed_hashes=failed_hashes)
            # Composite utility: maximize success prob, minimize predicted distance to goal
            utility = prob - 0.35 * goal_dist
            plans.append(
                (
                    utility,
                    PlannedAction(
                        candidate=cand,
                        action_vector=list(act_vec),
                        predicted_next_state=pred_next,
                        predicted_success_prob=prob,
                        predicted_goal_distance=goal_dist,
                    ),
                )
            )
        plans.sort(key=lambda item: (item[0], item[1].candidate.action_id), reverse=True)
        return [p for _, p in plans]

    def run_step(
        self,
        *,
        task_id: str,
        layer: str,
        current_state: list[float],
        goal_state: list[float],
        candidates: list[tuple[CandidateAction, list[float]]],
        worker_executor: Callable[[PlannedAction], ExecutionOutcome],
        independent_retester: Callable[[PlannedAction, ExecutionOutcome], bool],
        learn_online: bool = True,
    ) -> CognitiveStepResult:
        """Execute one full Planner -> Worker -> Independent Retester cycle with evidence binding."""
        ranked_plans = self.plan(
            task_id=task_id,
            current_state=current_state,
            goal_state=goal_state,
            candidates=candidates,
        )
        chosen = ranked_plans[0]

        # Worker executes isolated action
        outcome = worker_executor(chosen)
        pred_err = self.predictor.l2_distance(chosen.predicted_next_state, outcome.actual_next_state)

        # Independent Retester verifies independently (can reject even if Worker claims success!)
        retest_passed = bool(independent_retester(chosen, outcome))
        verdict = "ACCEPTED" if retest_passed else "REJECTED"

        # Record in Dual-Graph Exploration Memory (bound to raw evidence SHA-256)
        exp_rec = self.dual_graph.record_exploration(
            task_id=task_id,
            action_repr=chosen.candidate.action_repr,
            predicted_success=chosen.predicted_success_prob,
            actual_success=retest_passed,
            raw_evidence=outcome.raw_evidence,
        )

        # Record versioned assertion in WorldKnowledgeStore
        assertion = self.store.record(
            subject=task_id,
            predicate="last_verified_action",
            object_value=f"{chosen.candidate.action_id}:{verdict}",
            layer=layer,
            status="observed" if retest_passed else "disputed",
            confidence=0.95 if retest_passed else 0.20,
            uncertainty=0.05 if retest_passed else 0.80,
            source=f"{self.worker_id}->{self.retester_id}",
            method="planner_worker_retester_v1",
            supersede_active=retest_passed,
            evidence_sha256=exp_rec.evidence_sha256,
            actor_id=self.retester_id,
        )

        # Online learning: update JEPA dynamics predictor from true transition & D-JEPA from Retester verdict
        if learn_online:
            self.predictor.update(
                state=current_state,
                action=chosen.action_vector,
                actual_next_state=outcome.actual_next_state,
            )
            loser = ranked_plans[1].candidate if (retest_passed and len(ranked_plans) > 1) else None
            self.scorer.update_from_outcome(
                winner=chosen.candidate,
                loser=loser,
                winner_passed=retest_passed,
                failed_hashes=self.dual_graph.failed_action_hashes(task_id),
            )

        return CognitiveStepResult(
            task_id=task_id,
            planner_id=self.planner_id,
            worker_id=self.worker_id,
            retester_id=self.retester_id,
            chosen_action_id=chosen.candidate.action_id,
            predicted_next_state=chosen.predicted_next_state,
            actual_next_state=list(outcome.actual_next_state),
            prediction_error=pred_err,
            worker_reported_success=outcome.worker_reported_success,
            retester_verdict=verdict,
            evidence_sha256=exp_rec.evidence_sha256,
            assertion_id=assertion.assertion_id,
        )


# =============================================================================
# 4. CONTROLLED SELF-IMPROVEMENT GATE (PER-DOMAIN ANTI-FORGETTING + ROLLBACK)
# =============================================================================
@dataclass(frozen=True)
class PromotionDecision:
    decision: str  # "PROMOTED" | "ROLLBACK"
    reason: str
    domain_regressions: tuple[dict[str, Any], ...]
    candidate_brier: float
    champion_brier: float
    ledger_event_id: str


class ControlledSelfImprovementGate:
    """Evaluates candidate cognitive updates across separate domains and logs PROMOTED / ROLLBACK."""

    def __init__(
        self,
        store: WorldKnowledgeStore,
        *,
        gate_actor_id: str = "INDEPENDENT-EVOLUTION-GATE",
        max_domain_drop: float = 0.05,
        max_brier: float = 0.25,
    ) -> None:
        self.store = store
        self.gate_actor_id = gate_actor_id
        self.max_domain_drop = float(max_domain_drop)
        self.max_brier = float(max_brier)

    def evaluate_and_decide(
        self,
        *,
        candidate_id: str,
        champion_domains: dict[str, float],
        candidate_domains: dict[str, float],
        champion_brier: float,
        candidate_brier: float,
        retester_approved: bool,
        weights_sha256: str,
    ) -> PromotionDecision:
        regressions: list[dict[str, Any]] = []
        for dom, old_score in sorted(champion_domains.items()):
            new_score = float(candidate_domains.get(dom, 0.0))
            drop = float(old_score) - new_score
            if drop > self.max_domain_drop + 1e-9:
                regressions.append(
                    {
                        "domain": dom,
                        "champion": round(float(old_score), 4),
                        "candidate": round(new_score, 4),
                        "drop": round(drop, 4),
                    }
                )

        if not retester_approved:
            decision, reason = "ROLLBACK", "independent_retester_rejected"
        elif regressions:
            decision, reason = "ROLLBACK", "per_domain_forgetting_detected"
        elif candidate_brier > self.max_brier or candidate_brier > champion_brier + 0.02:
            decision, reason = "ROLLBACK", "brier_calibration_regression"
        elif sum(candidate_domains.values()) + 1e-9 < sum(champion_domains.values()):
            decision, reason = "ROLLBACK", "aggregate_domain_regression"
        else:
            decision, reason = "PROMOTED", "all_domains_and_calibration_passed"

        ev = self.store.append_event(
            event_type=f"self_improvement_{decision.lower()}",
            actor_id=self.gate_actor_id,
            payload={
                "candidate_id": candidate_id,
                "decision": decision,
                "reason": reason,
                "champion_domains": champion_domains,
                "candidate_domains": candidate_domains,
                "champion_brier": champion_brier,
                "candidate_brier": candidate_brier,
                "domain_regressions": regressions,
                "weights_sha256": weights_sha256,
            },
        )
        return PromotionDecision(
            decision=decision,
            reason=reason,
            domain_regressions=tuple(regressions),
            candidate_brier=round(float(candidate_brier), 4),
            champion_brier=round(float(champion_brier), 4),
            ledger_event_id=ev.event_id,
        )
