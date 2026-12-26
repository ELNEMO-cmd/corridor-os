mod gpu;
mod windows;
pub use gpu::GpuSelector;

use super::*;
use crate::{
    display::{LookingGlass, qemu_environment},
    host_power::{PLATFORM_PROFILE, kernel_profile, write_setting},
    process::{QemuChild, set_affinity},
    qmp::{Error, Qmp},
};
use base64::{Engine, engine::general_purpose::STANDARD};
use std::{
    fs,
    path::{Path, PathBuf},
};
use std::{
    io::{Read, Write},
    os::unix::fs::FileTypeExt,
    os::unix::net::UnixStream,
};

pub struct LocalBackend {
    started: Instant,
    executable: PathBuf,
    gpu: GpuSelector,
    guests: [Option<Guest>; 2],
    guest_reset: [bool; 2],
    guest_exit: [Option<(std::process::ExitStatus, bool)>; 2],
    /// Delegated cgroup holding one child per door (see corridord.service).
    cgroup: Option<PathBuf>,
    cgroup_warning_logged: bool,
    managed_zorin_disk: bool,
}

struct Guest {
    child: QemuChild,
    qmp: Option<Qmp>,
    sockets: [PathBuf; 2],
    in_door_cgroup: bool,
    _tpm: Option<WindowsTpm>,
    display: Option<LookingGlass>,
    zorin_disk_lock: Option<fs::File>,
}

struct WindowsTpm {
    child: QemuChild,
    socket: PathBuf,
}

impl Drop for WindowsTpm {
    fn drop(&mut self) {
        // QEMU normally sends TPM shutdown before disconnecting. Let swtpm
        // finish a graceful shutdown even if QEMU failed to start.
        if matches!(self.child.poll_exit(), Ok(None)) {
            unsafe { libc::kill(self.child.id() as libc::pid_t, libc::SIGTERM) };
            let deadline = Instant::now() + Duration::from_millis(250);
            while Instant::now() < deadline && matches!(self.child.poll_exit(), Ok(None)) {
                std::thread::sleep(Duration::from_millis(5));
            }
        }
        let _ = self.child.kill_and_reap();
        let _ = fs::remove_file(&self.socket);
    }
}

impl LocalBackend {
    pub fn new(executable: PathBuf, gpu: GpuSelector) -> Self {
        let mut backend = Self {
            started: Instant::now(),
            executable,
            gpu,
            guests: [None, None],
            guest_reset: [false; 2],
            guest_exit: [None; 2],
            cgroup: None,
            cgroup_warning_logged: false,
            managed_zorin_disk: false,
        };
        match delegated_cgroup() {
            Ok(base) => {
                if let Err(error) = fs::write(base.join("cgroup.subtree_control"), "+cpuset") {
                    backend.warn_cgroup(&error);
                }
                if let Err(error) = fs::write(base.join("cgroup.subtree_control"), "+memory") {
                    eprintln!("Zorin memory controller unavailable: {error}");
                }
                backend.cgroup = Some(base);
            }
            Err(error) => backend.warn_cgroup(&error),
        }
        backend
    }

    pub fn with_managed_zorin_disk(mut self, disk: &Path) -> Self {
        let mapper = Path::new("/dev/mapper/zorin-disk");
        self.managed_zorin_disk = Path::new("/run/corridor/zorin").is_dir()
            && (disk == Path::new("/var/lib/corridor/zorin.img")
                || disk == mapper
                || fs::read_link(disk).is_ok_and(|target| target == mapper));
        if self.managed_zorin_disk {
            // Recover the UI state if the previous supervisor died before reaping Zorin.
            let _ = check_zorin_journal();
        }
        self
    }

    fn warn_cgroup(&mut self, error: &io::Error) {
        if !self.cgroup_warning_logged {
            eprintln!("Door cgroup setup incomplete: {error}");
            self.cgroup_warning_logged = true;
        }
    }

    fn door_cgroup(&self, door: Door) -> io::Result<fs::File> {
        let base = self
            .cgroup
            .as_ref()
            .ok_or_else(|| io::Error::other("no delegated cgroup"))?;
        let path = base.join(door_name(door));
        match fs::create_dir(&path) {
            Err(e) if e.kind() != io::ErrorKind::AlreadyExists => return Err(e),
            _ => {}
        }
        fs::OpenOptions::new().write(true).open(path.join("cgroup.procs"))
    }

