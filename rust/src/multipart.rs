//! Streaming `multipart/form-data` parsing.
//!
//! A [`Parser`] is fed the body in chunks. It returns each form field whole once its part
//! ends, and the contents of each file as they arrive, so memory stays bounded by the
//! fields and the chunk size. Between chunks it holds back only a possible partial boundary.
//! [`Limits`] cap the number of fields and files and the size of each field, and the parser
//! stops with an error at the first chunk that crosses one.
//!
//! The grammar follows python-multipart's parser: CR and LF before the first boundary are
//! skipped, a preamble before the first boundary and an epilogue after the last one are
//! ignored, spaces and tabs may pad a boundary line, and a body that ends early keeps the
//! parts completed before the end.

use std::borrow::Cow;
use std::fmt;

use memchr::{memchr, memmem, memrchr};

/// Longest boundary accepted. RFC 2046 recommends at most 70 bytes.
pub const MAX_BOUNDARY_LENGTH: usize = 256;
/// Most headers one part may have.
pub const MAX_HEADER_COUNT: usize = 8;
/// Longest header line in a part, without its CRLF.
pub const MAX_HEADER_SIZE: usize = 4096 + 128;

/// Raw `(name, value)` pairs: a part's headers or a header's parameters.
pub type Pairs = Vec<(Vec<u8>, Vec<u8>)>;

/// Limits on one form, checked as the body arrives.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Limits {
    /// Most parts with a filename.
    pub max_files: usize,
    /// Most parts without a filename.
    pub max_fields: usize,
    /// Largest value of a part without a filename, in bytes. File contents are not held in
    /// memory, so they have no limit.
    pub max_part_size: usize,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum MultipartError {
    /// The body is not valid multipart.
    Malformed(&'static str),
    /// The body has more files, more fields or a larger field than its [`Limits`] allow.
    TooManyFiles(usize),
    TooManyFields(usize),
    PartTooLarge(usize),
}

impl fmt::Display for MultipartError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        // the limit messages are Starlette's
        match self {
            MultipartError::Malformed(message) => f.write_str(message),
            MultipartError::TooManyFiles(n) => {
                write!(f, "Too many files. Maximum number of files is {n}.")
            }
            MultipartError::TooManyFields(n) => {
                write!(f, "Too many fields. Maximum number of fields is {n}.")
            }
            MultipartError::PartTooLarge(n) => {
                write!(f, "Part exceeded maximum size of {}KB.", n / 1024)
            }
        }
    }
}

impl std::error::Error for MultipartError {}

