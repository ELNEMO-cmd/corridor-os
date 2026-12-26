use crate::{Result, desktop::Frame, fail, process, worker::Settings};
use base64::Engine;
use serde_json::{Value, json};
use std::{
    io::{Seek, Write},
    os::fd::{AsRawFd, FromRawFd},
    process::Command,
    time::Instant,
};
pub fn url(settings: &Settings) -> Result<(String, String)> {
    let (vendor, model) = settings
        .provider
        .split_once(':')
        .ok_or("Model adı geçersiz.")?;
    let env = format!(
        "FREEFALL_{}_BASE_URL",
        vendor.replace('-', "_").to_uppercase()
    );
    let file = std::env::var_os("HOME")
        .map(std::path::PathBuf::from)
        .unwrap_or_default()
        .join(".config/freefall/config.toml");
    let config = if file.is_file() {
        std::fs::read_to_string(file)?.parse::<toml::Value>()?
    } else {
        toml::Value::Table(Default::default())
    };
    let default = match vendor {
        "openai-compatible" => "http://127.0.0.1:8000/v1",
        "ollama" => "http://127.0.0.1:11434/v1",
        "lmstudio" => "http://127.0.0.1:1234/v1",
        "vllm" => "http://127.0.0.1:8000/v1",
        "openrouter" => "https://openrouter.ai/api/v1",
        "deepseek" => "https://api.deepseek.com/v1",
        _ => return fail("Bu sağlayıcı için OpenAI uyumlu model köprüsünü kullanın."),
    };
    let default =
        if matches!(settings.profile.as_str(), "hibrit" | "vev") && vendor == "openai-compatible" {
            "http://127.0.0.1:8019/v1"
        } else {
            default
        };
    let url = std::env::var(&env)
        .ok()
        .or_else(|| {
            config
                .get("base_urls")
                .and_then(|v| v.get(vendor))
                .and_then(|v| v.as_str())
                .map(str::to_string)
        })
        .unwrap_or_else(|| default.into());
    validate_url(&url)?;
    Ok((url.trim_end_matches('/').into(), model.into()))
}
/// Health probe: a local (127.0.0.1/localhost) model endpoint must accept a TCP
/// connection within 1 s. Live finding: health reported "ready" while the configured
/// model was unreachable and every task then failed at the first plan. Remote HTTPS
/// endpoints are not contacted here (no network traffic from a health check).
pub fn probe(settings: &Settings) -> Result<()> {
    probe_url(&url(settings)?.0)
}

fn probe_url(base: &str) -> Result<()> {
    let Some(rest) = base.strip_prefix("http://") else { return Ok(()) };
    let host_port = rest.split('/').next().unwrap_or_default();
    let addr = match host_port {
        h if h.starts_with("localhost:") => h.replacen("localhost", "127.0.0.1", 1),
        h if h.starts_with("127.0.0.1:") => h.to_string(),
        _ => return Ok(()),
    };
    let addr: std::net::SocketAddr = addr.parse().map_err(|_| "Model adresi geçersiz.")?;
    std::net::TcpStream::connect_timeout(&addr, std::time::Duration::from_secs(1))
        .map(drop)
        .map_err(|_| format!("Görsel model {base} adresinde yanıt vermiyor; tünel/sunucu kapalı.").into())
}

pub fn validate_url(url: &str) -> Result<()> {
    if url.len() > 2048
        || url.chars().any(|c| c.is_control() || c.is_whitespace())
        || url.contains('@')
        || url.contains('#')
    {
        return fail("Model adresi geçersiz.");
    }
    let secure = url.starts_with("https://");
    let local = url.strip_prefix("http://").is_some_and(|s| {
        let host = s.split('/').next().unwrap_or_default();
        host == "localhost"
            || host.starts_with("localhost:")
            || host == "127.0.0.1"
            || host.starts_with("127.0.0.1:")
            || host == "[::1]"
            || host.starts_with("[::1]:")
    });
    if !secure && !local {
        return fail("Model bağlantısı HTTPS veya yerel tünel olmalı.");
    }
    Ok(())
}
/// Model boundary of the worker loop. Production uses [`ModelPlanner`]; tests inject
/// scripted planners so the whole observe → plan → approve → act → verify loop runs
/// without network, model or desktop side effects.
pub trait Planner {
    fn plan(
        &self,
        settings: &Settings,
        messages: Vec<Value>,
        frame: &Frame,
        deadline: Instant,
        can_finish: bool,
    ) -> Result<String>;
}

/// The real OpenAI-compatible / Vev model client.
pub struct ModelPlanner;
impl Planner for ModelPlanner {
    fn plan(
        &self,
        settings: &Settings,
        messages: Vec<Value>,
        frame: &Frame,
        deadline: Instant,
        can_finish: bool,
    ) -> Result<String> {
        plan(settings, messages, frame, deadline, can_finish)
    }
}

