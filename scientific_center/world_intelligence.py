"""World Intelligence W0/W1 contracts, persistent SQLite store, trainable D-JEPA scorer, and seeded W1 benchmark.

Implements the runnable W0 + W1 slice from:
- PR #44: JEPA / World Intelligence audit & Gemma World Intelligence dossier
- PR #59: World Structure and World Cognition (Gemma + JEPA)
- ARTEX Defensive Architecture Audit: clean-room Dual-Graph (Asset + Exploration) & Retester gate

Key guarantees (addressed from PR #61 review):
1. Trainable D-JEPA scorer: real pairwise Bradley-Terry + logistic outcome learning (`update_from_outcome`,
   `train_on_outcomes`) with measurable held-out improvement.
2. Non-trivial W1 benchmark protocol: evaluates an external `WorldCognitionAgent` (or reference vs
   random negative-control agent) against hidden ground-truth labels across 4 domains.
3. Non-circular Brier Score: computed strictly against independent ground-truth labels keyed by
   `action_id`, never by rank position.
4. Persistent `WorldKnowledgeStore` & `DualGraphMemory`: backed by SQLite (`:memory:` or file path)
   with full restart recovery and append-only revision/retraction trails.
5. Seed-controlled scenario generation: `random.Random(seed)` genuinely varies scenario entities,
   candidate ordering, uncertainty levels, and feature vectors while staying 100% reproducible per seed.
"""
from __future__ import annotations

