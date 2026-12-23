use std::borrow::Cow;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyList, PyMapping, PyString};

use ::baseroute::{Converter, Dialect, Pattern, PatternError, Value};

mod multipart;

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
    fn decode<'py>(s: Bound<'py, PyString>) -> PyResult<Bound<'py, PyString>> {
        let text = s.to_cow()?;
        Ok(match ::baseroute::unquote_plus(&text) {
            Cow::Borrowed(_) => s.clone(),
            Cow::Owned(d) => PyString::new(s.py(), &d),
        })
    }
    let mut decoded = Vec::with_capacity(pairs.len());
    for (name, value) in pairs {
        decoded.push((decode(name)?, decode(value)?));
    }
    PyList::new(py, decoded)
}

#[pymodule]
fn baseroute(m: &Bound<PyModule>) -> PyResult<()> {
    m.add_class::<PathPattern>()?;
    m.add_class::<multipart::MultipartParser>()?;
    m.add("FormLimitError", m.py().get_type::<multipart::FormLimitError>())?;
    m.add_function(wrap_pyfunction!(multipart::parse_options_header, m)?)?;
    m.add_function(wrap_pyfunction!(join, m)?)?;
    m.add_function(wrap_pyfunction!(parse_query, m)?)?;
    m.add_function(wrap_pyfunction!(unquote_pairs, m)?)?;
    Ok(())
}
