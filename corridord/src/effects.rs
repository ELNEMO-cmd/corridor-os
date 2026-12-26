pub(crate) mod gamepads;

use crate::{
    config::{GPU_PORT, LaunchPlan, gpu_id},
    process::{pin_threads, thread_id},
    state::{Action, Command, Door, Function, Operation, Outcome, Owner, Phase},
};
use serde_json::{Value, json};
use std::time::{Duration, Instant};
use std::{collections::BTreeMap, io, path::Path};

pub type Result<T> = std::result::Result<T, String>;
const GPU: [Function; 2] = [Function::Audio, Function::Graphics];
/// How long a Zorin shrink may make no progress before its remainder is judged.
const SHRINK_SETTLE: Duration = Duration::from_secs(3);
/// The largest remainder a stalled shrink may leave plugged in Zorin.
const SHRINK_SLACK: u64 = 256 << 20;
const HOST_RESERVE: u64 = 4 << 30;
const GROWTH_GUARD_RESERVE: u64 = 3 << 30;
// The laptop's 10 GiB guest had 8.47 GiB anonymous and 10.5 GiB shared PSS
// with an 8 GiB pinned graphics aperture. Round the ~1 GiB residual up to
// 2 GiB for rendering, firmware, DMA bookkeeping and accounting skew.
const ZORIN_OVERHEAD: u64 = 2 << 30;
const GROWTH_QMP_BUDGET: Duration = Duration::from_secs(3);
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum GuestGpuTool {
    Release,
    LegacyRelease,
    ResumeMiner,
    MinerEvent,
}

impl GuestGpuTool {
    fn command(self) -> (&'static str, &'static [&'static str]) {
        match self {
            Self::Release => ("/usr/local/sbin/corridor-gpu-release", &[]),
            Self::LegacyRelease => ("/usr/local/sbin/corridor-guest-release", &[]),
            Self::ResumeMiner => ("/usr/local/sbin/corridor-miner", &["resume"]),
            Self::MinerEvent => ("/usr/local/sbin/corridor-miner", &["event"]),
        }
    }
}

/// cgroup cpu.weight/io.weight and the tap egress (host to guest) HTB rate of a door.
#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Priority {
    pub weight: u16,
    pub rate: &'static str,
}

impl Priority {
    pub const FOREGROUND: Self = Self {
        weight: 1000,
        rate: "10gbit",
    };
    pub const BACKGROUND: Self = Self {
        weight: 10,
        rate: "100mbit",
    };
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum PowerProfile {
    PowerSaver,
    Balanced,
    Performance,
}

impl PowerProfile {
    pub fn from_name(name: &str) -> Option<Self> {
        match name {
            "power-saver" => Some(Self::PowerSaver),
            "balanced" => Some(Self::Balanced),
            "performance" => Some(Self::Performance),
            _ => None,
        }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::PowerSaver => "power-saver",
            Self::Balanced => "balanced",
            Self::Performance => "performance",
        }
    }

