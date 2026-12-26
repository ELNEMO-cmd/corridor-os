mod charge_limit;
mod status_file;

use corridord::{
    appearance::Appearance,
    config::{LaunchPlan, compile_door, compile_wide_windows},
    control::{serve_connection, serve_settings_connection},
    eco::Eco,
    effects::{Effects, GpuSelector, LocalBackend, PowerProfile},
    host_power::HostPower,
    runtime::{Runtime, door_hotkey, door_start_both_tick, door_start_tick, sway_command},
    state::Door,
};
use std::{
    collections::VecDeque,
    env, fs,
    io::{self, Read, Write},
    os::fd::AsRawFd,
    os::unix::{
        fs::{DirBuilderExt, FileTypeExt, MetadataExt, PermissionsExt},
        net::{UnixListener, UnixStream},
    },
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{
        Arc, Mutex,
        atomic::{AtomicBool, Ordering},
        mpsc,
    },
    thread,
    time::{Duration, Instant},
};

const USAGE: &str = "usage: corridord CONFIG [--host SNAPSHOT] [--qemu EXECUTABLE] [--run-dir DIR] [--zorin-disk-plan LAYOUT HEAD_DEVICE TAIL_DEVICE]";
const RUN_DIR: &str = "/run/corridor";
const DISPLAY_DIR: &str = "/run/corridor-display";
const POWER_STATE_DIR: &str = "/run/corridor/power";
const SWAY_EVENT_BUDGET: usize = 4;
const STATUS_INTERVAL: Duration = Duration::from_millis(250);
static SHUTDOWN: AtomicBool = AtomicBool::new(false);

extern "C" fn shutdown(_: libc::c_int) {
    SHUTDOWN.store(true, Ordering::Relaxed);
}

struct Options {
    config: PathBuf,
    host: Option<PathBuf>,
    executable: PathBuf,
    run_dir: PathBuf,
    disk_plan: Option<[String; 3]>,
}

impl Options {
    fn parse(mut args: impl Iterator<Item = String>) -> Result<Self, String> {
        let mut options = Self {
            config: args.next().filter(|arg| !arg.starts_with('-')).ok_or(USAGE)?.into(),
            host: None,
            executable: "qemu-system-x86_64".into(),
            run_dir: RUN_DIR.into(),
            disk_plan: None,
        };
        while let Some(flag) = args.next() {
            let mut value = || {
                args.next()
                    .filter(|arg| !arg.starts_with("--"))
                    .ok_or_else(|| format!("{flag} requires a value"))
            };
            match flag.as_str() {
                "--host" => options.host = Some(value()?.into()),
                "--qemu" => options.executable = value()?.into(),
                "--run-dir" => options.run_dir = value()?.into(),
                "--zorin-disk-plan" => options.disk_plan = Some([value()?, value()?, value()?]),
                _ => return Err(format!("unknown option {flag}\n{USAGE}")),
            }
        }
        Ok(options)
    }
}

struct SocketPath(PathBuf);

impl Drop for SocketPath {
    fn drop(&mut self) {
        let _ = fs::remove_file(&self.0);
    }
}

fn bind_control_socket(path: PathBuf, mode: u32) -> io::Result<(UnixListener, SocketPath)> {
    if fs::symlink_metadata(&path).is_ok_and(|entry| entry.file_type().is_socket())
        && UnixStream::connect(&path).is_err_and(|error| error.kind() == io::ErrorKind::ConnectionRefused)
    {
        fs::remove_file(&path)?;
    }
    let listener = UnixListener::bind(&path)?;
    let socket = SocketPath(path);
    fs::set_permissions(&socket.0, fs::Permissions::from_mode(mode))?;
    listener.set_nonblocking(true)?;
    Ok((listener, socket))
}

fn private_directory(path: &Path) -> io::Result<()> {
    match fs::DirBuilder::new().mode(0o700).create(path) {
        Ok(()) => {}
        Err(e) if e.kind() == io::ErrorKind::AlreadyExists => {}
        Err(e) => return Err(e),
    }
    let metadata = fs::symlink_metadata(path)?;
    if !metadata.is_dir() || metadata.uid() != unsafe { libc::geteuid() } || metadata.mode() & 0o077 != 0 {
        return Err(io::Error::other(
            "runtime directory must be owned by corridord's user and private",
        ));
    }
    Ok(())
}

