"""Pure-stdlib Event Intelligence E0 baseline discovery and regime-shift detection.

This module provides leak-free lagged predictive association discovery using an
exact binomial test against a Poisson background null with Benjamini-Hochberg
FDR control, plus change-point detection for non-stationary regimes. All
emitted hypotheses are strictly marked as predictive associations rather than
causal claims.
"""
from __future__ import annotations

from bisect import bisect_right
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import math
from typing import Any, Sequence

from .schema import Event

DEFAULT_LAG_BINS: tuple[tuple[float, float], ...] = (
    (0.0, 5.0),
    (5.0, 10.0),
    (10.0, 15.0),
    (15.0, 20.0),
    (20.0, 30.0),
)
DEFAULT_TIME_ORIGIN = "2026-01-01T00:00:00Z"


def _parse_iso(ts: str) -> datetime:
    """Parse an ISO-8601 timestamp with timezone into UTC datetime."""
    dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
    return dt.astimezone(timezone.utc)


def event_seconds(event: Event, origin: str | datetime | None = None) -> float:
    """Return relative event time in seconds from the given origin."""
    dt = _parse_iso(event.event_time)
    if origin is None:
        return dt.timestamp()
    origin_dt = _parse_iso(origin) if isinstance(origin, str) else origin.astimezone(timezone.utc)
    return (dt - origin_dt).total_seconds()


@dataclass(frozen=True, slots=True)
class AssociationHypothesis:
    source_type: str
    target_type: str
    lag_bin: tuple[float, float]
    eligible_triggers: int
    positive_triggers: int
    empirical_prob: float
    smoothed_prob: float
    background_prob: float
    p_value: float
    adjusted_p_value: float
    mean_lead_time_seconds: float | None
    claim_type: str = "predictive_association"
    causal_identifiable: bool = False
    epistemic_note: str = "observational lagged association only; latent confounding not excluded"

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["lag_bin"] = list(self.lag_bin)
        return payload


@dataclass(frozen=True, slots=True)
class RegimeShiftFinding:
    detected: bool
    source_type: str
    target_type: str
    lag_bin: tuple[float, float]
    change_point_seconds: float | None
    pre_rate: float
    post_rate: float
    contrast: float
    p_value: float
    adjusted_p_value: float
    evaluated_triggers: int

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["lag_bin"] = list(self.lag_bin)
        return payload


def deduplicate_events(events: Sequence[Event]) -> tuple[list[Event], int]:
    """Sort events deterministically and drop exact payload duplicates.

    Args:
        events: Input sequence of Event instances.

    Returns:
        Tuple of (deduplicated chronologically sorted events, removed duplicate count).
    """
    ordered = sorted(
        events,
        key=lambda ev: (_parse_iso(ev.event_time), _parse_iso(ev.ingest_time), ev.event_id),
    )
    seen_hashes: set[str] = set()
    deduped: list[Event] = []
    for ev in ordered:
        digest = ev.payload_hash()
        if digest in seen_hashes:
            continue
        seen_hashes.add(digest)
        deduped.append(ev)
    return deduped, len(ordered) - len(deduped)


def _binomial_upper_tail(k: int, n: int, p: float) -> float:
    """Compute exact P(Binomial(n, p) >= k) in pure stdlib using log-gamma."""
    if k <= 0:
        return 1.0
    if k > n or n <= 0:
        return 0.0
    if p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0

    log_p = math.log(p)
    log_q = math.log1p(-p)
    log_n_fact = math.lgamma(n + 1)
    terms: list[float] = []
    for i in range(k, n + 1):
        log_pmf = (
            log_n_fact
            - math.lgamma(i + 1)
            - math.lgamma(n - i + 1)
            + i * log_p
            + (n - i) * log_q
        )
        terms.append(math.exp(log_pmf))
    return min(1.0, max(0.0, math.fsum(terms)))


def _bh_adjust(p_values: Sequence[float]) -> list[float]:
    """Apply Benjamini-Hochberg step-up FDR correction."""
    m = len(p_values)
    if m == 0:
        return []
    indexed = sorted(enumerate(p_values), key=lambda pair: pair[1])
    adjusted = [1.0] * m
    running_min = 1.0
    for rank in range(m, 0, -1):
        orig_idx, p_val = indexed[rank - 1]
        candidate = min(1.0, p_val * m / rank)
        running_min = min(running_min, candidate)
        adjusted[orig_idx] = running_min
    return adjusted


