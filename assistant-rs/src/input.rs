use crate::{
    Result,
    desktop::Frame,
    fail,
    lines::{Button, Line},
};
use std::{
    collections::HashMap,
    ffi::{CStr, CString, c_void},
    io::Write,
    os::fd::{AsFd, FromRawFd},
    time::Duration,
};
use wayland_client::{
    Connection, Dispatch, QueueHandle, delegate_noop,
    protocol::{wl_output, wl_registry, wl_seat},
};
use wayland_protocols_misc::zwp_virtual_keyboard_v1::client::{
    zwp_virtual_keyboard_manager_v1::ZwpVirtualKeyboardManagerV1,
    zwp_virtual_keyboard_v1::ZwpVirtualKeyboardV1,
};
use wayland_protocols_wlr::virtual_pointer::v1::client::{
    zwlr_virtual_pointer_manager_v1::ZwlrVirtualPointerManagerV1,
    zwlr_virtual_pointer_v1::ZwlrVirtualPointerV1,
};
#[derive(Default)]
struct State {
    seat: Option<wl_seat::WlSeat>,
    pointer: Option<ZwlrVirtualPointerManagerV1>,
    keyboard: Option<ZwpVirtualKeyboardManagerV1>,
    outputs: HashMap<String, wl_output::WlOutput>,
}
impl Dispatch<wl_registry::WlRegistry, ()> for State {
    fn event(
        state: &mut Self,
        registry: &wl_registry::WlRegistry,
        event: wl_registry::Event,
        _: &(),
        _: &Connection,
        qh: &QueueHandle<Self>,
    ) {
        if let wl_registry::Event::Global {
            name,
            interface,
            version,
        } = event
        {
            match interface.as_str() {
                "wl_seat" if state.seat.is_none() => {
                    state.seat = Some(registry.bind(name, 1, qh, ()))
                }
                "wl_output" if version >= 4 => {
                    let _: wl_output::WlOutput = registry.bind(name, 4, qh, ());
                }
                "zwlr_virtual_pointer_manager_v1" if version >= 2 => {
                    state.pointer = Some(registry.bind(name, 2, qh, ()))
                }
                "zwp_virtual_keyboard_manager_v1" => {
                    state.keyboard = Some(registry.bind(name, 1, qh, ()))
                }
                _ => (),
            }
        }
    }
}
impl Dispatch<wl_output::WlOutput, ()> for State {
    fn event(
        state: &mut Self,
        output: &wl_output::WlOutput,
        event: wl_output::Event,
        _: &(),
        _: &Connection,
        _: &QueueHandle<Self>,
    ) {
        if let wl_output::Event::Name { name } = event {
            state.outputs.insert(name, output.clone());
        }
    }
}
delegate_noop!(State:ignore wl_seat::WlSeat);
delegate_noop!(State:ignore ZwlrVirtualPointerManagerV1);
delegate_noop!(State:ignore ZwlrVirtualPointerV1);
delegate_noop!(State:ignore ZwpVirtualKeyboardManagerV1);
delegate_noop!(State:ignore ZwpVirtualKeyboardV1);
fn connect() -> Result<(Connection, wayland_client::EventQueue<State>, State)> {
    let conn = Connection::connect_to_env()?;
    let mut queue = conn.new_event_queue();
    let qh = queue.handle();
    let _registry = conn.display().get_registry(&qh, ());
    let mut state = State::default();
    queue.roundtrip(&mut state)?;
    queue.roundtrip(&mut state)?;
    Ok((conn, queue, state))
}
fn stamp() -> u32 {
    let mut ts = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    unsafe {
        libc::clock_gettime(libc::CLOCK_MONOTONIC, &mut ts);
    }
    ((ts.tv_sec as u64 * 1000 + ts.tv_nsec as u64 / 1_000_000) & 0xffffffff) as u32
}
/// Looking Glass + virtio-mouse konuğu: mutlak olay iletilmez. İmleç (0,0)'a sıfırlanır,
/// sonra sabit kazançla göreli gidilir. Konukta işaretçi ivmesi KAPALI olmalıdır (ölçüm: 1.3275 px/birim).
#[derive(Clone, Copy)]
pub struct Guest {
    pub w: f64,
    pub h: f64,
    pub gain: f64,
    /// false: konukta mutlak imleç aygıtı var (virtio-tablet); yalnız klavye kuralları geçerli.
    pub relative: bool,
}
#[allow(clippy::too_many_arguments)] // Wayland handles + geometry; a struct would only rename them.
fn guest_goto(
    ptr: &ZwlrVirtualPointerV1,
    conn: &Connection,
    g: Guest,
    frame: &Frame,
    x: i64,
    y: i64,
    reset: bool,
    pos: &mut (f64, f64),
) {
    let rel = |dx: f64, dy: f64| {
        ptr.motion(stamp(), dx, dy);
        ptr.frame();
        let _ = conn.flush();
        std::thread::sleep(Duration::from_millis(4));
    };
    if reset {
        for _ in 0..(g.h / g.gain / 100.0) as i32 + 2 {
            rel(-100.0, -100.0);
        }
        for _ in 0..((g.w - g.h) / g.gain / 100.0) as i32 + 2 {
            rel(-100.0, 0.0);
        }
        *pos = (0.0, 0.0);
    }
    let ux = (x as f64 * g.w / frame.width() as f64 - pos.0) / g.gain;
    let uy = (y as f64 * g.h / frame.height() as f64 - pos.1) / g.gain;
    let steps = (ux.abs().max(uy.abs()) / 40.0) as i64 + 1;
    let (mut sx, mut sy) = (0i64, 0i64);
    for n in 1..=steps {
        let tx = (ux * n as f64 / steps as f64).round() as i64;
        let ty = (uy * n as f64 / steps as f64).round() as i64;
        rel((tx - sx) as f64, (ty - sy) as f64);
        sx = tx;
        sy = ty;
    }
    pos.0 += sx as f64 * g.gain;
    pos.1 += sy as f64 * g.gain;
    std::thread::sleep(Duration::from_millis(50));
}
pub fn pointer(line: &Line, frame: &Frame, guest: Option<Guest>) -> Result<()> {
    let (conn, mut queue, mut state) = connect()?;
    let seat = state.seat.as_ref().ok_or("Wayland koltuğu yok.")?;
    let output = state
        .outputs
        .get(&frame.output)
        .ok_or("Yakalanan wl_output bulunamadı.")?;
    let manager = state
        .pointer
        .as_ref()
        .ok_or("Sanal işaretçi protokolü yok.")?;
    let ptr =
        manager.create_virtual_pointer_with_output(Some(seat), Some(output), &queue.handle(), ());
    queue.roundtrip(&mut state)?;
    std::thread::sleep(Duration::from_millis(100));
    let pos = std::cell::Cell::new((0.0f64, 0.0f64));
    let first = std::cell::Cell::new(true);
    let guest = guest.filter(|g| g.relative);
    let motion = |x: i64, y: i64| {
        if let Some(g) = guest {
            let mut p = pos.get();
            // her komutta imleç konumu bilinmiyor: ilk harekette sıfırla, sürükleme içinde sıfırlama
            guest_goto(&ptr, &conn, g, frame, x, y, first.replace(false), &mut p);
            pos.set(p);
        } else {
            ptr.motion_absolute(stamp(), x as u32, y as u32, frame.width(), frame.height());
            ptr.frame();
        }
    };
    let button = |code: u32, down: bool| {
        ptr.button(
            stamp(),
            code,
            if down {
                wayland_client::protocol::wl_pointer::ButtonState::Pressed
            } else {
                wayland_client::protocol::wl_pointer::ButtonState::Released
            },
        );
        ptr.frame();
    };
    match *line {
        Line::Drag { x1, y1, x2, y2 } => {
            motion(x1, y1);
            queue.roundtrip(&mut state)?;
            button(272, true);
            queue.roundtrip(&mut state)?;
            for n in 1..=12 {
                motion(x1 + (x2 - x1) * n / 12, y1 + (y2 - y1) * n / 12);
                queue.roundtrip(&mut state)?;
                std::thread::sleep(Duration::from_millis(20));
            }
            button(272, false);
        }
        _ => {
            if let Some((x, y)) = line.point() {
                motion(x, y);
                queue.roundtrip(&mut state)?;
            }
            match line {
                Line::Click { .. } | Line::Double { .. } => {
                    let (b, count) = if let Line::Click {
                        button: b, count, ..
                    } = line
                    {
                        (*b, *count)
                    } else {
                        (Button::Left, 2)
                    };
                    let code = match b {
                        Button::Left => 272,
                        Button::Right => 273,
                        Button::Middle => 274,
                    };
                    for _ in 0..count {
                        button(code, true);
                        queue.roundtrip(&mut state)?;
                        std::thread::sleep(Duration::from_millis(40));
                        button(code, false);
                        queue.roundtrip(&mut state)?;
                        std::thread::sleep(Duration::from_millis(80));
                    }
                }
                Line::Scroll { dx, dy, .. } => {
                    ptr.axis_source(wayland_client::protocol::wl_pointer::AxisSource::Wheel);
                    if *dy != 0 {
                        ptr.axis(
                            stamp(),
                            wayland_client::protocol::wl_pointer::Axis::VerticalScroll,
                            (*dy).clamp(-800, 800) as f64,
                        );
                    }
                    if *dx != 0 {
                        ptr.axis(
                            stamp(),
                            wayland_client::protocol::wl_pointer::Axis::HorizontalScroll,
                            (*dx).clamp(-800, 800) as f64,
                        );
                    }
                    ptr.frame();
                }
                _ => (),
            }
        }
    }
    queue.roundtrip(&mut state)?;
    ptr.destroy();
    queue.roundtrip(&mut state)?;
    conn.flush()?;
    Ok(())
}
#[repr(C)]
struct Names {
    rules: *const i8,
    model: *const i8,
    layout: *const i8,
    variant: *const i8,
    options: *const i8,
}
#[allow(dead_code)] // Unused host helper kept for API parity with keyboard_with().
pub fn keyboard(keys: &[String]) -> Result<()> {
    keyboard_with(keys, false)
}
/// explicit=true (konuk): değiştiriciler ayrıca fiziksel tuş olayı olarak da gönderilir;
/// Looking Glass yalnız wl_keyboard.modifiers bilgisinden Shift/Ctrl üretmez.
pub fn keyboard_with(keys: &[String], explicit: bool) -> Result<()> {
    unsafe {
        let lib = libloading::Library::new("libxkbcommon.so.0")?;
        macro_rules! fun {
            ($name:literal,$ty:ty) => {
                *lib.get::<$ty>(concat!($name, "\0").as_bytes())?
            };
        }
        let ctx_new = fun!("xkb_context_new", unsafe extern "C" fn(u32) -> *mut c_void);
        let ctx_unref = fun!("xkb_context_unref", unsafe extern "C" fn(*mut c_void));
        let map_new = fun!(
            "xkb_keymap_new_from_names",
            unsafe extern "C" fn(*mut c_void, *const Names, u32) -> *mut c_void
        );
        let map_unref = fun!("xkb_keymap_unref", unsafe extern "C" fn(*mut c_void));
        let as_string = fun!(
            "xkb_keymap_get_as_string",
            unsafe extern "C" fn(*mut c_void, u32) -> *mut i8
        );
        let max_code = fun!(
            "xkb_keymap_max_keycode",
            unsafe extern "C" fn(*mut c_void) -> u32
        );
        let sym_from = fun!(
            "xkb_keysym_from_name",
            unsafe extern "C" fn(*const i8, u32) -> u32
        );
        let syms = fun!(
            "xkb_keymap_key_get_syms_by_level",
            unsafe extern "C" fn(*mut c_void, u32, u32, u32, *mut *const u32) -> i32
        );
        let mod_index = fun!(
            "xkb_keymap_mod_get_index",
            unsafe extern "C" fn(*mut c_void, *const i8) -> u32
        );
        let ctx = ctx_new(0);
        if ctx.is_null() {
            return fail("XKB bağlamı oluşturulamadı.");
        }
        let names = Names {
            rules: std::ptr::null(),
            model: std::ptr::null(),
            layout: c"us".as_ptr(),
            variant: std::ptr::null(),
            options: c"".as_ptr(),
        };
        let map = map_new(ctx, &names, 0);
        if map.is_null() {
            ctx_unref(ctx);
            return fail("XKB haritası yok.");
        }
        let result = (|| -> Result<()> {
            let raw = as_string(map, 1);
            if raw.is_null() {
                return fail("XKB haritası okunamadı.");
            }
            let bytes = CStr::from_ptr(raw).to_bytes_with_nul().to_vec();
            libc::free(raw.cast());
            let fd = libc::memfd_create(c"corridor-keymap".as_ptr(), libc::MFD_CLOEXEC);
            if fd < 0 {
                return Err(std::io::Error::last_os_error().into());
            }
            let mut file = std::fs::File::from_raw_fd(fd);
            file.write_all(&bytes)?;
            let mut mods = 0;
            let mut codes = Vec::new();
            let mut held: Vec<u32> = Vec::new();
            for key in keys {
                let modifier = match key.as_str() {
                    "control" | "ctrl" => Some("Control"),
                    "shift" => Some("Shift"),
                    "alt" | "option" => Some("Mod1"),
                    "cmd" | "super" | "win" => Some("Mod4"),
                    _ => None,
                };
                if let Some(name) = modifier {
                    let i = mod_index(map, CString::new(name)?.as_ptr());
                    if i >= 32 {
                        return fail("Değiştirici yok.");
                    }
                    mods |= 1 << i;
                    held.push(match name {
                        "Control" => 29,
                        "Shift" => 42,
                        "Mod1" => 56,
                        _ => 125,
                    });
                    continue;
                }
                let name = match key.as_str() {
                    "return" | "enter" => "Return",
                    "escape" | "esc" => "Escape",
                    "tab" => "Tab",
                    "delete" => "Delete",
                    "backspace" => "BackSpace",
                    "home" => "Home",
                    "end" => "End",
                    "left" => "Left",
                    "right" => "Right",
                    "up" => "Up",
                    "down" => "Down",
                    "pageup" => "Page_Up",
                    "pagedown" => "Page_Down",
                    k => k,
                };
                let sym = sym_from(CString::new(name)?.as_ptr(), 0);
                let mut found = None;
                for level in 0..2 {
                    // Ana blok + gezinme tuşları (evdev<=111: Home/End/oklar/PgUp/PgDn/Insert/Delete; ses/güç tuşları (evdev>=113) hariç); ISO ek tuşu (94) ve çokluortam tuşları hariç.
                    for code in (8..=max_code(map).min(119)).filter(|c| *c != 94) {
                        let mut values = std::ptr::null();
                        if syms(map, code, 0, level, &mut values) > 0 && sym != 0 && *values == sym
                        {
                            found = Some((code - 8, level));
                            break;
                        }
                    }
                    if found.is_some() {
                        break;
                    }
                }
                let (code, level) = found.ok_or("Kısayol tuşu bulunamadı.")?;
                if level == 1 {
                    let shift = mod_index(map, c"Shift".as_ptr());
                    if shift >= 32 {
                        return fail("Değiştirici yok.");
                    }
                    mods |= 1 << shift;
                    if !held.contains(&42) {
                        held.push(42);
                    }
                }
                codes.push(code);
            }
            let (conn, mut queue, mut state) = connect()?;
            let manager = state
                .keyboard
                .as_ref()
                .ok_or("Sanal klavye protokolü yok.")?;
            let seat = state.seat.as_ref().ok_or("Klavye koltuğu yok.")?;
            let keyboard = manager.create_virtual_keyboard(seat, &queue.handle(), ());
            keyboard.keymap(1, file.as_fd(), bytes.len() as u32);
            queue.roundtrip(&mut state)?;
            std::thread::sleep(Duration::from_millis(100));
            keyboard.modifiers(mods, 0, 0, 0);
            if explicit {
                for k in &held {
                    keyboard.key(stamp(), *k, 1);
                }
                conn.flush()?;
                std::thread::sleep(Duration::from_millis(15));
            }
            for code in codes {
                keyboard.key(stamp(), code, 1);
                conn.flush()?;
                std::thread::sleep(Duration::from_millis(12));
                keyboard.key(stamp(), code, 0);
                conn.flush()?;
                std::thread::sleep(Duration::from_millis(12));
            }
            if explicit {
                for k in held.iter().rev() {
                    keyboard.key(stamp(), *k, 0);
                }
                conn.flush()?;
                std::thread::sleep(Duration::from_millis(15));
            }
            queue.roundtrip(&mut state)?;
            keyboard.modifiers(0, 0, 0, 0);
            queue.roundtrip(&mut state)?;
            keyboard.destroy();
            queue.roundtrip(&mut state)?;
            conn.flush()?;
            Ok(())
        })();
        map_unref(map);
        ctx_unref(ctx);
        result
    }
}
