"""World Intelligence W4: Cognitive System (JEPA-style Transition Baseline, Planner->Worker->Retester, Causal Prototype, Promotion Manager).

Implements W4 on top of W0-W3 without heavy ML dependencies:
1. ActionConsequencePredictor (P1-D: explicitly a `jepa_style_transition_baseline` — compact linear-residual
   transition model without visual encoder/target-encoder or learned perceptual latent space).
2. CausalVerifier (P1-E: causal verification prototype with explicit positivity checks and unverified-assumption
   notices; separates observational correlation from backdoor-adjusted / interventional estimates).
3. CognitiveControlLoop (P0-A: Planner -> Worker -> Independent Retester with strict separation of
   `transition_verified` vs `goal_succeeded`; NEITHER the transition baseline NOR the outcome ranker updates
   unless the observed transition is independently verified by Retester).
4. ControlledSelfImprovementGate + ModelPromotionManager (P0-C: real champion snapshot -> candidate validation ->
   independent approval -> atomic `os.replace` switch -> post-switch verification -> automatic champion restore
   on failure, with every step logged to the append-only hash-chained event ledger).
"""
from __future__ import annotations

import contextlib
import ctypes
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import tempfile
import time
from typing import Any, Callable
import uuid

from .world_intelligence import (
    CandidateAction,
    DJEPACandidateScorer,
    DualGraphMemory,
    WorldKnowledgeStore,
    _canonical_json,
    _sha256_text,
    validate_sha256_hex,
)


# =============================================================================
# 1. JEPA-STYLE TRANSITION BASELINE (LINEAR-RESIDUAL PROTOTYPE)
# =============================================================================
class ActionConsequencePredictor:
    """JEPA-style transition baseline: compact linear-residual model s_next_hat = s + W @ [s; a] + b.

    Explicit boundary (P1-D): this is a lightweight linear-residual transition baseline for structured
    state vectors, NOT a full neural JEPA architecture (no encoder/target-encoder or learned visual latents).
    """

    MODEL_KIND = "jepa_style_transition_baseline"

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
            "schema_version": "jepa-style-transition-baseline@v1",
            "model_kind": self.MODEL_KIND,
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
        saved_sha = validate_sha256_hex(str(payload.get("weights_sha256", "")), label="weights_sha256")
        core = {k: v for k, v in payload.items() if k != "weights_sha256"}
        if saved_sha != _sha256_text(_canonical_json(core)):
            raise ValueError("corrupted JEPA transition baseline weights: SHA-256 mismatch")
        model = cls(int(payload["state_dim"]), int(payload["action_dim"]))
        model.weights = [[float(v) for v in row] for row in payload["weights"]]
        model.bias = [float(v) for v in payload["bias"]]
        model.updates = int(payload.get("updates", 0))
        return model


# =============================================================================
# 2. CAUSAL VERIFICATION PROTOTYPE (CORRELATION VS INTERVENTION + POSITIVITY)
# =============================================================================
@dataclass(frozen=True)
class CausalSample:
    x: int  # treatment/cause indicator (0 or 1)
    y: int  # outcome indicator (0 or 1)
    z: int = 0  # observed confounder stratum
    is_intervention: bool = False  # Caller-supplied flag; randomization must still be verified externally


@dataclass(frozen=True)
class CausalAssessment:
    cause: str
    effect: str
    observational_diff: float | None
    adjusted_backdoor_ate: float | None
    interventional_ate: float | None
    confounding_detected: bool
    positivity_satisfied: bool
    causal_claim_supported: bool
    recommended_status: str
    reason: str
    evidence_scope: str = "causal_verification_prototype"
    unverified_assumptions: tuple[str, ...] = (
        "randomization_and_protocol_adherence_not_proven_by_boolean_flag_alone",
        "unmeasured_confounders_outside_observed_strata_Z_cannot_be_ruled_out",
    )


