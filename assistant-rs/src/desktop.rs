pub use crate::backend::Frame;
use crate::{Result, fail, lines::Line, process};
use image::imageops::FilterType;
use serde_json::{Value, json};
use std::{io::Cursor, time::Instant};
pub fn ipc(kind: &str) -> Result<Value> {
    Ok(serde_json::from_slice(&process::capture(
        &["swaymsg", "-r", "-t", kind],
        4,
        8 * 1024 * 1024,
    )?)?)
}
pub fn command(text: &str) -> Result<()> {
    let values: Value =
        serde_json::from_slice(&process::capture(&["swaymsg", "-r", text], 4, 65536)?)?;
    if !values
        .as_array()
        .is_some_and(|a| !a.is_empty() && a.iter().all(|v| v["success"] == true))
    {
        return fail("Sway işlemi reddetti.");
    }
    Ok(())
}
pub fn doctor() -> Result<()> {
    if std::env::var_os("SWAYSOCK").is_none() || std::env::var_os("WAYLAND_DISPLAY").is_none() {
        return fail("Asistan laptopun Sway oturumunda çalıştırılmalı.");
    }
    ipc("get_version")?;
    Ok(())
}
pub fn focused_workspace() -> Result<String> {
    focused_workspace_until(Instant::now() + std::time::Duration::from_secs(4))
}
pub fn focused_workspace_until(deadline: Instant) -> Result<String> {
    // Share workspace parsing while allowing transition polling a total time budget.
    let out = process::run(
        std::process::Command::new("swaymsg").args(["-r", "-t", "get_workspaces"]),
        None,
        deadline,
        8 * 1024 * 1024,
        false,
        false,
    )?;
    if out.code != 0 {
        return fail(&format!("swaymsg başarısız ({}).", out.code));
    }
    serde_json::from_slice::<Value>(&out.bytes)?
        .as_array()
        .and_then(|a| a.iter().find(|w| w["focused"] == true))
        .and_then(|v| v["name"].as_str())
        .map(str::to_string)
        .ok_or_else(|| "Etkin masaüstü bulunamadı.".into())
}
pub fn focus() -> Result<Value> {
    fn find(n: &Value) -> Option<Value> {
        if n["focused"] == true && (n["app_id"].is_string() || n["window"].is_number()) {
            return Some(
                json!({"id":n["id"],"pid":n["pid"],"app_id":n["app_id"],"name":n["name"],"class":n["window_properties"]["class"]}),
            );
        }
        for key in ["nodes", "floating_nodes"] {
            for c in n[key].as_array().into_iter().flatten() {
                if let Some(v) = find(c) {
                    return Some(v);
                }
            }
        }
        None
    }
    Ok(find(&ipc("get_tree")?).unwrap_or(Value::Null))
}
pub fn identity(v: &Value) -> Value {
    json!([v["id"], v["pid"], v["app_id"]])
}
fn output(name: &str) -> Result<Value> {
    let values = ipc("get_outputs")?;
    let active = values
        .as_array()
        .ok_or("Ekran listesi geçersiz.")?
        .iter()
        .filter(|o| o["active"] == true)
        .collect::<Vec<_>>();
    let wanted = if name.is_empty() {
        ipc("get_workspaces")?
            .as_array()
            .and_then(|a| a.iter().find(|v| v["focused"] == true))
            .and_then(|v| v["output"].as_str())
            .unwrap_or_default()
            .to_string()
    } else {
        name.into()
    };
    let chosen = active
        .iter()
        .filter(|v| v["name"] == wanted)
        .collect::<Vec<_>>();
    if chosen.len() == 1 {
        return Ok((**chosen[0]).clone());
    }
    if name.is_empty() && active.len() == 1 {
        return Ok(active[0].clone());
    }
    fail("Yakalanacak ekran belirlenemedi.")
}
fn geometry(o: &Value) -> Value {
    json!([o["name"], o["rect"], o["scale"], o["transform"]])
}
pub fn capture(name: &str) -> Result<Frame> {
    let info = output(name)?;
    let label = info["name"].as_str().ok_or("Ekran adı eksik.")?;
    let raw = process::capture(
        &["grim", "-o", label, "-t", "png", "-"],
        8,
        64 * 1024 * 1024,
    )?;
    let mut reader = image::ImageReader::new(Cursor::new(raw)).with_guessed_format()?;
    let mut limits = image::Limits::default();
    limits.max_image_width = Some(16384);
    limits.max_image_height = Some(16384);
    limits.max_alloc = Some(256 * 1024 * 1024);
    reader.limits(limits);
    let mut image = reader.decode()?;
    if image.width() > 16384
        || image.height() > 16384
        || u64::from(image.width()) * u64::from(image.height()) > 32_000_000
    {
        return fail("Ekran görüntüsü çok büyük.");
    }
    if image.width() > 1280 || image.height() > 1280 {
        image = image.resize(1280, 1280, FilterType::Triangle);
    }
    let rgb = image.to_rgb8();
    let mut jpeg = Vec::new();
    image::codecs::jpeg::JpegEncoder::new_with_quality(&mut jpeg, 75).encode_image(&rgb)?;
    Ok(Frame {
        rgb,
        jpeg,
        geometry: geometry(&info),
        output: label.into(),
    })
}
/// True when at least a few pixels changed noticeably between two frames of the same size.
pub fn visibly_changed(a: &Frame, b: &Frame) -> bool {
    if a.rgb.dimensions() != b.rgb.dimensions() {
        return true;
    }
    let changed = a
        .rgb
        .pixels()
        .zip(b.rgb.pixels())
        .filter(|(p, q)| (0..3).map(|c| u32::from(p[c].abs_diff(q[c]))).sum::<u32>() > 48)
        .count();
    changed >= 40
}
pub fn same_target(a: &Frame, b: &Frame, line: &Line) -> bool {
    if a.geometry != b.geometry || a.rgb.dimensions() != b.rgb.dimensions() {
        return false;
    }
    let diff = |left: u32, top: u32, right: u32, bottom: u32| {
        let mut sums = [0u64; 3];
        let mut count = 0;
        for y in top..bottom {
            for x in left..right {
                let p = a.rgb.get_pixel(x, y);
                let q = b.rgb.get_pixel(x, y);
                for c in 0..3 {
                    sums[c] += u64::from(p[c].abs_diff(q[c]));
                }
                count += 1;
            }
        }
        count > 0 && sums.iter().all(|s| *s <= count * 2)
    };
    if !diff(0, 0, a.width(), a.height()) {
        return false;
    }
    let mut points = Vec::new();
    if let Some(p) = line.point() {
        points.push(p);
    }
    if let Line::Drag { x2, y2, .. } = line {
        points.push((*x2, *y2));
    }
    points.iter().all(|(x, y)| {
        diff(
            (*x - 24).max(0) as u32,
            (*y - 24).max(0) as u32,
            (*x + 25).min(i64::from(a.width())) as u32,
            (*y + 25).min(i64::from(a.height())) as u32,
        )
    })
}
pub fn bounds(line: &Line, w: u32, h: u32) -> Result<()> {
    for p in [
        line.point(),
        if let Line::Drag { x2, y2, .. } = line {
            Some((*x2, *y2))
        } else {
            None
        },
    ]
    .into_iter()
    .flatten()
    {
        if p.0 < 0 || p.1 < 0 || p.0 >= i64::from(w) || p.1 >= i64::from(h) {
            return fail("Koordinat ekranın dışında.");
        }
    }
    Ok(())
}
/// Returns true when the guest daemon acknowledged input (for content-free audit).
pub fn execute(line: &Line, frame: &Frame, deadline: Instant) -> Result<bool> {
    if geometry(&output(&frame.output)?) != frame.geometry {
        return fail("Ekran düzeni değişti.");
    }
    bounds(line, frame.width(), frame.height())?;
    process::check(deadline)?;
    let cmd = guest_command(line, frame);
    // The workspace selects the input route AND the coordinate mapping. A failed lookup
    // used to read as "" (host route), so a transient swaymsg error while Windows was
    // focused could send guest input through the host pointer. Resolve it once, fail
    // closed before dispatch, and reuse the same answer for the legacy mapping.
    let workspace = focused_workspace_until(
        deadline.min(Instant::now() + std::time::Duration::from_secs(4)),
    )
    .map_err(|e| format!("Etkin masaüstü belirlenemedi; girdi gönderilmedi ({e})."))?;
    if workspace == "windows" {
        keyboard_output(frame)?;
    }
    execute_route(&workspace, cmd.as_deref(), |cmd| crate::uia::guest_input(cmd, deadline), || {
        process::check(deadline)?;
        execute_legacy(line, frame, deadline, &workspace)
    })
}