    fn zorin_cgroup(&self) -> io::Result<PathBuf> {
        self.cgroup
            .as_ref()
            .filter(|_| {
                self.guests[Door::Zorin as usize]
                    .as_ref()
                    .is_some_and(|guest| guest.in_door_cgroup)
            })
            .map(|base| base.join(door_name(Door::Zorin)))
            .ok_or_else(|| io::Error::other("Zorin memory cgroup unavailable"))
    }

    fn remaining(&self, deadline: Duration) -> Result<Duration> {
        deadline
            .checked_sub(self.now())
            .filter(|t| !t.is_zero())
            .ok_or_else(|| "action deadline expired".into())
    }
}

impl Backend for LocalBackend {
    fn usb_devices(&self) -> Option<&Path> {
        Some(Path::new("/sys/bus/usb/devices"))
    }

    fn reconnect_usb_input(&mut self, device: &gamepads::Identity, address: gamepads::Address) -> io::Result<()> {
        device.reset(address)
    }

    fn available_memory(&self) -> Option<u64> {
        let meminfo = fs::read_to_string("/proc/meminfo").ok()?;
        meminfo
            .lines()
            .find_map(|line| line.strip_prefix("MemAvailable:"))?
            .split_whitespace()
            .next()?
            .parse::<u64>()
            .ok()?
            .checked_mul(1024)
    }

    fn zorin_resident_shmem(&self) -> u64 {
        self.zorin_cgroup()
            .and_then(|path| fs::read_to_string(path.join("memory.stat")))
            .ok()
            .and_then(|stats| {
                stats
                    .lines()
                    .find_map(|line| line.strip_prefix("shmem ")?.parse::<u64>().ok())
            })
            .unwrap_or_default()
    }

    fn guard_zorin_growth(&mut self, charge: u64) -> Result<()> {
        use std::os::unix::fs::OpenOptionsExt;
        let guard = || -> io::Result<()> {
            let group = self.zorin_cgroup()?;
            let current = fs::read_to_string(group.join("memory.current"))?
                .trim()
                .parse::<u64>()
                .map_err(io::Error::other)?;
            // memory.high applies reclaim and throttling without invoking a
            // memcg OOM. Let the guest's next allocation trigger reclaim.
            write!(
                fs::OpenOptions::new()
                    .write(true)
                    .custom_flags(libc::O_NONBLOCK)
                    .open(group.join("memory.high"))?,
                "{}",
                current.saturating_add(charge)
            )
        };
        guard().map_err(|error| format!("cannot protect host memory: {error}"))
    }

    fn on_ac(&mut self) -> bool {
        system_on_ac(Path::new("/sys/class/power_supply"))
    }

    fn set_power_policy(&mut self, policy: &PowerPolicy) -> io::Result<()> {
        if let Some(result) = apply_profile_daemon(policy.platform_profile) {
            // The profile daemon also manages CPU preferences.
            return result;
        }
        let platform_choices = fs::read_to_string("/sys/firmware/acpi/platform_profile_choices").unwrap_or_default();
        let profile = kernel_profile(policy.platform_profile, &platform_choices);
        let applied = write_setting(&Path::new("/sys").join(PLATFORM_PROFILE), profile);
        for (&cpu, &epp) in &policy.epp {
            let path = format!("/sys/devices/system/cpu/cpu{cpu}/cpufreq/energy_performance_preference");
            write_power_setting(Path::new(&path), epp);
        }
        applied
    }

    fn priority(&mut self, door: Door, policy: Priority) {
        if let Some(base) = &self.cgroup {
            let path = base.join(door_name(door));
            for (file, value) in [
                ("cpu.weight", policy.weight.to_string()),
                ("io.weight", format!("default {}", policy.weight)),
            ] {
                if let Err(error) = fs::write(path.join(file), value) {
                    eprintln!("{door:?} {file}: {error}");
                }
            }
        }
        let [root, parent, class, leaf] = tc_commands(door, policy.rate);
        // HTB rejects "replace" of an existing root ("Change operation not supported").
        let existing = std::process::Command::new("tc")
            .args(["qdisc", "show", "dev", &root[3], "root"])
            .output()
            .is_ok_and(|output| has_htb_root(&String::from_utf8_lossy(&output.stdout)));
        for args in [(!existing).then_some(root), Some(parent), Some(class), Some(leaf)]
            .into_iter()
            .flatten()
        {
            match std::process::Command::new("tc")
                .args(&args)
                .stdout(std::process::Stdio::null())
                .status()
            {
                Ok(status) if status.success() => {}
                result => {
                    eprintln!("tc {}: {result:?}", args.join(" "));
                    return;
                }
            }
        }
    }