def _index_times_by_type(
    events: Sequence[Event],
    origin: str | datetime | None = None,
) -> tuple[dict[str, list[float]], float, float]:
    """Group sorted relative event timestamps in seconds by event_type."""
    if not events:
        return {}, 0.0, 0.0
    times_by_type: dict[str, list[float]] = {}
    all_t: list[float] = []
    for ev in events:
        sec = event_seconds(ev, origin=origin)
        all_t.append(sec)
        times_by_type.setdefault(ev.event_type, []).append(sec)
    for ts_list in times_by_type.values():
        ts_list.sort()
    return times_by_type, min(all_t), max(all_t)


def extract_trigger_outcomes(
    events: Sequence[Event],
    source_type: str,
    target_type: str,
    lag_bin: tuple[float, float],
    *,
    origin: str | datetime | None = None,
    min_lead_time_eval: bool = False,
) -> tuple[list[tuple[float, int]], list[float]]:
    """Return right-censored [(trigger_time, outcome)] and realized lead times."""
    lo, hi = lag_bin
    times_by_type, _, max_t = _index_times_by_type(events, origin=origin)
    src_times = times_by_type.get(source_type, [])
    dst_times = times_by_type.get(target_type, [])
    outcomes: list[tuple[float, int]] = []
    lead_times: list[float] = []
    for t_src in src_times:
        if t_src + hi > max_t:
            continue
        start_idx = bisect_right(dst_times, t_src + lo)
        if start_idx < len(dst_times) and dst_times[start_idx] <= t_src + hi:
            outcomes.append((t_src, 1))
            if min_lead_time_eval:
                lead_times.append(dst_times[start_idx] - t_src)
        else:
            outcomes.append((t_src, 0))
    return outcomes, lead_times


def discover_delayed_associations(
    events: Sequence[Event],
    *,
    lag_bins: Sequence[tuple[float, float]] = DEFAULT_LAG_BINS,
    fdr_alpha: float = 0.01,
    min_triggers: int = 8,
    min_positives: int = 4,
    min_lift: float = 0.08,
    origin: str | datetime | None = None,
) -> list[AssociationHypothesis]:
    """Discover delayed predictive event associations with BH-FDR control.

    Evaluates all ordered distinct (source_type, target_type) pairs over
    predefined lag windows while enforcing right-censoring (t + hi <= max_t).
    """
    if not events:
        return []
    times_by_type, min_t, max_t = _index_times_by_type(events, origin=origin)
    duration = max(max_t - min_t, 1e-6)
    event_types = sorted(times_by_type)

    candidates: list[dict[str, Any]] = []
    raw_p_values: list[float] = []

    for src in event_types:
        src_times = times_by_type[src]
        for dst in event_types:
            if src == dst:
                continue
            dst_times = times_by_type[dst]
            lambda_dst = len(dst_times) / duration
            for lo, hi in lag_bins:
                width = hi - lo
                if width <= 0.0:
                    continue
                p0 = 1.0 - math.exp(-lambda_dst * width)
                p0 = min(1.0 - 1e-9, max(1e-9, p0))

                eligible = 0
                positives = 0
                leads: list[float] = []
                for t_src in src_times:
                    if t_src + hi > max_t:
                        continue
                    eligible += 1
                    idx = bisect_right(dst_times, t_src + lo)
                    if idx < len(dst_times) and dst_times[idx] <= t_src + hi:
                        positives += 1
                        leads.append(dst_times[idx] - t_src)

                if eligible < min_triggers:
                    continue
                p_val = _binomial_upper_tail(positives, eligible, p0)
                raw_p_values.append(p_val)
                candidates.append(
                    {
                        "source_type": src,
                        "target_type": dst,
                        "lag_bin": (float(lo), float(hi)),
                        "eligible": eligible,
                        "positives": positives,
                        "empirical_prob": positives / eligible,
                        "smoothed_prob": (positives + 1.0) / (eligible + 2.0),
                        "background_prob": p0,
                        "p_value": p_val,
                        "mean_lead": (math.fsum(leads) / len(leads)) if leads else None,
                    }
                )

    adjusted = _bh_adjust(raw_p_values)
    findings: list[AssociationHypothesis] = []
    for item, adj_p in zip(candidates, adjusted):
        lift = item["empirical_prob"] - item["background_prob"]
        if (
            adj_p <= fdr_alpha
            and item["positives"] >= min_positives
            and lift >= min_lift
        ):
            findings.append(
                AssociationHypothesis(
                    source_type=item["source_type"],
                    target_type=item["target_type"],
                    lag_bin=item["lag_bin"],
                    eligible_triggers=item["eligible"],
                    positive_triggers=item["positives"],
                    empirical_prob=item["empirical_prob"],
                    smoothed_prob=item["smoothed_prob"],
                    background_prob=item["background_prob"],
                    p_value=item["p_value"],
                    adjusted_p_value=adj_p,
                    mean_lead_time_seconds=item["mean_lead"],
                )
            )

    findings.sort(key=lambda h: (h.adjusted_p_value, -h.empirical_prob, h.source_type, h.target_type, h.lag_bin))
    return findings


