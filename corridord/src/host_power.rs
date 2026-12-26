//! Host hardware controls. The desktop can request fixed settings without write access to sysfs.
use crate::{effects::PowerProfile, state::DoorState};
use serde_json::{Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::{Path, PathBuf},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

const PROFILE_FILE: &str = "profile";
const FAN_FILE: &str = "cpu-fan";
const CHARGE_FILE: &str = "charge-limit";
pub(crate) const PLATFORM_PROFILE: &str = "firmware/acpi/platform_profile";
const PROFILE_CHOICES: &str = "firmware/acpi/platform_profile_choices";
const CHARGE_LIMIT: &str = "class/power_supply/BAT0/charge_control_end_threshold";
const PROFILES: [(&str, PowerProfile); 3] = [
    ("quiet", PowerProfile::PowerSaver),
    ("balanced", PowerProfile::Balanced),
    ("performance", PowerProfile::Performance),
];

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum FanMode {
    Auto,
    Full,
}

impl FanMode {
    fn parse(name: &str) -> Option<Self> {
        match name {
            "auto" => Some(Self::Auto),
            "full" => Some(Self::Full),
            _ => None,
        }
    }

    fn pwm(self) -> &'static str {
        match self {
            Self::Auto => "2",
            Self::Full => "0",
        }
    }

    fn reported(pwm: &str) -> Option<&'static str> {
        match pwm {
            "2" => Some("auto"),
            "0" => Some("full"),
            _ => None,
        }
    }
}

fn requested_fan(windows: DoorState, override_mode: Option<FanMode>) -> FanMode {
    override_mode.unwrap_or(match windows {
        DoorState::Starting | DoorState::Running => FanMode::Full,
        DoorState::Stopping | DoorState::Stopped | DoorState::Failed => FanMode::Auto,
    })
}

pub struct HostPower {
    sys: PathBuf,
    storage: PathBuf,
    restore: Option<PendingLimits>,
    fan_override: Option<FanMode>,
    fan_worker: Option<JoinHandle<io::Result<()>>>,
    fan_checked: Option<(FanMode, Instant)>,
    fan_failed: bool,
}

struct PendingLimits {
    fan: Option<FanMode>,
    charge: Option<u8>,
    retry_at: Instant,
    deadline: Instant,
}

impl HostPower {
    pub fn new(sys: &Path, storage: &Path) -> Self {
        Self {
            sys: sys.into(),
            storage: storage.into(),
            restore: None,
            fan_override: None,
            fan_worker: None,
            fan_checked: None,
            fan_failed: false,
        }
    }

    pub fn restore_brightness(&self, device: Option<&str>) -> io::Result<()> {
        if let Some(panel) = self.backlight()
            && device.is_none_or(|name| {
                panel
                    .path
                    .parent()
                    .and_then(Path::file_name)
                    .is_some_and(|entry| entry == name)
            })
        {
            let level = self.stored("brightness", |value| value.parse::<u32>().ok());
            let level = level.unwrap_or_else(|| panel.level_at_percent(40));
            write_setting(&panel.path, &panel.clamp(level).to_string())?;
        }
        Ok(())
    }

    pub(crate) fn brightness(&self, request: &Value) -> Result<Value, String> {
        let panel = self.backlight().ok_or("No panel backlight was detected.")?;
        let level = match request["action"].as_str() {
            Some("get") => return Ok(panel.status(panel.level)),
            Some("up") => panel.level.saturating_add((panel.max / 20).max(1)),
            Some("down") => panel.level.saturating_sub((panel.max / 20).max(1)),
            Some("set") => {
                let percent = request["value"]
                    .as_u64()
                    .filter(|value| *value <= 100)
                    .ok_or("Choose a brightness between 0 and 100 percent.")?;
                panel.level_at_percent(percent)
            }
            _ => return Err("Choose get, up, down, or set.".into()),
        };
        let level = panel.clamp(level);
        let value = level.to_string();
        write_setting(&panel.path, &value).map_err(|error| format!("Set panel brightness: {error}"))?;
        let mut status = panel.status(level);
        if let Err(error) = self.save("brightness", &value) {
            eprintln!("Save panel brightness: {error}");
            status["warning"] = json!("Brightness changed. Persistent state is unavailable.");
        }
        Ok(status)
    }

    fn backlight(&self) -> Option<Backlight> {
        let mut devices: Vec<_> = fs::read_dir(self.sys.join("class/backlight"))
            .ok()?
            .flatten()
            .map(|entry| entry.path())
            .collect();
        devices.sort();
        devices.into_iter().find_map(|device| {
            let path = device.join("brightness");
            let level = number(&path)?;
            let max = number(&device.join("max_brightness"))?;
            (max > 0).then_some(Backlight { path, level, max })
        })
    }