    fn cpuset(&mut self, door: Door, cpus: &[i64]) {
        if let Some(base) = &self.cgroup {
            let path = base.join(door_name(door)).join("cpuset.cpus");
            let list = cpus.iter().map(i64::to_string).collect::<Vec<_>>().join(",");
            if let Err(error) = fs::write(&path, list) {
                // Inherit the parent's mask if a previously configured mask could not be updated.
                let _ = fs::write(path, "\n");
                self.warn_cgroup(&error);
            }
        }
    }

    fn now(&self) -> Duration {
        self.started.elapsed()
    }

    fn launch(&mut self, door: Door, plan: &LaunchPlan, gpu: bool, deadline: Duration) -> Result<()> {
        self.remaining(deadline)?;
        if !self.exited(door)? {
            return Err("door already has a child".into());
        }
        self.guest_exit[door as usize] = None;
        let sockets = [plan.qmp.clone(), plan.qga.clone()];
        for socket in &sockets {
            match fs::symlink_metadata(socket) {
                Err(e) if e.kind() == io::ErrorKind::NotFound => {}
                Err(error) => return Err(format!("inspect socket {}: {error}", socket.display())),
                Ok(_) => return Err(format!("socket path already exists: {}", socket.display())),
            }
        }
        let mut argv = plan.paused_argv(gpu);
        let tpm_paths = if door == Door::Windows {
            windows::prepare(plan, &mut argv)?
        } else {
            None
        };
        let tpm = if let Some((state, socket)) = tpm_paths {
            match fs::symlink_metadata(&socket) {
                Err(e) if e.kind() == io::ErrorKind::NotFound => {}
                Err(error) => return Err(format!("inspect socket {}: {error}", socket.display())),
                Ok(_) => return Err(format!("socket path already exists: {}", socket.display())),
            }
            self.remaining(deadline)?;
            let child = QemuChild::spawn(
                Path::new("swtpm"),
                &[
                    "swtpm".into(),
                    "socket".into(),
                    "--tpm2".into(),
                    "--tpmstate".into(),
                    format!("dir={},mode=0600,lock", state.display()),
                    "--ctrl".into(),
                    format!("type=unixio,path={},mode=0600,terminate", socket.display()),
                ],
            )
            .map_err(|error| format!("start swtpm: {error}"))?;
            let mut tpm = WindowsTpm { child, socket };
            loop {
                self.remaining(deadline)?;
                if let Some(status) = tpm.child.poll_exit().map_err(|error| error.to_string())? {
                    return Err(format!("swtpm exited during startup: {status}"));
                }
                if fs::symlink_metadata(&tpm.socket).is_ok_and(|entry| entry.file_type().is_socket()) {
                    break;
                }
                self.pause();
            }
            Some(tpm)
        } else {
            None
        };
        let audio_until = deadline.min(self.now() + KIOSK_AUDIO_WAIT);
        let environment = kiosk_environment(
            &mut argv,
            audio_until,
            deadline,
            &|| self.now(),
            |argv| qemu_environment(argv),
            || std::thread::sleep(Duration::from_millis(200)),
        )?;
        let display = LookingGlass::prepare(&argv).map_err(|error| error.to_string())?;
        let procs = self.door_cgroup(door).inspect_err(|error| self.warn_cgroup(error)).ok();
        if procs.is_some() {
            self.cpuset(door, &plan.allowed_cpus(&plan.pins[..plan.base_cpus]));
            if door == Door::Zorin
                && let Some(base) = &self.cgroup
            {
                let group = base.join(door_name(door));
                // Clear any hard limit left by an older corridord before QEMU can charge memory.
                for file in ["memory.max", "memory.high"] {
                    if let Err(error) = fs::write(group.join(file), "max")
                        && error.kind() != io::ErrorKind::NotFound
                    {
                        return Err(format!("reset Zorin {file}: {error}"));
                    }
                }
            }
        }
        let zorin_disk_lock = if door == Door::Zorin && self.managed_zorin_disk {
            // Check again before opening the disk in case an outside process
            // used it while the door was down. Hold the shared lock until reap.
            check_zorin_journal()?;
            let lock = fs::File::open("/run/corridor/zorin-disk.lock").map_err(|error| error.to_string())?;
            lock.try_lock_shared()
                .map_err(|error| format!("lock Zorin disk for launch: {error}"))?;
            if !Path::new("/dev/mapper/zorin-disk").exists() {
                return Err("The Zorin disk is unavailable. Check Settings → Zorin disk.".into());
            }
            Some(lock)
        } else {
            None
        };
        self.remaining(deadline)?;
        let child = QemuChild::spawn_pinned(&self.executable, &argv, environment, procs.as_ref(), &plan.emulator)
            .map_err(|error| format!("start {}: {error}", self.executable.display()))?;
        self.guests[door as usize] = Some(Guest {
            child,
            qmp: None,
            sockets,
            in_door_cgroup: procs.is_some(),
            _tpm: tpm,
            display,
            zorin_disk_lock,
        });
        loop {
            if self.exited(door)? {
                return Err(self
                    .exit_description(door)
                    .unwrap_or_else(|| "QEMU exited during startup".into()));
            }
            match Qmp::connect(&plan.qmp, self.remaining(deadline)?) {
                Ok(qmp) => {
                    let guest = self.guests[door as usize].as_mut().unwrap();
                    if let Some(display) = &guest.display {
                        display.enable_input().map_err(|error| error.to_string())?;
                    }
                    guest.qmp = Some(qmp);
                    return Ok(());
                }
                Err(Error::Io(e)) if matches!(e.kind(), io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused) => {
                    self.pause()
                }
                Err(e) => return Err(e.to_string()),
            }
        }
    }