/// What a chunk of the body completed.
#[derive(Debug, Eq, PartialEq)]
pub enum Event<'a> {
    /// A part without a filename, with its whole value.
    Field {
        name: Vec<u8>,
        value: Vec<u8>,
    },
    /// The start of a part with a filename. Its contents follow as `Data`, then `FileEnd`.
    File {
        name: Vec<u8>,
        filename: Vec<u8>,
        content_type: Vec<u8>,
        headers: Pairs,
    },
    /// File contents: a slice of the chunk, or bytes held back from an earlier chunk.
    Data(Cow<'a, [u8]>),
    FileEnd,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
enum State {
    /// Skipping CR and LF before the first boundary.
    Start,
    /// Matching `--boundary` at the start of the body, with this many bytes matched.
    StartBoundary(usize),
    StartBoundaryCr,
    /// After `--boundary-` at the start of the body: an empty form.
    EndBoundary,
    /// Looking for the first delimiter. Up to its length this counts matched bytes; one more
    /// is after a CR, two more after a hyphen, three more in padding.
    Preamble(usize),
    HeaderFieldStart,
    HeadersAlmostDone,
    HeaderName,
    HeaderValueStart,
    HeaderValue,
    HeaderValueAlmostDone,
    /// Part contents. `matched` bytes of the delimiter are held back, then `suffix` (CR or
    /// hyphen) if any. A part starts with its delimiter's leading CRLF matched (`virtual_crlf`)
    /// so an empty part can end right after its headers.
    PartData {
        matched: usize,
        suffix: Option<u8>,
        virtual_crlf: bool,
    },
    /// Spaces and tabs after a boundary, then CRLF, which ends the part before the boundary
    /// if there is one.
    BoundaryPadding {
        cr: bool,
        in_part: bool,
    },
    End,
}

pub struct Parser {
    /// CRLF, two hyphens and the boundary.
    delimiter: Vec<u8>,
    finder: memmem::Finder<'static>,
    state: State,
    limits: Limits,
    files: usize,
    fields: usize,
    header_count: usize,
    header_size: usize,
    header_name: Vec<u8>,
    header_value: Vec<u8>,
    headers: Pairs,
    /// Name and value so far of the current part when it is a field, None when it is a file.
    field: Option<(Vec<u8>, Vec<u8>)>,
}

fn is_token(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b"!#$%&'*+-.^_`|~".contains(&b)
}

impl Parser {
    pub fn new(boundary: &[u8], limits: Limits) -> Result<Self, MultipartError> {
        if boundary.len() > MAX_BOUNDARY_LENGTH {
            return Err(MultipartError::Malformed(
                "boundary is longer than 256 bytes",
            ));
        }
        if boundary.contains(&b'\r') || boundary.contains(&b'\n') {
            return Err(MultipartError::Malformed("boundary contains CR or LF"));
        }
        let delimiter = [b"\r\n--", boundary].concat();
        let finder = memmem::Finder::new(&delimiter).into_owned();
        Ok(Parser {
            delimiter,
            finder,
            state: State::Start,
            limits,
            files: 0,
            fields: 0,
            header_count: 0,
            header_size: 0,
            header_name: Vec::new(),
            header_value: Vec::new(),
            headers: Vec::new(),
            field: None,
        })
    }

    /// Parse the next chunk of the body.
    pub fn feed<'a>(&mut self, chunk: &'a [u8]) -> Result<Vec<Event<'a>>, MultipartError> {
        let mut events = Vec::new();
        let len = self.delimiter.len();
        let mut i = 0;
        while i < chunk.len() {
            let c = chunk[i];
            match self.state {
                State::Start => match c {
                    b'\r' | b'\n' => i += 1,
                    b'-' => self.state = State::StartBoundary(0),
                    _ => self.state = State::Preamble(0),
                },
                State::StartBoundary(n) if n + 2 < len => {
                    if c != self.delimiter[n + 2] {
                        return Err(MultipartError::Malformed("expected boundary"));
                    }
                    self.state = State::StartBoundary(n + 1);
                    i += 1;
                }
                State::StartBoundary(_) => {
                    self.state = match c {
                        b'\r' => State::StartBoundaryCr,
                        b'-' => State::EndBoundary,
                        b' ' | b'\t' => State::BoundaryPadding {
                            cr: false,
                            in_part: false,
                        },
                        _ => return Err(MultipartError::Malformed("expected CRLF after boundary")),
                    };
                    i += 1;
                }
                State::StartBoundaryCr => {
                    if c != b'\n' {
                        return Err(MultipartError::Malformed("expected CRLF after boundary"));
                    }
                    self.begin_part();
                    i += 1;
                }
                State::EndBoundary => {
                    if c != b'-' {
                        return Err(MultipartError::Malformed("expected -- after boundary"));
                    }
                    self.state = State::End;
                    i += 1;
                }
                State::Preamble(0) => match self.finder.find(&chunk[i..]) {
                    Some(at) => {
                        self.state = State::Preamble(len);
                        i += at + len;
                    }
                    None => {
                        let held = self.partial_start(chunk, i);
                        self.state = State::Preamble(chunk.len() - held);
                        i = chunk.len();
                    }
                },
                State::Preamble(n) => {
                    let next = if n < len {
                        (c == self.delimiter[n]).then_some(n + 1)
                    } else if n == len {
                        match c {
                            b'\r' => Some(len + 1),
                            b'-' => Some(len + 2),
                            b' ' | b'\t' => Some(len + 3),
                            _ => None,
                        }
                    } else if n == len + 1 {
                        if c == b'\n' {
                            self.begin_part();
                            i += 1;
                            continue;
                        }
                        None
                    } else if n == len + 2 {
                        if c == b'-' {
                            self.state = State::End;
                            i += 1;
                            continue;
                        }
                        None
                    } else {
                        match c {
                            b'\r' => Some(len + 1),
                            b' ' | b'\t' => Some(len + 3),
                            _ => None,
                        }
                    };
                    // on a mismatch, look for the delimiter again from this byte
                    match next {
                        Some(n) => {
                            self.state = State::Preamble(n);
                            i += 1;
                        }
                        None => self.state = State::Preamble(0),
                    }
                }
                State::HeaderFieldStart => {
                    if c == b'\r' {
                        self.state = State::HeadersAlmostDone;
                        i += 1;
                    } else {
                        self.header_count += 1;
                        if self.header_count > MAX_HEADER_COUNT {
                            return Err(MultipartError::Malformed("too many headers in a part"));
                        }
                        self.header_size = 0;
                        self.state = State::HeaderName;
                    }
                }
                State::HeadersAlmostDone => {
                    if c != b'\n' {
                        return Err(MultipartError::Malformed("expected LF at end of headers"));
                    }
                    self.headers_finished(&mut events)?;
                    self.state = State::PartData {
                        matched: 2,
                        suffix: None,
                        virtual_crlf: true,
                    };
                    i += 1;
                }
                State::HeaderName => {
                    let end = memchr(b':', &chunk[i..]).map_or(chunk.len(), |at| i + at);
                    self.grow_header(end - i + usize::from(end < chunk.len()))?;
                    if !chunk[i..end].iter().all(|&b| is_token(b)) {
                        return Err(MultipartError::Malformed(
                            "invalid character in header name",
                        ));
                    }
                    self.header_name.extend_from_slice(&chunk[i..end]);
                    if end < chunk.len() {
                        if self.header_name.is_empty() {
                            return Err(MultipartError::Malformed("empty header name"));
                        }
                        self.state = State::HeaderValueStart;
                        i = end + 1;
                    } else {
                        i = end;
                    }
                }
                State::HeaderValueStart => {
                    if c == b' ' {
                        self.grow_header(1)?;
                        i += 1;
                    } else {
                        self.state = State::HeaderValue;
                    }
                }
                State::HeaderValue => {
                    let end = memchr(b'\r', &chunk[i..]).map_or(chunk.len(), |at| i + at);
                    self.grow_header(end - i)?;
                    if memchr(b'\n', &chunk[i..end]).is_some() {
                        return Err(MultipartError::Malformed("bare LF in header"));
                    }
                    self.header_value.extend_from_slice(&chunk[i..end]);
                    if end < chunk.len() {
                        let name = std::mem::take(&mut self.header_name);
                        let value = std::mem::take(&mut self.header_value);
                        self.headers.push((name, value));
                        self.state = State::HeaderValueAlmostDone;
                        i = end + 1;
                    } else {
                        i = end;
                    }
                }
                State::HeaderValueAlmostDone => {
                    if c != b'\n' {
                        return Err(MultipartError::Malformed("expected LF at end of header"));
                    }
                    self.state = State::HeaderFieldStart;
                    i += 1;
                }
                State::PartData { matched: 0, .. } => {
                    let (end, matched) = match self.finder.find(&chunk[i..]) {
                        Some(at) => (i + at, len),
                        None => {
                            let held = self.partial_start(chunk, i);
                            (held, chunk.len() - held)
                        }
                    };
                    self.data(Cow::Borrowed(&chunk[i..end]), &mut events)?;
                    self.state = State::PartData {
                        matched,
                        suffix: None,
                        virtual_crlf: false,
                    };
                    i = end + matched;
                }
                State::PartData {
                    matched,
                    suffix,
                    virtual_crlf,
                } => {
                    if matched < len && c == self.delimiter[matched] {
                        self.state = State::PartData {
                            matched: matched + 1,
                            suffix,
                            virtual_crlf,
                        };
                        i += 1;
                        continue;
                    }
                    if matched == len && suffix.is_none() {
                        match c {
                            b'\r' | b'-' => {
                                self.state = State::PartData {
                                    matched,
                                    suffix: Some(c),
                                    virtual_crlf,
                                };
                                i += 1;
                                continue;
                            }
                            b' ' | b'\t' => {
                                self.state = State::BoundaryPadding {
                                    cr: false,
                                    in_part: true,
                                };
                                i += 1;
                                continue;
                            }
                            _ => {}
                        }
                    }
                    match (suffix, c) {
                        (Some(b'\r'), b'\n') => {
                            self.end_part(&mut events);
                            self.begin_part();
                            i += 1;
                            continue;
                        }
                        (Some(b'-'), b'-') => {
                            self.end_part(&mut events);
                            self.state = State::End;
                            i += 1;
                            continue;
                        }
                        _ => {}
                    }
                    // not a delimiter after all: the held bytes are data, and this byte is looked at again
                    let mut held =
                        self.delimiter[if virtual_crlf { 2 } else { 0 }..matched].to_vec();
                    held.extend(suffix);
                    self.data(Cow::Owned(held), &mut events)?;
                    self.state = State::PartData {
                        matched: 0,
                        suffix: None,
                        virtual_crlf: false,
                    };
                }
                State::BoundaryPadding { cr: false, in_part } => {
                    match c {
                        b' ' | b'\t' => {}
                        b'\r' => self.state = State::BoundaryPadding { cr: true, in_part },
                        _ => {
                            return Err(MultipartError::Malformed(
                                "expected CRLF after boundary padding",
                            ))
                        }
                    }
                    i += 1;
                }
                State::BoundaryPadding { cr: true, in_part } => {
                    if c != b'\n' {
                        return Err(MultipartError::Malformed(
                            "expected CRLF after boundary padding",
                        ));
                    }
                    if in_part {
                        self.end_part(&mut events);
                    }
                    self.begin_part();
                    i += 1;
                }
                State::End => i = chunk.len(),
            }
        }
        Ok(events)
    }

    /// Check the body is complete enough: some boundary must have been found.
    pub fn finish(&self) -> Result<(), MultipartError> {
        match self.state {
            State::Preamble(_) => Err(MultipartError::Malformed(
                "no boundary found in multipart body",
            )),
            _ => Ok(()),
        }
    }

    /// Where a possible partial delimiter at the end of `chunk[from..]` starts.
    fn partial_start(&self, chunk: &[u8], from: usize) -> usize {
        let low = from.max(chunk.len().saturating_sub(self.delimiter.len() - 1));
        match memrchr(b'\r', &chunk[low..]) {
            Some(at) if self.delimiter.starts_with(&chunk[low + at..]) => low + at,
            _ => chunk.len(),
        }
    }

    fn grow_header(&mut self, size: usize) -> Result<(), MultipartError> {
        self.header_size += size;
        if self.header_size > MAX_HEADER_SIZE {
            return Err(MultipartError::Malformed("header too large"));
        }
        Ok(())
    }

    fn begin_part(&mut self) {
        self.headers.clear();
        self.header_count = 0;
        self.header_size = 0;
        self.state = State::HeaderFieldStart;
    }

    fn headers_finished(&mut self, events: &mut Vec<Event<'_>>) -> Result<(), MultipartError> {
        let headers = std::mem::take(&mut self.headers);
        let header = |name: &[u8]| {
            headers
                .iter()
                .find(|(k, _)| k.eq_ignore_ascii_case(name))
                .map(|(_, v)| v.as_slice())
        };
        let (_, options) = parse_options_header(header(b"content-disposition").unwrap_or_default());
        let option = |key: &[u8]| {
            options
                .iter()
                .find(|(k, _)| k == key)
                .map(|(_, v)| v.clone())
        };
        let name = option(b"name").unwrap_or_default();
        match option(b"filename") {
            Some(filename) => {
                self.files += 1;
                if self.files > self.limits.max_files {
                    return Err(MultipartError::TooManyFiles(self.limits.max_files));
                }
                let content_type = header(b"content-type")
                    .unwrap_or(b"application/octet-stream")
                    .to_vec();
                self.field = None;
                events.push(Event::File {
                    name,
                    filename,
                    content_type,
                    headers,
                });
            }
            None => {
                self.fields += 1;
                if self.fields > self.limits.max_fields {
                    return Err(MultipartError::TooManyFields(self.limits.max_fields));
                }
                self.field = Some((name, Vec::new()));
            }
        }
        Ok(())
    }

    fn data<'a>(
        &mut self,
        data: Cow<'a, [u8]>,
        events: &mut Vec<Event<'a>>,
    ) -> Result<(), MultipartError> {
        if data.is_empty() {
            return Ok(());
        }
        match &mut self.field {
            Some((_, value)) => {
                if value.len() + data.len() > self.limits.max_part_size {
                    return Err(MultipartError::PartTooLarge(self.limits.max_part_size));
                }
                value.extend_from_slice(&data)
            }
            None => events.push(Event::Data(data)),
        }
        Ok(())
    }

    fn end_part(&mut self, events: &mut Vec<Event<'_>>) {
        events.push(match self.field.take() {
            Some((name, value)) => Event::Field { name, value },
            None => Event::FileEnd,
        });
    }
}

