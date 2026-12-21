use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyDict, PyMapping};

use ::baseroute::{Dialect, Pattern, PatternError, Value};

fn value_error(e: PatternError) -> PyErr {
    PyValueError::new_err(e.to_string())
}

/// A parsed path template such as `/users/{id:int}`.
#[pyclass(frozen, module = "baseroute")]
pub struct PathPattern {
    inner: Pattern,
}

#[pymethods]
impl PathPattern {
    #[new]
    fn py_new(template: &str) -> PyResult<Self> {
        Ok(PathPattern {
            inner: Pattern::parse(template).map_err(value_error)?,
        })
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
        let mut strings = Vec::new();
        for (name, _) in self.inner.params() {
            match raw.get_item(name) {
                Ok(v) => strings.push((name, v.str()?.to_string())),
                Err(_) => return Ok(None),
            }
        }
        let converted = self.inner.convert(|name| {
            strings
                .iter()
                .find(|(n, _)| *n == name)
                .map(|(_, v)| v.as_str())
        });
        let Some(values) = converted else {
            return Ok(None);
        };
        let out = PyDict::new(py);
        for (name, value) in values {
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

#[pymodule]
fn baseroute(m: &Bound<PyModule>) -> PyResult<()> {
    m.add_class::<PathPattern>()?;
    m.add_function(wrap_pyfunction!(join, m)?)?;
    Ok(())
}
