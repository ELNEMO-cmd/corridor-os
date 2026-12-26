mod backend;
mod confirm;
mod computer;
mod guest;
mod desktop;
mod input;
mod intent;
#[allow(dead_code)] // Pinned upstream Freefall parser, also used by compatibility tests.
mod lines;
mod process;
mod steps;
mod provider;
mod terminal;
mod uia;
mod vision;
mod worker;
pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
pub fn fail<T>(message: &str) -> Result<T> {
    Err(message.to_string().into())
}
fn act() -> Result<()> {
    // Elle deneme: corridor-assistant act "click 400 300" (koordinat: 1280 kenarlı küçültülmüş kare)
    let text = std::env::args().nth(2).ok_or("Komut yok.")?;
    let line = lines::parse(&text)?;
    if worker::dangerous(&line) {
        return fail("Bu metin ekran üzerinden çalıştırılamaz; terminal aracını kullanın.");
    }
    use backend::Backend;
    let _lock = process::lock()?;
    let mut backend = backend::Retained::desktop("")?;
    let frame = backend.observe()?;
    println!("kare {}x{}", frame.w, frame.h);
    backend.act(
        frame.state_id,
        backend::Action::Screen {
            line,
            deadline: std::time::Instant::now() + std::time::Duration::from_secs(30),
        },
    )?;
    Ok(())
}
fn main() {
    process::lifecycle();
    let mode = std::env::args().nth(1).unwrap_or_else(|| "worker".into());
    let result = match mode.as_str() {
        "worker" => worker::main(),
        "confirm" => confirm::main(),
        "stop" => process::stop(),
        "provider" => provider::main(),
        "mcp" => provider::mcp(),
        "corridor-computer-use" => computer::main(),
        "act" => act(),
        "version" => {
            println!("corridor-assistant {}", env!("CARGO_PKG_VERSION"));
            Ok(())
        }
        _ => fail("Bilinmeyen kip."),
    };
    if let Err(error) = result {
        if mode == "worker" {
            let msg = error.to_string();
            worker::emit(
                serde_json::json!({"event":"result","status":if msg=="Durduruldu."{"cancelled"}else{"error"},"message":msg}),
            );
        } else {
            eprintln!("{error}");
            std::process::exit(1);
        }
    }
}
