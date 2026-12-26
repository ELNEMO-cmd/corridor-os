//! UIA lookup and guest-window restore over a bounded Unix socket request.
use crate::desktop;
use serde::Deserialize;
use std::{
    io::{Read, Write},
    os::{
        fd::{AsRawFd, FromRawFd},
        unix::{ffi::OsStrExt, net::UnixStream},
    },
    path::Path,
    time::{Duration, Instant},
};

const TIMEOUT: Duration = Duration::from_secs(3);
const MAX_RESPONSE: usize = 64 * 1024;

pub enum Grounding {
    Found((i64, i64)),
    Missing,
    Unavailable,
}

pub fn uia_ground(task: &str, frame: &desktop::Frame) -> Grounding {
    // No quoted/UPPERCASE label: the host matches control names found in the task text itself.
    let label = label(task).unwrap_or_default();
    if desktop::focused_workspace().unwrap_or_default() != "windows" {
        return Grounding::Unavailable;
    }
    let task_text: String = task.chars().take(600).collect();
    let Some(response) = socket_request(
        serde_json::json!({"op":"find", "label":label, "title":window_title(task).unwrap_or(""), "task":task_text}),
    ) else {
        return Grounding::Unavailable;
    };
    grounding_response(&response, task, frame)
}

fn grounding_response(response: &[u8], task: &str, frame: &desktop::Frame) -> Grounding {
    if let Some(point) = response_point(response, task, frame) {
        return Grounding::Found(point);
    }
    // Offscreen elements may be omitted by uiad entirely. Do not let a VLM
    // guess bypass window recovery when UIA reports no visible target.
    if let Ok(reply) = serde_json::from_slice::<Response>(response)
        && reply.ok
            && reply.gw > 0
            && reply.gh > 0
            && (reply.matches.is_empty()
                || (reply.matches.iter().all(|m| {
                    m.cx < 0.0
                        || m.cy < 0.0
                        || m.cx >= f64::from(reply.gw)
                        || m.cy >= f64::from(reply.gh)
                })))
        {
            return Grounding::Missing;
        }
    Grounding::Unavailable
}

/// Move offscreen guest windows into the 1920-pixel guest workspace.
/// True only if the host confirms that at least one window moved.
pub fn fit() -> bool {
    fit_request(socket_request)
}

fn fit_request(send: impl FnOnce(serde_json::Value) -> Option<Vec<u8>>) -> bool {
    send(serde_json::json!({"op":"fit", "gw":1920}))
        .and_then(|bytes| serde_json::from_slice::<serde_json::Value>(&bytes).ok())
        .is_some_and(|reply| {
            reply.get("ok").and_then(|v| v.as_bool()) == Some(true)
                && reply
                    .get("moved")
                    .and_then(|v| v.as_u64())
                    .is_some_and(|n| n > 0)
        })
}

/// Restore a minimized guest window. Transport and protocol errors fail closed.
pub fn restore(title: &str) -> bool {
    restore_request(title, socket_request)
}

fn restore_request(title: &str, send: impl FnOnce(serde_json::Value) -> Option<Vec<u8>>) -> bool {
    send(serde_json::json!({"op":"restore", "title":title}))
        .and_then(|bytes| serde_json::from_slice::<serde_json::Value>(&bytes).ok())
        .is_some_and(|reply| reply.get("ok").and_then(|v| v.as_bool()) == Some(true))
}

// A unique ID spans submission and read-only recovery; input is NEVER retried.
fn request_id() -> String {
    use std::sync::atomic::{AtomicU64, Ordering};
    static NEXT: AtomicU64 = AtomicU64::new(1);
    format!("{}-{}-{}", std::process::id(),
        std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).unwrap_or_default().as_nanos(),
        NEXT.fetch_add(1, Ordering::Relaxed))
}

fn input_budget(cmd: &str) -> Duration {
    let delay = if let Some(text) = cmd.strip_prefix("keys ") {
        text.encode_utf16().count() as u64 * 120
    } else if let Some(text) = cmd.strip_prefix("text ") {
        text.encode_utf16().count() as u64 * 2
    } else { 0 };
    Duration::from_secs(5) + Duration::from_millis(delay)
}

/// ACK confirms delivery, not the independently observed effect.
pub fn guest_input(cmd: &str, deadline: Instant) -> bool {
    let id = request_id();
    guest_input_request(cmd, &id, |value| {
        let timeout = if value["op"] == "input" { input_budget(cmd) + Duration::from_secs(1) }
            else { Duration::from_secs(3) };
        let timeout = timeout.min(deadline.saturating_duration_since(Instant::now()));
        if timeout.is_zero() { return None; }
        socket_request_with_timeout(value, timeout)
    })
}

fn guest_input_request(cmd: &str, id: &str, mut send: impl FnMut(serde_json::Value) -> Option<Vec<u8>>) -> bool {
    fn status(bytes: Option<Vec<u8>>, id: &str) -> Option<bool> {
        let reply: serde_json::Value = serde_json::from_slice(&bytes?).ok()?;
        if reply["id"].as_str() != Some(id) { return None; }
        match reply["status"].as_str() {
            Some("completed") if reply["ok"] == true => Some(true),
            Some("failed") => Some(false),
            _ => None,
        }
    }
    status(send(serde_json::json!({"op":"input", "id":id, "cmd":cmd})), id)
        .unwrap_or_else(|| status(send(serde_json::json!({"op":"input_result", "id":id})), id).unwrap_or(false))
}