    /// Use the same state file as the pre-existing Sway power menu.
    pub fn save_profile(&self, profile: PowerProfile) -> io::Result<()> {
        self.save(PROFILE_FILE, profile.name())
    }

    /// Restore the hardware limits and return the preference to the common power policy.
    pub fn restore(&mut self) -> Option<PowerProfile> {
        let now = Instant::now();
        self.fan_override = self
            .stored(FAN_FILE, |value| {
                if value == "windows" {
                    Some(None)
                } else {
                    FanMode::parse(value).map(Some)
                }
            })
            .flatten();
        self.restore = Some(PendingLimits {
            fan: self.fan_override,
            charge: self.stored(CHARGE_FILE, |value| {
                value.parse::<u8>().ok().filter(|value| (1..=100).contains(value))
            }),
            retry_at: now,
            deadline: now + Duration::from_secs(15),
        });
        self.retry_restore(now);
        self.stored(PROFILE_FILE, PowerProfile::from_name)
    }

    /// A module loaded by coldplug may publish its hwmon attributes after the service starts.
    pub(crate) fn retry_restore(&mut self, now: Instant) {
        let Some(mut pending) = self.restore.take() else { return };
        if now >= pending.retry_at {
            let retry = now < pending.deadline;
            if let Some(mode) = pending.fan
                && restore_limit(
                    "CPU fan mode",
                    Self::fan_path(&self.sys).and_then(|path| write_setting(&path, mode.pwm())),
                    retry,
                )
            {
                pending.fan = None;
            }
            if let Some(limit) = pending.charge
                && restore_limit(
                    "charge limit",
                    write_setting(&self.sys.join(CHARGE_LIMIT), &limit.to_string()),
                    retry,
                )
            {
                pending.charge = None;
            }
            pending.retry_at = now + Duration::from_secs(1);
        }
        if pending.fan.is_some() || pending.charge.is_some() {
            self.restore = Some(pending);
        }
    }

    pub(crate) fn follow_windows_fan(&mut self, windows: DoorState, now: Instant) {
        if self.fan_worker.as_ref().is_some_and(|worker| worker.is_finished()) {
            let result = self
                .fan_worker
                .take()
                .unwrap()
                .join()
                .unwrap_or_else(|_| Err(io::Error::other("fan worker panicked")));
            self.log_fan_failure(result);
        }
        let wanted = requested_fan(windows, self.fan_override);
        if self.fan_override.is_some()
            || self.fan_worker.is_some()
            || self.fan_checked.is_some_and(|(mode, at)| mode == wanted && now < at)
        {
            return;
        }
        if self.fan_checked.is_none_or(|(mode, _)| mode != wanted) {
            self.fan_failed = false;
        }
        self.fan_checked = Some((wanted, now + Duration::from_secs(5)));
        let sys = self.sys.clone();
        match thread::Builder::new()
            .name("corridord-fan".into())
            .spawn(move || Self::fan_path(&sys).and_then(|path| write_setting(&path, wanted.pwm())))
        {
            Ok(worker) => self.fan_worker = Some(worker),
            Err(error) => self.log_fan_failure(Err(error)),
        }
    }

    fn log_fan_failure(&mut self, result: io::Result<()>) {
        if let Err(error) = &result
            && !self.fan_failed
        {
            eprintln!("Apply Windows door fan policy: {error}");
        }
        self.fan_failed = result.is_err();
    }

    pub(crate) fn profile_choice(&self, choice: &Value) -> Result<PowerProfile, String> {
        let name = choice.as_str().ok_or("Choose Quiet, Balanced, or Performance.")?;
        let profile = PROFILES
            .iter()
            .find(|(option, _)| *option == name)
            .map(|&(_, profile)| profile)
            .ok_or("Choose Quiet, Balanced, or Performance.")?;
        if !self.profile_choices().contains(&name) {
            return Err("The laptop's firmware does not offer that profile.".into());
        }
        Ok(profile)
    }

