//! Research-only FEX 0.1 semantic validator.
//! Uses the strict parser from this crate; never executes capabilities or writes a ledger.

use crate::parse_strict;
use serde_json::{Map, Value};
use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap};

const MAX_TASKS: usize = 4096;
const MAX_ID_BYTES: usize = 128;
const MAX_OP_BYTES: usize = 128;
const MAX_INPUT_DEPTH: usize = 16;
const MAX_INPUT_PROPERTIES: usize = 128;
const MAX_INPUT_ARRAY: usize = 4096;
const MAX_STRING_BYTES: usize = 65_536;
const MAX_TOTAL_INPUT_BYTES: usize = 524_288;
const MAX_PROFILE_OPS: usize = 1024;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ValidationError {
    pub code: &'static str,
    pub detail: String,
}

type VResult<T> = Result<T, ValidationError>;

fn fail<T>(code: &'static str, detail: impl Into<String>) -> VResult<T> {
    Err(ValidationError {
        code,
        detail: detail.into(),
    })
}

fn parser_error_code(message: &str) -> &'static str {
    if message.contains("duplicate JSON object key") {
        "E_DUPLICATE_JSON_KEY"
    } else if message.contains("nesting limit") {
        "E_JSON_DEPTH"
    } else if message.contains("BOM")
        || message.contains("invalid unicode code point")
        || message.contains("invalid utf-8")
    {
        "E_UTF8"
    } else if message.contains("byte limit") {
        "E_DOCUMENT_LIMIT"
    } else if message.contains("root must be an object") {
        "E_SCHEMA_INVALID"
    } else {
        "E_JSON_PARSE"
    }
}

fn object<'a>(value: &'a Value, where_: &str) -> VResult<&'a Map<String, Value>> {
    value.as_object().ok_or_else(|| ValidationError {
        code: "E_SCHEMA_INVALID",
        detail: format!("{where_} must be an object"),
    })
}

fn exact_keys<'a>(
    value: &'a Value,
    required: &[&str],
    allowed: &[&str],
    where_: &str,
) -> VResult<&'a Map<String, Value>> {
    let map = object(value, where_)?;
    let allowed_set: BTreeSet<&str> = allowed.iter().copied().collect();
    let unknown: Vec<&String> = map
        .keys()
        .filter(|key| !allowed_set.contains(key.as_str()))
        .collect();
    if !unknown.is_empty() {
        return fail("E_UNKNOWN_FIELD", format!("{where_}: {unknown:?}"));
    }
    let missing: Vec<&str> = required
        .iter()
        .copied()
        .filter(|key| !map.contains_key(*key))
        .collect();
    if !missing.is_empty() {
        return fail("E_SCHEMA_INVALID", format!("{where_} missing {missing:?}"));
    }
    Ok(map)
}

fn field<'a>(map: &'a Map<String, Value>, key: &str) -> &'a Value {
    map.get(key).expect("field checked by exact_keys")
}

fn string_value<'a>(value: &'a Value, where_: &str, max_bytes: usize) -> VResult<&'a str> {
    let text = value.as_str().ok_or_else(|| ValidationError {
        code: "E_SCHEMA_TYPE_OR_RANGE",
        detail: format!("{where_} must be a string"),
    })?;
    if text.is_empty() || text.len() > max_bytes {
        return fail("E_SCHEMA_TYPE_OR_RANGE", where_);
    }
    Ok(text)
}

fn valid_id(text: &str) -> bool {
    !text.is_empty()
        && text
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'.' | b'_' | b':' | b'-'))
}

fn valid_component(text: &str) -> bool {
    let mut bytes = text.bytes();
    matches!(bytes.next(), Some(b'a'..=b'z'))
        && bytes.all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'_')
}

fn valid_op(text: &str) -> bool {
    let parts: Vec<&str> = text.split('.').collect();
    if parts.len() < 3
        || parts
            .iter()
            .take(parts.len() - 1)
            .any(|p| !valid_component(p))
    {
        return false;
    }
    let version = parts[parts.len() - 1];
    let digits = match version.strip_prefix('v') {
        Some(value) => value,
        None => return false,
    };
    !digits.is_empty() && !digits.starts_with('0') && digits.bytes().all(|b| b.is_ascii_digit())
}

fn checked_string<'a>(
    value: &'a Value,
    where_: &str,
    max_bytes: usize,
    pattern: Option<&str>,
) -> VResult<&'a str> {
    let text = string_value(value, where_, max_bytes)?;
    let valid = match pattern {
        Some("id") => valid_id(text),
        Some("op") => valid_op(text),
        _ => true,
    };
    if !valid {
        return fail("E_SCHEMA_TYPE_OR_RANGE", where_);
    }
    Ok(text)
}