fn execute_route(
    workspace: &str,
    cmd: Option<&str>,
    send: impl FnOnce(&str) -> bool,
    legacy: impl FnOnce() -> Result<()>,
) -> Result<bool> {
    if workspace == "windows" && let Some(cmd) = cmd {
        return if send(cmd) { Ok(true) } else {
            fail("Konuk girdi sonucu belirsiz veya reddedildi; aynı girdi yeniden gönderilmedi. Sonuç doğrulanamadı.")
        };
    }
    legacy()?;
    Ok(false)
}

fn guest_command(line: &Line, frame: &Frame) -> Option<String> {
    let cmd = match line {
        Line::Click {
            x,
            y,
            button: crate::lines::Button::Left,
            count: 1,
        }
        | Line::Double { x, y } => {
            let (x, y) = crate::uia::guest_point(*x, *y, frame)?;
            let op = if matches!(line, Line::Double { .. }) {
                "dclick"
            } else {
                "click"
            };
            return Some(format!("{op} {x} {y}"));
        }
        Line::Type { text } => {
            if text.is_empty() || text.chars().count() > crate::lines::MAX_TYPE_CHARS
                || text.chars().any(|c| c.is_control() && !matches!(c, '\r' | '\n' | '\t')) { return None; }
            return Some(format!("text {text}"));
        },
        Line::Press { keys } => sendkeys_press(keys)?,
        _ => return None,
    };
    // Host limit applies to the escaped payload, including SendKeys tokens.
    (!cmd.is_empty() && cmd.chars().count() <= 200).then(|| format!("keys {cmd}"))
}

