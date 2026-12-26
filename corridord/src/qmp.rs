//! Blocking QMP client with one outstanding command and a queue of async events.

use serde_json::{Value, json};
use std::collections::VecDeque;
use std::fmt;
use std::fs::File;
use std::io::{self, BufRead, BufReader, Write};
use std::os::fd::{AsRawFd, OwnedFd};
use std::os::unix::net::UnixStream;
use std::path::Path;
use std::time::{Duration, Instant};

const MAX_LINE: usize = 16 * 1024 * 1024;
const MAX_EVENTS: usize = 256;

#[derive(Debug)]
pub enum Error {
    Timeout,
    Disconnected,
    Io(io::Error),
    Protocol(&'static str),
    Json(serde_json::Error),
    Command(Value),
}

impl From<io::Error> for Error {
    fn from(error: io::Error) -> Self {
        match error.kind() {
            io::ErrorKind::TimedOut | io::ErrorKind::WouldBlock => Self::Timeout,
            io::ErrorKind::BrokenPipe | io::ErrorKind::ConnectionReset => Self::Disconnected,
            _ => Self::Io(error),
        }
    }
}

impl fmt::Display for Error {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Timeout => f.write_str("QMP deadline expired"),
            Self::Disconnected => f.write_str("QMP disconnected"),
            Self::Io(error) => write!(f, "QMP I/O: {error}"),
            Self::Json(error) => write!(f, "QMP JSON: {error}"),
            Self::Protocol(message) => write!(f, "QMP protocol: {message}"),
            Self::Command(error) => write!(f, "QMP command failed: {error}"),
        }
    }
}

impl std::error::Error for Error {}

pub struct Qmp {
    reader: BufReader<File>,
    line: Vec<u8>,
    events: VecDeque<Value>,
    last_id: u64,
    closed: bool,
}

impl Qmp {
    /// Connect to a local socket, then negotiate within the handshake timeout.
    pub fn connect(path: &Path, timeout: Duration) -> Result<Self, Error> {
        Self::from_stream(UnixStream::connect(path)?, timeout)
    }

    pub fn from_stream(stream: UnixStream, timeout: Duration) -> Result<Self, Error> {
        stream.set_nonblocking(true)?;
        let started = Instant::now();
        let mut client = Self {
            reader: BufReader::new(File::from(OwnedFd::from(stream))),
            line: Vec::new(),
            events: VecDeque::new(),
            last_id: 0,
            closed: false,
        };
        if !client.receive(started, timeout)?["QMP"].is_object() {
            return Err(Error::Protocol("missing greeting"));
        }
        client.command("qmp_capabilities", None, started, timeout)?;
        Ok(client)
    }

    /// A response timeout leaves the command outcome unknown. Reconcile before retrying.
    pub fn execute(&mut self, command: &str, arguments: Option<Value>, timeout: Duration) -> Result<Value, Error> {
        self.command(command, arguments, Instant::now(), timeout)
    }

    fn command(
        &mut self,
        command: &str,
        arguments: Option<Value>,
        started: Instant,
        timeout: Duration,
    ) -> Result<Value, Error> {
        self.last_id = self
            .last_id
            .checked_add(1)
            .ok_or(Error::Protocol("request IDs exhausted"))?;
        let id = self.last_id;
        let mut request = json!({"execute": command, "id": id});
        if let Some(arguments) = arguments {
            request["arguments"] = arguments;
        }
        let mut bytes = serde_json::to_vec(&request).map_err(Error::Json)?;
        bytes.extend_from_slice(b"\r\n");
        if let Err(error) = self.send(&bytes, started, timeout) {
            // A partial request cannot be retried on the same connection.
            self.closed = true;
            return Err(error);
        }

        loop {
            let frame = self.receive(started, timeout)?;
            if frame["event"].is_string() {
                self.queue_event(frame)?;
            } else if frame["id"].as_u64() == Some(id) {
                if let Some(value) = frame.get("return") {
                    return Ok(value.clone());
                }
                if let Some(error) = frame.get("error") {
                    return Err(Error::Command(error.clone()));
                }
                self.closed = true;
                return Err(Error::Protocol("response lacks return or error"));
            }
        }
    }