    fn exited(&mut self, door: Door) -> Result<bool> {
        let slot = &mut self.guests[door as usize];
        if let Some(guest) = slot {
            let Some(status) = guest.child.poll_exit().map_err(|e| e.to_string())? else {
                return Ok(false);
            };
            let vfio_mapping_failed = !status.success() && guest.child.vfio_mapping_failed();
            self.guest_exit[door as usize] = Some((status, vfio_mapping_failed));
            self.guest_reset[door as usize] = guest.qmp.as_mut().is_some_and(Qmp::guest_reset);
            for socket in &guest.sockets {
                if let Err(e) = fs::remove_file(socket)
                    && e.kind() != io::ErrorKind::NotFound
                {
                    eprintln!("{}: {e}", socket.display());
                }
            }
            let check_disk = guest.zorin_disk_lock.is_some();
            *slot = None;
            if check_disk {
                // QEMU and its disk lock are gone. Inspect on-disk ext4 state
                // even if QMP quit returned a successful process exit.
                let _ = check_zorin_journal();
            }
        }
        Ok(true)
    }

    fn exit_description(&self, door: Door) -> Option<String> {
        self.guest_exit[door as usize].map(|(status, _)| {
            self.exit_failure(door)
                .unwrap_or_else(|| format!("QEMU exited with {status} (see corridord journal for QEMU output)"))
        })
    }

    fn exit_failure(&self, door: Door) -> Option<String> {
        let (_, vfio_mapping_failed) = self.guest_exit[door as usize]?;
        let name = match door {
            Door::Zorin => "Zorin",
            Door::Windows => "Windows",
        };
        vfio_mapping_failed.then(|| format!("{name} stopped: graphics/RTX mapping error"))
    }

    fn take_guest_reset(&mut self, door: Door) -> bool {
        std::mem::take(&mut self.guest_reset[door as usize])
    }

