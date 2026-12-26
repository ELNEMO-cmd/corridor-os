use crate::{Result, fail, process};
use serde_json::{Value, json};
use std::{
    collections::{HashSet, VecDeque},
    io::{Read, Write},
    net::{TcpListener, TcpStream},
    os::{
        fd::AsRawFd,
        unix::{fs::MetadataExt, net::UnixStream},
    },
    path::PathBuf,
    process::{Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicUsize, Ordering},
    },
    time::{Duration, Instant},
};
const DISABLED: &[&str] = &[
    "shell_tool",
    "unified_exec",
    "apps",
    "plugins",
    "browser_use",
    "browser_use_external",
    "computer_use",
    "in_app_browser",
    "image_generation",
    "view_image",
    "multi_agent",
    "multi_agent_v2",
    "memories",
    "hooks",
    "goals",
    "sleep_tool",
    "tool_suggest",
    "web_search_request",
    "web_search_cached",
    "standalone_web_search",
    "skill_mcp_dependency_install",
    "request_permissions_tool",
];
fn codex_path() -> Result<String> {
    let configured = std::env::var("FREEFALL_CODEX_BIN").ok();
    let paths = if let Some(p) = configured {
        vec![PathBuf::from(p)]
    } else {
        std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default())
            .filter(|p| p.is_absolute())
            .map(|p| p.join("codex"))
            .collect()
    };
    for p in paths {
        if !p.is_absolute() {
            continue;
        }
        let Ok(meta) = p.metadata() else { continue };
        let parent = p.parent().ok_or("CLI dizini yok.")?.metadata()?;
        let uid = unsafe { libc::getuid() };
        if meta.is_file()
            && (meta.uid() == uid || meta.uid() == 0)
            && meta.mode() & 0o022 == 0
            && (parent.uid() == uid || parent.uid() == 0)
            && parent.mode() & 0o022 == 0
        {
            return Ok(p.to_string_lossy().into());
        }
    }
    fail("Güvenilir Codex CLI bulunamadı.")
}
fn trimmed(cmd: &mut Command) {
    let folder = PathBuf::from(cmd.get_program())
        .parent()
        .unwrap_or(std::path::Path::new("/usr/bin"))
        .to_path_buf();
    cmd.env_clear();
    for name in [
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "TMPDIR",
        "LANG",
        "TERM",
        "CODEX_HOME",
        "SSL_CERT_FILE",
        "SSL_CERT_DIR",
        "HTTPS_PROXY",
        "HTTP_PROXY",
        "NO_PROXY",
        "ALL_PROXY",
        "https_proxy",
        "http_proxy",
        "no_proxy",
        "all_proxy",
        "PATH",
    ] {
        if let Some(v) = std::env::var_os(name) {
            cmd.env(name, v);
        }
    }
    if let Some(home) = std::env::var_os("HOME") {
        cmd.current_dir(home);
    }
    cmd.env(
        "PATH",
        format!("{}:/usr/local/bin:/usr/bin:/bin", folder.display()),
    );
}
fn cli(path: &str, args: &[String]) -> Result<Vec<u8>> {
    let mut cmd = Command::new(path);
    trimmed(&mut cmd);
    cmd.args(args);
    let r = process::run(
        &mut cmd,
        None,
        Instant::now() + Duration::from_secs(20),
        1024 * 1024,
        false,
        false,
    )?;
    if r.code != 0 {
        return fail("Codex CLI hazırlığı başarısız.");
    }
    Ok(r.bytes)
}
pub fn launch_flags(path: &str) -> Result<(Vec<String>, HashSet<String>)> {
    let raw = cli(path, &["features".into(), "list".into()])?;
    let list = String::from_utf8(raw)?;
    let available = list
        .lines()
        .filter_map(|s| s.split_whitespace().next())
        .collect::<HashSet<_>>();
    if !available.contains("shell_tool") {
        return fail("Bu CLI shell aracını kapatmayı desteklemiyor.");
    }
    let mut flags = Vec::new();
    for name in DISABLED {
        if available.contains(name) {
            flags.extend(["--disable".into(), (*name).into()]);
        }
    }
    let mut args = flags.clone();
    args.extend(["mcp".into(), "list".into(), "--json".into()]);
    let servers: Vec<Value> = serde_json::from_slice(&cli(path, &args)?)?;
    let mut disabled = HashSet::new();
    let mut result = vec!["app-server".into()];
    result.extend(flags);
    result.extend(["-c".into(), "web_search=\"disabled\"".into()]);
    for server in servers {
        let name = server["name"].as_str().ok_or("MCP sunucu adı geçersiz.")?;
        if name.is_empty()
            || !name
                .bytes()
                .all(|c| c.is_ascii_alphanumeric() || b"_-".contains(&c))
        {
            return fail("MCP sunucu adı güvenle devre dışı bırakılamıyor.");
        }
        disabled.insert(name.into());
        result.extend(["-c".into(), format!("mcp_servers.{name}.enabled=false")]);
    }
    Ok((result, disabled))
}
struct Rpc {
    guard: process::Guard,
    reader: process::Lines,
    next: u64,
    pending: VecDeque<Value>,
}
impl Rpc {
    fn send(&mut self, v: Value) -> Result<()> {
        let out = self
            .guard
            .child
            .stdin
            .as_mut()
            .ok_or("CLI bağlantısı yok.")?;
        serde_json::to_writer(&mut *out, &v)?;
        out.write_all(b"\n")?;
        out.flush()?;
        Ok(())
    }
    fn begin(&mut self, method: &str, params: Value) -> Result<u64> {
        self.next += 1;
        self.send(json!({"id":self.next,"method":method,"params":params}))?;
        Ok(self.next)
    }
    fn read(&mut self, deadline: Instant, client: Option<&TcpStream>) -> Result<Value> {
        loop {
            if let Some(c) = client
                && !alive(c)
            {
                return fail("Model isteği iptal edildi.");
            }
            let small = deadline.min(Instant::now() + Duration::from_millis(100));
            match self.reader.next(small) {
                Ok(s) => return Ok(serde_json::from_str(&s)?),
                Err(e)
                    if e.to_string() == "Süre sınırına ulaşıldı." && Instant::now() < deadline =>
                {
                    continue;
                }
                Err(e) => return Err(e),
            }
        }
    }
    fn request(
        &mut self,
        method: &str,
        params: Value,
        deadline: Instant,
        client: Option<&TcpStream>,
    ) -> Result<Value> {
        let id = self.begin(method, params)?;
        loop {
            let v = self.read(deadline, client)?;
            if v.get("method").is_none() && v["id"] == id {
                if v.get("error").is_some() {
                    return fail("CLI isteği reddetti.");
                }
                return Ok(v["result"].clone());
            }
            self.pending.push_back(v);
            if self.pending.len() > 256 {
                return fail("CLI bildirim sınırı aşıldı.");
            }
        }
    }
    fn next_event(&mut self, deadline: Instant, client: &TcpStream) -> Result<Value> {
        if let Some(v) = self.pending.pop_front() {
            return Ok(v);
        }
        self.read(deadline, Some(client))
    }
}
#[derive(Default)]
struct Planner {
    rpc: Option<Rpc>,
}
impl Planner {
    fn setup(&mut self) -> Result<()> {
        if self.rpc.is_some() {
            return Ok(());
        }
        let path = codex_path()?;
        let (flags, disabled) = launch_flags(&path)?;
        let mut cmd = Command::new(path);
        trimmed(&mut cmd);
        cmd.args(flags)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null());
        let mut guard = process::Guard::spawn(&mut cmd)?;
        let fd = guard
            .child
            .stdout
            .as_mut()
            .ok_or("CLI stdout yok.")?
            .as_raw_fd();
        let mut rpc = Rpc {
            guard,
            reader: process::Lines::new(fd, 4 * 1024 * 1024),
            next: 0,
            pending: VecDeque::new(),
        };
        let deadline = Instant::now() + Duration::from_secs(45);
        rpc.request("initialize",json!({"clientInfo":{"name":"freefall","title":"Corridor Freefall","version":"0.1.0"},"capabilities":{"experimentalApi":true}}),deadline,None)?;
        rpc.send(json!({"method":"initialized"}))?;
        let account = rpc.request("account/read", json!({}), deadline, None)?;
        if account["account"].is_null() {
            return fail("Codex oturumu açık değil.");
        }
        let mut cursor = Value::Null;
        let mut complete = false;
        for _ in 0..50 {
            let mut params = json!({"detail":"toolsAndAuthOnly"});
            if !cursor.is_null() {
                params["cursor"] = cursor;
            }
            let page = rpc.request("mcpServerStatus/list", params, deadline, None)?;
            for server in page["data"].as_array().ok_or("MCP durumu doğrulanamadı.")? {
                let name = server["name"].as_str().ok_or("MCP durumu eksik.")?;
                if !disabled.contains(name)
                    || server["tools"].as_object().is_some_and(|t| !t.is_empty())
                    || server["tools"].as_array().is_some_and(|t| !t.is_empty())
                {
                    return fail("CLI içinde açık MCP aracı var.");
                }
            }
            cursor = page["nextCursor"].clone();
            if cursor.is_null() {
                complete = true;
                break;
            }
        }
        if !complete {
            return fail("MCP durum listesi bitmedi.");
        }
        self.rpc = Some(rpc);
        Ok(())
    }
    fn plan(&mut self, request: &Value, client: &TcpStream) -> Result<String> {
        self.setup()?;
        let result = self.turn(request, client);
        // Linux parent-death signals follow the creating thread. Each HTTP
        // handler owns its CLI until completion; never reuse it after that
        // handler exits. This also releases model context between requests.
        self.rpc.take();
        result
    }
    fn turn(&mut self, request: &Value, client: &TcpStream) -> Result<String> {
        let (instructions, input) = decode(request)?;
        let rpc = self.rpc.as_mut().ok_or("CLI başlatılmadı.")?;
        let deadline = Instant::now() + Duration::from_secs(160);
        let tool = json!({"name":"freefall_commands","description":"Return Freefall command lines for the Linux laptop. This tool does not execute anything.","inputSchema":{"type":"object","properties":{"lines":{"type":"array","items":{"type":"string"},"minItems":1,"maxItems":24}},"required":["lines"],"additionalProperties":false}});
        let thread=rpc.request("thread/start",json!({"baseInstructions":format!("You run inside Freefall. You have exactly one tool, freefall_commands. Return command lines with that tool and end your turn. No other tools are allowed.\n{instructions}"),"sandbox":"read-only","approvalPolicy":"never","ephemeral":true,"dynamicTools":[tool],"config":{"web_search":"disabled"},"serviceName":"freefall"}),deadline,Some(client))?;
        let thread = thread["thread"]["id"]
            .as_str()
            .ok_or("CLI thread kimliği yok.")?
            .to_string();
        let _turn = rpc.request(
            "turn/start",
            json!({"threadId":thread,"input":input,"effort":"low"}),
            deadline,
            Some(client),
        )?;
        let mut seen = HashSet::new();
        let mut output = String::new();
        let mut fallback = String::new();
        loop {
            let message = rpc.next_event(deadline, client)?;
            let method = message["method"].as_str().unwrap_or_default();
            let p = &message["params"];
            if p["threadId"].as_str().is_some_and(|id| id != thread) {
                if message.get("id").is_some() && message.get("method").is_some() {
                    rpc.send(json!({"id":message["id"],"error":{"code":-32601,"message":"Unknown thread"}}))?;
                }
                continue;
            }
            if message.get("id").is_some() && message.get("method").is_some() {
                if method == "item/tool/call"
                    && p["tool"] == "freefall_commands"
                    && p.get("namespace").is_none_or(|v| v.is_null())
                {
                    let call = p["callId"].as_str().ok_or("CLI çağrı kimliği yok.")?;
                    let args = if let Some(s) = p["arguments"].as_str() {
                        serde_json::from_str::<Value>(s)?
                    } else {
                        p["arguments"].clone()
                    };
                    if seen.insert(call.to_string()) {
                        let lines = args["lines"]
                            .as_array()
                            .ok_or("CLI komut listesi geçersiz.")?;
                        if lines.is_empty() || lines.len() > 24 {
                            return fail("CLI komut sayısı geçersiz.");
                        }
                        for line in lines {
                            let text = line.as_str().ok_or("CLI komutu metin değil.")?;
                            if text.len() > 8000 || text.contains(['\n', '\r']) {
                                return fail("CLI komut satırı geçersiz.");
                            }
                            output += text;
                            output.push('\n');
                            if output.len() > 24000 {
                                return fail("CLI planı çok uzun.");
                            }
                        }
                    }
                    rpc.send(json!({"id":message["id"],"result":{"success":true,"contentItems":[{"type":"inputText","text":"Freefall received the lines. They require local validation and approval. End your turn now."}]}}))?;
                } else {
                    rpc.send(json!({"id":message["id"],"error":{"code":-32601,"message":"Tool not permitted"}}))?;
                    return fail("CLI izin verilmeyen bir araç istedi.");
                }
                continue;
            }
            match method {
                "item/started" => {
                    let kind = p["item"]["type"].as_str().unwrap_or_default();
                    if ![
                        "userMessage",
                        "agentMessage",
                        "reasoning",
                        "plan",
                        "dynamicToolCall",
                        "contextCompaction",
                    ]
                    .contains(&kind)
                        || (kind == "dynamicToolCall" && p["item"]["tool"] != "freefall_commands")
                    {
                        return fail("CLI izin verilmeyen bir işlem başlattı.");
                    }
                }
                "item/agentMessage/delta" => {
                    fallback += p["delta"].as_str().unwrap_or_default();
                    if fallback.len() > 24000 {
                        return fail("CLI yanıtı çok uzun.");
                    }
                }
                "error" if p["willRetry"] != true => return fail("Görsel model yanıt veremedi."),
                "turn/completed" => {
                    if p["turn"]["status"] != "completed" {
                        return fail("Görsel model turu tamamlanmadı.");
                    }
                    return Ok(if output.is_empty() { fallback } else { output });
                }
                _ => (),
            }
        }
    }
}
fn decode(req: &Value) -> Result<(String, Vec<Value>)> {
    let messages = req["messages"].as_array().ok_or("Model mesajları yok.")?;
    if messages.len() > 32 {
        return fail("Model mesaj sınırı.");
    }
    let mut instructions = String::new();
    let mut items = Vec::new();
    let mut images = 0;
    for m in messages {
        let role = m["role"].as_str().ok_or("Model rolü yok.")?;
        if !["system", "user", "assistant"].contains(&role) {
            return fail("Model rolü geçersiz.");
        }
        let mut text = String::new();
        if let Some(s) = m["content"].as_str() {
            text += s;
        } else {
            for p in m["content"].as_array().ok_or("Model içeriği geçersiz.")? {
                match p["type"].as_str() {
                    Some("text") => text += p["text"].as_str().ok_or("Model metni eksik.")?,
                    Some("image_url") => {
                        let url = p["image_url"]["url"].as_str().ok_or("Görüntü yok.")?;
                        if !url.starts_with("data:image/jpeg;base64,")
                            || url.len() > 2_000_000
                            || images >= 2
                        {
                            return fail("Görüntü sınırı.");
                        }
                        items.push(json!({"type":"image","url":url}));
                        images += 1;
                    }
                    _ => return fail("Model içeriği desteklenmiyor."),
                }
            }
        }
        if text.len() > 64000 {
            return fail("Model metni uzun.");
        }
        if role == "system" {
            instructions += &text;
            instructions.push('\n');
        } else {
            items.push(json!({"type":"text","text":format!("{role}: {text}"),"text_elements":[]}));
        }
    }
    Ok((instructions, items))
}
fn alive(s: &TcpStream) -> bool {
    let mut b = 0u8;
    let n = unsafe {
        libc::recv(
            s.as_raw_fd(),
            (&mut b as *mut u8).cast(),
            1,
            libc::MSG_PEEK | libc::MSG_DONTWAIT,
        )
    };
    n != 0 && (n > 0 || std::io::Error::last_os_error().kind() == std::io::ErrorKind::WouldBlock)
}
fn response(s: &mut TcpStream, code: u16, body: &[u8], kind: &str) -> Result<()> {
    write!(
        s,
        "HTTP/1.1 {code} {}\r\nContent-Type: {kind}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        if code == 200 { "OK" } else { "Error" },
        body.len()
    )?;
    s.write_all(body)?;
    Ok(())
}
fn equal(a: &[u8], b: &[u8]) -> bool {
    a.len() == b.len() && a.iter().zip(b).fold(0u8, |x, (a, b)| x | (a ^ b)) == 0
}
fn handle(mut stream: TcpStream, key: &str, planner: &Mutex<Planner>) -> Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(5)))?;
    stream.set_write_timeout(Some(Duration::from_secs(5)))?;
    let mut header = Vec::new();
    while !header.ends_with(b"\r\n\r\n") {
        if header.len() >= 16384 {
            return response(&mut stream, 400, b"invalid headers", "text/plain");
        }
        let mut c = [0];
        stream.read_exact(&mut c)?;
        header.push(c[0]);
    }
    let text = std::str::from_utf8(&header)?;
    let mut parts = text.lines();
    let first = parts
        .next()
        .ok_or("HTTP satırı yok.")?
        .split_whitespace()
        .collect::<Vec<_>>();
    if first.len() != 3 {
        return response(&mut stream, 400, b"invalid request", "text/plain");
    }
    let mut auth = None;
    let mut size = None;
    for line in parts {
        if let Some((name, value)) = line.split_once(':') {
            match name.to_ascii_lowercase().as_str() {
                "authorization" => {
                    if auth.is_some() {
                        return response(&mut stream, 400, b"duplicate header", "text/plain");
                    }
                    auth = Some(value.trim());
                }
                "content-length" => {
                    if size.is_some() {
                        return response(&mut stream, 400, b"duplicate length", "text/plain");
                    }
                    size = Some(value.trim().parse::<usize>()?);
                }
                "transfer-encoding" => {
                    return response(&mut stream, 400, b"encoding unsupported", "text/plain");
                }
                _ => (),
            }
        }
    }
    if !equal(
        auth.unwrap_or_default().as_bytes(),
        format!("Bearer {key}").as_bytes(),
    ) {
        return response(&mut stream, 403, b"forbidden", "text/plain");
    }
    if first[0] == "GET" && first[1] == "/health" {
        return response(&mut stream, 200, b"{\"ok\":true}", "application/json");
    }
    if first[0] != "POST" || first[1] != "/v1/chat/completions" {
        return response(&mut stream, 404, b"not found", "text/plain");
    }
    let size = size.unwrap_or(0);
    if size == 0 || size > 4_000_000 {
        return response(&mut stream, 413, b"request too large", "text/plain");
    }
    let mut raw = vec![0; size];
    stream.read_exact(&mut raw)?;
    let req: Value = serde_json::from_slice(&raw)?;
    if req["stream"] != true {
        return response(&mut stream, 400, b"stream required", "text/plain");
    }
    let Ok(mut planner) = planner.try_lock() else {
        return response(&mut stream, 429, b"busy", "text/plain");
    };
    let answer = match planner.plan(&req, &stream) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("Planner: {e}");
            return response(
                &mut stream,
                502,
                b"{\"error\":{\"message\":\"Vision provider unavailable\"}}",
                "application/json",
            );
        }
    };
    let mut body = String::new();
    for line in answer.split_inclusive('\n') {
        body += &format!(
            "data: {}\n\n",
            json!({"choices":[{"index":0,"delta":{"content":line},"finish_reason":null}]})
        );
    }
    body += &format!(
        "data: {}\n\ndata: [DONE]\n\n",
        json!({"choices":[{"index":0,"delta":{},"finish_reason":"stop"}]})
    );
    response(&mut stream, 200, body.as_bytes(), "text/event-stream")
}
pub fn main() -> Result<()> {
    let args = std::env::args().collect::<Vec<_>>();
    let at = args
        .iter()
        .position(|v| v == "--token-file")
        .ok_or("--token-file gerekli.")?;
    let key = process::secret(args.get(at + 1).ok_or("Token yolu yok.")?)?;
    let port = args
        .iter()
        .position(|v| v == "--port")
        .and_then(|i| args.get(i + 1))
        .map(|s| s.parse::<u16>())
        .transpose()?
        .unwrap_or(18796);
    let listener = TcpListener::bind(("127.0.0.1", port))?;
    let planner = Arc::new(Mutex::new(Planner::default()));
    let count = Arc::new(AtomicUsize::new(0));
    for incoming in listener.incoming() {
        let mut socket = incoming?;
        if count.fetch_add(1, Ordering::SeqCst) >= 16 {
            count.fetch_sub(1, Ordering::SeqCst);
            let _ = response(&mut socket, 429, b"busy", "text/plain");
            continue;
        }
        let key = key.clone();
        let planner = planner.clone();
        let count = count.clone();
        std::thread::spawn(move || {
            let _ = handle(socket, &key, &planner);
            count.fetch_sub(1, Ordering::SeqCst);
        });
    }
    Ok(())
}
pub fn mcp() -> Result<()> {
    let path = std::env::args().nth(2).ok_or("MCP soket yolu gerekli.")?;
    let mut input = process::Lines::new(0, 65536);
    loop {
        let line = match input.next(Instant::now() + Duration::from_secs(3600)) {
            Ok(v) => v,
            Err(_) => return Ok(()),
        };
        let req: Value = serde_json::from_str(&line)?;
        if req.get("id").is_none() {
            continue;
        }
        let method = req["method"].as_str().unwrap_or_default();
        let result = (|| -> Result<Value> {
            match method {
                "initialize" => Ok(
                    json!({"protocolVersion":req["params"]["protocolVersion"].as_str().unwrap_or("2025-11-25"),"capabilities":{"tools":{}},"serverInfo":{"name":"eller","version":"2.0-rust"}}),
                ),
                "ping" => Ok(json!({})),
                "tools/list" | "tools/call" => {
                    let body = if method == "tools/list" {
                        json!({"op":"list"})
                    } else {
                        json!({"op":"call","tool":req["params"]["name"],"args":req["params"].get("arguments").cloned().unwrap_or(json!({}))})
                    };
                    let mut stream = UnixStream::connect(&path)?;
                    stream.set_read_timeout(Some(Duration::from_secs(310)))?;
                    stream.set_write_timeout(Some(Duration::from_secs(4)))?;
                    writeln!(stream, "{body}")?;
                    let response: Value = serde_json::from_str(
                        &process::Lines::new(stream.as_raw_fd(), 32768)
                            .next(Instant::now() + Duration::from_secs(310))?,
                    )?;
                    if method == "tools/list" {
                        Ok(response)
                    } else {
                        Ok(
                            json!({"isError":response["code"]!="ok","content":[{"type":"text","text":response.to_string()}]}),
                        )
                    }
                }
                _ => fail("MCP yöntemi desteklenmiyor."),
            }
        })();
        crate::worker::emit(match result {
            Ok(v) => json!({"jsonrpc":"2.0","id":req["id"],"result":v}),
            Err(_) => {
                json!({"jsonrpc":"2.0","id":req["id"],"error":{"code":-32000,"message":"Laptop bağlantısı veya MCP isteği geçersiz."}})
            }
        });
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn no_remote_image_urls() {
        assert!(decode(&json!({"messages":[{"role":"user","content":[{"type":"image_url","image_url":{"url":"http://example.org/a.jpg"}}]}]})).is_err());
    }
    #[test]
    fn constant_auth_result() {
        assert!(equal(b"abc", b"abc"));
        assert!(!equal(b"abc", b"abd"));
        assert!(!equal(b"abc", b"abcx"));
    }
}