pub(crate) fn sendkeys_press(keys: &[String]) -> Option<String> {
    let (key, modifiers) = keys.split_last()?;
    let mut out = String::new();
    for modifier in modifiers {
        out.push(match modifier.to_ascii_lowercase().as_str() {
            "ctrl" | "control" => '^',
            "alt" | "option" => '%',
            "shift" => '+',
            _ => return None,
        });
    }
    let lower = key.to_ascii_lowercase();
    let named = match lower.as_str() {
        "return" | "enter" => "ENTER",
        "tab" => "TAB",
        "escape" | "esc" => "ESC",
        "backspace" => "BACKSPACE",
        "delete" => "DELETE",
        "insert" => "INSERT",
        "home" => "HOME",
        "end" => "END",
        "left" => "LEFT",
        "right" => "RIGHT",
        "up" => "UP",
        "down" => "DOWN",
        "pageup" | "page_up" => "PGUP",
        "pagedown" | "page_down" => "PGDN",
        "space" => {
            out.push(' ');
            return Some(out);
        }
        _ => "",
    };
    if !named.is_empty() {
        out.push_str(&format!("{{{named}}}"));
    } else if lower
        .strip_prefix('f')
        .and_then(|n| n.parse::<u8>().ok())
        .is_some_and(|n| (1..=16).contains(&n))
    {
        out.push_str(&format!("{{{}}}", lower.to_ascii_uppercase()));
    } else if key.len() == 1 && key.chars().all(|c| c.is_ascii_alphanumeric()) {
        out.push_str(key);
    } else {
        return None;
    }
    Some(out)
}