class CausalVerifier:
    """Causal verification prototype: checks positivity, backdoor adjustment, and interventional ATE."""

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
        min_stratum_count: int = 1,
        require_intervention: bool = True,
    ) -> CausalAssessment:
        obs = [s for s in samples if not s.is_intervention]
        inter = [s for s in samples if s.is_intervention]

        obs_diff: float | None = None
        if obs:
            m1, m0 = self._mean_y(obs, 1), self._mean_y(obs, 0)
            if m1 is not None and m0 is not None:
                obs_diff = round(m1 - m0, 4)

        # Positivity & backdoor adjustment over observed confounder strata Z
        adj_ate: float | None = None
        obs_positivity = False
        if obs:
            strata = sorted({s.z for s in obs})
            weighted_sum = 0.0
            total_w = 0
            obs_positivity = True
            for z_val in strata:
                sub = [s for s in obs if s.z == z_val]
                c1 = sum(1 for s in sub if s.x == 1)
                c0 = sum(1 for s in sub if s.x == 0)
                if c1 < min_stratum_count or c0 < min_stratum_count:
                    obs_positivity = False
                    break
                m1 = sum(s.y for s in sub if s.x == 1) / c1
                m0 = sum(s.y for s in sub if s.x == 0) / c0
                weighted_sum += len(sub) * (m1 - m0)
                total_w += len(sub)
            if obs_positivity and total_w > 0:
                adj_ate = round(weighted_sum / total_w, 4)

        # Direct interventional ATE + intervention positivity check
        inter_ate: float | None = None
        inter_positivity = False
        if inter:
            ic1 = sum(1 for s in inter if s.x == 1)
            ic0 = sum(1 for s in inter if s.x == 0)
            if ic1 >= min_stratum_count and ic0 >= min_stratum_count:
                inter_positivity = True
                m1 = sum(s.y for s in inter if s.x == 1) / ic1
                m0 = sum(s.y for s in inter if s.x == 0) / ic0
                inter_ate = round(m1 - m0, 4)

        positivity_satisfied = inter_positivity if inter else obs_positivity

        confounding = False
        if obs_diff is not None and adj_ate is not None and abs(obs_diff - adj_ate) >= 0.15:
            confounding = True
        if obs_diff is not None and inter_ate is not None and abs(obs_diff - inter_ate) >= 0.15:
            confounding = True

        if inter_ate is not None and inter_positivity:
            if inter_ate >= min_effect:
                return CausalAssessment(
                    cause=cause,
                    effect=effect,
                    observational_diff=obs_diff,
                    adjusted_backdoor_ate=adj_ate,
                    interventional_ate=inter_ate,
                    confounding_detected=confounding,
                    positivity_satisfied=True,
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
                positivity_satisfied=True,
                causal_claim_supported=False,
                recommended_status="retracted" if (obs_diff and obs_diff >= min_effect) else "inferred",
                reason="spurious_correlation_refuted_by_intervention",
            )

        if not positivity_satisfied:
            return CausalAssessment(
                cause=cause,
                effect=effect,
                observational_diff=obs_diff,
                adjusted_backdoor_ate=None,
                interventional_ate=None,
                confounding_detected=confounding,
                positivity_satisfied=False,
                causal_claim_supported=False,
                recommended_status="inferred",
                reason="positivity_violated_insufficient_treatment_control_overlap",
            )

        if require_intervention:
            return CausalAssessment(
                cause=cause,
                effect=effect,
                observational_diff=obs_diff,
                adjusted_backdoor_ate=adj_ate,
                interventional_ate=None,
                confounding_detected=confounding,
                positivity_satisfied=obs_positivity,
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
            positivity_satisfied=obs_positivity,
            causal_claim_supported=supported,
            recommended_status="derived" if supported else "inferred",
            reason="backdoor_adjusted_effect" if supported else "insufficient_adjusted_effect",
        )


# =============================================================================
# 3. PLANNER -> WORKER -> INDEPENDENT RETESTER COGNITIVE LOOP (P0-A FIXED)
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
class RetesterAssessment:
    """Explicit separation (P0-A) between transition truthfulness and task goal success."""

    transition_verified: bool
    goal_succeeded: bool
    reason: str = ""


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
    transition_verified: bool
    goal_succeeded: bool
    predictor_updated: bool
    scorer_updated: bool
    retester_verdict: str  # "ACCEPTED" | "REJECTED"
    evidence_sha256: str
    assertion_id: str


