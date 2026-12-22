use std::borrow::Cow;

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::{PyBytes, PyDict, PyList};

use ::baseroute::multipart::{self, Event, Parser};

fn value_error(e: multipart::MultipartError) -> PyErr {
    PyValueError::new_err(e.to_string())
}

fn utf8(bytes: &[u8]) -> PyResult<&str> {
    std::str::from_utf8(bytes).map_err(|_| PyValueError::new_err("form field is not valid UTF-8"))
}

fn latin1(bytes: &[u8]) -> String {
    bytes.iter().map(|&b| b as char).collect()
}

/// A streaming `multipart/form-data` parser. Raises ValueError for a malformed body.
#[pyclass(module = "baseroute")]
pub struct MultipartParser {
    /// Boxed: the parser's SIMD searcher needs more alignment than Python objects get.
    inner: Box<Parser>,
}

#[pymethods]
impl MultipartParser {
    #[new]
    fn py_new(boundary: &[u8]) -> PyResult<Self> {
        Ok(MultipartParser {
            inner: Box::new(Parser::new(boundary).map_err(value_error)?),
        })
    }

    /// Parse the next chunk. Returns `(name, value)` for each complete field and
    /// `(name, filename, content_type, headers)` for the start of each file, followed by
    /// `bytes` of its contents and `None` at its end.
    fn feed<'py>(
        &mut self,
        py: Python<'py>,
        chunk: &Bound<'py, PyBytes>,
    ) -> PyResult<Bound<'py, PyList>> {
        let data = chunk.as_bytes();
        let out = PyList::empty(py);
        for event in self.inner.feed(data).map_err(value_error)? {
            match event {
                Event::Field { name, value } => out.append((utf8(&name)?, utf8(&value)?))?,
                Event::File {
                    name,
                    filename,
                    content_type,
                    headers,
                } => {
                    let headers: Vec<_> = headers
                        .iter()
                        .map(|(k, v)| (latin1(k), latin1(v)))
                        .collect();
                    out.append((
                        utf8(&name)?,
                        utf8(&filename)?,
                        latin1(&content_type),
                        headers,
                    ))?
                }
                Event::Data(Cow::Borrowed(part)) if part.len() == data.len() => {
                    out.append(chunk)?
                }
                Event::Data(part) => out.append(PyBytes::new(py, &part))?,
                Event::FileEnd => out.append(py.None())?,
            }
        }
        Ok(out)
    }

    /// Check the body had a boundary. Raises ValueError if not.
    fn finish(&self) -> PyResult<()> {
        self.inner.finish().map_err(value_error)
    }
}

/// Split a header such as `form-data; name="a"` into its lowercased value and parameters.
#[pyfunction]
pub fn parse_options_header<'py>(
    py: Python<'py>,
    value: &[u8],
) -> PyResult<(Bound<'py, PyBytes>, Bound<'py, PyDict>)> {
    let (media_type, options) = multipart::parse_options_header(value);
    let dict = PyDict::new(py);
    for (key, val) in options {
        dict.set_item(PyBytes::new(py, &key), PyBytes::new(py, &val))?;
    }
    Ok((PyBytes::new(py, &media_type), dict))
}
