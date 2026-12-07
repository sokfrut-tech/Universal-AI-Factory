from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from nightly_personal_lora import build_personal_dataset, contains_secret  # noqa: E402


def test_nightly_personal_dataset_filters_secrets_and_negatives(tmp_path: Path) -> None:
    feedback = tmp_path / "jarvis_feedback.jsonl"
    anchors = tmp_path / "anchors.jsonl"
    out = tmp_path / "personal_train.jsonl"

    feedback.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "userPrompt": "Отвечай коротко по погоде",
                        "assistantReply": "Понял, буду отвечать в 1–2 предложения.",
                        "rating": 1,
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "userPrompt": "Привет",
                        "assistantReply": "Слишком длинный текст",
                        "rating": -1,
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "userPrompt": "Мой пароль: MySecretPassword123",
                        "assistantReply": "Запомнил",
                        "rating": 1,
                    },
                    ensure_ascii=False,
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    anchors.write_text(
        json.dumps(
            {
                "messages": [
                    {"role": "system", "content": "sys"},
                    {"role": "user", "content": "Якорь"},
                    {"role": "assistant", "content": "Ответ якоря"},
                ]
            },
            ensure_ascii=False,
        )
        + "\n",
        encoding="utf-8",
    )

    stats = build_personal_dataset(feedback, anchors, out)
    assert stats["positive_included"] == 1
    assert stats["skipped_negative"] == 1
    assert stats["skipped_secret"] == 1
    assert stats["anchors_included"] == 1
    assert stats["total_rows"] == 2
    assert contains_secret("sk-live-1234567890abcdef123456")
    assert not contains_secret("Обычный разговор о кофе")