fn execute_legacy(line: &Line, frame: &Frame, deadline: Instant, workspace: &str) -> Result<()> {
    if geometry(&output(&frame.output)?) != frame.geometry {
        return fail("Ekran düzeni değişti.");
    }
    match line {
        Line::Move { .. }
        | Line::Click { .. }
        | Line::Double { .. }
        | Line::Drag { .. }
        | Line::Scroll { .. } => crate::input::pointer(line, frame, guest(workspace)),
        Line::Press { keys } => {
            keyboard_output(frame)?;
            crate::input::keyboard_with(keys, guest(workspace).is_some())
        }
        Line::Type { text } => {
            keyboard_output(frame)?;
            if guest(workspace).is_some() {
                // wtype'ın sentetik haritası Looking Glass'ta yanlış tarama koduna çevrilir:
                // konukta her karakter fiziksel tuş koduyla yazılır.
                return type_guest(text, deadline);
            }
            let out = process::capture(
                &["wtype", "-k", "Shift_L", "-s", "250", "--", text],
                10,
                1024,
            )?;
            drop(out);
            Ok(())
        }
        Line::Wait { ms } => {
            let end =
                deadline.min(Instant::now() + std::time::Duration::from_millis((*ms).min(2000)));
            while Instant::now() < end {
                process::check(deadline)?;
                std::thread::sleep(std::time::Duration::from_millis(10));
            }
            Ok(())
        }
        Line::Open { target } => open(target),
        _ => fail("Bu ekran komutu desteklenmiyor."),
    }
}
/// Konuk: ekranı tam gösteren Looking Glass çalışma alanı. Yalnız bilinen konuklar.
/// The workspace comes from the single lookup in [`execute`], never a second query.
fn guest(workspace: &str) -> Option<crate::input::Guest> {
    match workspace {
        "windows" => Some(crate::input::Guest {
            w: 1536.0,
            h: 960.0,
            gain: 1.3275,
            relative: true,
        }),
        "zorin" => Some(crate::input::Guest {
            w: 0.0,
            h: 0.0,
            gain: 1.0,
            relative: false,
        }),
        _ => None,
    }
}
fn type_guest(text: &str, deadline: Instant) -> Result<()> {
    if !text.is_ascii() {
        return fail("Konuk içinde yalnız ASCII metin yazılabilir.");
    }
    for c in text.chars() {
        // ~150 ms per key: a long text must still stop on the stop file / deadline.
        process::check(deadline)?;
        let name = match c {
            ' ' => "space",
            '\n' => "return",
            '\t' => "tab",
            '!' => "exclam",
            '@' => "at",
            '#' => "numbersign",
            '$' => "dollar",
            '%' => "percent",
            '^' => "asciicircum",
            '&' => "ampersand",
            '*' => "asterisk",
            '(' => "parenleft",
            ')' => "parenright",
            '-' => "minus",
            '_' => "underscore",
            '=' => "equal",
            '+' => "plus",
            '[' => "bracketleft",
            ']' => "bracketright",
            '{' => "braceleft",
            '}' => "braceright",
            ';' => "semicolon",
            ':' => "colon",
            '\'' => "apostrophe",
            '"' => "quotedbl",
            ',' => "comma",
            '.' => "period",
            '/' => "slash",
            '?' => "question",
            '<' => "less",
            '>' => "greater",
            '\\' => "backslash",
            '|' => "bar",
            '`' => "grave",
            '~' => "asciitilde",
            _ => "",
        };
        let key = if name.is_empty() {
            c.to_string()
        } else {
            name.to_string()
        };
        crate::input::keyboard_with(&[key], true)?;
    }
    Ok(())
}
fn keyboard_output(frame: &Frame) -> Result<()> {
    let ws = ipc("get_workspaces")?;
    if ws
        .as_array()
        .and_then(|a| a.iter().find(|v| v["focused"] == true))
        .map(|v| v["output"].as_str())
        != Some(Some(frame.output.as_str()))
    {
        return fail("Klavye odağı yakalanan ekranın dışında.");
    }
    Ok(())
}
fn open(target: &str) -> Result<()> {
    let app = match target.to_lowercase().as_str() {
        "brave" | "browser" | "tarayıcı" => Some("/usr/bin/brave-browser"),
        "terminal" | "alacritty" => Some("/usr/bin/alacritty"),
        _ => None,
    };
    let mut args = Vec::new();
    if let Some(exe) = app {
        args.push(exe.to_string());
    } else if target.starts_with("https://")
        && !target.chars().any(|c| c.is_control() || c.is_whitespace())
        && !target[8..].contains('@')
    {
        args.extend(["/usr/bin/xdg-open".into(), target.into()]);
    } else {
        return fail("Uygulama veya HTTPS adresi desteklenmiyor.");
    }
    let _ = process::capture(&["/usr/lib/corridor/host-desktop", "open-app"], 4, 1024)?;
    let argv = args
        .iter()
        .map(|s| shell_quote(s))
        .collect::<Vec<_>>()
        .join(" ");
    command(&format!("exec {argv}"))
}
fn shell_quote(s: &str) -> String {
    format!("'{}'", s.replace('\'', "'\\''"))
}
#[cfg(test)]
mod tests {
    use super::*;
    fn frame() -> Frame {
        Frame {
            rgb: image::RgbImage::new(1280, 800),
            jpeg: vec![],
            geometry: Value::Null,
            output: String::new(),
        }
    }
    #[test]
    fn guest_coordinates_use_guest_pixels_and_floor() {
        let f = frame();
        assert_eq!(crate::uia::guest_point(622, 640, &f), Some((933, 960)));
        assert_eq!(crate::uia::guest_point(1, 1, &f), Some((1, 1)));
        assert_eq!(crate::uia::guest_point(1279, 799, &f), Some((1918, 1198)));
        for (x, y) in [(-1, 0), (0, -1), (1280, 0), (0, 800)] {
            assert_eq!(crate::uia::guest_point(x, y, &f), None);
        }
        let mut empty = frame();
        empty.rgb = image::RgbImage::new(0, 0);
        assert_eq!(crate::uia::guest_point(0, 0, &empty), None);
        for (raw, expected) in [
            ("click 622 640", "click 933 960"),
            ("double 622 640", "dclick 933 960"),
        ] {
            assert_eq!(
                guest_command(&crate::lines::parse(raw).unwrap(), &f).as_deref(),
                Some(expected)
            );
        }
    }
    #[test]
    fn unicode_text_is_literal_and_press_keeps_the_complete_chord() {
        let text = "İıŞşĞğÜüÖöÇç {}+^%~()[]\r\nikinci\t😀  ";
        assert_eq!(guest_command(&Line::Type { text: text.into() }, &frame()), Some(format!("text {text}")));
        for text in ["\0", "\u{85}", "\u{7f}"] {
            assert!(guest_command(&Line::Type { text: text.into() }, &frame()).is_none());
        }
        for (keys, expected) in [
            (vec!["Return"], "{ENTER}"),
            (vec!["Tab"], "{TAB}"),
            (vec!["Escape"], "{ESC}"),
            (vec!["ctrl", "a"], "^a"),
            (vec!["Control", "Shift", "End"], "^+{END}"),
            (vec!["alt", "F4"], "%{F4}"),
        ] {
            assert_eq!(
                sendkeys_press(&keys.into_iter().map(str::to_owned).collect::<Vec<_>>()).as_deref(),
                Some(expected)
            );
        }
        for keys in [vec![], vec!["win", "a"], vec!["unknown"], vec!["ctrl"]] {
            assert!(
                sendkeys_press(&keys.into_iter().map(str::to_owned).collect::<Vec<_>>()).is_none()
            );
        }
    }
    #[test]
    fn unsupported_or_oversized_input_keeps_legacy_route() {
        for raw in [
            "move 1 2",
            "drag 1 2 3 4",
            "scroll 1 2 0 1",
            "click 1 2 right",
            "click 1 2 left x2",
            "press unknown",
        ] {
            assert!(
                guest_command(&crate::lines::parse(raw).unwrap(), &frame()).is_none(),
                "{raw}"
            );
        }
        for text in ["x".repeat(2001), String::new()] {
            assert!(guest_command(&Line::Type { text }, &frame()).is_none());
        }
        assert!(
            guest_command(
                &Line::Type {
                    text: "x".repeat(200)
                },
                &frame()
            )
            .is_some()
        );
    }
    #[test]
    fn guest_ack_failure_never_dispatches_legacy() {
        use std::cell::Cell;
        for (workspace, cmd, ack, sends, fallbacks) in [
            ("windows", Some("click 1 2"), true, 1, 0),
            ("windows", Some("click 1 2"), false, 1, 0),
            ("windows", None, true, 0, 1),
            ("zorin", Some("keys a"), true, 0, 1),
            ("home", Some("keys a"), false, 0, 1),
        ] {
            let sent = Cell::new(0);
            let old = Cell::new(0);
            let guest = execute_route(
                workspace,
                cmd,
                |_| {
                    sent.set(sent.get() + 1);
                    ack
                },
                || {
                    old.set(old.get() + 1);
                    Ok(())
                },
            );
            assert_eq!((sent.get(), old.get()), (sends, fallbacks));
            if workspace == "windows" && cmd.is_some() && !ack {
                assert!(guest.is_err());
            } else {
                assert_eq!(guest.unwrap(), fallbacks == 0);
            }
        }
        assert!(
            execute_route(
                "windows",
                Some("keys a"),
                |_| false,
                || crate::fail("legacy failure")
            )
            .is_err()
        );
    }
    #[test]
    fn no_coordinate_escape() {
        for raw in ["click -1 0", "click 100 0", "drag 0 0 10 100"] {
            let l = crate::lines::parse(raw).unwrap();
            assert!(bounds(&l, 100, 100).is_err());
        }
    }
    #[test]
    fn text_never_becomes_shell() {
        assert_eq!(shell_quote("a';x"), "'a'\\'';x'");
    }
}
#[cfg(test)]
mod change_tests {
    use super::*;
    fn frame(v: u8) -> Frame {
        Frame { rgb: image::RgbImage::from_pixel(20, 20, image::Rgb([v, v, v])), jpeg: vec![], geometry: serde_json::json!({}), output: String::new() }
    }
    #[test]
    fn detects_visible_change() {
        assert!(!visibly_changed(&frame(10), &frame(10)));
        assert!(!visibly_changed(&frame(10), &frame(12)));
        assert!(visibly_changed(&frame(10), &frame(200)));
    }
}