class CognitiveControlLoop:
    """Enforces Planner -> Worker -> Independent Retester separation.

    P0-A guarantee: NEITHER `ActionConsequencePredictor` NOR `DJEPACandidateScorer` updates
    unless `RetesterAssessment.transition_verified` is True. Failed actions CAN train the
    transition model ONLY when the observed transition itself is independently verified
    (`transition_verified=True, goal_succeeded=False`).
    """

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
        if not candidates:
            raise ValueError("candidates must be non-empty")
        failed_hashes = self.dual_graph.failed_action_hashes(task_id)
        plans: list[tuple[float, PlannedAction]] = []

        for cand, act_vec in candidates:
            pred_next = self.predictor.predict_next_state(current_state, act_vec)
            goal_dist = self.predictor.l2_distance(pred_next, goal_state)
            _, prob = self.scorer.score(cand, failed_hashes=failed_hashes)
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
        independent_retester: Callable[[PlannedAction, ExecutionOutcome], bool | RetesterAssessment],
        learn_online: bool = True,
    ) -> CognitiveStepResult:
        ranked_plans = self.plan(
            task_id=task_id,
            current_state=current_state,
            goal_state=goal_state,
            candidates=candidates,
        )
        chosen = ranked_plans[0]

        outcome = worker_executor(chosen)
        pred_err = self.predictor.l2_distance(chosen.predicted_next_state, outcome.actual_next_state)

        raw_retest = independent_retester(chosen, outcome)
        if isinstance(raw_retest, RetesterAssessment):
            assessment = raw_retest
        else:
            ok_bool = bool(raw_retest)
            # Fail-closed default for legacy bool callbacks: False rejects both goal AND transition trust
            assessment = RetesterAssessment(
                transition_verified=ok_bool,
                goal_succeeded=ok_bool,
                reason="bool_retester_callback",
            )

        verdict = "ACCEPTED" if (assessment.transition_verified and assessment.goal_succeeded) else "REJECTED"

        exp_rec = self.dual_graph.record_exploration(
            task_id=task_id,
            action_repr=chosen.candidate.action_repr,
            predicted_success=chosen.predicted_success_prob,
            actual_success=bool(assessment.transition_verified and assessment.goal_succeeded),
            raw_evidence=outcome.raw_evidence,
        )

        assertion = self.store.record(
            subject=task_id,
            predicate="last_verified_action",
            object_value=f"{chosen.candidate.action_id}:{verdict}",
            layer=layer,
            status="observed" if assessment.transition_verified else "disputed",
            confidence=0.95 if (assessment.transition_verified and assessment.goal_succeeded) else 0.20,
            uncertainty=0.05 if assessment.transition_verified else 0.80,
            source=f"{self.worker_id}->{self.retester_id}",
            method="planner_worker_retester_v2",
            supersede_active=assessment.transition_verified,
            evidence_sha256=exp_rec.evidence_sha256,
            actor_id=self.retester_id,
        )

        # P0-A: strictly gate ALL online learning on `assessment.transition_verified`
        predictor_updated = False
        scorer_updated = False
        if learn_online and assessment.transition_verified:
            self.predictor.update(
                state=current_state,
                action=chosen.action_vector,
                actual_next_state=outcome.actual_next_state,
            )
            predictor_updated = True
            loser = ranked_plans[1].candidate if (assessment.goal_succeeded and len(ranked_plans) > 1) else None
            self.scorer.update_from_outcome(
                winner=chosen.candidate,
                loser=loser,
                winner_passed=assessment.goal_succeeded,
                failed_hashes=self.dual_graph.failed_action_hashes(task_id),
            )
            scorer_updated = True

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
            transition_verified=assessment.transition_verified,
            goal_succeeded=assessment.goal_succeeded,
            predictor_updated=predictor_updated,
            scorer_updated=scorer_updated,
            retester_verdict=verdict,
            evidence_sha256=exp_rec.evidence_sha256,
            assertion_id=assertion.assertion_id,
        )


# =============================================================================
# 4. CONTROLLED SELF-IMPROVEMENT GATE & ATOMIC MODEL PROMOTION MANAGER (P0-C)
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
        valid_sha = validate_sha256_hex(weights_sha256, label="weights_sha256")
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
                "weights_sha256": valid_sha,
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


@dataclass(frozen=True)
class PromotionExecutionResult:
    final_status: str  # "PROMOTED" | "ROLLED_BACK"
    reason: str
    active_weights_sha256: str
    champion_backup_path: Path | None
    post_switch_verified: bool
    ledger_event_id: str


