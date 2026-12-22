//! Path templates for baseroute.
//!
//! A template such as `/users/{id:int}/files/{rest:path}` is parsed once, rendered
//! into each web framework's own routing syntax, and used to convert the raw string
//! parameters a framework hands back into typed values.

use std::borrow::Cow;
use std::collections::HashSet;
use std::fmt;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Converter {
    Str,
    Int,
    Float,
    Uuid,
    Path,
}

impl Converter {
    fn parse(name: &str) -> Result<Self, PatternError> {
        match name {
            "" | "str" => Ok(Converter::Str),
            "int" => Ok(Converter::Int),
            "float" => Ok(Converter::Float),
            "uuid" => Ok(Converter::Uuid),
            "path" => Ok(Converter::Path),
            other => Err(PatternError::UnknownConverter(other.to_string())),
        }
    }

    pub fn name(&self) -> &'static str {
        match self {
            Converter::Str => "str",
            Converter::Int => "int",
            Converter::Float => "float",
            Converter::Uuid => "uuid",
            Converter::Path => "path",
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum Segment {
    Literal(String),
    Param { name: String, converter: Converter },
}

/// The routing syntaxes baseroute can render a template into.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Dialect {
    /// `{name}` / `{name:path}` (Starlette, FastAPI, Falcon)
    Brace,
    /// `<name>` / `<path:name>` (Flask, Werkzeug)
    Angle,
    /// `:name` / `*name` (Robyn)
    Colon,
    /// `(?P<name>[^/]+)` / `(?P<name>.+)` (Tornado)
    Regex,
    /// `{name}` / `{name:.+}` (aiohttp)
    BraceRegex,
    /// `{name:str}` / `{name:path}` (Litestar)
    Typed,
}

impl Dialect {
    pub fn parse(name: &str) -> Result<Self, PatternError> {
        match name {
            "starlette" | "fastapi" | "falcon" | "brace" => Ok(Dialect::Brace),
            "flask" | "werkzeug" | "angle" => Ok(Dialect::Angle),
            "robyn" | "colon" => Ok(Dialect::Colon),
            "tornado" | "regex" => Ok(Dialect::Regex),
            "aiohttp" => Ok(Dialect::BraceRegex),
            "litestar" | "typed" => Ok(Dialect::Typed),
            other => Err(PatternError::UnknownDialect(other.to_string())),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub enum PatternError {
    MissingLeadingSlash,
    UnknownConverter(String),
    UnknownDialect(String),
    InvalidName(String),
    DuplicateName(String),
    PartialSegment(String),
    PathNotLast(String),
}

impl fmt::Display for PatternError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            PatternError::MissingLeadingSlash => write!(f, "path must start with '/'"),
            PatternError::UnknownConverter(c) => write!(
                f,
                "unknown converter '{c}' (expected str, int, float, uuid or path)"
            ),
            PatternError::UnknownDialect(d) => write!(f, "unknown dialect '{d}'"),
            PatternError::InvalidName(n) => write!(f, "invalid parameter name '{n}'"),
            PatternError::DuplicateName(n) => write!(f, "duplicate parameter name '{n}'"),
            PatternError::PartialSegment(s) => {
                write!(f, "parameters must fill a whole segment, got '{s}'")
            }
            PatternError::PathNotLast(n) => {
                write!(f, "path parameter '{n}' must be the last segment")
            }
        }
    }
}

impl std::error::Error for PatternError {}

/// A typed parameter value.
#[derive(Clone, Debug, PartialEq)]
pub enum Value {
    Str(String),
    Int(i64),
    Float(f64),
    /// Canonical lowercase hyphenated form.
    Uuid(String),
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Pattern {
    template: String,
    segments: Vec<Segment>,
}

fn is_identifier(name: &str) -> bool {
    let mut chars = name.chars();
    match chars.next() {
        Some(c) if c == '_' || c.is_ascii_alphabetic() => {
            chars.all(|c| c == '_' || c.is_ascii_alphanumeric())
        }
        _ => false,
    }
}

fn escape_regex(literal: &str) -> String {
    let mut out = String::with_capacity(literal.len());
    for c in literal.chars() {
        if "\\.+*?()|[]{}^$#&-~".contains(c) {
            out.push('\\');
        }
        out.push(c);
    }
    out
}

fn parse_uuid(raw: &str) -> Option<String> {
    let bytes = raw.as_bytes();
    if bytes.len() != 36 {
        return None;
    }
    for (i, b) in bytes.iter().enumerate() {
        let ok = match i {
            8 | 13 | 18 | 23 => *b == b'-',
            _ => b.is_ascii_hexdigit(),
        };
        if !ok {
            return None;
        }
    }
    Some(raw.to_ascii_lowercase())
}

fn parse_float(raw: &str) -> Option<f64> {
    let (whole, frac) = match raw.split_once('.') {
        Some((w, f)) => (w, Some(f)),
        None => (raw, None),
    };
    let digits = |s: &str| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit());
    if !digits(whole) || frac.is_some_and(|f| !digits(f)) {
        return None;
    }
    raw.parse().ok()
}

impl Pattern {
    pub fn parse(template: &str) -> Result<Self, PatternError> {
        if !template.starts_with('/') {
            return Err(PatternError::MissingLeadingSlash);
        }
        let mut segments = Vec::new();
        let mut seen = HashSet::new();
        let parts: Vec<&str> = template[1..].split('/').collect();
        let count = parts.len();
        for (i, part) in parts.into_iter().enumerate() {
            if part.contains('{') || part.contains('}') {
                if !(part.starts_with('{') && part.ends_with('}'))
                    || part[1..part.len() - 1].contains(['{', '}'])
                {
                    return Err(PatternError::PartialSegment(part.to_string()));
                }
                let inner = &part[1..part.len() - 1];
                let (name, converter) = match inner.split_once(':') {
                    Some((n, c)) => (n, Converter::parse(c)?),
                    None => (inner, Converter::Str),
                };
                if !is_identifier(name) {
                    return Err(PatternError::InvalidName(name.to_string()));
                }
                if !seen.insert(name.to_string()) {
                    return Err(PatternError::DuplicateName(name.to_string()));
                }
                if converter == Converter::Path && i != count - 1 {
                    return Err(PatternError::PathNotLast(name.to_string()));
                }
                segments.push(Segment::Param {
                    name: name.to_string(),
                    converter,
                });
            } else {
                segments.push(Segment::Literal(part.to_string()));
            }
        }
        // "/" parses as a single empty literal
        if segments == [Segment::Literal(String::new())] {
            segments.clear();
        }
        Ok(Pattern {
            template: template.to_string(),
            segments,
        })
    }

