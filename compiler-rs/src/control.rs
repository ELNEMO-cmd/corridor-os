//! Shared framing for the corridor control client and supervisor.

use serde_json::{Value, json};
use std::{
    fs::File,
    io::{self, Read, Write},
    os::fd::{AsRawFd, OwnedFd},
    os::unix::net::UnixStream,
    path::Path,
    time::{Duration, Instant},
};

pub const DEFAULT_SOCKET: &str = "/run/corridor/control.sock";
const MAX_LINE: usize = 16 * 1024;
const CLIENT_TIMEOUT: Duration = Duration::from_secs(3);

pub fn wait_ready(file: &File, events: libc::c_short, start: Instant, timeout: Duration) -> io::Result<()> {
    let mut fd = libc::pollfd {
        fd: file.as_raw_fd(),
        events,
        revents: 0,
    };
    loop {
        let left = timeout
            .checked_sub(start.elapsed())
            .filter(|time| !time.is_zero())
            .ok_or_else(|| io::Error::new(io::ErrorKind::TimedOut, "socket deadline expired"))?;
        let millis = left.as_millis().saturating_add(1).min(i32::MAX as u128) as i32;
        // The socket lives through the call and fd points to one initialized pollfd.
        let result = unsafe { libc::poll(&mut fd, 1, millis) };
        if result > 0 {
            return Ok(());
        }
        if result < 0 {
            let error = io::Error::last_os_error();
            if error.kind() != io::ErrorKind::Interrupted {
                return Err(error);
            }
        }
    }
}

pub fn read_line(stream: &mut File, timeout: Duration) -> io::Result<Value> {
    let start = Instant::now();
    let mut line = Vec::new();
    while line.len() < MAX_LINE {
        wait_ready(stream, libc::POLLIN, start, timeout)?;
        let mut byte = [0];
        stream.read_exact(&mut byte)?;
        if byte[0] == b'\n' {
            return serde_json::from_slice(&line).map_err(|e| io::Error::new(io::ErrorKind::InvalidData, e));
        }
        line.push(byte[0]);
    }
    Err(io::Error::new(io::ErrorKind::InvalidData, "control line exceeds limit"))
}

pub fn write_line(stream: &mut File, value: &Value, timeout: Duration) -> io::Result<()> {
    let mut line = serde_json::to_vec(value)?;
    if line.len() >= MAX_LINE {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "control line exceeds limit"));
    }
    line.push(b'\n');
    let start = Instant::now();
    let mut unsent = line.as_slice();
    while !unsent.is_empty() {
        wait_ready(stream, libc::POLLOUT, start, timeout)?;
        match stream.write(unsent)? {
            0 => return Err(io::ErrorKind::WriteZero.into()),
            count => unsent = &unsent[count..],
        }
    }
    Ok(())
}

pub fn exchange(stream: UnixStream, request: &Value) -> io::Result<Value> {
    stream.set_nonblocking(true)?;
    let mut stream = File::from(OwnedFd::from(stream));
    write_line(&mut stream, request, CLIENT_TIMEOUT)?;
    // eGPU hot-plug waits up to 30 s for QMP device events on the daemon side.
    let timeout = match request["command"].as_str() {
        Some("eco") => Duration::from_secs(30),
        Some("gpu") => Duration::from_secs(35),
        _ => CLIENT_TIMEOUT,
    };
    read_line(&mut stream, timeout)
}

pub(crate) fn run(
    args: &[String],
    out: &mut dyn Write,
    err: &mut dyn Write,
    connect: impl FnOnce(&Path) -> io::Result<UnixStream>,
) -> i32 {
    let command = args[0].as_str();
    let (positional, socket) = match args {
        [rest @ .., flag, path] if flag == "--socket" => (rest, path.as_str()),
        _ => (args, DEFAULT_SOCKET),
    };
    let request = match positional {
        [_] if command == "status" => json!({"command":command}),
        [_, action] if command == "brightness" && matches!(action.as_str(), "get" | "up" | "down") => {
            json!({"command":command,"action":action})
        }
        [_, action] if command == "eco" && matches!(action.as_str(), "on" | "off" | "status") => {
            json!({"command":command,"action":action})
        }
        [_, action] if command == "gpu" && matches!(action.as_str(), "attach" | "detach") => {
            json!({"command":command,"action":action})
        }
        [_, door] if matches!(command, "start" | "stop" | "show") && matches!(door.as_str(), "zorin" | "windows") => {
            json!({"command":command,"door":door})
        }
        _ => {
            let _ = writeln!(
                err,
                "usage: corridor status | start/stop/show zorin|windows | eco on|off|status | gpu attach|detach | brightness get|up|down [--socket PATH]"
            );
            return 2;
        }
    };
    match connect(Path::new(socket)).and_then(|stream| exchange(stream, &request)) {
        Ok(reply) => {
            let _ = writeln!(out, "{reply}");
            i32::from(reply["ok"] != true)
        }
        Err(error) => {
            let _ = writeln!(err, "corridor control {}: {error}", socket);
            1
        }
    }
}