fn integer(value: &Value, where_: &str, min: i64, max: i64) -> VResult<i64> {
    let number = value.as_i64().ok_or_else(|| ValidationError {
        code: "E_SCHEMA_TYPE_OR_RANGE",
        detail: where_.to_owned(),
    })?;
    if number < min || number > max {
        return fail("E_SCHEMA_TYPE_OR_RANGE", where_);
    }
    Ok(number)
}

fn walk_input(value: &Value, depth: usize, where_: &str) -> VResult<()> {
    if depth > MAX_INPUT_DEPTH {
        return fail("E_INPUT_LIMIT", format!("{where_}: nesting depth"));
    }
    match value {
        Value::Null | Value::Bool(_) => Ok(()),
        Value::Number(number) => {
            if number.is_f64() || number.as_i64().is_none() {
                fail("E_INPUT_NUMBER", where_)
            } else {
                Ok(())
            }
        }
        Value::String(text) => {
            if text.len() > MAX_STRING_BYTES {
                fail("E_INPUT_LIMIT", format!("{where_}: string byte length"))
            } else {
                Ok(())
            }
        }
        Value::Array(items) => {
            if items.len() > MAX_INPUT_ARRAY {
                return fail("E_INPUT_LIMIT", format!("{where_}: array length"));
            }
            for (index, item) in items.iter().enumerate() {
                walk_input(item, depth + 1, &format!("{where_}[{index}]"))?;
            }
            Ok(())
        }
        Value::Object(items) => {
            if items.len() > MAX_INPUT_PROPERTIES {
                return fail("E_INPUT_LIMIT", format!("{where_}: object property count"));
            }
            for (key, item) in items {
                if key.len() > MAX_STRING_BYTES {
                    return fail("E_INPUT_LIMIT", format!("{where_}: key byte length"));
                }
                walk_input(item, depth + 1, &format!("{where_}.{key}"))?;
            }
            Ok(())
        }
    }
}

fn validate_task_shape(task: &Value, index: usize) -> VResult<()> {
    let where_ = format!("tasks[{index}]");
    let task = exact_keys(
        task,
        &[
            "id",
            "op",
            "depends_on",
            "inputs",
            "resources",
            "effects",
            "retry",
            "cancel",
            "evidence",
        ],
        &[
            "id",
            "op",
            "depends_on",
            "inputs",
            "resources",
            "effects",
            "retry",
            "cancel",
            "evidence",
        ],
        &where_,
    )?;
    checked_string(
        field(task, "id"),
        &format!("{where_}.id"),
        MAX_ID_BYTES,
        Some("id"),
    )?;
    checked_string(
        field(task, "op"),
        &format!("{where_}.op"),
        MAX_OP_BYTES,
        Some("op"),
    )?;

    let deps = field(task, "depends_on")
        .as_array()
        .ok_or_else(|| ValidationError {
            code: "E_SCHEMA_INVALID",
            detail: format!("{where_}.depends_on"),
        })?;
    if deps.len() > MAX_TASKS {
        return fail("E_SCHEMA_INVALID", format!("{where_}.depends_on"));
    }
    for dep in deps {
        checked_string(dep, &format!("{where_}.depends_on[]"), MAX_ID_BYTES, None)?;
    }

    let inputs = field(task, "inputs");
    if !inputs.is_object() {
        return fail(
            "E_SCHEMA_INVALID",
            format!("{where_}.inputs must be an object"),
        );
    }
    walk_input(inputs, 1, &format!("{where_}.inputs"))?;

    let resources = exact_keys(
        field(task, "resources"),
        &["cpu_millis", "memory_bytes", "timeout_ms"],
        &["cpu_millis", "memory_bytes", "timeout_ms"],
        &format!("{where_}.resources"),
    )?;
    integer(
        field(resources, "cpu_millis"),
        &format!("{where_}.resources.cpu_millis"),
        1,
        60_000,
    )?;
    integer(
        field(resources, "memory_bytes"),
        &format!("{where_}.resources.memory_bytes"),
        1_048_576,
        1_099_511_627_776,
    )?;
    integer(
        field(resources, "timeout_ms"),
        &format!("{where_}.resources.timeout_ms"),
        1,
        86_400_000,
    )?;

    let effects = exact_keys(
        field(task, "effects"),
        &["class", "idempotency_key"],
        &["class", "idempotency_key"],
        &format!("{where_}.effects"),
    )?;
    let effect = field(effects, "class")
        .as_str()
        .ok_or_else(|| ValidationError {
            code: "E_SCHEMA_INVALID",
            detail: format!("{where_}.effects.class"),
        })?;
    if !["read_only", "idempotent", "non_idempotent", "unknown"].contains(&effect) {
        return fail("E_SCHEMA_INVALID", format!("{where_}.effects.class"));
    }
    if !field(effects, "idempotency_key").is_null() {
        string_value(
            field(effects, "idempotency_key"),
            &format!("{where_}.effects.idempotency_key"),
            256,
        )?;
    }

    let retry = exact_keys(
        field(task, "retry"),
        &["max_attempts", "backoff_ms"],
        &["max_attempts", "backoff_ms"],
        &format!("{where_}.retry"),
    )?;
    integer(
        field(retry, "max_attempts"),
        &format!("{where_}.retry.max_attempts"),
        1,
        5,
    )?;
    integer(
        field(retry, "backoff_ms"),
        &format!("{where_}.retry.backoff_ms"),
        0,
        3_600_000,
    )?;

    let cancel = exact_keys(
        field(task, "cancel"),
        &["mode", "grace_ms"],
        &["mode", "grace_ms"],
        &format!("{where_}.cancel"),
    )?;
    let mode = field(cancel, "mode")
        .as_str()
        .ok_or_else(|| ValidationError {
            code: "E_SCHEMA_INVALID",
            detail: format!("{where_}.cancel.mode"),
        })?;
    if !["cooperative", "terminate_after_grace", "manual_only"].contains(&mode) {
        return fail("E_SCHEMA_INVALID", format!("{where_}.cancel.mode"));
    }
    let grace = integer(
        field(cancel, "grace_ms"),
        &format!("{where_}.cancel.grace_ms"),
        0,
        60_000,
    )?;
    if (mode == "terminate_after_grace") != (grace > 0) {
        return fail("E_CANCEL_POLICY", where_);
    }

    let evidence = exact_keys(
        field(task, "evidence"),
        &["required", "media_type"],
        &["required", "media_type"],
        &format!("{where_}.evidence"),
    )?;
    if !field(evidence, "required").is_boolean() {
        return fail("E_SCHEMA_INVALID", format!("{where_}.evidence.required"));
    }
    string_value(
        field(evidence, "media_type"),
        &format!("{where_}.evidence.media_type"),
        128,
    )?;
    Ok(())
}

