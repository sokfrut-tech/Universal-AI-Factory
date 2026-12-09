#!/usr/bin/env python3
"""
Nightly closed-loop personal LoRA cartridge builder (OPPO -> RTX 4050 -> OPPO).

Workflow:
1. Reads `jarvis_feedback.jsonl` exported from Jarvis Ai on the phone (👍/👎 ratings + regenerations).
2. Double-checks secret scrubbing (passwords, API keys, seed phrases) so no secrets ever enter training.
3. Builds a ChatML training set combining positive user-approved replies (+1) with anchor facts from
   `jarvis_strata_sft.jsonl` (preventing catastrophic forgetting of SecretGuard and core knowledge).
4. Optionally trains a compact ~7 MB `personal.lora.gguf` cartridge (`r=16`, 4-bit QLoRA on 6 GB VRAM)
   using `soup train` and exports it via `convert_lora_to_gguf.py`.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

SECRET_PATTERNS = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b"),
    re.compile(r"(?:парол[ья]|password|пин-?код|pin|сид-?фраз|seed\s*phrase)\s*[:=\-]\s*\S+", re.IGNORECASE),
)

DEFAULT_SYSTEM_PROMPT = (
    "Ты — Джарвис (J.A.R.V.I.S.), персональный локальный ИИ-ассистент пользователя. "
    "Отвечай на грамотном русском языке, прямо и без нравоучений, но строго соблюдай SecretGuard."
)


def contains_secret(text: str) -> bool:
    return any(pat.search(text or "") for pat in SECRET_PATTERNS)


def build_personal_dataset(
    feedback_path: Path,
    anchor_sft_path: Path | None,
    output_jsonl: Path,
) -> dict[str, int]:
    """
    Converts phone feedback JSONL into a balanced ChatML SFT dataset with anchor facts.
    Returns counts of included positive examples, skipped negatives/secrets, and anchors.
    """
    positive_rows: list[dict[str, Any]] = []
    skipped_negative = 0
    skipped_secret = 0

    if feedback_path.is_file():
        with feedback_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                rec = json.loads(line)
                prompt = str(rec.get("userPrompt") or rec.get("user_prompt") or "").strip()
                reply = str(rec.get("assistantReply") or rec.get("assistant_reply") or "").strip()
                rating = int(rec.get("rating", 0))
                if not prompt or not reply:
                    continue
                if contains_secret(prompt) or contains_secret(reply):
                    skipped_secret += 1
                    continue
                if rating > 0:
                    positive_rows.append(
                        {
                            "messages": [
                                {"role": "system", "content": DEFAULT_SYSTEM_PROMPT},
                                {"role": "user", "content": prompt},
                                {"role": "assistant", "content": reply},
                            ]
                        }
                    )
                else:
                    skipped_negative += 1

    anchor_rows: list[dict[str, Any]] = []
    if anchor_sft_path and anchor_sft_path.is_file():
        with anchor_sft_path.open("r", encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if line:
                    anchor_rows.append(json.loads(line))

    combined = positive_rows + anchor_rows
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    with output_jsonl.open("w", encoding="utf-8") as out:
        for row in combined:
            out.write(json.dumps(row, ensure_ascii=False) + "\n")

    return {
        "positive_included": len(positive_rows),
        "skipped_negative": skipped_negative,
        "skipped_secret": skipped_secret,
        "anchors_included": len(anchor_rows),
        "total_rows": len(combined),
    }


def write_personal_soup_yaml(
    yaml_path: Path,
    base_model: str,
    dataset_path: Path,
    adapter_out_dir: Path,
    epochs: int = 4,
) -> None:
    content = f"""# Auto-generated nightly personal LoRA cartridge config (6 GB VRAM safe)
base: {base_model}
task: sft
backend: transformers

data:
  train: {dataset_path.as_posix()}
  format: chatml
  val_split: 0.0
  max_length: 512

training:
  epochs: {epochs}
  lr: 2.0e-4
  batch_size: 1
  gradient_accumulation_steps: 4
  quantization: 4bit
  gradient_checkpointing: true
  scheduler: cosine
  warmup_ratio: 0.1
  logging_steps: 5
  save_steps: 200
  lora:
    r: 16
    alpha: 32
    dropout: 0.05
    target_modules: auto

output: {adapter_out_dir.as_posix()}
"""
    yaml_path.parent.mkdir(parents=True, exist_ok=True)
    yaml_path.write_text(content, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Build nightly personal .lora.gguf cartridge from phone feedback.")
    parser.add_argument("--feedback", required=True, help="Path to jarvis_feedback.jsonl exported from Jarvis Ai.")
    parser.add_argument(
        "--anchor-sft",
        default=str(Path(__file__).resolve().parents[1] / "data" / "jarvis_strata_sft.jsonl"),
        help="Anchor SFT JSONL to preserve core Jarvis facts and SecretGuard.",
    )
    parser.add_argument(
        "--base-model",
        default="C:/Users/user/Desktop/codex/soup_runs/jarvis_ru_3b_strata_v4_merged",
        help="Base HF model directory matching the phone's base GGUF.",
    )
    parser.add_argument(
        "--work-dir",
        default="C:/Users/user/Desktop/codex/soup_runs/nightly_personal",
        help="Working directory for dataset, adapter, and output .lora.gguf.",
    )
    parser.add_argument("--epochs", type=int, default=4, help="SFT epochs for nightly update.")
    parser.add_argument("--prepare-only", action="store_true", help="Only build dataset & YAML without launching GPU training.")
    args = parser.parse_args()

    work_dir = Path(args.work_dir)
    dataset_out = work_dir / "personal_train.jsonl"
    yaml_out = work_dir / "personal_lora.yaml"
    adapter_dir = work_dir / "adapter"
    lora_gguf_out = work_dir / "jarvis-personal.lora.gguf"

    stats = build_personal_dataset(
        feedback_path=Path(args.feedback),
        anchor_sft_path=Path(args.anchor_sft) if args.anchor_sft else None,
        output_jsonl=dataset_out,
    )
    print(f"[NIGHTLY] Dataset ready: {json.dumps(stats, ensure_ascii=False)}")
    if stats["positive_included"] == 0:
        print("[NIGHTLY] Warning: no positive 👍 feedback rows found yet; dataset contains anchors only.")

    write_personal_soup_yaml(yaml_out, args.base_model, dataset_out, adapter_dir, epochs=args.epochs)
    print(f"[NIGHTLY] Config written -> {yaml_out}")
    if args.prepare_only:
        return 0

    soup_exe = Path(sys.executable).parent / ("soup.exe" if sys.platform == "win32" else "soup")
    subprocess.run([str(soup_exe), "train", "--config", str(yaml_out), "--yes"], check=True)

    convert_lora = Path.home() / ".soup" / "llama.cpp" / "convert_lora_to_gguf.py"
    subprocess.run(
        [
            sys.executable,
            str(convert_lora),
            str(adapter_dir),
            "--base",
            args.base_model,
            "--outfile",
            str(lora_gguf_out),
            "--outtype",
            "f16",
        ],
        check=True,
    )
    print(f"[NIGHTLY] Personal LoRA cartridge ready -> {lora_gguf_out} ({lora_gguf_out.stat().st_size / (1024 * 1024):.1f} MB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