#[derive(Debug, Deserialize)]
#[allow(dead_code)] // `focused` is deserialized for the shared guest contract.
pub struct ControlObservation {
    ok: bool,
    runtime_id: String,
    value: Option<String>,
    text: Option<String>,
    focused: bool,
    target_id: Option<String>,
    #[serde(default)]
    selection_start: Option<usize>,
    #[serde(default)]
    selection_end: Option<usize>,
    #[serde(default)]
    toggle: Option<i32>,
    #[serde(default)]
    selected: Option<bool>,
    #[serde(default)]
    activation: bool,
    #[serde(default)]
    signature: Option<String>,
    #[serde(default)]
    modal: bool,
}

pub enum InputObservation {
    NotRequired,
    Windows(Option<ControlObservation>),
}

#[derive(Debug, PartialEq, Clone, Copy)]
pub enum Verification { Verified, Failed, Inconclusive }
impl Verification {
    pub fn report(self) -> (&'static str, &'static str, &'static str) {
        match self {
            Self::Verified => ("done", "verified", "İşlem yeni Windows UIA gözlemiyle doğrulandı."),
            Self::Failed => ("failed", "failed", "Yazılan metin ilgili kontrolün Value/Text içeriğinde görünmüyor; doğrulama başarısız."),
            Self::Inconclusive => ("inconclusive", "inconclusive", "Windows UIA ile sonuç doğrulanamadı; kontrol, odak veya Value/Text okunamadı ya da odak eşleşmedi."),
        }
    }
}

pub fn observe_input_until(line: &crate::lines::Line, frame: &desktop::Frame, deadline: Instant) -> Option<ControlObservation> {
    let timeout = Duration::from_secs(3).min(deadline.saturating_duration_since(Instant::now()));
    if timeout.is_zero() { return None; }
    let mut value = serde_json::json!({"op":"observe", "timeout_ms":timeout.as_millis().max(1)});
    if matches!(line, crate::lines::Line::Click { .. } | crate::lines::Line::Double { .. }) {
        let (x, y) = line.point()?;
        let (x, y) = guest_point(x, y, frame)?;
        value["x"] = x.into(); value["y"] = y.into();
    }
    let reply: ControlObservation = serde_json::from_slice(
        &socket_request_with_timeout(value, timeout)?).ok()?;
    (reply.ok && !reply.runtime_id.is_empty()).then_some(reply)
}

pub fn verify_input(line: &crate::lines::Line, before: &InputObservation, after: InputObservation) -> Option<Verification> {
    let InputObservation::Windows(before) = before else { return None; };
    let InputObservation::Windows(Some(after)) = after else { return Some(Verification::Inconclusive); };
    if !after.ok || after.runtime_id.is_empty() { return Some(Verification::Inconclusive); }
    if after.modal && !before.as_ref().is_some_and(|b| b.modal) { return Some(Verification::Inconclusive); }
    Some(match line {
        crate::lines::Line::Type { text } => {
            if !before.as_ref().is_some_and(|b| b.ok && b.runtime_id == after.runtime_id) {
                Verification::Inconclusive
            } else {
                let expected = text.replace("\r\n", "\n").replace('\r', "\n");
                let readable: Vec<_> = [&after.value, &after.text].into_iter().flatten().collect();
                if expected.is_empty() || readable.is_empty() { Verification::Inconclusive }
                else if let Some(b) = before.as_ref().filter(|b| b.selection_start.is_some() && b.selection_end.is_some()) {
                    verify_replacement(b, &after, text)
                }
                else if before.as_ref().is_some_and(|b| [&b.value, &b.text].into_iter().flatten()
                    .any(|value| value.replace("\r\n", "\n").replace('\r', "\n").contains(&expected))) { Verification::Inconclusive }
                else if readable.iter().any(|value| value.replace("\r\n", "\n").replace('\r', "\n").contains(&expected))
                    && before.as_ref().is_some_and(|b| b.value != after.value || b.text != after.text) { Verification::Verified }
                else { Verification::Failed }
            }
        }
        crate::lines::Line::Press { keys } => {
            match before.as_ref().filter(|b| b.runtime_id == after.runtime_id) {
                Some(b) => verify_press(keys, b, &after),
                None => Verification::Inconclusive,
            }
        }
        _ if before.as_ref().is_some_and(|b| b.activation) => {
            if before.as_ref().is_some_and(|b| {
                if b.toggle.is_some() { b.target_id == after.target_id && b.toggle.zip(after.toggle).is_some_and(|(x,y)| x != y) }
                else if b.selected.is_some() { b.target_id == after.target_id && after.selected == Some(true) }
                else { b.signature.is_some() && after.signature.is_some() && b.signature != after.signature }
            }) {
                Verification::Verified
            } else { Verification::Inconclusive }
        }
        // Focus on the same control proves delivery at best, never the effect (a lost
        // Equals click still leaves focus on its button): require pattern evidence above.
        _ => Verification::Inconclusive,
    })
}


fn verify_replacement(before: &ControlObservation, after: &ControlObservation, inserted: &str) -> Verification {
    // UIA range offsets count UTF-16 units, not Rust UTF-8 bytes or Unicode scalars.
    let (old, new) = if let (Some(a), Some(b)) = (&before.text, &after.text) { (a,b) }
        else if let (Some(a), Some(b)) = (&before.value, &after.value) { (a,b) }
        else { return Verification::Inconclusive; };
    let mut units: Vec<_> = old.encode_utf16().collect();
    let (Some(start), Some(end)) = (before.selection_start, before.selection_end) else { return Verification::Inconclusive; };
    if start > end || end > units.len() { return Verification::Inconclusive; }
    units.splice(start..end, inserted.encode_utf16());
    let Ok(expected) = String::from_utf16(&units) else { return Verification::Inconclusive; };
    if expected.replace("\r\n", "\n").replace('\r', "\n") == new.replace("\r\n", "\n").replace('\r', "\n") {
        Verification::Verified
    } else { Verification::Failed }
}

