//! State-bound desktop boundary. Add Zorin/CDP providers via Driver; the guard,
//! audit format and worker remain shared. No native input is emitted here.
use crate::{Result, desktop, lines::Line, uia};
use serde::Serialize;
use std::{
    fs::{self, OpenOptions},
    io::{Cursor, Write},
    ops::Deref,
    os::unix::fs::{OpenOptionsExt, PermissionsExt},
    path::PathBuf,
    sync::atomic::{AtomicU64, Ordering},
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

pub const DEFAULT_TTL: Duration = Duration::from_secs(20);
static NEXT_STATE: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Clone, Copy, Serialize)]
pub struct Caps {
    pub visual: bool,
    pub semantic: bool,
    pub keyboard: bool,
    pub pointer: bool,
}

/// Shared image data; geometry is provider-owned metadata, never audit content.
pub struct Frame {
    pub rgb: image::RgbImage,
    pub jpeg: Vec<u8>,
    pub geometry: serde_json::Value,
    pub output: String,
}
impl Frame {
    pub fn width(&self) -> u32 {
        self.rgb.width()
    }
    pub fn height(&self) -> u32 {
        self.rgb.height()
    }
}

pub struct Observation {
    pub state_id: u64,
    pub w: u32,
    pub h: u32,
    pub png: Vec<u8>,
    #[allow(dead_code)] // Part of the observation contract (MCP/audit consumers); not read in-process.
    pub ts: u64,
    // Keep the existing JPEG model path and target checks byte-for-byte intact.
    pub frame: Frame,
}
impl Deref for Observation {
    type Target = Frame;
    fn deref(&self) -> &Frame {
        &self.frame
    }
}

#[derive(Clone)]
pub enum Action {
    Screen { line: Line, deadline: Instant },
    Restore { title: String },
    Fit,
}
impl Action {
    fn kind(&self) -> &'static str {
        match self {
            Self::Restore { .. } => "restore",
            Self::Fit => "fit",
            Self::Screen { line, .. } => match line {
                Line::Move { .. } => "move",
                Line::Click { .. } => "click",
                Line::Double { .. } => "double",
                Line::Drag { .. } => "drag",
                Line::Scroll { .. } => "scroll",
                Line::Type { .. } => "type",
                Line::Press { .. } => "press",
                Line::Wait { .. } => "wait",
                Line::Open { .. } => "open",
                _ => "unsupported",
            },
        }
    }
}
#[derive(Debug, PartialEq)]
pub enum Outcome {
    Executed,
    Applied(bool),
}
#[derive(Debug)]
pub struct Stale;
impl std::fmt::Display for Stale {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.write_str("Stale: ekran durumu bayat; yeniden gözlem gerekli.")
    }
}
impl std::error::Error for Stale {}

pub trait Backend {
    fn ui_tree(&self, _label: Option<&str>) -> Result<serde_json::Value> { crate::fail("Semantic tree unavailable.") }
    fn name(&self) -> &str;
    fn capabilities(&self) -> Caps;
    fn doctor(&self) -> Result<()> {
        crate::fail("Backend health unavailable.")
    }
    fn focus(&self) -> Result<serde_json::Value> {
        crate::fail("Backend focus unavailable.")
    }
    fn workspace_until(&self, _deadline: Instant) -> Result<String> {
        crate::fail("Backend workspace unavailable.")
    }
    fn workspace(&self) -> Result<String> {
        self.workspace_until(Instant::now() + Duration::from_secs(4))
    }
    fn observe(&mut self) -> Result<Observation>;
    fn act(&mut self, state_id: u64, action: Action) -> Result<Outcome>;
    fn input_observation(&self, _line: &Line, _frame: &Frame) -> uia::InputObservation {
        uia::InputObservation::NotRequired
    }
    fn input_observation_until(&self, line: &Line, frame: &Frame, _deadline: Instant) -> uia::InputObservation {
        self.input_observation(line, frame)
    }
    fn ground(&self, _task: &str, _frame: &Frame) -> uia::Grounding {
        uia::Grounding::Unavailable
    }
}