fn use_run_dir(plan: &mut LaunchPlan, path: &Path) -> Result<(), String> {
    let path_str = path
        .to_str()
        .filter(|p| !p.contains(','))
        .ok_or("invalid QEMU runtime directory")?;
    for arg in &mut plan.argv {
        if arg.starts_with("unix:/run/corridor/")
            || arg.starts_with("socket,id=qga,path=/run/corridor/")
            || arg.starts_with("socket,id=chrtpm,path=/run/corridor/")
        {
            *arg = arg.replacen("/run/corridor", path_str, 1);
        }
    }
    plan.qmp = path.join(plan.qmp.file_name().unwrap());
    plan.qga = path.join(plan.qga.file_name().unwrap());
    Ok(())
}

enum SwayCommand {
    Focus { door: Door, viewer: bool },
    RestoreHostBindings,
    Notify(String),
}

impl SwayCommand {
    fn run(self) -> io::Result<()> {
        if let Self::Focus { door, viewer } = &self {
            eprintln!("corridord focus request: {door:?} viewer={viewer}");
        }
        match self {
            Self::Focus { door, viewer: true } => {
                let criteria = match door {
                    Door::Zorin => r#"[app_id="^corridor-zorin$"]"#,
                    Door::Windows => r#"[app_id="^corridor-windows$"]"#,
                };
                // A comma retains the viewer criterion for both commands, so a
                // stale app ID cannot leave Home in guest input mode. Both
                // operations run in one compositor IPC dispatch.
                sway_request(&[criteria, "focus, mode corridor-pass-through"])
            }
            Self::Focus { door, viewer: false } => {
                let workspace = match door {
                    Door::Zorin => "zorin",
                    Door::Windows => "windows",
                };
                sway_request(&["workspace", workspace, "; mode corridor-pass-through"])
            }
            Self::RestoreHostBindings => {
                // Waybar's native workspace buttons bypass workspace-switch.
                // Evaluate the current focus in Sway so a delayed host event
                // cannot restore the Alt+F4 binding over a guest viewer.
                let result = sway_request(&[
                    r#"[con_id=__focused__ workspace="^(?!zorin$|windows$).+$"]"#,
                    "mode default",
                ]);
                match result {
                    Err(error) if error.to_string() == "swaymsg: No matching node." => Ok(()),
                    result => result,
                }
            }
            // Fixed texts only: sway runs the exec string through a shell as the kiosk user.
            Self::Notify(message) => sway_request(&["exec", &format!("notify-send -a Corridor '{message}'")]),
        }
    }
}

#[derive(Clone)]
struct SwayCommands {
    pending: Arc<Mutex<VecDeque<SwayCommand>>>,
    wake: mpsc::SyncSender<()>,
}

impl SwayCommands {
    fn start(events: Arc<SwayEvents>) -> io::Result<Self> {
        let pending = Arc::new(Mutex::new(VecDeque::<SwayCommand>::new()));
        let commands = pending.clone();
        let (wake, ready) = mpsc::sync_channel(1);
        thread::Builder::new()
            .name("corridord-sway-commands".into())
            .spawn(move || {
                while ready.recv().is_ok() {
                    loop {
                        let command = commands.lock().unwrap().pop_front();
                        let Some(command) = command else { break };
                        let door = match &command {
                            SwayCommand::Focus { door, .. } => Some(*door),
                            SwayCommand::RestoreHostBindings | SwayCommand::Notify(_) => None,
                        };
                        let result = command.run().map_err(|error| error.to_string());
                        if let Some(door) = door {
                            events.push(SwayEvent::FocusResult(door, result));
                        } else if let Err(error) = result {
                            eprintln!("send sway command: {error}");
                        }
                    }
                }
            })?;
        Ok(Self { pending, wake })
    }

    fn send(&self, command: SwayCommand) -> io::Result<()> {
        let mut pending = self.pending.lock().unwrap();
        pending.retain(|queued| std::mem::discriminant(queued) != std::mem::discriminant(&command));
        pending.push_back(command);
        match self.wake.try_send(()) {
            Ok(()) | Err(mpsc::TrySendError::Full(())) => Ok(()),
            Err(mpsc::TrySendError::Disconnected(())) => Err(io::Error::other("sway command worker exited")),
        }
    }
}