def detect_regime_shift(
    events: Sequence[Event],
    *,
    source_type: str = "source.x",
    target_type: str = "target.y",
    lag_bin: tuple[float, float] = (10.0, 15.0),
    min_segment_events: int = 8,
    alpha: float = 0.01,
    min_contrast: float = 0.30,
    origin: str | datetime | None = DEFAULT_TIME_ORIGIN,
) -> RegimeShiftFinding:
    """Detect a structural change point in conditional trigger probability."""
    outcomes, _ = extract_trigger_outcomes(
        events,
        source_type=source_type,
        target_type=target_type,
        lag_bin=lag_bin,
        origin=origin,
    )
    total_n = len(outcomes)
    if total_n < 2 * min_segment_events:
        return RegimeShiftFinding(
            detected=False,
            source_type=source_type,
            target_type=target_type,
            lag_bin=lag_bin,
            change_point_seconds=None,
            pre_rate=0.0,
            post_rate=0.0,
            contrast=0.0,
            p_value=1.0,
            adjusted_p_value=1.0,
            evaluated_triggers=total_n,
        )

    prefix_k = [0]
    for _, y in outcomes:
        prefix_k.append(prefix_k[-1] + y)
    total_k = prefix_k[-1]

    best_z = -1.0
    best_split = min_segment_events
    best_p1 = 0.0
    best_p2 = 0.0
    best_p_raw = 1.0

    num_splits = total_n - 2 * min_segment_events + 1
    for idx in range(min_segment_events, total_n - min_segment_events + 1):
        n1 = idx
        n2 = total_n - idx
        k1 = prefix_k[idx]
        k2 = total_k - k1
        p1 = k1 / n1
        p2 = k2 / n2
        p_pool = total_k / total_n
        se = math.sqrt(max(p_pool * (1.0 - p_pool) * (1.0 / n1 + 1.0 / n2), 1e-12))
        z = abs(p2 - p1) / se
        p_raw = math.erfc(z / math.sqrt(2.0))
        if z > best_z or (z == best_z and abs(p2 - p1) > abs(best_p2 - best_p1)):
            best_z = z
            best_split = idx
            best_p1 = p1
            best_p2 = p2
            best_p_raw = p_raw

    adj_p = min(1.0, best_p_raw * num_splits)
    contrast = best_p2 - best_p1
    detected = adj_p <= alpha and abs(contrast) >= min_contrast
    change_point = (
        0.5 * (outcomes[best_split - 1][0] + outcomes[best_split][0])
        if detected
        else None
    )
    return RegimeShiftFinding(
        detected=detected,
        source_type=source_type,
        target_type=target_type,
        lag_bin=lag_bin,
        change_point_seconds=change_point,
        pre_rate=best_p1,
        post_rate=best_p2,
        contrast=contrast,
        p_value=best_p_raw,
        adjusted_p_value=adj_p,
        evaluated_triggers=total_n,
    )