    pub fn template(&self) -> &str {
        &self.template
    }

    pub fn segments(&self) -> &[Segment] {
        &self.segments
    }

    pub fn params(&self) -> Vec<(&str, Converter)> {
        self.segments
            .iter()
            .filter_map(|s| match s {
                Segment::Param { name, converter } => Some((name.as_str(), *converter)),
                Segment::Literal(_) => None,
            })
            .collect()
    }

    /// Render this template in a framework's routing syntax. Every parameter is
    /// rendered untyped (except `path`, which must match slashes) so conversion
    /// happens in one place, [`Pattern::convert`], whatever the framework.
    pub fn render(&self, dialect: Dialect) -> String {
        let mut out = String::new();
        for segment in &self.segments {
            out.push('/');
            match (segment, dialect) {
                (Segment::Literal(l), Dialect::Regex) => out.push_str(&escape_regex(l)),
                (Segment::Literal(l), _) => out.push_str(l),
                (Segment::Param { name, converter }, _) => {
                    let path = *converter == Converter::Path;
                    let rendered = match (dialect, path) {
                        (Dialect::Brace, false) => format!("{{{name}}}"),
                        (Dialect::Brace, true) => format!("{{{name}:path}}"),
                        (Dialect::Angle, false) => format!("<{name}>"),
                        (Dialect::Angle, true) => format!("<path:{name}>"),
                        (Dialect::Colon, false) => format!(":{name}"),
                        (Dialect::Colon, true) => format!("*{name}"),
                        (Dialect::Regex, false) => format!("(?P<{name}>[^/]+)"),
                        (Dialect::Regex, true) => format!("(?P<{name}>.+)"),
                        (Dialect::BraceRegex, false) => format!("{{{name}}}"),
                        (Dialect::BraceRegex, true) => format!("{{{name}:.+}}"),
                        (Dialect::Typed, false) => format!("{{{name}:str}}"),
                        (Dialect::Typed, true) => format!("{{{name}:path}}"),
                    };
                    out.push_str(&rendered);
                }
            }
        }
        if out.is_empty() {
            out.push('/');
        }
        if dialect == Dialect::Regex {
            out.push('$');
        }
        out
    }

