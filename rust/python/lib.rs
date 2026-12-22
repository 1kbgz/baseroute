use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyMapping, PyString, PyTuple};

use ::baseroute::{Converter, Dialect, Pattern, PatternError, Value};

fn value_error(e: PatternError) -> PyErr {
    PyValueError::new_err(e.to_string())
}

/// A parsed path template such as `/users/{id:int}`.
#[pyclass(frozen, module = "baseroute")]
pub struct PathPattern {
    inner: Pattern,
    /// Parameter names as Python strings, made once so `convert` does not build them on every call.
    names: Vec<(Py<PyString>, Converter)>,
}

#[pymethods]
impl PathPattern {
    #[new]
    fn py_new(py: Python<'_>, template: &str) -> PyResult<Self> {
        let inner = Pattern::parse(template).map_err(value_error)?;
        let names = inner
            .params()
            .into_iter()
            .map(|(name, converter)| (PyString::intern(py, name).unbind(), converter))
            .collect();
        Ok(PathPattern { inner, names })
    }

    #[getter]
    fn template(&self) -> &str {
        self.inner.template()
    }

    /// `(name, converter)` pairs in path order.
    #[getter]
    fn params(&self) -> Vec<(String, &'static str)> {
        self.inner
            .params()
            .into_iter()
            .map(|(n, c)| (n.to_string(), c.name()))
            .collect()
    }

    /// Render in a framework's routing syntax: starlette, fastapi, falcon, flask, robyn or tornado.
    fn render(&self, dialect: &str) -> PyResult<String> {
        Ok(self
            .inner
            .render(Dialect::parse(dialect).map_err(value_error)?))
    }

    /// Convert raw string parameters to typed values, or return None if any fails to convert.
    fn convert<'py>(
        &self,
        py: Python<'py>,
        raw: &Bound<'py, PyMapping>,
    ) -> PyResult<Option<Bound<'py, PyDict>>> {
        let out = PyDict::new(py);
        for (name, converter) in &self.names {
            let name = name.bind(py);
            let Ok(value) = raw.get_item(name) else {
                return Ok(None);
            };
            let text = value.str()?;
            let Some(value) = Pattern::convert_one(*converter, &text.to_cow()?) else {
                return Ok(None);
            };
            match value {
                Value::Str(s) => out.set_item(name, s)?,
                Value::Int(i) => out.set_item(name, i)?,
                Value::Float(f) => out.set_item(name, f)?,
                Value::Uuid(s) => {
                    out.set_item(name, py.import("uuid")?.getattr("UUID")?.call1((s,))?)?
                }
            }
        }
        Ok(Some(out))
    }

    fn __repr__(&self) -> String {
        format!("PathPattern({:?})", self.inner.template())
    }
}

/// Join a router prefix and a route path.
#[pyfunction]
fn join(prefix: &str, path: &str) -> String {
    ::baseroute::join(prefix, path)
}

/// Split a query string into decoded `(name, value)` pairs, as `parse_qsl(query, keep_blank_values=True)` does.
#[pyfunction]
fn parse_query<'py>(py: Python<'py>, query: &Bound<'py, PyString>) -> PyResult<Bound<'py, PyList>> {
    PyList::new(py, ::baseroute::parse_query(&query.to_cow()?))
}

/// Decode already-split `(name, value)` pairs, as `parse_query` decodes the pairs it splits.
#[pyfunction]
fn unquote_pairs<'py>(
    py: Python<'py>,
    pairs: Vec<(Bound<'py, PyString>, Bound<'py, PyString>)>,
) -> PyResult<Bound<'py, PyList>> {
    let mut decoded = Vec::with_capacity(pairs.len());
    for (name, value) in &pairs {
        decoded.push((
            ::baseroute::unquote_plus(&name.to_cow()?).into_owned(),
            ::baseroute::unquote_plus(&value.to_cow()?).into_owned(),
        ));
    }
    PyList::new(py, decoded)
}

