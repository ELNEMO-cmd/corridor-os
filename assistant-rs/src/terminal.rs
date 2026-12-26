use crate::{Result, fail, process};
use serde::{Deserialize, Serialize};
use std::{
    path::Path,
    process::Command,
    time::{Duration, Instant},
};
#[derive(Debug, Clone, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Spec {
    pub argv: Vec<String>,
    #[serde(default)]
    pub cwd: String,
    #[serde(default = "default_timeout")]
    pub timeout: u64,
}
fn default_timeout() -> u64 {
    30
}
impl Spec {
    pub fn validate(mut self, default: &str) -> Result<Self> {
        if self.argv.is_empty()
            || self.argv.len() > 64
            || self.argv[0].is_empty()
            || self.argv[0].starts_with('-')
            || self
                .argv
                .iter()
                .any(|a| a.contains('\0') || a.len() > 32768)
            || self.argv.iter().map(|s| s.chars().count()).sum::<usize>() > 16384
        {
            return fail("Terminal argv geçersiz.");
        }
        if self.cwd.is_empty() {
            self.cwd = default.into();
        }
        if !Path::new(&self.cwd).is_absolute()
            || self.cwd.contains('\0')
            || !Path::new(&self.cwd).is_dir()
        {
            return fail("Terminal çalışma dizini bulunamadı.");
        }
        self.cwd = std::fs::canonicalize(&self.cwd)?
            .to_str()
            .ok_or("Çalışma dizini UTF-8 değil.")?
            .into();
        if !(1..=120).contains(&self.timeout) {
            return fail("Terminal süresi 1–120 saniye olmalı.");
        }
        Ok(self)
    }
}
pub fn execute(spec: &Spec, deadline: Instant) -> Result<serde_json::Value> {
    let mut cmd = Command::new(&spec.argv[0]);
    cmd.args(&spec.argv[1..]).current_dir(&spec.cwd).env_clear();
    for name in [
        "HOME",
        "USER",
        "LOGNAME",
        "LANG",
        "LC_ALL",
        "TERM",
        "TZ",
        "TMPDIR",
        "XDG_RUNTIME_DIR",
        "XDG_CONFIG_HOME",
        "XDG_DATA_HOME",
        "XDG_STATE_HOME",
        "DBUS_SESSION_BUS_ADDRESS",
        "WAYLAND_DISPLAY",
        "DISPLAY",
        "SWAYSOCK",
    ] {
        if let Some(v) = std::env::var_os(name) {
            cmd.env(name, v);
        }
    }
    cmd.env("PATH", "/usr/local/bin:/usr/bin:/bin")
        .env("PYTHONNOUSERSITE", "1")
        .env("GIT_TERMINAL_PROMPT", "0")
        .env("PAGER", "cat")
        .env("GIT_PAGER", "cat")
        .env("NO_COLOR", "1");
    let out = process::run(
        &mut cmd,
        None,
        deadline.min(Instant::now() + Duration::from_secs(spec.timeout)),
        16384,
        true,
        true,
    )?;
    let text = String::from_utf8_lossy(&out.bytes)
        .chars()
        .filter(|c| !c.is_control() || *c == '\n' || *c == '\t')
        .collect::<String>();
    Ok(serde_json::json!({"exit_code":out.code,"output":text,"truncated":out.truncated}))
}
pub fn bounded(mut value: serde_json::Value, max: usize) -> String {
    // Each pass halves the output; stop once it cannot shrink further (tiny `max`).
    let mut last = usize::MAX;
    while value.to_string().chars().count() > max {
        let len = value["output"].as_str().map_or(0, |s| s.chars().count());
        if len >= last || len < 8 {
            value["output"] = "[... truncated ...]".into();
            value["truncated"] = true.into();
            break;
        }
        last = len;
        let text = value["output"]
            .as_str()
            .unwrap_or_default()
            .chars()
            .collect::<Vec<_>>();
        let n = text.len() / 4;
        value["output"] = format!(
            "{} [... truncated ...] {}",
            text[..n].iter().collect::<String>(),
            text[text.len() - n..].iter().collect::<String>()
        )
        .into();
        value["truncated"] = true.into();
    }
    value.to_string()
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn rejects_bad_specs() {
        for raw in [
            r#"{"argv":[]}"#,
            r#"{"argv":["-x"]}"#,
            r#"{"argv":["id"],"timeout":0}"#,
            r#"{"argv":["id"],"timeout":true}"#,
            r#"{"argv":["id"],"cwd":"relative"}"#,
            r#"{"argv":["id"],"shell":true}"#,
        ] {
            let parsed = serde_json::from_str::<Spec>(raw)
                .and_then(|s| s.validate("/tmp").map_err(serde::de::Error::custom));
            assert!(parsed.is_err(), "{raw}");
        }
    }
    #[test]
    fn bounded_unicode_remains_json() {
        let raw = bounded(
            serde_json::json!({"exit_code":7,"output":"ışık\\\"".repeat(9000),"truncated":false}),
            6000,
        );
        let v: serde_json::Value = serde_json::from_str(&raw).unwrap();
        assert_eq!(v["exit_code"], 7);
        assert_eq!(v["truncated"], true);
        assert!(raw.chars().count() <= 6000);
    }
}
