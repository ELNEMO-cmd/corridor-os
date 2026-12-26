mod usb;
mod zorin_import;
mod zorin_repair;

use crate::{
    appearance::Appearance,
    eco::Eco,
    effects::{Assignment, Backend, Effects, PowerProfile, host_memory_headroom},
    host_power::HostPower,
    state::{Action, Command, Door, DoorState, Operation, Outcome, Owner, StopMode, Supervisor},
};
use serde_json::{Value, json};
use std::{
    collections::VecDeque,
    io,
    path::PathBuf,
    thread::JoinHandle,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};

pub type Request = Value;
pub type Reply = Value;

const POWER_INTERVAL: Duration = Duration::from_secs(1);
const DOORS: [Door; 2] = [Door::Zorin, Door::Windows];

#[derive(Default)]
struct Producer {
    generation: u64,
    frame: bool,
    input: bool,
}

type DoorResult = (Action, Outcome, Option<String>);
type Worker<B> = JoinHandle<(Effects<B>, Option<DoorResult>)>;
#[derive(Clone, Copy)]
struct FocusRequest {
    door: Door,
    allow_mapped_viewer: bool,
}

type Focus = Box<dyn FnMut(Door) -> io::Result<()>>;
type Notify = Box<dyn FnMut(&str)>;

pub struct Runtime<B> {
    state: Supervisor,
    eco: Option<Eco>,
    effects: Option<Effects<B>>,
    worker: Option<Worker<B>>,
    next: Option<Action>,
    clock: Instant,
    assignments: [Option<Assignment>; 2],
    windows_wide: bool,
    wide_available: bool,
    producers: [Producer; 2],
    foreground: Option<Door>,
    requested_focus: Option<FocusRequest>,
    mapped_viewers: [bool; 2],
    /// The guest agent answered since the door last started; until then the bar shows it loading.
    booted: [bool; 2],
    power_check: Option<(Instant, Option<Door>)>,
    pending_power_profile: Option<PowerProfile>,
    host_power: Option<HostPower>,
    appearance: Option<Appearance>,
    zorin_import: Option<zorin_import::ZorinImport>,
    zorin_repair: Option<zorin_repair::ZorinRepair>,
    focus: Focus,
    notify: Notify,
    last_error: Option<Value>,
    /// The latest sway workspace, applied once no worker holds the effects.
    workspace: Option<Option<Door>>,
    gpu_unavailable: Option<String>,
    /// Doors to start one at a time once no transaction runs: autostart, then guest reboots.
    starts: VecDeque<Door>,
    restore_handoff_zorin: bool,
    shutting_down: bool,
    stops: [bool; 2],
    restarting: Option<(Door, u64)>,
    usb: usb::UsbControl,
    ultra_windows_transaction: Option<u64>,
    ultra_windows_error: Option<String>,
    door_errors: [Option<String>; 2],
    focus_errors: [Option<String>; 2],
}