fn trim(mut s: &[u8], start: bool, end: bool) -> &[u8] {
    while start && matches!(s.first(), Some(b' ' | b'\t')) {
        s = &s[1..];
    }
    while end && matches!(s.last(), Some(b' ' | b'\t')) {
        s = &s[..s.len() - 1];
    }
    s
}

fn replace(s: &[u8], from: &[u8], to: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(s.len());
    let mut rest = s;
    while let Some(at) = memmem::find(rest, from) {
        out.extend_from_slice(&rest[..at]);
        out.extend_from_slice(to);
        rest = &rest[at + from.len()..];
    }
    out.extend_from_slice(rest);
    out
}

/// Split a header such as `form-data; name="a"` into its lowercased value and its
/// parameters, as python-multipart's `parse_options_header` does: `;` inside a quoted string
/// does not split, quotes and backslash escapes are removed, parameter names are lowercased,
/// a later parameter replaces an earlier one, RFC 2231 parameters such as `filename*` are
/// ignored, and a Windows path in `filename` is cut to its last component.
pub fn parse_options_header(value: &[u8]) -> (Vec<u8>, Pairs) {
    if !value.contains(&b';') {
        return (trim(value, true, true).to_ascii_lowercase(), Vec::new());
    }
    let mut segments = Vec::new();
    let (mut start, mut quoted, mut escaped) = (0, false, false);
    for (end, &c) in value.iter().enumerate() {
        if escaped {
            escaped = false;
        } else if quoted && c == b'\\' {
            escaped = true;
        } else if c == b'"' {
            quoted = !quoted;
        } else if c == b';' && !quoted {
            segments.push(&value[start..end]);
            start = end + 1;
        }
    }
    segments.push(&value[start..]);

    let mut segments = segments
        .into_iter()
        .map(|segment| match memchr(b'=', segment) {
            Some(at) => {
                let mut f = trim(&segment[..at], false, true).to_ascii_lowercase();
                f.push(b'=');
                f.extend_from_slice(trim(&segment[at + 1..], true, false));
                trim(&f, true, true).to_vec()
            }
            None => trim(segment, true, true).to_vec(),
        });
    let media_type = segments.next().unwrap_or_default().to_ascii_lowercase();
    let mut options: Pairs = Vec::new();
    for segment in segments {
        let (key, val) = match memchr(b'=', &segment) {
            Some(at) => (&segment[..at], &segment[at + 1..]),
            None => (&segment[..], &b""[..]),
        };
        if key.contains(&b'*') {
            continue;
        }
        let mut val = val.to_vec();
        if val.len() >= 2 && val[0] == b'"' && val[val.len() - 1] == b'"' {
            val = replace(
                &replace(&val[1..val.len() - 1], b"\\\\", b"\\"),
                b"\\\"",
                b"\"",
            );
        }
        if key == b"filename" && (val.get(1..3) == Some(b":\\") || val.starts_with(b"\\\\")) {
            val = val
                .rsplit(|&b| b == b'\\')
                .next()
                .unwrap_or_default()
                .to_vec();
        }
        match options.iter_mut().find(|(k, _)| k == key) {
            Some(option) => option.1 = val,
            None => options.push((key.to_vec(), val)),
        }
    }
    (media_type, options)
}