fn verify_press(keys: &[String], before: &ControlObservation, after: &ControlObservation) -> Verification {
    let keys: Vec<_> = keys.iter().map(|k| k.to_lowercase()).collect();
    let content = after.text.as_ref().or(after.value.as_ref());
    let caret = after.selection_start.zip(after.selection_end);
    let verified = match keys.iter().map(String::as_str).collect::<Vec<_>>().as_slice() {
        ["ctrl" | "control", "a"] => content.is_some_and(|t| caret == Some((0, t.encode_utf16().count()))),
        ["home"] => caret.is_some_and(|(a,b)| a == b && content.is_some_and(|t|
            a == 0 || t.encode_utf16().nth(a.saturating_sub(1)) == Some(10))),
        ["end"] => caret.is_some_and(|(a,b)| a == b && content.is_some_and(|t|
            a == t.encode_utf16().count() || matches!(t.encode_utf16().nth(a), Some(10 | 13)))),
        ["return" | "enter"] => before.value != after.value || before.text != after.text
            || (before.signature.is_some() && after.signature.is_some() && before.signature != after.signature),
        _ => false,
    };
    if verified { Verification::Verified } else { Verification::Inconclusive }
}

/// Inverse of response_point: floor frame pixels into the fixed Windows guest.
pub fn guest_point(x: i64, y: i64, frame: &desktop::Frame) -> Option<(i64, i64)> {
    if frame.width() == 0
        || frame.height() == 0
        || x < 0
        || y < 0
        || x >= i64::from(frame.width())
        || y >= i64::from(frame.height())
    {
        return None;
    }
    Some((
        x * 1920 / i64::from(frame.width()),
        y * 1200 / i64::from(frame.height()),
    ))
}

fn socket_request(value: serde_json::Value) -> Option<Vec<u8>> {
    socket_request_with_timeout(value, TIMEOUT)
}

fn socket_request_with_timeout(value: serde_json::Value, timeout: Duration) -> Option<Vec<u8>> {
    let path = std::env::var_os("CORRIDOR_UIA_SOCK")
        .unwrap_or_else(|| "/run/corridor-uia/uia.sock".into());
    let reply = request(Path::new(&path), value, timeout)?;
    // An old bridge (or old worker) must fail loudly, never misread a changed protocol.
    let proto = serde_json::from_slice::<serde_json::Value>(&reply)
        .ok()
        .and_then(|v| v.get("proto").and_then(|p| p.as_u64()));
    if proto != Some(BRIDGE_PROTO) {
        eprintln!("corridor-uia protokol uyumsuz: beklenen {BRIDGE_PROTO}, gelen {proto:?}; köprüyü ve worker'ı birlikte güncelleyin.");
        return None;
    }
    Some(reply)
}
/// Must equal PROTO in integrations/uia/uia_host.py.
const BRIDGE_PROTO: u64 = 4;

/// Only known guest titles may be restored; host applications and control labels are excluded.
pub fn window_title(task: &str) -> Option<&'static str> {
    let words: Vec<_> = task
        .split(|c: char| !c.is_alphanumeric())
        .filter(|w| !w.is_empty())
        .collect();
    for (i, pair) in words.windows(2).enumerate() {
        let title = match (
            pair[0].to_lowercase().as_str(),
            pair[1].to_lowercase().as_str(),
        ) {
            ("cpu", "simulator") => "CPU Simulator",
            ("instruction", "pipeline") => "Instruction Pipeline",
            _ => continue,
        };
        let capitalized = pair
            .iter()
            .all(|w| w.chars().next().is_some_and(char::is_uppercase));
        let in_window = words.get(i + 2).is_some_and(|w| {
            [
                "penceresi",
                "penceresinde",
                "penceresindeki",
                "penceresini",
                "da",
                "de",
            ]
            .contains(&w.to_lowercase().as_str())
        });
        if capitalized || in_window {
            return Some(title);
        }
    }
    // Single-word guest apps whose UIA tree is otherwise lost in the 400-element desktop dump.
    words.iter().find_map(|w| match w.to_lowercase().as_str() {
        "calculator" => Some("Calculator"),
        "notepad" => Some("Notepad"),
        _ => None,
    })
}

fn label(task: &str) -> Option<String> {
    if let Some((_, rest)) = task.split_once('"') {
        let (quoted, _) = rest.split_once('"')?;
        return (!quoted.trim().is_empty()).then(|| quoted.trim().to_owned());
    }
    let mut words = Vec::new();
    let mut letters = 0;
    for token in task.split_whitespace().chain(std::iter::once("")) {
        // Turkish case suffix after an apostrophe (PIPELINE'a) is not part of the label.
        let token = token.split(['\'', '’']).next().unwrap_or("");
        let word = token.trim_matches(|c: char| !c.is_alphanumeric());
        if !word.is_empty() && word.chars().all(|c| c.is_uppercase() || c.is_numeric()) {
            letters += word.chars().filter(|c| c.is_alphabetic()).count();
            words.push(word);
        } else {
            // "CPU Simulator" is a window title, not a control label.
            let title = words == ["CPU"] && word.eq_ignore_ascii_case("simulator");
            if letters >= 2 && !title {
                return Some(words.join(" "));
            }
            words.clear();
            letters = 0;
        }
    }
    None
}

#[derive(Deserialize)]
struct Response {
    ok: bool,
    #[serde(default)]
    exact: bool,
    #[serde(default)]
    gw: u32,
    #[serde(default)]
    gh: u32,
    #[serde(default)]
    matches: Vec<Match>,
}

