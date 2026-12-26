//! Structured per-step trace of the agent loop (observe → plan → approve → act → verify).
//!
//! One JSON object per line with: time, trace id, run id, turn, planner source, command
//! verb, target point, workspace, outcome, verification and durations. It never contains
//! screen text, typed text, window titles, model text or image bytes (same privacy rule as
//! the audit log in `backend.rs`); the task itself appears only as a non-reversible hash.
//!
//! Sink: `$XDG_RUNTIME_DIR/corridor-freefall/steps.jsonl` (tmpfs, 0600, no symlinks, rotated
//! at 1 MiB to `steps.jsonl.1`). `CORRIDOR_STEP_LOG=off` disables it, `CORRIDOR_STEP_LOG=stderr`
//! writes to stderr instead (useful for tests and live debugging). Logging never fails the
//! task: an action that already happened must still report its result.
use serde_json::{Value, json};
use std::{
    fs::OpenOptions,
    hash::{Hash, Hasher},
    io::Write,
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    sync::atomic::{AtomicU64, Ordering},
    time::{SystemTime, UNIX_EPOCH},
};

const MAX_BYTES: u64 = 1024 * 1024;
static RUN: AtomicU64 = AtomicU64::new(0);

/// Non-reversible 64-bit task fingerprint, so runs of the same command can be correlated.
pub fn task_hash(task: &str) -> String {
    let mut h = std::collections::hash_map::DefaultHasher::new();
    task.trim().hash(&mut h);
    format!("{:016x}", h.finish())
}

/// Starts a new run id (per worker request) and returns it.
pub fn begin() -> u64 {
    let id = (u64::from(std::process::id()) << 20) ^ (now_ms() & 0xfffff);
    RUN.store(id, Ordering::Relaxed);
    id
}

fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as u64
}

/// Removes keys that could carry private content even if a caller passes them by mistake.
fn scrub(mut v: Value) -> Value {
    if let Some(o) = v.as_object_mut() {
        for key in ["text", "message", "raw", "title", "name", "value", "content", "task"] {
            o.remove(key);
        }
    }
    v
}

pub fn record(event: &str, fields: Value) {
    let mode = std::env::var("CORRIDOR_STEP_LOG").unwrap_or_default();
    // Unit tests never write into the user's runtime log unless asked to.
    if mode == "off" || (cfg!(test) && mode != "stderr") {
        return;
    }
    let mut row = scrub(fields);
    if !row.is_object() {
        row = json!({});
    }
    row["ts"] = now_ms().into();
    row["event"] = event.into();
    row["run"] = RUN.load(Ordering::Relaxed).into();
    if let Some(trace) = crate::worker::trace() {
        row["trace"] = trace.into();
    }
    let Ok(mut line) = serde_json::to_vec(&row) else { return };
    line.push(b'\n');
    if mode == "stderr" {
        let _ = std::io::stderr().write_all(&line);
        return;
    }
    let _ = append(&line);
}

fn append(line: &[u8]) -> crate::Result<()> {
    let dir = crate::process::runtime()?;
    let path = dir.join("steps.jsonl");
    if std::fs::symlink_metadata(&path).is_ok_and(|m| m.is_file() && m.len() > MAX_BYTES) {
        let _ = std::fs::rename(&path, dir.join("steps.jsonl.1"));
    }
    let mut file = OpenOptions::new()
        .create(true)
        .append(true)
        .mode(0o600)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(&path)?;
    let meta = file.metadata()?;
    if !meta.is_file() || meta.mode() & 0o077 != 0 || meta.uid() != unsafe { libc::getuid() } {
        return crate::fail("Adım günlüğü güvenli değil.");
    }
    file.write_all(line)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn scrub_removes_private_fields_and_hash_is_stable() {
        let v = scrub(json!({"text":"secret typed","title":"Bank","verb":"type","x":1}));
        assert!(v.get("text").is_none() && v.get("title").is_none());
        assert_eq!(v["verb"], "type");
        assert_eq!(task_hash(" mail at "), task_hash("mail at"));
        assert_ne!(task_hash("a"), task_hash("b"));
        assert_eq!(task_hash("x").len(), 16);
    }
}
