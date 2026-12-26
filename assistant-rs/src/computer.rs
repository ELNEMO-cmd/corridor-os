//! Bounded stdio MCP adapter over the assistant's retained Backend/Driver pipeline.
use crate::{
    Result,
    backend::{self, Action, Backend, Observation, Retained},
    guest::{Bridge, GuestDriver},
    lines::{Button, Line},
    uia::Verification,
};
use base64::{Engine, engine::general_purpose::STANDARD};
use serde_json::{Value, json};
use std::{
    io::{BufRead, Read, Write},
    path::PathBuf,
    sync::{
        Arc, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};
const MAX_LINE: usize = 32768;
const TOOLS: &[&str] = &[
    "list_desktops",
    "screenshot",
    "click",
    "type",
    "key",
    "scroll",
    "drag",
    "wait",
    "ui_tree",
    "find",
    "invoke",
];
struct Door<B> {
    backend: B,
    seen: Option<Observation>,
}
impl<B: Backend> Door<B> {
    fn snapshot(&mut self, image: bool) -> Result<Value> {
        self.seen = None;
        let obs = self.backend.observe()?;
        if obs.png.len() > crate::guest::MAX_PNG {
            return crate::fail("PNG boyut sınırı.");
        }
        let metadata = json!({"desktop":self.backend.name(),"state_id":obs.state_id,"width":obs.w,"height":obs.h,"coordinate_space":"screenshot pixels; native guest pixels; no resize"});
        let mut content = vec![json!({"type":"text","text":metadata.to_string()})];
        if image {
            content.push(
                json!({"type":"image","mimeType":"image/png","data":STANDARD.encode(&obs.png)}),
            );
        }
        self.seen = Some(obs);
        Ok(json!({"content":content,"structuredContent":metadata,"isError":false}))
    }
    fn call(&mut self, name: &str, args: &Value) -> Result<Value> {
        if name == "screenshot" {
            return self.snapshot(true);
        }
        if matches!(name, "ui_tree" | "find") {
            let label = if name == "find" {
                Some(text(args, "label", 200)?)
            } else {
                None
            };
            let tree = self.backend.ui_tree(label)?;
            if tree["ok"] != true {
                return crate::fail("Anlamsal ağaç kullanılamıyor.");
            }
            return Ok(content(tree));
        }
        let id = args["state_id"]
            .as_u64()
            .ok_or("state_id gerekli; önce screenshot çağırın.")?;
        let obs = self.seen.take().ok_or("Ekran durumu yok veya tüketildi.")?;
        if obs.state_id != id {
            self.seen = Some(obs);
            return crate::fail("state_id eşleşmedi.");
        }
        let line = if name == "invoke" {
            let tree = self.backend.ui_tree(Some(text(args, "label", 200)?))?;
            let matches = tree["matches"].as_array().ok_or("UIA hedefi yok.")?;
            if tree["ok"] != true || tree["exact"] != true || matches.len() != 1 {
                return crate::fail("Tek ve tam anlamsal eşleşme gerekli.");
            }
            let m = &matches[0];
            Line::Click {
                x: integer(m, "cx")?,
                y: integer(m, "cy")?,
                button: Button::Left,
                count: 1,
            }
        } else {
            parse_action(name, args)?
        };
        crate::desktop::bounds(&line, obs.w, obs.h)?;
        let deadline = Instant::now() + Duration::from_secs(30);
        let before = self
            .backend
            .input_observation_until(&line, &obs.frame, deadline);
        let applied = self.backend.act(
            id,
            Action::Screen {
                line: line.clone(),
                deadline,
            },
        );
        // ACK/visual change alone never means verified. The worker and MCP share this verifier.
        let verification = if applied.is_ok() {
            crate::worker::wait_input(&self.backend, &line, &obs.frame, &before, deadline)
                .ok()
                .flatten()
                .unwrap_or(Verification::Inconclusive)
        } else {
            Verification::Inconclusive
        };
        let post = self.backend.observe().ok();
        let changed = post
            .as_ref()
            .map(|p| crate::desktop::visibly_changed(&obs.frame, &p.frame));
        let state_id = post.as_ref().map(|p| p.state_id);
        self.seen = post;
        Ok(content(
            json!({"desktop":self.backend.name(),"status":match verification {Verification::Verified=>"verified",Verification::Failed=>"failed",Verification::Inconclusive=>"inconclusive"},
            "delivery":if applied.is_ok(){"acknowledged"}else{"unconfirmed"},"state_id":state_id,"visual_changed":changed,
            "message":if applied.is_err(){"Eylem reddedildi veya sonuç belirsiz; yeniden gönderilmedi."}else{"Bağımsız anlamsal doğrulama sonucu; ACK başarı kanıtı değildir."}}),
        ))
    }
}
fn content(value: Value) -> Value {
    json!({"content":[{"type":"text","text":value.to_string()}],"structuredContent":value,"isError":false})
}
fn integer(v: &Value, k: &str) -> Result<i64> {
    v[k].as_i64()
        .ok_or_else(|| format!("{k}: tam sayı gerekli.").into())
}
fn text<'a>(v: &'a Value, k: &str, max: usize) -> Result<&'a str> {
    let t = v[k].as_str().ok_or("Metin gerekli.")?;
    if t.is_empty()
        || t.chars().count() > max
        || t.chars()
            .any(|c| c.is_control() && !matches!(c, '\n' | '\r' | '\t'))
    {
        return crate::fail("Metin sınırı.");
    }
    Ok(t)
}
fn parse_action(name: &str, a: &Value) -> Result<Line> {
    let line = parse_action_unchecked(name, a)?;
    if crate::worker::dangerous(&line) {
        return crate::fail("Bu metin ekran üzerinden çalıştırılamaz; terminal aracını kullanın.");
    }
    Ok(line)
}
fn parse_action_unchecked(name: &str, a: &Value) -> Result<Line> {
    let point = || -> Result<(i64, i64)> { Ok((integer(a, "x")?, integer(a, "y")?)) };
    Ok(match name {
        "click" => {
            let (x, y) = point()?;
            // Default only when absent: {"button": false} must not become a left click.
            let button = match a.get("button").map_or(Some("left"), Value::as_str).unwrap_or("") {
                "left" => Button::Left,
                "right" => Button::Right,
                "middle" => Button::Middle,
                _ => return crate::fail("Geçersiz düğme."),
            };
            let count = a.get("count").map(|v| v.as_u64().unwrap_or(0)).unwrap_or(1);
            if !(1..=3).contains(&count) {
                return crate::fail("count 1..3.");
            }
            Line::Click {
                x,
                y,
                button,
                count: count as u32,
            }
        }
        "type" => Line::Type {
            text: text(a, "text", 2000)?.into(),
        },
        "key" => {
            let t = text(a, "keys", 100)?;
            let line = crate::lines::parse(&format!("press {t}"))?;
            if let Line::Press { keys } = &line
                && (keys.join("+") != t.to_ascii_lowercase()
                    || crate::desktop::sendkeys_press(keys).is_none())
                {
                    return crate::fail("Geçersiz tuş birleşimi.");
                }
            line
        }
        "scroll" => {
            let (x, y) = point()?;
            let dx = integer(a, "dx")?;
            let dy = integer(a, "dy")?;
            if !(-1200..=1200).contains(&dx) || !(-1200..=1200).contains(&dy) {
                return crate::fail("Kaydırma sınırı 1200.");
            }
            Line::Scroll { x, y, dx, dy }
        }
        "drag" => Line::Drag {
            x1: integer(a, "x1")?,
            y1: integer(a, "y1")?,
            x2: integer(a, "x2")?,
            y2: integer(a, "y2")?,
        },
        "wait" => {
            let ms = a["ms"].as_u64().ok_or("ms gerekli.")?;
            if ms > 10000 {
                return crate::fail("Bekleme sınırı 10000 ms.");
            }
            Line::Wait { ms }
        }
        _ => return crate::fail("Bilinmeyen araç."),
    })
}
fn validate_arguments(name: &str, args: &Value) -> Result<()> {
    let list = tools();
    let tool = list["tools"].as_array().into_iter().flatten()
        .find(|tool| tool["name"] == name).ok_or("Bilinmeyen araç.")?;
    let schema = &tool["inputSchema"];
    let object = args.as_object().ok_or("Geçersiz araç parametreleri.")?;
    for key in schema["required"].as_array().into_iter().flatten() {
        if !key.as_str().is_some_and(|k| object.contains_key(k)) {
            return crate::fail("Eksik araç parametresi.");
        }
    }
    for (key, value) in object {
        let field = &schema["properties"][key];
        let valid = match field["type"].as_str() {
            Some("string") => value.is_string(),
            Some("integer") if key == "state_id" => value.as_u64().is_some_and(|id| id > 0),
            Some("integer") => value.is_i64(),
            _ => false,
        };
        if !valid {
            return crate::fail("Geçersiz araç parametresi.");
        }
    }
    Ok(())
}

