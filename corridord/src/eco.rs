//! Ultra mode manages the kiosk apps. Systemd tracks the session across daemon restarts.

use serde_json::{Value, json};
use std::io;

pub struct Eco {
    set_session: fn(bool) -> io::Result<()>,
    session_active: fn() -> io::Result<bool>,
}

impl Eco {
    pub fn new(set_session: fn(bool) -> io::Result<()>, session_active: fn() -> io::Result<bool>) -> Self {
        Self {
            set_session,
            session_active,
        }
    }

    pub fn active(&self) -> io::Result<bool> {
        (self.session_active)()
    }

    pub fn status(&self) -> io::Result<Value> {
        Ok(json!({"ok":true,"enabled":self.active()?}))
    }

    pub fn on(&self) -> io::Result<()> {
        (self.set_session)(true)
    }

    pub fn off(&self) -> io::Result<()> {
        (self.set_session)(false)
    }
}
