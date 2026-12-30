"""W5-S3 Handler v2 (`scientific_center.chronological_holdout_eval_v2`) — Evidence Continuity Module.

Implements the exact specification frozen in
`docs/W5_S3_HANDLER_V2_EVIDENCE_CONTINUITY_SPEC_2026-12-30.md`:
- Canonical pure-stdlib worker source `CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE` embedded
  byte-identically into both `w5_linux_sandbox.py` (`bubblewrap`) and `w5_windows_sandbox.py`
  (`AppContainer`) with independent literal SHA-256 pinning (`PINNED_HANDLER_V2_SOURCE_SHA256`).
- Additive `W5_S3_HANDLER_V2_TOOL_REGISTRY` extending frozen `DEFAULT_TOOL_ALLOWLIST_REGISTRY`
  without modifying `DEFAULT_TOOL_ALLOWLIST_REGISTRY` or legacy v1 `chronological_holdout_eval`.
- Strict `ExperimentSpec` input profile validator (`validate_handler_v2_experiment_spec`)
  binding exact 2 metrics (`holdout_f1` primary, `brier_score` secondary), exact 1 negative
  control, and pre-declared `negative_control_mode=<mode>` token inside `controls[0].description`.
- Separate-implementation, read-only host post-verifier `verify_handler_v2_evidence_diagnostics()`
  (explicitly classified as a host post-check, NOT a replacement for OS sandbox isolation or
  `ExecutionReceipt v1`; `PINNED_HANDLER_V2_CODE_REVISION` attests ONLY to the sandboxed worker
  handler source and NOT to the host verifier).
- Live 16-unique-node (`HV2-01`–`HV2-16`) Section 9 conformance matrix executed from committed
  Git `HEAD` (`git -c core.autocrlf=false archive <HEAD>`) with zero-exemption strict
  clean-worktree verification (`--untracked-files=all --ignored`).
"""
from __future__ import annotations

from collections.abc import Mapping
import csv
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re
import subprocess
import sys
from typing import Any

from .w5_execution_auth import jcs_sha256, parse_strict_json
from .w5_experiment_scheduler import (
    DEFAULT_TOOL_ALLOWLIST_REGISTRY,
    ToolAllowlistEntry,
    ToolAllowlistRegistry,
    ToolLimits,
)

HANDLER_V2_TOOL_ID = "scientific_center.chronological_holdout_eval_v2"
HANDLER_V2_VERSION = "2.0.0"
HANDLER_V2_SPLIT_ALGORITHM = "chronological_holdout_v2"
HANDLER_V2_NUMERIC_PROTOCOL_VERSION = "hv2_metrics_v2"

MAX_CSV_FILES = 64
MAX_SINGLE_CSV_BYTES = 4 * 1024 * 1024
MAX_TOTAL_CSV_BYTES = 16 * 1024 * 1024
MAX_TOTAL_ROWS = 100_000
MAX_DIR_DEPTH = 4

REQUIRED_CSV_COLUMNS: frozenset[str] = frozenset({"ts", "x", "y", "entity_id", "domain"})
VALID_NEGATIVE_CONTROL_MODES: frozenset[str] = frozenset(
    {"shuffled_labels", "time_shifted", "null_baseline"}
)
_PREDECLARED_NEG_MODE_RE = re.compile(
    r"(?:^|[\s;,(])negative_control_mode=(shuffled_labels|time_shifted|null_baseline)(?:$|[\s;,.)])"
)
_ID_TOKEN_RE = re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
_SHA256_LOWER_RE = re.compile(r"^[0-9a-f]{64}$")
_GIT_SHA40_RE = re.compile(r"^[0-9a-f]{40}$")

ALL_16_HV2_CRITERIA: frozenset[str] = frozenset(f"HV2-{i:02d}" for i in range(1, 17))


# ---------------------------------------------------------------------------
# 1. Canonical Pure-Stdlib Sandboxed Worker Source & Independent Literal Pin
# ---------------------------------------------------------------------------

CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE = r'''
def _run_chronological_holdout_eval_v2(
    input_dir: Path,
    output_dir: Path,
    params: dict,
    seed: int,
    *,
    worker_entrypoint_sha256: str,
    handler_source_sha256: str,
) -> int:
    """Sandboxed pure-stdlib W5-S3 Handler v2 (`chronological_holdout_eval_v2`).

    Exit codes (fail-closed; zero `experiment_metrics_output.json` on non-zero exit):
      90: invalid parameters, path/symlink violation, CSV schema/encoding/resource limit violation
      91: insufficient train or holdout rows after chronological split
      92: single-class training set (missing positive or negative class)
      93: degenerate negative control (constant holdout labels or no non-identity permutation/shift)
    """
    import csv as _hv2_csv
    import hashlib as _hv2_hashlib
    import io as _hv2_io
    import json as _hv2_json
    import math as _hv2_math
    import os as _hv2_os
    import re as _hv2_re
    import stat as _hv2_stat

    _ALLOWED_KEYS = {
        "holdout_fraction",
        "negative_control_mode",
        "primary_metric_id",
        "brier_metric_id",
        "negative_control_id",
        "min_train_rows",
        "min_holdout_rows",
        "ood_max_z_score",
        "ood_range_margin",
    }
    _REQUIRED_KEYS = {
        "holdout_fraction",
        "negative_control_mode",
        "primary_metric_id",
        "brier_metric_id",
        "negative_control_id",
    }
    _ID_RE = _hv2_re.compile(r"^[A-Za-z0-9._:-]{1,64}$")
    _HEX64_RE = _hv2_re.compile(r"^[0-9a-f]{64}$")

    if not isinstance(params, dict):
        return 90
    if not set(params.keys()).issubset(_ALLOWED_KEYS) or not _REQUIRED_KEYS.issubset(set(params.keys())):
        return 90
    if isinstance(seed, bool) or not isinstance(seed, int):
        return 90
    if not isinstance(worker_entrypoint_sha256, str) or not _HEX64_RE.fullmatch(worker_entrypoint_sha256):
        return 90
    if not isinstance(handler_source_sha256, str) or not _HEX64_RE.fullmatch(handler_source_sha256):
        return 90

    def _finite_float(val, lo: float, hi: float):
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            return None
        f = float(val)
        if not _hv2_math.isfinite(f) or f < lo or f > hi:
            return None
        return f

    def _bounded_int(val, lo: int, hi: int):
        if isinstance(val, bool) or not isinstance(val, int):
            return None
        if val < lo or val > hi:
            return None
        return int(val)

    holdout_fraction = _finite_float(params["holdout_fraction"], 0.05, 0.50)
    if holdout_fraction is None:
        return 90
    neg_mode = params["negative_control_mode"]
    if neg_mode not in {"shuffled_labels", "time_shifted", "null_baseline"}:
        return 90
    primary_metric_id = params["primary_metric_id"]
    brier_metric_id = params["brier_metric_id"]
    negative_control_id = params["negative_control_id"]
    for tok in (primary_metric_id, brier_metric_id, negative_control_id):
        if not isinstance(tok, str) or not _ID_RE.fullmatch(tok):
            return 90
    if primary_metric_id == brier_metric_id:
        return 90

    min_train_rows = _bounded_int(params.get("min_train_rows", 4), 4, 100000)
    min_holdout_rows = _bounded_int(params.get("min_holdout_rows", 4), 4, 100000)
    ood_max_z_score = _finite_float(params.get("ood_max_z_score", 3.5), 1.0, 10.0)
    ood_range_margin = _finite_float(params.get("ood_range_margin", 0.25), 0.0, 5.0)
    if None in (min_train_rows, min_holdout_rows, ood_max_z_score, ood_range_margin):
        return 90

    # 1. Bounded lexicographical CSV discovery with symlink/traversal/quota guards
    _MAX_FILES = 64
    _MAX_SINGLE = 4 * 1024 * 1024
    _MAX_TOTAL = 16 * 1024 * 1024
    _MAX_ROWS = 100000
    _MAX_DEPTH = 4
    _REQ_COLS = {"ts", "x", "y", "entity_id", "domain"}

    try:
        root_st = _hv2_os.lstat(input_dir)
        if not _hv2_stat.S_ISDIR(root_st.st_mode) or _hv2_stat.S_ISLNK(root_st.st_mode):
            return 90
        root_resolved = input_dir.resolve()
    except OSError:
        return 90

    discovered: list[tuple[str, Path]] = []

    def _walk_dir(cur: Path, rel_parts: tuple[str, ...]) -> bool:
        if len(rel_parts) > _MAX_DEPTH:
            return False
        try:
            entries = sorted(_hv2_os.scandir(cur), key=lambda e: e.name)
        except OSError:
            return False
        for ent in entries:
            if ent.name in {".", ".."} or "/" in ent.name or "\\" in ent.name:
                return False
            try:
                if ent.is_symlink():
                    return False
                st = _hv2_os.lstat(ent.path)
                if _hv2_stat.S_ISLNK(st.st_mode):
                    return False
                # Reject NTFS reparse points on Windows if attribute exposed
                if getattr(st, "st_file_attributes", 0) & 0x400:
                    return False
            except OSError:
                return False
            child = Path(ent.path)
            try:
                child.resolve().relative_to(root_resolved)
            except ValueError:
                return False
            if _hv2_stat.S_ISDIR(st.st_mode):
                if not _walk_dir(child, rel_parts + (ent.name,)):
                    return False
            elif _hv2_stat.S_ISREG(st.st_mode):
                if ent.name.lower().endswith(".csv"):
                    rel_posix = "/".join(rel_parts + (ent.name,))
                    discovered.append((rel_posix, child))
            else:
                return False
        return True

    if not _walk_dir(input_dir, ()):
        return 90
    discovered.sort(key=lambda item: item[0])
    if not discovered or len(discovered) > _MAX_FILES:
        return 90

    total_bytes = 0
    input_files_meta: list[dict] = []
    rows: list[dict] = []

    def _has_ctrl_char(s: str) -> bool:
        return any(ord(ch) < 32 or ord(ch) == 127 for ch in s)

    for rel_posix, fpath in discovered:
        try:
            raw = fpath.read_bytes()
        except OSError:
            return 90
        fsize = len(raw)
        if fsize == 0 or fsize > _MAX_SINGLE:
            return 90
        total_bytes += fsize
        if total_bytes > _MAX_TOTAL:
            return 90
        if raw.startswith(b"\xef\xbb\xbf"):
            return 90
        try:
            text = raw.decode("utf-8", errors="strict")
        except UnicodeDecodeError:
            return 90
        file_sha = _hv2_hashlib.sha256(raw).hexdigest()

        reader = _hv2_csv.reader(_hv2_io.StringIO(text, newline=""))
        try:
            header = next(reader)
        except StopIteration:
            return 90
        if not header or len(header) != len(set(header)) or set(header) != _REQ_COLS:
            return 90
        col_idx = {name: idx for idx, name in enumerate(header)}
        file_row_count = 0
        for row_num, rec in enumerate(reader, start=1):
            if len(rec) != len(header):
                return 90
            file_row_count += 1
            if len(rows) + 1 > _MAX_ROWS:
                return 90
            ts_s = rec[col_idx["ts"]].strip()
            x_s = rec[col_idx["x"]].strip()
            y_s = rec[col_idx["y"]].strip()
            ent_s = rec[col_idx["entity_id"]].strip()
            dom_s = rec[col_idx["domain"]].strip()
            if not ts_s or not x_s or y_s not in {"0", "1"}:
                return 90
            if not ent_s or len(ent_s) > 128 or _has_ctrl_char(ent_s):
                return 90
            if not dom_s or len(dom_s) > 64 or _has_ctrl_char(dom_s):
                return 90
            try:
                ts_v = float(ts_s)
                x_v = float(x_s)
            except ValueError:
                return 90
            if not _hv2_math.isfinite(ts_v) or not _hv2_math.isfinite(x_v):
                return 90
            rows.append(
                {
                    "ts": ts_v,
                    "x": x_v,
                    "y": 1 if y_s == "1" else 0,
                    "entity_id": ent_s,
                    "domain": dom_s,
                    "rel_path": rel_posix,
                    "row_index": row_num,
                }
            )
        if file_row_count == 0:
            return 90
        input_files_meta.append(
            {
                "rel_path": rel_posix,
                "size_bytes": fsize,
                "row_count": file_row_count,
                "sha256": file_sha,
            }
        )

    # 2. Mandatory strict chronological split
    rows.sort(key=lambda r: (r["ts"], r["rel_path"], r["row_index"]))
    n_total = len(rows)
    split_idx = int(_hv2_math.floor(n_total * (1.0 - holdout_fraction)))
    if split_idx < min_train_rows or (n_total - split_idx) < min_holdout_rows:
        return 91
    train_rows = rows[:split_idx]
    holdout_rows = rows[split_idx:]

    # 3. Leakage diagnostics (temporal, exact entity identity, exact duplicates vs repeated obs)
    train_ts_max = max(r["ts"] for r in train_rows)
    holdout_ts_min = min(r["ts"] for r in holdout_rows)
    temporal_overlap = bool(train_ts_max >= holdout_ts_min)

    train_entities = {r["entity_id"] for r in train_rows}
    holdout_entities = {r["entity_id"] for r in holdout_rows}
    entity_overlap_count = len(train_entities & holdout_entities)

    train_exact = {(r["ts"], r["x"], r["y"], r["entity_id"], r["domain"]) for r in train_rows}
    holdout_exact = {(r["ts"], r["x"], r["y"], r["entity_id"], r["domain"]) for r in holdout_rows}
    exact_duplicate_row_count = len(train_exact & holdout_exact)

    train_obs_ts: dict[tuple, set[float]] = {}
    for r in train_rows:
        train_obs_ts.setdefault((r["x"], r["y"], r["entity_id"]), set()).add(r["ts"])
    repeated_obs_keys: set[tuple] = set()
    for r in holdout_rows:
        k = (r["x"], r["y"], r["entity_id"])
        if k in train_obs_ts and any(t != r["ts"] for t in train_obs_ts[k]):
            repeated_obs_keys.add(k)
    repeated_observation_key_count = len(repeated_obs_keys)

    split_leakage_detected = bool(
        temporal_overlap or (entity_overlap_count > 0) or (exact_duplicate_row_count > 0)
    )

    # 4. OOD & observed domain diagnostics (population ddof=0 std, separated domain/feature OOD)
    train_xs = [r["x"] for r in train_rows]
    train_min = min(train_xs)
    train_max = max(train_xs)
    train_mean = _hv2_math.fsum(train_xs) / len(train_xs)
    train_var = _hv2_math.fsum((xv - train_mean) ** 2 for xv in train_xs) / len(train_xs)
    train_std = _hv2_math.sqrt(train_var)

    train_domains = sorted({r["domain"] for r in train_rows})
    holdout_domains = sorted({r["domain"] for r in holdout_rows})
    unseen_holdout_domains = sorted(set(holdout_domains) - set(train_domains))
    domain_ood_detected = len(unseen_holdout_domains) > 0

    feature_ood_count = 0
    for r in holdout_rows:
        xv = r["x"]
        zero_var_shift = (train_std == 0.0) and (xv != train_mean)
        z_shift = (train_std > 0.0) and (abs(xv - train_mean) / train_std > ood_max_z_score)
        range_shift = (xv < (train_min - ood_range_margin)) or (xv > (train_max + ood_range_margin))
        if zero_var_shift or z_shift or range_shift:
            feature_ood_count += 1
    feature_ood_detected = feature_ood_count > 0
    out_of_distribution = bool(domain_ood_detected or feature_ood_detected)
    observed_domains = sorted({r["domain"] for r in rows})

    # 5. Pure-stdlib baseline (`chronological_threshold_prob_v2`) trained strictly on train_rows
    pos_xs = [r["x"] for r in train_rows if r["y"] == 1]
    neg_xs = [r["x"] for r in train_rows if r["y"] == 0]
    if not pos_xs or not neg_xs:
        return 92
    pos_mean = _hv2_math.fsum(pos_xs) / len(pos_xs)
    neg_mean = _hv2_math.fsum(neg_xs) / len(neg_xs)
    threshold = 0.5 * (pos_mean + neg_mean)
    direction = 1 if pos_mean >= neg_mean else -1

    high_train = [r for r in train_rows if direction * (r["x"] - threshold) >= 0.0]
    low_train = [r for r in train_rows if direction * (r["x"] - threshold) < 0.0]
    p_high = (sum(r["y"] for r in high_train) + 1.0) / (len(high_train) + 2.0)
    p_low = (sum(r["y"] for r in low_train) + 1.0) / (len(low_train) + 2.0)

    probs: list[float] = []
    preds: list[int] = []
    true_labels: list[int] = []
    for r in holdout_rows:
        pr = p_high if direction * (r["x"] - threshold) >= 0.0 else p_low
        probs.append(pr)
        preds.append(1 if pr >= 0.5 else 0)
        true_labels.append(r["y"])

    def _score(p_list: list[float], pred_list: list[int], y_list: list[int]) -> tuple[float, float, bool]:
        tp = sum(1 for pr, yy in zip(pred_list, y_list) if pr == 1 and yy == 1)
        fp = sum(1 for pr, yy in zip(pred_list, y_list) if pr == 1 and yy == 0)
        fn = sum(1 for pr, yy in zip(pred_list, y_list) if pr == 0 and yy == 1)
        denom = 2 * tp + fp + fn
        zero_denom = denom == 0
        f1_val = round((2.0 * tp) / denom, 6) if denom > 0 else 0.0
        brier_val = round(_hv2_math.fsum((pr - yy) ** 2 for pr, yy in zip(p_list, y_list)) / len(y_list), 6)
        return f1_val, brier_val, zero_denom

    holdout_f1, brier_score, f1_zero_denom = _score(probs, preds, true_labels)

    # 6. Mathematically rigorous negative controls (unbiased shuffle / guaranteed non-identity shift / null)
    m = len(true_labels)
    shuffle_attempt = None
    time_shift_applied = None

    if neg_mode == "shuffled_labels":
        if len(set(true_labels)) < 2:
            return 93
        chosen_labels = None
        for attempt in range(1, 17):
            arr = list(true_labels)
            for idx_i in range(m - 1, 0, -1):
                bound = idx_i + 1
                limit = (1 << 64) - ((1 << 64) % bound)
                counter = 0
                while True:
                    msg = f"w5.hv2.shuffle.v2:{seed}:{m}:{attempt}:{idx_i}:{counter}".encode("utf-8")
                    val64 = int.from_bytes(_hv2_hashlib.sha256(msg).digest()[:8], "big")
                    if val64 < limit:
                        idx_j = val64 % bound
                        break
                    counter += 1
                arr[idx_i], arr[idx_j] = arr[idx_j], arr[idx_i]
            if arr != true_labels:
                chosen_labels = arr
                shuffle_attempt = attempt
                break
        if chosen_labels is None:
            return 93
        neg_f1, neg_brier, neg_f1_zero_denom = _score(probs, preds, chosen_labels)
    elif neg_mode == "time_shifted":
        if len(set(true_labels)) < 2:
            return 93
        s0 = max(1, m // 2)
        chosen_labels = None
        for k_off in range(m - 1):
            cand_s = ((s0 - 1 + k_off) % (m - 1)) + 1
            shifted = [true_labels[(idx_i + cand_s) % m] for idx_i in range(m)]
            if shifted != true_labels:
                chosen_labels = shifted
                time_shift_applied = cand_s
                break
        if chosen_labels is None:
            return 93
        neg_f1, neg_brier, neg_f1_zero_denom = _score(probs, preds, chosen_labels)
    else:
        p_null = len(pos_xs) / len(train_rows)
        null_probs = [p_null] * m
        null_preds = [1 if p_null >= 0.5 else 0] * m
        neg_f1, neg_brier, neg_f1_zero_denom = _score(null_probs, null_preds, true_labels)

    # 7. Emit canonical `experiment_metrics_output.json` (factory.w5.experiment-metrics-output@1)
    metrics_list = sorted(
        [
            {"metric_id": primary_metric_id, "name": "holdout_f1", "unit": "ratio", "value": holdout_f1},
            {"metric_id": brier_metric_id, "name": "brier_score", "unit": "ratio", "value": brier_score},
        ],
        key=lambda item: item["metric_id"],
    )
    ctrl_list = sorted(
        [
            {
                "control_id": negative_control_id,
                "metric_id": primary_metric_id,
                "unit": "ratio",
                "observed_value": neg_f1,
            },
            {
                "control_id": negative_control_id,
                "metric_id": brier_metric_id,
                "unit": "ratio",
                "observed_value": neg_brier,
            },
        ],
        key=lambda item: (item["control_id"], item["metric_id"]),
    )
    exp_metrics_obj = {
        "contract": "factory.w5.experiment-metrics-output",
        "contract_version": 1,
        "metrics": metrics_list,
        "control_observations": ctrl_list,
        "holdout_count": m,
        "split_leakage_detected": split_leakage_detected,
        "out_of_distribution": out_of_distribution,
        "observed_domains": observed_domains,
        "causal_claim_type": "none",
        "claimed_epistemic_status": "observed",
    }
    exp_metrics_bytes = (
        _hv2_json.dumps(exp_metrics_obj, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")
    exp_metrics_sha256 = _hv2_hashlib.sha256(exp_metrics_bytes).hexdigest()

    input_files_manifest_sha256 = _hv2_hashlib.sha256(
        _hv2_json.dumps(input_files_meta, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()

    diagnostics_obj = {
        "contract": "factory.w5.handler-v2-evidence-diagnostics",
        "contract_version": 1,
        "handler": "scientific_center.chronological_holdout_eval_v2",
        "handler_version": "2.0.0",
        "split_algorithm": "chronological_holdout_v2",
        "numeric_protocol_version": "hv2_metrics_v2",
        "handler_source_sha256": handler_source_sha256,
        "worker_entrypoint_sha256": worker_entrypoint_sha256,
        "seed": seed,
        "input_files": input_files_meta,
        "input_files_manifest_sha256": input_files_manifest_sha256,
        "total_rows": n_total,
        "train_count": len(train_rows),
        "holdout_count": m,
        "train_pos_count": len(pos_xs),
        "train_neg_count": len(neg_xs),
        "leakage_diagnostics": {
            "train_ts_max": round(train_ts_max, 12),
            "holdout_ts_min": round(holdout_ts_min, 12),
            "temporal_overlap": temporal_overlap,
            "entity_overlap_count": entity_overlap_count,
            "exact_duplicate_row_count": exact_duplicate_row_count,
            "repeated_observation_key_count": repeated_observation_key_count,
            "split_leakage_detected": split_leakage_detected,
        },
        "ood_diagnostics": {
            "train_min": round(train_min, 12),
            "train_max": round(train_max, 12),
            "train_mean": round(train_mean, 12),
            "train_std_ddof0": round(train_std, 12),
            "ood_max_z_score": ood_max_z_score,
            "ood_range_margin": ood_range_margin,
            "train_domains": train_domains,
            "holdout_domains": holdout_domains,
            "unseen_holdout_domains": unseen_holdout_domains,
            "domain_ood_detected": domain_ood_detected,
            "feature_ood_count": feature_ood_count,
            "feature_ood_detected": feature_ood_detected,
            "out_of_distribution": out_of_distribution,
        },
        "observed_domains": observed_domains,
        "model_diagnostics": {
            "pos_mean": round(pos_mean, 12),
            "neg_mean": round(neg_mean, 12),
            "threshold": round(threshold, 12),
            "direction": direction,
            "p_high": round(p_high, 12),
            "p_low": round(p_low, 12),
            "holdout_f1": holdout_f1,
            "brier_score": brier_score,
            "f1_zero_denom": f1_zero_denom,
            "negative_control_mode": neg_mode,
            "shuffle_attempt": shuffle_attempt,
            "time_shift_applied": time_shift_applied,
            "negative_control_f1": neg_f1,
            "negative_control_brier": neg_brier,
            "neg_f1_zero_denom": neg_f1_zero_denom,
        },
        "experiment_metrics_output_sha256": exp_metrics_sha256,
    }
    diagnostics_bytes = (
        _hv2_json.dumps(diagnostics_obj, sort_keys=True, separators=(",", ":"), allow_nan=False) + "\n"
    ).encode("utf-8")

    # Atomic publication inside clean unique output directory
    tmp_m = output_dir / ".experiment_metrics_output.json.tmp"
    tmp_d = output_dir / ".evidence_diagnostics.json.tmp"
    tmp_m.write_bytes(exp_metrics_bytes)
    tmp_d.write_bytes(diagnostics_bytes)
    _hv2_os.replace(tmp_m, output_dir / "experiment_metrics_output.json")
    _hv2_os.replace(tmp_d, output_dir / "evidence_diagnostics.json")
    return 0
'''