#[derive(Deserialize)]
struct Match {
    cx: f64,
    cy: f64,
    w: f64,
    h: f64,
    win: Option<String>,
}

// A single deadline covers connect, write and the entire response, including slow peers.
fn ready(stream: &impl AsRawFd, events: i16, deadline: Instant) -> Option<()> {
    loop {
        let remaining = deadline.checked_duration_since(Instant::now())?;
        let mut fd = libc::pollfd {
            fd: stream.as_raw_fd(),
            events,
            revents: 0,
        };
        let ms = remaining
            .as_millis()
            .saturating_add(1)
            .min(i32::MAX as u128) as i32;
        let result = unsafe { libc::poll(&mut fd, 1, ms) };
        if result > 0 {
            return Some(());
        }
        if result == 0 || std::io::Error::last_os_error().kind() != std::io::ErrorKind::Interrupted
        {
            return None;
        }
    }
}

fn connect(path: &Path, deadline: Instant) -> Option<UnixStream> {
    let bytes = path.as_os_str().as_bytes();
    let mut addr: libc::sockaddr_un = unsafe { std::mem::zeroed() };
    if bytes.is_empty() || bytes.contains(&0) || bytes.len() >= addr.sun_path.len() {
        return None;
    }
    addr.sun_family = libc::AF_UNIX as _;
    for (dst, src) in addr.sun_path.iter_mut().zip(bytes) {
        *dst = *src as _;
    }
    let fd = unsafe {
        libc::socket(
            libc::AF_UNIX,
            libc::SOCK_STREAM | libc::SOCK_NONBLOCK | libc::SOCK_CLOEXEC,
            0,
        )
    };
    if fd < 0 {
        return None;
    }
    // Ownership closes the descriptor on every error path.
    let stream = unsafe { UnixStream::from_raw_fd(fd) };
    let result = unsafe {
        libc::connect(
            fd,
            (&addr as *const libc::sockaddr_un).cast(),
            std::mem::size_of_val(&addr) as _,
        )
    };
    if result != 0 {
        // AF_UNIX EAGAIN means the listener backlog is full, not an in-progress connection.
        if std::io::Error::last_os_error().raw_os_error() != Some(libc::EINPROGRESS) {
            return None;
        }
        ready(&stream, libc::POLLOUT, deadline)?;
        if stream.take_error().ok()?.is_some() {
            return None;
        }
    }
    Some(stream)
}

fn request(path: &Path, value: serde_json::Value, timeout: Duration) -> Option<Vec<u8>> {
    let deadline = Instant::now() + timeout;
    exchange(connect(path, deadline)?, value, deadline)
}

fn exchange(
    mut stream: impl Read + Write + AsRawFd,
    value: serde_json::Value,
    deadline: Instant,
) -> Option<Vec<u8>> {
    let mut request = serde_json::to_vec(&value).ok()?;
    request.push(b'\n');
    let mut pending = request.as_slice();
    while !pending.is_empty() {
        ready(&stream, libc::POLLOUT, deadline)?;
        match stream.write(pending) {
            Ok(0) => return None,
            Ok(n) => pending = &pending[n..],
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) =>
            {
                continue;
            }
            Err(_) => return None,
        }
    }
    let mut response = Vec::new();
    loop {
        ready(&stream, libc::POLLIN, deadline)?;
        let mut buf = [0; 4096];
        match stream.read(&mut buf) {
            Ok(0) => return None,
            Ok(n) => {
                let end = buf[..n].iter().position(|&b| b == b'\n');
                response.extend_from_slice(&buf[..end.unwrap_or(n)]);
                if response.len() > MAX_RESPONSE {
                    return None;
                }
                if end.is_some() {
                    break;
                }
            }
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::Interrupted
                ) =>
            {
                continue;
            }
            Err(_) => return None,
        }
    }
    Some(response)
}