/// Nesting deeper than this goes to Python's encoder, which reports cycles and recursion itself.
const MAX_JSON_DEPTH: usize = 64;

/// Write `value` as compact JSON. Returns false for anything this encoder leaves to Python's.
fn write_json(out: &mut Vec<u8>, value: &Bound<'_, PyAny>, depth: usize) -> PyResult<bool> {
    if value.is_none() {
        out.extend_from_slice(b"null");
    } else if let Ok(b) = value.cast::<PyBool>() {
        out.extend_from_slice(if b.is_true() { b"true" } else { b"false" });
    } else if let Ok(s) = value.cast::<PyString>() {
        let Ok(text) = s.to_cow() else {
            return Ok(false);
        };
        ::baseroute::write_json_str(out, &text);
    } else if value.is_instance_of::<PyInt>() {
        match value.extract::<i64>() {
            Ok(i) => out.extend_from_slice(i.to_string().as_bytes()),
            Err(_) => return Ok(false),
        }
    } else if value.is_exact_instance_of::<PyFloat>() {
        let f = value.cast::<PyFloat>()?.value();
        if f.is_nan() {
            out.extend_from_slice(b"NaN");
        } else if f.is_infinite() {
            out.extend_from_slice(if f > 0.0 { b"Infinity" } else { b"-Infinity" });
        } else {
            // Python's repr picks the closest of the shortest round-trip forms, which Rust's formatting does not always
            out.extend_from_slice(value.repr()?.to_cow()?.as_bytes());
        }
    } else if depth >= MAX_JSON_DEPTH {
        return Ok(false);
    } else if value.is_exact_instance_of::<PyDict>() {
        let dict = value.cast::<PyDict>()?;
        out.push(b'{');
        for (i, (key, item)) in dict.iter().enumerate() {
            if i > 0 {
                out.push(b',');
            }
            let Ok(key) = key.cast::<PyString>() else {
                return Ok(false);
            };
            let Ok(key) = key.to_cow() else {
                return Ok(false);
            };
            ::baseroute::write_json_str(out, &key);
            out.push(b':');
            if !write_json(out, &item, depth + 1)? {
                return Ok(false);
            }
        }
        out.push(b'}');
    } else if let Ok(list) = value.cast::<PyList>() {
        out.push(b'[');
        for (i, item) in list.iter().enumerate() {
            if i > 0 {
                out.push(b',');
            }
            if !write_json(out, &item, depth + 1)? {
                return Ok(false);
            }
        }
        out.push(b']');
    } else if let Ok(tuple) = value.cast::<PyTuple>() {
        out.push(b'[');
        for (i, item) in tuple.iter().enumerate() {
            if i > 0 {
                out.push(b',');
            }
            if !write_json(out, &item, depth + 1)? {
                return Ok(false);
            }
        }
        out.push(b']');
    } else {
        return Ok(false);
    }
    Ok(true)
}

/// Encode `value` as `json.dumps(value, separators=(",", ":"), ensure_ascii=False).encode()` would,
/// or return None when it holds something left to Python's encoder: types other than dict, list,
/// tuple, str, int, float, bool and None, dict and float subclasses, non-string keys, integers beyond 64 bits,
/// strings with lone surrogates, and deep nesting.
#[pyfunction]
fn dumps<'py>(py: Python<'py>, value: &Bound<'py, PyAny>) -> PyResult<Option<Bound<'py, PyBytes>>> {
    let mut out = Vec::with_capacity(64);
    Ok(write_json(&mut out, value, 0)?.then(|| PyBytes::new(py, &out)))
}

#[pymodule]
fn baseroute(m: &Bound<PyModule>) -> PyResult<()> {
    m.add_class::<PathPattern>()?;
    m.add_function(wrap_pyfunction!(join, m)?)?;
    m.add_function(wrap_pyfunction!(parse_query, m)?)?;
    m.add_function(wrap_pyfunction!(dumps, m)?)?;
    m.add_function(wrap_pyfunction!(unquote_pairs, m)?)?;
    Ok(())
}