class ModelPromotionManager:
    """Executive promotion layer (P0-C): champion backup -> gate -> atomic switch -> post-switch check -> rollback."""

    def __init__(
        self,
        *,
        registry_dir: Path | str,
        store: WorldKnowledgeStore,
        gate: ControlledSelfImprovementGate,
        actor_id: str = "MODEL-PROMOTION-MANAGER",
    ) -> None:
        self.registry_dir = Path(registry_dir)
        self.active_dir = self.registry_dir / "active"
        self.champions_dir = self.registry_dir / "champions"
        self.active_dir.mkdir(parents=True, exist_ok=True)
        self.champions_dir.mkdir(parents=True, exist_ok=True)
        self.active_weights_path = self.active_dir / "active_weights.json"
        self.lock_path = self.registry_dir / ".promotion.lock"
        self.intent_path = self.registry_dir / ".promotion_intent.json"
        self.store = store
        self.gate = gate
        self.actor_id = actor_id

    @staticmethod
    def _posix_kill_zero_failure_means_alive(error_number: int) -> bool:
        """Only ESRCH proves absence; EPERM and all inconclusive errors fail closed."""
        import errno

        return int(error_number) != errno.ESRCH

    @staticmethod
    def _windows_open_process_failure_means_alive(error_code: int) -> bool:
        """Treat only ERROR_INVALID_PARAMETER as proof that a Windows PID is absent."""
        return int(error_code) != 87

    @staticmethod
    def _windows_exit_query_means_alive(query_succeeded: bool, exit_code: int) -> bool:
        """An unreadable exit code is inconclusive; only a successful non-active code is dead."""
        return not query_succeeded or int(exit_code) == 259

    @classmethod
    def _is_pid_alive(cls, pid: int) -> bool:
        if pid <= 0:
            return False
        if os.name == "nt":
            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            ERROR_INVALID_PARAMETER = 87
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
            kernel32.GetExitCodeProcess.restype = ctypes.c_int
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                # Only ERROR_INVALID_PARAMETER proves that the PID does not identify a process.
                # ACCESS_DENIED and every unknown OS failure remain conservatively "alive".
                return cls._windows_open_process_failure_means_alive(ctypes.get_last_error())
            try:
                code = ctypes.c_ulong()
                ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
                # A failed query is inconclusive, never proof that the owner has exited.
                return cls._windows_exit_query_means_alive(bool(ok), code.value)
            finally:
                kernel32.CloseHandle(handle)
        try:
            os.kill(int(pid), 0)
            return True
        except OSError as exc:
            # ESRCH alone proves the PID is absent. Permission and unknown OS errors
            # are inconclusive and must never authorize stale-lock eviction.
            return cls._posix_kill_zero_failure_means_alive(exc.errno or 0)

    @staticmethod
    def _process_start_token(pid: int) -> str | None:
        """Return an OS process-creation identity token, or None when unavailable."""
        if pid <= 0:
            return None
        if os.name == "nt":
            class _FILETIME(ctypes.Structure):
                _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

            PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, int(pid))
            if not handle:
                return None
            try:
                creation, exit_time, kernel_time, user_time = _FILETIME(), _FILETIME(), _FILETIME(), _FILETIME()
                kernel32.GetProcessTimes.argtypes = [
                    ctypes.c_void_p,
                    ctypes.POINTER(_FILETIME),
                    ctypes.POINTER(_FILETIME),
                    ctypes.POINTER(_FILETIME),
                    ctypes.POINTER(_FILETIME),
                ]
                kernel32.GetProcessTimes.restype = ctypes.c_int
                ok = kernel32.GetProcessTimes(
                    handle,
                    ctypes.byref(creation),
                    ctypes.byref(exit_time),
                    ctypes.byref(kernel_time),
                    ctypes.byref(user_time),
                )
                if not ok:
                    return None
                ticks = (int(creation.dwHighDateTime) << 32) | int(creation.dwLowDateTime)
                return f"win-filetime:{ticks}"
            finally:
                kernel32.CloseHandle(handle)

        if os.path.exists(f"/proc/{pid}/stat"):
            try:
                stat_text = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                # comm is parenthesized and may contain spaces or ')'; fields after its
                # final ')' begin with field 3 (state), so starttime (field 22) is index 19.
                tail = stat_text[stat_text.rfind(")") + 2 :].split()
                return f"proc-starttime:{tail[19]}"
            except (OSError, IndexError, ValueError):
                return None
        return None

    @classmethod
    def _is_process_owner_alive(cls, pid: int, expected_start_token: str | None) -> bool:
        """Distinguish a live original owner from a reused PID when the OS exposes identity."""
        if not cls._is_pid_alive(pid):
            return False
        if not expected_start_token:
            # Backward compatibility for pre-identity locks; fail closed.
            return True
        expected_prefix = "win-filetime:" if os.name == "nt" else "proc-starttime:"
        token_value = expected_start_token.removeprefix(expected_prefix)
        if not expected_start_token.startswith(expected_prefix) or not token_value.isdecimal():
            # Corrupt or foreign identity metadata is not evidence of PID reuse.
            return True
        actual = cls._process_start_token(pid)
        if actual is None:
            # Cannot prove PID reuse on this platform / under current permissions.
            return True
        return actual == expected_start_token

    def _acquire_recovery_guard(self) -> int | None:
        """Acquire a crash-released OS advisory lock for stale-lock recovery.

        The guard file is intentionally persistent: unlinking a lock file while another
        process may have it open can split waiters across different inodes. The OS lock
        itself is released automatically if its owning process exits or is hard-killed.
        """
        rec_lock = self.registry_dir / ".promotion.recovery.lock"
        try:
            fd = os.open(str(rec_lock), os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            return None

        try:
            if os.name == "nt":
                import msvcrt

                # msvcrt.locking locks a byte range; ensure byte zero exists.
                if os.fstat(fd).st_size == 0:
                    os.write(fd, b"\0")
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

            # Keep diagnostic ownership metadata, but never use it as the lock primitive.
            os.ftruncate(fd, 0)
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, json.dumps({"pid": os.getpid(), "owner_token": uuid.uuid4().hex}).encode("utf-8"))
            return fd
        except (BlockingIOError, OSError):
            os.close(fd)
            return None
        except Exception:
            os.close(fd)
            return None

    @staticmethod
    def _release_recovery_guard(fd: int) -> None:
        try:
            if os.name == "nt":
                import msvcrt

                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def _publish_promotion_lock_atomically(self, payload: bytes) -> None:
        """Publish a complete lock record atomically; never expose an empty/partial lock."""
        fd, temp_name = tempfile.mkstemp(
            prefix=".promotion.lock.",
            suffix=".tmp",
            dir=str(self.registry_dir),
        )
        temp_path = Path(temp_name)
        try:
            with os.fdopen(fd, "wb") as stream:
                stream.write(payload)
                stream.flush()
                os.fsync(stream.fileno())
            # Hard-link creation is atomic and fails if the destination already exists.
            # The temp file lives in the same directory/filesystem as the final lock.
            os.link(str(temp_path), str(self.lock_path))
        finally:
            try:
                temp_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _try_recover_stale_lock(self, stale_lock_ttl_s: float) -> bool:
        """Recover only a confirmed-dead promotion owner under an OS crash-safe guard.

        The advisory guard serializes concurrent recoverers and is released by the OS
        even after SIGKILL/TerminateProcess. A persistent guard file avoids inode races.
        Never evicts a live PID by age/TTL.
        """
        guard_fd = self._acquire_recovery_guard()
        if guard_fd is None:
            return False

        try:
            if not self.lock_path.exists():
                return False
            try:
                info = json.loads(self.lock_path.read_text(encoding="utf-8"))
                raw_pid = info.get("pid")
                raw_owner_token = info.get("owner_token")
                process_start_token = info.get("process_start_token")
                # JSON booleans, floats, numeric strings, missing fields, and empty
                # owner tokens are malformed metadata, not proof of a dead owner.
                if type(raw_pid) is not int or raw_pid <= 0:
                    return False
                if not isinstance(raw_owner_token, str) or not raw_owner_token:
                    return False
                if process_start_token is not None and not isinstance(process_start_token, str):
                    return False
                owner_pid = raw_pid
                owner_token = raw_owner_token
            except Exception:
                # A malformed owner record cannot prove that its writer is dead.
                # Age/TTL is not a liveness signal: a legacy writer may still be
                # active after an arbitrarily long promotion. Fail closed and require
                # explicit operator inspection rather than risk evicting a live owner.
                return False

            # Invalid/missing PID metadata cannot prove that the owner is dead.
            # Only a positive PID with a confirmed-dead process may be recovered.
            if owner_pid <= 0:
                return False
            if self._is_process_owner_alive(owner_pid, process_start_token):
                return False

            # Revalidate the exact directory entry while holding the same OS guard
            # used by lock publishers. This serializes cooperating writers/recoverers
            # and rejects replacement or mutation observed between the two reads.
            try:
                first_stat = self.lock_path.stat()
                info2 = json.loads(self.lock_path.read_text(encoding="utf-8"))
                second_stat = self.lock_path.stat()
                identity1 = (first_stat.st_dev, first_stat.st_ino, first_stat.st_mtime_ns, first_stat.st_size)
                identity2 = (second_stat.st_dev, second_stat.st_ino, second_stat.st_mtime_ns, second_stat.st_size)
                if identity1 != identity2:
                    return False
                if int(info2.get("pid", -1)) != owner_pid or str(info2.get("owner_token", "")) != owner_token:
                    return False
            except Exception:
                return False

            try:
                self.lock_path.unlink(missing_ok=True)
            except OSError:
                return False
            self.store.append_event(
                event_type="stale_promotion_lock_recovered",
                actor_id=self.actor_id,
                payload={"stale_pid": owner_pid, "stale_owner_token": owner_token, "dead_pid": True},
            )
            return True
        finally:
            self._release_recovery_guard(guard_fd)

    def _write_intent_atomic(self, payload: dict[str, Any]) -> None:
        tmp = self.intent_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        os.replace(tmp, self.intent_path)

    def _clear_intent(self) -> None:
        try:
            self.intent_path.unlink(missing_ok=True)
        except OSError:
            pass

    def _recover_incomplete_intent_locked(self) -> dict[str, Any] | None:
        """If a previous process was hard-killed mid-switch, roll back active_weights to champion."""
        if not self.intent_path.exists():
            return None
        intent = json.loads(self.intent_path.read_text(encoding="utf-8"))
        backup_str = intent.get("champion_backup")
        champ_sha = intent.get("champion_sha256")
        cand_id = str(intent.get("candidate_id", "unknown"))

        if backup_str and Path(backup_str).exists():
            backup_path = Path(backup_str)
            self._atomic_copy(backup_path, self.active_weights_path)
            restored_sha = self._file_sha256(self.active_weights_path)
            if champ_sha and restored_sha != champ_sha:
                raise RuntimeError("crash-recovery champion checksum mismatch")
        else:
            if self.active_weights_path.exists():
                self.active_weights_path.unlink()
            restored_sha = "0" * 64

        self._clear_intent()
        ev = self.store.append_event(
            event_type="crashed_promotion_auto_rolled_back",
            actor_id=self.actor_id,
            payload={
                "crashed_pid": intent.get("pid"),
                "crashed_owner_token": intent.get("owner_token"),
                "candidate_id": cand_id,
                "restored_champion_sha256": restored_sha,
            },
        )
        return {
            "recovered": True,
            "candidate_id": cand_id,
            "restored_champion_sha256": restored_sha,
            "ledger_event_id": ev.event_id,
        }

    def recover_if_needed(self, *, lock_timeout_s: float = 10.0) -> dict[str, Any] | None:
        """Explicit crash-recovery entry point: clears dead lock and rolls back any interrupted switch."""
        with self._promotion_lock(timeout_s=lock_timeout_s, auto_recover_intent=False):
            return self._recover_incomplete_intent_locked()

    @contextlib.contextmanager
    def _promotion_lock(
        self,
        timeout_s: float = 10.0,
        stale_lock_ttl_s: float = 300.0,
        auto_recover_intent: bool = True,
    ):
        """Cross-platform exclusive lock file with dead-PID stale-lock & WAL intent recovery."""
        deadline = time.monotonic() + max(0.05, float(timeout_s))
        fd: int | None = None
        owner_token = uuid.uuid4().hex
        lock_payload = json.dumps(
            {
                "pid": os.getpid(),
                "process_start_token": self._process_start_token(os.getpid()),
                "owner_token": owner_token,
                "created_at_epoch": round(time.time(), 4),
                "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        ).encode("utf-8")
        while True:
            # Serialize publication with stale-lock recovery. Without this shared
            # critical section, a writer could publish a new lock between a recoverer's
            # owner recheck and unlink of the old directory entry.
            guard_fd = self._acquire_recovery_guard()
            published = False
            already_exists = False
            if guard_fd is not None:
                try:
                    self._publish_promotion_lock_atomically(lock_payload)
                    published = True
                except FileExistsError:
                    already_exists = True
                finally:
                    self._release_recovery_guard(guard_fd)

            if published:
                break
            if already_exists and self._try_recover_stale_lock(stale_lock_ttl_s):
                continue
            if time.monotonic() >= deadline:
                raise TimeoutError(f"promotion lock busy: {self.lock_path}")
            time.sleep(0.01)
        try:
            if auto_recover_intent:
                self._recover_incomplete_intent_locked()
            yield owner_token
        finally:
            try:
                # Only remove lock if we still own it
                cur_owner = ""
                if self.lock_path.exists():
                    cur_owner = str(json.loads(self.lock_path.read_text(encoding="utf-8")).get("owner_token", ""))
                if cur_owner == owner_token:
                    self.lock_path.unlink(missing_ok=True)
            except (OSError, ValueError, TypeError, AttributeError):
                # If the record is malformed or unreadable, do not assume ownership
                # and do not mask the caller's result with a cleanup parse failure.
                pass

    @staticmethod
    def _file_sha256(path: Path) -> str:
        return _sha256_text(path.read_text(encoding="utf-8"))

    @staticmethod
    def _atomic_copy(src: Path, dst: Path) -> None:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp = dst.with_suffix(dst.suffix + ".tmp")
        shutil.copyfile(src, tmp)
        os.replace(tmp, dst)

    def install_initial_champion(self, weights_path: Path | str, *, lock_timeout_s: float = 10.0) -> str:
        src = Path(weights_path)
        DJEPACandidateScorer.load_weights(src)
        with self._promotion_lock(timeout_s=lock_timeout_s):
            self._atomic_copy(src, self.active_weights_path)
            return self._file_sha256(self.active_weights_path)

    def _backup_current_champion(self) -> tuple[Path | None, str | None]:
        if not self.active_weights_path.exists():
            return None, None
        champ_sha = self._file_sha256(self.active_weights_path)
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        backup_path = self.champions_dir / f"champion_{ts}_{champ_sha[:12]}.json"
        self._atomic_copy(self.active_weights_path, backup_path)
        return backup_path, champ_sha

    def rollback_to_backup(
        self,
        backup_path: Path | str,
        *,
        reason: str = "explicit_champion_rollback",
        lock_timeout_s: float = 10.0,
        stale_lock_ttl_s: float = 300.0,
    ) -> PromotionExecutionResult:
        """Locked explicit rollback to a verified champion backup checkpoint."""
        src = Path(backup_path)
        if not src.exists():
            raise FileNotFoundError(f"champion backup not found: {src}")
        with self._promotion_lock(timeout_s=lock_timeout_s, stale_lock_ttl_s=stale_lock_ttl_s):
            DJEPACandidateScorer.load_weights(src)
            expected_sha = self._file_sha256(src)
            self._atomic_copy(src, self.active_weights_path)
            restored_sha = self._file_sha256(self.active_weights_path)
            if restored_sha != expected_sha:
                raise RuntimeError("explicit rollback checksum mismatch")
            ev = self.store.append_event(
                event_type="manual_champion_rollback",
                actor_id=self.actor_id,
                payload={
                    "reason": reason,
                    "backup_file": src.name,
                    "restored_champion_sha256": restored_sha,
                },
            )
            return PromotionExecutionResult(
                final_status="ROLLED_BACK",
                reason=reason,
                active_weights_sha256=restored_sha,
                champion_backup_path=src,
                post_switch_verified=True,
                ledger_event_id=ev.event_id,
            )

    def execute_promotion(
        self,
        *,
        candidate_id: str,
        candidate_weights_path: Path | str,
        champion_domains: dict[str, float],
        candidate_domains: dict[str, float],
        champion_brier: float,
        candidate_brier: float,
        retester_approved: bool,
        post_switch_verifier: Callable[[Path], bool],
        lock_timeout_s: float = 10.0,
        stale_lock_ttl_s: float = 300.0,
    ) -> PromotionExecutionResult:
        with self._promotion_lock(timeout_s=lock_timeout_s, stale_lock_ttl_s=stale_lock_ttl_s) as owner_token:
            return self._execute_promotion_locked(
                candidate_id=candidate_id,
                candidate_weights_path=candidate_weights_path,
                champion_domains=champion_domains,
                candidate_domains=candidate_domains,
                champion_brier=champion_brier,
                candidate_brier=candidate_brier,
                retester_approved=retester_approved,
                post_switch_verifier=post_switch_verifier,
                owner_token=owner_token,
            )

    def _execute_promotion_locked(
        self,
        *,
        candidate_id: str,
        candidate_weights_path: Path | str,
        champion_domains: dict[str, float],
        candidate_domains: dict[str, float],
        champion_brier: float,
        candidate_brier: float,
        retester_approved: bool,
        post_switch_verifier: Callable[[Path], bool],
        owner_token: str = "",
    ) -> PromotionExecutionResult:
        cand_path = Path(candidate_weights_path)
        # 1. Verify candidate weights integrity fail-closed before touching active champion
        DJEPACandidateScorer.load_weights(cand_path)
        cand_file_sha = self._file_sha256(cand_path)

        # 2. Save immutable backup of current champion
        backup_path, champ_sha = self._backup_current_champion()

        # 3. Evaluate through ControlledSelfImprovementGate
        decision = self.gate.evaluate_and_decide(
            candidate_id=candidate_id,
            champion_domains=champion_domains,
            candidate_domains=candidate_domains,
            champion_brier=champion_brier,
            candidate_brier=candidate_brier,
            retester_approved=retester_approved,
            weights_sha256=cand_file_sha,
        )

        if decision.decision != "PROMOTED":
            active_sha = self._file_sha256(self.active_weights_path) if self.active_weights_path.exists() else ("0" * 64)
            return PromotionExecutionResult(
                final_status="ROLLED_BACK",
                reason=decision.reason,
                active_weights_sha256=active_sha,
                champion_backup_path=backup_path,
                post_switch_verified=False,
                ledger_event_id=decision.ledger_event_id,
            )

        # 4. Write-ahead intent record BEFORE atomic switch so a hard kill (SIGKILL) is recoverable
        self._write_intent_atomic(
            {
                "pid": os.getpid(),
                "owner_token": owner_token,
                "candidate_id": candidate_id,
                "candidate_sha256": cand_file_sha,
                "champion_backup": str(backup_path) if backup_path else None,
                "champion_sha256": champ_sha,
                "state": "SWITCHING",
            }
        )
        self._atomic_copy(cand_path, self.active_weights_path)

        # 5. Post-switch independent verification + checksum check
        post_ok = False
        try:
            DJEPACandidateScorer.load_weights(self.active_weights_path)
            post_ok = bool(post_switch_verifier(self.active_weights_path))
        except Exception:
            post_ok = False

        if post_ok:
            self._clear_intent()
            active_sha = self._file_sha256(self.active_weights_path)
            ev = self.store.append_event(
                event_type="model_switch_verified",
                actor_id=self.actor_id,
                payload={
                    "candidate_id": candidate_id,
                    "active_weights_sha256": active_sha,
                    "champion_backup": str(backup_path.name) if backup_path else None,
                },
            )
            return PromotionExecutionResult(
                final_status="PROMOTED",
                reason="promoted_and_post_switch_verified",
                active_weights_sha256=active_sha,
                champion_backup_path=backup_path,
                post_switch_verified=True,
                ledger_event_id=ev.event_id,
            )

        # 6. Post-switch verification failed -> atomically restore champion, clear intent & log rollback
        if backup_path is not None and backup_path.exists():
            self._atomic_copy(backup_path, self.active_weights_path)
            restored_sha = self._file_sha256(self.active_weights_path)
            if champ_sha is not None and restored_sha != champ_sha:
                raise RuntimeError("champion restore checksum mismatch")
        else:
            if self.active_weights_path.exists():
                self.active_weights_path.unlink()
            restored_sha = "0" * 64
        self._clear_intent()

        ev_rb = self.store.append_event(
            event_type="model_switch_rolled_back",
            actor_id=self.actor_id,
            payload={
                "candidate_id": candidate_id,
                "reason": "post_switch_verification_failed",
                "restored_champion_sha256": restored_sha,
                "champion_backup": str(backup_path.name) if backup_path else None,
            },
        )
        return PromotionExecutionResult(
            final_status="ROLLED_BACK",
            reason="post_switch_verification_failed",
            active_weights_sha256=restored_sha,
            champion_backup_path=backup_path,
            post_switch_verified=False,
            ledger_event_id=ev_rb.event_id,
        )
