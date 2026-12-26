use crate::{effects::Backend, runtime::Runtime};
use corridor::control::{read_line, write_line};
use serde_json::json;
use std::{
    fs::File,
    io,
    os::{fd::OwnedFd, unix::net::UnixStream},
    time::Duration,
};

const REQUEST_TIMEOUT: Duration = Duration::from_millis(250);
const SETTINGS_REQUEST_TIMEOUT: Duration = Duration::from_millis(50);

pub fn serve_connection<B: Backend + Send + 'static>(
    stream: UnixStream,
    supervisor: &mut Runtime<B>,
) -> io::Result<()> {
    serve(stream, REQUEST_TIMEOUT, |request| supervisor.dispatch(request))
}

/// This socket is writable by the kiosk session. Only the explicit host
/// settings and generation-checked door actions are available here.
pub fn serve_settings_connection<B: Backend + Send + 'static>(
    stream: UnixStream,
    supervisor: &mut Runtime<B>,
) -> io::Result<()> {
    serve(stream, SETTINGS_REQUEST_TIMEOUT, |request| {
        match request["command"].as_str() {
            Some("door-actions") => supervisor.door_panel_action(request),
            Some("appearance" | "brightness" | "power" | "usb" | "zorin-import" | "zorin-recovery") => {
                supervisor.dispatch(request)
            }
            _ => json!({"ok":false, "error":"This socket provides only host settings."}),
        }
    })
}

fn serve(
    stream: UnixStream,
    timeout: Duration,
    dispatch: impl FnOnce(serde_json::Value) -> serde_json::Value,
) -> io::Result<()> {
    stream.set_nonblocking(true)?;
    let mut stream = File::from(OwnedFd::from(stream));
    let reply = match read_line(&mut stream, timeout) {
        Ok(request) => dispatch(request),
        Err(error) => json!({"ok":false, "error":error.to_string()}),
    };
    write_line(&mut stream, &reply, timeout)
}

#[cfg(test)]
mod tests;
