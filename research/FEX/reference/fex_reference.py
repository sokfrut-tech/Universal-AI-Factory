"""Dependency-free FEX v0.1 reference validator.

Research oracle only. It never executes capabilities, opens artifact references,
creates processes, accesses the network, or writes to the Factory ledger.
"""
from __future__ import annotations

import heapq
import json
import re
from typing import Any


LIMITS = {
    "max_document_bytes": 2_097_152,
    "max_json_depth": 64,
    "max_tasks": 4096,
    "max_task_id_bytes": 128,
    "max_op_bytes": 128,
    "max_input_depth": 16,
    "max_input_object_properties": 128,
    "max_input_array_items": 4096,
    "max_string_utf8_bytes": 65_536,
    "max_total_input_bytes": 524_288,
    "max_profile_operations": 1024,
}
_ID = re.compile(r"^[A-Za-z0-9._:-]+$")
_OP = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+\.v[1-9][0-9]*$")
_EFFECTS = {"read_only", "idempotent", "non_idempotent", "unknown"}
_CANCEL = {"cooperative", "terminate_after_grace", "manual_only"}


class FEXError(ValueError):
    def __init__(self, code: str, detail: str = "") -> None:
        self.code = code
        self.detail = detail
        super().__init__(f"{code}: {detail}" if detail else code)


def _fail(code: str, detail: str = "") -> None:
    raise FEXError(code, detail)


def _utf8_len(value: str, where: str) -> int:
    try:
        return len(value.encode("utf-8", errors="strict"))
    except UnicodeEncodeError as exc:
        _fail("E_UTF8", f"{where}: {exc}")