    /// Convert one raw parameter. `None` means the value does not satisfy the
    /// converter, which callers should treat as "route did not match".
    pub fn convert_one(converter: Converter, raw: &str) -> Option<Value> {
        match converter {
            Converter::Str => {
                (!raw.is_empty() && !raw.contains('/')).then(|| Value::Str(raw.to_string()))
            }
            Converter::Path => Some(Value::Str(raw.to_string())),
            Converter::Int => {
                if raw.is_empty() || !raw.bytes().all(|b| b.is_ascii_digit()) {
                    return None;
                }
                raw.parse().ok().map(Value::Int)
            }
            Converter::Float => parse_float(raw).map(Value::Float),
            Converter::Uuid => parse_uuid(raw).map(Value::Uuid),
        }
    }

    /// Convert every parameter, looking raw values up with `get`.
    pub fn convert<'a, F>(&self, mut get: F) -> Option<Vec<(String, Value)>>
    where
        F: FnMut(&str) -> Option<&'a str>,
    {
        self.params()
            .into_iter()
            .map(|(name, converter)| {
                let raw = get(name)?;
                Self::convert_one(converter, raw).map(|v| (name.to_string(), v))
            })
            .collect()
    }
}

/// Join a router prefix and a route path.
pub fn join(prefix: &str, path: &str) -> String {
    let prefix = prefix.trim_end_matches('/');
    if prefix.is_empty() {
        return if path.is_empty() {
            "/".to_string()
        } else {
            path.to_string()
        };
    }
    if path.is_empty() || path == "/" {
        return prefix.to_string();
    }
    format!("{prefix}{path}")
}

/// Split a query string into decoded `(name, value)` pairs, as Python's
/// `urllib.parse.parse_qsl(query, keep_blank_values=True)` does: fields are
/// separated by `&`, empty fields are skipped, a field without `=` has an empty
/// value, and `+` and `%XX` escapes are decoded, with invalid UTF-8 replaced.
pub fn parse_query(query: &str) -> Vec<(Cow<'_, str>, Cow<'_, str>)> {
    query
        .split('&')
        .filter(|field| !field.is_empty())
        .map(|field| {
            let (name, value) = field.split_once('=').unwrap_or((field, ""));
            (unquote_plus(name), unquote_plus(value))
        })
        .collect()
}

/// Decode `+` and `%XX` escapes as Python's `urllib.parse.unquote_plus` does, replacing invalid UTF-8.
pub fn unquote_plus(raw: &str) -> Cow<'_, str> {
    if !raw.bytes().any(|b| b == b'%' || b == b'+') {
        return Cow::Borrowed(raw);
    }
    let bytes = raw.as_bytes();
    let hex = |i: usize| bytes.get(i).and_then(|&b| (b as char).to_digit(16));
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match (bytes[i], hex(i + 1), hex(i + 2)) {
            (b'+', _, _) => out.push(b' '),
            (b'%', Some(hi), Some(lo)) => {
                out.push((hi * 16 + lo) as u8);
                i += 2;
            }
            (b, _, _) => out.push(b),
        }
        i += 1;
    }
    Cow::Owned(String::from_utf8_lossy(&out).into_owned())
}