fn topological_order(tasks: &[Value]) -> VResult<Vec<String>> {
    let mut by_id = BTreeMap::<String, &Value>::new();
    for task in tasks {
        let id = task["id"].as_str().unwrap().to_owned();
        if by_id.insert(id, task).is_some() {
            return fail("E_DUPLICATE_TASK_ID", "");
        }
    }
    let mut indegree: BTreeMap<String, usize> = by_id.keys().map(|id| (id.clone(), 0)).collect();
    let mut dependents: BTreeMap<String, Vec<String>> =
        by_id.keys().map(|id| (id.clone(), Vec::new())).collect();

    for task in tasks {
        let task_id = task["id"].as_str().unwrap();
        let mut seen = BTreeSet::new();
        for dep_value in task["depends_on"].as_array().unwrap() {
            let dep = dep_value.as_str().unwrap();
            if !seen.insert(dep.to_owned()) {
                return fail("E_DUPLICATE_DEPENDENCY", format!("{task_id} -> {dep}"));
            }
            if !by_id.contains_key(dep) {
                return fail("E_DEPENDENCY_NOT_FOUND", format!("{task_id} -> {dep}"));
            }
            if dep == task_id {
                return fail("E_GRAPH_CYCLE", task_id);
            }
            *indegree.get_mut(task_id).unwrap() += 1;
            dependents.get_mut(dep).unwrap().push(task_id.to_string());
        }
    }

    let mut ready = BinaryHeap::<Reverse<String>>::new();
    for (id, degree) in &indegree {
        if *degree == 0 {
            ready.push(Reverse(id.clone()));
        }
    }
    let mut order = Vec::with_capacity(tasks.len());
    while let Some(Reverse(id)) = ready.pop() {
        order.push(id.clone());
        for child in dependents.get(&id).unwrap() {
            let degree = indegree.get_mut(child).unwrap();
            *degree -= 1;
            if *degree == 0 {
                ready.push(Reverse(child.clone()));
            }
        }
    }
    if order.len() != tasks.len() {
        return fail("E_GRAPH_CYCLE", "");
    }
    Ok(order)
}

fn schema_keys<'a>(
    schema: &'a Value,
    allowed: &[&str],
    where_: &str,
) -> VResult<&'a Map<String, Value>> {
    let map = object(schema, where_)?;
    let allowed_set: BTreeSet<&str> = allowed.iter().copied().collect();
    if map.keys().any(|key| !allowed_set.contains(key.as_str())) {
        return fail(
            "E_PROFILE_INVALID",
            format!("{where_}: unknown input schema keyword"),
        );
    }
    Ok(map)
}

fn schema_bound(
    schema: &Map<String, Value>,
    key: &str,
    default: i64,
    min: i64,
    max: i64,
    where_: &str,
) -> VResult<i64> {
    match schema.get(key) {
        Some(value) => integer(value, &format!("{where_}.{key}"), min, max),
        None => Ok(default),
    }
}