    fn kill(&mut self, door: Door, deadline: Duration) -> Result<()> {
        let deadline = self.started + deadline;
        if let Some(guest) = &mut self.guests[door as usize] {
            guest.child.kill_until(deadline).map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    fn qmp(&mut self, door: Door, cmd: &str, args: Option<Value>, deadline: Duration) -> Result<Value> {
        let timeout = self.remaining(deadline)?;
        self.guests[door as usize]
            .as_mut()
            .and_then(|guest| guest.qmp.as_mut())
            .ok_or("no QMP connection for current child")?
            .execute(cmd, args, timeout)
            .map_err(|e| e.to_string())
    }

    fn event(&mut self, door: Door, matches: &mut dyn FnMut(&Value) -> bool, deadline: Duration) -> Result<Value> {
        let timeout = self.remaining(deadline)?;
        self.guests[door as usize]
            .as_mut()
            .and_then(|guest| guest.qmp.as_mut())
            .ok_or("no QMP connection for current child")?
            .wait_event(matches, timeout)
            .map_err(|e| e.to_string())
    }

    fn guest_gpu_tool(&mut self, tool: GuestGpuTool, deadline: Duration) -> Result<bool> {
        let (script, args) = tool.command();
        self.remaining(deadline)?;
        let guest = self.guests[Door::Zorin as usize]
            .as_ref()
            .ok_or("no Zorin QGA socket")?;
        let mut agent = UnixStream::connect(&guest.sockets[1]).map_err(|e| e.to_string())?;
        let mut nonce = [0; 8];
        fs::File::open("/dev/urandom")
            .and_then(|mut source| source.read_exact(&mut nonce))
            .map_err(|e| e.to_string())?;
        let nonce = u64::from_ne_bytes(nonce) & ((1 << 53) - 1);
        let send = |agent: &mut UnixStream, request: Value, sync: bool| -> Result<()> {
            let mut bytes = if sync { vec![0xff] } else { Vec::new() };
            serde_json::to_writer(&mut bytes, &request).map_err(|e| e.to_string())?;
            bytes.push(b'\n');
            let mut remaining = bytes.as_slice();
            while !remaining.is_empty() {
                agent
                    .set_write_timeout(Some(self.remaining(deadline)?))
                    .map_err(|e| e.to_string())?;
                remaining = match agent.write(remaining).map_err(|e| e.to_string())? {
                    0 => return Err("QGA socket closed".into()),
                    n => &remaining[n..],
                };
            }
            Ok(())
        };
        let receive = |agent: &mut UnixStream, sync: bool| -> Result<Value> {
            let mut frame = Vec::new();
            let mut in_frame = !sync;
            loop {
                let mut byte = [0];
                agent
                    .set_read_timeout(Some(self.remaining(deadline)?))
                    .map_err(|e| e.to_string())?;
                agent.read_exact(&mut byte).map_err(|e| e.to_string())?;
                match byte[0] {
                    0xff if sync => {
                        in_frame = true;
                        frame.clear();
                    }
                    b'\n' if in_frame => {
                        let reply: Value = serde_json::from_slice(&frame).map_err(|e| e.to_string())?;
                        if !sync || reply["return"] == nonce {
                            return Ok(reply);
                        }
                        in_frame = false;
                    }
                    value if in_frame && frame.len() < 65536 => frame.push(value),
                    _ if in_frame => return Err("QGA response exceeds limit".into()),
                    _ => {}
                }
            }
        };
        send(
            &mut agent,
            json!({"execute":"guest-sync-delimited","arguments":{"id":nonce}}),
            true,
        )?;
        receive(&mut agent, true)?;
        // The script itself is provisioned in the guest.
        send(
            &mut agent,
            json!({"execute":"guest-exec","arguments":{"path":script,"arg":args,"capture-output":true}}),
            false,
        )?;
        let reply = receive(&mut agent, false)?;
        if missing_guest_gpu_tool(&reply, script) {
            return Ok(false);
        }
        let pid = qga_return(&reply)?["pid"].as_i64().ok_or("invalid QGA script PID")?;
        loop {
            send(
                &mut agent,
                json!({"execute":"guest-exec-status","arguments":{"pid":pid}}),
                false,
            )?;
            let reply = receive(&mut agent, false)?;
            let status = qga_return(&reply)?;
            if status["exited"] == true {
                return guest_gpu_tool_status(tool, status).map(|()| true);
            }
            std::thread::sleep(Duration::from_millis(20));
        }
    }

    fn resolve_gpu(&self, _: &[String; 2]) -> Result<[String; 2]> {
        self.gpu.resolve()
    }

    fn bind_gpu(&mut self, devices: &[String; 2]) -> Result<()> {
        self.gpu.bind(devices)
    }

    fn gpu_disconnected(&self, devices: &[String; 2]) -> bool {
        self.gpu.disconnected(devices)
    }

    fn verify_binding(&mut self, devices: &[String; 2]) -> Result<()> {
        self.gpu.verify(devices)
    }

    fn affinity(&mut self, door: Door, tid: i32, mask: &[i64]) -> io::Result<()> {
        let child = &self.guests[door as usize]
            .as_ref()
            .ok_or_else(|| io::Error::other("no child"))?
            .child;
        if !Path::new("/proc")
            .join(child.id().to_string())
            .join("task")
            .join(tid.to_string())
            .is_dir()
        {
            return Err(io::Error::other("reported thread does not belong to current child"));
        }
        set_affinity(tid, mask)
    }

    fn pause(&mut self) {
        std::thread::sleep(Duration::from_millis(5));
    }
}

fn system_on_ac(supplies: &Path) -> bool {
    let mut system_supply = false;
    if let Ok(entries) = fs::read_dir(supplies) {
        for entry in entries.flatten() {
            let supply = entry.path();
            let Ok(kind) = fs::read_to_string(supply.join("type")) else {
                continue;
            };
            if fs::read_to_string(supply.join("scope")).is_ok_and(|scope| scope.trim() == "Device") {
                continue;
            }
            system_supply = true;
            if kind.trim() != "Battery"
                && fs::read_to_string(supply.join("online"))
                    .is_ok_and(|online| online.trim().parse::<u32>().is_ok_and(|value| value != 0))
            {
                return true;
            }
        }
    }
    // A desktop may have no system power-supply devices.
    !system_supply
}

/// Some when power-profiles-daemon owns the settings, even if it rejects a profile.
fn apply_profile_daemon(platform_profile: &str) -> Option<io::Result<()>> {
    use std::process::Command;

    const CLIENT: &str = "/usr/bin/powerprofilesctl";
    if !Path::new(CLIENT).is_file() {
        return None;
    }
    let Ok(current) = Command::new("/usr/bin/timeout")
        .args(["--kill-after=0.2s", "0.8s", CLIENT, "get"])
        .output()
    else {
        return None;
    };
    if !current.status.success() {
        return None;
    }
    let desired = if platform_profile == "low-power" {
        "power-saver"
    } else {
        platform_profile
    };
    if String::from_utf8_lossy(&current.stdout).trim() != desired {
        return Some(
            Command::new("/usr/bin/timeout")
                .args(["--kill-after=0.2s", "0.8s", CLIENT, "set", desired])
                .status()
                .and_then(|status| {
                    if status.success() {
                        Ok(())
                    } else {
                        Err(io::Error::other(format!(
                            "power-profiles-daemon rejected {desired}: {status}"
                        )))
                    }
                }),
        );
    }
    Some(Ok(()))
}

fn write_power_setting(path: &Path, value: &str) {
    match fs::read_to_string(path) {
        Ok(current) if current.trim() == value => return,
        Err(error) if error.kind() == io::ErrorKind::NotFound => return,
        _ => {}
    }
    if let Err(error) = fs::write(path, value) {
        eprintln!("{}: {error}", path.display());
    }
}

fn door_name(door: Door) -> &'static str {
    match door {
        Door::Zorin => "zorin",
        Door::Windows => "windows",
    }
}

/// The supervisor runs in `<service>/supervisor` (DelegateSubgroup); doors get siblings of it.
fn delegated_cgroup() -> io::Result<PathBuf> {
    let own = fs::read_to_string("/proc/self/cgroup")?;
    let own = own
        .lines()
        .find_map(|line| line.strip_prefix("0::"))
        .ok_or_else(|| io::Error::other("no cgroup v2"))?;
    let base = Path::new(own)
        .strip_prefix("/")
        .ok()
        .filter(|path| path.file_name() == Some("supervisor".as_ref()))
        .and_then(Path::parent)
        .map(|path| Path::new("/sys/fs/cgroup").join(path))
        .ok_or_else(|| io::Error::other("corridord is not in a delegated supervisor subgroup"))?;
    fs::write(base.join("cgroup.subtree_control"), "+cpu +io")?;
    Ok(base)
}

/// Shape host-to-guest traffic with a parent the leaf can borrow capacity from.
/// Handle 2 replaces the original single-class hierarchy the first time this runs.
fn tc_commands(door: Door, rate: &str) -> [Vec<String>; 4] {
    let dev = format!("cor-{}", door_name(door));
    let ceil = Priority::FOREGROUND.rate;
    let args = |list: &[&str]| list.iter().map(|arg| arg.to_string()).collect::<Vec<_>>();
    [
        args(&[
            "qdisc", "replace", "dev", &dev, "root", "handle", "2:", "htb", "default", "1",
        ]),
        args(&[
            "class", "replace", "dev", &dev, "parent", "2:", "classid", "2:10", "htb", "rate", ceil, "ceil", ceil,
        ]),
        args(&[
            "class", "replace", "dev", &dev, "parent", "2:10", "classid", "2:1", "htb", "rate", rate, "ceil", ceil,
        ]),
        args(&[
            "qdisc", "replace", "dev", &dev, "parent", "2:1", "handle", "10:", "fq_codel",
        ]),
    ]
}

type Environment = Vec<(&'static str, std::ffi::OsString)>;

/// At boot the kiosk session starts a few seconds after corridord.
const KIOSK_AUDIO_WAIT: Duration = Duration::from_secs(10);

/// Retry until the kiosk's Wayland socket exists (SDL doors) and, until `audio_until`,
/// its PulseAudio socket; after that a door launches silent rather than not at all.
fn kiosk_environment(
    argv: &mut Vec<String>,
    audio_until: Duration,
    deadline: Duration,
    now: &dyn Fn() -> Duration,
    mut probe: impl FnMut(&mut Vec<String>) -> io::Result<Environment>,
    mut sleep: impl FnMut(),
) -> Result<Environment> {
    loop {
        let mut attempt = argv.clone();
        let result = probe(&mut attempt);
        let silent = attempt.iter().any(|arg| arg == "none,id=snd");
        match result {
            Ok(environment) if !silent || now() >= audio_until => {
                *argv = attempt;
                return Ok(environment);
            }
            Err(error) if now() >= deadline => return Err(error.to_string()),
            _ => sleep(),
        }
    }
}

fn has_htb_root(show: &str) -> bool {
    show.lines().any(|line| line.starts_with("qdisc htb 2: root"))
}

#[cfg(test)]
#[test]
fn hidden_door_tap_can_burst_to_the_foreground_ceiling() {
    let commands = tc_commands(Door::Windows, Priority::BACKGROUND.rate);
    assert_eq!(
        commands.map(|args| args.join(" ")).as_slice(),
        [
            "qdisc replace dev cor-windows root handle 2: htb default 1",
            "class replace dev cor-windows parent 2: classid 2:10 htb rate 10gbit ceil 10gbit",
            "class replace dev cor-windows parent 2:10 classid 2:1 htb rate 100mbit ceil 10gbit",
            "qdisc replace dev cor-windows parent 2:1 handle 10: fq_codel",
        ]
    );
}

#[cfg(test)]
#[test]
fn existing_htb_root_is_detected() {
    assert!(has_htb_root(
        "qdisc htb 2: root refcnt 2 r2q 10 default 0x1 direct_packets_stat 0 direct_qlen 1000\n"
    ));
    assert!(!has_htb_root(
        "qdisc fq_codel 0: root refcnt 2 limit 10240p flows 1024\n"
    ));
    assert!(!has_htb_root("qdisc htb 1: root default 0x1\n"));
    assert!(!has_htb_root(""));
}

fn check_zorin_journal() -> Result<()> {
    let result = std::process::Command::new("/usr/lib/corridor/zorin-disk")
        .arg("--check-journal")
        .env_clear()
        .env("PATH", "/usr/sbin:/usr/bin")
        .stdin(std::process::Stdio::null())
        .status();
    if result.is_ok_and(|status| status.success()) {
        Ok(())
    } else {
        let reason = "The Zorin disk check failed. Check Settings → Zorin disk and the corridord journal.";
        eprintln!("{reason}");
        Err(reason.into())
    }
}

fn qga_return(reply: &Value) -> Result<&Value> {
    reply
        .get("return")
        .ok_or_else(|| format!("QGA rejected request: {reply}"))
}

fn guest_gpu_tool_status(tool: GuestGpuTool, status: &Value) -> Result<()> {
    if status["exitcode"] == 0 {
        return Ok(());
    }
    let termination = if let Some(code) = status["exitcode"].as_i64() {
        format!("exit code {code}")
    } else if let Some(signal) = status["signal"].as_i64() {
        format!("signal {signal}")
    } else {
        "no exit status".into()
    };
    let mut reason = format!("{tool:?} failed ({termination})");
    if let Some(stderr) = status["err-data"].as_str().and_then(|data| STANDARD.decode(data).ok()) {
        let stderr = String::from_utf8_lossy(&stderr);
        let diagnostic: String = stderr.trim().chars().take(4096).collect();
        if !diagnostic.is_empty() {
            reason.push_str(":\n");
            reason.push_str(&diagnostic);
        }
    }
    Err(reason)
}

fn missing_guest_gpu_tool(reply: &Value, path: &str) -> bool {
    reply["error"]["class"] == "GenericError"
        && reply["error"]["desc"]
            .as_str()
            .is_some_and(|description| description.contains(path) && description.contains("No such file or directory"))
}

impl Drop for LocalBackend {
    fn drop(&mut self) {
        for door in [Door::Windows, Door::Zorin] {
            let deadline = self.now() + Duration::from_secs(2);
            let _ = self.kill(door, deadline);
            let _ = self.exited(door);
        }
    }
}

#[cfg(test)]
mod kiosk_tests {
    use super::*;
    use std::cell::Cell;

    fn run(
        results: &mut Vec<(bool, bool)>,
        audio_until: u64,
        deadline: u64,
    ) -> (Result<Environment>, Vec<String>, u64) {
        let clock = Cell::new(0);
        let mut argv = vec!["-audiodev".to_string(), "pa,id=snd".to_string()];
        let result = kiosk_environment(
            &mut argv,
            Duration::from_secs(audio_until),
            Duration::from_secs(deadline),
            &|| Duration::from_secs(clock.get()),
            |attempt: &mut Vec<String>| {
                let (ready, audio) = results.remove(0);
                if !ready {
                    return Err(io::Error::other("no active kiosk wayland- socket"));
                }
                attempt[1] = if audio {
                    "pa,id=snd,server=unix:/p".into()
                } else {
                    "none,id=snd".into()
                };
                Ok(vec![("WAYLAND_DISPLAY", "w".into())])
            },
            || clock.set(clock.get() + 1),
        );
        (result, argv, clock.get())
    }

    #[test]
    fn launch_waits_for_the_kiosk_wayland_socket() {
        let (result, argv, waited) = run(&mut vec![(false, false), (false, false), (true, true)], 10, 30);
        assert!(result.is_ok());
        assert_eq!(argv[1], "pa,id=snd,server=unix:/p");
        assert_eq!(waited, 2);
    }

    #[test]
    fn launch_gives_up_at_the_deadline() {
        let (result, _, waited) = run(&mut vec![(false, false); 40], 10, 30);
        assert!(result.unwrap_err().contains("kiosk"));
        assert_eq!(waited, 30);
    }

    #[test]
    fn launch_waits_briefly_for_audio_then_goes_silent() {
        let (result, argv, waited) = run(&mut vec![(true, false); 40], 10, 30);
        assert!(result.is_ok());
        assert_eq!(argv[1], "none,id=snd");
        assert_eq!(waited, 10);
        let (_, argv, waited) = run(&mut vec![(true, false), (true, true)], 10, 30);
        assert_eq!((argv[1].as_str(), waited), ("pa,id=snd,server=unix:/p", 1));
    }
}

#[cfg(test)]
mod guest_gpu_tests {
    use super::*;

    #[test]
    fn only_a_missing_allowlisted_executable_triggers_compatibility() {
        let (path, args) = GuestGpuTool::Release.command();
        assert!(args.is_empty());
        let reply = |class, description| json!({"error":{"class":class,"desc":description}});
        let spawn_error = |detail| format!(r#"Failed to execute child process "{path}" ({detail})"#);

        assert!(missing_guest_gpu_tool(
            &reply("GenericError", spawn_error("No such file or directory")),
            path,
        ));
        assert!(!missing_guest_gpu_tool(
            &reply("GenericError", spawn_error("Permission denied")),
            path,
        ));
        let (legacy, _) = GuestGpuTool::LegacyRelease.command();
        assert!(!missing_guest_gpu_tool(
            &reply("GenericError", spawn_error("No such file or directory")),
            legacy,
        ));
        assert_eq!(GuestGpuTool::ResumeMiner.command().1, &["resume"]);
        assert_eq!(GuestGpuTool::MinerEvent.command().1, &["event"]);
    }

    #[test]
    fn guest_tool_failure_includes_the_captured_diagnostic() {
        let stderr = "NVIDIA devices are still in use:\n/dev/nvidia0: 123 gnome-shell\n";
        let status = json!({"exited":true,"exitcode":1,"err-data":STANDARD.encode(stderr)});
        let reason = guest_gpu_tool_status(GuestGpuTool::Release, &status).unwrap_err();
        assert!(reason.contains(stderr.trim_end()));
        assert!(guest_gpu_tool_status(GuestGpuTool::Release, &json!({"exited":true,"exitcode":0})).is_ok());
    }
}