    pub(crate) fn platform_profile(self) -> &'static str {
        match self {
            Self::PowerSaver => "low-power",
            _ => self.name(),
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct PowerPolicy {
    pub platform_profile: &'static str,
    pub epp: BTreeMap<i64, &'static str>,
}

/// A backend owns the connection and process for each door. A connection is
/// discarded with its child, so an event can never cross process generations.
pub trait Backend {
    fn usb_devices(&self) -> Option<&Path> {
        None
    }

    fn reconnect_usb_input(&mut self, _device: &gamepads::Identity, _address: gamepads::Address) -> io::Result<()> {
        Err(io::Error::from(io::ErrorKind::Unsupported))
    }

    /// Best effort: a failure is logged and never blocks a door switch.
    fn priority(&mut self, _door: Door, _policy: Priority) {}

    /// Best effort: enforce a process-wide ceiling in addition to thread affinity.
    fn cpuset(&mut self, door: Door, cpus: &[i64]);

    /// Host MemAvailable in bytes, if the backend can measure it.
    fn available_memory(&self) -> Option<u64> {
        None
    }

    /// Resident shmem charged to Zorin's QEMU cgroup. Missing data means the
    /// entire existing guest allocation may still need backing.
    fn zorin_resident_shmem(&self) -> u64 {
        0
    }

    /// Throttle incremental cgroup charges before allowing the guest to plug memory.
    fn guard_zorin_growth(&mut self, _charge: u64) -> Result<()> {
        Ok(())
    }

    /// Whether a system power supply is online.
    fn on_ac(&mut self) -> bool {
        true
    }

    fn set_power_policy(&mut self, _policy: &PowerPolicy) -> io::Result<()> {
        Ok(())
    }

    fn now(&self) -> Duration;
    fn check_qmp_closed(&self, path: &Path) -> io::Result<()> {
        match std::os::unix::net::UnixStream::connect(path) {
            Ok(_) => Err(io::Error::other(format!(
                "close the running door at {} first",
                path.display()
            ))),
            Err(error) if matches!(error.kind(), io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused) => Ok(()),
            Err(error) => Err(error),
        }
    }

    fn launch(&mut self, door: Door, plan: &LaunchPlan, gpu: bool, deadline: Duration) -> Result<()>;
    fn exited(&mut self, door: Door) -> Result<bool>;
    fn exit_description(&self, _door: Door) -> Option<String> {
        None
    }
    /// Specific failures which also matter when a stop is already in progress.
    fn exit_failure(&self, _door: Door) -> Option<String> {
        None
    }
    fn kill(&mut self, door: Door, deadline: Duration) -> Result<()>;
    fn qmp(&mut self, door: Door, cmd: &str, args: Option<Value>, deadline: Duration) -> Result<Value>;
    fn event(&mut self, door: Door, matches: &mut dyn FnMut(&Value) -> bool, deadline: Duration) -> Result<Value>;
    /// False means QGA confirmed the provisioned helper is missing.
    fn guest_gpu_tool(&mut self, tool: GuestGpuTool, deadline: Duration) -> Result<bool>;
    fn resolve_gpu(&self, configured: &[String; 2]) -> Result<[String; 2]> {
        Ok(configured.clone())
    }
    fn bind_gpu(&mut self, devices: &[String; 2]) -> Result<()> {
        self.verify_binding(devices)
    }
    fn gpu_disconnected(&self, _devices: &[String; 2]) -> bool {
        false
    }
    /// Whether the last reaped child of this door ended on a guest reboot; clears the mark.
    fn take_guest_reset(&mut self, _door: Door) -> bool {
        false
    }
    fn verify_binding(&mut self, devices: &[String; 2]) -> Result<()>;
    fn affinity(&mut self, door: Door, tid: i32, mask: &[i64]) -> io::Result<()>;
    fn pause(&mut self);
}

/// Best effort: ask Zorin's guest agent to drop clean page cache without waiting for it.
pub(crate) fn drop_guest_page_cache(qga: &Path) {
    use std::io::Write;
    let Ok(mut stream) = std::os::unix::net::UnixStream::connect(qga) else {
        return;
    };
    let timeout = Some(Duration::from_millis(800));
    let _ = stream.set_write_timeout(timeout);
    let _ = stream.set_read_timeout(timeout);
    let request = json!({"execute":"guest-exec","arguments":{
        "path":"/bin/sh","arg":["-c","sync; echo 1 > /proc/sys/vm/drop_caches"]}});
    if stream.write_all(format!("{request}\n").as_bytes()).is_ok() {
        // Read the agent's reply so it is not left queued for the next agent client.
        let mut reply = [0u8; 128];
        let _ = std::io::Read::read(&mut stream, &mut reply);
    }
}

pub(crate) fn host_memory_headroom(backend: &impl Backend) -> Option<u64> {
    backend
        .available_memory()
        .and_then(|available| available.checked_sub(HOST_RESERVE))
}

fn zorin_guest_ceiling(available: u64, guest_resident: u64, hostmem: u64, vfio: bool) -> u64 {
    let pinned_hostmem = if vfio { hostmem } else { 0 };
    available
        .saturating_add(guest_resident)
        .saturating_sub(HOST_RESERVE + ZORIN_OVERHEAD + pinned_hostmem)
}

#[derive(Clone, Debug)]
pub struct Assignment {
    pub cpus: Vec<i64>,
    pub memory: u64,
}

struct PendingGrowth {
    target: u64,
    next_sample: Duration,
    expires: Duration,
}

pub struct Effects<B> {
    pub backend: B,
    plans: [LaunchPlan; 2],
    /// Windows' plan for launches while Zorin is off, and whether the current Windows uses it.
    wide: Option<LaunchPlan>,
    windows_wide: bool,
    assignments: [Option<Assignment>; 2],
    power: Option<PowerPolicy>,
    power_profile: Option<PowerProfile>,
    deadline: Duration,
    gpu_eject_unconfirmed: bool,
    miner_needs_resume: bool,
    cpu_eject_unconfirmed: bool,
    prior_zorin: Option<Assignment>,
    pending_growth: Option<PendingGrowth>,
    zorin_hostmem: u64,
    usb: gamepads::Usb,
}

impl<B: Backend> Effects<B> {
    pub fn with_wide_windows(mut self, plan: LaunchPlan) -> Self {
        self.wide = Some(plan);
        self
    }

    pub(crate) fn wide_windows_extra_memory(&self) -> Option<u64> {
        let normal = &self.plans[Door::Windows as usize];
        self.wide
            .as_ref()
            .map(|wide| wide.base_memory.saturating_sub(normal.base_memory))
    }

    /// Chooses the plan for the next Windows launch; returns whether it is the wide one.
    pub fn set_windows_wide(&mut self, wide: bool) -> bool {
        self.windows_wide = wide && self.wide.is_some();
        self.windows_wide
    }

    pub fn windows_wide(&self) -> bool {
        self.windows_wide
    }

    fn plan(&self, door: Door) -> &LaunchPlan {
        match (&self.wide, door) {
            (Some(wide), Door::Windows) if self.windows_wide => wide,
            _ => &self.plans[door as usize],
        }
    }

    pub fn new(backend: B, plans: [LaunchPlan; 2]) -> Self {
        Self {
            backend,
            plans,
            wide: None,
            windows_wide: false,
            assignments: [None, None],
            power: None,
            power_profile: None,
            deadline: Duration::ZERO,
            gpu_eject_unconfirmed: false,
            miner_needs_resume: false,
            cpu_eject_unconfirmed: false,
            prior_zorin: None,
            pending_growth: None,
            zorin_hostmem: 0,
            usb: gamepads::Usb::default(),
        }
    }

    pub(crate) fn resolve_gpu(&self) -> Result<[String; 2]> {
        self.backend.resolve_gpu(&self.plans[Door::Windows as usize].gpu)
    }

    pub(crate) fn attach_windows_gpu(&mut self) -> Result<()> {
        self.deadline = self.backend.now() + Duration::from_secs(30);
        let devices = self.resolve_gpu()?;
        self.backend.bind_gpu(&devices)?;
        self.set_gpu(devices);
        for function in GPU {
            self.add_gpu_function(Door::Windows, function)?;
        }
        Ok(())
    }

    pub(crate) fn detach_running_gpu(&mut self, door: Door) -> Result<()> {
        self.deadline = self.backend.now() + Duration::from_secs(30);
        if door == Door::Zorin
            && let Err(error) = self.release_zorin_gpu()
        {
            self.deadline = self.backend.now() + Duration::from_secs(8);
            self.resume_zorin_miner();
            return Err(error);
        }
        self.eject_gpu(door)
    }

    fn release_zorin_gpu(&mut self) -> Result<()> {
        // The script may stop the miner before failing or losing its QGA reply.
        self.miner_needs_resume = true;
        if self.backend.guest_gpu_tool(GuestGpuTool::Release, self.deadline)?
            || self
                .backend
                .guest_gpu_tool(GuestGpuTool::LegacyRelease, self.deadline)?
        {
            Ok(())
        } else {
            Err("GPU release helpers are missing in Zorin".into())
        }
    }

    fn resume_zorin_miner(&mut self) {
        if !self.miner_needs_resume {
            return;
        }
        let now = self.backend.now();
        let deadline = self.deadline.min(now + Duration::from_secs(8));
        let result = self
            .backend
            .guest_gpu_tool(GuestGpuTool::ResumeMiner, now + deadline.saturating_sub(now) / 2);
        if !matches!(result, Ok(true)) {
            // Older versions support event, which preserves miner.off as resume does.
            if let Err(error) = &result {
                eprintln!("Zorin miner resume: {error}");
            }
            match self.backend.guest_gpu_tool(GuestGpuTool::MinerEvent, deadline) {
                Ok(true) => {}
                Ok(false) => eprintln!("Zorin miner helper is missing"),
                Err(error) => eprintln!("Zorin miner event failed: {error}"),
            }
        }
        self.miner_needs_resume = false;
    }

    fn eject_gpu(&mut self, door: Door) -> Result<()> {
        self.q(door, "device_del", Some(json!({"id":gpu_id(Function::Graphics)})))?;
        for function in GPU {
            self.deleted(door, gpu_id(function))?;
        }
        if self.peripheral_pair(door)? != [false; 2] {
            return Err("GPU functions still present after device deletion".into());
        }
        Ok(())
    }

    pub(crate) fn set_gpu(&mut self, devices: [String; 2]) {
        for plan in self.plans.iter_mut().chain(self.wide.iter_mut()) {
            plan.gpu = devices.clone();
        }
        // A start may be cancelled before its first worker action runs.
        self.prior_zorin = self.assignment(Door::Zorin).cloned();
    }

    pub(crate) fn gpu(&self) -> &[String; 2] {
        &self.plans[Door::Windows as usize].gpu
    }

    pub fn assignment(&self, door: Door) -> Option<&Assignment> {
        self.assignments[door as usize].as_ref()
    }

    pub(crate) fn take_guest_reset(&mut self, door: Door) -> bool {
        self.backend.take_guest_reset(door)
    }

    pub(crate) fn gpu_disconnected(&self) -> bool {
        self.backend.gpu_disconnected(self.gpu())
    }

    /// Demote hidden doors before promoting the visible one.
    pub(crate) fn prioritize(&mut self, foreground: Option<Door>) {
        for door in [Door::Zorin, Door::Windows] {
            if Some(door) != foreground && self.assignment(door).is_some() {
                self.backend.priority(door, Priority::BACKGROUND);
            }
        }
        if let Some(door) = foreground.filter(|&door| self.assignment(door).is_some()) {
            self.backend.priority(door, Priority::FOREGROUND);
        }
    }

    pub(crate) fn replace_power_profile(&mut self, profile: Option<PowerProfile>) -> Option<PowerProfile> {
        self.power = None;
        std::mem::replace(&mut self.power_profile, profile)
    }

    pub(crate) fn refresh_power(&mut self, foreground: Option<Door>) -> io::Result<()> {
        let on_ac = self.backend.on_ac();
        let profile = self.power_profile.unwrap_or(if on_ac {
            PowerProfile::Performance
        } else {
            PowerProfile::Balanced
        });
        let mut policy = PowerPolicy {
            platform_profile: profile.platform_profile(),
            epp: BTreeMap::new(),
        };
        for door in [Door::Zorin, Door::Windows] {
            let plan = &self.plans[door as usize];
            let epp = door_epp(self.power_profile, door, on_ac, false);
            policy
                .epp
                .extend(plan.pins[..plan.base_cpus].iter().map(|&cpu| (cpu, epp)));
        }
        // The current owner controls loaned and wide-mode CPUs. Base preferences
        // above take effect again when the owning door exits.
        for door in [Door::Zorin, Door::Windows] {
            if let Some(assignment) = self.assignment(door) {
                let hidden = foreground.is_some_and(|visible| visible != door);
                let epp = door_epp(self.power_profile, door, on_ac, hidden);
                policy.epp.extend(assignment.cpus.iter().map(|&cpu| (cpu, epp)));
            }
        }
        if self.power.as_ref() != Some(&policy) {
            let result = self.backend.set_power_policy(&policy);
            let waiting_for_driver = self.power_profile.is_some()
                && result
                    .as_ref()
                    .is_err_and(|error| error.kind() == io::ErrorKind::NotFound);
            if !waiting_for_driver {
                self.power = Some(policy);
            }
            return result;
        }
        Ok(())
    }

    pub(crate) fn check_doors_closed(&self) -> io::Result<()> {
        let distinct_wide = self
            .wide
            .iter()
            .filter(|wide| self.plans.iter().all(|plan| plan.qmp != wide.qmp));
        for plan in self.plans.iter().chain(distinct_wide) {
            self.backend.check_qmp_closed(&plan.qmp)?;
        }
        Ok(())
    }

    pub fn reap(&mut self, door: Door) -> Result<bool> {
        if self.backend.exited(door)? {
            self.assignments[door as usize] = None;
            self.forget_usb(door);
            if door == Door::Zorin {
                self.pending_growth = None;
                self.miner_needs_resume = false;
                self.zorin_hostmem = 0;
                self.gpu_eject_unconfirmed = false;
                self.cpu_eject_unconfirmed = false;
            }
            return Ok(true);
        }
        Ok(false)
    }

    pub fn run(&mut self, action: Action) -> Outcome {
        self.run_with_reason(action).0
    }

    pub(crate) fn run_with_reason(&mut self, action: Action) -> (Outcome, Option<String>) {
        self.deadline = action.deadline;
        match self.apply(action) {
            Ok(outcome) => (outcome, None),
            Err(error) => (Outcome::Failed, Some(error)),
        }
    }

    fn apply(&mut self, action: Action) -> Result<Outcome> {
        use Door::Zorin;
        use Operation::*;
        let door = action.door;
        match action.operation {
            ReleaseGpu => {
                self.prior_zorin = self.assignment(Zorin).cloned();
                self.release_zorin_gpu()?;
            }
            StopZorinForGpu { force } => {
                if force {
                    self.quit(Zorin)?;
                } else {
                    self.powerdown(Zorin)?;
                }
                return Ok(Outcome::ZorinStoppedForGpu);
            }
            ShrinkMemory => {
                self.prior_zorin = self.assignment(Zorin).cloned();
                // Free page cache first: migrating it out of movable blocks is what makes unplug slow.
                drop_guest_page_cache(&self.plans[Zorin as usize].qga);
                self.memory(0)?;
            }
            UnplugCpus => self.unplug()?,
            DetachGpu => {
                self.gpu_eject_unconfirmed = true;
                self.eject_gpu(Zorin)?;
                self.gpu_eject_unconfirmed = false;
                // The reducer receives the two confirmations as a single barrier.
                return Ok(Outcome::GpuPairDeleted);
            }
            VerifyGpuReleased => {
                if self.gpu_present()? != [false; 2] {
                    return Err("GPU functions still present".into());
                }
                self.verify_binding()?;
            }
            Launch { gpu } => {
                let plan = self.plan(door).clone();
                let hostmem = plan.hostmem(gpu);
                if door == Zorin && gpu {
                    self.admit_zorin_vfio(plan.base_memory, 0, hostmem)?;
                }
                if gpu {
                    self.backend.bind_gpu(&plan.gpu)?;
                }
                self.backend.launch(door, &plan, gpu, self.deadline)?;
                if door == Zorin {
                    self.zorin_hostmem = hostmem;
                }
                if gpu && self.peripheral_pair(door)? != [true; 2] {
                    return Err("cold-plug GPU pair missing".into());
                }
            }
            PinAndResume => {
                let plan = self.plan(door);
                let assignment = Assignment {
                    cpus: plan.pins[..plan.base_cpus].to_vec(),
                    memory: plan.base_memory,
                };
                self.backend.priority(door, Priority::BACKGROUND);
                self.pin(door, &assignment.cpus)?;
                self.q(door, "cont", None)?;
                if self.reap(door)? {
                    return Ok(Outcome::ProcessExited);
                }
                self.assignments[door as usize] = Some(assignment);
            }
            Powerdown => {
                self.powerdown(door)?;
                return Ok(Outcome::ProcessExited);
            }
            Quit => {
                self.quit(door)?;
                return Ok(Outcome::ProcessExited);
            }
            AttachGpu(function) => {
                if function == Function::Audio
                    && self.peripheral_pair(Zorin)? == [false; 2]
                    && let Err(reason) = self.admit_zorin_gpu_return()
                {
                    eprintln!("Zorin eGPU return deferred: {reason}");
                    return Ok(Outcome::GpuDeferred);
                }
                self.attach(function)?;
                if function == Function::Graphics {
                    self.resume_zorin_miner();
                }
            }
            GrowMemory => {
                if !self.reap(Door::Windows)? {
                    return Err("Windows QEMU has not exited".into());
                }
                self.grow_memory(self.plans[Zorin as usize].extra_memory)?;
            }
            PlugCpus => self.plug(self.plans[Zorin as usize].pins.len())?,
            ReturnStartupLoan { cpu_loan_attempted } => return self.return_startup_loan(cpu_loan_attempted),
            Reconcile {
                command,
                interrupted,
                previous_owner,
                final_owner,
            } => {
                if command == Command::Start {
                    if !self.reap(door)? {
                        self.backend.kill(door, self.deadline)?;
                        if !self.reap(door)? {
                            return Err("startup child still alive".into());
                        }
                    }
                    if matches!(interrupted, Phase::ReleaseGpu | Phase::StopZorinForGpu) {
                        if !self.reap(Zorin)? {
                            self.resume_zorin_miner();
                        }
                        if self.reap(Zorin)? {
                            return Ok(Outcome::ZorinStoppedForGpu);
                        }
                        return Ok(Outcome::Done);
                    }
                    if door == Door::Windows && self.assignment(Zorin).is_some() {
                        // Each inverse reads current state before changing it.
                        self.restore_zorin(true, previous_owner == Owner::Zorin)?;
                    }
                } else {
                    if !self.reap(door)? {
                        if interrupted == Phase::Powerdown {
                            // Graceful-only shutdown made no resource transfers. Keep
                            // the original running child and let the owner decide.
                            return Ok(Outcome::StopAborted);
                        }
                        // A pending ACPI shutdown or quit may still take effect.
                        return Err("stop still unconfirmed".into());
                    }
                    if door == Door::Windows && self.assignment(Zorin).is_some() {
                        self.restore_zorin(false, final_owner == Owner::Zorin)?;
                    }
                }
            }
        }
        Ok(Outcome::Done)
    }

    fn q(&mut self, door: Door, cmd: &str, args: Option<Value>) -> Result<Value> {
        self.backend.qmp(door, cmd, args, self.deadline)
    }

    fn verify_binding(&mut self) -> Result<()> {
        self.backend.verify_binding(&self.plans[Door::Windows as usize].gpu)
    }

    fn powerdown(&mut self, door: Door) -> Result<()> {
        if self.reap(door)? {
            return Ok(());
        }
        self.release_usb(door);
        // A disconnect can race a successful shutdown. Only exit is authoritative.
        let request = self.q(door, "system_powerdown", None);
        self.wait_exit(door).map_err(|exit| match request {
            Ok(_) => exit,
            Err(error) => format!("system_powerdown: {error}; {exit}"),
        })
    }

    fn quit(&mut self, door: Door) -> Result<()> {
        if self.reap(door)? {
            return Ok(());
        }
        self.release_usb(door);
        let now = self.backend.now();
        let soft_deadline = now + self.deadline.saturating_sub(now) / 2;
        let reply_deadline = now + soft_deadline.saturating_sub(now) / 2;
        let request = self.backend.qmp(door, "quit", None, reply_deadline);
        while !self.reap(door)? && self.backend.now() < soft_deadline {
            self.backend.pause();
        }
        if !self.reap(door)? {
            self.backend.kill(door, self.deadline).map_err(|error| match &request {
                Ok(_) => format!("kill QEMU: {error}"),
                Err(request) => format!("QMP quit: {request}; kill QEMU: {error}"),
            })?;
        }
        if !self.reap(door)? {
            return Err(match request {
                Ok(_) => "quit failed to reap child".into(),
                Err(error) => format!("QMP quit: {error}; QEMU did not exit"),
            });
        }
        Ok(())
    }

    fn wait_exit(&mut self, door: Door) -> Result<()> {
        while !self.reap(door)? {
            if self.backend.now() >= self.deadline {
                return Err("waiting for QEMU exit".into());
            }
            self.backend.pause();
        }
        Ok(())
    }

    fn pin(&mut self, door: Door, pins: &[i64]) -> Result<()> {
        let cpus = self.q(door, "query-cpus-fast", None)?;
        pin_threads(&cpus, pins, &mut |tid, mask| self.backend.affinity(door, tid, mask)).map_err(|e| e.to_string())?;
        let io = self.q(door, "query-iothreads", None)?;
        let threads = io.as_array().ok_or("invalid I/O thread list")?;
        if !threads.iter().any(|thread| thread["id"] == "io0") {
            return Err("missing compiler I/O thread".into());
        }
        for thread in threads {
            self.backend
                .affinity(
                    door,
                    thread_id(thread).map_err(|e| e.to_string())?,
                    &self.plan(door).housekeeping.clone(),
                )
                .map_err(|e| e.to_string())?;
        }
        Ok(())
    }

    fn memory_request(&mut self) -> Result<(u64, u64)> {
        let block = self
            .q(
                Door::Zorin,
                "qom-get",
                Some(json!({"path":"vm0","property":"block-size"})),
            )?
            .as_u64()
            .filter(|&n| n > 0)
            .ok_or("invalid virtio-mem block size")?;
        let requested = self
            .q(
                Door::Zorin,
                "qom-get",
                Some(json!({"path":"vm0","property":"requested-size"})),
            )?
            .as_u64()
            .ok_or("invalid virtio-mem requested size")?;
        Ok((block, requested))
    }

    fn set_memory_request(&mut self, target: u64) -> Result<()> {
        self.q(
            Door::Zorin,
            "qom-set",
            Some(json!({"path":"vm0","property":"requested-size","value":target})),
        )?;
        Ok(())
    }

    fn grow_memory(&mut self, desired: u64) -> Result<()> {
        // Leave time for the reducer and the CPU loan even if a QMP reply stalls.
        let deadline = self.deadline;
        let now = self.backend.now();
        self.deadline = now + GROWTH_QMP_BUDGET.min(deadline.saturating_sub(now) / 2);
        let result = self.request_growth(desired);
        self.deadline = deadline;
        result
    }

    fn admit_zorin_vfio(&self, guest: u64, resident: u64, hostmem: u64) -> Result<()> {
        let available = self
            .backend
            .available_memory()
            .ok_or("host memory telemetry unavailable")?;
        if guest > zorin_guest_ceiling(available, resident, hostmem, true) {
            return Err("Zorin and its eGPU need more host memory to preserve the 4 GiB reserve".into());
        }
        Ok(())
    }

    fn admit_zorin_gpu_return(&mut self) -> Result<()> {
        if self.zorin_hostmem != 0 {
            // The graphics device is fixed at launch. Never add VFIO to a
            // process that can create native-context blob mappings.
            return Err("restart Zorin to use the eGPU with the virgl desktop".into());
        }
        let (_, requested) = self.memory_request()?;
        let actual = self.memory_size()?;
        let base = self.plans[Door::Zorin as usize].base_memory;
        let resident = self.backend.zorin_resident_shmem().min(base.saturating_add(actual));
        self.admit_zorin_vfio(base.saturating_add(actual.max(requested)), resident, self.zorin_hostmem)
    }

    fn request_growth(&mut self, desired: u64) -> Result<()> {
        let (block, requested) = self.memory_request()?;
        let vfio = self.peripheral_pair(Door::Zorin)?.into_iter().any(|present| present);
        let actual = self.memory_size()?;
        let base = self.plans[Door::Zorin as usize].base_memory;
        let resident = self.backend.zorin_resident_shmem().min(base.saturating_add(actual));
        let available = self.backend.available_memory().unwrap_or_default();
        // Credit resident guest shmem only. Firmware may still enable the
        // graphics BAR after this sample, so charge its full size with VFIO.
        let ceiling = zorin_guest_ceiling(available, resident, self.zorin_hostmem, vfio);
        let mut target = desired.min(ceiling.saturating_sub(base)).max(actual) / block * block;
        if target > actual
            && let Err(error) = self
                .backend
                .guard_zorin_growth(available.saturating_sub(GROWTH_GUARD_RESERVE))
        {
            eprintln!("Zorin memory growth skipped: {error}");
            target = actual;
        }
        if requested != target {
            self.set_memory_request(target)?;
        }
        if target < desired {
            eprintln!(
                "Zorin memory target limited by host budget: {} MiB total (configured {} MiB, VFIO {vfio})",
                base.saturating_add(target) >> 20,
                base.saturating_add(desired) >> 20
            );
        }
        // QMP acceptance commits the budget. The driver may still be booting,
        // or may never reach the entire target. Keep the lifecycle independent.
        let now = self.backend.now();
        self.pending_growth = (actual != target).then_some(PendingGrowth {
            target,
            next_sample: now + Duration::from_secs(2),
            expires: now + Duration::from_secs(120),
        });
        if self.pending_growth.is_some() && now < self.deadline {
            self.sample_growth(self.deadline);
        }
        Ok(())
    }

    pub(crate) fn growth_refresh_due(&self) -> bool {
        self.pending_growth
            .as_ref()
            .is_some_and(|growth| self.backend.now() >= growth.next_sample)
    }

    pub(crate) fn refresh_growth(&mut self) {
        self.sample_growth(self.backend.now() + Duration::from_millis(300));
    }

    fn sample_growth(&mut self, deadline: Duration) {
        let Some(mut growth) = self.pending_growth.take() else {
            return;
        };
        let action_deadline = std::mem::replace(&mut self.deadline, deadline);
        let actual = self.memory_size();
        let now = self.backend.now();
        let settled = actual.is_ok_and(|actual| {
            if actual >= growth.target {
                return true;
            }
            let pressure = self
                .backend
                .available_memory()
                .is_none_or(|available| available < HOST_RESERVE);
            let stop = pressure || now >= growth.expires;
            if stop && self.set_memory_request(actual).is_ok() {
                eprintln!(
                    "Zorin memory growth settled at {} MiB extra (host pressure: {pressure})",
                    actual >> 20
                );
                return true;
            }
            false
        });
        if !settled {
            growth.next_sample = now + Duration::from_secs(2);
            self.pending_growth = Some(growth);
        }
        self.deadline = action_deadline;
    }

    fn memory(&mut self, desired: u64) -> Result<()> {
        use Door::Zorin;
        self.pending_growth = None;
        let (block, requested) = self.memory_request()?;
        let actual = self.memory_size()?;
        if desired > actual {
            return self.grow_memory(desired);
        }
        let target = desired / block * block;
        if requested != target {
            self.set_memory_request(target)?;
        }
        if actual == target && self.memory_size()? == target {
            return Ok(());
        }
        // Leave most of the action deadline for the steps after the shrink.
        let patience = SHRINK_SETTLE.min(self.deadline.saturating_sub(self.backend.now()) / 4);
        loop {
            let settle = self.deadline.min(self.backend.now() + patience);
            let waited = self.backend.event(
                Zorin,
                &mut |e| {
                    e["event"] == "MEMORY_DEVICE_SIZE_CHANGE"
                        && (e["data"]["id"] == "vm0" || e["data"]["qom-path"] == "/machine/peripheral/vm0")
                },
                settle,
            );
            let size = self.memory_size()?;
            if size == target {
                return Ok(());
            }
            // Unmovable pages in ZONE_NORMAL blocks keep a few MiB plugged; a shrink that
            // progressed and then stalled that close to the target is done.
            // shortfall: no host free-memory check, add one if SHRINK_SLACK ever grows.
            if waited.is_err() && size < actual && size.checked_sub(target).is_some_and(|rest| rest <= SHRINK_SLACK) {
                return Ok(());
            }
            if let Err(error) = waited
                && self.backend.now() >= self.deadline
            {
                return Err(error);
            }
        }
    }

    fn memory_size(&mut self) -> Result<u64> {
        use Door::Zorin;
        let devices = self.q(Zorin, "query-memory-devices", None)?;
        let device = devices
            .as_array()
            .and_then(|list| {
                list.iter()
                    .find(|d| d["type"] == "virtio-mem" && d["data"]["id"] == "vm0")
            })
            .ok_or("missing vm0 memory device")?;
        let actual = device["data"]["size"].as_u64().ok_or("invalid virtio-mem size")?;
        if let Some(assignment) = &mut self.assignments[Zorin as usize] {
            assignment.memory = self.plans[Zorin as usize]
                .base_memory
                .checked_add(actual)
                .ok_or("invalid total memory")?;
        }
        Ok(actual)
    }

    fn deleted(&mut self, door: Door, id: &str) -> Result<()> {
        let path = format!("/machine/peripheral/{id}");
        self.backend.event(
            door,
            &mut |e| e["event"] == "DEVICE_DELETED" && e["data"]["device"] == id && e["data"]["path"] == path,
            self.deadline,
        )?;
        Ok(())
    }

    fn gpu_present(&mut self) -> Result<[bool; 2]> {
        self.pci_pair(Door::Zorin)
    }

    /// Cold-plugged devices of a paused (-S) guest: firmware has not numbered the buses yet, so
    /// query-pci shows nothing behind a root port. QOM lists every realized -device by id.
    pub(crate) fn peripheral_pair(&mut self, door: Door) -> Result<[bool; 2]> {
        let reply = self.q(door, "qom-list", Some(json!({"path":"/machine/peripheral"})))?;
        let mut present = [false; 2];
        for entry in reply.as_array().ok_or("invalid QOM peripheral list")? {
            for function in GPU {
                if entry["name"] == gpu_id(function) {
                    present[function as usize] = true;
                }
            }
        }
        Ok(present)
    }

    fn pci_pair(&mut self, door: Door) -> Result<[bool; 2]> {
        let reply = self.q(door, "query-pci", None)?;
        let mut present = [false; 2];
        for bus in reply.as_array().ok_or("invalid PCI bus list")? {
            scan_pci(&bus["devices"], &mut present)?;
        }
        Ok(present)
    }

    fn attach(&mut self, function: Function) -> Result<()> {
        let index = function as usize;
        if self.gpu_present()?[index] {
            return Ok(());
        }
        self.verify_binding()?;
        self.add_gpu_function(Door::Zorin, function)
    }

    fn add_gpu_function(&mut self, door: Door, function: Function) -> Result<()> {
        let index = function as usize;
        let mut args = json!({
            "driver":"vfio-pci", "id":gpu_id(function), "bus": GPU_PORT,
            "addr": if function == Function::Audio { "0x0.1" } else { "0x0.0" },
            "host": self.plans[door as usize].gpu[index],
        });
        if function == Function::Graphics {
            args["multifunction"] = json!(true);
            args["rombar"] = json!(0);
        }
        self.q(door, "device_add", Some(args))?;
        if !self.peripheral_pair(door)?[index] {
            return Err(format!("{} missing after device_add", gpu_id(function)));
        }
        Ok(())
    }

    fn slots(&mut self) -> Result<Vec<Value>> {
        let plan = &self.plans[Door::Zorin as usize];
        let count = plan.pins.len();
        let reply = self.q(Door::Zorin, "query-hotpluggable-cpus", None)?;
        let mut slots = reply.as_array().ok_or("invalid hotplug slot list")?.clone();
        if slots.len() != count
            || slots.iter().any(|slot| {
                slot["vcpus-count"] != 1
                    || !slot["type"].is_string()
                    || ["socket-id", "core-id", "thread-id"]
                        .iter()
                        .any(|key| !slot["props"][key].is_u64())
            })
        {
            return Err("unexpected QEMU hotplug topology".into());
        }
        let topology = |slot: &Value| {
            let props = &slot["props"];
            ["socket-id", "die-id", "cluster-id", "core-id", "thread-id"].map(|key| props[key].as_u64())
        };
        slots.sort_by_key(topology);
        if slots.windows(2).any(|p| topology(&p[0]) == topology(&p[1])) {
            return Err("duplicate hotplug topology".into());
        }
        Ok(slots)
    }

    fn unplug(&mut self) -> Result<()> {
        use Door::Zorin;
        let base = self.plans[Zorin as usize].base_cpus;
        for (index, slot) in self.slots()?.iter().enumerate().skip(base).rev() {
            if slot["qom-path"].is_null() {
                continue;
            }
            let id = format!("loan-cpu-{index}");
            if slot["qom-path"] != format!("/machine/peripheral/{id}") {
                return Err("unknown loan CPU".into());
            }
            self.cpu_eject_unconfirmed = true;
            self.q(Zorin, "device_del", Some(json!({"id":id})))?;
            self.deleted(Zorin, &id)?;
            self.cpu_eject_unconfirmed = false;
        }
        if self.slots()?[base..].iter().any(|s| !s["qom-path"].is_null()) {
            return Err("loan CPUs still present".into());
        }
        self.confirm_zorin_pins(base)
    }

    fn confirm_zorin_pins(&mut self, count: usize) -> Result<()> {
        let plan = &self.plans[Door::Zorin as usize];
        let pins = plan.pins[..count].to_vec();
        // After unplug confirmation, shrink before Windows starts. On growth, admit the
        // new CPUs before pinning their vCPU threads and resuming the guest.
        self.backend.cpuset(Door::Zorin, &plan.allowed_cpus(&pins));
        self.pin(Door::Zorin, &pins)?;
        if let Some(assignment) = &mut self.assignments[Door::Zorin as usize] {
            assignment.cpus = pins;
        }
        Ok(())
    }

    fn plug(&mut self, count: usize) -> Result<()> {
        use Door::Zorin;
        let base = self.plans[Zorin as usize].base_cpus;
        let slots = self.slots()?;
        let missing: Vec<_> = slots
            .iter()
            .enumerate()
            .take(count)
            .skip(base)
            .filter(|(_, s)| s["qom-path"].is_null())
            .collect();
        if missing.is_empty() {
            return self.confirm_zorin_pins(count);
        }
        self.q(Zorin, "stop", None)?;
        for (index, slot) in missing {
            let mut props = slot["props"].clone();
            props["driver"] = slot["type"].clone();
            props["id"] = json!(format!("loan-cpu-{index}"));
            self.q(Zorin, "device_add", Some(props))?;
        }
        self.confirm_zorin_pins(count)?;
        self.q(Zorin, "cont", None)?;
        Ok(())
    }

    fn return_startup_loan(&mut self, cpu_loan_attempted: bool) -> Result<Outcome> {
        use Door::Zorin;
        if self.reap(Zorin)? {
            return Ok(Outcome::ProcessExited);
        }

        let end = self.deadline;
        let now = self.backend.now();
        let quarter = end.saturating_sub(now) / 4;
        let mut retry_resume = false;
        if cpu_loan_attempted {
            // Hotplug can leave QEMU paused. Resume before requesting guest offlining.
            self.deadline = now + quarter;
            retry_resume = self.q(Zorin, "cont", None).is_err();
            self.deadline = now + quarter * 2;
        }
        if let Err(error) = self.memory(0) {
            eprintln!("Zorin startup loan memory rollback: {error}");
        }
        if cpu_loan_attempted {
            self.deadline = now + quarter * 3;
            if let Err(error) = self.unplug() {
                eprintln!("Zorin startup loan CPU rollback: {error}");
            }
        }
        self.deadline = end;
        if self.reap(Zorin)? {
            return Ok(Outcome::ProcessExited);
        }
        if retry_resume {
            self.q(Zorin, "cont", None)?;
        }
        Ok(Outcome::Done)
    }

    fn restore_zorin(&mut self, startup_rollback: bool, restore_gpu: bool) -> Result<()> {
        let plan = &self.plans[Door::Zorin as usize];
        let (memory, count) = match self.prior_zorin.as_ref().filter(|_| startup_rollback) {
            Some(prior) => (prior.memory - plan.base_memory, prior.cpus.len()),
            None => (plan.extra_memory, plan.pins.len()),
        };
        if restore_gpu {
            let present = self.gpu_present()?;
            if self.gpu_eject_unconfirmed {
                // A still-present function may be ejected later. Retain the lease
                // quarantine until absence or the outstanding events can be proved.
                if present != [false; 2] {
                    self.memory(memory)?;
                    self.plug(count)?;
                    return Err("GPU eject may still complete".into());
                }
                self.gpu_eject_unconfirmed = false;
            }
            if !present[0] && present[1] {
                return Err("graphics present without audio; cannot attach safely".into());
            }
            if present == [false; 2] {
                self.admit_zorin_gpu_return()?;
            }
            for function in GPU {
                self.attach(function)?;
            }
            self.resume_zorin_miner();
        }
        self.memory(memory)?;
        if self.cpu_eject_unconfirmed {
            return Err("CPU eject may still complete".into());
        }
        self.plug(count)?;
        if self.q(Door::Zorin, "query-status", None)?["status"] == "paused" {
            self.q(Door::Zorin, "cont", None)?;
        }
        Ok(())
    }
}

fn door_epp(profile: Option<PowerProfile>, door: Door, on_ac: bool, hidden: bool) -> &'static str {
    if let Some(profile) = profile {
        return match (profile, hidden) {
            (PowerProfile::PowerSaver, _) => "power",
            (_, true) => "balance_power",
            (PowerProfile::Balanced, false) => "balance_performance",
            (PowerProfile::Performance, false) => "performance",
        };
    }
    match (on_ac, hidden, door) {
        (true, false, Door::Windows) => "performance",
        (true, false, Door::Zorin) => "balance_performance",
        _ => "balance_power",
    }
}

fn scan_pci(devices: &Value, present: &mut [bool; 2]) -> Result<()> {
    for device in devices.as_array().ok_or("invalid PCI device list")? {
        for function in GPU {
            if device["qdev_id"] == gpu_id(function) {
                present[function as usize] = true;
            }
        }
        if let Some(children) = device["pci_bridge"].get("devices") {
            scan_pci(children, present)?;
        }
    }
    Ok(())
}

mod local;
pub use local::{GpuSelector, LocalBackend};

#[cfg(test)]
pub(crate) mod tests;