fn tools() -> Value {
    let tools:Vec<_>=TOOLS.iter().map(|name|{
        let mut props=json!({"desktop":{"type":"string","enum":["windows","zorin"]}});
        let fields:&[(&str,&str)]=match *name {"click"=>&[("x","integer"),("y","integer"),("button","string"),("count","integer")],"type"=>&[("text","string")],"key"=>&[("keys","string")],"scroll"=>&[("x","integer"),("y","integer"),("dx","integer"),("dy","integer")],"drag"=>&[("x1","integer"),("y1","integer"),("x2","integer"),("y2","integer")],"wait"=>&[("ms","integer")],"find"|"invoke"=>&[("label","string")],_=>&[]};
        let action=matches!(*name,"click"|"type"|"key"|"scroll"|"drag"|"wait"|"invoke");
        let mut required=vec!["desktop"];
        for (k,t) in fields {props[*k]=json!({"type":t});if !matches!(*k,"button"|"count"){required.push(k);}}
        if action {props["state_id"]=json!({"type":"integer","minimum":1});required.push("state_id");}
        json!({"name":name,"description":format!("Corridor {name}. Guest only, silent. Coordinates are native screenshot pixels. Actions require a fresh single-use state_id; inspect verified/failed/inconclusive, then screenshot. list_desktops refreshes both doors."),"inputSchema":{"type":"object","properties":props,"required":required,"additionalProperties":false}})
    }).collect();
    json!({"tools":tools})
}
type GuestDoor = Mutex<Door<Retained<GuestDriver>>>;
struct Server {
    doors: [GuestDoor; 2],
    audit: Retained<GuestDriver>,
    rate: Mutex<(Instant, u32)>,
}
impl Server {
    fn new(root: PathBuf) -> Self {
        let door = |name: &str| {
            Mutex::new(Door {
                backend: Retained::new(
                    GuestDriver {
                        desktop: name.into(),
                        channel: Bridge,
                        last_png: None,
                    },
                    backend::DEFAULT_TTL,
                    root.join("events.jsonl"),
                ),
                seen: None,
            })
        };
        Self {
            doors: [door("windows"), door("zorin")],
            audit: Retained::new(
                GuestDriver {
                    desktop: "mcp".into(),
                    channel: Bridge,
                        last_png: None,
                },
                backend::DEFAULT_TTL,
                root.join("calls.jsonl"),
            ),
            rate: Mutex::new((Instant::now(), 0)),
        }
    }
    fn handle(&self, req: &Value) -> Value {
        let method = req["method"].as_str().unwrap_or("");
        let name = req["params"]["name"].as_str().unwrap_or("");
        let state_id = req["params"]["arguments"]["state_id"].as_u64().unwrap_or(0);
        let audit_name = if method == "tools/call" && TOOLS.contains(&name) {
            name
        } else {
            match method {
                "initialize" => "initialize",
                "ping" => "ping",
                "tools/list" => "tools/list",
                _ => "invalid",
            }
        };
        let result = (|| -> Result<Value> {
            self.audit.event(state_id, audit_name, "admitted")?;
            if req["jsonrpc"] != "2.0" {
                return crate::fail("JSON-RPC 2.0 gerekli.");
            }
            match method {
                "initialize" => Ok(
                    json!({"protocolVersion":req["params"]["protocolVersion"].as_str().unwrap_or("2025-11-25"),"capabilities":{"tools":{}},"serverInfo":{"name":"corridor-computer-use","version":env!("CARGO_PKG_VERSION")},"instructions":"Silent, guest-only control of Windows and Zorin. Use screenshot first; coordinates are native screenshot pixels, without 1280 scaling. Each action needs its fresh, single-use state_id. Delivery ACK is not verification: inspect status verified/failed/inconclusive and take a new screenshot. Never retry an uncertain input. Limit: 60 tool calls/minute, four concurrent requests, one per desktop. Destructive action approvals belong to the client."}),
                ),
                "ping" => Ok(json!({})),
                "tools/list" => Ok(tools()),
                "tools/call" => {
                    let mut rate = self.rate.lock().map_err(|_| "Kilit hatası.")?;
                    if rate.0.elapsed() >= Duration::from_secs(60) {
                        *rate = (Instant::now(), 0);
                    }
                    rate.1 += 1;
                    if rate.1 > 60 {
                        return crate::fail("Dakikada 60 çağrı sınırı.");
                    }
                    drop(rate);
                    let args = &req["params"]["arguments"];
                    validate_arguments(name, args)?;
                    let idx = match args["desktop"].as_str() {
                        Some("windows") => 0,
                        Some("zorin") => 1,
                        _ => return crate::fail("desktop windows|zorin gerekli."),
                    };
                    if name == "list_desktops" {
                        let states: Vec<_> = self
                            .doors
                            .iter()
                            .enumerate()
                            .map(|(i, d)| {
                                let label = if i == 0 { "windows" } else { "zorin" };
                                match d.try_lock() {
                                    Ok(mut d) => match d.snapshot(false) {
                                        Ok(v) => {
                                            let mut metadata = v["structuredContent"].clone();
                                            metadata["status"] = "online".into();
                                            metadata["capabilities"] =
                                                serde_json::to_value(d.backend.capabilities())
                                                    .unwrap_or(Value::Null);
                                            metadata
                                        }
                                        Err(_) => json!({"desktop":label,"status":"unavailable"}),
                                    },
                                    Err(_) => json!({"desktop":label,"status":"busy"}),
                                }
                            })
                            .collect();
                        return Ok(content(json!({"desktops":states})));
                    }
                    self.doors[idx]
                        .try_lock()
                        .map_err(|_| "Masaüstü meşgul.")?
                        .call(name, args)
                }
                _ => crate::fail("Desteklenmeyen yöntem."),
            }
        })();
        let status = result
            .as_ref()
            .ok()
            .and_then(|v| v["content"][0]["text"].as_str())
            .and_then(|s| serde_json::from_str::<Value>(s).ok())
            .and_then(|v| v["status"].as_str().map(str::to_owned));
        let logged = self.audit.event(
            state_id,
            audit_name,
            status
                .as_deref()
                .unwrap_or(if result.is_ok() { "ok" } else { "error" }),
        );
        let result = if logged.is_err() {
            Err("Denetim kaydı yazılamadı; eylemi tekrar göndermeyin.".into())
        } else {
            result
        };
        match result {
            Ok(v) => json!({"jsonrpc":"2.0","id":req["id"],"result":v}),
            Err(e) if method == "tools/call" => {
                json!({"jsonrpc":"2.0","id":req["id"],"result":{"isError":true,"content":[{"type":"text","text":json!({"status":if logged.is_err(){"inconclusive"}else{"failed"},"message":e.to_string()}).to_string()}]}})
            }
            Err(_) => {
                json!({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32600,"message":"Geçersiz veya denetlenemeyen MCP isteği."}})
            }
        }
    }
}
pub fn main() -> Result<()> {
    let home = std::env::var_os("HOME").ok_or("HOME gerekli.")?;
    let root = std::env::var_os("CORRIDOR_COMPUTER_AUDIT")
        .map(PathBuf::from)
        .unwrap_or_else(|| PathBuf::from(home).join(".local/share/corridor/computer-use"));
    let server = Arc::new(Server::new(root));
    let active = Arc::new(AtomicUsize::new(0));
    let mut input = std::io::stdin().lock();
    std::thread::scope(|scope| -> Result<()> {
        loop {
            let mut line = Vec::new();
            if std::io::Read::by_ref(&mut input)
                .take((MAX_LINE + 1) as u64)
                .read_until(b'\n', &mut line)?
                == 0
            {
                break;
            }
            if line.len() > MAX_LINE {
                if line.last() != Some(&b'\n') {
                    input.skip_until(b'\n')?;
                }
                server.audit.event(0, "invalid", "oversize")?;
                emit(
                    json!({"jsonrpc":"2.0","id":null,"error":{"code":-32600,"message":"İstek boyut sınırı."}}),
                );
                continue;
            }
            let req: Value = match serde_json::from_slice(&line) {
                Ok(v) => v,
                Err(_) => {
                    server.audit.event(0, "invalid", "parse_error")?;
                    emit(
                        json!({"jsonrpc":"2.0","id":null,"error":{"code":-32700,"message":"JSON ayrıştırılamadı."}}),
                    );
                    continue;
                }
            };
            if req.get("id").is_none() {
                server.audit.event(0, "notification", "ok")?;
                continue;
            }
            if active.fetch_add(1, Ordering::SeqCst) >= 4 {
                active.fetch_sub(1, Ordering::SeqCst);
                server.audit.event(0, "busy", "rejected")?;
                emit(
                    json!({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32000,"message":"En fazla dört eşzamanlı istek."}}),
                );
                continue;
            }
            let server = Arc::clone(&server);
            let active = Arc::clone(&active);
            scope.spawn(move || {
                emit(server.handle(&req));
                active.fetch_sub(1, Ordering::SeqCst);
            });
        }
        Ok(())
    })
}
fn emit(value: Value) {
    let mut out = std::io::stdout().lock();
    let _ = serde_json::to_writer(&mut out, &value);
    let _ = out.write_all(b"\n");
    let _ = out.flush();
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::{guest::Channel, uia::InputObservation};
    use std::{io::Cursor, sync::atomic::AtomicU64};
    #[derive(Clone)]
    struct Fake(Arc<Mutex<FakeState>>);
    struct FakeState {
        png: String,
        calls: Vec<(String, Value)>,
        text: String,
        acknowledge: bool,
        effect: bool,
        change_capture: bool,
    }
    impl Channel for Fake {
        fn call(&self, desktop: &str, v: Value, _: Instant) -> Result<Value> {
            let mut s = self.0.lock().unwrap();
            s.calls.push((desktop.into(), v.clone()));
            Ok(match v["op"].as_str().unwrap() {
                "screenshot" => {
                    if s.change_capture
                        && s.calls
                            .iter()
                            .filter(|(_, r)| r["op"] == "screenshot")
                            .count()
                            > 1
                    {
                        let img = image::RgbImage::from_pixel(100, 100, image::Rgb([255, 0, 0]));
                        let mut bytes = Cursor::new(Vec::new());
                        img.write_to(&mut bytes, image::ImageFormat::Png).unwrap();
                        json!({"ok":true,"png":STANDARD.encode(bytes.into_inner())})
                    } else {
                        json!({"ok":true,"png":s.png})
                    }
                }
                "observe" => {
                    json!({"ok":true,"runtime_id":"control-1","text":s.text,"value":s.text,"focused":true,"target_id":"control-1","selection_start":0,"selection_end":0,"activation":true,"toggle":if s.calls.iter().any(|(_,r)|r["op"]=="input"){1}else{0}})
                }
                "input" => {
                    if s.effect {
                        s.text = v["cmd"]
                            .as_str()
                            .unwrap()
                            .strip_prefix("text ")
                            .unwrap_or("")
                            .into();
                    }
                    json!({"ok":s.acknowledge,"status":if s.acknowledge{"completed"}else{"uncertain"}})
                }
                "find" => {
                    json!({"ok":true,"exact":true,"matches":[{"name":"Run","cx":10,"cy":10,"w":10,"h":10}]})
                }
                _ => json!({"ok":false}),
            })
        }
    }
    fn root() -> PathBuf {
        static NEXT: AtomicU64 = AtomicU64::new(0);
        std::env::temp_dir().join(format!(
            "corridor-computer-test-{}-{}",
            std::process::id(),
            NEXT.fetch_add(1, Ordering::SeqCst)
        ))
    }
    fn fixture(
        desktop: &str,
        w: u32,
        h: u32,
    ) -> (Door<Retained<GuestDriver<Fake>>>, Fake, PathBuf) {
        let rgb = image::RgbImage::new(w, h);
        let mut bytes = Cursor::new(Vec::new());
        rgb.write_to(&mut bytes, image::ImageFormat::Png).unwrap();
        let fake = Fake(Arc::new(Mutex::new(FakeState {
            png: STANDARD.encode(bytes.into_inner()),
            calls: vec![],
            text: String::new(),
            acknowledge: true,
            effect: true,
            change_capture: false,
        })));
        let path = root();
        (
            Door {
                backend: Retained::new(
                    GuestDriver {
                        desktop: desktop.into(),
                        channel: fake.clone(),
                        last_png: None,
                    },
                    backend::DEFAULT_TTL,
                    path.join("events.jsonl"),
                ),
                seen: None,
            },
            fake,
            path,
        )
    }
    fn data(v: &Value) -> Value {
        serde_json::from_str(v["content"][0]["text"].as_str().unwrap()).unwrap()
    }
    #[test]
    fn screenshot_is_png_native_1920_and_click_edge_never_uses_1280_scale() {
        let (mut d, f, path) = fixture("windows", 1920, 1200);
        let v = d.snapshot(true).unwrap();
        let m = data(&v);
        assert_eq!(
            (m["width"].as_u64(), m["height"].as_u64()),
            (Some(1920), Some(1200))
        );
        assert_eq!(v["content"][1]["mimeType"], "image/png");
        let bytes = STANDARD
            .decode(v["content"][1]["data"].as_str().unwrap())
            .unwrap();
        assert_eq!(image::load_from_memory(&bytes).unwrap().width(), 1920);
        let id = m["state_id"].as_u64().unwrap();
        let result = d
            .call("click", &json!({"state_id":id,"x":1919,"y":1199}))
            .unwrap();
        assert_eq!(data(&result)["status"], "verified");
        let calls = &f.0.lock().unwrap().calls;
        assert!(
            calls
                .iter()
                .any(|(desktop, r)| desktop == "windows" && r["cmd"] == "click 1919 1199")
        );
        assert!(
            d.call("click", &json!({"state_id":id,"x":0,"y":0}))
                .is_err()
        );
        std::fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn unicode_requires_independent_effect_not_delivery_ack() {
        for (effect, ack, expected) in [
            (true, true, "verified"),
            (false, true, "failed"),
            (true, false, "inconclusive"),
        ] {
            let (mut d, f, path) = fixture("zorin", 100, 100);
            let id = data(&d.snapshot(true).unwrap())["state_id"]
                .as_u64()
                .unwrap();
            {
                let mut s = f.0.lock().unwrap();
                s.effect = effect;
                s.acknowledge = ack;
            }
            let result = d
                .call("type", &json!({"state_id":id,"text":"İı Şş 😀\r\n{}+^%"}))
                .unwrap();
            assert_eq!(data(&result)["status"], expected);
            let s = f.0.lock().unwrap();
            assert_eq!(
                s.calls.iter().filter(|(_, r)| r["op"] == "input").count(),
                1
            );
            let log = std::fs::read_to_string(path.join("events.jsonl")).unwrap();
            assert!(!log.contains("İı"));
            assert!(!log.contains("😀"));
            std::fs::remove_dir_all(path).unwrap();
        }
    }
    #[test]
    fn changed_target_and_bad_bounds_refuse_native_input() {
        let (mut d, f, path) = fixture("windows", 100, 100);
        let id = data(&d.snapshot(true).unwrap())["state_id"]
            .as_u64()
            .unwrap();
        assert!(
            d.call("click", &json!({"state_id":id,"x":100,"y":0}))
                .is_err()
        );
        let id = data(&d.snapshot(true).unwrap())["state_id"]
            .as_u64()
            .unwrap();
        f.0.lock().unwrap().change_capture = true;
        let r = d
            .call("click", &json!({"state_id":id,"x":1,"y":1}))
            .unwrap();
        assert_eq!(data(&r)["status"], "inconclusive");
        assert!(
            !f.0.lock()
                .unwrap()
                .calls
                .iter()
                .any(|(_, r)| r["op"] == "input")
        );
        std::fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn desktop_states_are_isolated_and_calls_can_run_concurrently() {
        let (mut a, _, pa) = fixture("windows", 100, 100);
        let (mut b, _, pb) = fixture("zorin", 100, 100);
        let id = data(&a.snapshot(false).unwrap())["state_id"]
            .as_u64()
            .unwrap();
        b.snapshot(false).unwrap();
        assert!(
            b.call("key", &json!({"state_id":id,"keys":"ctrl+a"}))
                .is_err()
        );
        std::thread::scope(|s| {
            s.spawn(|| a.call("wait", &json!({"state_id":id,"ms":100})).unwrap());
            s.spawn(|| {
                let id = b.seen.as_ref().unwrap().state_id;
                b.call("wait", &json!({"state_id":id,"ms":100})).unwrap()
            });
        });
        std::fs::remove_dir_all(pa).unwrap();
        std::fs::remove_dir_all(pb).unwrap();
    }
    #[test]
    fn invalid_arguments_fail_before_dispatch() {
        let path = root();
        let server = Server::new(path.clone());
        let _busy = server.doors[0].lock().unwrap();
        for (key, value) in [("button", json!(false)), ("count", json!("2")), ("extra", json!(1))] {
            let mut args = json!({"desktop":"windows","state_id":1,"x":1,"y":2});
            args[key] = value;
            let response = server.handle(&json!({"jsonrpc":"2.0","id":1,"method":"tools/call",
                "params":{"name":"click","arguments":args}}));
            assert_eq!(response["result"]["isError"], true);
            assert_eq!(data(&response["result"])["message"], "Geçersiz araç parametresi.");
        }
        std::fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn limits_schemas_and_rate_limit_are_enforced_without_a_guest() {
        for (name, args) in [
            ("wait", json!({"ms":10001})),
            ("type", json!({"text":"a".repeat(2001)})),
            ("key", json!({"keys":"ctrl+a trailing"})),
            ("scroll", json!({"x":0,"y":0,"dx":i64::MIN,"dy":0})),
            ("click", json!({"x":0,"y":0,"count":4})),
        ] {
            assert!(parse_action(name, &args).is_err());
        }
        assert!(parse_action("key", &json!({"keys":"Return"})).is_ok());
        let list = tools();
        assert_eq!(list["tools"].as_array().unwrap().len(), 11);
        for t in list["tools"].as_array().unwrap() {
            assert_eq!(t["inputSchema"]["required"][0], "desktop");
        }
        let path = root();
        let server = Server::new(path.clone());
        let r=server.handle(&json!({"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-11-25"}}));
        assert_eq!(r["result"]["serverInfo"]["name"], "corridor-computer-use");
        for _ in 0..61 {
            server.handle(&json!({"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"screenshot","arguments":{"desktop":"invalid"}}}));
        }
        assert_eq!(server.rate.lock().unwrap().1, 61);
        let log = std::fs::read_to_string(path.join("calls.jsonl")).unwrap();
        assert_eq!(log.lines().count(), 124);
        assert!(!log.contains("arguments"));
        std::fs::remove_dir_all(path).unwrap();
    }
    #[test]
    fn verifier_unavailability_never_claims_verified() {
        let before = InputObservation::Windows(None);
        assert_eq!(
            crate::uia::verify_input(
                &Line::Type {
                    text: "secret".into()
                },
                &before,
                InputObservation::Windows(None)
            ),
            Some(Verification::Inconclusive)
        );
    }
}