#[cfg(test)]
mod tests {
    use super::*;

    const NO_LIMITS: Limits = Limits {
        max_files: usize::MAX,
        max_fields: usize::MAX,
        max_part_size: usize::MAX,
    };

    /// Feed `body` split at `cuts` and collect the form: fields and files as `(name, value)`.
    fn parse_split(
        boundary: &str,
        body: &[u8],
        cuts: &[usize],
    ) -> Result<Vec<(String, String)>, MultipartError> {
        let mut parser = Parser::new(boundary.as_bytes(), NO_LIMITS)?;
        let mut form = Vec::new();
        let mut file: Option<(String, Vec<u8>)> = None;
        let mut start = 0;
        for &end in cuts.iter().chain([&body.len()]) {
            for event in parser.feed(&body[start..end])? {
                match event {
                    Event::Field { name, value } => form.push((
                        String::from_utf8(name).unwrap(),
                        String::from_utf8(value).unwrap(),
                    )),
                    Event::File { name, filename, .. } => {
                        let mut data = filename;
                        data.push(b':');
                        file = Some((String::from_utf8(name).unwrap(), data));
                    }
                    Event::Data(data) => file.as_mut().unwrap().1.extend_from_slice(&data),
                    Event::FileEnd => {
                        let (name, data) = file.take().unwrap();
                        form.push((name, String::from_utf8(data).unwrap()));
                    }
                }
            }
            start = end;
        }
        parser.finish()?;
        Ok(form)
    }