fn response_point(response: &[u8], task: &str, frame: &desktop::Frame) -> Option<(i64, i64)> {
    let response: Response = serde_json::from_slice(response).ok()?;
    if !response.ok
        || !response.exact
        || response.gw == 0
        || response.gh == 0
        || frame.width() == 0
        || frame.height() == 0
    {
        return None;
    }
    let first = response.matches.first()?;
    if response.matches.len() > 1 {
        let low = task.to_lowercase();
        if [
            "kutusundaki",
            "penceresindeki",
            "penceresinde",
            "bolumundeki",
            "bölümündeki",
        ]
        .iter()
        .any(|context| low.contains(context))
        {
            return None;
        }
        let win = first.win.as_deref().filter(|w| !w.trim().is_empty())?;
        if response
            .matches
            .iter()
            .any(|m| m.win.as_deref() != Some(win))
        {
            return None;
        }
    }
    if response.matches.iter().any(|m| {
        !m.cx.is_finite()
            || !m.cy.is_finite()
            || !m.w.is_finite()
            || !m.h.is_finite()
            || m.w <= 0.0
            || m.h <= 0.0
            || m.cx < 0.0
            || m.cy < 0.0
            || m.cx >= f64::from(response.gw)
            || m.cy >= f64::from(response.gh)
    }) {
        return None;
    }
    Some((
        (first.cx * f64::from(frame.width()) / f64::from(response.gw)).floor() as i64,
        (first.cy * f64::from(frame.height()) / f64::from(response.gh)).floor() as i64,
    ))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};
    use std::{
        cell::RefCell,
        fs::File,
        io::{BufRead, BufReader},
        os::fd::OwnedFd,
        thread,
    };

    #[test]
    fn guest_input_requires_matching_id_and_completed_status() {
        for reply in [json!({"ok":true}), json!({"id":"other","ok":true,"status":"completed"}),
            json!({"id":"test","ok":true,"status":"started"}), json!({"id":"test","ok":"true","status":"completed"})] {
            assert!(!guest_input_request("keys a", "test", |_| Some(reply.to_string().into_bytes())));
        }
        assert!(guest_input_request("keys a", "test", |_| Some(json!({"id":"test","ok":true,"status":"completed"}).to_string().into_bytes())));
    }
    #[test]
    fn lost_ack_only_reads_result_never_resubmits() {
        let mut calls = Vec::new();
        assert!(guest_input_request("keys secret", "test", |value| {
            calls.push(value.clone());
            if value["op"] == "input" { None }
            else { Some(json!({"id":"test","ok":true,"status":"completed"}).to_string().into_bytes()) }
        }));
        assert_eq!(calls, vec![json!({"op":"input","id":"test","cmd":"keys secret"}), json!({"op":"input_result","id":"test"})]);
        let mut calls = 0;
        assert!(!guest_input_request("keys a", "test", |_| { calls += 1; None }));
        assert_eq!(calls, 2);
    }
    #[test]
    fn long_input_budget_covers_guest_delay() {
        assert_eq!(input_budget("click 1 2"), Duration::from_secs(5));
        assert_eq!(input_budget(&format!("keys {}", "x".repeat(200))), Duration::from_secs(29));
        assert!(input_budget("keys 😀") > input_budget("keys a"));
        assert_eq!(input_budget(&format!("text {}", "😀".repeat(2000))), Duration::from_secs(13));
    }

    #[test]
    fn socket_ack_timeout_never_resends_input() {
        let server = Server::with_request(
            "{\"id\":\"test\",\"ok\":true,\"status\":\"completed\"}\n".into(),
            Duration::from_millis(100),
            json!({"op":"input","id":"test","cmd":"keys ^a"}),
        );
        let mut queries = 0;
        assert!(!guest_input_request("keys ^a", "test", |value| {
            if value["op"] == "input" { server.request(value, Duration::from_millis(20)) }
            else {
                assert_eq!(value, json!({"op":"input_result","id":"test"}));
                queries += 1;
                None
            }
        }));
        assert_eq!(queries, 1);
    }

    fn control(id: &str, value: Option<&str>, text: Option<&str>, focused: bool, target: Option<&str>) -> InputObservation {
        InputObservation::Windows(Some(serde_json::from_value(json!({
            "ok":true,"runtime_id":id,"value":value,"text":text,"focused":focused,"target_id":target
        })).unwrap()))
    }

    #[test]
    fn type_verification_requires_text_in_the_same_control() {
        let line = crate::lines::Line::Type { text: "hello\nworld".into() };
        let before = control("edit-1", Some(""), None, false, None);
        for (after, expected) in [
            (control("edit-1", Some("prefix hello\r\nworld suffix"), None, false, None), Verification::Verified),
            (control("edit-1", None, Some("hello\nworld"), false, None), Verification::Verified),
            (control("edit-1", Some("hello"), Some("world"), false, None), Verification::Failed),
            (control("edit-1", Some(""), None, false, None), Verification::Failed),
            (control("edit-1", None, None, false, None), Verification::Inconclusive),
            (control("edit-2", Some("hello\nworld"), None, false, None), Verification::Inconclusive),
            (InputObservation::Windows(None), Verification::Inconclusive),
            (InputObservation::NotRequired, Verification::Inconclusive),
        ] {
            assert_eq!(verify_input(&line, &before, after), Some(expected));
        }
        assert_eq!(verify_input(&line, &InputObservation::Windows(None), control("edit-1", Some("hello\nworld"), None, false, None)), Some(Verification::Inconclusive));
        assert_eq!(verify_input(&line, &InputObservation::NotRequired, InputObservation::NotRequired), None);
    }

    #[test]
    fn click_focus_alone_never_verifies_the_effect() {
        let line = crate::lines::parse("click 1 2").unwrap();
        let before = control("old-focus", None, None, false, Some("button-1"));
        for (after, expected) in [
            (control("new-focus", None, None, true, Some("button-1")), Verification::Inconclusive),
            (control("new-focus", None, None, false, Some("button-1")), Verification::Inconclusive),
            (control("new-focus", None, None, true, Some("popup")), Verification::Inconclusive),
            (control("new-focus", None, None, true, None), Verification::Inconclusive),
            (InputObservation::Windows(None), Verification::Inconclusive),
        ] {
            assert_eq!(verify_input(&line, &before, after), Some(expected));
        }
    }

    fn snapshot(extra: Value) -> InputObservation {
        let mut v = json!({"ok":true,"runtime_id":"edit","value":"","text":null,
            "focused":false,"target_id":"button"});
        for (key,value) in extra.as_object().unwrap() { v[key] = value.clone(); }
        InputObservation::Windows(Some(serde_json::from_value(v).unwrap()))
    }

    #[test]
    fn patterns_require_new_readable_effect_and_do_not_accept_focus_alone() {
        let click = crate::lines::parse("click 1 2").unwrap();
        for (before,after,expected) in [
            (json!({"activation":true,"toggle":0}), json!({"toggle":1}), Verification::Verified),
            (json!({"activation":true,"toggle":0}), json!({"toggle":0,"focused":true}), Verification::Inconclusive),
            (json!({"activation":true,"toggle":0}), json!({"toggle":null,"signature":"changed"}), Verification::Inconclusive),
            (json!({"activation":true,"selected":false}), json!({"selected":true}), Verification::Verified),
            (json!({"activation":true,"signature":"old"}), json!({"signature":"new"}), Verification::Verified),
            (json!({"activation":true,"signature":"old"}), json!({"signature":"old","focused":true}), Verification::Inconclusive),
            (json!({"activation":true,"signature":"old"}), json!({"signature":"new","modal":true}), Verification::Inconclusive),
        ] { assert_eq!(verify_input(&click, &snapshot(before), snapshot(after)), Some(expected)); }
    }

    #[test]
    fn unicode_insertion_verifies_exact_utf16_selection_replacement() {
        let line = crate::lines::Line::Type { text:"ş{}+^%~()\n😀".into() };
        let before = snapshot(json!({"value":"😀old!","selection_start":2,"selection_end":5}));
        assert_eq!(verify_input(&line,&before,snapshot(json!({"value":"😀ş{}+^%~()\r\n😀!"}))),Some(Verification::Verified));
        assert_eq!(verify_input(&line,&before,snapshot(json!({"value":"ş{}+^%~()\n😀"}))),Some(Verification::Failed));
        let existing = crate::lines::Line::Type { text:"hello".into() };
        assert_eq!(verify_input(&existing,&snapshot(json!({"value":"hello"})),snapshot(json!({"value":"hello"}))),Some(Verification::Inconclusive));
    }

    #[test]
    fn return_home_end_and_select_all_need_observed_evidence() {
        for (command,before,after,expected) in [
            ("press ctrl+a",json!({"value":"😀ş"}),json!({"value":"😀ş","selection_start":0,"selection_end":3}),Verification::Verified),
            ("press ctrl+a",json!({"value":"abc"}),json!({"value":"abc","selection_start":0,"selection_end":2}),Verification::Inconclusive),
            ("press Home",json!({"selection_start":3,"selection_end":3}),json!({"text":"abc","selection_start":0,"selection_end":0}),Verification::Verified),
            ("press End",json!({"selection_start":0,"selection_end":0}),json!({"text":"abc","selection_start":3,"selection_end":3}),Verification::Verified),
            ("press Return",json!({"text":"abc"}),json!({"text":"abc\n"}),Verification::Verified),
            ("press Return",json!({"text":"abc"}),json!({"text":"abc"}),Verification::Inconclusive),
        ] {
            assert_eq!(verify_input(&crate::lines::parse(command).unwrap(),&snapshot(before),snapshot(after)),Some(expected),"{command}");
        }
    }

    struct Server {
        client: RefCell<Option<File>>,
        thread: Option<thread::JoinHandle<()>>,
    }

    impl Server {
        fn new(reply: String, delay: Duration) -> Self {
            Self::with_request(
                reply,
                delay,
                json!({"op":"find", "label":"RESET PROGRAM", "title":""}),
            )
        }

        fn with_request(reply: String, delay: Duration, expected: Value) -> Self {
            let (client, peer) = UnixStream::pair().unwrap();
            client.set_nonblocking(true).unwrap();
            // File I/O keeps this socket-pair fixture usable in sandboxes that
            // permit read/write but restrict send/recv on network sockets.
            let client = File::from(OwnedFd::from(client));
            let mut peer = File::from(OwnedFd::from(peer));
            let thread = thread::spawn(move || {
                let mut request = String::new();
                BufReader::new(&peer).read_line(&mut request).unwrap();
                assert_eq!(serde_json::from_str::<Value>(&request).unwrap(), expected);
                thread::sleep(delay);
                let _ = peer.write_all(reply.as_bytes());
            });
            Self {
                client: RefCell::new(Some(client)),
                thread: Some(thread),
            }
        }

        fn request(&self, value: Value, timeout: Duration) -> Option<Vec<u8>> {
            exchange(
                self.client.borrow_mut().take().unwrap(),
                value,
                Instant::now() + timeout,
            )
        }

        fn lookup(&self, task: &str, timeout: Duration) -> Option<(i64, i64)> {
            let bytes = self.request(
                json!({"op":"find", "label":"RESET PROGRAM", "title":""}),
                timeout,
            )?;
            response_point(&bytes, task, &frame())
        }
    }

    impl Drop for Server {
        fn drop(&mut self) {
            self.thread.take().unwrap().join().unwrap();
        }
    }

    fn frame() -> desktop::Frame {
        desktop::Frame {
            rgb: image::RgbImage::new(1280, 800),
            jpeg: Vec::new(),
            geometry: Value::Null,
            output: String::new(),
        }
    }

    fn matched(win: &str) -> Value {
        json!({"name":"RESET PROGRAM", "cx":933, "cy":960, "w":99, "h":49, "type":"Pane", "win":win})
    }

    fn response(matches: Vec<Value>) -> Value {
        json!({"ok":true, "exact":true, "gw":1920, "gh":1200, "matches":matches})
    }

    fn query(value: Value, task: &str) -> Option<(i64, i64)> {
        Server::new(format!("{value}\n"), Duration::ZERO).lookup(task, TIMEOUT)
    }

    #[test]
    fn fit_socket_requires_movement_and_has_three_second_deadline() {
        for (reply, delay, expected) in [
            ("{\"ok\":true,\"moved\":2}\n", Duration::ZERO, true),
            ("{\"ok\":true,\"moved\":0}\n", Duration::ZERO, false),
            ("{\"ok\":false,\"moved\":1}\n", Duration::ZERO, false),
            ("{\"ok\":true}\n", Duration::ZERO, false),
            ("{\"ok\":true,\"moved\":-1}\n", Duration::ZERO, false),
            ("{\"ok\":true,\"moved\":\"1\"}\n", Duration::ZERO, false),
            ("not json\n", Duration::ZERO, false),
            (
                "{\"ok\":true,\"moved\":1}\n",
                TIMEOUT + Duration::from_millis(250),
                false,
            ),
        ] {
            let server = Server::with_request(reply.into(), delay, json!({"op":"fit", "gw":1920}));
            let start = Instant::now();
            assert_eq!(
                fit_request(|value| server.request(value, TIMEOUT)),
                expected
            );
            if !delay.is_zero() {
                assert!(start.elapsed() >= TIMEOUT);
                assert!(start.elapsed() < TIMEOUT + Duration::from_secs(1));
            }
        }
    }

    #[test]
    fn empty_or_offscreen_find_requests_recovery() {
        let mut offscreen = matched("Other guest window");
        offscreen["cx"] = json!(2200);
        for reply in [response(vec![]), response(vec![offscreen])] {
            let server = Server::new(format!("{reply}\n"), Duration::ZERO);
            let bytes = server
                .request(
                    json!({"op":"find", "label":"RESET PROGRAM", "title":""}),
                    TIMEOUT,
                )
                .unwrap();
            assert!(matches!(
                grounding_response(&bytes, "RESET PROGRAM", &frame()),
                Grounding::Missing
            ));
        }
        assert!(matches!(
            grounding_response(
                response(vec![matched("CPU")]).to_string().as_bytes(),
                "RESET PROGRAM",
                &frame()
            ),
            Grounding::Found((622, 640))
        ));
        for reply in [
            json!({"ok":false}),
            json!({"ok":true}),
            response(vec![matched("one"), matched("two")]),
        ] {
            assert!(matches!(
                grounding_response(reply.to_string().as_bytes(), "RESET PROGRAM", &frame()),
                Grounding::Unavailable
            ));
        }
    }

    #[test]
    fn restore_socket_protocol_and_deadline() {
        for (reply, delay, expected) in [
            (
                "{\"ok\":true,\"detail\":\"Normal\"}\n",
                Duration::ZERO,
                true,
            ),
            ("{\"ok\":false}\n", Duration::ZERO, false),
            ("not json\n", Duration::ZERO, false),
            (
                "{\"ok\":true}\n",
                TIMEOUT + Duration::from_millis(250),
                false,
            ),
        ] {
            let server = Server::with_request(
                reply.into(),
                delay,
                json!({"op":"restore", "title":"CPU Simulator"}),
            );
            let start = Instant::now();
            assert_eq!(
                restore_request("CPU Simulator", |value| server.request(value, TIMEOUT)),
                expected
            );
            if !delay.is_zero() {
                assert!(start.elapsed() >= TIMEOUT);
                assert!(start.elapsed() < TIMEOUT + Duration::from_secs(1));
            }
        }
    }

    #[test]
    fn extracts_only_guest_window_titles() {
        for (task, expected) in [
            (
                "CPU Simulator penceresinde RESET düğmesine bas",
                Some("CPU Simulator"),
            ),
            (
                "Lütfen Instruction Pipeline penceresini aç",
                Some("Instruction Pipeline"),
            ),
            ("CPU Simulator görünmüyor", Some("CPU Simulator")),
            ("cpu simulator penceresinde RUN seç", Some("CPU Simulator")),
            (
                "instruction pipeline penceresi bulunamadı",
                Some("Instruction Pipeline"),
            ),
            ("cpu simulator'da RUN seç", Some("CPU Simulator")),
            (
                "instruction pipeline'de kutuyu seç",
                Some("Instruction Pipeline"),
            ),
            ("Brave penceresinde tıkla", None),
            ("RESET PROGRAM düğmesine tıkla", None),
            ("CPU SimulatorX penceresinde tıkla", None),
            ("simulator içinde tıkla", None),
            (
                "CPU Simulator\nALT GÖREVİ: RESET PROGRAM düğmesine tıkla",
                Some("CPU Simulator"),
            ),
            (
                "Brave\nALT GÖREVİ: Instruction Pipeline aç",
                Some("Instruction Pipeline"),
            ),
            ("", None),
        ] {
            assert_eq!(window_title(task), expected, "{task}");
        }
    }

    #[test]
    fn response_selection_and_scaling() {
        // Also exercise response validation without requiring a desktop or socket permissions.
        let valid = response(vec![matched("CPU")]);
        let mut inexact = valid.clone();
        inexact["exact"] = json!(false);
        let mut invalid_size = valid.clone();
        invalid_size["gw"] = json!(0);
        let mut invalid_center = valid.clone();
        invalid_center["matches"][0]["cx"] = json!(-1);
        for (reply, task, expected) in [
            (valid, "RESET PROGRAM", Some((622, 640))),
            (
                response(vec![matched("CPU"), matched("CPU")]),
                "RESET PROGRAM",
                Some((622, 640)),
            ),
            (
                response(vec![matched("CPU"), matched("other")]),
                "RESET PROGRAM",
                None,
            ),
            (
                response(vec![matched("CPU"), matched("CPU")]),
                "Control kutusundaki RESET PROGRAM",
                None,
            ),
            (response(vec![]), "RESET PROGRAM", None),
            (
                json!({"ok":false,"error":"unavailable"}),
                "RESET PROGRAM",
                None,
            ),
            (inexact, "RESET PROGRAM", None),
            (invalid_size, "RESET PROGRAM", None),
            (invalid_center, "RESET PROGRAM", None),
        ] {
            assert_eq!(
                response_point(reply.to_string().as_bytes(), task, &frame()),
                expected
            );
        }
    }

    #[test]
    fn extracts_labels() {
        for (task, expected) in [
            ("\"RESET PROGRAM\" düğmesine bas", Some("RESET PROGRAM")),
            ("Click \"Show Pipeline\" now", Some("Show Pipeline")),
            ("\" ilk etiket \" ve \"ikinci\"", Some("ilk etiket")),
            ("RESET PROGRAM düğmesine bas", Some("RESET PROGRAM")),
            ("SHOW PIPELINE kutusunu işaretle", Some("SHOW PIPELINE")),
            ("Lütfen RESET PROGRAM düğmesine bas", Some("RESET PROGRAM")),
            ("CPU 123 seç", Some("CPU 123")),
            (
                "Windows'ta CPU Simulator'da SHOW PIPELINE'a tikla",
                Some("SHOW PIPELINE"),
            ),
            (
                "Windows ta CPU Simulator da SHOW PIPELINE a tikla",
                Some("SHOW PIPELINE"),
            ),
            ("AB düğmesine bas", Some("AB")),
            ("ÖN İZLEME aç", Some("ÖN İZLEME")),
            ("(RESET PROGRAM) tıkla", Some("RESET PROGRAM")),
            ("Reset Program düğmesine bas", None),
            ("tıkla", None),
            ("123 456", None),
            ("A düğmesi", None),
            ("\"\" RESET PROGRAM", None),
            ("\"RESET PROGRAM", None),
            ("", None),
        ] {
            assert_eq!(label(task).as_deref(), expected, "{task}");
        }
    }

    #[test]
    fn exact_match_scales_guest_coordinates() {
        assert_eq!(
            query(response(vec![matched("CPU Simulator")]), "RESET PROGRAM"),
            Some((622, 640))
        );
        let mut reply = response(vec![matched("CPU Simulator")]);
        reply["gw"] = json!(2560);
        reply["gh"] = json!(1600);
        assert_eq!(query(reply, "RESET PROGRAM"), Some((466, 480)));
    }

    #[test]
    fn multiple_matches_require_the_same_window() {
        let mut second = matched("CPU Simulator");
        second["cx"] = json!(1200);
        assert_eq!(
            query(
                response(vec![matched("CPU Simulator"), second]),
                "RESET PROGRAM"
            ),
            Some((622, 640))
        );
        assert_eq!(
            query(
                response(vec![matched("one"), matched("two")]),
                "RESET PROGRAM"
            ),
            None
        );
        assert_eq!(
            query(response(vec![matched(""), matched("")]), "RESET PROGRAM"),
            None
        );
        let mut missing = matched("one");
        missing.as_object_mut().unwrap().remove("win");
        assert_eq!(
            query(response(vec![matched("one"), missing]), "RESET PROGRAM"),
            None
        );
    }

    #[test]
    fn contextual_multiple_matches_fall_back() {
        for context in [
            "kutusundaki",
            "penceresindeki",
            "penceresinde",
            "bölümündeki",
        ] {
            let task = format!("Program Control {context} \"RESET PROGRAM\" düğmesine bas");
            assert_eq!(
                query(response(vec![matched("CPU"), matched("CPU")]), &task),
                None
            );
            assert_eq!(
                query(response(vec![matched("CPU")]), &task),
                Some((622, 640))
            );
        }
    }

    #[test]
    fn failed_inexact_and_empty_responses_fall_back() {
        assert_eq!(
            query(json!({"ok":false,"error":"unavailable"}), "RESET PROGRAM"),
            None
        );
        let mut inexact = response(vec![matched("CPU")]);
        inexact["exact"] = json!(false);
        assert_eq!(query(inexact, "RESET PROGRAM"), None);
        let mut missing = response(vec![matched("CPU")]);
        missing.as_object_mut().unwrap().remove("exact");
        assert_eq!(query(missing, "RESET PROGRAM"), None);
        assert_eq!(query(response(vec![]), "RESET PROGRAM"), None);
    }

    #[test]
    fn invalid_geometry_falls_back() {
        for (key, value) in [
            ("cx", json!(-1)),
            ("cx", json!(1920)),
            ("cy", json!(1200)),
            ("w", json!(0)),
            ("h", json!(-4)),
            ("cx", Value::Null),
        ] {
            let mut element = matched("CPU");
            element[key] = value;
            assert_eq!(query(response(vec![element]), "RESET PROGRAM"), None);
        }
        for key in ["gw", "gh"] {
            let mut reply = response(vec![matched("CPU")]);
            reply[key] = json!(0);
            assert_eq!(query(reply, "RESET PROGRAM"), None);
        }
    }

    #[test]
    fn malformed_oversized_and_unterminated_responses_fall_back() {
        for reply in [
            "not JSON\n".to_owned(),
            "{}\n".to_owned(),
            response(vec![matched("CPU")]).to_string(),
            format!("{}\n", " ".repeat(MAX_RESPONSE + 1)),
        ] {
            let server = Server::new(reply, Duration::ZERO);
            assert_eq!(server.lookup("RESET PROGRAM", TIMEOUT), None);
        }
    }

    #[test]
    fn unavailable_socket_falls_back() {
        let directory =
            std::env::temp_dir().join(format!("corridor-uia-missing-{}", std::process::id()));
        assert_eq!(
            request(
                &directory.join("uia.sock"),
                json!({"op":"find", "label":"RESET PROGRAM", "title":""}),
                TIMEOUT
            ),
            None
        );
    }

    #[test]
    fn response_timeout_falls_back_within_three_seconds() {
        let server = Server::new(
            format!("{}\n", response(vec![matched("CPU")])),
            TIMEOUT + Duration::from_millis(250),
        );
        let start = Instant::now();
        assert_eq!(server.lookup("RESET PROGRAM", TIMEOUT), None);
        assert!(start.elapsed() >= TIMEOUT);
        assert!(start.elapsed() < TIMEOUT + Duration::from_secs(1));
    }
    #[test]
    fn single_word_app_titles() {
        assert_eq!(window_title("In the Calculator, click the \"Seven\" button."), Some("Calculator"));
        assert_eq!(window_title("click the \"OK\" button"), None);
    }
}