pub fn plan(
    settings: &Settings,
    mut messages: Vec<Value>,
    frame: &Frame,
    deadline: Instant,
    can_finish: bool,
) -> Result<String> {
    if matches!(settings.profile.as_str(), "vev" | "hibrit") {
        return vev_plan(settings, &messages, frame, deadline, can_finish);
    }
    let (base, model) = url(settings)?;
    let image = format!(
        "data:image/jpeg;base64,{}",
        base64::engine::general_purpose::STANDARD.encode(&frame.jpeg)
    );
    let last = messages.last_mut().ok_or("Model mesajı yok.")?;
    let text = last["content"].as_str().unwrap_or_default().to_string();
    last["content"] =
        json!([{"type":"text","text":text},{"type":"image_url","image_url":{"url":image}}]);
    let local = settings.profile == "qwen3-vl";
    // Observation may contain a structured post-click assessment plus dialog text.
    // Qwen4 (API) spends tokens on reasoning before answering; 256 leaves content empty ("empty line").
    let max_tokens = 1600;
    let mut payload = json!({"model":model,"messages":messages,"stream":true,"max_tokens":max_tokens,"temperature":if local || settings.profile == "assess" {0.0}else{0.2},"chat_template_kwargs":{"enable_thinking":false}});
    if local {
        payload["grammar"] = decision_grammar(&settings.screen_mode, can_finish).into();
    }
    let key = if !settings.key_file.is_empty() {
        Some(process::secret(&settings.key_file)?)
    } else {
        let name = if settings.provider.starts_with("openrouter:") {
            "OPENROUTER_API_KEY"
        } else if settings.provider.starts_with("deepseek:") {
            "DEEPSEEK_API_KEY"
        } else {
            "OPENAI_COMPATIBLE_API_KEY"
        };
        std::env::var(name).ok()
    };
    let bytes = http(
        &format!("{base}/chat/completions"),
        &payload,
        key.as_deref(),
        deadline,
    )?;
    if std::env::var_os("FF_DEBUG").is_some() {
        {
            use std::io::Write;
            use std::os::unix::fs::OpenOptionsExt;
            // Raw model output may quote screen text: private runtime dir, 0600, no symlink.
            if let Ok(mut f) = process::runtime().and_then(|dir| {
                Ok(std::fs::OpenOptions::new()
                    .create(true)
                    .append(true)
                    .mode(0o600)
                    .custom_flags(libc::O_NOFOLLOW)
                    .open(dir.join("ff-raw.log"))?)
            }) {
                let _ = f.write_all(b"\n=====CALL=====\n");
                let _ = f.write_all(&bytes);
            }
        }
    }
    let plan = parse_sse(&bytes)?;
    if local {
        pixel_plan(&plan, frame.width(), frame.height())
    } else {
        Ok(plan)
    }
}

// The CPU adapter supplies OCR options to Vev; only a validated pixel command
// crosses back into the existing approval/action/observation loop.
fn vev_plan(
    settings: &Settings,
    messages: &[Value],
    frame: &Frame,
    deadline: Instant,
    can_finish: bool,
) -> Result<String> {
    let (base, _) = url(settings)?;
    if !(base.starts_with("http://127.0.0.1:") || base.starts_with("http://localhost:")) {
        return fail("Vev CPU servisi yerel olmalı.");
    }
    let payload = json!({
        "state": {"task": messages.iter().find(|m| m["role"] == "user").map(|m| &m["content"]),
                  "observation": messages.iter().rev().find(|m| m["role"] == "user").map(|m| &m["content"]),
                  "screen": {"image": {"url": format!(
            "data:image/jpeg;base64,{}", base64::engine::general_purpose::STANDARD.encode(&frame.jpeg))}}},
        "mode": settings.screen_mode, "can_finish": can_finish
    });
    let bytes = http(&format!("{base}/screen-decision"), &payload, None, deadline)?;
    let response: Value = serde_json::from_slice(&bytes)?;
    let command = response["command"].as_str().ok_or("Vev komutu yok.")?;
    validate_vev_command(command, &settings.screen_mode, can_finish)?;
    // OCR boxes are already pixels; the worker checks their frame bounds.
    crate::lines::parse(command)?;
    Ok(command.to_string())
}

fn validate_vev_command(command: &str, mode: &str, can_finish: bool) -> Result<()> {
    if command.lines().count() != 1 || command.len() > 200 {
        return fail("Vev tek karar döndürmeli.");
    }
    let allowed = command.starts_with("say ")
        || (command.starts_with("done ") && (mode != "act" || can_finish))
        || (command.starts_with("click ") && mode != "observe");
    if !allowed {
        return fail("Vev kararı yürütme sözleşmesi dışında.");
    }
    Ok(())
}