    fn parse(boundary: &str, body: &[u8]) -> Result<Vec<(String, String)>, MultipartError> {
        parse_split(boundary, body, &[])
    }

    fn pairs(items: &[(&str, &str)]) -> Vec<(String, String)> {
        items
            .iter()
            .map(|(k, v)| (k.to_string(), v.to_string()))
            .collect()
    }

    const BODY: &[u8] = b"--XyZ\r\n\
Content-Disposition: form-data; name=\"name\"\r\n\r\n\
report\r\n\
--XyZ\r\n\
Content-Disposition: form-data; name=\"file\"; filename=\"data.csv\"\r\n\
Content-Type: text/csv\r\n\r\n\
a,b\r\n1,2\r\n--X\r\n\
--XyZ\r\n\
Content-Disposition: form-data; name=\"empty\"; filename=\"e.bin\"\r\n\r\n\
\r\n\
--XyZ--\r\n";

    #[test]
    fn fields_and_files() {
        let form = parse("XyZ", BODY).unwrap();
        assert_eq!(
            form,
            pairs(&[
                ("name", "report"),
                ("file", "data.csv:a,b\r\n1,2\r\n--X"),
                ("empty", "e.bin:")
            ])
        );
    }

    #[test]
    fn every_split_gives_the_same_form() {
        let whole = parse("XyZ", BODY).unwrap();
        for a in 0..=BODY.len() {
            assert_eq!(
                parse_split("XyZ", BODY, &[a]).unwrap(),
                whole,
                "split at {a}"
            );
            for b in a..=BODY.len() {
                assert_eq!(
                    parse_split("XyZ", BODY, &[a, b]).unwrap(),
                    whole,
                    "split at {a}, {b}"
                );
            }
        }
    }