fn validate_input_schema(schema: &Value, depth: usize) -> VResult<()> {
    if depth > MAX_INPUT_DEPTH {
        return fail("E_PROFILE_INVALID", "input schema nesting");
    }
    let kind = schema
        .get("type")
        .and_then(Value::as_str)
        .ok_or_else(|| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: "unsupported input schema type".to_owned(),
        })?;
    match kind {
        "object" => {
            let map = schema_keys(
                schema,
                &["type", "properties", "required", "additionalProperties"],
                "input_schema",
            )?;
            let props = map
                .get("properties")
                .and_then(Value::as_object)
                .ok_or_else(|| ValidationError {
                    code: "E_PROFILE_INVALID",
                    detail: "object schema properties/required".to_owned(),
                })?;
            let required: Vec<&str> = match map.get("required") {
                Some(value) => value
                    .as_array()
                    .ok_or_else(|| ValidationError {
                        code: "E_PROFILE_INVALID",
                        detail: "object schema required".to_owned(),
                    })?
                    .iter()
                    .map(|item| {
                        item.as_str().ok_or_else(|| ValidationError {
                            code: "E_PROFILE_INVALID",
                            detail: "object schema required names".to_owned(),
                        })
                    })
                    .collect::<Result<_, _>>()?,
                None => Vec::new(),
            };
            if map
                .get("additionalProperties")
                .is_some_and(|value| value != &Value::Bool(false))
            {
                return fail(
                    "E_PROFILE_INVALID",
                    "additionalProperties must be false in FEX 0.1",
                );
            }
            if props.len() > MAX_INPUT_PROPERTIES || required.len() > MAX_INPUT_PROPERTIES {
                return fail("E_PROFILE_INVALID", "object schema property count");
            }
            for key in props.keys() {
                if key.len() > MAX_ID_BYTES {
                    return fail("E_PROFILE_INVALID", "input schema property name too long");
                }
            }
            let mut required_seen = BTreeSet::new();
            for key in required {
                if !required_seen.insert(key) || !props.contains_key(key) {
                    return fail("E_PROFILE_INVALID", "object schema required names");
                }
            }
            for child in props.values() {
                validate_input_schema(child, depth + 1)?;
            }
        }
        "array" => {
            let map = schema_keys(
                schema,
                &["type", "items", "minItems", "maxItems"],
                "input_schema",
            )?;
            let items = map.get("items").ok_or_else(|| ValidationError {
                code: "E_PROFILE_INVALID",
                detail: "array schema requires items".to_owned(),
            })?;
            validate_input_schema(items, depth + 1)?;
            let low = schema_bound(
                map,
                "minItems",
                0,
                0,
                MAX_INPUT_ARRAY as i64,
                "input_schema",
            )?;
            let high = schema_bound(
                map,
                "maxItems",
                MAX_INPUT_ARRAY as i64,
                0,
                MAX_INPUT_ARRAY as i64,
                "input_schema",
            )?;
            if high < low {
                return fail("E_PROFILE_INVALID", "array schema bounds");
            }
        }
        "string" => {
            let map = schema_keys(schema, &["type", "minLength", "maxLength"], "input_schema")?;
            let low = schema_bound(
                map,
                "minLength",
                0,
                0,
                MAX_STRING_BYTES as i64,
                "input_schema",
            )?;
            let high = schema_bound(
                map,
                "maxLength",
                MAX_STRING_BYTES as i64,
                0,
                MAX_STRING_BYTES as i64,
                "input_schema",
            )?;
            if high < low {
                return fail("E_PROFILE_INVALID", "string schema bounds");
            }
        }
        "integer" => {
            let map = schema_keys(schema, &["type", "minimum", "maximum"], "input_schema")?;
            let low = schema_bound(map, "minimum", i64::MIN, i64::MIN, i64::MAX, "input_schema")?;
            let high = schema_bound(map, "maximum", i64::MAX, i64::MIN, i64::MAX, "input_schema")?;
            if high < low {
                return fail("E_PROFILE_INVALID", "integer schema bounds");
            }
        }
        "boolean" | "null" => {
            let map = schema_keys(schema, &["type"], "input_schema")?;
            if map.len() != 1 {
                return fail(
                    "E_PROFILE_INVALID",
                    "boolean/null schema has extra keywords",
                );
            }
        }
        _ => return fail("E_PROFILE_INVALID", "unsupported input schema type"),
    }
    Ok(())
}

