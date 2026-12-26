use super::*;
use crate::effects::gamepads::{UsbAction, UsbOwner};

#[derive(Default)]
pub(super) struct UsbControl {
    pub changed: bool,
    pub in_flight: bool,
    pub snapshot: Vec<Value>,
    pub status: Option<String>,
    action: Option<UsbAction>,
}

impl UsbControl {
    pub fn request(&mut self, request: &Request) -> Reply {
        let pending = self.in_flight || self.action.is_some();
        let action = request["action"].as_str().unwrap_or("list");
        if action == "list" {
            let start = request["offset"].as_u64().unwrap_or(0).min(self.snapshot.len() as u64) as usize;
            let end = (start + 32).min(self.snapshot.len());
            return json!({"ok":true, "devices":self.snapshot[start..end], "pending":pending,
                "status":self.status, "total":self.snapshot.len(), "next_offset":(end < self.snapshot.len()).then_some(end)});
        }
        if pending {
            return error("Wait for the current device change to finish");
        }
        let Some(id) = request["id"].as_str() else {
            return error("Select a USB device");
        };
        let Some(device) = self.snapshot.iter().find(|device| device["id"] == id) else {
            return error("Device unplugged or changed modes. Select it again.");
        };
        if device["movable"] != true {
            return error("This device is reserved for the host");
        }
        let id = id.to_owned();
        self.action = Some(match action {
            "move" => {
                let Some(owner) = request["owner"].as_str().and_then(UsbOwner::parse) else {
                    return error("Choose Host, Zorin or Windows");
                };
                UsbAction::Move { id, owner }
            }
            "reconnect" => UsbAction::Reconnect { id },
            _ => return error("Choose list, move or reconnect"),
        });
        self.status = None;
        json!({"ok":true,"pending":true})
    }
}

impl<B: Backend + Send + 'static> Runtime<B> {
    pub(super) fn poll_usb(&mut self) -> io::Result<()> {
        if self.worker.is_some() || (!self.usb.changed && self.usb.action.is_none()) {
            return Ok(());
        }
        self.usb.changed = false;
        let action = self.usb.action.take();
        let mut effects = self.effects.take().unwrap();
        if effects.backend.usb_devices().is_none() {
            self.effects = Some(effects);
            return Ok(());
        }
        self.usb.in_flight = action.is_some();
        self.worker = Some(
            std::thread::Builder::new()
                .name("corridord-usb".into())
                .spawn(move || {
                    effects.sync_usb(action);
                    (effects, None)
                })?,
        );
        Ok(())
    }
}