    #[test]
    fn whole_chunks_are_borrowed() {
        let mut parser = Parser::new(b"b", NO_LIMITS).unwrap();
        parser
            .feed(b"--b\r\nContent-Disposition: form-data; name=f; filename=x\r\n\r\n")
            .unwrap();
        let chunk = b"plain data";
        assert_eq!(
            parser.feed(chunk).unwrap(),
            vec![Event::Data(Cow::Borrowed(&chunk[..]))]
        );
        assert_eq!(
            parser.feed(b"tail\r\n--").unwrap(),
            vec![Event::Data(Cow::Borrowed(&b"tail"[..]))]
        );
        assert_eq!(
            parser.feed(b"x").unwrap(),
            vec![
                Event::Data(Cow::Owned(b"\r\n--".to_vec())),
                Event::Data(Cow::Borrowed(&b"x"[..]))
            ]
        );
    }

    #[test]
    fn file_headers() {
        let mut parser = Parser::new(b"b", NO_LIMITS).unwrap();
        let events = parser
            .feed(b"--b\r\ncontent-type:  text/plain \r\nContent-Disposition: form-data; name=f; filename=\"a b.txt\"\r\nX-A:\r\n\r\n")
            .unwrap();
        assert_eq!(
            events,
            vec![Event::File {
                name: b"f".to_vec(),
                filename: b"a b.txt".to_vec(),
                content_type: b"text/plain ".to_vec(),
                headers: vec![
                    (b"content-type".to_vec(), b"text/plain ".to_vec()),
                    (
                        b"Content-Disposition".to_vec(),
                        b"form-data; name=f; filename=\"a b.txt\"".to_vec()
                    ),
                    (b"X-A".to_vec(), b"".to_vec()),
                ],
            }]
        );
    }

    #[test]
    fn preamble_epilogue_and_padding() {
        let body = b"\r\nignored --b\r\n--b-x\r\n--b \t\r\nContent-Disposition: form-data; name=a\r\n\r\n1\r\n--b\t\r\n\r\n\r\n--b--epilogue\r\n--b\r\n";
        assert_eq!(parse("b", body).unwrap(), pairs(&[("a", "1"), ("", "")]));
        assert_eq!(
            parse("b", b"--b \r\n\r\nx\r\n--b--").unwrap(),
            pairs(&[("", "x")])
        );
        assert_eq!(parse("b", b"\r\n\n--b--").unwrap(), pairs(&[]));
        assert_eq!(parse("b", b"pre\r\n--b--").unwrap(), pairs(&[]));
        assert_eq!(
            parse("b", b"pre\r\n--b x\r\n--b \r\n\r\nv\r\n--b--").unwrap(),
            pairs(&[("", "v")])
        );
        assert_eq!(parse("b", b"").unwrap(), pairs(&[]));
    }

    #[test]
    fn delimiter_lookalikes_are_data() {
        let body = b"--b\r\n\r\n--bx\r\n--b-x\r\n--b\rx\r\n-\r\n--b\r\n\r\n--\r\n--b--";
        assert_eq!(
            parse("b", body).unwrap(),
            pairs(&[("", "--bx\r\n--b-x\r\n--b\rx\r\n-"), ("", "--")])
        );
        assert_eq!(
            parse("b", b"--b\r\n\r\n\r\n--b--").unwrap(),
            pairs(&[("", "")])
        );
        assert_eq!(parse("b", b"--b\r\n\r\n--b--").unwrap(), pairs(&[("", "")]));
    }