/// Native adapters supply only the old operations. Guard all adapters uniformly.
pub trait Driver {
    fn ui_tree(&self, _label: Option<&str>) -> Result<serde_json::Value> { crate::fail("Semantic tree unavailable.") }
    fn name(&self) -> &str;
    fn capabilities(&self) -> Caps;
    fn doctor(&self) -> Result<()> {
        crate::fail("Backend health unavailable.")
    }
    fn focus(&self) -> Result<serde_json::Value> {
        crate::fail("Backend focus unavailable.")
    }
    fn workspace_until(&self, _deadline: Instant) -> Result<String> {
        crate::fail("Backend workspace unavailable.")
    }
    fn capture(&mut self) -> Result<Frame>;
    /// The already-encoded PNG of the frame just captured, if the provider received one
    /// (guest screenshots arrive as PNG). Saves re-encoding a 2880x1800 frame on every
    /// observation, which cost several seconds per Zorin MCP call in live tests.
    fn take_png(&mut self) -> Option<Vec<u8>> {
        None
    }
    fn execute(&mut self, action: Action, frame: &Frame) -> Result<Outcome>;
    fn input_path(&self) -> Option<&'static str> {
        None
    }
    fn input_observation(&self, _line: &Line, _frame: &Frame) -> uia::InputObservation {
        uia::InputObservation::NotRequired
    }
    fn input_observation_until(&self, line: &Line, frame: &Frame, _deadline: Instant) -> uia::InputObservation {
        self.input_observation(line, frame)
    }
    fn ground(&self, _task: &str, _frame: &Frame) -> uia::Grounding {
        uia::Grounding::Unavailable
    }
}

pub struct DesktopDriver {
    output: String,
    guest_input: bool,
}
impl Driver for DesktopDriver {
    fn doctor(&self) -> Result<()> {
        desktop::doctor()
    }
    fn focus(&self) -> Result<serde_json::Value> {
        desktop::focus()
    }
    fn workspace_until(&self, deadline: Instant) -> Result<String> {
        desktop::focused_workspace_until(deadline)
    }
    fn name(&self) -> &str {
        "sway-uia"
    }
    fn capabilities(&self) -> Caps {
        // Semantic lookup is optional; uia_ground retains its Windows check.
        Caps {
            visual: true,
            semantic: true,
            keyboard: true,
            pointer: true,
        }
    }
    fn capture(&mut self) -> Result<Frame> {
        desktop::capture(&self.output)
    }
    fn input_path(&self) -> Option<&'static str> {
        self.guest_input.then_some("guest")
    }
    fn execute(&mut self, action: Action, frame: &Frame) -> Result<Outcome> {
        self.guest_input = false;
        match action {
            Action::Screen { line, deadline } => {
                self.guest_input = desktop::execute(&line, frame, deadline)?;
                Ok(Outcome::Executed)
            }
            Action::Restore { title } => Ok(Outcome::Applied(uia::restore(&title))),
            Action::Fit => Ok(Outcome::Applied(uia::fit())),
        }
    }
    fn input_observation(&self, line: &Line, frame: &Frame) -> uia::InputObservation {
        self.input_observation_until(line, frame, Instant::now() + Duration::from_secs(4))
    }
    fn input_observation_until(&self, line: &Line, frame: &Frame, deadline: Instant) -> uia::InputObservation {
        if matches!(line, Line::Click { .. } | Line::Double { .. } | Line::Type { .. } | Line::Press { .. }) {
            match desktop::focused_workspace_until(deadline) {
                Ok(workspace) if workspace == "windows" => uia::InputObservation::Windows(uia::observe_input_until(line, frame, deadline)),
                Ok(_) => uia::InputObservation::NotRequired,
                Err(_) => uia::InputObservation::Windows(None),
            }
        } else { uia::InputObservation::NotRequired }
    }
    fn ground(&self, task: &str, frame: &Frame) -> uia::Grounding {
        uia::uia_ground(task, frame)
    }
}