fn validate_input_value(value: &Value, schema: &Value, where_: &str, depth: usize) -> VResult<()> {
    if depth > MAX_INPUT_DEPTH {
        return fail("E_CAPABILITY_INPUT", format!("{where_}: nesting"));
    }
    let kind = schema["type"].as_str().unwrap();
    match kind {
        "object" => {
            let value_map = value.as_object().ok_or_else(|| ValidationError {
                code: "E_CAPABILITY_INPUT",
                detail: format!("{where_}: expected object"),
            })?;
            let props = schema["properties"].as_object().unwrap();
            let required: Vec<&str> = schema
                .get("required")
                .and_then(Value::as_array)
                .map(|items| items.iter().filter_map(Value::as_str).collect())
                .unwrap_or_default();
            if required.iter().any(|key| !value_map.contains_key(*key))
                || value_map.keys().any(|key| !props.contains_key(key))
            {
                return fail(
                    "E_CAPABILITY_INPUT",
                    format!("{where_}: missing or unknown properties"),
                );
            }
            for (key, child) in value_map {
                validate_input_value(
                    child,
                    props.get(key).unwrap(),
                    &format!("{where_}.{key}"),
                    depth + 1,
                )?;
            }
        }
        "array" => {
            let items = value.as_array().ok_or_else(|| ValidationError {
                code: "E_CAPABILITY_INPUT",
                detail: format!("{where_}: expected array"),
            })?;
            let min = schema.get("minItems").and_then(Value::as_i64).unwrap_or(0) as usize;
            let max = schema
                .get("maxItems")
                .and_then(Value::as_i64)
                .unwrap_or(MAX_INPUT_ARRAY as i64) as usize;
            if items.len() < min || items.len() > max {
                return fail("E_CAPABILITY_INPUT", format!("{where_}: array bounds"));
            }
            for (index, child) in items.iter().enumerate() {
                validate_input_value(
                    child,
                    &schema["items"],
                    &format!("{where_}[{index}]"),
                    depth + 1,
                )?;
            }
        }
        "string" => {
            let text = value.as_str().ok_or_else(|| ValidationError {
                code: "E_CAPABILITY_INPUT",
                detail: format!("{where_}: expected string"),
            })?;
            let len = text.len();
            let min = schema.get("minLength").and_then(Value::as_i64).unwrap_or(0) as usize;
            let max = schema
                .get("maxLength")
                .and_then(Value::as_i64)
                .unwrap_or(MAX_STRING_BYTES as i64) as usize;
            if len < min || len > max {
                return fail("E_CAPABILITY_INPUT", format!("{where_}: string bounds"));
            }
        }
        "integer" => {
            let number = value.as_i64().ok_or_else(|| ValidationError {
                code: "E_CAPABILITY_INPUT",
                detail: format!("{where_}: expected integer"),
            })?;
            let min = schema
                .get("minimum")
                .and_then(Value::as_i64)
                .unwrap_or(i64::MIN);
            let max = schema
                .get("maximum")
                .and_then(Value::as_i64)
                .unwrap_or(i64::MAX);
            if number < min || number > max {
                return fail("E_CAPABILITY_INPUT", format!("{where_}: integer bounds"));
            }
        }
        "boolean" => {
            if !value.is_boolean() {
                return fail("E_CAPABILITY_INPUT", format!("{where_}: expected boolean"));
            }
        }
        "null" => {
            if !value.is_null() {
                return fail("E_CAPABILITY_INPUT", format!("{where_}: expected null"));
            }
        }
        _ => return fail("E_PROFILE_INVALID", "unsupported input schema type"),
    }
    Ok(())
}