    #[test]
    fn truncated_bodies_keep_complete_parts() {
        assert_eq!(
            parse("b", b"--b\r\n\r\n1\r\n--b\r\n\r\n2").unwrap(),
            pairs(&[("", "1")])
        );
        assert_eq!(parse("b", b"--b\r\nA: b").unwrap(), pairs(&[]));
        assert_eq!(parse("b", b"--").unwrap(), pairs(&[]));
        assert_eq!(parse("b", b"--b\r\n\r\n1\r\n--b \t").unwrap(), pairs(&[]));
    }

    #[test]
    fn errors() {
        let error = |boundary: &str, body: &[u8]| parse(boundary, body).unwrap_err().to_string();
        assert_eq!(
            error("b", b"garbage"),
            "no boundary found in multipart body"
        );
        assert_eq!(error("b", b"--c\r\n"), "expected boundary");
        assert_eq!(error("b", b"--bx"), "expected CRLF after boundary");
        assert_eq!(error("b", b"--b\rx"), "expected CRLF after boundary");
        assert_eq!(error("b", b"--b-x"), "expected -- after boundary");
        assert_eq!(error("b", b"--b x"), "expected CRLF after boundary padding");
        assert_eq!(
            error("b", b"--b\r\n\r\n1\r\n--b \rx"),
            "expected CRLF after boundary padding"
        );
        assert_eq!(
            error("b", b"--b\r\nNo colon\r\n"),
            "invalid character in header name"
        );
        assert_eq!(error("b", b"--b\r\n: v\r\n"), "empty header name");
        assert_eq!(error("b", b"--b\r\nA: v\nB: w\r\n"), "bare LF in header");
        assert_eq!(
            error("b", b"--b\r\nA: v\rx"),
            "expected LF at end of header"
        );
        assert_eq!(error("b", b"--b\r\n\rx"), "expected LF at end of headers");
        assert_eq!(
            error(
                "b",
                &[b"--b\r\nA: ".as_slice(), &[b'v'; 4222], b"\r\n"].concat()
            ),
            "header too large"
        );
        assert!(parse(
            "b",
            &[b"--b\r\nA: ".as_slice(), &[b'v'; 4221], b"\r\n\r\n--b--"].concat()
        )
        .is_ok());
        assert_eq!(
            error(
                "b",
                &b"--b\r\n"
                    .iter()
                    .chain(&b"A: v\r\n".repeat(9))
                    .copied()
                    .collect::<Vec<_>>()
            ),
            "too many headers in a part"
        );
        assert!(parse(
            "b",
            &[b"--b\r\n".as_slice(), &b"A: v\r\n".repeat(8), b"\r\n--b--"].concat()
        )
        .is_ok());
        assert_eq!(
            Parser::new(&[b'b'; 257], NO_LIMITS)
                .err()
                .unwrap()
                .to_string(),
            "boundary is longer than 256 bytes"
        );
        assert_eq!(
            Parser::new(b"a\rb", NO_LIMITS).err().unwrap().to_string(),
            "boundary contains CR or LF"
        );
    }

    /// Feed each chunk to a parser with `limits` and return the error and the index of the
    /// chunk that raised it, or None if the whole body parses.
    fn limit_error(limits: Limits, chunks: &[&[u8]]) -> Option<(String, usize)> {
        let mut parser = Parser::new(b"b", limits).unwrap();
        for (at, chunk) in chunks.iter().enumerate() {
            if let Err(e) = parser.feed(chunk) {
                return Some((e.to_string(), at));
            }
        }
        None
    }

    fn field(value: &[u8]) -> Vec<u8> {
        [
            b"--b\r\nContent-Disposition: form-data; name=a\r\n\r\n",
            value,
            b"\r\n",
        ]
        .concat()
    }

    fn file(value: &[u8]) -> Vec<u8> {
        [
            b"--b\r\nContent-Disposition: form-data; name=f; filename=x\r\n\r\n",
            value,
            b"\r\n",
        ]
        .concat()
    }