    fn profile_choices(&self) -> Vec<&'static str> {
        if !self.sys.join(PLATFORM_PROFILE).is_file() {
            return Vec::new();
        }
        let choices = read_value(&self.sys.join(PROFILE_CHOICES)).unwrap_or_default();
        PROFILES
            .into_iter()
            .filter_map(|(name, profile)| {
                let kernel_name = kernel_profile(profile.platform_profile(), &choices);
                choices
                    .split_whitespace()
                    .any(|choice| choice == kernel_name)
                    .then_some(name)
            })
            .collect()
    }

    pub(crate) fn status(&self) -> Value {
        let (asus, amdgpu, k10temp) = Self::sensors(&self.sys);
        let current_profile = read_value(&self.sys.join(PLATFORM_PROFILE));
        let profile = match current_profile.as_deref() {
            Some("low-power" | "quiet") => Some("quiet"),
            Some("balanced") => Some("balanced"),
            Some("performance") => Some("performance"),
            _ => None,
        };
        let fan_path = asus.as_ref().map(|directory| directory.join("pwm1_enable"));
        let fan = fan_path
            .as_deref()
            .and_then(read_value)
            .as_deref()
            .and_then(FanMode::reported);
        let fan_control = fan_path.is_some_and(|path| path.is_file());
        let charge_limit = number::<u8>(&self.sys.join(CHARGE_LIMIT));
        let package_watts = amdgpu
            .and_then(|directory| number::<u64>(&directory.join("power1_input")))
            .map(|microwatts| microwatts as f64 / 1_000_000.0);
        let tctl_celsius = k10temp
            .and_then(|directory| number::<i32>(&directory.join("temp1_input")))
            .map(|millidegrees| f64::from(millidegrees) / 1000.0);
        let fan_rpm = ["fan1_input", "fan2_input"].map(|attribute| {
            asus.as_ref()
                .and_then(|directory| number::<u32>(&directory.join(attribute)))
        });
        json!({
            "ok": true, "profile": profile, "profile_choices": self.profile_choices(),
            "fan": fan, "fan_control": fan_control,
            "fan_preference": self.fan_override.map_or("windows", |mode| match mode {
                FanMode::Auto => "auto",
                FanMode::Full => "full",
            }),
            "charge_limit": charge_limit,
            "package_watts": package_watts, "tctl_celsius": tctl_celsius, "fan_rpm": fan_rpm,
        })
    }

    pub(crate) fn set_fan(&mut self, choice: &Value, windows: DoorState) -> Result<(), String> {
        const INVALID: &str = "Choose Follow Windows, Auto or Full speed.";
        let name = choice.as_str().ok_or(INVALID)?;
        let override_mode = if name == "windows" {
            None
        } else {
            Some(FanMode::parse(name).ok_or(INVALID)?)
        };
        if self.fan_worker.as_ref().is_some_and(|worker| !worker.is_finished()) {
            return Err("The CPU fan is updating. Try again in a moment.".into());
        }
        let mode = requested_fan(windows, override_mode);
        let path = Self::fan_path(&self.sys).map_err(|error| error.to_string())?;
        self.change_setting(FAN_FILE, name, &path, mode.pwm(), "CPU fan mode")?;
        self.fan_override = override_mode;
        self.fan_checked = None;
        if let Some(pending) = &mut self.restore {
            pending.fan = None;
        }
        Ok(())
    }

    pub(crate) fn set_charge(&mut self, choice: &Value) -> Result<(), String> {
        let limit = choice
            .as_u64()
            .filter(|limit| (1..=100).contains(limit))
            .ok_or("Enter a whole charge limit from 1 to 100 percent.")?;
        let value = limit.to_string();
        self.change_setting(
            CHARGE_FILE,
            &value,
            &self.sys.join(CHARGE_LIMIT),
            &value,
            "charge limit",
        )?;
        if let Some(pending) = &mut self.restore {
            pending.charge = None;
        }
        Ok(())
    }

    fn fan_path(sys: &Path) -> io::Result<PathBuf> {
        Self::sensors(sys)
            .0
            .map(|directory| directory.join("pwm1_enable"))
            .ok_or_else(|| {
                io::Error::new(
                    io::ErrorKind::NotFound,
                    "CPU fan control is unavailable on this laptop.",
                )
            })
    }

    fn sensors(sys: &Path) -> (Option<PathBuf>, Option<PathBuf>, Option<PathBuf>) {
        let (mut asus, mut amdgpu, mut k10temp) = (None, None, None);
        if let Ok(entries) = fs::read_dir(sys.join("class/hwmon")) {
            for entry in entries.flatten() {
                let directory = entry.path();
                match read_value(&directory.join("name")).as_deref() {
                    Some("asus") => asus = Some(directory),
                    Some("amdgpu") if read_value(&directory.join("power1_label")).as_deref() == Some("PPT") => {
                        amdgpu = Some(directory);
                    }
                    Some("k10temp") => k10temp = Some(directory),
                    _ => {}
                }
            }
        }
        (asus, amdgpu, k10temp)
    }

    fn change_setting(
        &self,
        file: &str,
        stored: &str,
        attribute: &Path,
        value: &str,
        label: &str,
    ) -> Result<(), String> {
        private_directory(&self.storage).map_err(|error| format!("Permanent power settings unavailable: {error}"))?;
        let previous = fs::read_to_string(attribute).map_err(|error| format!("Read {label}: {error}"))?;
        write_setting(attribute, value).map_err(|error| format!("Set {label}: {error}"))?;
        if let Err(error) = self.save(file, stored) {
            if let Err(rollback) = write_setting(attribute, previous.trim()) {
                eprintln!("Restore {label} after a state write error: {rollback}");
            }
            return Err(format!("Save {label}: {error}"));
        }
        Ok(())
    }

    fn stored<T>(&self, file: &str, parse: impl FnOnce(&str) -> Option<T>) -> Option<T> {
        private_directory(&self.storage).ok()?;
        match load_private(&self.storage.join(file)) {
            Ok(value) => {
                let parsed = parse(&value);
                if parsed.is_none() {
                    eprintln!("Read power setting {file}: invalid value");
                }
                parsed
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => None,
            Err(error) => {
                eprintln!("Read power setting {file}: {error}");
                None
            }
        }
    }

    fn save(&self, file: &str, value: &str) -> io::Result<()> {
        private_directory(&self.storage)?;
        save_private(&self.storage.join(file), value)
    }
}