fn validate_profile(profile: &Value, profile_id: &str) -> VResult<()> {
    let map = object(profile, profile_id).map_err(|_| ValidationError {
        code: "E_PROFILE_INVALID",
        detail: profile_id.to_owned(),
    })?;
    let allowed = map
        .get("allowed_ops")
        .and_then(Value::as_array)
        .ok_or_else(|| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: profile_id.to_owned(),
        })?;
    let operations = map
        .get("operations")
        .and_then(Value::as_object)
        .ok_or_else(|| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: profile_id.to_owned(),
        })?;
    if allowed.len() > MAX_PROFILE_OPS || operations.len() > MAX_PROFILE_OPS {
        return fail(
            "E_PROFILE_INVALID",
            format!("{profile_id}: too many operations"),
        );
    }
    string_value(
        map.get("profile_version").unwrap_or(&Value::Null),
        &format!("{profile_id}.profile_version"),
        64,
    )
    .map_err(|_| ValidationError {
        code: "E_PROFILE_INVALID",
        detail: format!("{profile_id}.profile_version"),
    })?;

    let mut allow_set = BTreeSet::new();
    for op in allowed {
        let op = op.as_str().ok_or_else(|| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: format!("{profile_id}.allowed_ops"),
        })?;
        if !allow_set.insert(op) {
            return fail(
                "E_PROFILE_INVALID",
                format!("{profile_id}: duplicate allowed operation"),
            );
        }
    }
    if allow_set.len() != operations.len()
        || operations
            .keys()
            .any(|key| !allow_set.contains(key.as_str()))
    {
        return fail(
            "E_PROFILE_INVALID",
            format!("{profile_id}: allowlist and operation descriptors differ"),
        );
    }
    for field_name in ["max_cpu_millis", "max_memory_bytes", "max_timeout_ms"] {
        let value = map.get(field_name).ok_or_else(|| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: format!("{profile_id}.{field_name}"),
        })?;
        if value.as_i64().is_none_or(|number| number <= 0) {
            return fail("E_PROFILE_INVALID", format!("{profile_id}.{field_name}"));
        }
    }

    for (op_name, descriptor) in operations {
        if op_name.len() > MAX_OP_BYTES || !valid_op(op_name) {
            return fail("E_PROFILE_INVALID", format!("{profile_id}.operations"));
        }
        let desc = object(descriptor, op_name).map_err(|_| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: op_name.clone(),
        })?;
        const DESC_FIELDS: &[&str] = &[
            "effect_class",
            "input_schema",
            "implementation_version",
            "idempotency_mode",
            "max_attempts",
            "max_backoff_ms",
            "max_cpu_millis",
            "max_memory_bytes",
            "max_timeout_ms",
        ];
        if desc.keys().any(|key| !DESC_FIELDS.contains(&key.as_str())) {
            return fail(
                "E_PROFILE_INVALID",
                format!("{op_name}: unknown descriptor field"),
            );
        }
        string_value(
            desc.get("implementation_version").unwrap_or(&Value::Null),
            &format!("{op_name}.implementation_version"),
            64,
        )
        .map_err(|_| ValidationError {
            code: "E_PROFILE_INVALID",
            detail: format!("{op_name}.implementation_version"),
        })?;
        let effect = desc
            .get("effect_class")
            .and_then(Value::as_str)
            .ok_or_else(|| ValidationError {
                code: "E_PROFILE_INVALID",
                detail: format!("{op_name}.effect_class"),
            })?;
        if !["read_only", "idempotent", "non_idempotent", "unknown"].contains(&effect) {
            return fail("E_PROFILE_INVALID", format!("{op_name}.effect_class"));
        }
        validate_input_schema(desc.get("input_schema").unwrap_or(&Value::Null), 0)?;
        for field_name in ["max_cpu_millis", "max_memory_bytes", "max_timeout_ms"] {
            if let Some(value) = desc.get(field_name) {
                if value.as_i64().is_none_or(|number| number <= 0) {
                    return fail("E_PROFILE_INVALID", format!("{op_name}.{field_name}"));
                }
            }
        }
        let idempotency_mode = desc
            .get("idempotency_mode")
            .and_then(Value::as_str)
            .ok_or_else(|| ValidationError {
                code: "E_PROFILE_INVALID",
                detail: format!("{op_name}.idempotency_mode"),
            })?;
        if !["none", "keyed"].contains(&idempotency_mode)
            || ((effect == "idempotent") != (idempotency_mode == "keyed"))
        {
            return fail(
                "E_PROFILE_INVALID",
                format!("{op_name}: effect/idempotency mode mismatch"),
            );
        }
        let max_attempts = desc
            .get("max_attempts")
            .and_then(Value::as_i64)
            .ok_or_else(|| ValidationError {
                code: "E_PROFILE_INVALID",
                detail: format!("{op_name}.max_attempts"),
            })?;
        let max_backoff = desc
            .get("max_backoff_ms")
            .and_then(Value::as_i64)
            .ok_or_else(|| ValidationError {
                code: "E_PROFILE_INVALID",
                detail: format!("{op_name}.max_backoff_ms"),
            })?;
        if !(1..=5).contains(&max_attempts) || !(0..=3_600_000).contains(&max_backoff) {
            return fail("E_PROFILE_INVALID", format!("{op_name}: retry ceilings"));
        }
        if ["non_idempotent", "unknown"].contains(&effect) && max_attempts != 1 {
            return fail(
                "E_PROFILE_INVALID",
                format!("{op_name}: non-retryable effect must cap attempts at one"),
            );
        }
    }
    Ok(())
}

