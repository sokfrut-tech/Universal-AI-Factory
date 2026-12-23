//! Strict FEX JSON parser spike.
//! Rejects duplicate object keys before conversion to a map. This crate does not
//! perform FEX semantic validation or execute capabilities.

use serde::de::{DeserializeSeed, MapAccess, SeqAccess, Visitor};
use serde::Deserializer;
use serde_json::{Map, Number, Value};
use std::fmt;

mod semantic;
pub use semantic::{validate, ValidationError};

pub const MAX_DOCUMENT_BYTES: usize = 2 * 1024 * 1024;
pub const MAX_JSON_DEPTH: usize = 64;

#[derive(Clone, Copy)]
struct StrictSeed {
    depth: usize,
}

impl<'de> DeserializeSeed<'de> for StrictSeed {
    type Value = Value;

    fn deserialize<D>(self, deserializer: D) -> Result<Self::Value, D::Error>
    where
        D: Deserializer<'de>,
    {
        deserializer.deserialize_any(StrictVisitor { depth: self.depth })
    }
}

struct StrictVisitor {
    depth: usize,
}

impl<'de> Visitor<'de> for StrictVisitor {
    type Value = Value;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("a JSON value")
    }

    fn visit_unit<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }

    fn visit_none<E>(self) -> Result<Value, E> {
        Ok(Value::Null)
    }

    fn visit_bool<E>(self, value: bool) -> Result<Value, E> {
        Ok(Value::Bool(value))
    }

    fn visit_i64<E>(self, value: i64) -> Result<Value, E> {
        Ok(Value::Number(Number::from(value)))
    }

    fn visit_u64<E>(self, value: u64) -> Result<Value, E> {
        Ok(Value::Number(Number::from(value)))
    }

    fn visit_f64<E>(self, value: f64) -> Result<Value, E>
    where
        E: serde::de::Error,
    {
        Number::from_f64(value)
            .map(Value::Number)
            .ok_or_else(|| E::custom("non-finite JSON number"))
    }

    fn visit_str<E>(self, value: &str) -> Result<Value, E> {
        Ok(Value::String(value.to_owned()))
    }

    fn visit_string<E>(self, value: String) -> Result<Value, E> {
        Ok(Value::String(value))
    }

    fn visit_seq<A>(self, mut seq: A) -> Result<Value, A::Error>
    where
        A: SeqAccess<'de>,
    {
        if self.depth > MAX_JSON_DEPTH {
            return Err(serde::de::Error::custom("FEX JSON nesting limit exceeded"));
        }
        let mut values = Vec::new();
        while let Some(value) = seq.next_element_seed(StrictSeed {
            depth: self.depth + 1,
        })? {
            values.push(value);
        }
        Ok(Value::Array(values))
    }

    fn visit_map<A>(self, mut map: A) -> Result<Value, A::Error>
    where
        A: MapAccess<'de>,
    {
        if self.depth > MAX_JSON_DEPTH {
            return Err(serde::de::Error::custom("FEX JSON nesting limit exceeded"));
        }
        let mut values = Map::new();
        while let Some(key) = map.next_key::<String>()? {
            if values.contains_key(&key) {
                return Err(serde::de::Error::custom(format!(
                    "duplicate JSON object key: {key}"
                )));
            }
            let value = map.next_value_seed(StrictSeed {
                depth: self.depth + 1,
            })?;
            values.insert(key, value);
        }
        Ok(Value::Object(values))
    }
}

/// Parse UTF-8 JSON while rejecting duplicate keys at every nesting level.
pub fn parse_strict(input: &[u8]) -> Result<Value, String> {
    if input.len() > MAX_DOCUMENT_BYTES {
        return Err("FEX document byte limit exceeded".to_owned());
    }
    if input.starts_with(&[0xEF, 0xBB, 0xBF]) {
        return Err("UTF-8 BOM is not permitted".to_owned());
    }

    let mut deserializer = serde_json::Deserializer::from_slice(input);
    let value = StrictSeed { depth: 0 }
        .deserialize(&mut deserializer)
        .map_err(|error| error.to_string())?;
    deserializer.end().map_err(|error| error.to_string())?;

    if !value.is_object() {
        return Err("FEX document root must be an object".to_owned());
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn shared_parser_fixtures_match_expected_acceptance() {
        let fixtures: Value = serde_json::from_str(include_str!("../parser-cases.json")).unwrap();
        for case in fixtures["cases"].as_array().unwrap() {
            let id = case["id"].as_str().unwrap();
            let input = if let Some(raw) = case["raw"].as_str() {
                raw.as_bytes().to_vec()
            } else {
                let hex = case["hex"].as_str().unwrap();
                (0..hex.len())
                    .step_by(2)
                    .map(|index| u8::from_str_radix(&hex[index..index + 2], 16).unwrap())
                    .collect()
            };
            assert_eq!(
                parse_strict(&input).is_ok(),
                case["accept"].as_bool().unwrap(),
                "{id}"
            );
        }
    }

    #[test]
    fn rejects_duplicate_keys() {
        assert!(parse_strict(br#"{"a":1,"a":2}"#).is_err());
    }

    #[test]
    fn rejects_duplicate_keys_after_unicode_escape_decoding() {
        assert!(parse_strict(br#"{"fex_version":"0.1","\u0066ex_version":"0.1"}"#).is_err());
    }

    #[test]
    fn rejects_nested_duplicate_keys() {
        assert!(parse_strict(br#"{"outer":{"x":1,"x":2}}"#).is_err());
    }

    #[test]
    fn accepts_signed_64_bit_boundaries_without_rounding() {
        let value =
            parse_strict(br#"{"min":-9223372036854775808,"max":9223372036854775807}"#).unwrap();
        assert_eq!(value["min"].as_i64(), Some(i64::MIN));
        assert_eq!(value["max"].as_i64(), Some(i64::MAX));
    }

    #[test]
    fn preserves_float_for_later_semantic_rejection() {
        let value = parse_strict(br#"{"value":1.25}"#).unwrap();
        assert_eq!(value["value"].as_f64(), Some(1.25));
    }

    #[test]
    fn rejects_invalid_utf8() {
        assert!(parse_strict(b"{\"x\":\"\xff\"}").is_err());
    }

    #[test]
    fn rejects_bom() {
        assert!(parse_strict(b"\xEF\xBB\xBF{}").is_err());
    }

    #[test]
    fn rejects_trailing_tokens() {
        assert!(parse_strict(br#"{} {}"#).is_err());
    }

    #[test]
    fn rejects_non_object_root() {
        assert!(parse_strict(br#"[]"#).is_err());
    }

    #[test]
    fn enforces_document_size() {
        let input = vec![b' '; MAX_DOCUMENT_BYTES + 1];
        assert!(parse_strict(&input).is_err());
    }

    #[test]
    fn enforces_nesting_limit() {
        let input = format!(
            "{{\"x\":{}0{}}}",
            "[".repeat(MAX_JSON_DEPTH + 1),
            "]".repeat(MAX_JSON_DEPTH + 1)
        );
        assert!(parse_strict(input.as_bytes()).is_err());
    }
}