fn decision_grammar(mode: &str, can_finish: bool) -> String {
    let grammar = include_str!("../../integrations/local-vision/freefall.gbnf");
    if mode == "observe" {
        grammar
            .lines()
            .map(|line| {
                if line.starts_with("command ::=") {
                    "command ::= \"say \" string | \"done \" string"
                } else {
                    line
                }
            })
            .collect::<Vec<_>>()
            .join("\n")
    } else if mode == "act" && !can_finish {
        // A small model cannot terminate an action task before a real receipt.
        // Abstaining with `say` is still possible; the local guard also checks
        // this contract if a backend ignores constrained decoding.
        grammar.replace(" | \"done \" string", "")
    } else {
        grammar.into()
    }
}

/// Qwen-VL writes coordinates in 0..1000 even when asked for image pixels.
/// Convert only for the explicit profile, before validation and local approval.
/// Direct `act` requests and other providers keep their existing pixel contract.
pub fn pixel_plan(raw: &str, width: u32, height: u32) -> Result<String> {
    use crate::lines::{self, Line};
    fn axis(n: i64, size: u32) -> Result<i64> {
        if !(0..=1000).contains(&n) || size == 0 {
            return fail("Model koordinatı 0–1000 aralığında olmalı.");
        }
        Ok((n * i64::from(size - 1) + 500) / 1000)
    }
    let mut rows = Vec::new();
    for raw in raw.lines().map(str::trim).filter(|s| !s.is_empty()) {
        let line = lines::parse(raw)?;
        let converted = match line {
            Line::Click {
                x,
                y,
                button,
                count,
            } => {
                let button = match button {
                    lines::Button::Left => "left",
                    lines::Button::Right => "right",
                    lines::Button::Middle => "middle",
                };
                format!(
                    "click {} {} {button} x{count}",
                    axis(x, width)?,
                    axis(y, height)?
                )
            }
            Line::Move { x, y } => format!("move {} {}", axis(x, width)?, axis(y, height)?),
            Line::Double { x, y } => format!("double {} {}", axis(x, width)?, axis(y, height)?),
            Line::Scroll { x, y, dx, dy } => {
                format!("scroll {} {} {dx} {dy}", axis(x, width)?, axis(y, height)?)
            }
            Line::Drag { x1, y1, x2, y2 } => format!(
                "drag {} {} {} {}",
                axis(x1, width)?,
                axis(y1, height)?,
                axis(x2, width)?,
                axis(y2, height)?
            ),
            _ => raw.into(),
        };
        rows.push(converted);
        if rows.len() > 8 {
            return fail("Model adım sınırını aştı.");
        }
    }
    Ok(rows.join("\n"))
}
pub fn http(url: &str, payload: &Value, key: Option<&str>, deadline: Instant) -> Result<Vec<u8>> {
    validate_url(url)?;
    let fd = unsafe { libc::memfd_create(c"corridor-model-request".as_ptr(), 0) };
    if fd < 0 {
        return Err(std::io::Error::last_os_error().into());
    }
    let mut file = unsafe { std::fs::File::from_raw_fd(fd) };
    file.write_all(&serde_json::to_vec(payload)?)?;
    file.rewind()?;
    let mut config = format!(
        "url = {}\nrequest = \"POST\"\nheader = \"Content-Type: application/json\"\ndata-binary = \"@/proc/self/fd/{}\"\n",
        serde_json::to_string(url)?,
        file.as_raw_fd()
    );
    if let Some(key) = key {
        if key.len() > 256 || key.chars().any(|c| c.is_control()) {
            return fail("Model anahtarı geçersiz.");
        }
        config += &format!(
            "header = {}\n",
            serde_json::to_string(&format!("Authorization: Bearer {key}"))?
        );
    }
    let mut cmd = Command::new("curl");
    cmd.args([
        "--config",
        "-",
        "--silent",
        "--show-error",
        "--no-buffer",
        "--fail-with-body",
        "--max-time",
        "170",
    ]);
    if url.starts_with("http://") {
        cmd.args(["--noproxy", "*"]);
    }
    let out = process::run(
        &mut cmd,
        Some(config.as_bytes()),
        deadline,
        512 * 1024,
        false,
        false,
    )?;
    if out.code != 0 {
        return fail("Görsel modele bağlanılamadı; bağlantı ve sağlayıcı ayarlarını kontrol edin.");
    }
    Ok(out.bytes)
}
pub fn parse_sse(raw: &[u8]) -> Result<String> {
    let text = std::str::from_utf8(raw)?;
    let mut done = false;
    let mut output = String::new();
    for line in text.lines() {
        if let Some(data) = line.strip_prefix("data:") {
            if done {
                return fail("Model akışı bittikten sonra ek veri geldi.");
            }
            let data = data.trim();
            if data == "[DONE]" {
                done = true;
                continue;
            }
            let v: Value = serde_json::from_str(data)?;
            if v.get("error").is_some() {
                return fail("Görsel model isteği reddetti.");
            }
            for choice in v["choices"].as_array().into_iter().flatten() {
                if choice["finish_reason"] == "length" {
                    return fail("Model yanıtı eksik kaldı.");
                }
                if choice["finish_reason"].is_string() && choice["finish_reason"] != "stop" {
                    return fail("Model turu normal tamamlanmadı.");
                }
                if let Some(delta) = choice["delta"]["content"].as_str() {
                    output += delta;
                    if output.len() > 24000 {
                        return fail("Model yanıt sınırını aştı.");
                    }
                }
            }
        }
    }
    if !done || output.trim().is_empty() {
        return fail("Model yanıt akışı tamamlanmadı.");
    }
    Ok(output)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn vev_obeys_action_observation_and_receipt_domain() {
        assert!(validate_vev_command("click 1300 800", "act", false).is_ok());
        assert!(validate_vev_command("click 20 30", "observe", false).is_err());
        assert!(validate_vev_command("done \"ok\"", "act", false).is_err());
        assert!(validate_vev_command("done \"ok\"", "act", true).is_ok());
        assert!(validate_vev_command("done \"ok\"", "observe", false).is_ok());
        assert!(validate_vev_command("terminal {}", "act", true).is_err());
        assert!(validate_vev_command("say \"absent\"\nclick 1 1", "act", false).is_err());
    }

    #[test]
    fn decision_domain_tracks_the_execution_contract() {
        assert!(!decision_grammar("act", false).contains("\"done \""));
        assert!(decision_grammar("act", false).contains("\"say \""));
        assert!(decision_grammar("act", true).contains("\"done \""));
        let observe = decision_grammar("observe", false);
        assert!(!observe.contains("\"click \""));
        assert!(observe.contains("\"done \""));
    }
    #[test]
    fn normalized_coordinates_become_pixels_before_approval() {
        assert_eq!(
            pixel_plan("click 500 1000", 1280, 800).unwrap(),
            "click 640 799 left x1"
        );
        assert_eq!(
            pixel_plan("drag 0 0 1000 1000", 1280, 800).unwrap(),
            "drag 0 0 1279 799"
        );
        assert_eq!(
            pixel_plan("scroll 500 500 -10 120", 1000, 700).unwrap(),
            "scroll 500 350 -10 120"
        );
    }
    #[test]
    fn normalized_conversion_rejects_bad_batch_and_preserves_text() {
        for raw in ["click -1 0", "click 1001 4", "click 0 0\nclick 0 1001"] {
            assert!(pixel_plan(raw, 1280, 800).is_err());
        }
        assert_eq!(
            pixel_plan(
                "type \"1000 ışık\"\npress control+a\ndone \"Tamam\"",
                1280,
                800
            )
            .unwrap(),
            "type \"1000 ışık\"\npress control+a\ndone \"Tamam\""
        );
    }
    #[test]
    fn no_partial_plan_on_broken_stream() {
        assert!(
            parse_sse(b"data: {\"choices\":[{\"delta\":{\"content\":\"click 1 1\"}}]}\n").is_err()
        );
        assert!(parse_sse(b"data: {\"error\":{}}\ndata: [DONE]\n").is_err());
    }
    #[test]
    fn health_probe_detects_a_closed_local_model_port() {
        let listener = std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let open = listener.local_addr().unwrap().port();
        let closed = std::net::TcpListener::bind("127.0.0.1:0").unwrap().local_addr().unwrap().port();
        assert!(probe_url(&format!("http://127.0.0.1:{open}/v1")).is_ok());
        assert!(probe_url(&format!("http://localhost:{open}/v1")).is_ok());
        assert!(probe_url(&format!("http://127.0.0.1:{closed}/v1")).is_err());
        // Remote HTTPS endpoints are never contacted by the health check.
        assert!(probe_url("https://api.example.invalid/v1").is_ok());
        drop(listener);
    }
    #[test]
    fn forbid_cleartext_and_url_injection() {
        for s in [
            "http://example.org/v1",
            "file:///etc/passwd",
            "http://127.0.0.1.evil/v1",
            "https://key@host/v1",
            "http://127.0.0.1:8\nheader=x",
        ] {
            assert!(validate_url(s).is_err());
        }
        assert!(validate_url("http://127.0.0.1:18796/v1").is_ok());
    }
}