pub fn validate(raw: &[u8], trusted_profiles: &Value) -> VResult<Vec<String>> {
    let doc = parse_strict(raw).map_err(|message| ValidationError {
        code: parser_error_code(&message),
        detail: message,
    })?;
    let doc = exact_keys(
        &doc,
        &["fex_version", "plan_id", "capability_profile", "tasks"],
        &["fex_version", "plan_id", "capability_profile", "tasks"],
        "document",
    )?;
    if field(doc, "fex_version") != "0.1" {
        return fail("E_SCHEMA_INVALID", "unsupported fex_version");
    }
    checked_string(field(doc, "plan_id"), "plan_id", 128, Some("id"))?;
    let profile_id = checked_string(
        field(doc, "capability_profile"),
        "capability_profile",
        128,
        None,
    )?;
    let tasks_value = field(doc, "tasks")
        .as_array()
        .ok_or_else(|| ValidationError {
            code: "E_SCHEMA_INVALID",
            detail: "tasks must be a non-empty array".to_owned(),
        })?;
    if tasks_value.is_empty() {
        return fail("E_SCHEMA_INVALID", "tasks must be a non-empty array");
    }
    if tasks_value.len() > MAX_TASKS {
        return fail("E_TASK_LIMIT", "");
    }
    for (index, task) in tasks_value.iter().enumerate() {
        validate_task_shape(task, index)?;
    }
    let mut total_input_bytes = 0usize;
    for task in tasks_value {
        let bytes = serde_json::to_vec(&task["inputs"]).map_err(|error| ValidationError {
            code: "E_JSON_PARSE",
            detail: error.to_string(),
        })?;
        total_input_bytes =
            total_input_bytes
                .checked_add(bytes.len())
                .ok_or_else(|| ValidationError {
                    code: "E_INPUT_LIMIT",
                    detail: "aggregate inputs byte length".to_owned(),
                })?;
    }
    if total_input_bytes > MAX_TOTAL_INPUT_BYTES {
        return fail("E_INPUT_LIMIT", "aggregate inputs byte length");
    }
    let order = topological_order(tasks_value)?;

    let profile = trusted_profiles
        .get(profile_id)
        .ok_or_else(|| ValidationError {
            code: "E_PROFILE_UNAVAILABLE",
            detail: profile_id.to_owned(),
        })?;
    validate_profile(profile, profile_id)?;
    let profile_map = profile.as_object().unwrap();
    let allowed: BTreeSet<&str> = profile_map["allowed_ops"]
        .as_array()
        .unwrap()
        .iter()
        .map(|value| value.as_str().unwrap())
        .collect();
    let operations = profile_map["operations"].as_object().unwrap();

    for task in tasks_value {
        let op = task["op"].as_str().unwrap();
        if !allowed.contains(op) || !operations.contains_key(op) {
            return fail("E_CAPABILITY_DENIED", op);
        }
        let descriptor = operations.get(op).unwrap().as_object().unwrap();
        validate_input_value(
            &task["inputs"],
            &descriptor["input_schema"],
            &format!("{op}.inputs"),
            0,
        )?;

        let resources = task["resources"].as_object().unwrap();
        for (field_name, profile_name) in [
            ("cpu_millis", "max_cpu_millis"),
            ("memory_bytes", "max_memory_bytes"),
            ("timeout_ms", "max_timeout_ms"),
        ] {
            let profile_ceiling =
                profile_map[profile_name]
                    .as_i64()
                    .ok_or_else(|| ValidationError {
                        code: "E_PROFILE_INVALID",
                        detail: format!("missing {field_name} ceiling"),
                    })?;
            let operation_ceiling = descriptor.get(profile_name).and_then(Value::as_i64);
            let effective =
                operation_ceiling.map_or(profile_ceiling, |ceiling| ceiling.min(profile_ceiling));
            let requested = resources[field_name].as_i64().unwrap();
            if requested > effective {
                return fail("E_RESOURCE_LIMIT", format!("{op}.{field_name}"));
            }
        }

        let effects = task["effects"].as_object().unwrap();
        let retry = task["retry"].as_object().unwrap();
        let attempts = retry["max_attempts"].as_i64().unwrap();
        let backoff = retry["backoff_ms"].as_i64().unwrap();
        if attempts > descriptor["max_attempts"].as_i64().unwrap()
            || backoff > descriptor["max_backoff_ms"].as_i64().unwrap()
        {
            return fail("E_RETRY_POLICY", op);
        }
        let effect_class = effects["class"].as_str().unwrap();
        let key = &effects["idempotency_key"];
        if ["non_idempotent", "unknown"].contains(&effect_class) && attempts != 1 {
            return fail("E_RETRY_UNSAFE", op);
        }
        if ["read_only", "non_idempotent", "unknown"].contains(&effect_class) && !key.is_null() {
            return fail("E_EFFECT_KEY_INVALID", op);
        }
        if effect_class == "idempotent"
            && attempts > 1
            && (key.is_null() || key.as_str() == Some(""))
        {
            return fail("E_IDEMPOTENCY_KEY_REQUIRED", op);
        }
        if effect_class != descriptor["effect_class"].as_str().unwrap() {
            return fail("E_EFFECT_CLASS_MISMATCH", op);
        }
    }
    Ok(order)
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    fn pointer_parts(pointer: &str) -> Vec<String> {
        pointer
            .trim_start_matches('/')
            .split('/')
            .map(|part| part.replace("~1", "/").replace("~0", "~"))
            .collect()
    }

    fn set_pointer(root: &mut Value, pointer: &str, value: Value, insert: bool) {
        let parts = pointer_parts(pointer);
        let mut current = root;
        for part in &parts[..parts.len() - 1] {
            current = match current {
                Value::Array(array) => &mut array[part.parse::<usize>().unwrap()],
                Value::Object(map) => map.get_mut(part).unwrap(),
                _ => panic!("expected array or object at pointer segment {part}"),
            };
        }
        let leaf = parts.last().unwrap();
        if let Some(array) = current.as_array_mut() {
            let index = leaf.parse::<usize>().unwrap();
            if insert {
                array.insert(index, value);
            } else {
                array[index] = value;
            }
        } else {
            current.as_object_mut().unwrap().insert(leaf.clone(), value);
        }
    }

    fn generated(spec: &Value) -> Value {
        match spec["kind"].as_str().unwrap() {
            "nested_object" => {
                let mut value = json!({"leaf":"x"});
                for _ in 1..spec["depth"].as_u64().unwrap() {
                    value = json!({"n": value});
                }
                value
            }
            "utf8_string" => {
                json!({"value": "x".repeat(spec["utf8_bytes"].as_u64().unwrap() as usize)})
            }
            "array" => {
                json!({"values": vec![Value::Null; spec["count"].as_u64().unwrap() as usize]})
            }
            "aggregate_strings" => {
                let count = spec["count"].as_u64().unwrap() as usize;
                let each = spec["utf8_bytes_each"].as_u64().unwrap() as usize;
                let mut map = Map::new();
                for index in 0..count {
                    map.insert(format!("v{index}"), Value::String("x".repeat(each)));
                }
                Value::Object(map)
            }
            "task_array" => {
                let count = spec["count"].as_u64().unwrap() as usize;
                let template = json!({
                    "id":"t", "op":"a.b.v1", "depends_on":[], "inputs":{},
                    "resources":{"cpu_millis":1,"memory_bytes":1048576,"timeout_ms":1},
                    "effects":{"class":"read_only","idempotency_key":null},
                    "retry":{"max_attempts":1,"backoff_ms":0},
                    "cancel":{"mode":"cooperative","grace_ms":0},
                    "evidence":{"required":false,"media_type":"x"}
                });
                Value::Array(
                    (0..count)
                        .map(|index| {
                            let mut task = template.clone();
                            task["id"] = Value::String(format!("t{index}"));
                            task
                        })
                        .collect(),
                )
            }
            other => panic!("unknown generator {other}"),
        }
    }

    fn materialize(case: &Value, base: &Value) -> Vec<u8> {
        let mut document = case
            .get("document")
            .cloned()
            .unwrap_or_else(|| base.clone());
        if let Some(mutations) = case.get("mutations").and_then(Value::as_array) {
            for mutation in mutations {
                let op = mutation["op"].as_str().unwrap();
                if op == "raw_input" {
                    return mutation["value"].as_str().unwrap().as_bytes().to_vec();
                }
                let value = if op == "generate" {
                    generated(&mutation["generator"])
                } else {
                    mutation["value"].clone()
                };
                set_pointer(
                    &mut document,
                    mutation["path"].as_str().unwrap(),
                    value,
                    op == "add",
                );
            }
        }
        serde_json::to_vec(&document).unwrap()
    }

    #[test]
    fn all_python_semantic_corpus_cases_match() {
        let corpus: Value =
            serde_json::from_str(include_str!("../fex-0.1-validation-corpus.json")).unwrap();
        let base = corpus["cases"]
            .as_array()
            .unwrap()
            .iter()
            .find(|case| case["expect"] == "accept")
            .unwrap()["document"]
            .clone();
        let profiles = &corpus["capability_profiles"];
        for case in corpus["cases"].as_array().unwrap() {
            let raw = materialize(case, &base);
            let result = validate(&raw, profiles);
            if case["expect"] == "accept" {
                let expected: Vec<String> = case
                    .get("expected_order")
                    .and_then(Value::as_array)
                    .map(|items| {
                        items
                            .iter()
                            .map(|item| item.as_str().unwrap().to_owned())
                            .collect()
                    })
                    .unwrap_or_else(|| {
                        vec![
                            "hash".to_owned(),
                            "validate".to_owned(),
                            "finalize".to_owned(),
                        ]
                    });
                assert_eq!(result.unwrap(), expected, "{}", case["id"]);
            } else {
                let error = result.unwrap_err();
                assert_eq!(
                    error.code,
                    case["error"].as_str().unwrap(),
                    "{}: {}",
                    case["id"],
                    error.detail
                );
            }
        }
    }
}