    #[test]
    fn limits() {
        let limits = Limits {
            max_files: 2,
            max_fields: 3,
            max_part_size: 4,
        };
        let form = |fields: usize, files: usize, size: usize| {
            [
                field(&b"v".repeat(size)).repeat(fields),
                file(b"contents longer than the part size").repeat(files),
                b"--b--".to_vec(),
            ]
            .concat()
        };
        // each limit exactly reached parses
        assert_eq!(limit_error(limits, &[&form(3, 2, 4)]), None);
        assert_eq!(
            limit_error(limits, &[&form(4, 0, 1)]).unwrap().0,
            "Too many fields. Maximum number of fields is 3."
        );
        assert_eq!(
            limit_error(limits, &[&form(0, 3, 1)]).unwrap().0,
            "Too many files. Maximum number of files is 2."
        );
        assert_eq!(
            limit_error(limits, &[&form(1, 0, 5)]).unwrap().0,
            "Part exceeded maximum size of 0KB."
        );
        assert_eq!(
            MultipartError::PartTooLarge(1024 * 1024).to_string(),
            "Part exceeded maximum size of 1024KB."
        );
    }

    #[test]
    fn many_tiny_fields_stop_at_the_first_over_the_limit() {
        let limits = Limits {
            max_fields: 1000,
            ..NO_LIMITS
        };
        let one = b"--b\r\n\r\n\r\n";
        let mut chunks: Vec<&[u8]> = vec![one; 1000];
        chunks.push(b"--b--");
        assert_eq!(limit_error(limits, &chunks), None);
        // the error comes with the headers of field 1001, before any of its value
        chunks.insert(1000, b"--b\r\n\r\n");
        chunks.push(b"never read");
        assert_eq!(
            limit_error(limits, &chunks),
            Some((
                "Too many fields. Maximum number of fields is 1000.".into(),
                1000
            ))
        );
    }

    #[test]
    fn a_large_field_stops_at_the_chunk_that_crosses_the_limit() {
        let limits = Limits {
            max_part_size: 1024,
            ..NO_LIMITS
        };
        let head = field(b"");
        let head = &head[..head.len() - 2];
        let kb = [b'v'; 256];
        let mut chunks: Vec<&[u8]> = vec![head];
        chunks.extend([&kb[..]; 4]);
        chunks.push(b"\r\n--b--");
        assert_eq!(limit_error(limits, &chunks), None);
        chunks.insert(5, b"v");
        assert_eq!(
            limit_error(limits, &chunks),
            Some(("Part exceeded maximum size of 1KB.".into(), 5))
        );
        // bytes held back as a possible delimiter count once they turn out to be data
        let held: Vec<&[u8]> = vec![head, &kb, &kb, &kb, &kb[..255], b"\r\n-", b"x"];
        assert_eq!(
            limit_error(limits, &held),
            Some(("Part exceeded maximum size of 1KB.".into(), 6))
        );
        // file contents are streamed out, so they have no size limit
        let big = file(&[b'v'; 4096]);
        assert_eq!(limit_error(limits, &[&big, b"--b--"]), None);
    }

    #[test]
    fn options_header() {
        let options = |value: &[u8]| {
            let (media_type, options) = parse_options_header(value);
            let options: Vec<_> = options
                .into_iter()
                .map(|(k, v)| (String::from_utf8(k).unwrap(), String::from_utf8(v).unwrap()))
                .collect();
            (String::from_utf8(media_type).unwrap(), options)
        };
        let owned = |items: &[(&str, &str)]| pairs(items);
        assert_eq!(options(b""), (String::new(), vec![]));
        assert_eq!(
            options(b" Multipart/Form-Data "),
            ("multipart/form-data".into(), vec![])
        );
        assert_eq!(
            options(b"Multipart/Form-Data; Boundary=\"a;b\"; x"),
            (
                "multipart/form-data".into(),
                owned(&[("boundary", "a;b"), ("x", "")])
            )
        );
        assert_eq!(
            options(br#"form-data; name="a\"b\\c"; filename*=UTF-8''x; filename = "C:\dir\f.txt"; name=z"#),
            ("form-data".into(), owned(&[("name", "z"), ("filename", "f.txt")]))
        );
        assert_eq!(
            options(br"form-data; filename=\\host\share\f").1,
            owned(&[("filename", "f")])
        );
        assert_eq!(
            options(br#"form-data; filename="\\host\f""#).1,
            owned(&[("filename", r"\host\f")])
        );
        assert_eq!(
            options(b"form-data; NAME; Name=x").1,
            owned(&[("NAME", ""), ("name", "x")])
        );
        assert_eq!(
            options(br#"form-data; name="unterminated;x"#).1,
            owned(&[("name", "\"unterminated;x")])
        );
    }
}