def _object_pairs(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            _fail("E_DUPLICATE_JSON_KEY", key)
        result[key] = value
    return result


def _reject_constant(value: str) -> None:
    _fail("E_JSON_NUMBER", f"non-finite number {value}")



def _validate_json_tree(value: Any, depth: int = 0) -> None:
    if isinstance(value, str):
        _utf8_len(value, "JSON string")
    elif isinstance(value, list):
        if depth > LIMITS["max_json_depth"]:
            _fail("E_JSON_DEPTH", "maximum JSON container nesting depth exceeded")
        for item in value:
            _validate_json_tree(item, depth + 1)
    elif isinstance(value, dict):
        if depth > LIMITS["max_json_depth"]:
            _fail("E_JSON_DEPTH", "maximum JSON container nesting depth exceeded")
        for key, item in value.items():
            _utf8_len(key, "JSON object key")
            _validate_json_tree(item, depth + 1)

def parse_document(raw: bytes | str) -> dict[str, Any]:
    if isinstance(raw, str):
        try:
            encoded = raw.encode("utf-8")
        except UnicodeEncodeError as exc:
            _fail("E_UTF8", str(exc))
    elif isinstance(raw, bytes):
        encoded = raw
    else:
        _fail("E_JSON_PARSE", "input must be bytes or str")
    if len(encoded) > LIMITS["max_document_bytes"]:
        _fail("E_DOCUMENT_LIMIT")
    try:
        source = encoded.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        _fail("E_UTF8", str(exc))
    if source.startswith("\ufeff"):
        _fail("E_UTF8", "UTF-8 BOM is not permitted")
    try:
        value = json.loads(
            source,
            object_pairs_hook=_object_pairs,
            parse_constant=_reject_constant,
        )
    except FEXError:
        raise
    except (json.JSONDecodeError, RecursionError) as exc:
        _fail("E_JSON_PARSE", str(exc))
    if not isinstance(value, dict):
        _fail("E_SCHEMA_INVALID", "document root must be an object")
    _validate_json_tree(value)
    return value


def _keys(value: Any, required: set[str], allowed: set[str], where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        _fail("E_SCHEMA_INVALID", f"{where} must be an object")
    unknown = set(value) - allowed
    missing = required - set(value)
    if unknown:
        _fail("E_UNKNOWN_FIELD", f"{where}: {sorted(unknown)}")
    if missing:
        _fail("E_SCHEMA_INVALID", f"{where} missing {sorted(missing)}")
    return value


def _string(value: Any, where: str, max_bytes: int, pattern: re.Pattern[str] | None = None) -> str:
    if not isinstance(value, str):
        _fail("E_SCHEMA_INVALID", f"{where} must be a string")
    size = _utf8_len(value, where)
    if not value or size > max_bytes:
        _fail("E_SCHEMA_TYPE_OR_RANGE", where)
    if pattern is not None and pattern.fullmatch(value) is None:
        _fail("E_SCHEMA_TYPE_OR_RANGE", where)
    return value


def _integer(value: Any, where: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        _fail("E_SCHEMA_TYPE_OR_RANGE", where)
    if value < minimum or value > maximum:
        _fail("E_SCHEMA_TYPE_OR_RANGE", where)
    return value


def _walk_input(value: Any, depth: int, where: str) -> None:
    if depth > LIMITS["max_input_depth"]:
        _fail("E_INPUT_LIMIT", f"{where}: nesting depth")
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, int):
        if value < -(2**63) or value > (2**63 - 1):
            _fail("E_INPUT_NUMBER", where)
        return
    if isinstance(value, float):
        _fail("E_INPUT_NUMBER", f"{where}: v0.1 does not permit floating-point values")
    if isinstance(value, str):
        if _utf8_len(value, where) > LIMITS["max_string_utf8_bytes"]:
            _fail("E_INPUT_LIMIT", f"{where}: string byte length")
        return
    if isinstance(value, list):
        if len(value) > LIMITS["max_input_array_items"]:
            _fail("E_INPUT_LIMIT", f"{where}: array length")
        for index, item in enumerate(value):
            _walk_input(item, depth + 1, f"{where}[{index}]")
        return
    if isinstance(value, dict):
        if len(value) > LIMITS["max_input_object_properties"]:
            _fail("E_INPUT_LIMIT", f"{where}: object property count")
        for key, item in value.items():
            if not isinstance(key, str):
                _fail("E_INPUT_TYPE", f"{where}: object key")
            if _utf8_len(key, f"{where} key") > LIMITS["max_string_utf8_bytes"]:
                _fail("E_INPUT_LIMIT", f"{where}: key byte length")
            _walk_input(item, depth + 1, f"{where}.{key}")
        return
    _fail("E_INPUT_TYPE", where)


def _validate_task_shape(task: Any, index: int) -> dict[str, Any]:
    where = f"tasks[{index}]"
    task = _keys(
        task,
        {"id", "op", "depends_on", "inputs", "resources", "effects", "retry", "cancel", "evidence"},
        {"id", "op", "depends_on", "inputs", "resources", "effects", "retry", "cancel", "evidence"},
        where,
    )
    _string(task["id"], f"{where}.id", LIMITS["max_task_id_bytes"], _ID)
    _string(task["op"], f"{where}.op", LIMITS["max_op_bytes"], _OP)
    deps = task["depends_on"]
    if not isinstance(deps, list) or len(deps) > LIMITS["max_tasks"]:
        _fail("E_SCHEMA_INVALID", f"{where}.depends_on")
    for dep in deps:
        _string(dep, f"{where}.depends_on[]", LIMITS["max_task_id_bytes"])
    if not isinstance(task["inputs"], dict):
        _fail("E_SCHEMA_INVALID", f"{where}.inputs must be an object")
    _walk_input(task["inputs"], 1, f"{where}.inputs")
    resources = _keys(
        task["resources"],
        {"cpu_millis", "memory_bytes", "timeout_ms"},
        {"cpu_millis", "memory_bytes", "timeout_ms"},
        f"{where}.resources",
    )
    _integer(resources["cpu_millis"], f"{where}.resources.cpu_millis", 1, 60_000)
    _integer(resources["memory_bytes"], f"{where}.resources.memory_bytes", 1_048_576, 1_099_511_627_776)
    _integer(resources["timeout_ms"], f"{where}.resources.timeout_ms", 1, 86_400_000)
    effects = _keys(task["effects"], {"class", "idempotency_key"}, {"class", "idempotency_key"}, f"{where}.effects")
    if not isinstance(effects["class"], str) or effects["class"] not in _EFFECTS:
        _fail("E_SCHEMA_INVALID", f"{where}.effects.class")
    key = effects["idempotency_key"]
    if key is not None:
        _string(key, f"{where}.effects.idempotency_key", 256)
    retry = _keys(task["retry"], {"max_attempts", "backoff_ms"}, {"max_attempts", "backoff_ms"}, f"{where}.retry")
    _integer(retry["max_attempts"], f"{where}.retry.max_attempts", 1, 5)
    _integer(retry["backoff_ms"], f"{where}.retry.backoff_ms", 0, 3_600_000)
    cancel = _keys(task["cancel"], {"mode", "grace_ms"}, {"mode", "grace_ms"}, f"{where}.cancel")
    if not isinstance(cancel["mode"], str) or cancel["mode"] not in _CANCEL:
        _fail("E_SCHEMA_INVALID", f"{where}.cancel.mode")
    _integer(cancel["grace_ms"], f"{where}.cancel.grace_ms", 0, 60_000)
    if (cancel["mode"] == "terminate_after_grace") != (cancel["grace_ms"] > 0):
        _fail("E_CANCEL_POLICY", where)
    evidence = _keys(task["evidence"], {"required", "media_type"}, {"required", "media_type"}, f"{where}.evidence")
    if not isinstance(evidence["required"], bool):
        _fail("E_SCHEMA_INVALID", f"{where}.evidence.required")
    _string(evidence["media_type"], f"{where}.evidence.media_type", 128)
    return task


def _topological_order(tasks: list[dict[str, Any]]) -> list[str]:
    by_id = {task["id"]: task for task in tasks}
    if len(by_id) != len(tasks):
        _fail("E_DUPLICATE_TASK_ID")
    indegree = {task_id: 0 for task_id in by_id}
    dependents = {task_id: [] for task_id in by_id}
    for task in tasks:
        seen: set[str] = set()
        for dep in task["depends_on"]:
            if dep in seen:
                _fail("E_DUPLICATE_DEPENDENCY", f"{task['id']} -> {dep}")
            seen.add(dep)
            if dep not in by_id:
                _fail("E_DEPENDENCY_NOT_FOUND", f"{task['id']} -> {dep}")
            if dep == task["id"]:
                _fail("E_GRAPH_CYCLE", task["id"])
            indegree[task["id"]] += 1
            dependents[dep].append(task["id"])
    ready = [task_id for task_id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        task_id = heapq.heappop(ready)
        order.append(task_id)
        for child in dependents[task_id]:
            indegree[child] -= 1
            if indegree[child] == 0:
                heapq.heappush(ready, child)
    if len(order) != len(tasks):
        _fail("E_GRAPH_CYCLE")
    return order


def _validate_input_schema(schema: Any, depth: int = 0) -> None:
    if depth > LIMITS["max_input_depth"]:
        _fail("E_PROFILE_INVALID", "input schema nesting")
    if not isinstance(schema, dict):
        _fail("E_PROFILE_INVALID", "input schema must be an object")
    allowed = {
        "type", "properties", "required", "additionalProperties",
        "minLength", "maxLength", "minItems", "maxItems", "items",
        "minimum", "maximum",
    }
    if set(schema) - allowed:
        _fail("E_PROFILE_INVALID", "unknown input schema keyword")
    kind = schema.get("type")
    if not isinstance(kind, str) or kind not in {"object", "array", "string", "integer", "boolean", "null"}:
        _fail("E_PROFILE_INVALID", "unsupported input schema type")
    if kind == "object":
        props = schema.get("properties")
        required = schema.get("required", [])
        if not isinstance(props, dict) or not isinstance(required, list):
            _fail("E_PROFILE_INVALID", "object schema properties/required")
        if schema.get("additionalProperties", False) is not False:
            _fail("E_PROFILE_INVALID", "additionalProperties must be false in FEX 0.1")
        if len(props) > LIMITS["max_input_object_properties"] or len(required) > LIMITS["max_input_object_properties"]:
            _fail("E_PROFILE_INVALID", "object schema property count")
        if any(not isinstance(k, str) for k in props) or any(not isinstance(k, str) for k in required):
            _fail("E_PROFILE_INVALID", "object schema property names")
        for key in list(props) + required:
            if _utf8_len(key, "input schema property name") > LIMITS["max_task_id_bytes"]:
                _fail("E_PROFILE_INVALID", "input schema property name too long")
        if len(set(required)) != len(required) or not set(required).issubset(props):
            _fail("E_PROFILE_INVALID", "object schema required names")
        for child in props.values():
            _validate_input_schema(child, depth + 1)
        if set(schema) - {"type", "properties", "required", "additionalProperties"}:
            _fail("E_PROFILE_INVALID", "object schema has scalar/array keywords")
    elif kind == "array":
        if "items" not in schema:
            _fail("E_PROFILE_INVALID", "array schema requires items")
        if set(schema) - {"type", "items", "minItems", "maxItems"}:
            _fail("E_PROFILE_INVALID", "array schema keywords")
        _validate_input_schema(schema["items"], depth + 1)
        low = schema.get("minItems", 0)
        high = schema.get("maxItems", LIMITS["max_input_array_items"])
        if any(isinstance(x, bool) or not isinstance(x, int) for x in (low, high)) or low < 0 or high < low or high > LIMITS["max_input_array_items"]:
            _fail("E_PROFILE_INVALID", "array schema bounds")
    elif kind == "string":
        if set(schema) - {"type", "minLength", "maxLength"}:
            _fail("E_PROFILE_INVALID", "string schema keywords")
        low = schema.get("minLength", 0)
        high = schema.get("maxLength", LIMITS["max_string_utf8_bytes"])
        if any(isinstance(x, bool) or not isinstance(x, int) for x in (low, high)) or low < 0 or high < low or high > LIMITS["max_string_utf8_bytes"]:
            _fail("E_PROFILE_INVALID", "string schema bounds")
    elif kind == "integer":
        if set(schema) - {"type", "minimum", "maximum"}:
            _fail("E_PROFILE_INVALID", "integer schema keywords")
        low = schema.get("minimum", -(2**63))
        high = schema.get("maximum", 2**63 - 1)
        if any(isinstance(x, bool) or not isinstance(x, int) for x in (low, high)) or low < -(2**63) or high > 2**63 - 1 or low > high:
            _fail("E_PROFILE_INVALID", "integer schema bounds")
    elif set(schema) != {"type"}:
        _fail("E_PROFILE_INVALID", "boolean/null schema has extra keywords")


def _validate_input_value(value: Any, schema: dict[str, Any], where: str, depth: int = 0) -> None:
    if depth > LIMITS["max_input_depth"]:
        _fail("E_CAPABILITY_INPUT", f"{where}: nesting")
    kind = schema["type"]
    if kind == "object":
        if not isinstance(value, dict):
            _fail("E_CAPABILITY_INPUT", f"{where}: expected object")
        props = schema["properties"]
        missing = set(schema.get("required", [])) - set(value)
        unknown = set(value) - set(props)
        if missing or unknown:
            _fail("E_CAPABILITY_INPUT", f"{where}: missing={sorted(missing)} unknown={sorted(unknown)}")
        for key, child in value.items():
            _validate_input_value(child, props[key], f"{where}.{key}", depth + 1)
    elif kind == "array":
        if not isinstance(value, list):
            _fail("E_CAPABILITY_INPUT", f"{where}: expected array")
        if len(value) < schema.get("minItems", 0) or len(value) > schema.get("maxItems", LIMITS["max_input_array_items"]):
            _fail("E_CAPABILITY_INPUT", f"{where}: array bounds")
        for index, child in enumerate(value):
            _validate_input_value(child, schema["items"], f"{where}[{index}]", depth + 1)
    elif kind == "string":
        if not isinstance(value, str):
            _fail("E_CAPABILITY_INPUT", f"{where}: expected string")
        length = _utf8_len(value, where)
        if length < schema.get("minLength", 0) or length > schema.get("maxLength", LIMITS["max_string_utf8_bytes"]):
            _fail("E_CAPABILITY_INPUT", f"{where}: string bounds")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            _fail("E_CAPABILITY_INPUT", f"{where}: expected integer")
        if value < schema.get("minimum", -(2**63)) or value > schema.get("maximum", 2**63 - 1):
            _fail("E_CAPABILITY_INPUT", f"{where}: integer bounds")
    elif kind == "boolean":
        if not isinstance(value, bool):
            _fail("E_CAPABILITY_INPUT", f"{where}: expected boolean")
    elif kind == "null" and value is not None:
        _fail("E_CAPABILITY_INPUT", f"{where}: expected null")


def _validate_capability_inputs(task: dict[str, Any], descriptor: dict[str, Any]) -> None:
    schema = descriptor.get("input_schema")
    _validate_input_schema(schema)
    _validate_input_value(task["inputs"], schema, f"{task['op']}.inputs")


def validate(raw: bytes | str, trusted_profiles: dict[str, Any]) -> list[str]:
    """Validate FEX bytes and return deterministic topological task order."""
    doc = parse_document(raw)
    doc = _keys(
        doc,
        {"fex_version", "plan_id", "capability_profile", "tasks"},
        {"fex_version", "plan_id", "capability_profile", "tasks"},
        "document",
    )
    if doc["fex_version"] != "0.1":
        _fail("E_SCHEMA_INVALID", "unsupported fex_version")
    _string(doc["plan_id"], "plan_id", 128, _ID)
    profile_id = _string(doc["capability_profile"], "capability_profile", 128)
    tasks_value = doc["tasks"]
    if not isinstance(tasks_value, list) or not tasks_value:
        _fail("E_SCHEMA_INVALID", "tasks must be a non-empty array")
    if len(tasks_value) > LIMITS["max_tasks"]:
        _fail("E_TASK_LIMIT")
    tasks = [_validate_task_shape(task, i) for i, task in enumerate(tasks_value)]
    try:
        total_input_bytes = sum(
            len(json.dumps(t["inputs"], ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8", errors="strict"))
            for t in tasks
        )
    except UnicodeEncodeError as exc:
        _fail("E_UTF8", f"input contains a non-scalar Unicode value: {exc}")
    if total_input_bytes > LIMITS["max_total_input_bytes"]:
        _fail("E_INPUT_LIMIT", "aggregate inputs byte length")
    order = _topological_order(tasks)

    profile = trusted_profiles.get(profile_id) if isinstance(trusted_profiles, dict) else None
    if not isinstance(profile, dict):
        _fail("E_PROFILE_UNAVAILABLE", profile_id)
    allowed_ops = profile.get("allowed_ops")
    operations = profile.get("operations")
    if not isinstance(allowed_ops, list) or not isinstance(operations, dict):
        _fail("E_PROFILE_INVALID", profile_id)
    if len(allowed_ops) > LIMITS["max_profile_operations"] or len(operations) > LIMITS["max_profile_operations"]:
        _fail("E_PROFILE_INVALID", f"{profile_id}: too many operations")
    _string(profile.get("profile_version"), f"{profile_id}.profile_version", 64)
    if any(not isinstance(op, str) for op in allowed_ops):
        _fail("E_PROFILE_INVALID", f"{profile_id}.allowed_ops")
    if len(set(allowed_ops)) != len(allowed_ops) or set(allowed_ops) != set(operations):
        _fail("E_PROFILE_INVALID", f"{profile_id}: allowlist and operation descriptors differ")
    for field in ("max_cpu_millis", "max_memory_bytes", "max_timeout_ms"):
        ceiling = profile.get(field)
        if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling <= 0:
            _fail("E_PROFILE_INVALID", f"{profile_id}.{field}")
    for op_name, descriptor in operations.items():
        if not isinstance(op_name, str) or not _OP.fullmatch(op_name) or _utf8_len(op_name, "operation name") > LIMITS["max_op_bytes"] or not isinstance(descriptor, dict):
            _fail("E_PROFILE_INVALID", f"{profile_id}.operations")
        allowed_descriptor_fields = {
            "effect_class", "input_schema", "implementation_version", "idempotency_mode",
            "max_attempts", "max_backoff_ms",
            "max_cpu_millis", "max_memory_bytes", "max_timeout_ms",
        }
        if set(descriptor) - allowed_descriptor_fields:
            _fail("E_PROFILE_INVALID", f"{op_name}: unknown descriptor field")
        _string(descriptor.get("implementation_version"), f"{op_name}.implementation_version", 64)
        if not isinstance(descriptor.get("effect_class"), str) or descriptor.get("effect_class") not in _EFFECTS:
            _fail("E_PROFILE_INVALID", f"{op_name}.effect_class")
        _validate_input_schema(descriptor.get("input_schema"))
        for field in ("max_cpu_millis", "max_memory_bytes", "max_timeout_ms"):
            if field in descriptor:
                ceiling = descriptor[field]
                if isinstance(ceiling, bool) or not isinstance(ceiling, int) or ceiling <= 0:
                    _fail("E_PROFILE_INVALID", f"{op_name}.{field}")
        idempotency_mode = descriptor.get("idempotency_mode")
        if not isinstance(idempotency_mode, str) or idempotency_mode not in {"none", "keyed"}:
            _fail("E_PROFILE_INVALID", f"{op_name}.idempotency_mode")
        if (descriptor["effect_class"] == "idempotent") != (idempotency_mode == "keyed"):
            _fail("E_PROFILE_INVALID", f"{op_name}: effect/idempotency mode mismatch")
        if descriptor["effect_class"] in {"non_idempotent", "unknown"} and descriptor.get("max_attempts") != 1:
            _fail("E_PROFILE_INVALID", f"{op_name}: non-retryable effect must cap attempts at one")
        for field, minimum, maximum in (("max_attempts", 1, 5), ("max_backoff_ms", 0, 3_600_000)):
            value = descriptor.get(field)
            if isinstance(value, bool) or not isinstance(value, int) or value < minimum or value > maximum:
                _fail("E_PROFILE_INVALID", f"{op_name}.{field}")
    for task in tasks:
        op = task["op"]
        if op not in allowed_ops or op not in operations:
            _fail("E_CAPABILITY_DENIED", op)
        descriptor = operations[op]
        if not isinstance(descriptor, dict):
            _fail("E_PROFILE_INVALID", op)
        _validate_capability_inputs(task, descriptor)
        resources = task["resources"]
        for field in ("cpu_millis", "memory_bytes", "timeout_ms"):
            ceiling = profile.get("max_" + field)
            op_ceiling = descriptor.get("max_" + field)
            if not isinstance(ceiling, int) or isinstance(ceiling, bool):
                _fail("E_PROFILE_INVALID", "missing " + field + " ceiling")
            effective = min(ceiling, op_ceiling) if isinstance(op_ceiling, int) and not isinstance(op_ceiling, bool) else ceiling
            if resources[field] > effective:
                _fail("E_RESOURCE_LIMIT", f"{op}.{field}")
        effects = task["effects"]
        retry = task["retry"]
        if retry["max_attempts"] > descriptor["max_attempts"] or retry["backoff_ms"] > descriptor["max_backoff_ms"]:
            _fail("E_RETRY_POLICY", op)
        effect_class = effects["class"]
        key = effects["idempotency_key"]
        if effect_class in {"non_idempotent", "unknown"} and retry["max_attempts"] != 1:
            _fail("E_RETRY_UNSAFE", op)
        if effect_class in {"read_only", "non_idempotent", "unknown"} and key is not None:
            _fail("E_EFFECT_KEY_INVALID", op)
        if effect_class == "idempotent" and retry["max_attempts"] > 1 and not key:
            _fail("E_IDEMPOTENCY_KEY_REQUIRED", op)
        if effect_class != descriptor.get("effect_class"):
            _fail("E_EFFECT_CLASS_MISMATCH", op)
    return order
