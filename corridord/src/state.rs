//! Pure lifecycle reducer. A serialized effect runner confirms each action before advancing it.

use std::time::Duration;

/// ShrinkMemory may take this many regular step deadlines.
pub(crate) const SHRINK_DEADLINE_FACTOR: u32 = 5;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Door {
    Zorin,
    Windows,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum DoorState {
    Stopped,
    Starting,
    Running,
    Stopping,
    Failed,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Command {
    Start,
    Stop,
}

#[derive(Clone, Copy, PartialEq, Eq)]
pub(crate) enum StopMode {
    Fallback,
    Graceful,
    Force,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Owner {
    Host,
    Zorin,
    Windows,
    InTransit(u64),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Function {
    Audio,
    Graphics,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Outcome {
    Done,
    Failed,
    GpuDeleted(Function),
    GpuPairDeleted,
    ZorinStoppedForGpu,
    /// No VFIO function was attached and the eGPU remains available.
    GpuDeferred,
    /// The runner has reaped the process associated with this action.
    ProcessExited,
    /// Reconciliation confirmed that a failed stop left the original door running.
    StopAborted,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Phase {
    ReleaseGpu,
    StopZorinForGpu,
    ShrinkMemory,
    UnplugCpus,
    DetachGpu,
    VerifyGpuReleased,
    Launch,
    PinAndResume,
    Powerdown,
    Quit,
    AttachGpu,
    GrowMemory,
    PlugCpus,
    ReturnStartupLoan,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum Operation {
    ReleaseGpu,
    StopZorinForGpu {
        force: bool,
    },
    ShrinkMemory,
    UnplugCpus,
    /// Request whole-slot eject and await both device deletion notifications.
    DetachGpu,
    VerifyGpuReleased,
    Launch {
        gpu: bool,
    },
    PinAndResume,
    Powerdown,
    Quit,
    AttachGpu(Function),
    GrowMemory,
    PlugCpus,
    /// Undo optional startup growth while retaining the already-booted Zorin.
    ReturnStartupLoan {
        cpu_loan_attempted: bool,
    },
    /// Inspect live state and undo partial work. For a start, confirm the new
    /// child is absent and restore the original assignments. For a stop,
    /// confirm exit and restore survivor assignments, or report StopAborted
    /// only after verifying the original running process and assignments.
    Reconcile {
        command: Command,
        interrupted: Phase,
        previous_owner: Owner,
        final_owner: Owner,
    },
}

impl Operation {
    fn phase(self) -> Option<Phase> {
        Some(match self {
            Self::ReleaseGpu => Phase::ReleaseGpu,
            Self::StopZorinForGpu { .. } => Phase::StopZorinForGpu,
            Self::ShrinkMemory => Phase::ShrinkMemory,
            Self::UnplugCpus => Phase::UnplugCpus,
            Self::DetachGpu => Phase::DetachGpu,
            Self::VerifyGpuReleased => Phase::VerifyGpuReleased,
            Self::Launch { .. } => Phase::Launch,
            Self::PinAndResume => Phase::PinAndResume,
            Self::Powerdown => Phase::Powerdown,
            Self::Quit => Phase::Quit,
            Self::AttachGpu(_) => Phase::AttachGpu,
            Self::GrowMemory => Phase::GrowMemory,
            Self::PlugCpus => Phase::PlugCpus,
            Self::ReturnStartupLoan { .. } => Phase::ReturnStartupLoan,
            Self::Reconcile { .. } => return None,
        })
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Busy;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Ticket {
    pub transaction: u64,
    step: u8,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub struct Action {
    pub ticket: Ticket,
    pub door: Door,
    pub operation: Operation,
    pub deadline: Duration,
}

struct Pending {
    action: Action,
    command: Command,
    previous_owner: Owner,
    final_owner: Owner,
    cancelled: bool,
    crashed: bool,
    restore_zorin: bool,
    stop_mode: StopMode,
    deleted: [bool; 2],
}

pub struct Supervisor {
    states: [DoorState; 2],
    owner: Owner,
    transaction: u64,
    timeout: Duration,
    pending: Option<Pending>,
    egpu_when_free: bool,
}

impl Supervisor {
    pub fn new(timeout: Duration) -> Self {
        Self {
            states: [DoorState::Stopped; 2],
            owner: Owner::Host,
            transaction: 0,
            timeout,
            pending: None,
            egpu_when_free: true,
        }
    }

    /// Whether Zorin may hold the eGPU while Windows does not (config `egpu_when_free`).
    pub fn set_egpu_when_free(&mut self, allowed: bool) {
        self.egpu_when_free = allowed;
    }

    pub fn state(&self, door: Door) -> DoorState {
        self.states[door as usize]
    }

    pub fn owner(&self) -> Owner {
        self.owner
    }

    /// Requests are serialized. A stop during startup cancels it and reconciles
    /// even if the outstanding action may have succeeded before cancellation.
    pub fn request(&mut self, door: Door, command: Command, now: Duration) -> Result<Option<Action>, Busy> {
        self.request_with_gpu(door, command, now, true)
    }

    pub(crate) fn request_with_gpu(
        &mut self,
        door: Door,
        command: Command,
        now: Duration,
        gpu: bool,
    ) -> Result<Option<Action>, Busy> {
        self.request_with_stop_mode(door, command, now, gpu, StopMode::Fallback)
    }

    pub(crate) fn request_with_stop_mode(
        &mut self,
        door: Door,
        command: Command,
        now: Duration,
        gpu: bool,
        stop_mode: StopMode,
    ) -> Result<Option<Action>, Busy> {
        use Command::*;
        use DoorState::*;
        use Operation::*;

        // Without egpu_when_free only a Windows start takes the eGPU; Zorin never gets it.
        let gpu = gpu && (self.egpu_when_free || (door, command) == (Door::Windows, Start));
        let state = self.state(door);
        if matches!(
            (command, state),
            (Start, Starting | Running) | (Stop, Stopping | Stopped)
        ) {
            return Ok(None);
        }
        if let Some(pending) = &mut self.pending {
            if pending.action.door == door && pending.command == Start && command == Stop {
                pending.cancelled = true;
                self.states[door as usize] = Stopping;
                if pending.action.operation.phase().is_none() {
                    return Ok(None);
                }
                return Ok(self.rollback(now));
            }
            return Err(Busy);
        }
        if matches!(self.owner, Owner::InTransit(_)) {
            return Err(Busy);
        }
        if command == Stop && state == Failed {
            self.states[door as usize] = Stopped;
            return Ok(None);
        }

        let zorin_running = self.state(Door::Zorin) == Running;
        let shutdown = if stop_mode == StopMode::Force { Quit } else { Powerdown };
        let (operation, final_owner, state) = match (door, command) {
            (Door::Windows, Start) if zorin_running => (
                if gpu && self.owner == Owner::Zorin {
                    ReleaseGpu
                } else {
                    ShrinkMemory
                },
                if gpu { Owner::Windows } else { self.owner },
                Starting,
            ),
            (Door::Windows, Start) => (Launch { gpu }, if gpu { Owner::Windows } else { Owner::Host }, Starting),
            (Door::Zorin, Start) if self.owner == Owner::Windows => (Launch { gpu: false }, Owner::Windows, Starting),
            (Door::Zorin, Start) if gpu => (Launch { gpu: true }, Owner::Zorin, Starting),
            (Door::Zorin, Start) => (Launch { gpu: false }, Owner::Host, Starting),
            (Door::Windows, Stop) if zorin_running => (
                shutdown,
                if self.owner == Owner::Zorin || (self.owner == Owner::Windows && gpu) {
                    Owner::Zorin
                } else {
                    Owner::Host
                },
                Stopping,
            ),
            (Door::Zorin, Stop) if self.owner == Owner::Windows => (shutdown, Owner::Windows, Stopping),
            (_, Stop) => (shutdown, Owner::Host, Stopping),
        };

        self.transaction = self.transaction.checked_add(1).ok_or(Busy)?;
        let action = Action {
            ticket: Ticket {
                transaction: self.transaction,
                step: 0,
            },
            door,
            operation,
            deadline: now.saturating_add(self.budget(operation)),
        };
        let previous_owner = self.owner;
        if previous_owner != final_owner {
            self.owner = Owner::InTransit(self.transaction);
        }
        self.states[door as usize] = state;
        self.pending = Some(Pending {
            action,
            command,
            previous_owner,
            final_owner,
            cancelled: false,
            crashed: false,
            restore_zorin: door == Door::Windows && command == Stop && zorin_running,
            stop_mode,
            deleted: [false; 2],
        });
        Ok(Some(action))
    }

    pub(crate) fn action_command(&self, action: Action) -> Option<Command> {
        self.pending
            .as_ref()
            .filter(|pending| pending.action.ticket == action.ticket)
            .map(|pending| {
                if pending.cancelled {
                    Command::Stop
                } else {
                    pending.command
                }
            })
    }

    pub(crate) fn begin(&mut self, ticket: Ticket, now: Duration) -> Option<Action> {
        let operation = self
            .pending
            .as_ref()
            .filter(|pending| pending.action.ticket == ticket)?
            .action
            .operation;
        let budget = self.budget(operation);
        let pending = self.pending.as_mut()?;
        pending.action.deadline = now.saturating_add(budget);
        Some(pending.action)
    }

    /// The runtime serializes this transfer with the door lifecycle worker.
    pub(crate) fn set_gpu_owner(&mut self, owner: Owner) {
        debug_assert!(self.pending.is_none());
        self.owner = owner;
    }

    /// Reconcile a reaped child through the stop path, including any resource return.
    /// A reboot restarts the door at once, so its CPUs, memory and eGPU stay unlent.
    pub fn crashed(&mut self, door: Door, now: Duration, gpu: bool, reboot: bool) -> Option<Action> {
        if self.pending.is_some() || self.state(door) != DoorState::Running {
            return None;
        }
        let action = self
            .request_with_gpu(door, Command::Stop, now, gpu && !reboot)
            .ok()
            .flatten()?;
        let pending = self.pending.as_mut().unwrap();
        pending.crashed = true;
        pending.restore_zorin &= !reboot;
        Some(action)
    }

    /// Completion must refer to the current step. The runner must filter
    /// observations by connection/process generation before sending them here.
    pub fn observe(&mut self, ticket: Ticket, outcome: Outcome, now: Duration) -> Option<Action> {
        use Operation::*;

        let windows_absent = matches!(self.state(Door::Windows), DoorState::Stopped | DoorState::Failed);
        let pending = self.pending.as_mut()?;
        if ticket != pending.action.ticket {
            return None;
        }
        let operation = pending.action.operation;
        // A verified, bounded recovery is still valid when the worker is collected
        // after its deadline. Failure takes the regular quarantine path.
        if now >= pending.action.deadline
            && !matches!(operation, ReturnStartupLoan { .. })
            && outcome != Outcome::ZorinStoppedForGpu
        {
            return self.tick(now);
        }
        let door = pending.action.door;
        let final_owner = pending.final_owner;

        match (operation, outcome) {
            (StopZorinForGpu { .. }, Outcome::ZorinStoppedForGpu) => {
                self.states[Door::Zorin as usize] = DoorState::Stopped;
                pending.previous_owner = Owner::Host;
                return Some(self.advance(Launch { gpu: true }, now));
            }
            (
                Reconcile {
                    interrupted: Phase::ReleaseGpu | Phase::StopZorinForGpu,
                    ..
                },
                Outcome::ZorinStoppedForGpu,
            ) => {
                self.states[Door::Zorin as usize] = DoorState::Stopped;
                pending.previous_owner = Owner::Host;
                return self.finish_reconciliation(false);
            }
            (ReturnStartupLoan { .. }, Outcome::Done) => return self.finish(DoorState::Running, final_owner),
            (ReturnStartupLoan { .. }, Outcome::ProcessExited) => return self.finish_reconciliation(false),
            (
                Reconcile {
                    command: Command::Stop,
                    interrupted: Phase::Powerdown,
                    ..
                },
                Outcome::Done,
            ) => return self.finish(DoorState::Stopped, final_owner),
            (Reconcile { .. }, Outcome::Done) => return self.finish_reconciliation(false),
            (
                Reconcile {
                    command: Command::Stop, ..
                },
                Outcome::StopAborted,
            ) => {
                return self.finish_reconciliation(true);
            }
            (_, Outcome::Failed) => return self.recover(now),
            (Powerdown | Quit, Outcome::ProcessExited) => {
                if pending.restore_zorin {
                    let next = if final_owner == Owner::Zorin && pending.previous_owner == Owner::Windows {
                        AttachGpu(Function::Audio)
                    } else {
                        GrowMemory
                    };
                    return Some(self.advance(next, now));
                }
                return self.finish(DoorState::Stopped, final_owner);
            }
            (_, Outcome::ProcessExited) => return self.rollback(now),
            (AttachGpu(Function::Audio), Outcome::GpuDeferred) => {
                pending.final_owner = Owner::Host;
                return Some(self.advance(GrowMemory, now));
            }
            (DetachGpu, Outcome::GpuPairDeleted) => return Some(self.advance(VerifyGpuReleased, now)),
            (DetachGpu, Outcome::GpuDeleted(function)) => {
                pending.deleted[function as usize] = true;
                return pending
                    .deleted
                    .iter()
                    .all(|&deleted| deleted)
                    .then(|| self.advance(VerifyGpuReleased, now));
            }
            // Command acceptance alone is insufficient for these steps.
            (DetachGpu | Powerdown | Quit, _) => return None,
            (_, Outcome::Done) => {}
            _ => return None,
        }

        let next = match operation {
            ReleaseGpu => ShrinkMemory,
            ShrinkMemory => UnplugCpus,
            UnplugCpus if final_owner == Owner::Windows && pending.previous_owner == Owner::Zorin => DetachGpu,
            UnplugCpus => Launch {
                gpu: final_owner == Owner::Windows,
            },
            VerifyGpuReleased => Launch { gpu: true },
            Launch { .. } => PinAndResume,
            PinAndResume if door == Door::Zorin && windows_absent => GrowMemory,
            PinAndResume => return self.finish(DoorState::Running, final_owner),
            AttachGpu(Function::Audio) => AttachGpu(Function::Graphics),
            AttachGpu(Function::Graphics) => GrowMemory,
            GrowMemory => PlugCpus,
            PlugCpus if door == Door::Zorin => return self.finish(DoorState::Running, final_owner),
            PlugCpus => return self.finish(DoorState::Stopped, final_owner),
            DetachGpu | Powerdown | Quit | StopZorinForGpu { .. } | ReturnStartupLoan { .. } | Reconcile { .. } => {
                unreachable!()
            }
        };
        Some(self.advance(next, now))
    }

    pub fn tick(&mut self, now: Duration) -> Option<Action> {
        let pending = self.pending.as_ref()?;
        if now < pending.action.deadline {
            return None;
        }
        self.recover(now)
    }

    fn recover(&mut self, now: Duration) -> Option<Action> {
        let pending = self.pending.as_ref()?;
        match pending.action.operation {
            Operation::ReleaseGpu => Some(self.advance(Operation::StopZorinForGpu { force: false }, now)),
            Operation::StopZorinForGpu { force: false } => {
                Some(self.advance(Operation::StopZorinForGpu { force: true }, now))
            }
            Operation::Powerdown if pending.stop_mode == StopMode::Fallback => Some(self.advance(Operation::Quit, now)),
            _ => self.rollback(now),
        }
    }

    fn advance(&mut self, operation: Operation, now: Duration) -> Action {
        let budget = self.budget(operation);
        let action = &mut self.pending.as_mut().unwrap().action;
        action.ticket.step += 1;
        action.operation = operation;
        action.deadline = now.saturating_add(budget);
        *action
    }

    /// Zorin hands back up to 21 GiB of page cache-backed movable memory before Windows starts.
    fn budget(&self, operation: Operation) -> Duration {
        if operation == Operation::ShrinkMemory {
            self.timeout.saturating_mul(SHRINK_DEADLINE_FACTOR)
        } else {
            self.timeout
        }
    }

    fn rollback(&mut self, now: Duration) -> Option<Action> {
        let pending = self.pending.as_ref().unwrap();
        if pending.action.door == Door::Zorin
            && pending.command == Command::Start
            && !pending.cancelled
            && matches!(pending.action.operation, Operation::GrowMemory | Operation::PlugCpus)
        {
            let cpu_loan_attempted = pending.action.operation == Operation::PlugCpus;
            return Some(self.advance(Operation::ReturnStartupLoan { cpu_loan_attempted }, now));
        }
        let interrupted = pending.action.operation.phase();
        let Some(interrupted) = interrupted.filter(|&phase| phase != Phase::ReturnStartupLoan || pending.cancelled)
        else {
            // With no verified outcome, retain the quarantine and refuse new topology changes.
            let owner = Owner::InTransit(pending.action.ticket.transaction);
            return self.finish(DoorState::Failed, owner);
        };
        let operation = Operation::Reconcile {
            command: pending.command,
            interrupted,
            previous_owner: pending.previous_owner,
            final_owner: pending.final_owner,
        };
        Some(self.advance(operation, now))
    }

    fn finish_reconciliation(&mut self, stop_aborted: bool) -> Option<Action> {
        let pending = self.pending.as_ref().unwrap();
        let (state, owner) = match pending.command {
            Command::Start if pending.cancelled => (DoorState::Stopped, pending.previous_owner),
            Command::Start => (DoorState::Failed, pending.previous_owner),
            Command::Stop if stop_aborted => (DoorState::Running, pending.previous_owner),
            Command::Stop => (DoorState::Failed, pending.final_owner),
        };
        self.finish(state, owner)
    }

    fn finish(&mut self, state: DoorState, owner: Owner) -> Option<Action> {
        let pending = self.pending.take().unwrap();
        self.states[pending.action.door as usize] = if pending.crashed { DoorState::Failed } else { state };
        self.owner = owner;
        None
    }
}

#[cfg(test)]
mod tests;