impl<B: Backend + Send + 'static> Runtime<B> {
    pub fn new(effects: Effects<B>, timeout: Duration, focus: impl FnMut(Door) -> io::Result<()> + 'static) -> Self {
        Self::from_parts(Supervisor::new(timeout), effects, focus)
    }

    pub(crate) fn from_parts(
        state: Supervisor,
        effects: Effects<B>,
        focus: impl FnMut(Door) -> io::Result<()> + 'static,
    ) -> Self {
        let clock = Instant::now() - effects.backend.now();
        let assignments = DOORS.map(|door| effects.assignment(door).cloned());
        let windows_wide = effects.windows_wide();
        let wide_available = effects.wide_windows_extra_memory().is_some();
        let gpu_unavailable = effects.resolve_gpu().err();
        let epoch = SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default();
        let seed = (epoch.as_micros() as u64) & ((1 << 52) - 1);
        let producers = DOORS.map(|door| Producer {
            generation: seed + u64::from(state.state(door) == DoorState::Running),
            ..Producer::default()
        });
        Self {
            state,
            eco: None,
            effects: Some(effects),
            worker: None,
            next: None,
            clock,
            assignments,
            windows_wide,
            wide_available,
            producers,
            foreground: None,
            power_check: None,
            pending_power_profile: None,
            host_power: None,
            appearance: None,
            zorin_import: None,
            zorin_repair: None,
            requested_focus: None,
            mapped_viewers: [false; 2],
            booted: [false; 2],
            focus: Box::new(focus),
            notify: Box::new(|_| {}),
            last_error: None,
            workspace: None,
            gpu_unavailable,
            starts: VecDeque::new(),
            restore_handoff_zorin: false,
            shutting_down: false,
            stops: [false; 2],
            restarting: None,
            usb: usb::UsbControl::default(),
            ultra_windows_transaction: None,
            ultra_windows_error: None,
            door_errors: [None, None],
            focus_errors: [None, None],
        }
    }

    pub fn with_eco(mut self, eco: Eco) -> Self {
        self.eco = Some(eco);
        self
    }

    /// Start these doors in order, each after the previous one is running or has failed.
    pub fn with_autostart(mut self, doors: impl IntoIterator<Item = Door>) -> Self {
        self.starts.extend(doors);
        self
    }

    pub fn with_egpu_when_free(mut self, allowed: bool) -> Self {
        self.state.set_egpu_when_free(allowed);
        self
    }

    pub fn with_notify(mut self, notify: impl FnMut(&str) + 'static) -> Self {
        self.notify = Box::new(notify);
        self
    }

    pub fn with_host_power(mut self, mut power: HostPower) -> Self {
        self.pending_power_profile = power.restore();
        self.host_power = Some(power);
        self
    }

    pub fn with_appearance(mut self, appearance: Appearance) -> Self {
        self.appearance = Some(appearance);
        self
    }

    pub fn with_zorin_import(mut self, job: impl Fn(Option<u32>) -> Reply + Send + Sync + 'static) -> Self {
        self.zorin_import = Some(zorin_import::ZorinImport::new(job));
        self
    }

    fn importing_zorin(&self) -> bool {
        self.zorin_import.as_ref().is_some_and(|import| import.active())
    }

    pub fn with_zorin_repair(
        mut self,
        marker: PathBuf,
        replay: impl Fn() -> Result<(), String> + Send + Sync + 'static,
    ) -> Self {
        self.zorin_repair = Some(zorin_repair::ZorinRepair::new(marker, replay));
        self
    }

    fn repairing_zorin(&self) -> bool {
        self.zorin_repair.as_ref().is_some_and(|repair| repair.active())
    }

    fn zorin_recovery_block(&self) -> Option<&'static str> {
        if self.repairing_zorin() {
            Some("Wait for Zorin disk recovery to finish before starting the door.")
        } else if self.zorin_repair.as_ref().is_some_and(|repair| repair.needed()) {
            Some("Zorin was not shut down cleanly. Open Settings → Zorin disk to recover its journal.")
        } else {
            None
        }
    }

    /// Apply the legacy menu's choice through the same policy and state directory.
    pub fn choose_power_profile(&mut self, profile: PowerProfile) {
        if let Some(power) = &self.host_power
            && let Err(error) = power.save_profile(profile)
        {
            eprintln!("Save power mode: {error}");
        }
        self.pending_power_profile = Some(profile);
    }

    /// Host is shutting down: ask every running door to power down, drop queued starts.
    /// Call again (with `poll`) while a door is up or a Zorin job holds the disk.
    pub fn shut_down_doors(&mut self) -> bool {
        self.shutting_down = true;
        self.restarting = None;
        self.starts.clear();
        let mut up = self.importing_zorin() || self.repairing_zorin();
        for door in DOORS {
            match self.state.state(door) {
                DoorState::Stopped | DoorState::Failed => {}
                DoorState::Stopping => up = true,
                DoorState::Starting | DoorState::Running => {
                    up = true;
                    if !self.stops[door as usize] {
                        self.dispatch(json!({"command":"stop","door":door_name(door)}));
                    }
                }
            }
        }
        up
    }

    pub fn observe_workspace(&mut self, door: Option<Door>) {
        self.workspace = Some(door);
    }

    pub fn observe_viewer(&mut self, door: Door, mapped: bool) {
        if matches!(self.state.state(door), DoorState::Starting | DoorState::Running) {
            self.mapped_viewers[door as usize] = mapped;
        }
    }

    /// Apply a kiosk door request. Starting a door also queues focus when its viewer is ready.
    pub fn door_key(&mut self, door: Door, open: bool) {
        let name = door_name(door);
        self.focus_errors[door as usize] = None;
        let state = self.state.state(door);
        if open && state == DoorState::Running {
            self.requested_focus = None;
        }
        let down = matches!(state, DoorState::Stopped | DoorState::Failed);
        let reply = match (open, down) {
            (true, true) => {
                // Boots stay off-screen: the bar shows the door loading and Ultra stays in front.
                self.dispatch_request(json!({"command":"start","door":name}), false)
            }
            (true, false) if self.stops[door as usize] => {
                self.dispatch_request(json!({"command":"start","door":name}), false)
            }
            (true, false) => return,
            (false, _) => self.dispatch_request(json!({"command":"stop","door":name}), false),
        };
        if let Some(reason) = reply["error"].as_str() {
            self.reject_ui_request(door, if open { "open" } else { "close" }, reason);
        }
    }

    /// The current boot to probe, if its guest agent has not answered yet.
    pub fn boot_probe_generation(&self, door: Door) -> Option<u64> {
        (self.state.state(door) == DoorState::Running && !self.booted[door as usize])
            .then_some(self.producers[door as usize].generation)
    }

    pub fn set_booted(&mut self, door: Door, generation: u64) {
        if self.boot_probe_generation(door) == Some(generation) {
            self.booted[door as usize] = true;
        }
    }

    /// Start a stopped door in the background; the screen stays where it is.
    pub fn door_start(&mut self, door: Door) {
        if !matches!(self.state.state(door), DoorState::Stopped | DoorState::Failed) && !self.stops[door as usize] {
            return;
        }
        if door == Door::Zorin
            && let Some(reason) = self.zorin_recovery_block()
        {
            self.reject_ui_request(door, "open", reason);
            return;
        }
        self.focus_errors[door as usize] = None;
        if self.next.is_some() || matches!(self.state.owner(), Owner::InTransit(_)) {
            // Another door is mid-transaction; poll starts queued doors one at a time.
            if !self.starts.contains(&door) {
                self.starts.push_back(door);
            }
            return;
        }
        let reply = self.dispatch_request(json!({"command":"start","door":door_name(door)}), false);
        if let Some(reason) = reply["error"].as_str() {
            self.reject_ui_request(door, "open", reason);
        }
    }

    /// Start both doors like boot autostart: Windows first at its normal size, then Zorin.
    /// Starting Zorin first would let it grow into Windows's memory.
    pub fn door_start_both(&mut self) {
        if let Some(reason) = self.zorin_recovery_block() {
            self.reject_ui_request(Door::Zorin, "open", reason);
            return;
        }
        let down = |state| matches!(state, DoorState::Stopped | DoorState::Failed);
        if !down(self.state.state(Door::Windows)) {
            self.door_start(Door::Zorin);
            return;
        }
        self.starts.retain(|&queued| queued != Door::Windows);
        self.starts.push_back(Door::Windows);
        if down(self.state.state(Door::Zorin)) && !self.starts.contains(&Door::Zorin) {
            self.starts.push_back(Door::Zorin);
        }
        self.focus_errors = [None, None];
    }

    pub fn door_tick(&mut self, door: Door, open: bool, focus_viewer: impl FnOnce(Door) -> io::Result<()>) {
        if open && self.state.state(door) == DoorState::Stopping {
            self.reject_ui_request(door, "open", "door is shutting down");
            return;
        }
        if open && self.state.state(door) == DoorState::Starting {
            return;
        }
        self.door_key(door, open);
        if open
            && self.state.state(door) == DoorState::Running
            && self.booted[door as usize]
            && let Err(failure) = focus_viewer(door)
        {
            self.observe_focus_result(door, Err(failure));
        }
    }

    pub fn observe_focus_result(&mut self, door: Door, result: Result<(), impl std::fmt::Display>) {
        if let Err(failure) = result {
            let reason = failure.to_string();
            self.record_error(door, "switch", "focus viewer", &reason);
            if matches!(self.state.state(door), DoorState::Starting | DoorState::Running) {
                self.focus_errors[door as usize] = Some(format!("Switch · focus viewer: {reason}"));
            }
        } else {
            self.focus_errors[door as usize] = None;
        }
    }

    fn reject_ui_request(&mut self, door: Door, action: &str, reason: &str) {
        self.record_error(door, action, "request", reason);
    }

    fn record_error(&mut self, door: Door, action: &str, step: &str, reason: &str) {
        let door = door_name(door);
        eprintln!("door={door} action={action} step={step} failed: {reason}");
        let timestamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs_f64();
        self.last_error = Some(json!({"door":door,"action":action,"step":step,"reason":reason,"timestamp":timestamp}));
    }

    fn lifecycle_error(&mut self, door: Door, command: Command, step: &str, reason: &str) {
        let action = command_name(command);
        self.record_error(door, action, step, reason);
        let message = format!("{action} · {step}: {reason}");
        let error = &mut self.door_errors[door as usize];
        if let Some(first) = error {
            first.push('\n');
            first.push_str(&message);
        } else {
            *error = Some(message);
        }
    }

    /// Preflight, stop Ultra, and reserve the wide Windows start on the control thread.
    pub fn ultra_windows_tick(&mut self) -> Reply {
        match self.start_windows_from_ultra() {
            Ok(reply) => {
                self.ultra_windows_error = None;
                reply
            }
            Err(reason) => {
                let reply = error(&reason);
                self.record_error(Door::Windows, "start", "Ultra preflight", &reason);
                self.ultra_windows_error = Some(reason);
                reply
            }
        }
    }

    fn start_windows_from_ultra(&mut self) -> Result<Reply, String> {
        if self.starts.contains(&Door::Zorin)
            || !matches!(self.state.state(Door::Zorin), DoorState::Stopped | DoorState::Failed)
        {
            return Err("Zorin must be closed with no queued start".into());
        }
        let (Some(effects), None, None) = (&self.effects, &self.worker, &self.next) else {
            return Err("lifecycle transaction busy".into());
        };
        if self.state.owner() != Owner::Host
            || !matches!(self.state.state(Door::Windows), DoorState::Stopped | DoorState::Failed)
        {
            return Err("Windows must be closed and the GPU lease must be available".into());
        }
        let extra = effects
            .wide_windows_extra_memory()
            .ok_or("wide Windows plan unavailable")?;
        if !host_memory_headroom(&effects.backend).is_some_and(|headroom| headroom >= extra) {
            return Err("Wide Windows needs 4 GiB of host memory headroom".into());
        }
        effects.check_doors_closed().map_err(|failure| failure.to_string())?;
        let eco = self.eco.as_ref().ok_or("ultra power mode unavailable")?;
        if !eco.active().map_err(|failure| failure.to_string())? {
            return Err("ultra power mode is not active".into());
        }

        eco.off().map_err(|failure| failure.to_string())?;
        // The usual start path confirms Ultra is off and selects the wide plan.
        let reply = self.dispatch_request(json!({"command":"start","door":"windows"}), true);
        if let Some(reason) = reply["error"].as_str() {
            return Err(reason.to_owned());
        }
        self.starts.retain(|&door| door != Door::Windows);
        self.ultra_windows_transaction = self.next.map(|action| action.ticket.transaction);
        Ok(self.dispatch(json!({"command":"show","door":"windows"})))
    }

    /// Hot-plug the eGPU into the running Windows door, or eject it from its owner.
    /// Runs on the control thread, serialized with lifecycle workers.
    fn gpu(&mut self, action: Option<&str>) -> Result<Reply, String> {
        if !matches!(action, Some("attach" | "detach")) {
            return Err("expected gpu attach or detach".into());
        }
        let (Some(effects), None, None) = (self.effects.as_mut(), &self.worker, &self.next) else {
            return Err("lifecycle transaction busy".into());
        };
        let owner = self.state.owner();
        if action == Some("attach") {
            if owner == Owner::Windows {
                return Ok(json!({"ok":true,"changed":false}));
            }
            if owner != Owner::Host || self.state.state(Door::Windows) != DoorState::Running {
                return Err("the eGPU attaches only to a running Windows door".into());
            }
            effects.attach_windows_gpu()?;
            self.state.set_gpu_owner(Owner::Windows);
            self.gpu_unavailable = None;
            (self.notify)("eGPU attached to Windows");
            return Ok(json!({"ok":true,"changed":true}));
        }
        let door = match owner {
            Owner::Windows => Door::Windows,
            Owner::Zorin => Door::Zorin,
            Owner::InTransit(_) => return Err("lifecycle transaction busy".into()),
            Owner::Host => {
                (self.notify)("eGPU is not in use: safe to unplug");
                return Ok(json!({"ok":true,"changed":false}));
            }
        };
        if let Err(failure) = effects.detach_running_gpu(door) {
            (self.notify)("eGPU detach failed: do not unplug");
            return Err(failure);
        }
        self.state.set_gpu_owner(Owner::Host);
        (self.notify)("eGPU detached: safe to unplug");
        Ok(json!({"ok":true,"changed":true}))
    }

    fn eco(&mut self, action: Option<&str>) -> io::Result<Reply> {
        let eco = self
            .eco
            .as_ref()
            .ok_or_else(|| io::Error::other("ultra power mode unavailable"))?;
        match action {
            Some("on") => {
                if self.worker.is_some()
                    || self.next.is_some()
                    || self.state.owner() != Owner::Host
                    || DOORS
                        .iter()
                        .any(|&door| !matches!(self.state.state(door), DoorState::Stopped | DoorState::Failed))
                {
                    return Err(io::Error::other(
                        "close the Zorin and Windows doors before enabling ultra power mode",
                    ));
                }
                self.effects.as_ref().unwrap().check_doors_closed()?;
                eco.on()?;
            }
            Some("off") => eco.off()?,
            Some("status") => {}
            _ => return Err(io::Error::other("expected eco on, off or status")),
        }
        eco.status()
    }

    fn power(&mut self, request: &Request) -> Result<Reply, String> {
        let power = self.host_power.as_mut().ok_or("Host power settings are unavailable.")?;
        let choice = &request["value"];
        match request["action"].as_str() {
            Some("status") => {}
            Some("fan") => power.set_fan(choice, self.state.state(Door::Windows))?,
            Some("charge") => power.set_charge(choice)?,
            Some("profile") => {
                let profile = power.profile_choice(choice)?;
                let effects = self.effects.as_mut().ok_or("A door is busy. Try again in a moment.")?;
                let previous = effects.replace_power_profile(Some(profile));
                let result = effects
                    .refresh_power(self.foreground)
                    .map_err(|error| format!("Set power profile: {error}"))
                    .and_then(|()| {
                        power
                            .save_profile(profile)
                            .map_err(|error| format!("Save power profile: {error}"))
                    });
                if let Err(error) = result {
                    effects.replace_power_profile(previous);
                    if let Err(rollback) = effects.refresh_power(self.foreground) {
                        eprintln!("Restore power policy after a profile change failed: {rollback}");
                    }
                    return Err(error);
                }
                self.pending_power_profile = None;
            }
            _ => return Err("Choose status, profile, fan, or charge.".into()),
        }
        Ok(power.status())
    }

    /// Whitelisted host door actions. Target the observed generation so a
    /// confirmation cannot shut down a replacement guest.
    pub(crate) fn door_panel_action(&mut self, request: Request) -> Reply {
        let Some(door) = request["door"].as_str().and_then(parse_door) else {
            return error("Choose Zorin or Windows.");
        };
        let Some(action) = request["action"].as_str() else {
            return error("Choose a door action.");
        };
        let confirmed = matches!(action, "stop" | "restart" | "force-off");
        if request
            .as_object()
            .is_none_or(|fields| fields.len() != 4 + usize::from(confirmed))
            || (confirmed && request["confirmed"].as_bool() != Some(true))
        {
            return error("Confirm the door action.");
        }
        let generation = self.producers[door as usize].generation;
        if request["generation"].as_u64() != Some(generation) {
            return error("The door changed. Choose an action again.");
        }
        let state = self.state.state(door);
        let down = matches!(state, DoorState::Stopped | DoorState::Failed);
        let name = door_name(door);
        match action {
            "start" if down => self.dispatch(json!({"command":"start","door":name})),
            "full-power" if door == Door::Windows && down => self.ultra_windows_tick(),
            "attach-gpu" if door == Door::Windows && state == DoorState::Running => {
                self.gpu(Some("attach")).unwrap_or_else(|failure| error(&failure))
            }
            "detach-gpu"
                if door == Door::Windows && state == DoorState::Running && self.state.owner() == Owner::Windows =>
            {
                self.gpu(Some("detach")).unwrap_or_else(|failure| error(&failure))
            }
            "stop" | "restart" | "force-off" if state == DoorState::Running => {
                let mode = if action == "force-off" {
                    StopMode::Force
                } else {
                    StopMode::Graceful
                };
                if self.worker.is_some() || self.next.is_some() {
                    return error("A door is busy. Try again in a moment.");
                }
                let Ok(Some(step)) =
                    self.state
                        .request_with_stop_mode(door, Command::Stop, self.clock.elapsed(), true, mode)
                else {
                    return error("A door is busy or its GPU lease is unavailable.");
                };
                self.starts.retain(|&queued| queued != door);
                self.stops[door as usize] = false;
                self.restarting = (action == "restart").then_some((door, step.ticket.transaction));
                self.accept_action(step, Command::Stop);
                json!({"ok":true,"state":"stopping"})
            }
            _ => error("This action is unavailable in the current door state."),
        }
    }

    fn accept_action(&mut self, action: Action, command: Command) {
        let door = action.door;
        eprintln!(
            "door={} action={} started transaction={}",
            door_name(door),
            command_name(command),
            action.ticket.transaction
        );
        self.door_errors[door as usize] = None;
        self.focus_errors[door as usize] = None;
        self.next = Some(action);
        self.invalidate(door);
    }

    pub fn dispatch(&mut self, request: Request) -> Reply {
        let lifecycle = match request["command"].as_str() {
            Some("start") => Some("start"),
            Some("stop") => Some("stop"),
            _ => None,
        };
        let door = request["door"].as_str().and_then(parse_door);
        let reply = self.dispatch_request(request, false);
        if let (Some(door), Some(action), Some(reason)) = (door, lifecycle, reply["error"].as_str()) {
            self.record_error(door, action, "request", reason);
        }
        reply
    }

    fn dispatch_request(&mut self, request: Request, require_wide: bool) -> Reply {
        let Some(command) = request["command"].as_str() else {
            return error("expected command");
        };
        if command == "status" {
            return self.status();
        }
        if command == "usb" {
            return self.usb.request(&request);
        }
        if command == "eco" {
            return self
                .eco(request["action"].as_str())
                .unwrap_or_else(|failure| error(&failure.to_string()));
        }
        if command == "gpu" {
            return self
                .gpu(request["action"].as_str())
                .unwrap_or_else(|failure| error(&failure));
        }
        if command == "brightness" {
            return self
                .host_power
                .as_ref()
                .ok_or("Panel brightness is unavailable.".into())
                .and_then(|power| power.brightness(&request))
                .unwrap_or_else(|failure| error(&failure));
        }
        if command == "power" {
            return self.power(&request).unwrap_or_else(|failure| error(&failure));
        }
        if command == "appearance" {
            return self
                .appearance
                .as_ref()
                .ok_or("Persistent appearance settings are unavailable.".into())
                .and_then(|appearance| appearance.request(&request))
                .unwrap_or_else(|failure| error(&failure));
        }
        if command == "zorin-recovery" {
            let stopped = matches!(self.state.state(Door::Zorin), DoorState::Stopped | DoorState::Failed)
                && !self.starts.contains(&Door::Zorin)
                && !self.importing_zorin()
                && matches!(self.state.owner(), Owner::Host | Owner::Windows);
            return self.zorin_repair.as_mut().map_or_else(
                || error("Zorin disk recovery is unavailable on this host."),
                |repair| repair.request(&request, stopped),
            );
        }
        if command == "zorin-import" {
            if self.repairing_zorin() {
                return error("Wait for Zorin disk recovery to finish before importing.");
            }
            let stopped = matches!(self.state.state(Door::Zorin), DoorState::Stopped | DoorState::Failed)
                && !self.starts.contains(&Door::Zorin)
                && !matches!(self.state.owner(), Owner::InTransit(_));
            return self.zorin_import.as_mut().map_or_else(
                || error("Import from Zorin is unavailable on this host."),
                |import| import.request(&request, stopped),
            );
        }
        if command == "start"
            && let Some(eco) = &self.eco
        {
            match eco.active() {
                Ok(true) => return error("turn ultra power mode off before starting a door"),
                Err(failure) => return error(&format!("cannot check ultra power mode: {failure}")),
                Ok(false) => {}
            }
        }
        let Some(door) = request["door"].as_str().and_then(parse_door) else {
            return error("expected door zorin or windows");
        };
        if command == "start"
            && door == Door::Zorin
            && let Some(reason) = self.zorin_recovery_block()
        {
            return error(reason);
        }
        if command == "start" && door == Door::Zorin && self.importing_zorin() {
            return error("Wait for the Zorin import to finish before starting the door.");
        }
        match command {
            "start" | "stop" => {
                let command = if command == "start" {
                    Command::Start
                } else {
                    self.starts.retain(|&queued| queued != door);
                    if door == Door::Zorin {
                        self.restore_handoff_zorin = false;
                    }
                    if self.restarting.is_some_and(|(target, _)| target == door) {
                        self.restarting = None;
                    }
                    Command::Stop
                };
                let mut gpu = true;
                if command == Command::Start
                    && matches!(self.state.state(door), DoorState::Stopped | DoorState::Failed)
                    && self.next.is_none()
                    && let Some(effects) = self.effects.as_mut()
                    && !matches!(self.state.owner(), Owner::Windows | Owner::InTransit(_))
                {
                    let resolution = resolve_gpu(effects, self.state.owner());
                    self.gpu_unavailable = resolution.as_ref().err().cloned();
                    match resolution {
                        Ok(devices) => effects.set_gpu(devices),
                        // Windows starts without the eGPU; it can be hot-attached later.
                        Err(_) => gpu = false,
                    }
                }
                let zorin_down = matches!(self.state.state(Door::Zorin), DoorState::Stopped | DoorState::Failed);
                let extra = self.effects.as_ref().and_then(|effects| {
                    let solo = zorin_down && !self.starts.contains(&Door::Zorin);
                    ((door, command) == (Door::Windows, Command::Start) && solo)
                        .then(|| effects.wide_windows_extra_memory())
                        .flatten()
                });
                let wide = extra.is_some_and(|extra| {
                    self.effects
                        .as_ref()
                        .and_then(|effects| host_memory_headroom(&effects.backend))
                        .is_some_and(|headroom| headroom >= extra)
                });
                if require_wide && !wide {
                    return error("Wide Windows needs 4 GiB of host memory headroom");
                }
                if (door, command) == (Door::Zorin, Command::Start) && self.windows_wide() {
                    (self.notify)("Windows has every core: restart Windows to open Zorin beside it");
                    return error("Windows runs with Zorin's cores; restart Windows to open Zorin");
                }
                match self.state.request_with_gpu(door, command, self.clock.elapsed(), gpu) {
                    Ok(action) => {
                        self.stops[door as usize] = false;
                        if let Some(action) = action {
                            if (door, command) == (Door::Windows, Command::Start)
                                && let Some(effects) = self.effects.as_mut()
                            {
                                if extra.is_some() && !wide {
                                    (self.notify)(
                                        "Windows will start normally. Wide mode needs 4 GiB of host memory headroom.",
                                    );
                                }
                                self.windows_wide = effects.set_windows_wide(wide);
                            }
                            self.accept_action(action, command);
                        }
                        json!({"ok":true,"changed":action.is_some(),"state":state_name(self.state.state(door))})
                    }
                    Err(_) if command == Command::Stop && (self.worker.is_some() || self.next.is_some()) => {
                        self.stops[door as usize] = true;
                        json!({"ok":true,"changed":false,"pending":true,"state":state_name(self.state.state(door))})
                    }
                    Err(_) => error("lifecycle transaction busy or lease quarantined"),
                }
            }
            "show" => {
                if !matches!(self.state.state(door), DoorState::Starting | DoorState::Running) {
                    return error("door is unavailable");
                }
                self.request_focus(door, false)
            }
            "ready" => {
                let producer = &mut self.producers[door as usize];
                if request["generation"].as_u64() != Some(producer.generation)
                    || self.state.state(door) != DoorState::Running
                    || !request["frame"].is_boolean()
                    || !request["input"].is_boolean()
                {
                    return error("readiness requires a running door, current generation, frame and input flags");
                }
                producer.frame |= request["frame"] == true;
                producer.input |= request["input"] == true;
                self.apply_focus()
            }
            _ => error("unknown command"),
        }
    }

    pub fn usb_changed(&mut self) {
        self.usb.changed = true;
    }

    /// The reducer stays on the control thread. A single worker owns the QMP
    /// connections until its action returns. Cancellation replaces the queued
    /// action immediately and the old worker's ticket cannot advance it.
    pub fn poll(&mut self) -> io::Result<()> {
        if let Some(import) = &mut self.zorin_import {
            import.poll();
        }
        if let Some(repair) = &mut self.zorin_repair {
            repair.poll();
        }
        let result = self.poll_doors();
        if let Some(power) = &mut self.host_power {
            power.follow_windows_fan(self.state.state(Door::Windows), Instant::now());
        }
        result
    }

    fn poll_doors(&mut self) -> io::Result<()> {
        if let Some(power) = &mut self.host_power {
            power.retry_restore(Instant::now());
        }
        if self.worker.as_ref().is_some_and(|worker| worker.is_finished()) {
            let (effects, result) = self
                .worker
                .take()
                .unwrap()
                .join()
                .map_err(|_| io::Error::other("QMP worker panicked"))?;
            self.assignments = DOORS.map(|door| effects.assignment(door).cloned());
            if let Some((action, outcome, reason)) = result {
                let prior = self.state.state(action.door);
                let zorin_was_running = self.state.state(Door::Zorin) == DoorState::Running;
                let command = self.state.action_command(action);
                let now = self.clock.elapsed();
                let reason = reason.or_else(|| match outcome {
                    Outcome::Failed => Some("step failed without a backend error".into()),
                    Outcome::StopAborted => Some("QEMU is still running after shutdown".into()),
                    Outcome::ProcessExited
                        if matches!(action.operation, Operation::Powerdown | Operation::Quit)
                            && self.door_errors[action.door as usize].is_none() =>
                    {
                        effects.backend.exit_failure(action.door)
                    }
                    Outcome::ProcessExited if !matches!(action.operation, Operation::Powerdown | Operation::Quit) => {
                        Some(
                            effects
                                .backend
                                .exit_description(action.door)
                                .unwrap_or_else(|| "QEMU exited during this step".into()),
                        )
                    }
                    Outcome::ZorinStoppedForGpu => None,
                    _ if now >= action.deadline && !matches!(action.operation, Operation::ReturnStartupLoan { .. }) => {
                        Some("step exceeded its deadline".into())
                    }
                    _ => None,
                });
                let next = self.state.observe(action.ticket, outcome, now);
                let fallback = matches!(next.map(|step| step.operation), Some(Operation::StopZorinForGpu { .. }));
                if let (Some(command), Some(reason)) = (command, reason.as_deref()) {
                    if fallback {
                        eprintln!(
                            "door=windows action=start step={:?}: {reason}. Continuing with Zorin shutdown.",
                            action.operation
                        );
                    } else {
                        self.lifecycle_error(action.door, command, &format!("{:?}", action.operation), reason);
                    }
                }
                if let Some(next) = next {
                    self.next = Some(next);
                }
                if outcome == Outcome::ZorinStoppedForGpu
                    && zorin_was_running
                    && self.state.state(Door::Zorin) == DoorState::Stopped
                {
                    (self.notify)("Zorin stopped to hand the RTX to Windows");
                    self.restore_handoff_zorin = !self.shutting_down;
                    self.invalidate(Door::Zorin);
                    self.usb.changed = true;
                }
                let state = self.state.state(action.door);
                if state != DoorState::Stopping && self.restarting == Some((action.door, action.ticket.transaction)) {
                    self.restarting = None;
                    if state == DoorState::Stopped {
                        self.starts.push_front(action.door);
                    }
                }
                if state != prior {
                    self.usb.changed = true;
                }
                if let Some(command) = command
                    && state != prior
                {
                    let name = door_name(action.door);
                    let operation = command_name(command);
                    eprintln!(
                        "door={name} action={operation} transaction={} state={}",
                        action.ticket.transaction,
                        state_name(state)
                    );
                }
                if self.ultra_windows_transaction == Some(action.ticket.transaction) {
                    if !fallback && let Some(reason) = reason {
                        self.ultra_windows_error = Some(reason);
                    }
                    if !matches!(self.state.state(action.door), DoorState::Starting | DoorState::Stopping) {
                        if self.state.state(action.door) == DoorState::Failed && self.ultra_windows_error.is_none() {
                            self.ultra_windows_error = Some("Windows failed to start".into());
                        }
                        self.ultra_windows_transaction = None;
                    }
                }
                if prior != DoorState::Running && self.state.state(action.door) == DoorState::Running {
                    self.producers[action.door as usize].generation += 1;
                }
                if state == DoorState::Stopped {
                    if effects.backend.exit_failure(action.door).is_none() {
                        self.door_errors[action.door as usize] = None;
                    }
                    self.focus_errors[action.door as usize] = None;
                }
                if matches!(state, DoorState::Stopped | DoorState::Failed) {
                    self.invalidate(action.door);
                }
                self.power_check = None;
            }
            self.usb.snapshot = effects.usb_status();
            self.usb.status = effects.usb_error();
            self.usb.in_flight = false;
            self.effects = Some(effects);
        }
        if let Some(effects) = self.effects.as_mut()
            && self
                .workspace
                .flatten()
                .is_none_or(|door| self.state.state(door) != DoorState::Starting)
            && let Some(door) = self.workspace.take()
        {
            self.foreground = door.filter(|&door| self.state.state(door) == DoorState::Running);
            effects.prioritize(self.foreground);
        }
        if self.requested_focus.is_some() {
            let reply = self.apply_focus();
            if let Some(reason) = reply["error"].as_str() {
                eprintln!("{reason}");
            }
        }
        if self.worker.is_some() {
            return Ok(());
        }
        if self.next.is_none() {
            let effects = self.effects.as_mut().unwrap();
            for door in DOORS {
                if self.state.state(door) == DoorState::Running && effects.reap(door).map_err(io::Error::other)? {
                    self.assignments[door as usize] = None;
                    self.usb.changed = true;
                    self.usb.snapshot = effects.usb_status();
                    self.power_check = None;
                    // A surprise-unplugged eGPU cannot be returned to Zorin.
                    let gpu = !effects.gpu_disconnected();
                    // A guest reboot (-action reboot=shutdown) ends QEMU: finish the stop, then cold-start.
                    let failure = effects.backend.exit_failure(door);
                    let reboot = effects.take_guest_reset(door) && failure.is_none();
                    self.next = self.state.crashed(door, self.clock.elapsed(), gpu, reboot);
                    let reason = effects
                        .backend
                        .exit_description(door)
                        .unwrap_or_else(|| "QEMU exited".into());
                    eprintln!(
                        "door={} action=stop step=QEMU-exit: {reason} (guest reboot: {reboot})",
                        door_name(door)
                    );
                    if !reboot {
                        self.focus_errors[door as usize] = None;
                        self.lifecycle_error(door, Command::Stop, "QEMU exit", &reason);
                        if let Some(failure) = failure {
                            (self.notify)(&failure);
                        }
                    }
                    if reboot {
                        self.starts.push_back(door);
                    }
                    self.invalidate(door);
                    break;
                }
            }
        }
        for door in DOORS {
            if self.next.is_some() {
                break;
            }
            if std::mem::take(&mut self.stops[door as usize]) {
                self.dispatch(json!({"command":"stop","door":door_name(door)}));
            }
        }
        if self.restore_handoff_zorin && self.state.state(Door::Zorin) != DoorState::Stopped {
            self.restore_handoff_zorin = false;
        }
        if self.restore_handoff_zorin
            && !self.shutting_down
            && self.next.is_none()
            && matches!(self.state.state(Door::Windows), DoorState::Stopped | DoorState::Failed)
            && !self.starts.contains(&Door::Windows)
        {
            self.restore_handoff_zorin = false;
            if !self.starts.contains(&Door::Zorin) {
                self.starts.push_back(Door::Zorin);
            }
        }
        if self.next.is_none()
            && !(self.starts.front() == Some(&Door::Zorin) && (self.importing_zorin() || self.repairing_zorin()))
            && let Some(door) = self.starts.pop_front()
        {
            self.dispatch(json!({"command":"start","door":door_name(door)}));
        }
        let effects = self.effects.as_mut().unwrap();
        if let Some(profile) = self.pending_power_profile.take() {
            effects.replace_power_profile(Some(profile));
            self.power_check = None;
        }
        let now = Instant::now();
        if self.power_check.is_none_or(|(last, foreground)| {
            foreground != self.foreground || now.duration_since(last) >= POWER_INTERVAL
        }) {
            if let Err(error) = effects.refresh_power(self.foreground)
                && error.kind() != io::ErrorKind::NotFound
            {
                eprintln!("Apply power mode: {error}");
            }
            self.power_check = Some((now, self.foreground));
        }
        if let Some(action) = self
            .next
            .take()
            .and_then(|action| self.state.begin(action.ticket, self.clock.elapsed()))
        {
            let command = self.state.action_command(action).expect("current worker action");
            eprintln!(
                "door={} action={} step={:?} transaction={}",
                door_name(action.door),
                command_name(command),
                action.operation,
                action.ticket.transaction
            );
            let mut effects = self.effects.take().unwrap();
            self.worker = Some(
                std::thread::Builder::new()
                    .name("corridord-qmp".into())
                    .spawn(move || {
                        let (outcome, reason) = effects.run_with_reason(action);
                        (effects, Some((action, outcome, reason)))
                    })?,
            );
        }
        self.poll_usb()?;
        if let Some(effects) = self.effects.as_ref().filter(|effects| effects.growth_refresh_due()) {
            debug_assert!(effects.assignment(Door::Zorin).is_some());
            let mut effects = self.effects.take().unwrap();
            self.worker = Some(
                std::thread::Builder::new()
                    .name("corridord-memory".into())
                    .spawn(move || {
                        effects.refresh_growth();
                        (effects, None)
                    })?,
            );
        }
        Ok(())
    }

    fn invalidate(&mut self, door: Door) {
        let producer = &mut self.producers[door as usize];
        producer.frame = false;
        producer.input = false;
        self.booted[door as usize] = false;
        if self.foreground == Some(door) {
            self.foreground = None;
        }
        self.mapped_viewers[door as usize] = false;
        if self.requested_focus.is_some_and(|request| request.door == door) {
            self.requested_focus = None;
        }
    }

    fn request_focus(&mut self, door: Door, allow_mapped_viewer: bool) -> Reply {
        self.requested_focus = Some(FocusRequest {
            door,
            allow_mapped_viewer,
        });
        self.apply_focus()
    }

    fn apply_focus(&mut self) -> Reply {
        let Some(FocusRequest {
            door,
            allow_mapped_viewer,
        }) = self.requested_focus
        else {
            return json!({"ok":true,"pending":false});
        };
        let producer = &self.producers[door as usize];
        let ready = producer.frame && producer.input && (door != Door::Windows || self.state.owner() == Owner::Windows);
        let mapped = allow_mapped_viewer && self.mapped_viewers[door as usize];
        let running = self.state.state(door) == DoorState::Running;
        if !(mapped || (running && ready && self.effects.is_some())) {
            return json!({"ok":true,"pending":true});
        }
        self.requested_focus = None;
        if let Err(failure) = (self.focus)(door) {
            let reply = error(&format!("focus {door:?}: {failure}"));
            self.observe_focus_result(door, Err(failure));
            return reply;
        }
        self.foreground = Some(door);
        if running && let Some(effects) = self.effects.as_mut() {
            effects.prioritize(self.foreground);
        } else {
            // Apply resource priority when the worker hands the effects back.
            self.workspace = Some(Some(door));
        }
        json!({"ok":true,"pending":false})
    }

    fn windows_wide(&self) -> bool {
        self.windows_wide && !matches!(self.state.state(Door::Windows), DoorState::Stopped | DoorState::Failed)
    }

    pub fn status(&self) -> Reply {
        let mut doors = json!({});
        for door in DOORS {
            let assignment = self.assignments[door as usize].as_ref();
            let producer = &self.producers[door as usize];
            doors[door_name(door)] = json!({
                "state": state_name(self.state.state(door)),
                "generation": producer.generation,
                "cpus": assignment.map(|a| &a.cpus),
                "memory_bytes": assignment.map(|a| a.memory),
                "input_ready": producer.frame && producer.input,
                "booted": self.booted[door as usize] && self.state.state(door) == DoorState::Running,
                "restarting": self.restarting.is_some_and(|(target, _)| target == door),
                "last_error": self.focus_errors[door as usize].as_ref().or(self.door_errors[door as usize].as_ref())
            });
        }
        let gpu_unavailable = match &self.effects {
            Some(effects) if self.state.owner() == Owner::Host => resolve_gpu(effects, Owner::Host).err(),
            Some(_) => None,
            None => self.gpu_unavailable.clone(),
        };
        let (lease, transaction) = match self.state.owner() {
            Owner::Host => ("host", None),
            Owner::Zorin => ("zorin", None),
            Owner::Windows => ("windows", None),
            Owner::InTransit(id) => ("in_transit", Some(id)),
        };
        json!({"ok":true,"doors":doors,"lease":lease,"transaction":transaction,
            "foreground":self.foreground.map(door_name),"pending_foreground":self.requested_focus.map(|request| door_name(request.door)),
            "gpu_unavailable":gpu_unavailable,"windows_wide":self.windows_wide(),"windows_wide_available":self.wide_available,
            "last_error":self.last_error,"ultra_windows_error":self.ultra_windows_error})
    }
}