struct State {
    id: u64,
    created: Instant,
    frame: Frame,
}
pub struct Retained<D> {
    driver: D,
    state: Option<State>,
    ttl: Duration,
    events: PathBuf,
}
impl Retained<DesktopDriver> {
    pub fn desktop(output: &str) -> Result<Self> {
        let home = std::env::var_os("HOME").ok_or("HOME eksik; olay günlüğü açılamadı.")?;
        Ok(Self::new(
            DesktopDriver {
                output: output.into(),
                guest_input: false,
            },
            DEFAULT_TTL,
            PathBuf::from(home).join(".local/share/corridor/freefall/events.jsonl"),
        ))
    }
}
impl<D: Driver> Retained<D> {
    pub fn new(driver: D, ttl: Duration, events: PathBuf) -> Self {
        Self {
            driver,
            state: None,
            ttl,
            events,
        }
    }
    pub(crate) fn event(&self, state_id: u64, action: &str, outcome: &str) -> Result<()> {
        self.event_path(state_id, action, outcome, None)
    }
    fn event_path(
        &self,
        state_id: u64,
        action: &str,
        outcome: &str,
        path: Option<&str>,
    ) -> Result<()> {
        if let Some(parent) = self.events.parent() {
            fs::create_dir_all(parent)?;
        }
        // O_NOFOLLOW + regular-file/owner/0600 check: no symlink or FIFO sink.
        let file = OpenOptions::new()
            .create(true)
            .append(true)
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&self.events)?;
        let meta = file.metadata()?;
        if !meta.is_file()
            || meta.permissions().mode() & 0o077 != 0
            || std::os::unix::fs::MetadataExt::uid(&meta) != unsafe { libc::getuid() }
        {
            return crate::fail("Olay günlüğü güvenli değil (tür/izin/sahip).");
        }
        let mut file = file;
        // No titles, keys, typed text, image bytes, native errors or model text.
        let mut value = serde_json::json!({
            "ts": timestamp(), "pid": std::process::id(), "backend": self.name(), "state_id": state_id,
            "action": action, "outcome": outcome,
        });
        if let Some(path) = path {
            value["path"] = path.into();
        }
        if let Some(trace) = crate::worker::trace() {
            value["trace"] = trace.into(); // only inside a traced worker run
        }
        let mut row = serde_json::to_vec(&value)?;
        row.push(b'\n');
        file.write_all(&row)?;
        Ok(())
    }
}
fn timestamp() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}
impl<D: Driver> Backend for Retained<D> {
    fn ui_tree(&self, label: Option<&str>) -> Result<serde_json::Value> { self.driver.ui_tree(label) }
    fn doctor(&self) -> Result<()> {
        self.driver.doctor()
    }
    fn focus(&self) -> Result<serde_json::Value> {
        self.driver.focus()
    }
    fn workspace_until(&self, deadline: Instant) -> Result<String> {
        self.driver.workspace_until(deadline)
    }
    fn name(&self) -> &str {
        self.driver.name()
    }
    fn capabilities(&self) -> Caps {
        self.driver.capabilities()
    }
    fn input_observation(&self, line: &Line, frame: &Frame) -> uia::InputObservation {
        self.driver.input_observation(line, frame)
    }
    fn input_observation_until(&self, line: &Line, frame: &Frame, deadline: Instant) -> uia::InputObservation {
        self.driver.input_observation_until(line, frame, deadline)
    }
    fn ground(&self, task: &str, frame: &Frame) -> uia::Grounding {
        self.driver.ground(task, frame)
    }
    fn observe(&mut self) -> Result<Observation> {
        // A failed observation cannot leave an older state actionable.
        self.state = None;
        let id = NEXT_STATE.fetch_add(1, Ordering::Relaxed);
        let created = Instant::now();
        let result: Result<Observation> = (|| {
            let frame = self.driver.capture()?;
            let png = match self.driver.take_png() {
                Some(png) => png,
                None => {
                    let mut png = Cursor::new(Vec::new());
                    frame.rgb.write_to(&mut png, image::ImageFormat::Png)?;
                    png.into_inner()
                }
            };
            Ok(Observation {
                state_id: id,
                w: frame.width(),
                h: frame.height(),
                png,
                ts: timestamp(),
                frame,
            })
        })();
        self.event(id, "observe", if result.is_ok() { "ok" } else { "error" })?;
        let obs: Observation = result?;
        self.state = Some(State {
            id,
            created,
            frame: Frame {
                rgb: obs.rgb.clone(),
                jpeg: obs.jpeg.clone(),
                geometry: obs.geometry.clone(),
                output: obs.output.clone(),
            },
        });
        Ok(obs)
    }
    fn act(&mut self, state_id: u64, action: Action) -> Result<Outcome> {
        let kind = action.kind();
        if !self
            .state
            .as_ref()
            .is_some_and(|s| s.id == state_id && s.created.elapsed() < self.ttl)
        {
            let _ = self.event(state_id, kind, "stale");
            return Err(Box::new(Stale));
        }
        // Audit admission must succeed before native dispatch. Consume the state
        // even on uncertain native failure; it must never authorize a replay.
        self.event(state_id, kind, "admitted")?;
        let Some(state) = self.state.take() else {
            // Unreachable after the check above; fail closed instead of panicking.
            return Err(Box::new(Stale));
        };
        if state.created.elapsed() >= self.ttl {
            let _ = self.event(state_id, kind, "stale");
            return Err(Box::new(Stale));
        }
        let result = self.driver.execute(action, &state.frame).map_err(|error| {
            // Stale is reserved for refusal BEFORE dispatch, even for new drivers.
            if error.downcast_ref::<Stale>().is_some() {
                let error: Box<dyn std::error::Error + Send + Sync> =
                    "Backend execution failed after admission.".into();
                error
            } else {
                error
            }
        });
        // Dispatch already happened: a log failure must not hide its result.
        if let Err(e) = self.event_path(
            state_id,
            kind,
            match &result {
                Ok(Outcome::Applied(false)) => "not_applied",
                Ok(_) => "ok",
                Err(_) => "error",
            },
            self.driver.input_path(),
        ) {
            eprintln!("olay günlüğü yazılamadı (eylem uygulandı): {e}");
        }
        result
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use super::*;
    pub struct MockDriver {
        pub dispatched: usize,
        pub fail_capture: bool,
        pub fail_act: bool,
        pub stale_error: bool,
    }
    impl Driver for MockDriver {
        fn name(&self) -> &str {
            "mock"
        }
        fn capabilities(&self) -> Caps {
            Caps {
                visual: true,
                semantic: false,
                keyboard: true,
                pointer: true,
            }
        }
        fn capture(&mut self) -> Result<Frame> {
            if self.fail_capture {
                return crate::fail("private native error");
            }
            Ok(Frame {
                rgb: image::RgbImage::new(2, 3),
                jpeg: vec![],
                geometry: serde_json::Value::Null,
                output: "private title".into(),
            })
        }
        fn execute(&mut self, _: Action, _: &Frame) -> Result<Outcome> {
            self.dispatched += 1;
            if self.stale_error {
                return Err(Box::new(Stale));
            }
            if self.fail_act {
                return crate::fail("uncertain private native error");
            }
            Ok(Outcome::Executed)
        }
    }
    pub struct Fixture {
        pub backend: Retained<MockDriver>,
        dir: PathBuf,
    }
    impl Fixture {
        pub fn new() -> Self {
            let id = NEXT_STATE.fetch_add(1, Ordering::Relaxed);
            let dir =
                std::env::temp_dir().join(format!("corridor-backend-{}-{id}", std::process::id()));
            Self {
                backend: Retained::new(
                    MockDriver {
                        dispatched: 0,
                        fail_capture: false,
                        fail_act: false,
                        stale_error: false,
                    },
                    DEFAULT_TTL,
                    dir.join("events.jsonl"),
                ),
                dir,
            }
        }
    }
    impl Drop for Fixture {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.dir);
        }
    }
    pub fn action() -> Action {
        Action::Screen {
            line: Line::Type {
                text: "PRIVATE SCREEN CONTENT".into(),
            },
            deadline: Instant::now() + DEFAULT_TTL,
        }
    }
    fn stale(result: Result<Outcome>) {
        assert!(result.unwrap_err().downcast_ref::<Stale>().is_some());
    }
    #[test]
    fn stale_rejects_missing_wrong_and_consumed_state_without_dispatch() {
        let mut f = Fixture::new();
        stale(f.backend.act(0, action()));
        let obs = f.backend.observe().unwrap();
        stale(f.backend.act(obs.state_id + 1, action()));
        assert_eq!(f.backend.driver.dispatched, 0);
        assert_eq!(
            f.backend.act(obs.state_id, action()).unwrap(),
            Outcome::Executed
        );
        stale(f.backend.act(obs.state_id, action()));
        assert_eq!(f.backend.driver.dispatched, 1);
    }
    #[test]
    fn ttl_is_monotonic_and_includes_exact_expiry() {
        let mut f = Fixture::new();
        assert_eq!(f.backend.ttl, Duration::from_secs(20));
        let obs = f.backend.observe().unwrap();
        f.backend.state.as_mut().unwrap().created = Instant::now() - DEFAULT_TTL;
        stale(f.backend.act(obs.state_id, action()));
        assert_eq!(f.backend.driver.dispatched, 0);
        let obs = f.backend.observe().unwrap();
        f.backend.ttl = Duration::ZERO;
        stale(f.backend.act(obs.state_id, action()));
    }
    #[test]
    fn observations_advance_id_and_invalidate_previous_and_other_backend() {
        let mut f = Fixture::new();
        let a = f.backend.observe().unwrap();
        let b = f.backend.observe().unwrap();
        assert!(b.state_id > a.state_id);
        assert_eq!((b.w, b.h), (2, 3));
        assert!(b.ts > 0);
        assert_eq!(image::load_from_memory(&b.png).unwrap().width(), 2);
        stale(f.backend.act(a.state_id, action()));
        let mut other = Fixture::new();
        other.backend.observe().unwrap();
        stale(other.backend.act(b.state_id, action()));
    }
    #[test]
    fn failed_observation_and_uncertain_dispatch_invalidate_state() {
        let mut f = Fixture::new();
        let a = f.backend.observe().unwrap();
        f.backend.driver.fail_capture = true;
        assert!(f.backend.observe().is_err());
        stale(f.backend.act(a.state_id, action()));
        f.backend.driver.fail_capture = false;
        let b = f.backend.observe().unwrap();
        f.backend.driver.fail_act = true;
        assert!(f.backend.act(b.state_id, action()).is_err());
        stale(f.backend.act(b.state_id, action()));
        assert_eq!(f.backend.driver.dispatched, 1);
    }
    #[test]
    fn audit_is_jsonl_and_never_contains_screen_or_action_content() {
        let mut f = Fixture::new();
        let a = f.backend.observe().unwrap();
        f.backend.act(a.state_id, action()).unwrap();
        stale(f.backend.act(a.state_id, action()));
        let text = fs::read_to_string(&f.backend.events).unwrap();
        let rows: Vec<serde_json::Value> = text
            .lines()
            .map(|l| serde_json::from_str(l).unwrap())
            .collect();
        assert_eq!(rows.len(), 4);
        assert_eq!(rows[0]["action"], "observe");
        assert_eq!(rows[2]["outcome"], "ok");
        assert_eq!(rows[3]["outcome"], "stale");
        for row in rows {
            assert_eq!(row.as_object().unwrap().len(), 6);
            assert_eq!(row["backend"], "mock");
        }
        assert!(!text.contains("PRIVATE"));
        assert!(!text.contains("private"));
        assert!(!text.contains("png"));
    }
    #[test]
    fn guest_audit_adds_only_path_without_input_content() {
        let f = Fixture::new();
        f.backend
            .event_path(123, "type", "ok", Some("guest"))
            .unwrap();
        let text = fs::read_to_string(&f.backend.events).unwrap();
        let row: serde_json::Value = serde_json::from_str(text.trim()).unwrap();
        assert_eq!(row["path"], "guest");
        assert_eq!(row.as_object().unwrap().len(), 7);
        assert!(!text.contains("PRIVATE"));
        let driver = DesktopDriver {
            output: String::new(),
            guest_input: true,
        };
        assert_eq!(driver.input_path(), Some("guest"));
    }
    #[test]
    fn symlink_or_loose_log_is_refused() {
        let mut f = Fixture::new();
        f.backend.observe().unwrap();
        let loose = f.dir.join("loose.jsonl");
        fs::write(&loose, "").unwrap();
        fs::set_permissions(&loose, fs::Permissions::from_mode(0o644)).unwrap();
        assert!(
            Retained::new(
                MockDriver {
                    dispatched: 0,
                    fail_capture: false,
                    fail_act: false,
                    stale_error: false
                },
                DEFAULT_TTL,
                loose.clone()
            )
            .event(1, "x", "ok")
            .is_err()
        );
        let link = f.dir.join("link.jsonl");
        std::os::unix::fs::symlink("/dev/null", &link).unwrap();
        assert!(
            Retained::new(
                MockDriver {
                    dispatched: 0,
                    fail_capture: false,
                    fail_act: false,
                    stale_error: false
                },
                DEFAULT_TTL,
                link
            )
            .event(1, "x", "ok")
            .is_err()
        );
    }
    #[test]
    fn native_stale_error_cannot_authorize_replay_after_dispatch() {
        let mut f = Fixture::new();
        let a = f.backend.observe().unwrap();
        f.backend.driver.stale_error = true;
        let error = f.backend.act(a.state_id, action()).unwrap_err();
        assert!(error.downcast_ref::<Stale>().is_none());
        stale(f.backend.act(a.state_id, action()));
        assert_eq!(f.backend.driver.dispatched, 1);
    }

    #[test]
    fn audit_admission_failure_prevents_input() {
        let mut f = Fixture::new();
        let a = f.backend.observe().unwrap();
        f.backend.events = f.dir.clone(); // A directory cannot be opened for appending.
        assert!(f.backend.act(a.state_id, action()).is_err());
        assert_eq!(f.backend.driver.dispatched, 0);
    }
}
