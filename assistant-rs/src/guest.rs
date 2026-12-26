//! Guest-only Driver: never consults host focus or emits host input.
use crate::{
    Result,
    backend::{Action, Caps, Driver, Frame, Outcome},
    desktop,
    lines::{Button, Line},
    uia,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::{
    io::Cursor,
    time::{Duration, Instant},
};

pub const MAX_REPLY: usize = 24 * 1024 * 1024;
pub const MAX_PNG: usize = 16 * 1024 * 1024;
/// Live Zorin 18 (2880x1800, GNOME Wayland) needed 9.5-16 s per guest screenshot (new guest
/// process + Mutter screencast + 10 MB PNG over QGA); a 15 s cap failed observations
/// spuriously. The caller's deadline (30 s per MCP action) still bounds everything.
pub const CAPTURE_BUDGET: Duration = Duration::from_secs(25);
pub trait Channel: Send {
    fn call(&self, desktop: &str, request: Value, deadline: Instant) -> Result<Value>;
}
pub struct Bridge;
impl Channel for Bridge {
    fn call(&self, desktop: &str, mut request: Value, deadline: Instant) -> Result<Value> {
        request["desktop"] = desktop.into();
        request["_uia_source"] = include_str!("../../integrations/uia/uia_host.py").into();
        request["_zorin_source"] =
            include_str!("../../integrations/computer-use/zorin_guest.py").into();
        let mut cmd = std::process::Command::new("python3");
        cmd.args([
            "-c",
            include_str!("../../integrations/computer-use/bridge.py"),
        ]);
        let out = crate::process::run(
            &mut cmd,
            Some(&serde_json::to_vec(&request)?),
            deadline,
            MAX_REPLY,
            false,
            false,
        )?;
        if out.code != 0 {
            return crate::fail("Konuk köprüsü kullanılamıyor.");
        }
        Ok(serde_json::from_slice(&out.bytes)?)
    }
}
pub struct GuestDriver<C = Bridge> {
    pub desktop: String,
    pub channel: C,
    /// Original PNG of the last screenshot (handed to Retained::observe unchanged).
    pub last_png: Option<Vec<u8>>,
}
impl<C: Channel> GuestDriver<C> {
    pub fn query(&self, value: Value, deadline: Instant) -> Result<Value> {
        self.channel.call(&self.desktop, value, deadline)
    }
    pub fn semantic(&self, line: &Line, deadline: Instant) -> uia::InputObservation {
        let mut request = json!({"op":"observe", "timeout_ms":1200});
        if let Some((x, y)) = line.point() {
            request["x"] = x.into();
            request["y"] = y.into();
        }
        let control = self.query(request, deadline).ok().and_then(|mut v| {
            if v["is_password"] == true {
                for key in ["value", "text", "selection_start", "selection_end"] {
                    v[key] = Value::Null;
                }
            }
            serde_json::from_value::<uia::ControlObservation>(v).ok()
        });
        // Both guest adapters implement the same semantic snapshot contract.
        uia::InputObservation::Windows(control)
    }
}
pub fn command(line: &Line) -> Result<String> {
    Ok(match line {
        Line::Click {
            x,
            y,
            button: Button::Left,
            count: 1,
        } => format!("click {x} {y}"),
        Line::Click {
            x,
            y,
            button: Button::Left,
            count: 2,
        }
        | Line::Double { x, y } => format!("dclick {x} {y}"),
        Line::Click {
            x,
            y,
            button,
            count,
        } => format!(
            "pointer {x} {y} {} {count}",
            match button {
                Button::Left => "left",
                Button::Right => "right",
                Button::Middle => "middle",
            }
        ),
        Line::Type { text } => format!("text {text}"),
        Line::Press { keys } => format!(
            "keys {}",
            desktop::sendkeys_press(keys).ok_or("Desteklenmeyen tuş.")?
        ),
        Line::Scroll { x, y, dx, dy } => format!("scroll {x} {y} {dx} {dy}"),
        Line::Drag { x1, y1, x2, y2 } => format!("drag {x1} {y1} {x2} {y2}"),
        _ => return crate::fail("Desteklenmeyen konuk eylemi."),
    })
}
impl<C: Channel> Driver for GuestDriver<C> {
    fn ui_tree(&self, label: Option<&str>) -> Result<Value> {
        let value = self.query(
            json!({"op":if label.is_some(){"find"}else{"dump"},"label":label.unwrap_or("")}),
            Instant::now() + Duration::from_secs(8),
        )?;
        Ok(public_tree(value))
    }
    fn name(&self) -> &str {
        &self.desktop
    }
    fn capabilities(&self) -> Caps {
        Caps {
            visual: true,
            semantic: true,
            keyboard: true,
            pointer: true,
        }
    }
    fn input_path(&self) -> Option<&'static str> {
        Some("guest")
    }
    fn capture(&mut self) -> Result<Frame> {
        self.capture_until(Instant::now() + CAPTURE_BUDGET)
    }
    fn take_png(&mut self) -> Option<Vec<u8>> {
        self.last_png.take()
    }
    fn execute(&mut self, action: Action, frame: &Frame) -> Result<Outcome> {
        self.execute_impl(action, frame)
    }
    fn input_observation_until(
        &self,
        line: &Line,
        _: &Frame,
        deadline: Instant,
    ) -> uia::InputObservation {
        if !matches!(
            line,
            Line::Click { .. } | Line::Double { .. } | Line::Type { .. } | Line::Press { .. }
        ) {
            return uia::InputObservation::NotRequired;
        }
        self.semantic(line, deadline)
    }
    fn input_observation(&self, line: &Line, frame: &Frame) -> uia::InputObservation {
        self.input_observation_until(line, frame, Instant::now() + Duration::from_secs(4))
    }
}
impl<C: Channel> GuestDriver<C> {
    /// Screenshot bounded by the caller's deadline (an action's fresh-target check must
    /// not start a new 15 s budget when only milliseconds remain).
    fn capture_until(&mut self, deadline: Instant) -> Result<Frame> {
        let deadline = deadline.min(Instant::now() + CAPTURE_BUDGET);
        let reply = self.query(json!({"op":"screenshot"}), deadline)?;
        if reply["ok"] != true {
            return crate::fail("Konuk ekranı yakalanamadı.");
        }
        let data = reply["png"].as_str().ok_or("PNG eksik.")?;
        if data.len() > MAX_REPLY {
            return crate::fail("PNG boyut sınırı.");
        }
        let bytes = STANDARD.decode(data)?;
        if bytes.len() > MAX_PNG {
            return crate::fail("PNG boyut sınırı.");
        }
        let mut reader = image::ImageReader::new(Cursor::new(&bytes)).with_guessed_format()?;
        let mut limits = image::Limits::default();
        limits.max_image_width = Some(4096);
        limits.max_image_height = Some(4096);
        limits.max_alloc = Some(64 * 1024 * 1024);
        reader.limits(limits);
        if reader.format() != Some(image::ImageFormat::Png) {
            return crate::fail("PNG gerekli.");
        }
        let rgb = reader.decode()?.to_rgb8();
        if rgb.width() == 0
            || rgb.height() == 0
            || u64::from(rgb.width()) * u64::from(rgb.height()) > 8_000_000
        {
            return crate::fail("Ekran boyut sınırı.");
        }
        let geometry = json!([self.desktop, rgb.width(), rgb.height()]);
        self.last_png = Some(bytes);
        Ok(Frame {
            rgb,
            jpeg: vec![],
            geometry,
            output: self.desktop.clone(),
        })
    }
    fn execute_impl(&mut self, action: Action, frame: &Frame) -> Result<Outcome> {
        let Action::Screen { line, deadline } = action else {
            return crate::fail("Konuk eylemi gerekli.");
        };
        crate::process::check(deadline)?;
        desktop::bounds(&line, frame.width(), frame.height())?;
        if let Line::Wait { ms } = line {
            if ms > 10_000
                || Duration::from_millis(ms) > deadline.saturating_duration_since(Instant::now())
            {
                return crate::fail("Bekleme sınırı.");
            }
            // Sleep in slices so the stop file / deadline still cancel a long wait.
            let end = Instant::now() + Duration::from_millis(ms);
            while Instant::now() < end {
                crate::process::check(deadline)?;
                std::thread::sleep(Duration::from_millis(20).min(end.saturating_duration_since(Instant::now())));
            }
            return Ok(Outcome::Executed);
        }
        // Keep the worker's independent fresh-image target check at the Driver boundary.
        let fresh = self.capture_until(deadline)?;
        crate::process::check(deadline)?;
        if !desktop::same_target(frame, &fresh, &line) {
            return crate::fail("Hedef değişti; girdi gönderilmedi.");
        }
        let mut request = json!({"op":"input", "id":unique_id(), "cmd":command(&line)?});
        request["width"] = frame.width().into();
        request["height"] = frame.height().into();
        if let Line::Press { keys } = &line {
            request["keys"] = json!(keys);
        }
        let reply = self.query(request, deadline)?;
        if reply["status"] != "completed" || reply["ok"] != true {
            return crate::fail("Girdi reddedildi veya belirsiz; yeniden gönderilmedi.");
        }
        Ok(Outcome::Executed)
    }
}
// Only bounded metadata crosses MCP. Value/Text observations stay inside the verifier.
fn public_tree(value: Value) -> Value {
    let mut out = json!({"ok":value["ok"] == true,"exact":value["exact"] == true});
    for key in ["gw", "gh"] {
        if value[key].is_u64() {
            out[key] = value[key].clone();
        }
    }
    for key in ["elements", "matches", "windows"] {
        if let Some(items) = value[key].as_array() {
            let items: Vec<_> = items
                .iter()
                .take(400)
                .filter(|v| v["is_password"] != true)
                .map(|v| {
                    let mut item = json!({});
                    for field in ["name", "type", "win"] {
                        if let Some(s) = v[field].as_str() {
                            item[field] = s.chars().take(512).collect::<String>().into();
                        }
                    }
                    for field in ["cx", "cy", "w", "h"] {
                        if v[field].is_i64() {
                            item[field] = v[field].clone();
                        }
                    }
                    item
                })
                .collect();
            out[key] = json!(items);
        }
    }
    out
}
fn unique_id() -> String {
    use std::sync::atomic::{AtomicU64, Ordering};
    static NEXT: AtomicU64 = AtomicU64::new(1);
    format!(
        "{}-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap_or_default()
            .as_nanos(),
        NEXT.fetch_add(1, Ordering::Relaxed)
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    struct Password;
    impl Channel for Password {
        fn call(&self, _: &str, _: Value, _: Instant) -> Result<Value> {
            Ok(
                json!({"ok":true,"runtime_id":"password","is_password":true,"value":"DO NOT READ","text":"DO NOT READ","focused":true,"target_id":null}),
            )
        }
    }
    #[test]
    fn password_snapshot_cannot_verify_even_if_provider_accidentally_supplies_text() {
        let driver = GuestDriver {
            desktop: "windows".into(),
            channel: Password,
            last_png: None,
        };
        let line = Line::Type {
            text: "DO NOT READ".into(),
        };
        let before = driver.semantic(&line, Instant::now() + Duration::from_secs(1));
        let after = driver.semantic(&line, Instant::now() + Duration::from_secs(1));
        assert_eq!(
            uia::verify_input(&line, &before, after),
            Some(uia::Verification::Inconclusive)
        );
    }
    #[test]
    fn public_tree_never_returns_password_nodes_or_value_text() {
        let v = public_tree(
            json!({"ok":true,"elements":[{"name":"secret","is_password":true,"value":"pw"},{"name":"label","cx":12,"cy":3,"value":"private","text":"private"}],"value":"hidden"}),
        );
        assert_eq!(v["elements"].as_array().unwrap().len(), 1);
        let s = v.to_string();
        assert!(!s.contains("secret"));
        assert!(!s.contains("private"));
        assert!(!s.contains("hidden"));
    }
    #[test]
    fn chords_and_extended_pointer_commands_use_existing_input_mailbox() {
        assert_eq!(
            command(&Line::Press {
                keys: vec!["ctrl".into(), "a".into()]
            })
            .unwrap(),
            "keys ^a"
        );
        assert_eq!(
            command(&Line::Click {
                x: 100,
                y: 200,
                button: Button::Right,
                count: 3
            })
            .unwrap(),
            "pointer 100 200 right 3"
        );
        assert_eq!(
            command(&Line::Scroll {
                x: 1,
                y: 2,
                dx: 120,
                dy: -240
            })
            .unwrap(),
            "scroll 1 2 120 -240"
        );
        assert_eq!(
            command(&Line::Drag {
                x1: 0,
                y1: 1,
                x2: 1919,
                y2: 1199
            })
            .unwrap(),
            "drag 0 1 1919 1199"
        );
    }
}
