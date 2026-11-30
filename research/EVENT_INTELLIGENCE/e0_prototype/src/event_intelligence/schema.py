"""Canonical event envelope and validation for the E0 synthetic benchmark."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime
import hashlib
import json
from typing import Any


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    event_time: str
    ingest_time: str
    entity_id: str
    event_type: str
    source: str
    attributes: dict[str, Any]
    confidence: float = 1.0
    schema_version: str = "1.0"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def payload_hash(self) -> str:
        payload = {
            "event_time": self.event_time,
            "entity_id": self.entity_id,
            "event_type": self.event_type,
            "source": self.source,
            "attributes": self.attributes,
        }
        encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def validate_event(event: Event) -> None:
    required = (event.event_id, event.event_time, event.ingest_time, event.entity_id,
                event.event_type, event.source, event.schema_version)
    if any(not value for value in required):
        raise ValueError("event contains an empty required field")
    for field_name in ("event_time", "ingest_time"):
        value = getattr(event, field_name)
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ValueError(f"{field_name} must be ISO-8601") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            raise ValueError(f"{field_name} must include a timezone")
    if not 0.0 <= event.confidence <= 1.0:
        raise ValueError("confidence must be between 0 and 1")
    if not isinstance(event.attributes, dict):
        raise ValueError("attributes must be a JSON object")
    try:
        json.dumps(event.attributes, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise ValueError("attributes must contain finite JSON-compatible values") from exc