fn sway_request(command: &[&str]) -> io::Result<()> {
    let mut sway = swaymsg()?
        .arg("-r")
        .args(command)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()?;
    let deadline = Instant::now() + Duration::from_secs(1);
    while Instant::now() < deadline {
        if let Some(status) = sway.try_wait()? {
            if status.success() {
                return Ok(());
            }
            let output = sway.wait_with_output()?;
            let reply = serde_json::from_slice::<Vec<serde_json::Value>>(&output.stdout).unwrap_or_default();
            if let Some(error) = reply.iter().find_map(|value| value["error"].as_str()) {
                return Err(io::Error::other(format!("swaymsg: {error}")));
            }
            let stderr = String::from_utf8_lossy(&output.stderr);
            return Err(io::Error::other(format!("swaymsg {status}: {}", stderr.trim())));
        }
        thread::sleep(Duration::from_millis(5));
    }
    let _ = sway.kill();
    sway.wait()?;
    Err(io::Error::new(io::ErrorKind::TimedOut, "sway request timed out"))
}

fn swaymsg() -> io::Result<Command> {
    let mut command = Command::new("swaymsg");
    if env::var_os("SWAYSOCK").is_none() {
        command.arg("-s").arg(corridord::display::sway_socket()?);
    }
    Ok(command)
}

#[derive(Debug, PartialEq, Eq)]
enum SwayEvent {
    Workspace(Option<Door>),
    GpuDetach,
    DoorKey(Door, bool),
    DoorTick(Door, bool),
    DoorStart(Door),
    DoorStartBoth,
    Viewer(Door, bool),
    UltraWindows,
    PowerProfile(PowerProfile),
    FocusResult(Door, Result<(), String>),
}

impl SwayEvent {
    fn key(&self) -> usize {
        match self {
            Self::DoorKey(door, _) | Self::DoorTick(door, _) | Self::DoorStart(door) => *door as usize,
            Self::Workspace(_) => 2,
            Self::GpuDetach => 3,
            Self::Viewer(door, _) => 4 + *door as usize,
            Self::UltraWindows => 6,
            Self::FocusResult(door, _) => 7 + *door as usize,
            Self::PowerProfile(_) => 9,
            Self::DoorStartBoth => 10,
        }
    }
}

#[derive(Default)]
struct SwayEvents(Mutex<VecDeque<SwayEvent>>);

impl SwayEvents {
    fn push(&self, event: SwayEvent) {
        let mut queue = self.0.lock().unwrap();
        queue.retain(|queued| queued.key() != event.key());
        queue.push_back(event);
    }

    fn pop(&self) -> Option<SwayEvent> {
        self.0.lock().unwrap().pop_front()
    }
}

fn sway_viewer_event(event: &serde_json::Value) -> Option<SwayEvent> {
    let mapped = match event["change"].as_str()? {
        "new" => true,
        "close" => false,
        _ => return None,
    };
    let door = match event["container"]["app_id"].as_str()? {
        "corridor-zorin" => Door::Zorin,
        "corridor-windows" => Door::Windows,
        _ => return None,
    };
    Some(SwayEvent::Viewer(door, mapped))
}

fn is_ultra_windows_tick(event: &serde_json::Value) -> bool {
    event["first"] == false && event["payload"] == "nop corridor-ultra-windows"
}

#[cfg(test)]
#[test]
fn ultra_windows_tick_matches_only_the_exact_subscribed_payload() {
    use serde_json::json;

    assert!(is_ultra_windows_tick(
        &json!({"first":false,"payload":"nop corridor-ultra-windows"})
    ));
    assert!(!is_ultra_windows_tick(
        &json!({"first":true,"payload":"nop corridor-ultra-windows"})
    ));
    assert!(!is_ultra_windows_tick(
        &json!({"binding":{"command":"nop corridor-ultra-windows"}})
    ));
    assert!(!is_ultra_windows_tick(
        &json!({"first":false,"payload":"nop corridor-ultra-windows; nop"})
    ));
}

fn sway_power_profile(event: &serde_json::Value) -> Option<PowerProfile> {
    if event["first"] != false {
        return None;
    }
    PowerProfile::from_name(event["payload"].as_str()?.strip_prefix("nop corridor-power ")?)
}