/// Append `text` as a JSON string, escaped as Python's `json` does with `ensure_ascii=False`:
/// quotes, backslashes and control characters are escaped, everything else is written as is.
pub fn write_json_str(out: &mut Vec<u8>, text: &str) {
    out.push(b'"');
    let bytes = text.as_bytes();
    let mut start = 0;
    for (i, &b) in bytes.iter().enumerate() {
        let escape: &[u8] = match b {
            b'"' => b"\\\"",
            b'\\' => b"\\\\",
            b'\n' => b"\\n",
            b'\r' => b"\\r",
            b'\t' => b"\\t",
            0x08 => b"\\b",
            0x0c => b"\\f",
            0..=0x1f => b"",
            _ => continue,
        };
        out.extend_from_slice(&bytes[start..i]);
        if escape.is_empty() {
            out.extend_from_slice(format!("\\u{b:04x}").as_bytes());
        } else {
            out.extend_from_slice(escape);
        }
        start = i + 1;
    }
    out.extend_from_slice(&bytes[start..]);
    out.push(b'"');
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parse_params() {
        let p = Pattern::parse("/users/{id:int}/files/{rest:path}").unwrap();
        assert_eq!(
            p.params(),
            vec![("id", Converter::Int), ("rest", Converter::Path)]
        );
        assert_eq!(p.template(), "/users/{id:int}/files/{rest:path}");
    }

    #[test]
    fn parse_root() {
        let p = Pattern::parse("/").unwrap();
        assert!(p.segments().is_empty());
        assert_eq!(p.render(Dialect::Brace), "/");
        assert_eq!(p.render(Dialect::Regex), "/$");
    }

    #[test]
    fn parse_errors() {
        assert_eq!(
            Pattern::parse("users"),
            Err(PatternError::MissingLeadingSlash)
        );
        assert_eq!(
            Pattern::parse("/{id:bogus}"),
            Err(PatternError::UnknownConverter("bogus".into()))
        );
        assert_eq!(
            Pattern::parse("/{1id}"),
            Err(PatternError::InvalidName("1id".into()))
        );
        assert_eq!(
            Pattern::parse("/{a}/{a}"),
            Err(PatternError::DuplicateName("a".into()))
        );
        assert_eq!(
            Pattern::parse("/file-{id}"),
            Err(PatternError::PartialSegment("file-{id}".into()))
        );
        assert_eq!(
            Pattern::parse("/{rest:path}/x"),
            Err(PatternError::PathNotLast("rest".into()))
        );
    }

    #[test]
    fn render_dialects() {
        let p = Pattern::parse("/v1.0/users/{id:int}/{rest:path}").unwrap();
        assert_eq!(p.render(Dialect::Brace), "/v1.0/users/{id}/{rest:path}");
        assert_eq!(p.render(Dialect::Angle), "/v1.0/users/<id>/<path:rest>");
        assert_eq!(p.render(Dialect::Colon), "/v1.0/users/:id/*rest");
        assert_eq!(
            p.render(Dialect::Regex),
            r"/v1\.0/users/(?P<id>[^/]+)/(?P<rest>.+)$"
        );
        assert_eq!(p.render(Dialect::BraceRegex), "/v1.0/users/{id}/{rest:.+}");
        assert_eq!(p.render(Dialect::Typed), "/v1.0/users/{id:str}/{rest:path}");
    }

    #[test]
    fn dialect_names() {
        assert_eq!(Dialect::parse("fastapi").unwrap(), Dialect::Brace);
        assert_eq!(Dialect::parse("flask").unwrap(), Dialect::Angle);
        assert_eq!(Dialect::parse("robyn").unwrap(), Dialect::Colon);
        assert_eq!(Dialect::parse("tornado").unwrap(), Dialect::Regex);
        assert_eq!(Dialect::parse("aiohttp").unwrap(), Dialect::BraceRegex);
        assert_eq!(Dialect::parse("litestar").unwrap(), Dialect::Typed);
        assert!(Dialect::parse("django").is_err());
    }

    #[test]
    fn convert_values() {
        assert_eq!(
            Pattern::convert_one(Converter::Int, "42"),
            Some(Value::Int(42))
        );
        assert_eq!(Pattern::convert_one(Converter::Int, "-1"), None);
        assert_eq!(
            Pattern::convert_one(Converter::Int, "99999999999999999999"),
            None
        );
        assert_eq!(
            Pattern::convert_one(Converter::Float, "1.5"),
            Some(Value::Float(1.5))
        );
        assert_eq!(
            Pattern::convert_one(Converter::Float, "3"),
            Some(Value::Float(3.0))
        );
        assert_eq!(Pattern::convert_one(Converter::Float, "1."), None);
        assert_eq!(Pattern::convert_one(Converter::Float, "nan"), None);
        assert_eq!(Pattern::convert_one(Converter::Str, ""), None);
        assert_eq!(
            Pattern::convert_one(Converter::Path, "a/b"),
            Some(Value::Str("a/b".into()))
        );
        assert_eq!(
            Pattern::convert_one(Converter::Uuid, "12345678-ABCD-1234-abcd-1234567890AB"),
            Some(Value::Uuid("12345678-abcd-1234-abcd-1234567890ab".into()))
        );
        assert_eq!(Pattern::convert_one(Converter::Uuid, "not-a-uuid"), None);
    }

    #[test]
    fn convert_all() {
        let p = Pattern::parse("/users/{id:int}/{name}").unwrap();
        let got = p.convert(|n| match n {
            "id" => Some("7"),
            "name" => Some("bob"),
            _ => None,
        });
        assert_eq!(
            got,
            Some(vec![
                ("id".into(), Value::Int(7)),
                ("name".into(), Value::Str("bob".into()))
            ])
        );
        assert_eq!(p.convert(|_| Some("x")), None);
        assert_eq!(p.convert(|_| None), None);
    }

    #[test]
    fn join_prefix() {
        assert_eq!(join("", "/a"), "/a");
        assert_eq!(join("", ""), "/");
        assert_eq!(join("/api/", "/a"), "/api/a");
        assert_eq!(join("/api", "/"), "/api");
        assert_eq!(join("/", "/a"), "/a");
    }

    #[test]
    fn parse_query_pairs() {
        assert!(parse_query("").is_empty());
        assert_eq!(
            parse_query("a=1&&b=&c&=v&k==v"),
            vec![
                ("a".into(), "1".into()),
                ("b".into(), "".into()),
                ("c".into(), "".into()),
                ("".into(), "v".into()),
                ("k".into(), "=v".into())
            ]
        );
        assert_eq!(
            parse_query("x=a+b%2Bc&y=%C3%a9&z=%E9&w=%zz%4"),
            vec![
                ("x".into(), "a b+c".into()),
                ("y".into(), "\u{e9}".into()),
                ("z".into(), "\u{fffd}".into()),
                ("w".into(), "%zz%4".into())
            ]
        );
        assert!(matches!(
            parse_query("q=blue")[0],
            (Cow::Borrowed(_), Cow::Borrowed(_))
        ));
    }

    #[test]
    fn json_strings_escape_as_python_does() {
        let mut out = Vec::new();
        write_json_str(&mut out, "a\"b\\c\n\r\t\u{8}\u{c}\u{1}\u{1f} é\u{2028}");
        assert_eq!(
            String::from_utf8(out).unwrap(),
            "\"a\\\"b\\\\c\\n\\r\\t\\b\\f\\u0001\\u001f é\u{2028}\""
        );
    }
}