impl<B> Drop for Runtime<B> {
    fn drop(&mut self) {
        if let Some(worker) = self.worker.take() {
            let _ = worker.join();
        }
    }
}

fn parse_door(name: &str) -> Option<Door> {
    DOORS.into_iter().find(|&door| door_name(door) == name)
}

fn command_name(command: Command) -> &'static str {
    match command {
        Command::Start => "start",
        Command::Stop => "stop",
    }
}

fn resolve_gpu<B: Backend>(effects: &Effects<B>, owner: Owner) -> Result<[String; 2], String> {
    let devices = effects.resolve_gpu()?;
    if owner == Owner::Zorin && effects.gpu() != &devices {
        return Err("unavailable: GPU PCI address changed while assigned to Zorin".into());
    }
    Ok(devices)
}

/// The command behind a sway key binding, or a tick payload sent by the host bar
/// (`swaymsg -t send_tick 'nop corridor-open zorin'`).
pub fn sway_command(event: &Value) -> Option<&str> {
    event["binding"]["command"]
        .as_str()
        .or_else(|| (event["first"] == false).then(|| event["payload"].as_str()).flatten())
}

/// Sway `nop corridor-open <door>[; ...]` / `nop corridor-close <door>` bindings.
pub fn door_hotkey(command: &str) -> Option<(Door, bool)> {
    let first = command.split(';').next()?.trim();
    let (action, door) = first.strip_prefix("nop corridor-")?.split_once(' ')?;
    let door = match door {
        "zorin" => Door::Zorin,
        "windows" => Door::Windows,
        _ => return None,
    };
    match action {
        "open" | "show" => Some((door, true)),
        "close" => Some((door, false)),
        _ => None,
    }
}

/// Home's `nop corridor-start <door>` tick: start without bringing the door forward.
pub fn door_start_tick(command: &str) -> Option<Door> {
    match command.trim().strip_prefix("nop corridor-start ")? {
        "zorin" => Some(Door::Zorin),
        "windows" => Some(Door::Windows),
        _ => None,
    }
}

/// Home's `nop corridor-start both` tick.
pub fn door_start_both_tick(command: &str) -> bool {
    command.trim() == "nop corridor-start both"
}

fn door_name(door: Door) -> &'static str {
    match door {
        Door::Zorin => "zorin",
        Door::Windows => "windows",
    }
}

fn state_name(state: DoorState) -> &'static str {
    match state {
        DoorState::Stopped => "stopped",
        DoorState::Starting => "starting",
        DoorState::Running => "running",
        DoorState::Stopping => "stopping",
        DoorState::Failed => "failed",
    }
}

fn error(message: &str) -> Reply {
    json!({"ok":false,"error":message})
}