#[cfg(test)]
#[test]
fn power_tick_accepts_only_the_three_fixed_selections() {
    use serde_json::json;

    for (name, profile) in [
        ("power-saver", PowerProfile::PowerSaver),
        ("balanced", PowerProfile::Balanced),
        ("performance", PowerProfile::Performance),
    ] {
        assert_eq!(
            sway_power_profile(&json!({"first":false,"payload":format!("nop corridor-power {name}")})),
            Some(profile)
        );
    }
    for event in [
        json!({"first":true,"payload":"nop corridor-power balanced"}),
        json!({"binding":{"command":"nop corridor-power balanced"}}),
        json!({"first":false,"payload":"nop corridor-power balanced; nop"}),
        json!({"first":false,"payload":"nop corridor-power auto"}),
        json!({"first":false,"payload":"nop corridor-power performance "}),
    ] {
        assert_eq!(sway_power_profile(&event), None);
    }
}

/// Follow sway workspace focus (door switches by hotkey) and the eGPU detach hotkey.
fn watch_sway(events: Arc<SwayEvents>) {
    loop {
        let child = swaymsg().and_then(|mut sway| {
            sway.args(["-m", "-t", "subscribe", r#"["workspace","binding","tick","window"]"#])
                .stdout(Stdio::piped())
                .stderr(Stdio::null())
                .spawn()
        });
        if let Ok(mut child) = child {
            let stdout = child.stdout.take().unwrap();
            for event in serde_json::Deserializer::from_reader(stdout).into_iter::<serde_json::Value>() {
                let Ok(event) = event else { break };
                let message = if let Some(viewer) = sway_viewer_event(&event) {
                    viewer
                } else if event["change"] == "focus" && event["current"].is_object() {
                    SwayEvent::Workspace(match event["current"]["name"].as_str() {
                        Some("zorin") => Some(Door::Zorin),
                        Some("windows") => Some(Door::Windows),
                        _ => None,
                    })
                } else if sway_command(&event) == Some("nop corridor-gpu-detach") {
                    SwayEvent::GpuDetach
                } else if is_ultra_windows_tick(&event) {
                    SwayEvent::UltraWindows
                } else if let Some(profile) = sway_power_profile(&event) {
                    SwayEvent::PowerProfile(profile)
                } else if sway_command(&event).is_some_and(door_start_both_tick) {
                    SwayEvent::DoorStartBoth
                } else if let Some(door) = sway_command(&event).and_then(door_start_tick) {
                    SwayEvent::DoorStart(door)
                } else if let Some((door, open)) = sway_command(&event).and_then(door_hotkey) {
                    if event["binding"].is_object() {
                        SwayEvent::DoorKey(door, open)
                    } else {
                        SwayEvent::DoorTick(door, open)
                    }
                } else {
                    continue;
                };
                events.push(message);
            }
            let _ = child.kill();
            let _ = child.wait();
        }
        // The kiosk compositor may not be up yet or may have restarted.
        thread::sleep(Duration::from_secs(2));
    }
}

const ECO_SESSION: &str = "corridor-eco-session.service";

fn kiosk_session_active() -> io::Result<bool> {
    let output = Command::new("systemctl")
        .args(["show", "--property=ActiveState", "--value", ECO_SESSION])
        .output()?;
    if !output.status.success() {
        return Err(io::Error::other(format!(
            "could not query the ultra power kiosk session: {}",
            String::from_utf8_lossy(&output.stderr).trim()
        )));
    }
    match output.stdout.trim_ascii() {
        b"inactive" | b"failed" => Ok(false),
        b"active" | b"activating" | b"deactivating" | b"reloading" | b"refreshing" => Ok(true),
        state => Err(io::Error::other(format!(
            "unexpected ultra power kiosk session state: {}",
            String::from_utf8_lossy(state)
        ))),
    }
}

fn kiosk_session(start: bool) -> io::Result<()> {
    let action = if start { "start" } else { "stop" };
    let status = Command::new("systemctl").args([action, ECO_SESSION]).status()?;
    if status.success() {
        Ok(())
    } else {
        Err(io::Error::other(format!(
            "could not {action} the ultra power kiosk session ({status})"
        )))
    }
}

fn import_zorin(lock: &fs::File, disk: &Path, uid: Option<u32>) -> serde_json::Value {
    let result = (|| -> Result<_, Box<dyn std::error::Error>> {
        let configured = fs::metadata(disk)?;
        let composite = fs::metadata("/dev/mapper/zorin-disk")?;
        if !configured.file_type().is_block_device() || configured.rdev() != composite.rdev() {
            return Ok(serde_json::json!({"ok":false, "error":"The Zorin door disk is unavailable on this host."}));
        }
        let mut command = Command::new("/usr/bin/unshare");
        command.args([
            "--mount",
            "--propagation",
            "private",
            "--",
            "/usr/lib/corridor/import-from-zorin",
            "--door",
        ]);
        if let Some(uid) = uid {
            command.arg(uid.to_string());
        }
        let output = command
            .env_clear()
            .env("PATH", "/usr/sbin:/usr/bin")
            // Hold the original daemon lock if this reader outlives corridord.
            .stdin(Stdio::from(lock.try_clone()?))
            .stderr(Stdio::null())
            .output()?;
        if !output.status.success() {
            return Err(io::Error::other("Zorin import helper failed").into());
        }
        Ok(serde_json::from_slice(&output.stdout)?)
    })();
    result.unwrap_or_else(
        |_| serde_json::json!({"ok":false, "error":"The Zorin disk could not be opened for import. Try again."}),
    )
}

fn repair_zorin(lock: &fs::File) -> Result<(), String> {
    let run = |program: &str, arguments: &[&str]| -> io::Result<()> {
        let status = Command::new(program)
            .args(arguments)
            .env_clear()
            .env("PATH", "/usr/sbin:/usr/bin")
            .stdin(Stdio::from(lock.try_clone()?))
            .status()?;
        if status.success() {
            Ok(())
        } else {
            Err(io::Error::other(format!("{program}: {status}")))
        }
    };
    run("/usr/lib/corridor/zorin-disk", &["--repair-journal"]).map_err(|error| {
        eprintln!("Replay Zorin ext4 journal: {error}");
        "The journal replay did not complete. Zorin remains unavailable and may need offline repair.".to_owned()
    })?;
    run("/usr/bin/systemctl", &["restart", "corridor-zorin-disk.service"]).map_err(|error| {
        eprintln!("Restart Zorin disk service: {error}");
        "The journal was replayed, but the Zorin disk could not be attached. Check the host service log.".to_owned()
    })
}

fn run(options: Options) -> Result<(), Box<dyn std::error::Error>> {
    private_directory(&options.run_dir)?;
    let run_dir = options.run_dir.canonicalize()?;
    let lock = fs::OpenOptions::new()
        .write(true)
        .create(true)
        .truncate(false)
        .open(run_dir.join("daemon.lock"))?;
    // The lock is held for the life of the daemon, including socket cleanup.
    if unsafe { libc::flock(lock.as_raw_fd(), libc::LOCK_EX | libc::LOCK_NB) } != 0 {
        return Err(io::Error::last_os_error().into());
    }
    let eco = Eco::new(kiosk_session, kiosk_session_active);
    let cfg = corridor::load_config(&options.config).map_err(|error| error.0)?;
    let host = match options.host {
        Some(path) => corridor::Host::from_json(&fs::read_to_string(path)?)?,
        None => corridor::read_host(Path::new("/"))?,
    };
    let mut plans = [
        compile_door(&cfg, &host, Door::Zorin)?,
        compile_door(&cfg, &host, Door::Windows)?,
    ];
    for plan in &mut plans {
        use_run_dir(plan, &run_dir)?;
    }
    let wide = match compile_wide_windows(&cfg, &host) {
        Ok(mut plan) => {
            use_run_dir(&mut plan, &run_dir)?;
            Some(plan)
        }
        Err(error) => {
            eprintln!("wide Windows plan unavailable: {error}");
            None
        }
    };
    let (listener, _socket) = bind_control_socket(run_dir.join("control.sock"), 0o600)?;
    let in_image = run_dir == Path::new(RUN_DIR);
    // The setgid runtime directory is owned by root:corridor and has no group write bit.
    let settings = if in_image {
        match bind_control_socket(Path::new(DISPLAY_DIR).join("settings.sock"), 0o660) {
            Ok(socket) => Some(socket),
            Err(error) => {
                eprintln!("Open host settings socket: {error}");
                None
            }
        }
    } else {
        None
    };
    if let Some([layout, head, tail]) = options.disk_plan {
        corridor::zorin_disk::run(&[
            "plan".into(),
            layout,
            "--out-dir".into(),
            run_dir.join("zorin-disk").to_string_lossy().into(),
            "--head-device".into(),
            head,
            "--tail-device".into(),
            tail,
        ])?;
    }

    charge_limit::apply(Path::new("/sys/class/power_supply"), cfg.battery_charge_limit);

    // The signal handler touches only a lock-free atomic flag.
    unsafe {
        libc::signal(libc::SIGINT, shutdown as *const () as libc::sighandler_t);
        libc::signal(libc::SIGTERM, shutdown as *const () as libc::sighandler_t);
    }
    let windows = cfg.doors.iter().find(|door| door.name == "windows").unwrap();
    let zorin = cfg.doors.iter().find(|door| door.name == "zorin").unwrap();
    let gpu = GpuSelector::new(windows, &host, Path::new("/"))?;
    let mut backend = LocalBackend::new(options.executable, gpu);
    if in_image {
        backend = backend.with_managed_zorin_disk(Path::new(&zorin.disk));
    }
    let qga_paths = [plans[0].qga.clone(), plans[1].qga.clone()];
    let mut effects = Effects::new(backend, plans);
    if let Some(plan) = wide {
        effects = effects.with_wide_windows(plan);
    }
    let sway_events = Arc::new(SwayEvents::default());
    let sway_commands = SwayCommands::start(sway_events.clone())?;
    let focus = sway_commands.clone();
    let notifications = sway_commands.clone();
    let mut runtime = Runtime::new(effects, Duration::from_secs(30), move |door| {
        focus.send(SwayCommand::Focus { door, viewer: false })
    })
    .with_eco(eco)
    .with_egpu_when_free(zorin.egpu_when_free)
    // Windows first: Zorin starts once Windows runs or has failed.
    .with_autostart(
        [(Door::Windows, windows), (Door::Zorin, zorin)]
            .into_iter()
            .filter(|(_, config)| config.autostart)
            .map(|(door, _)| door),
    )
    .with_notify(move |message| {
        if let Err(error) = notifications.send(SwayCommand::Notify(message.into())) {
            eprintln!("notify {message:?}: {error}");
        }
    });
    if in_image {
        let import_lock = lock.try_clone()?;
        let repair_lock = lock.try_clone()?;
        let zorin_disk = PathBuf::from(&zorin.disk);
        runtime = runtime
            .with_host_power(HostPower::new(Path::new("/sys"), Path::new(POWER_STATE_DIR)))
            .with_appearance(Appearance::new(
                &Path::new(DISPLAY_DIR).join("appearance"),
                Path::new("/usr/share/corridor"),
            ))
            .with_zorin_import(move |uid| import_zorin(&import_lock, &zorin_disk, uid))
            .with_zorin_repair(Path::new(DISPLAY_DIR).join("zorin-journal-needed"), move || {
                repair_zorin(&repair_lock)
            });
    }
    let watcher_events = sway_events.clone();
    thread::Builder::new()
        .name("corridord-sway".into())
        .spawn(move || watch_sway(watcher_events))?;
    let mut status_file = status_file::StatusFile::default();
    let mut next_status = Instant::now();
    let mut status_failed = false;
    let usb_marker = run_dir.join("usb-gamepads.changed");
    let mut next_usb_check = Instant::now();
    let (boot_tx, boot_rx) = mpsc::channel::<(Door, u64, bool)>();
    let mut boot_probing = [false; 2];
    let mut next_boot_probe = Instant::now();
    let mut next_usb_scan = Instant::now();
    while !SHUTDOWN.load(Ordering::Relaxed) {
        for _ in 0..SWAY_EVENT_BUDGET {
            let Some(event) = sway_events.pop() else { break };
            match event {
                SwayEvent::Workspace(door) => {
                    eprintln!("workspace focused: {door:?}");
                    runtime.observe_workspace(door);
                    if door.is_none()
                        && let Err(error) = sway_commands.send(SwayCommand::RestoreHostBindings)
                    {
                        eprintln!("restore host bindings: {error}");
                    }
                }
                SwayEvent::Viewer(door, mapped) => runtime.observe_viewer(door, mapped),
                SwayEvent::FocusResult(door, result) => runtime.observe_focus_result(door, result),
                SwayEvent::DoorKey(door, open) | SwayEvent::DoorTick(door, open) => {
                    runtime.door_tick(door, open, |door| {
                        sway_commands.send(SwayCommand::Focus { door, viewer: true })
                    });
                }
                SwayEvent::DoorStart(door) => runtime.door_start(door),
                SwayEvent::DoorStartBoth => runtime.door_start_both(),
                SwayEvent::UltraWindows => {
                    let reply = runtime.ultra_windows_tick();
                    if reply["ok"] != true {
                        eprintln!("Windows full power: {reply}");
                    }
                }
                SwayEvent::PowerProfile(profile) => runtime.choose_power_profile(profile),
                SwayEvent::GpuDetach => {
                    let reply = runtime.dispatch(serde_json::json!({"command":"gpu","action":"detach"}));
                    if reply["ok"] != true {
                        eprintln!("gpu detach: {reply}");
                    }
                }
            }
        }
        let now = Instant::now();
        if now >= next_usb_check {
            next_usb_check = now + Duration::from_millis(250);
            // Consume before scanning so events arriving during the scan can queue another one.
            let changed = fs::remove_file(&usb_marker).is_ok();
            if changed || now >= next_usb_scan {
                runtime.usb_changed();
                // Recover from missed notifications, slow HID probes and QMP timeouts.
                next_usb_scan = now + Duration::from_secs(5);
            }
        }
        for (door, generation, answered) in boot_rx.try_iter() {
            boot_probing[door as usize] = false;
            if answered {
                runtime.set_booted(door, generation);
            }
        }
        if now >= next_boot_probe {
            next_boot_probe = now + BOOT_PROBE_INTERVAL;
            for door in [Door::Zorin, Door::Windows] {
                if !boot_probing[door as usize]
                    && let Some(generation) = runtime.boot_probe_generation(door)
                {
                    boot_probing[door as usize] = true;
                    let (path, tx) = (qga_paths[door as usize].clone(), boot_tx.clone());
                    thread::spawn(move || {
                        let _ = tx.send((door, generation, qga_answers(&path)));
                    });
                }
            }
        }
        runtime.poll()?;
        if run_dir == Path::new(RUN_DIR) && Instant::now() >= next_status {
            let result = status_file.publish(Path::new(DISPLAY_DIR), runtime.status());
            if let Err(error) = &result
                && !status_failed
            {
                eprintln!("publish display status: {error}");
            }
            status_failed = result.is_err();
            next_status = Instant::now() + STATUS_INTERVAL;
        }
        let mut accepted = false;
        for (listener, settings) in [(&listener, false)]
            .into_iter()
            .chain(settings.iter().map(|(listener, _)| (listener, true)))
        {
            match listener.accept() {
                Ok((stream, _)) => {
                    accepted = true;
                    let result = if settings {
                        serve_settings_connection(stream, &mut runtime)
                    } else {
                        serve_connection(stream, &mut runtime)
                    };
                    if let Err(error) = result {
                        eprintln!("control connection: {error}");
                    }
                }
                Err(error) if matches!(error.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::Interrupted) => {}
                Err(error) => return Err(error.into()),
            }
        }
        if !accepted {
            thread::sleep(Duration::from_millis(5));
        }
    }
    // Host poweroff/reboot: shut the guests down cleanly instead of letting QEMU die with the unit.
    let deadline = Instant::now() + HOST_SHUTDOWN_GRACE;
    while runtime.shut_down_doors() {
        if Instant::now() >= deadline {
            eprintln!("corridord: doors still up after {HOST_SHUTDOWN_GRACE:?}; exiting anyway");
            break;
        }
        runtime.poll()?;
        thread::sleep(Duration::from_millis(50));
    }
    Ok(())
}

/// Stays below corridord.service's TimeoutStopSec.
const HOST_SHUTDOWN_GRACE: Duration = Duration::from_secs(100);

const BOOT_PROBE_INTERVAL: Duration = Duration::from_secs(2);

/// The guest agent answers `guest-ping` once the door's OS is up; QEMU's socket alone stays silent.
fn qga_answers(path: &Path) -> bool {
    let Ok(mut stream) = UnixStream::connect(path) else {
        return false;
    };
    let timeout = Some(Duration::from_millis(700));
    if stream.set_read_timeout(timeout).is_err()
        || stream.set_write_timeout(timeout).is_err()
        || stream.write_all(b"{\"execute\":\"guest-ping\"}\n").is_err()
    {
        return false;
    }
    let mut reply = [0u8; 256];
    let mut read = 0;
    while read < reply.len() {
        match stream.read(&mut reply[read..]) {
            Ok(0) | Err(_) => return false,
            Ok(n) => read += n,
        }
        if reply[..read].contains(&b'\n') {
            return String::from_utf8_lossy(&reply[..read]).contains("\"return\"");
        }
    }
    false
}

fn main() -> std::process::ExitCode {
    let mut args = env::args().skip(1).peekable();
    if args.peek().is_some_and(|arg| matches!(arg.as_str(), "-h" | "--help")) {
        println!("{USAGE}");
        return std::process::ExitCode::SUCCESS;
    }
    let result = if args.peek().is_some_and(|argument| argument == "--restore-brightness") {
        let mut tail = args.skip(1);
        match (tail.next(), tail.next()) {
            (device, None) => {
                let controller = HostPower::new(Path::new("/sys"), Path::new(POWER_STATE_DIR));
                match device.as_deref() {
                    None => controller.restore_brightness(None).map_err(Into::into),
                    Some(instance) => instance.strip_prefix("backlight:").map_or(Ok(()), |name| {
                        controller.restore_brightness(Some(name)).map_err(Into::into)
                    }),
                }
            }
            _ => Err(USAGE.into()),
        }
    } else {
        Options::parse(args).map_err(Into::into).and_then(run)
    };
    match result {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(error) => {
            eprintln!("corridord: {error}");
            std::process::ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn settings_listener_has_separate_permissions_from_root_control() {
        let directory = env::temp_dir().join(format!("corridord-socket-mode-{}", std::process::id()));
        private_directory(&directory).unwrap();
        let root_path = directory.join("control.sock");
        let settings_path = directory.join("settings.sock");
        let (_root, root_cleanup) = bind_control_socket(root_path.clone(), 0o600).unwrap();
        let (_settings, settings_cleanup) = bind_control_socket(settings_path.clone(), 0o660).unwrap();
        assert_eq!(fs::symlink_metadata(root_path).unwrap().mode() & 0o777, 0o600);
        assert_eq!(fs::symlink_metadata(settings_path).unwrap().mode() & 0o777, 0o660);
        drop((root_cleanup, settings_cleanup));
        fs::remove_dir(directory).unwrap();
    }

    #[test]
    fn sway_event_burst_keeps_latest_intent_per_door_and_event_type() {
        let events = SwayEvents::default();
        for _ in 0..10_000 {
            events.push(SwayEvent::DoorTick(Door::Windows, true));
            events.push(SwayEvent::Workspace(Some(Door::Windows)));
            events.push(SwayEvent::GpuDetach);
        }
        events.push(SwayEvent::DoorTick(Door::Zorin, true));
        events.push(SwayEvent::DoorKey(Door::Windows, false));
        events.push(SwayEvent::Workspace(None));

        assert_eq!(events.pop(), Some(SwayEvent::GpuDetach));
        assert_eq!(events.pop(), Some(SwayEvent::DoorTick(Door::Zorin, true)));
        assert_eq!(events.pop(), Some(SwayEvent::DoorKey(Door::Windows, false)));
        assert_eq!(events.pop(), Some(SwayEvent::Workspace(None)));
        assert_eq!(events.pop(), None);
    }
}

#[cfg(test)]
mod boot_probe_tests {
    use super::qga_answers;
    use std::{
        io::{BufRead, BufReader, Write},
        os::unix::net::UnixListener,
        thread,
    };

    #[test]
    fn a_guest_agent_reply_counts_as_booted_and_silence_does_not() {
        let dir = std::env::temp_dir().join(format!("corridor-qga-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join("door.qga");
        let listener = UnixListener::bind(&path).unwrap();
        let agent = thread::spawn(move || {
            let (stream, _) = listener.accept().unwrap();
            let mut line = String::new();
            BufReader::new(&stream).read_line(&mut line).unwrap();
            assert!(line.contains("guest-ping"));
            (&stream).write_all(b"{\"return\": {}}\n").unwrap();
            // A second connection gets no answer, like QEMU's socket before the agent runs.
            let (_silent, _) = listener.accept().unwrap();
            thread::sleep(std::time::Duration::from_millis(900));
        });
        assert!(qga_answers(&path));
        assert!(!qga_answers(&path));
        agent.join().unwrap();
        assert!(!qga_answers(&dir.join("missing.qga")));
        std::fs::remove_dir_all(&dir).unwrap();
    }
}