    /// Read until a matching event arrives, preserving other events in arrival order.
    pub fn wait_event(&mut self, mut matches: impl FnMut(&Value) -> bool, timeout: Duration) -> Result<Value, Error> {
        let started = Instant::now();
        if let Some(index) = self.events.iter().position(&mut matches) {
            return Ok(self.events.remove(index).unwrap());
        }
        loop {
            let frame = self.receive(started, timeout)?;
            if frame["event"].is_string() {
                if matches(&frame) {
                    return Ok(frame);
                }
                self.queue_event(frame)?;
            }
        }
    }

    /// After the child exited: did it end on a guest reboot (`-action reboot=shutdown`)?
    pub fn guest_reset(&mut self) -> bool {
        self.wait_event(|e| e["event"] == "SHUTDOWN", Duration::from_millis(100))
            .is_ok_and(|e| e["data"]["reason"] == "guest-reset")
    }

    fn queue_event(&mut self, frame: Value) -> Result<(), Error> {
        if self.events.len() == MAX_EVENTS {
            self.closed = true;
            return Err(Error::Protocol("event queue full"));
        }
        self.events.push_back(frame);
        Ok(())
    }

    fn send(&mut self, mut bytes: &[u8], started: Instant, timeout: Duration) -> Result<(), Error> {
        if self.closed {
            return Err(Error::Disconnected);
        }
        let stream = self.reader.get_mut();
        while !bytes.is_empty() {
            ready(stream, libc::POLLOUT, started, timeout)?;
            match stream.write(bytes) {
                Ok(0) => return Err(Error::Disconnected),
                Ok(count) => bytes = &bytes[count..],
                Err(error) if retryable(&error) => continue,
                Err(error) => return Err(error.into()),
            }
        }
        Ok(())
    }

    fn receive(&mut self, started: Instant, timeout: Duration) -> Result<Value, Error> {
        if self.closed {
            return Err(Error::Disconnected);
        }
        let result = self.read_frame(started, timeout);
        if matches!(result, Err(ref error) if !matches!(error, Error::Timeout)) {
            self.closed = true;
        }
        result
    }

    fn read_frame(&mut self, started: Instant, timeout: Duration) -> Result<Value, Error> {
        loop {
            remaining(started, timeout)?;
            if self.reader.buffer().is_empty() {
                ready(self.reader.get_ref(), libc::POLLIN, started, timeout)?;
            }
            let buffer = match self.reader.fill_buf() {
                Err(error) if retryable(&error) => continue,
                result => result?,
            };
            if buffer.is_empty() {
                return Err(Error::Disconnected);
            }
            let newline = buffer.iter().position(|&byte| byte == b'\n');
            let count = newline.map_or(buffer.len(), |index| index + 1);
            if self.line.len() + count > MAX_LINE {
                return Err(Error::Protocol("message exceeds line limit"));
            }
            self.line.extend_from_slice(&buffer[..count]);
            self.reader.consume(count);
            if newline.is_some() {
                let result = serde_json::from_slice(&self.line).map_err(Error::Json);
                self.line.clear();
                return result;
            }
        }
    }
}

fn retryable(error: &io::Error) -> bool {
    matches!(error.kind(), io::ErrorKind::Interrupted | io::ErrorKind::WouldBlock)
}

fn ready(stream: &File, events: libc::c_short, started: Instant, timeout: Duration) -> Result<(), Error> {
    let mut fd = libc::pollfd {
        fd: stream.as_raw_fd(),
        events,
        revents: 0,
    };
    loop {
        let left = remaining(started, timeout)?;
        let millis = left.as_millis().saturating_add(1).min(i32::MAX as u128) as i32;
        // The socket lives through the call and fd points to one initialized pollfd.
        let result = unsafe { libc::poll(&mut fd, 1, millis) };
        if result > 0 {
            return Ok(());
        }
        if result < 0 {
            let error = io::Error::last_os_error();
            if error.kind() != io::ErrorKind::Interrupted {
                return Err(error.into());
            }
        }
    }
}

fn remaining(started: Instant, timeout: Duration) -> Result<Duration, Error> {
    timeout
        .checked_sub(started.elapsed())
        .filter(|left| !left.is_zero())
        .ok_or(Error::Timeout)
}

#[cfg(test)]
mod tests;