struct Backlight {
    path: PathBuf,
    level: u32,
    max: u32,
}

impl Backlight {
    fn floor(&self) -> u32 {
        (self.max / 50).max(1)
    }

    fn clamp(&self, level: u32) -> u32 {
        level.clamp(self.floor(), self.max)
    }

    fn level_at_percent(&self, percent: u64) -> u32 {
        ((u64::from(self.max) * percent + 50) / 100) as u32
    }

    fn percent(&self, level: u32) -> u64 {
        (u64::from(level) * 100 + u64::from(self.max / 2)) / u64::from(self.max)
    }

    fn status(&self, level: u32) -> Value {
        json!({"ok": true, "percent": self.percent(level), "minimum": self.percent(self.floor()).max(1)})
    }
}

/// True once the saved setting was restored or an error makes further retries futile.
fn restore_limit(label: &str, result: io::Result<()>, retry: bool) -> bool {
    match result {
        Ok(()) => true,
        Err(error) if retry && error.kind() == io::ErrorKind::NotFound => false,
        Err(error) => {
            eprintln!("Restore {label}: {error}");
            true
        }
    }
}

pub(crate) fn kernel_profile<'a>(desired: &'a str, choices: &str) -> &'a str {
    if desired == "low-power" && choices.split_whitespace().any(|value| value == "quiet") {
        "quiet"
    } else {
        desired
    }
}

pub(crate) fn write_setting(path: &Path, value: &str) -> io::Result<()> {
    if fs::read_to_string(path).is_ok_and(|current| current.trim() == value) {
        return Ok(());
    }
    // Never create a file. A missing attribute indicates unsupported hardware.
    OpenOptions::new()
        .write(true)
        .truncate(true)
        .open(path)?
        .write_all(format!("{value}\n").as_bytes())
}

fn read_value(path: &Path) -> Option<String> {
    fs::read_to_string(path).ok().map(|value| value.trim().into())
}

fn number<T: std::str::FromStr>(path: &Path) -> Option<T> {
    read_value(path)?.parse().ok()
}

fn private_directory(path: &Path) -> io::Result<()> {
    let metadata = fs::symlink_metadata(path)?;
    if !metadata.is_dir() || metadata.uid() != unsafe { libc::geteuid() } || metadata.mode() & 0o077 != 0 {
        return Err(io::Error::other("power state directory must be private"));
    }
    Ok(())
}

fn load_private(path: &Path) -> io::Result<String> {
    let file = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
        .open(path)?;
    let metadata = file.metadata()?;
    if !metadata.is_file() || metadata.uid() != unsafe { libc::geteuid() } || metadata.mode() & 0o077 != 0 {
        return Err(io::Error::other("power state file must be private"));
    }
    let mut value = String::new();
    file.take(32).read_to_string(&mut value)?;
    Ok(value.strip_suffix('\n').unwrap_or(&value).into())
}

fn save_private(path: &Path, value: &str) -> io::Result<()> {
    let temporary = path.with_extension("tmp");
    match fs::remove_file(&temporary) {
        Ok(()) => {}
        Err(error) if error.kind() == io::ErrorKind::NotFound => {}
        Err(error) => return Err(error),
    }
    let mut file = OpenOptions::new()
        .write(true)
        .create_new(true)
        .mode(0o600)
        .open(&temporary)?;
    writeln!(file, "{value}")?;
    file.sync_all()?;
    fs::rename(temporary, path)?;
    File::open(path.parent().unwrap())?.sync_all()
}

#[cfg(test)]
mod tests;
