use crate::{Result, desktop, fail, process};
use serde_json::{Value, json};
use std::{
    ffi::{CString, c_void},
    time::{Duration, Instant},
};
type Quit = unsafe extern "C" fn(*mut c_void);
type Finish = unsafe extern "C" fn(*mut c_void, *mut c_void, *mut *mut c_void) -> i32;
struct State {
    loop_: *mut c_void,
    quit: Quit,
    finish: Finish,
    free_error: unsafe extern "C" fn(*mut c_void),
    approved: bool,
    workspace: Option<String>,
    attempts: u32,
}
unsafe extern "C" fn chosen(source: *mut c_void, result: *mut c_void, data: *mut c_void) {
    let state = unsafe { &mut *data.cast::<State>() };
    let mut error = std::ptr::null_mut();
    let choice = unsafe { (state.finish)(source, result, &mut error) };
    state.approved = error.is_null() && choice == 1;
    if !error.is_null() {
        unsafe { (state.free_error)(error) }
    }
    unsafe { (state.quit)(state.loop_) }
}
unsafe extern "C" fn focus(data: *mut c_void) -> i32 {
    let s = unsafe { &mut *data.cast::<State>() };
    s.attempts += 1;
    let result = (|| -> Result<bool> {
        fn ours(v: &Value, pid: u32) -> bool {
            v["pid"].as_u64() == Some(u64::from(pid))
                || ["nodes", "floating_nodes"]
                    .iter()
                    .any(|k| v[*k].as_array().into_iter().flatten().any(|n| ours(n, pid)))
        }
        if !ours(&desktop::ipc("get_tree")?, std::process::id()) {
            return Ok(false);
        }
        let pid = std::process::id();
        let ws = s.workspace.as_ref().ok_or("Masaüstü yok.")?;
        desktop::command(&format!(
            "[pid={pid}] move container to workspace {}; [pid={pid}] floating enable; [pid={pid}] focus",
            serde_json::to_string(ws)?
        ))?;
        Ok(true)
    })();
    if matches!(result, Ok(true)) {
        return 0;
    }
    if s.attempts >= 30 {
        unsafe { (s.quit)(s.loop_) }
        return 0;
    }
    1
}
pub fn main() -> Result<()> {
    let raw = process::Lines::new(0, 32768).next(Instant::now() + Duration::from_secs(5))?;
    let v: Value = serde_json::from_str(&raw)?;
    let d = &v["detail"];
    let (title, body) = match v["kind"].as_str() {
        Some("terminal") => {
            let spec: crate::terminal::Spec = serde_json::from_value(d.clone())?;
            (
                "Terminal komutunu çalıştır?",
                format!(
                    "Dizin: {}\nSüre sınırı: {} sn\n\n{}",
                    spec.cwd,
                    spec.timeout,
                    spec.argv
                        .iter()
                        .map(|s| quote(s))
                        .collect::<Vec<_>>()
                        .join(" ")
                ),
            )
        }
        Some("session") => (
            "Freefall ekranı kullansın mı?",
            format!(
                "Ekran görüntüleri seçili modele gönderilecek: {}",
                d["provider"].as_str().ok_or("Model adı yok.")?
            ),
        ),
        Some("irreversible") => (
            "Geri alınamaz işlem: onaylıyor musunuz?",
            format!(
                "Tür: {}\nGörev: {}\nKomut: {}\n\n{}",
                d["label"].as_str().ok_or("Onay türü yok.")?,
                d["task"].as_str().unwrap_or_default(),
                d["command"].as_str().filter(|c| !c.trim().is_empty()).ok_or("Onay komutu yok.")?,
                d["warning"].as_str().unwrap_or_default()
            ),
        ),
        Some("screen") => (
            "Ekran işlemini uygula?",
            format!(
                "{}\n\n{}",
                // A blank dialog must never be approvable.
                d["command"].as_str().filter(|c| !c.trim().is_empty()).ok_or("Onay komutu yok.")?,
                d["reason"].as_str().unwrap_or_default()
            ),
        ),
        _ => return fail("Onay isteği geçersiz."),
    };
    if body.chars().count() > 12000 || body.contains('\0') {
        return fail("Onay metni geçersiz.");
    }
    let workspace = if std::env::var_os("SWAYSOCK").is_some() {
        Some(desktop::focused_workspace()?)
    } else {
        None
    };
    unsafe {
        let lib = libloading::Library::new("libgtk-4.so.1")?;
        macro_rules! fun {
            ($name:literal,$ty:ty) => {
                *lib.get::<$ty>(concat!($name, "\0").as_bytes())?
            };
        }
        let init = fun!("gtk_init", unsafe extern "C" fn());
        let loop_new = fun!(
            "g_main_loop_new",
            unsafe extern "C" fn(*mut c_void, i32) -> *mut c_void
        );
        let loop_run = fun!("g_main_loop_run", unsafe extern "C" fn(*mut c_void));
        let loop_unref = fun!("g_main_loop_unref", unsafe extern "C" fn(*mut c_void));
        let quit = fun!("g_main_loop_quit", Quit);
        let new = fun!(
            "gtk_alert_dialog_new",
            unsafe extern "C" fn(*const i8, ...) -> *mut c_void
        );
        let detail = fun!(
            "gtk_alert_dialog_set_detail",
            unsafe extern "C" fn(*mut c_void, *const i8)
        );
        let buttons = fun!(
            "gtk_alert_dialog_set_buttons",
            unsafe extern "C" fn(*mut c_void, *const *const i8)
        );
        let default_button = fun!(
            "gtk_alert_dialog_set_default_button",
            unsafe extern "C" fn(*mut c_void, i32)
        );
        let cancel_button = fun!(
            "gtk_alert_dialog_set_cancel_button",
            unsafe extern "C" fn(*mut c_void, i32)
        );
        let choose = fun!(
            "gtk_alert_dialog_choose",
            unsafe extern "C" fn(
                *mut c_void,
                *mut c_void,
                *mut c_void,
                Option<unsafe extern "C" fn(*mut c_void, *mut c_void, *mut c_void)>,
                *mut c_void,
            )
        );
        let finish = fun!("gtk_alert_dialog_choose_finish", Finish);
        let timeout = fun!(
            "g_timeout_add",
            unsafe extern "C" fn(
                u32,
                Option<unsafe extern "C" fn(*mut c_void) -> i32>,
                *mut c_void,
            ) -> u32
        );
        let unref = fun!("g_object_unref", unsafe extern "C" fn(*mut c_void));
        let free_error = fun!("g_error_free", unsafe extern "C" fn(*mut c_void));
        init();
        let loop_ = loop_new(std::ptr::null_mut(), 0);
        let title = CString::new(title)?;
        let body = CString::new(body)?;
        let no = CString::new("Vazgeç")?;
        let yes = CString::new("İzin ver")?;
        let dialog = new(c"%s".as_ptr(), title.as_ptr());
        detail(dialog, body.as_ptr());
        let names = [no.as_ptr(), yes.as_ptr(), std::ptr::null()];
        buttons(dialog, names.as_ptr());
        default_button(dialog, 0);
        cancel_button(dialog, 0);
        let mut state = Box::new(State {
            loop_,
            quit,
            finish,
            free_error,
            approved: false,
            workspace,
            attempts: 0,
        });
        let ptr = (&mut *state as *mut State).cast::<c_void>();
        choose(
            dialog,
            std::ptr::null_mut(),
            std::ptr::null_mut(),
            Some(chosen),
            ptr,
        );
        if state.workspace.is_some() {
            timeout(50, Some(focus), ptr);
        }
        loop_run(loop_);
        println!("{}", json!({"approve":state.approved}));
        unref(dialog);
        loop_unref(loop_);
        // GTK registers process-exit callbacks; keep its code mapped until exit.
        std::mem::forget(lib);
    }
    Ok(())
}
fn quote(s: &str) -> String {
    if !s.is_empty()
        && s.chars()
            .all(|c| c.is_ascii_alphanumeric() || "/._-=:@".contains(c))
    {
        s.into()
    } else {
        format!("'{}'", s.replace('\'', "'\\''"))
    }
}