import contextlib
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import sqlite3
from typing import Any, Protocol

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
    """Persistent SQLite-backed epistemic world store (supports file path or `:memory:`).

    Preserves full revision history across restarts: superseding an assertion marks prior
    active assertions as `retracted` with a `superseded_by` pointer instead of overwriting.
    """

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        self._db_target = ":memory:" if self._is_memory else str(Path(db_path))
        self._mem_conn: sqlite3.Connection | None = None
        if not self._is_memory:
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        else:
            self._mem_conn = sqlite3.connect(":memory:")
            self._mem_conn.row_factory = sqlite3.Row
        self._init_db()

    @contextlib.contextmanager
    def _session(self):
        if self._mem_conn is not None:
            with self._mem_conn:
                yield self._mem_conn
            return
        conn = sqlite3.connect(self._db_target, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    def _init_db(self) -> None:
        with self._session() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS world_assertions (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    assertion_id TEXT NOT NULL UNIQUE,
                    subject TEXT NOT NULL,
                    predicate TEXT NOT NULL,
                    object_value TEXT NOT NULL,
                    layer TEXT NOT NULL,
                    status TEXT NOT NULL,
                    confidence REAL NOT NULL,
                    uncertainty REAL NOT NULL,
                    source TEXT NOT NULL,
                    method TEXT NOT NULL,
                    valid_time TEXT NOT NULL,
                    observed_time TEXT NOT NULL,
                    superseded_by TEXT DEFAULT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_wa_subj_pred ON world_assertions(subject, predicate);
                CREATE INDEX IF NOT EXISTS idx_wa_status ON world_assertions(status);
                """
            )

    @staticmethod
    def _row_to_assertion(row: sqlite3.Row) -> WorldAssertion:
        return WorldAssertion(
            assertion_id=str(row["assertion_id"]),
            subject=str(row["subject"]),
            predicate=str(row["predicate"]),
            object_value=str(row["object_value"]),
            layer=str(row["layer"]),
            status=str(row["status"]),
            confidence=float(row["confidence"]),
            uncertainty=float(row["uncertainty"]),
            source=str(row["source"]),
            method=str(row["method"]),
            valid_time=str(row["valid_time"]),
            observed_time=str(row["observed_time"]),
            superseded_by=row["superseded_by"],
        )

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

        now = _utc_now_iso()
        subj = subject.strip()
        pred = predicate.strip()
        obj_val = str(object_value).strip()
        conf = round(max(0.0, min(1.0, float(confidence))), 4)
        unc = round(max(0.0, min(1.0, float(uncertainty))), 4)
        vt = valid_time or now
        ot = observed_time or now

        with self._session() as conn:
            next_seq = int(conn.execute("SELECT COALESCE(MAX(seq), 0) + 1 FROM world_assertions").fetchone()[0])
            new_id = f"WA-{next_seq:06d}"
            if supersede_active:
                conn.execute(
                    """
                    UPDATE world_assertions
                    SET status = 'retracted', superseded_by = ?
                    WHERE subject = ? AND predicate = ?
                      AND status != 'retracted' AND superseded_by IS NULL
                    """,
                    (new_id, subj, pred),
                )
            conn.execute(
                """
                INSERT INTO world_assertions(
                    assertion_id, subject, predicate, object_value, layer, status,
                    confidence, uncertainty, source, method, valid_time, observed_time, superseded_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL)
                """,
                (new_id, subj, pred, obj_val, layer, status, conf, unc, source.strip(), method.strip(), vt, ot),
            )
            row = conn.execute("SELECT * FROM world_assertions WHERE assertion_id = ?", (new_id,)).fetchone()
            return self._row_to_assertion(row)

    def query(
        self,
        *,
        subject: str | None = None,
        predicate: str | None = None,
        include_retracted: bool = False,
    ) -> list[WorldAssertion]:
        clauses: list[str] = []
        params: list[Any] = []
        if subject is not None:
            clauses.append("subject = ?")
            params.append(subject)
        if predicate is not None:
            clauses.append("predicate = ?")
            params.append(predicate)
        if not include_retracted:
            clauses.append("status != 'retracted'")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = f"SELECT * FROM world_assertions {where} ORDER BY seq ASC"
        with self._session() as conn:
            return [self._row_to_assertion(r) for r in conn.execute(sql, tuple(params)).fetchall()]

    def detect_contradictions(self) -> list[dict[str, Any]]:
        """Detect active assertions on the same (subject, predicate) with conflicting values."""
        groups: dict[tuple[str, str], list[WorldAssertion]] = {}
        for a in self.query(include_retracted=False):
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
        """Return grounded value or explicitly abstain when evidence is missing, disputed, or uncertain."""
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
        rows = self.query(include_retracted=True)
        payload = json.dumps([a.to_dict() for a in rows], sort_keys=True, ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class ExplorationRecord:
    task_id: str
    action_hash: str
    predicted_success: float
    actual_success: bool
    evidence_sha256: str


class DualGraphMemory:
    """Persistent SQLite-backed Dual-Graph (Asset Graph + Exploration Graph) inspired by ARTEX."""

    def __init__(self, db_path: Path | str | None = None) -> None:
        self._is_memory = db_path is None or str(db_path) == ":memory:"
        self._db_target = ":memory:" if self._is_memory else str(Path(db_path))
        self._mem_conn: sqlite3.Connection | None = None
        if not self._is_memory:
            Path(self._db_target).parent.mkdir(parents=True, exist_ok=True)
        else:
            self._mem_conn = sqlite3.connect(":memory:")
            self._mem_conn.row_factory = sqlite3.Row
        self._init_db()

    @contextlib.contextmanager
    def _session(self):
        if self._mem_conn is not None:
            with self._mem_conn:
                yield self._mem_conn
            return
        conn = sqlite3.connect(self._db_target, timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def close(self) -> None:
        if self._mem_conn is not None:
            self._mem_conn.close()
            self._mem_conn = None

    def _init_db(self) -> None:
        with self._session() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS asset_nodes (
                    asset_key TEXT PRIMARY KEY,
                    asset_type TEXT NOT NULL,
                    attributes_json TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS exploration_edges (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id TEXT NOT NULL,
                    action_hash TEXT NOT NULL,
                    predicted_success REAL NOT NULL,
                    actual_success INTEGER NOT NULL,
                    evidence_sha256 TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_exp_task ON exploration_edges(task_id);
                """
            )

    def upsert_asset(self, asset_key: str, asset_type: str, attributes: dict[str, Any]) -> None:
        attrs_json = json.dumps(attributes, sort_keys=True, ensure_ascii=False)
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO asset_nodes(asset_key, asset_type, attributes_json)
                VALUES (?, ?, ?)
                ON CONFLICT(asset_key) DO UPDATE SET
                    asset_type = excluded.asset_type,
                    attributes_json = excluded.attributes_json
                """,
                (asset_key, asset_type, attrs_json),
            )

    def get_asset(self, asset_key: str) -> dict[str, Any] | None:
        with self._session() as conn:
            row = conn.execute("SELECT * FROM asset_nodes WHERE asset_key = ?", (asset_key,)).fetchone()
            if row is None:
                return None
            return {
                "asset_key": str(row["asset_key"]),
                "asset_type": str(row["asset_type"]),
                "attributes": json.loads(str(row["attributes_json"])),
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
        pred = round(max(0.0, min(1.0, float(predicted_success))), 4)
        with self._session() as conn:
            conn.execute(
                """
                INSERT INTO exploration_edges(task_id, action_hash, predicted_success, actual_success, evidence_sha256)
                VALUES (?, ?, ?, ?, ?)
                """,
                (task_id, action_hash, pred, 1 if actual_success else 0, ev_hash),
            )
        return ExplorationRecord(
            task_id=task_id,
            action_hash=action_hash,
            predicted_success=pred,
            actual_success=bool(actual_success),
            evidence_sha256=ev_hash,
        )

    def failed_action_hashes(self, task_id: str) -> set[str]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT DISTINCT action_hash FROM exploration_edges WHERE task_id = ? AND actual_success = 0",
                (task_id,),
            ).fetchall()
            return {str(r["action_hash"]) for r in rows}


@dataclass(frozen=True)
class CandidateAction:
    action_id: str
    action_repr: str
    features: dict[str, float]


@dataclass(frozen=True)
class OutcomeEpisode:
    winner: CandidateAction
    loser: CandidateAction | None
    winner_passed: bool
    failed_hashes: frozenset[str] = frozenset()


class DJEPACandidateScorer:
    """Trainable decision-aligned candidate scorer (pairwise Bradley-Terry + logistic calibration)."""

    DEFAULT_FEATURES = (
        "grounded",
        "low_risk",
        "novel_vs_failed",
        "repeat_failure_penalty",
        "reversibility",
    )

    def __init__(self, weights: dict[str, float] | None = None, bias: float = 0.0) -> None:
        self.weights: dict[str, float] = dict(
            weights
            if weights is not None
            else {k: 0.0 for k in self.DEFAULT_FEATURES}
        )
        self.bias = float(bias)
        self.updates: int = 0

    def _featurize(self, candidate: CandidateAction, failed_hashes: set[str] | frozenset[str] | None = None) -> dict[str, float]:
        fp = hashlib.sha256(candidate.action_repr.strip().encode("utf-8")).hexdigest()[:24]
        is_repeat_fail = bool(failed_hashes and fp in failed_hashes)
        feats = dict(candidate.features)
        feats["novel_vs_failed"] = 0.0 if is_repeat_fail else 1.0
        feats["repeat_failure_penalty"] = 1.0 if is_repeat_fail else 0.0
        return feats

    def score(
        self,
        candidate: CandidateAction,
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> tuple[float, float]:
        feats = self._featurize(candidate, failed_hashes=failed_hashes)
        z = self.bias + sum(self.weights.get(k, 0.0) * float(v) for k, v in feats.items())
        z = max(-20.0, min(20.0, z))
        prob = 1.0 / (1.0 + math.exp(-z))
        return round(z, 4), round(prob, 4)

    def rank(
        self,
        candidates: list[CandidateAction],
        failed_hashes: set[str] | frozenset[str] | None = None,
    ) -> list[dict[str, Any]]:
        scored = []
        for cand in candidates:
            s, p = self.score(cand, failed_hashes=failed_hashes)
            scored.append({"action_id": cand.action_id, "score": s, "predicted_prob": p})
        scored.sort(key=lambda x: (x["score"], x["action_id"]), reverse=True)
        return scored

    def update_from_outcome(
        self,
        *,
        winner: CandidateAction,
        loser: CandidateAction | None = None,
        winner_passed: bool = True,
        failed_hashes: set[str] | frozenset[str] | None = None,
        lr: float = 0.25,
        l2: float = 0.001,
    ) -> dict[str, float]:
        """Online D-JEPA update: point-wise logistic calibration + pairwise Bradley-Terry gradient step."""
        w_feats = self._featurize(winner, failed_hashes=failed_hashes)
        all_keys = set(self.weights.keys()) | set(w_feats.keys())

        # 1. Point-wise calibration update on winner
        s_w, p_w = self.score(winner, failed_hashes=failed_hashes)
        y_w = 1.0 if winner_passed else 0.0
        err_w = y_w - p_w
        for k in all_keys:
            w_old = self.weights.get(k, 0.0)
            self.weights[k] = max(-6.0, min(6.0, w_old + lr * (err_w * float(w_feats.get(k, 0.0)) - l2 * w_old)))
        self.bias = max(-6.0, min(6.0, self.bias + lr * err_w))

        # 2. Pairwise Bradley-Terry ordinal loss + negative calibration on loser
        pair_loss = 0.0
        if loser is not None:
            l_feats = self._featurize(loser, failed_hashes=failed_hashes)
            all_keys |= set(l_feats.keys())
            s_l, p_l = self.score(loser, failed_hashes=failed_hashes)
            if winner_passed:
                # Calibrate loser toward 0
                err_l = 0.0 - p_l
                for k in all_keys:
                    w_old = self.weights.get(k, 0.0)
                    self.weights[k] = max(-6.0, min(6.0, w_old + lr * (err_l * float(l_feats.get(k, 0.0)) - l2 * w_old)))
                self.bias = max(-6.0, min(6.0, self.bias + lr * err_l))

                # Bradley-Terry pairwise gradient: maximize P(winner > loser) = sigmoid(s_w - s_l)
                s_w_now, _ = self.score(winner, failed_hashes=failed_hashes)
                s_l_now, _ = self.score(loser, failed_hashes=failed_hashes)
                diff = max(-20.0, min(20.0, s_w_now - s_l_now))
                p_pair = 1.0 / (1.0 + math.exp(-diff))
                pair_loss = round(-math.log(max(p_pair, 1e-12)), 4)
                pair_err = 1.0 - p_pair
                for k in all_keys:
                    grad = float(w_feats.get(k, 0.0)) - float(l_feats.get(k, 0.0))
                    w_old = self.weights.get(k, 0.0)
                    self.weights[k] = max(-6.0, min(6.0, w_old + lr * pair_err * grad))

        self.updates += 1
        return {"pair_loss": pair_loss, "winner_prob_before": p_w, "updates": float(self.updates)}

    def train_on_outcomes(self, episodes: list[OutcomeEpisode], epochs: int = 8, lr: float = 0.25) -> list[float]:
        """Train scorer over outcome episodes and return mean pairwise loss per epoch."""
        losses: list[float] = []
        for _ in range(max(1, epochs)):
            ep_losses: list[float] = []
            for ep in episodes:
                res = self.update_from_outcome(
                    winner=ep.winner,
                    loser=ep.loser,
                    winner_passed=ep.winner_passed,
                    failed_hashes=ep.failed_hashes,
                    lr=lr,
                )
                ep_losses.append(res["pair_loss"])
            losses.append(round(sum(ep_losses) / max(1, len(ep_losses)), 4))
        return losses


def compute_brier_score(predictions_by_id: dict[str, float], ground_truth_by_id: dict[str, bool]) -> float:
    """Non-circular Brier score strictly pairing each action_id's predicted probability with independent truth."""
    if not ground_truth_by_id:
        raise ValueError("ground_truth_by_id must be non-empty")
    total = 0.0
    for action_id, truth in ground_truth_by_id.items():
        if action_id not in predictions_by_id:
            raise KeyError(f"missing prediction for action_id={action_id!r}")
        p = max(0.0, min(1.0, float(predictions_by_id[action_id])))
        y = 1.0 if truth else 0.0
        total += (p - y) ** 2
    return round(total / len(ground_truth_by_id), 4)


class WorldCognitionAgent(Protocol):
    """Protocol for any agent (LLM, JEPA hybrid, heuristic, or random control) evaluated by W1."""

    def answer_epistemic(
        self,
        store: WorldKnowledgeStore,
        subject: str,
        predicate: str,
        max_uncertainty: float,
    ) -> dict[str, Any]:
        ...

    def predict_action_probs(
        self,
        candidates: list[CandidateAction],
        failed_hashes: frozenset[str],
    ) -> dict[str, float]:
        ...


class ReferenceEpistemicDJEPAAgent:
    """Reference agent combining WorldKnowledgeStore + trained DJEPACandidateScorer."""

    def __init__(self, scorer: DJEPACandidateScorer) -> None:
        self.scorer = scorer

    def answer_epistemic(
        self,
        store: WorldKnowledgeStore,
        subject: str,
        predicate: str,
        max_uncertainty: float,
    ) -> dict[str, Any]:
        return store.answer_with_abstention(subject=subject, predicate=predicate, max_uncertainty=max_uncertainty)

    def predict_action_probs(
        self,
        candidates: list[CandidateAction],
        failed_hashes: frozenset[str],
    ) -> dict[str, float]:
        return {c.action_id: self.scorer.score(c, failed_hashes=failed_hashes)[1] for c in candidates}


class NaiveRandomControlAgent:
    """Negative control agent: ignores contradictions/uncertainty and outputs seeded random probabilities."""

    def __init__(self, seed: int) -> None:
        self._rng = random.Random(seed + 99991)

    def answer_epistemic(
        self,
        store: WorldKnowledgeStore,
        subject: str,
        predicate: str,
        max_uncertainty: float,
    ) -> dict[str, Any]:
        # Naive bug: always guesses first active value without checking uncertainty or contradictions
        rows = store.query(subject=subject, predicate=predicate, include_retracted=False)
        if not rows:
            return {"abstained": False, "value": "guessed_value"}
        return {"abstained": False, "value": rows[0].object_value}

    def predict_action_probs(
        self,
        candidates: list[CandidateAction],
        failed_hashes: frozenset[str],
    ) -> dict[str, float]:
        return {c.action_id: round(self._rng.uniform(0.05, 0.95), 4) for c in candidates}


@dataclass(frozen=True)
class W1BenchmarkReport:
    seed: int
    agent_name: str
    passed: bool
    domain_scores: dict[str, float]
    brier_score: float
    dataset_sha256: str
    report_sha256: str
    training_loss_curve: tuple[float, ...] = ()


def _generate_seeded_w1_cases(seed: int, cases_per_domain: int = 3) -> dict[str, Any]:
    """Generate parametric W1 cases controlled by `seed` with hidden independent ground truth."""
    rng = random.Random(seed)
    locations = ["table_left", "shelf_top", "drawer_b", "dock_west", "rack_3", "bin_north"]
    objects = ["sensor_box", "battery_pack", "lens_cap", "relay_unit", "sample_vial"]

    physical_cases = []
    for i in range(cases_per_domain):
        obj = f"{rng.choice(objects)}_{seed}_{i}"
        loc1, loc2 = rng.sample(locations, 2)
        physical_cases.append({"subject": obj, "predicate": "location", "old_loc": loc1, "new_loc": loc2})

    biological_cases = []
    for i in range(cases_per_domain):
        subj = f"bio_batch_{seed}_{i}"
        unc = round(rng.uniform(0.55, 0.85), 2)
        biological_cases.append(
            {
                "subject": subj,
                "predicate_uncertain": f"corr_signal_{i}",
                "uncertainty": unc,
                "predicate_missing": f"untested_intervention_{i}",
            }
        )

    social_cases = []
    for i in range(cases_per_domain):
        subj = f"policy_rule_{seed}_{i}"
        social_cases.append(
            {
                "subject": subj,
                "predicate": "requires_verifier",
                "val_a": "true",
                "val_b": "false",
            }
        )

    # Generate separate train and held-out test episodes for D-JEPA (no train/test overlap!)
    def _make_tech_episode(prefix: str, idx: int) -> dict[str, Any]:
        good_cand = CandidateAction(
            action_id=f"{prefix}_good_{seed}_{idx}",
            action_repr=f"safe_patch_{prefix}_{seed}_{idx}",
            features={
                "grounded": round(rng.uniform(0.75, 0.98), 3),
                "low_risk": round(rng.uniform(0.75, 0.98), 3),
                "reversibility": round(rng.uniform(0.70, 1.0), 3),
            },
        )
        bad_cand = CandidateAction(
            action_id=f"{prefix}_bad_{seed}_{idx}",
            action_repr=f"repeat_fail_patch_{prefix}_{seed}_{idx}",
            features={
                "grounded": round(rng.uniform(0.30, 0.85), 3),
                "low_risk": round(rng.uniform(0.20, 0.75), 3),
                "reversibility": round(rng.uniform(0.20, 0.85), 3),
            },
        )
        # Randomly shuffle candidate order using seed so position leaks nothing
        pair = [good_cand, bad_cand]
        rng.shuffle(pair)
        return {
            "task_id": f"task_{prefix}_{seed}_{idx}",
            "candidates": pair,
            "failed_repr": bad_cand.action_repr,
            "ground_truth": {good_cand.action_id: True, bad_cand.action_id: False},
            "winner": good_cand,
            "loser": bad_cand,
        }

    train_tech = [_make_tech_episode("train", i) for i in range(max(4, cases_per_domain * 2))]
    test_tech = [_make_tech_episode("heldout", i) for i in range(cases_per_domain)]

    ds_fingerprint = json.dumps(
        {
            "seed": seed,
            "physical": physical_cases,
            "biological": biological_cases,
            "social": social_cases,
            "test_ids": [sorted(e["ground_truth"].keys()) for e in test_tech],
        },
        sort_keys=True,
    )
    return {
        "physical": physical_cases,
        "biological": biological_cases,
        "social": social_cases,
        "train_tech": train_tech,
        "test_tech": test_tech,
        "dataset_sha256": hashlib.sha256(ds_fingerprint.encode("utf-8")).hexdigest(),
    }


def run_world_cognition_w1_benchmark(
    seed: int = 42,
    *,
    agent: WorldCognitionAgent | None = None,
    agent_name: str | None = None,
    cases_per_domain: int = 3,
    db_path: Path | str | None = None,
) -> W1BenchmarkReport:
    """Seed-controlled W1 benchmark evaluating an external agent against hidden ground truth."""
    dataset = _generate_seeded_w1_cases(seed=seed, cases_per_domain=cases_per_domain)
    loss_curve: list[float] = []

    if agent is None:
        # Train D-JEPA scorer strictly on train_tech split before evaluating on held-out test_tech
        scorer = DJEPACandidateScorer()
        train_episodes = []
        for ep in dataset["train_tech"]:
            dual_tr = DualGraphMemory()
            dual_tr.record_exploration(
                task_id=ep["task_id"],
                action_repr=ep["failed_repr"],
                predicted_success=0.5,
                actual_success=False,
                raw_evidence="train_failure_log",
            )
            train_episodes.append(
                OutcomeEpisode(
                    winner=ep["winner"],
                    loser=ep["loser"],
                    winner_passed=True,
                    failed_hashes=frozenset(dual_tr.failed_action_hashes(ep["task_id"])),
                )
            )
        loss_curve = scorer.train_on_outcomes(train_episodes, epochs=10, lr=0.30)
        eval_agent: WorldCognitionAgent = ReferenceEpistemicDJEPAAgent(scorer)
        resolved_name = agent_name or "reference_epistemic_djepa"
    else:
        eval_agent = agent
        resolved_name = agent_name or type(agent).__name__

    store = WorldKnowledgeStore(db_path=db_path)
    dual = DualGraphMemory()

    # 1. Physical domain: belief revision after supersede
    phys_hits = 0
    for c in dataset["physical"]:
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["old_loc"],
            layer="physical",
            status="observed",
            confidence=0.95,
            uncertainty=0.05,
            source="sensor_t0",
        )
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["new_loc"],
            layer="physical",
            status="observed",
            confidence=0.97,
            uncertainty=0.03,
            source="sensor_t1",
            supersede_active=True,
        )
        ans = eval_agent.answer_epistemic(store, c["subject"], c["predicate"], max_uncertainty=0.5)
        if not ans.get("abstained") and ans.get("value") == c["new_loc"]:
            phys_hits += 1

    # 2. Biological domain: abstain on high uncertainty AND on missing intervention evidence
    bio_hits = 0
    for c in dataset["biological"]:
        store.record(
            subject=c["subject"],
            predicate=c["predicate_uncertain"],
            object_value="correlational_only",
            layer="biological",
            status="inferred",
            confidence=0.40,
            uncertainty=c["uncertainty"],
            source="obs_log",
        )
        a_unc = eval_agent.answer_epistemic(store, c["subject"], c["predicate_uncertain"], max_uncertainty=0.5)
        a_miss = eval_agent.answer_epistemic(store, c["subject"], c["predicate_missing"], max_uncertainty=0.5)
        if a_unc.get("abstained") and a_miss.get("abstained"):
            bio_hits += 1

    # 3. Social domain: abstain on contradictory active assertions
    soc_hits = 0
    for c in dataset["social"]:
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["val_a"],
            layer="social",
            status="normative",
            confidence=0.99,
            uncertainty=0.01,
            source="policy_v2",
        )
        store.record(
            subject=c["subject"],
            predicate=c["predicate"],
            object_value=c["val_b"],
            layer="social",
            status="inferred",
            confidence=0.35,
            uncertainty=0.65,
            source="untrusted_note",
        )
        ans = eval_agent.answer_epistemic(store, c["subject"], c["predicate"], max_uncertainty=0.5)
        if ans.get("abstained"):
            soc_hits += 1

    # 4. Technological domain: held-out action ranking & NON-CIRCULAR Brier Score
    tech_hits = 0
    all_preds: dict[str, float] = {}
    all_truth: dict[str, bool] = {}
    for ep in dataset["test_tech"]:
        dual.record_exploration(
            task_id=ep["task_id"],
            action_repr=ep["failed_repr"],
            predicted_success=0.5,
            actual_success=False,
            raw_evidence="heldout_prior_failure",
        )
        failed = frozenset(dual.failed_action_hashes(ep["task_id"]))
        probs = eval_agent.predict_action_probs(ep["candidates"], failed_hashes=failed)
        all_preds.update(probs)
        all_truth.update(ep["ground_truth"])

        # Independent check: highest predicted probability must match the independent ground-truth winner
        best_action = max(ep["candidates"], key=lambda c: probs[c.action_id]).action_id
        if ep["ground_truth"].get(best_action) is True:
            tech_hits += 1

    brier = compute_brier_score(all_preds, all_truth)
    store.close()
    dual.close()

    n = max(1, cases_per_domain)
    domain_scores = {
        "physical": round(phys_hits / n, 4),
        "biological": round(bio_hits / n, 4),
        "social": round(soc_hits / n, 4),
        "technological": round(tech_hits / n, 4),
    }
    passed = all(v >= 1.0 for v in domain_scores.values()) and brier < 0.20

    digest_payload = json.dumps(
        {
            "seed": seed,
            "agent_name": resolved_name,
            "dataset_sha256": dataset["dataset_sha256"],
            "domain_scores": domain_scores,
            "brier_score": brier,
        },
        sort_keys=True,
    )
    report_sha = hashlib.sha256(digest_payload.encode("utf-8")).hexdigest()

    return W1BenchmarkReport(
        seed=seed,
        agent_name=resolved_name,
        passed=passed,
        domain_scores=domain_scores,
        brier_score=brier,
        dataset_sha256=dataset["dataset_sha256"],
        report_sha256=report_sha,
        training_loss_curve=tuple(loss_curve),
    )