# Independent hardcoded literal SHA-256 pin of CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE (UTF-8).
# NEVER self-computed at runtime: any change to the worker source MUST explicitly update this literal
# and increment HANDLER_V2_VERSION under separate security review.
PINNED_HANDLER_V2_SOURCE_SHA256: str = "b1e938dd7e8e6390f8f8a3c41935dbdb6a447a7694403a2a57796ab4fbc8a171"

# 40-char code_revision pinned to the sandboxed worker handler source ONLY.
# NOTE: Attests exclusively to CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE, NOT to the host post-verifier.
PINNED_HANDLER_V2_CODE_REVISION: str = PINNED_HANDLER_V2_SOURCE_SHA256[:40]


def verify_handler_v2_source_pin(
    *,
    worker_source: str | None = None,
    expected_pin_sha256: str | None = None,
) -> str:
    """Verify exact UTF-8 bytes of Handler v2 worker source against its independent literal SHA-256 pin."""
    src = CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE if worker_source is None else worker_source
    pin = PINNED_HANDLER_V2_SOURCE_SHA256 if expected_pin_sha256 is None else expected_pin_sha256
    if not isinstance(pin, str) or not _SHA256_LOWER_RE.fullmatch(pin):
        raise RuntimeError(f"pinned_worker_entrypoint_integrity_failure: invalid literal pin {pin!r}")
    actual = hashlib.sha256(src.encode("utf-8")).hexdigest()
    if actual != pin:
        raise RuntimeError(
            f"pinned_worker_entrypoint_integrity_failure: handler_v2 source sha256 {actual} != pinned {pin}"
        )
    return actual


# Enforce independent literal SHA-256 verification at module import time (B3).
verify_handler_v2_source_pin()


# ---------------------------------------------------------------------------
# 2. Additive ToolAllowlistRegistry Extending Frozen DEFAULT_TOOL_ALLOWLIST_REGISTRY
# ---------------------------------------------------------------------------

HANDLER_V2_TOOL_ALLOWLIST_ENTRY = ToolAllowlistEntry(
    tool_id=HANDLER_V2_TOOL_ID,
    version=HANDLER_V2_VERSION,
    code_revision=PINNED_HANDLER_V2_CODE_REVISION,
    status="ACTIVE",
    capabilities=(
        "chronological_holdout",
        "negative_control_eval",
        "leakage_diagnostics",
        "ood_diagnostics",
        "experiment_metrics_output_v1",
    ),
    parameter_schema={
        "type": "object",
        "additionalProperties": False,
        "required": [
            "holdout_fraction",
            "negative_control_mode",
            "primary_metric_id",
            "brier_metric_id",
            "negative_control_id",
        ],
        "properties": {
            "holdout_fraction": {"type": "number", "minimum": 0.05, "maximum": 0.50},
            "negative_control_mode": {
                "type": "string",
                "enum": ["shuffled_labels", "time_shifted", "null_baseline"],
            },
            "primary_metric_id": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,64}$"},
            "brier_metric_id": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,64}$"},
            "negative_control_id": {"type": "string", "pattern": "^[A-Za-z0-9._:-]{1,64}$"},
            "min_train_rows": {"type": "integer", "minimum": 4, "maximum": 100000},
            "min_holdout_rows": {"type": "integer", "minimum": 4, "maximum": 100000},
            "ood_max_z_score": {"type": "number", "minimum": 1.0, "maximum": 10.0},
            "ood_range_margin": {"type": "number", "minimum": 0.0, "maximum": 5.0},
        },
    },
    limits=ToolLimits(max_wall_seconds=300.0, max_memory_mb=512, max_cost_usd=0.0),
    deterministic=True,
)

W5_S3_HANDLER_V2_TOOL_REGISTRY = ToolAllowlistRegistry(
    entries=(*DEFAULT_TOOL_ALLOWLIST_REGISTRY.entries.values(), HANDLER_V2_TOOL_ALLOWLIST_ENTRY),
    registry_version="2.0.0",
)


