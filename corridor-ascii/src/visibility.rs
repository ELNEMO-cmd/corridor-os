//! Sway keeps background surfaces visible behind host windows. Use its workspace
//! events in addition to Wayland frame callbacks to stop work away from Home.
use std::{
    env,
    io::{self, Read, Write},
    os::{
        fd::{AsFd, BorrowedFd},
        unix::net::UnixStream,
    },
};

use serde_json::Value;

const WORKSPACES: u32 = 1;
const SUBSCRIBE: u32 = 2;
const WORKSPACE_EVENT: u32 = 0x8000_0000;
const OUTPUT_EVENT: u32 = 0x8000_0001;
const HEADER: usize = 14;
const MAX_PAYLOAD: usize = 1024 * 1024;

pub struct Visibility {
    stream: Option<UnixStream>,
    queued: Vec<u8>,
    home: bool,
    pending: bool,
}

impl Visibility {
    pub fn connect() -> io::Result<Self> {
        let stream = env::var_os("SWAYSOCK")
            .map(UnixStream::connect)
            .transpose()?;
        let mut visibility = Self {
            home: stream.is_none(),
            stream,
            queued: Vec::new(),
            pending: false,
        };
        if let Some(stream) = &visibility.stream {
            stream.set_nonblocking(true)?;
            visibility.send(SUBSCRIBE, br#"["workspace","output"]"#)?;
            visibility.refresh()?;
        }
        Ok(visibility)
    }

    pub fn home(&self) -> bool {
        self.home
    }

    pub fn fd(&self) -> Option<BorrowedFd<'_>> {
        self.stream.as_ref().map(AsFd::as_fd)
    }

    fn send(&self, kind: u32, body: &[u8]) -> io::Result<()> {
        let mut message = Vec::from(*b"i3-ipc");
        message.extend((body.len() as u32).to_le_bytes());
        message.extend(kind.to_le_bytes());
        message.extend(body);
        self.stream.as_ref().expect("connected").write_all(&message)
    }

    fn refresh(&mut self) -> io::Result<()> {
        self.pending = true;
        self.send(WORKSPACES, b"")
    }

    pub fn update(&mut self) -> io::Result<()> {
        let Some(mut stream) = self.stream.as_ref() else {
            return Ok(());
        };
        let mut buffer = [0; 4096];
        loop {
            match stream.read(&mut buffer) {
                Ok(0) => {
                    self.stream = None;
                    self.home = false;
                    return Ok(());
                }
                Ok(n) => self.queued.extend_from_slice(&buffer[..n]),
                Err(error) if error.kind() == io::ErrorKind::WouldBlock => break,
                Err(error) if error.kind() == io::ErrorKind::Interrupted => continue,
                Err(error) => return Err(error),
            }
            if self.queued.len() > MAX_PAYLOAD + HEADER {
                return Err(io::Error::other("oversize Sway response"));
            }
        }
        let mut refresh = false;
        let mut consumed = 0;
        while self.queued.len() - consumed >= HEADER {
            let frame = &self.queued[consumed..];
            let length = u32::from_le_bytes(frame[6..10].try_into().unwrap()) as usize;
            if &frame[..6] != b"i3-ipc" || length > MAX_PAYLOAD {
                return Err(io::Error::other("invalid Sway response"));
            }
            if frame.len() < HEADER + length {
                break;
            }
            let kind = u32::from_le_bytes(frame[10..HEADER].try_into().unwrap());
            let payload = &frame[HEADER..][..length];
            match kind {
                SUBSCRIBE => {
                    let response: Value = serde_json::from_slice(payload)?;
                    if response["success"] != true {
                        return Err(io::Error::other("Sway workspace subscription rejected"));
                    }
                }
                WORKSPACES => {
                    self.home = home_visible(&serde_json::from_slice::<Vec<Value>>(payload)?);
                    self.pending = false;
                    // A completed query already includes earlier events on this stream.
                    refresh = false;
                }
                WORKSPACE_EVENT => {
                    let event: Value = serde_json::from_slice(payload)?;
                    if matches!(
                        event["change"].as_str(),
                        Some("focus" | "init" | "empty" | "move" | "rename")
                    ) {
                        if event["change"] == "focus" && is_door(&event["current"]["name"]) {
                            self.home = false;
                        }
                        refresh = true;
                    }
                }
                OUTPUT_EVENT => refresh = true,
                _ => {}
            }
            consumed += HEADER + length;
        }
        self.queued.drain(..consumed);
        if refresh && !self.pending {
            // Hold frames until a fresh workspace snapshot resolves the event.
            self.home = false;
            self.refresh()?;
        }
        Ok(())
    }
}

fn is_door(name: &Value) -> bool {
    matches!(name.as_str(), Some("zorin" | "windows"))
}

fn home_visible(workspaces: &[Value]) -> bool {
    workspaces
        .iter()
        .any(|entry| entry["visible"] == true && entry["name"] == "ultra")
        && !workspaces
            .iter()
            .any(|entry| entry["focused"] == true && is_door(&entry["name"]))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn visibility_follows_home_and_focused_doors_across_outputs() {
        let home = json!({"name":"ultra", "visible":true});
        assert!(home_visible(std::slice::from_ref(&home)));
        assert!(home_visible(&[
            home.clone(),
            json!({"name":"2", "focused":true})
        ]));
        for name in ["zorin", "windows"] {
            assert!(!home_visible(&[
                home.clone(),
                json!({"name":name, "focused":true})
            ]));
        }
        assert!(!home_visible(&[json!({"name":"ultra", "visible":false})]));
    }
}