# ---------------------------------------------------------------------------
# 3. Mandatory ExperimentSpec Input Profile & Pre-Declared Control Mode Check (B1 & B2)
# ---------------------------------------------------------------------------


def extract_predeclared_negative_control_mode(control_description: str) -> str:
    """Extract the single canonical `negative_control_mode=<mode>` token from `ExperimentSpec.controls[0].description`."""
    if not isinstance(control_description, str) or not control_description.strip():
        raise PermissionError("negative_control_mode_protocol_mismatch: empty control description")
    matches = _PREDECLARED_NEG_MODE_RE.findall(control_description)
    if len(matches) != 1:
        raise PermissionError(
            f"negative_control_mode_protocol_mismatch: expected exactly 1 pre-declared "
            f"`negative_control_mode=<mode>` token in control description, found {matches!r}"
        )
    return str(matches[0])


def validate_handler_v2_experiment_spec(
    *,
    research_task: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    tool_parameters: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate mandatory B1/B2 ExperimentSpec input profile for `scientific_center.chronological_holdout_eval_v2`.

    Enforces 1-to-1 compatibility with frozen W5-S4 `IndependentCritic` (CRITIC_CHK_03 & CHK_04)
    and verifies `tool_parameters['negative_control_mode']` matches the pre-declared token inside
    authoritative `ExperimentSpec.controls[0]['description']`.
    """
    if not isinstance(experiment_spec, Mapping) or not isinstance(tool_parameters, Mapping):
        raise PermissionError("handler_v2_profile_invalid: experiment_spec and tool_parameters must be mappings")
    if not isinstance(research_task, Mapping):
        raise PermissionError("handler_v2_profile_invalid: research_task must be a mapping")

    # Closed parameter check & finite numeric validation
    allowed_keys = set(HANDLER_V2_TOOL_ALLOWLIST_ENTRY.parameter_schema["properties"].keys())
    required_keys = set(HANDLER_V2_TOOL_ALLOWLIST_ENTRY.parameter_schema["required"])
    supplied_keys = set(tool_parameters.keys())
    extra_keys = sorted(supplied_keys - allowed_keys)
    missing_keys = sorted(required_keys - supplied_keys)
    if extra_keys or missing_keys:
        raise PermissionError(
            f"handler_v2_parameters_invalid: missing={missing_keys!r}, forbidden_extra={extra_keys!r}"
        )
    for num_k, (lo, hi) in (
        ("holdout_fraction", (0.05, 0.50)),
        ("ood_max_z_score", (1.0, 10.0)),
        ("ood_range_margin", (0.0, 5.0)),
    ):
        if num_k in tool_parameters:
            v = tool_parameters[num_k]
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(float(v)):
                raise PermissionError(f"handler_v2_parameters_invalid: {num_k} must be finite non-bool number")
            if float(v) < lo or float(v) > hi:
                raise PermissionError(f"handler_v2_parameters_invalid: {num_k}={v} outside [{lo}, {hi}]")
    for int_k in ("min_train_rows", "min_holdout_rows"):
        if int_k in tool_parameters:
            iv = tool_parameters[int_k]
            if isinstance(iv, bool) or not isinstance(iv, int) or iv < 4 or iv > 100000:
                raise PermissionError(f"handler_v2_parameters_invalid: {int_k}={iv!r} outside [4, 100000]")

    p_mid = str(tool_parameters["primary_metric_id"])
    b_mid = str(tool_parameters["brier_metric_id"])
    nc_id = str(tool_parameters["negative_control_id"])
    neg_mode = str(tool_parameters["negative_control_mode"])
    for tok_name, tok_val in (
        ("primary_metric_id", p_mid),
        ("brier_metric_id", b_mid),
        ("negative_control_id", nc_id),
    ):
        if not _ID_TOKEN_RE.fullmatch(tok_val):
            raise PermissionError(f"handler_v2_parameters_invalid: invalid {tok_name}={tok_val!r}")
    if p_mid == b_mid:
        raise PermissionError("handler_v2_parameters_invalid: primary_metric_id must differ from brier_metric_id")
    if neg_mode not in VALID_NEGATIVE_CONTROL_MODES:
        raise PermissionError(f"handler_v2_parameters_invalid: unsupported negative_control_mode={neg_mode!r}")

    # B1: Exact 2 metrics (`holdout_f1` primary + `brier_score` secondary)
    metrics = experiment_spec.get("metrics")
    if not isinstance(metrics, (list, tuple)) or len(metrics) != 2:
        raise PermissionError(
            f"handler_v2_profile_invalid: ExperimentSpec.metrics must declare exactly 2 metrics "
            f"(holdout_f1 primary, brier_score secondary), got {len(metrics) if isinstance(metrics, (list, tuple)) else None}"
        )
    by_name = {str(m.get("name")): m for m in metrics if isinstance(m, Mapping)}
    if set(by_name.keys()) != {"holdout_f1", "brier_score"}:
        raise PermissionError(
            f"handler_v2_profile_invalid: ExperimentSpec.metrics names must be exact "
            f"{{'holdout_f1', 'brier_score'}}, got {sorted(by_name.keys())!r}"
        )
    m_f1 = by_name["holdout_f1"]
    m_br = by_name["brier_score"]
    if m_f1.get("primary") is not True or m_f1.get("unit") != "ratio" or str(m_f1.get("metric_id")) != p_mid:
        raise PermissionError("handler_v2_profile_invalid: holdout_f1 metric must be primary=True, unit='ratio', matching primary_metric_id")
    if m_br.get("primary") is not False or m_br.get("unit") != "ratio" or str(m_br.get("metric_id")) != b_mid:
        raise PermissionError("handler_v2_profile_invalid: brier_score metric must be primary=False, unit='ratio', matching brier_metric_id")

    # ResearchTask.success_criteria must target only primary metric holdout_f1
    criteria = research_task.get("success_criteria")
    if not isinstance(criteria, (list, tuple)) or not criteria:
        raise PermissionError("handler_v2_profile_invalid: ResearchTask.success_criteria must be non-empty")
    for crit in criteria:
        if not isinstance(crit, Mapping) or str(crit.get("metric")) != "holdout_f1":
            raise PermissionError(
                f"handler_v2_profile_invalid: ResearchTask.success_criteria must target only primary metric 'holdout_f1', got {crit!r}"
            )

    # B1 + B2: Exact 1 control of kind negative_control with pre-declared negative_control_mode
    controls = experiment_spec.get("controls")
    if not isinstance(controls, (list, tuple)) or len(controls) != 1:
        raise PermissionError(
            f"handler_v2_profile_invalid: ExperimentSpec.controls must declare exactly 1 negative_control, "
            f"got {len(controls) if isinstance(controls, (list, tuple)) else None}"
        )
    ctrl = controls[0]
    if not isinstance(ctrl, Mapping) or ctrl.get("control_kind") != "negative_control":
        raise PermissionError("handler_v2_profile_invalid: ExperimentSpec.controls[0] must have control_kind='negative_control'")
    if str(ctrl.get("control_id")) != nc_id:
        raise PermissionError(
            f"handler_v2_profile_invalid: controls[0].control_id {ctrl.get('control_id')!r} != negative_control_id {nc_id!r}"
        )
    predeclared_mode = extract_predeclared_negative_control_mode(str(ctrl.get("description", "")))
    if predeclared_mode != neg_mode:
        raise PermissionError(
            f"negative_control_mode_protocol_mismatch: ExperimentSpec.controls[0] pre-declared "
            f"{predeclared_mode!r} != tool_parameters {neg_mode!r}"
        )

    return {
        "primary_metric_id": p_mid,
        "brier_metric_id": b_mid,
        "negative_control_id": nc_id,
        "negative_control_mode": predeclared_mode,
    }


# ---------------------------------------------------------------------------
# 4. Separate-Implementation Read-Only Host Post-Verifier (Section 6.3)
# ---------------------------------------------------------------------------

_DIAGNOSTICS_TOP_KEYS: frozenset[str] = frozenset(
    {
        "contract",
        "contract_version",
        "handler",
        "handler_version",
        "split_algorithm",
        "numeric_protocol_version",
        "handler_source_sha256",
        "worker_entrypoint_sha256",
        "seed",
        "input_files",
        "input_files_manifest_sha256",
        "total_rows",
        "train_count",
        "holdout_count",
        "train_pos_count",
        "train_neg_count",
        "leakage_diagnostics",
        "ood_diagnostics",
        "observed_domains",
        "model_diagnostics",
        "experiment_metrics_output_sha256",
    }
)


@dataclass(frozen=True)
class VerifiedHandlerV2DiagnosticsResult:
    """Read-only host post-verification confirmation (NOT a replacement for OS sandbox receipt)."""

    verified: bool
    execution_id: str
    handler_source_sha256: str
    worker_entrypoint_sha256: str
    experiment_metrics_output: Mapping[str, Any]
    evidence_diagnostics: Mapping[str, Any]
    host_verifier_scope: str = "independent_host_post_check_not_covered_by_worker_code_revision"


def _independent_recompute_from_input_artifacts(
    *,
    input_artifacts: Mapping[str, bytes],
    params: Mapping[str, Any],
    seed: int,
) -> dict[str, Any]:
    """Completely independent read-only recomputation of Handler v2 CSV ingestion, leakage, OOD & metrics.

    Does NOT share any implementation helper with `CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE`.
    """
    csv_items: list[tuple[str, bytes]] = []
    for raw_rel, blob in input_artifacts.items():
        if not isinstance(raw_rel, str) or not isinstance(blob, (bytes, bytearray)):
            raise PermissionError("hv2_verifier_invalid_input_artifact")
        norm = raw_rel.replace("\\", "/")
        parts = norm.split("/")
        if norm.startswith("/") or ".." in parts or "." in parts or len(parts) - 1 > MAX_DIR_DEPTH:
            raise PermissionError(f"hv2_verifier_forbidden_input_path: {raw_rel!r}")
        if norm.lower().endswith(".csv"):
            csv_items.append((norm, bytes(blob)))
    csv_items.sort(key=lambda pair: pair[0])
    if not csv_items or len(csv_items) > MAX_CSV_FILES:
        raise PermissionError("hv2_verifier_csv_file_count_invalid")

    total_sz = 0
    file_records: list[dict[str, Any]] = []
    all_rows: list[tuple[float, str, int, float, int, str, str]] = []

    for rel_path, blob in csv_items:
        sz = len(blob)
        if sz == 0 or sz > MAX_SINGLE_CSV_BYTES:
            raise PermissionError(f"hv2_verifier_csv_size_invalid: {rel_path!r}")
        total_sz += sz
        if total_sz > MAX_TOTAL_CSV_BYTES:
            raise PermissionError("hv2_verifier_csv_total_size_exceeded")
        if blob.startswith(b"\xef\xbb\xbf"):
            raise PermissionError(f"hv2_verifier_bom_forbidden: {rel_path!r}")
        try:
            txt = blob.decode("utf-8", errors="strict")
        except UnicodeDecodeError as exc:
            raise PermissionError(f"hv2_verifier_utf8_invalid: {rel_path!r}") from exc

        rdr = csv.reader(io.StringIO(txt, newline=""))
        hdr = next(rdr, None)
        if hdr is None or len(hdr) != len(set(hdr)) or set(hdr) != REQUIRED_CSV_COLUMNS:
            raise PermissionError(f"hv2_verifier_header_invalid: {rel_path!r}")
        idx_map = {col: pos for pos, col in enumerate(hdr)}
        rcount = 0
        for rno, cells in enumerate(rdr, start=1):
            if len(cells) != len(hdr):
                raise PermissionError(f"hv2_verifier_malformed_row: {rel_path!r}:{rno}")
            rcount += 1
            if len(all_rows) + 1 > MAX_TOTAL_ROWS:
                raise PermissionError("hv2_verifier_row_cap_exceeded")
            ts_str = cells[idx_map["ts"]].strip()
            x_str = cells[idx_map["x"]].strip()
            y_str = cells[idx_map["y"]].strip()
            ent = cells[idx_map["entity_id"]].strip()
            dom = cells[idx_map["domain"]].strip()
            if not ts_str or not x_str or y_str not in ("0", "1"):
                raise PermissionError(f"hv2_verifier_value_invalid: {rel_path!r}:{rno}")
            if not ent or len(ent) > 128 or any(ord(c) < 32 or ord(c) == 127 for c in ent):
                raise PermissionError(f"hv2_verifier_entity_invalid: {rel_path!r}:{rno}")
            if not dom or len(dom) > 64 or any(ord(c) < 32 or ord(c) == 127 for c in dom):
                raise PermissionError(f"hv2_verifier_domain_invalid: {rel_path!r}:{rno}")
            ts_num = float(ts_str)
            x_num = float(x_str)
            if not math.isfinite(ts_num) or not math.isfinite(x_num):
                raise PermissionError(f"hv2_verifier_nonfinite: {rel_path!r}:{rno}")
            all_rows.append((ts_num, rel_path, rno, x_num, int(y_str), ent, dom))
        if rcount == 0:
            raise PermissionError(f"hv2_verifier_empty_csv: {rel_path!r}")
        file_records.append(
            {
                "rel_path": rel_path,
                "size_bytes": sz,
                "row_count": rcount,
                "sha256": hashlib.sha256(blob).hexdigest(),
            }
        )

    all_rows.sort(key=lambda tup: (tup[0], tup[1], tup[2]))
    n_tot = len(all_rows)
    hf = float(params["holdout_fraction"])
    min_tr = int(params.get("min_train_rows", 4))
    min_ho = int(params.get("min_holdout_rows", 4))
    split_at = math.floor(n_tot * (1.0 - hf))
    if split_at < min_tr or (n_tot - split_at) < min_ho:
        raise PermissionError("hv2_verifier_insufficient_split_rows")
    tr_set = all_rows[:split_at]
    ho_set = all_rows[split_at:]

    tr_ts_max = max(t[0] for t in tr_set)
    ho_ts_min = min(t[0] for t in ho_set)
    temp_ov = tr_ts_max >= ho_ts_min
    ent_ov = len({t[5] for t in tr_set}.intersection({t[5] for t in ho_set}))
    exact_dups = len(
        {(t[0], t[3], t[4], t[5], t[6]) for t in tr_set}.intersection(
            {(t[0], t[3], t[4], t[5], t[6]) for t in ho_set}
        )
    )
    tr_key_ts: dict[tuple[float, int, str], set[float]] = {}
    for t in tr_set:
        tr_key_ts.setdefault((t[3], t[4], t[5]), set()).add(t[0])
    rep_obs = len(
        {
            (t[3], t[4], t[5])
            for t in ho_set
            if (t[3], t[4], t[5]) in tr_key_ts and any(ts_tr != t[0] for ts_tr in tr_key_ts[(t[3], t[4], t[5])])
        }
    )
    leak_flag = bool(temp_ov or ent_ov > 0 or exact_dups > 0)

    tr_x = [t[3] for t in tr_set]
    tr_min, tr_max = min(tr_x), max(tr_x)
    tr_mean = math.fsum(tr_x) / len(tr_x)
    tr_std = math.sqrt(math.fsum((v - tr_mean) ** 2 for v in tr_x) / len(tr_x))
    z_lim = float(params.get("ood_max_z_score", 3.5))
    r_margin = float(params.get("ood_range_margin", 0.25))
    tr_doms = sorted({t[6] for t in tr_set})
    ho_doms = sorted({t[6] for t in ho_set})
    unseen_doms = sorted(set(ho_doms) - set(tr_doms))
    dom_ood = bool(unseen_doms)
    feat_ood_cnt = 0
    for t in ho_set:
        xv = t[3]
        if (
            (tr_std == 0.0 and xv != tr_mean)
            or (tr_std > 0.0 and abs(xv - tr_mean) / tr_std > z_lim)
            or (xv < tr_min - r_margin)
            or (xv > tr_max + r_margin)
        ):
            feat_ood_cnt += 1
    feat_ood = feat_ood_cnt > 0
    ood_flag = bool(dom_ood or feat_ood)
    obs_doms = sorted({t[6] for t in all_rows})

    tr_pos_x = [t[3] for t in tr_set if t[4] == 1]
    tr_neg_x = [t[3] for t in tr_set if t[4] == 0]
    if not tr_pos_x or not tr_neg_x:
        raise PermissionError("hv2_verifier_single_class_train")
    pm = math.fsum(tr_pos_x) / len(tr_pos_x)
    nm = math.fsum(tr_neg_x) / len(tr_neg_x)
    thr = 0.5 * (pm + nm)
    direc = 1 if pm >= nm else -1

    hi_tr = [t for t in tr_set if direc * (t[3] - thr) >= 0.0]
    lo_tr = [t for t in tr_set if direc * (t[3] - thr) < 0.0]
    ph = (sum(t[4] for t in hi_tr) + 1.0) / (len(hi_tr) + 2.0)
    pl = (sum(t[4] for t in lo_tr) + 1.0) / (len(lo_tr) + 2.0)

    ho_probs = [ph if direc * (t[3] - thr) >= 0.0 else pl for t in ho_set]
    ho_preds = [1 if p >= 0.5 else 0 for p in ho_probs]
    ho_y = [t[4] for t in ho_set]

    def _calc_metrics(ps: list[float], ys_hat: list[int], ys_true: list[int]) -> tuple[float, float, bool]:
        tp = sum(1 for a, b in zip(ys_hat, ys_true) if a == 1 and b == 1)
        fp = sum(1 for a, b in zip(ys_hat, ys_true) if a == 1 and b == 0)
        fn = sum(1 for a, b in zip(ys_hat, ys_true) if a == 0 and b == 1)
        dn = 2 * tp + fp + fn
        f1 = round((2.0 * tp) / dn, 6) if dn > 0 else 0.0
        br = round(math.fsum((a - b) ** 2 for a, b in zip(ps, ys_true)) / len(ys_true), 6)
        return f1, br, dn == 0

    f1_main, br_main, f1_zd = _calc_metrics(ho_probs, ho_preds, ho_y)
    m_len = len(ho_y)
    nc_mode = str(params["negative_control_mode"])
    shuf_att: int | None = None
    tshift_app: int | None = None

    if nc_mode == "shuffled_labels":
        if len(set(ho_y)) < 2:
            raise PermissionError("hv2_verifier_constant_holdout_labels")
        perm: list[int] | None = None
        for att in range(1, 17):
            buf = list(ho_y)
            for ii in range(m_len - 1, 0, -1):
                bnd = ii + 1
                lim = (1 << 64) - ((1 << 64) % bnd)
                ctr = 0
                while True:
                    h = hashlib.sha256(f"w5.hv2.shuffle.v2:{seed}:{m_len}:{att}:{ii}:{ctr}".encode("utf-8")).digest()
                    u64 = int.from_bytes(h[:8], "big")
                    if u64 < lim:
                        jj = u64 % bnd
                        break
                    ctr += 1
                buf[ii], buf[jj] = buf[jj], buf[ii]
            if buf != ho_y:
                perm = buf
                shuf_att = att
                break
        if perm is None:
            raise PermissionError("hv2_verifier_shuffle_exhausted")
        f1_nc, br_nc, nc_zd = _calc_metrics(ho_probs, ho_preds, perm)
    elif nc_mode == "time_shifted":
        if len(set(ho_y)) < 2:
            raise PermissionError("hv2_verifier_constant_holdout_labels")
        s_init = max(1, m_len // 2)
        shifted_seq: list[int] | None = None
        for offset in range(m_len - 1):
            s_try = ((s_init - 1 + offset) % (m_len - 1)) + 1
            cand_seq = [ho_y[(ii + s_try) % m_len] for ii in range(m_len)]
            if cand_seq != ho_y:
                shifted_seq = cand_seq
                tshift_app = s_try
                break
        if shifted_seq is None:
            raise PermissionError("hv2_verifier_time_shift_degenerate")
        f1_nc, br_nc, nc_zd = _calc_metrics(ho_probs, ho_preds, shifted_seq)
    else:
        p0 = len(tr_pos_x) / len(tr_set)
        f1_nc, br_nc, nc_zd = _calc_metrics([p0] * m_len, [1 if p0 >= 0.5 else 0] * m_len, ho_y)

    manifest_sha = hashlib.sha256(
        json.dumps(file_records, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()

    return {
        "input_files": file_records,
        "input_files_manifest_sha256": manifest_sha,
        "total_rows": n_tot,
        "train_count": len(tr_set),
        "holdout_count": m_len,
        "train_pos_count": len(tr_pos_x),
        "train_neg_count": len(tr_neg_x),
        "leakage_diagnostics": {
            "train_ts_max": round(tr_ts_max, 12),
            "holdout_ts_min": round(ho_ts_min, 12),
            "temporal_overlap": temp_ov,
            "entity_overlap_count": ent_ov,
            "exact_duplicate_row_count": exact_dups,
            "repeated_observation_key_count": rep_obs,
            "split_leakage_detected": leak_flag,
        },
        "ood_diagnostics": {
            "train_min": round(tr_min, 12),
            "train_max": round(tr_max, 12),
            "train_mean": round(tr_mean, 12),
            "train_std_ddof0": round(tr_std, 12),
            "ood_max_z_score": z_lim,
            "ood_range_margin": r_margin,
            "train_domains": tr_doms,
            "holdout_domains": ho_doms,
            "unseen_holdout_domains": unseen_doms,
            "domain_ood_detected": dom_ood,
            "feature_ood_count": feat_ood_cnt,
            "feature_ood_detected": feat_ood,
            "out_of_distribution": ood_flag,
        },
        "observed_domains": obs_doms,
        "model_diagnostics": {
            "pos_mean": round(pm, 12),
            "neg_mean": round(nm, 12),
            "threshold": round(thr, 12),
            "direction": direc,
            "p_high": round(ph, 12),
            "p_low": round(pl, 12),
            "holdout_f1": f1_main,
            "brier_score": br_main,
            "f1_zero_denom": f1_zd,
            "negative_control_mode": nc_mode,
            "shuffle_attempt": shuf_att,
            "time_shift_applied": tshift_app,
            "negative_control_f1": f1_nc,
            "negative_control_brier": br_nc,
            "neg_f1_zero_denom": nc_zd,
        },
    }


def verify_handler_v2_evidence_diagnostics(
    *,
    research_task: Mapping[str, Any],
    experiment_spec: Mapping[str, Any],
    tool_parameters: Mapping[str, Any],
    execution_receipt: Mapping[str, Any],
    telemetry_envelope: Mapping[str, Any],
    input_artifacts: Mapping[str, bytes],
    output_artifacts: Mapping[str, bytes],
) -> VerifiedHandlerV2DiagnosticsResult:
    """Independent read-only host post-verifier for W5-S3 Handler v2 (Section 6.3).

    Verifies:
      1. Mandatory B1/B2 ExperimentSpec profile & pre-declared negative_control_mode.
      2. Full cryptographic linkage between actual input_artifacts/output_artifacts bytes,
         ExecutionReceipt v1 (`input_digest`, `output_digest`, `tool_identity`), and
         TelemetryEnvelope v1 (`input_digest`, `output_digest`, `execution_succeeded`).
      3. Unconditional independent literal SHA-256 pins for BOTH `handler_source_sha256`
         and OS-specific `worker_entrypoint_sha256` (distinct hardcoded digests; zero
         caller-supplied trust-anchor overrides).
      4. Separate-implementation recomputation of all CSV hashes, split, leakage, OOD,
         domains, baseline probabilities, F1/Brier, and negative controls.
    """
    from .w5_execution_auth import build_verified_artifact_bundle
    from .w5_independent_critic import validate_experiment_metrics_output
    from .w5_linux_sandbox import (
        PINNED_LINUX_WORKER_ENTRYPOINT_SHA256,
        _verify_linux_worker_entrypoint_bytes,
    )
    from .w5_windows_sandbox import (
        PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256,
        _verify_windows_worker_entrypoint_bytes,
    )

    verify_handler_v2_source_pin()
    _verify_linux_worker_entrypoint_bytes()
    _verify_windows_worker_entrypoint_bytes()
    profile = validate_handler_v2_experiment_spec(
        research_task=research_task,
        experiment_spec=experiment_spec,
        tool_parameters=tool_parameters,
    )

    # 1. Verify receipt & telemetry linkage to actual staged input/output artifact bytes
    if telemetry_envelope.get("execution_succeeded") is not True:
        raise PermissionError("hv2_verifier_execution_not_succeeded")
    if execution_receipt.get("exit_status") != 0:
        raise PermissionError(f"hv2_verifier_nonzero_exit_status: {execution_receipt.get('exit_status')!r}")
    if execution_receipt.get("execution_id") != telemetry_envelope.get("execution_id"):
        raise PermissionError("hv2_verifier_execution_id_mismatch")

    tool_id_obj = execution_receipt.get("tool_identity")
    if (
        not isinstance(tool_id_obj, Mapping)
        or tool_id_obj.get("tool_id") != HANDLER_V2_TOOL_ID
        or tool_id_obj.get("version") != HANDLER_V2_VERSION
        or tool_id_obj.get("code_revision") != PINNED_HANDLER_V2_CODE_REVISION
    ):
        raise PermissionError(f"hv2_verifier_tool_identity_mismatch: {tool_id_obj!r}")

    recomputed_bundle = build_verified_artifact_bundle(
        input_artifacts=input_artifacts,
        output_artifacts=output_artifacts,
    )
    if (
        recomputed_bundle.input_digest != execution_receipt.get("input_digest")
        or recomputed_bundle.input_digest != telemetry_envelope.get("input_digest")
    ):
        raise PermissionError("hv2_verifier_input_digest_mismatch")
    if (
        recomputed_bundle.output_digest != execution_receipt.get("output_digest")
        or recomputed_bundle.output_digest != telemetry_envelope.get("output_digest")
    ):
        raise PermissionError("hv2_verifier_output_digest_mismatch")

    # 2. Verify both required output files exist and cross-bind via SHA-256
    if "experiment_metrics_output.json" not in output_artifacts:
        raise PermissionError("hv2_verifier_missing_experiment_metrics_output")
    if "evidence_diagnostics.json" not in output_artifacts:
        raise PermissionError("hv2_verifier_missing_evidence_diagnostics")

    raw_metrics_bytes = output_artifacts["experiment_metrics_output.json"]
    raw_diag_bytes = output_artifacts["evidence_diagnostics.json"]
    actual_metrics_sha = hashlib.sha256(raw_metrics_bytes).hexdigest()

    try:
        parsed_metrics = validate_experiment_metrics_output(parse_strict_json(raw_metrics_bytes))
        parsed_diag = parse_strict_json(raw_diag_bytes)
    except Exception as exc:
        raise PermissionError(f"hv2_verifier_output_schema_invalid: {exc}") from exc

    if not isinstance(parsed_diag, Mapping) or set(parsed_diag.keys()) != _DIAGNOSTICS_TOP_KEYS:
        raise PermissionError("hv2_verifier_diagnostics_keys_invalid")
    if (
        parsed_diag["contract"] != "factory.w5.handler-v2-evidence-diagnostics"
        or parsed_diag["contract_version"] != 1
        or parsed_diag["handler"] != HANDLER_V2_TOOL_ID
        or parsed_diag["handler_version"] != HANDLER_V2_VERSION
        or parsed_diag["split_algorithm"] != HANDLER_V2_SPLIT_ALGORITHM
        or parsed_diag["numeric_protocol_version"] != HANDLER_V2_NUMERIC_PROTOCOL_VERSION
    ):
        raise PermissionError("hv2_verifier_diagnostics_header_mismatch")
    if parsed_diag["experiment_metrics_output_sha256"] != actual_metrics_sha:
        raise PermissionError("hv2_verifier_metrics_output_sha256_mismatch")

    # 3. Verify unconditional independent literal source & OS-specific entrypoint pins
    if parsed_diag["handler_source_sha256"] != PINNED_HANDLER_V2_SOURCE_SHA256:
        raise PermissionError("hv2_verifier_handler_source_pin_mismatch")
    env_manifest = execution_receipt.get("environment_manifest")
    exec_os = str(env_manifest.get("os", "")).lower() if isinstance(env_manifest, Mapping) else ""
    if exec_os == "linux":
        exp_ep_pin = PINNED_LINUX_WORKER_ENTRYPOINT_SHA256
    elif exec_os == "windows":
        exp_ep_pin = PINNED_WINDOWS_WORKER_ENTRYPOINT_SHA256
    else:
        raise PermissionError(f"hv2_verifier_unknown_execution_os: {exec_os!r}")
    if parsed_diag["worker_entrypoint_sha256"] != exp_ep_pin:
        raise PermissionError(
            f"hv2_verifier_worker_entrypoint_pin_mismatch: {parsed_diag['worker_entrypoint_sha256']!r} != {exp_ep_pin!r}"
        )

    seed = int(experiment_spec["seed"])
    if parsed_diag["seed"] != seed:
        raise PermissionError("hv2_verifier_seed_mismatch")

    # 4. Separate-implementation recomputation from raw input_artifacts bytes
    recomp = _independent_recompute_from_input_artifacts(
        input_artifacts=input_artifacts,
        params=tool_parameters,
        seed=seed,
    )
    for field_name in (
        "input_files",
        "input_files_manifest_sha256",
        "total_rows",
        "train_count",
        "holdout_count",
        "train_pos_count",
        "train_neg_count",
        "leakage_diagnostics",
        "ood_diagnostics",
        "observed_domains",
        "model_diagnostics",
    ):
        if parsed_diag[field_name] != recomp[field_name]:
            raise PermissionError(
                f"hv2_verifier_recomputation_mismatch on {field_name}: "
                f"observed={parsed_diag[field_name]!r} != expected={recomp[field_name]!r}"
            )

    # 5. Cross-check experiment_metrics_output.json against independently recomputed values & epistemic invariant
    if parsed_metrics["causal_claim_type"] != "none" or parsed_metrics["claimed_epistemic_status"] != "observed":
        raise PermissionError("hv2_verifier_epistemic_or_causal_invariant_violated")
    expected_metrics_list = sorted(
        [
            {
                "metric_id": profile["primary_metric_id"],
                "name": "holdout_f1",
                "unit": "ratio",
                "value": recomp["model_diagnostics"]["holdout_f1"],
            },
            {
                "metric_id": profile["brier_metric_id"],
                "name": "brier_score",
                "unit": "ratio",
                "value": recomp["model_diagnostics"]["brier_score"],
            },
        ],
        key=lambda item: item["metric_id"],
    )
    expected_ctrl_list = sorted(
        [
            {
                "control_id": profile["negative_control_id"],
                "metric_id": profile["primary_metric_id"],
                "unit": "ratio",
                "observed_value": recomp["model_diagnostics"]["negative_control_f1"],
            },
            {
                "control_id": profile["negative_control_id"],
                "metric_id": profile["brier_metric_id"],
                "unit": "ratio",
                "observed_value": recomp["model_diagnostics"]["negative_control_brier"],
            },
        ],
        key=lambda item: (item["control_id"], item["metric_id"]),
    )
    if (
        parsed_metrics["metrics"] != expected_metrics_list
        or parsed_metrics["control_observations"] != expected_ctrl_list
        or parsed_metrics["holdout_count"] != recomp["holdout_count"]
        or parsed_metrics["split_leakage_detected"] != recomp["leakage_diagnostics"]["split_leakage_detected"]
        or parsed_metrics["out_of_distribution"] != recomp["ood_diagnostics"]["out_of_distribution"]
        or parsed_metrics["observed_domains"] != recomp["observed_domains"]
    ):
        raise PermissionError("hv2_verifier_metrics_output_recomputation_mismatch")

    return VerifiedHandlerV2DiagnosticsResult(
        verified=True,
        execution_id=str(execution_receipt["execution_id"]),
        handler_source_sha256=PINNED_HANDLER_V2_SOURCE_SHA256,
        worker_entrypoint_sha256=exp_ep_pin,
        experiment_metrics_output=parsed_metrics,
        evidence_diagnostics=dict(parsed_diag),
    )


# ---------------------------------------------------------------------------
# 5. Live 16-Unique-Node Conformance Matrix (`HV2-01`–`HV2-16`)
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _verify_strict_zero_exemption_worktree_clean(repo_root: Path) -> str:
    """Zero-exemption clean-worktree verification (`--untracked-files=all --ignored`)."""
    from .w5_execution_supervisor import verify_git_worktree_clean

    head_sha = verify_git_worktree_clean(repo_root)
    proc = subprocess.run(
        ["git", "-C", str(repo_root), "status", "--porcelain=v1", "--untracked-files=all", "--ignored"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if proc.returncode != 0:
        raise ValueError(f"git_worktree_status_failed: {proc.stderr.strip() or proc.stdout.strip()}")
    dirty_lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
    if dirty_lines:
        raise ValueError(f"git_worktree_dirty: uncommitted, untracked, or ignored paths present: {dirty_lines[:10]!r}")
    return head_sha


@dataclass(frozen=True)
class HV2ConformanceRecord:
    """Single Section 9 criterion record for the W5-S3 Handler v2 16-node matrix."""

    criterion_id: str
    group: str
    scenario: str
    observed_outcome: str
    evidence_artifact: str
    evidence_sha256: str
    platform: str
    passed: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "criterion_id": self.criterion_id,
            "group": self.group,
            "scenario": self.scenario,
            "observed_outcome": self.observed_outcome,
            "evidence_artifact": self.evidence_artifact,
            "evidence_sha256": self.evidence_sha256,
            "platform": self.platform,
            "passed": self.passed,
        }


def build_default_hv2_criterion_specs(platform_name: str | None = None) -> tuple[dict[str, str], ...]:
    """Return canonical 1-to-1 Section 9 mapping for all 16 Handler v2 criteria (`HV2-01`–`HV2-16`)."""
    _ = platform_name
    base = "tests/test_w5_s3_handler_v2_e2e.py::TestW5S3HandlerV2Conformance."
    specs = (
        {
            "criterion_id": "HV2-01",
            "group": "Contract & Profile",
            "scenario": "Closed tool_parameters schema, forbidden verdict/epistemic/causal overrides, B1 ExperimentSpec profile, B2 pre-declared negative_control_mode, and authorization path parity",
            "evidence_artifact": base + "test_hv2_01_contract_profile_predeclared_mode_and_auth_parity",
        },
        {
            "criterion_id": "HV2-02",
            "group": "Determinism",
            "scenario": "Repeated runs on identical staged corpus produce bit-identical experiment_metrics_output.json, evidence_diagnostics.json, and handler_source_sha256",
            "evidence_artifact": base + "test_hv2_02_determinism_and_cross_os_golden_parity",
        },
        {
            "criterion_id": "HV2-03",
            "group": "Split & Leakage",
            "scenario": "Chronological split isolation + temporal overlap, exact entity overlap (no case-folding), exact duplicate row, and separated repeated observation key",
            "evidence_artifact": base + "test_hv2_03_split_leakage_temporal_entity_duplicates_and_repeated_obs",
        },
        {
            "criterion_id": "HV2-04",
            "group": "OOD & Domains",
            "scenario": "In-distribution pass + unseen holdout domain, z-score shift, zero-variance train shift, raw-unit range margin, and out-of-scope ResearchTask.domains",
            "evidence_artifact": base + "test_hv2_04_ood_domain_feature_zero_variance_range_and_scope",
        },
        {
            "criterion_id": "HV2-05",
            "group": "Multi-File CSV",
            "scenario": "Lexicographical multi-file ingestion + duplicate headers, mismatched schemas, malformed rows, BOM/UTF-8, symlinks, path traversal, empty file, and resource caps",
            "evidence_artifact": base + "test_hv2_05_multifile_csv_ordering_security_and_malformed_fail_closed",
        },
        {
            "criterion_id": "HV2-06",
            "group": "Metrics & Controls",
            "scenario": "Pure-stdlib chronological_threshold_prob_v2 (Laplace probabilities, F1/Brier, single-class Exit 92) + unbiased rejection-sampling shuffle, non-identity time_shifted, null_baseline, and normative test vectors",
            "evidence_artifact": base + "test_hv2_06_metrics_baseline_and_negative_control_reference_vectors",
        },
        {
            "criterion_id": "HV2-07",
            "group": "Linux Live OS Isolation",
            "scenario": "Live bubblewrap isolation verification on Linux (network disabled, ro dataset, no repo access, empty env, tmpfs quota); static guard only on non-Linux hosts",
            "evidence_artifact": base + "test_hv2_07_linux_bubblewrap_isolation_and_guard",
        },
        {
            "criterion_id": "HV2-08",
            "group": "Windows Live OS Isolation",
            "scenario": "Live AppContainer + Win32 Job Object isolation verification on Windows (zero internet, scoped ACLs, no repo access, output quota); static guard only on non-Windows hosts",
            "evidence_artifact": base + "test_hv2_08_windows_appcontainer_isolation_and_guard",
        },
        {
            "criterion_id": "HV2-09",
            "group": "Independent Source Pins",
            "scenario": "Independent literal PINNED_HANDLER_V2_SOURCE_SHA256 & PINNED_<OS>_WORKER_ENTRYPOINT_SHA256 pre-launch tamper rejection and ExecutionReceipt v1 code_revision binding",
            "evidence_artifact": base + "test_hv2_09_independent_literal_source_and_entrypoint_pins",
        },
        {
            "criterion_id": "HV2-10",
            "group": "Artifact Integrity",
            "scenario": "Clean unique output dir, atomic publication, experiment_metrics_output_sha256 cross-binding, missing/partial output failure, and output quota enforcement",
            "evidence_artifact": base + "test_hv2_10_artifact_integrity_atomicity_and_output_quotas",
        },
        {
            "criterion_id": "HV2-11",
            "group": "Independent Verifier",
            "scenario": "Separate-implementation read-only verify_handler_v2_evidence_diagnostics() passes on real outputs and fails closed on single-field tamper of metrics, diagnostics, hashes, or pins",
            "evidence_artifact": base + "test_hv2_11_independent_host_verifier_and_tamper_detection",
        },
        {
            "criterion_id": "HV2-12",
            "group": "Receipt Continuity",
            "scenario": "Positive single-receipt linkage + negative continuity breaks (substituted receipt R2, altered output_digest, swapped metrics, mismatched isolated_trial_receipt_digest)",
            "evidence_artifact": base + "test_hv2_12_single_receipt_continuity_and_substitution_rejection",
        },
        {
            "criterion_id": "HV2-13",
            "group": "Fail-Closed Propagation",
            "scenario": "S3 non-zero exit, leakage FAIL, OOD ABSTAIN, and negative-control failure propagate fail-closed through S4 -> S5 with zero staging/UPKB/Promotion writes",
            "evidence_artifact": base + "test_hv2_13_fail_closed_propagation_blocks_publication_and_promotion",
        },
        {
            "criterion_id": "HV2-14",
            "group": "Regression & Freeze",
            "scenario": "Legacy v1 chronological_holdout_eval (1.0.0) still forces honest ABSTAIN, DEFAULT_TOOL_ALLOWLIST_REGISTRY unchanged, PipelineConfig.evidence_mode='v1' untouched, validate_upkb.py PASS",
            "evidence_artifact": base + "test_hv2_14_v1_regression_and_frozen_boundaries",
        },
        {
            "criterion_id": "HV2-15",
            "group": "Single-Receipt Real E2E",
            "scenario": "Zero synthetic evidence: live real OS sandbox (Linux bubblewrap / Windows AppContainer) -> ONE ExecutionReceipt v1 -> verifier -> S4-A (all 7 checks PASS) -> S4-B (VERIFIED_PROPOSAL) -> S5-A (T10) -> S5-B (T11 real 0001-0006 DB) -> S5-C (Promotion + Rollback)",
            "evidence_artifact": base + "test_hv2_15_live_single_receipt_real_os_sandbox_e2e_to_promotion_rollback",
        },
        {
            "criterion_id": "HV2-16",
            "group": "Live Matrix Governance",
            "scenario": "Zero-exemption clean-worktree enforcement (rejecting tracked edits, untracked files, .pyc, and .gitignore-hidden files), canonical node redirection rejection, and report integrity",
            "evidence_artifact": base + "test_hv2_16_conformance_matrix_governance_and_zero_exemption_clean_worktree",
        },
    )
    ids = {s["criterion_id"] for s in specs}
    arts = {s["evidence_artifact"] for s in specs}
    if len(specs) != 16 or ids != ALL_16_HV2_CRITERIA or len(arts) != 16:
        raise RuntimeError("canonical_hv2_matrix_invariant_broken")
    return specs


def execute_w5_s3_handler_v2_conformance_matrix(
    *,
    repo_root: Path | str,
    generated_at: str | None = None,
    git_revision: str | None = None,
    platform: str | None = None,
    criterion_specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] | None = None,
) -> dict[str, Any]:
    """Execute all 16 Handler v2 criteria (`HV2-01`–`HV2-16`) live from committed Git `HEAD` blobs."""
    from .w5_execution_supervisor import (
        _export_git_head_tar_bytes,
        _run_unittest_node_live,
        verify_evidence_artifact,
    )

    verify_handler_v2_source_pin()
    root = Path(repo_root).resolve()
    plat = (platform or ("windows" if sys.platform == "win32" else sys.platform)).strip()
    ts = generated_at.strip() if isinstance(generated_at, str) and generated_at.strip() else _utc_now_iso()

    actual_head = _verify_strict_zero_exemption_worktree_clean(root)
    if git_revision is not None:
        if not isinstance(git_revision, str) or not _GIT_SHA40_RE.fullmatch(git_revision.strip()):
            raise ValueError(f"git_revision must be a 40-char lowercase hex SHA, got {git_revision!r}")
        if git_revision.strip() != actual_head:
            raise ValueError(
                f"git_revision_mismatch: supplied git_revision {git_revision.strip()!r} != actual HEAD {actual_head!r}"
            )
    rev = actual_head

    canonical_specs = build_default_hv2_criterion_specs(plat)
    canonical_map = {str(s["criterion_id"]): str(s["evidence_artifact"]) for s in canonical_specs}
    if criterion_specs is not None:
        supplied_map: dict[str, str] = {}
        for item in criterion_specs:
            cid = str(item.get("criterion_id", "")).strip()
            art = str(item.get("evidence_artifact", "")).strip()
            if cid in supplied_map:
                raise ValueError(f"non_canonical_conformance_matrix: duplicate criterion_id {cid!r}")
            supplied_map[cid] = art
        if set(supplied_map.keys()) != ALL_16_HV2_CRITERIA:
            missing = sorted(ALL_16_HV2_CRITERIA - set(supplied_map.keys()))
            extra = sorted(set(supplied_map.keys()) - ALL_16_HV2_CRITERIA)
            raise ValueError(f"non_canonical_conformance_matrix: missing={missing!r}, extra={extra!r}")
        for cid, expected_art in canonical_map.items():
            if supplied_map[cid] != expected_art:
                raise ValueError(
                    f"non_canonical_conformance_matrix: criterion {cid!r} redirected to {supplied_map[cid]!r}, "
                    f"expected canonical {expected_art!r}"
                )
        specs: tuple[Mapping[str, str], ...] | list[Mapping[str, str]] = criterion_specs
    else:
        specs = canonical_specs

    head_tar_bytes = _export_git_head_tar_bytes(root, rev)
    node_cache: dict[str, tuple[bool, str, str]] = {}
    records: list[HV2ConformanceRecord] = []
    for spec in specs:
        art = str(spec["evidence_artifact"])
        if art not in node_cache:
            file_sha = verify_evidence_artifact(art, repo_root=root, verify_git_blob=True)
            ok, outcome = _run_unittest_node_live(
                art,
                repo_root=root,
                head_sha=rev,
                git_archive_tar_bytes=head_tar_bytes,
            )
            node_cache[art] = (ok, outcome, file_sha)
        ok, outcome, file_sha = node_cache[art]
        records.append(
            HV2ConformanceRecord(
                criterion_id=str(spec["criterion_id"]),
                group=str(spec["group"]),
                scenario=str(spec["scenario"]),
                observed_outcome=outcome,
                evidence_artifact=art,
                evidence_sha256=file_sha,
                platform=plat,
                passed=ok,
            )
        )

    post_head = _verify_strict_zero_exemption_worktree_clean(root)
    if post_head != rev:
        raise ValueError(f"git_head_changed_during_execution: started at {rev}, finished at {post_head}")

    serialized = sorted((r.to_dict() for r in records), key=lambda r: r["criterion_id"])
    passed_count = sum(1 for r in serialized if r["passed"])
    is_linux = plat == "linux"
    is_windows = plat == "windows"
    body: dict[str, Any] = {
        "contract": "factory.w5.s3-handler-v2-conformance-report",
        "contract_version": 1,
        "generated_at": ts,
        "git_revision": rev,
        "platform": plat,
        "trust_tier": "ci_same_host_supervisor",
        "handler_source_sha256": PINNED_HANDLER_V2_SOURCE_SHA256,
        "handler_code_revision_scope": "sandboxed_worker_handler_source_only_not_host_verifier",
        "live_linux_isolation_verified": bool(is_linux and any(r["criterion_id"] == "HV2-07" and r["passed"] for r in serialized)),
        "live_windows_isolation_verified": bool(is_windows and any(r["criterion_id"] == "HV2-08" and r["passed"] for r in serialized)),
        "single_receipt_real_e2e_verified": bool(any(r["criterion_id"] == "HV2-15" and r["passed"] for r in serialized)),
        "strict_worktree_clean_verified": True,
        "total_criteria": len(serialized),
        "unique_test_nodes": len(node_cache),
        "passed_criteria": passed_count,
        "failed_criteria": len(serialized) - passed_count,
        "evidence_verified": True,
        "live_execution_verified": True,
        "all_passed": passed_count == 16 and len(serialized) == 16 and len(node_cache) == 16,
        "external_anti_rollback": False,
        "records": serialized,
    }
    report = dict(body)
    report["report_digest"] = jcs_sha256(body)
    return report


__all__ = [
    "ALL_16_HV2_CRITERIA",
    "CHRONOLOGICAL_HOLDOUT_EVAL_V2_WORKER_SOURCE",
    "HANDLER_V2_NUMERIC_PROTOCOL_VERSION",
    "HANDLER_V2_SPLIT_ALGORITHM",
    "HANDLER_V2_TOOL_ALLOWLIST_ENTRY",
    "HANDLER_V2_TOOL_ID",
    "HANDLER_V2_VERSION",
    "HV2ConformanceRecord",
    "MAX_CSV_FILES",
    "MAX_DIR_DEPTH",
    "MAX_SINGLE_CSV_BYTES",
    "MAX_TOTAL_CSV_BYTES",
    "MAX_TOTAL_ROWS",
    "PINNED_HANDLER_V2_CODE_REVISION",
    "PINNED_HANDLER_V2_SOURCE_SHA256",
    "REQUIRED_CSV_COLUMNS",
    "VALID_NEGATIVE_CONTROL_MODES",
    "VerifiedHandlerV2DiagnosticsResult",
    "W5_S3_HANDLER_V2_TOOL_REGISTRY",
    "build_default_hv2_criterion_specs",
    "execute_w5_s3_handler_v2_conformance_matrix",
    "extract_predeclared_negative_control_mode",
    "validate_handler_v2_experiment_spec",
    "verify_handler_v2_evidence_diagnostics",
    "verify_handler_v2_source_pin",
]
