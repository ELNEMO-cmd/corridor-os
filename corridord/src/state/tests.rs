use super::*;
use std::time::Duration;

use Command::{Start, Stop};
use Door::{Windows, Zorin};
use DoorState::{Failed, Running, Starting, Stopped, Stopping};
use Operation::*;
use Outcome::{Done, GpuDeleted, ProcessExited};

const NOW: Duration = Duration::ZERO;
const LIMIT: Duration = Duration::from_secs(10);

fn ack(s: &mut Supervisor, action: Action, expected: Operation, outcome: Outcome) -> Option<Action> {
    assert_eq!(action.operation, expected);
    s.observe(action.ticket, outcome, NOW)
}

fn finish_zorin_start(s: &mut Supervisor, pin: Action) {
    let memory = ack(s, pin, PinAndResume, Done).unwrap();
    let cpu = ack(s, memory, GrowMemory, Done).unwrap();
    assert!(ack(s, cpu, PlugCpus, Done).is_none());
}

fn zorin_running() -> Supervisor {
    let mut s = Supervisor::new(LIMIT);
    let launch = s.request(Zorin, Start, NOW).unwrap().unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: true }, Done).unwrap();
    finish_zorin_start(&mut s, pin);
    assert_eq!(s.state(Zorin), Running);
    assert_eq!(s.owner(), Owner::Zorin);
    s
}

#[test]
fn expired_live_release_and_expired_acpi_each_advance_the_cold_handoff() {
    let mut s = zorin_running();
    let release = s.request(Windows, Start, NOW).unwrap().unwrap();
    let stop = s.tick(release.deadline).unwrap();
    assert_eq!(stop.operation, StopZorinForGpu { force: false });
    assert_eq!(stop.deadline, release.deadline + LIMIT);
    assert!(s.observe(release.ticket, Done, release.deadline).is_none());
    let force = s.tick(stop.deadline).unwrap();
    assert_eq!(force.operation, StopZorinForGpu { force: true });
    assert_eq!(force.deadline, stop.deadline + LIMIT);
    assert_eq!(s.state(Zorin), Running);
    assert_eq!(s.state(Windows), Starting);
    let launch = s
        .observe(force.ticket, Outcome::ZorinStoppedForGpu, force.deadline)
        .unwrap();
    assert_eq!(launch.operation, Launch { gpu: true });
    assert_eq!(s.state(Zorin), Stopped);
    assert_eq!(s.owner(), Owner::InTransit(release.ticket.transaction));
}

fn through_cpus(s: &mut Supervisor) -> Action {
    let release = s.request(Windows, Start, NOW).unwrap().unwrap();
    let shrink = ack(s, release, ReleaseGpu, Done).unwrap();
    let cpu = ack(s, shrink, ShrinkMemory, Done).unwrap();
    ack(s, cpu, UnplugCpus, Done).unwrap()
}

fn through_gpu(s: &mut Supervisor) -> Action {
    let detach = through_cpus(s);
    assert!(ack(s, detach, DetachGpu, GpuDeleted(Function::Graphics)).is_none());
    assert!(ack(s, detach, DetachGpu, GpuDeleted(Function::Graphics)).is_none());
    let verify = ack(s, detach, DetachGpu, GpuDeleted(Function::Audio)).unwrap();
    ack(s, verify, VerifyGpuReleased, Done).unwrap()
}

fn windows_running(s: &mut Supervisor) {
    let launch = through_gpu(s);
    let pin = ack(s, launch, Launch { gpu: true }, Done).unwrap();
    assert!(ack(s, pin, PinAndResume, Done).is_none());
    assert_eq!(s.state(Windows), Running);
    assert_eq!(s.owner(), Owner::Windows);
}

#[test]
fn windows_round_trip() {
    let mut s = zorin_running();
    windows_running(&mut s);
    let power = s.request(Windows, Stop, NOW).unwrap().unwrap();
    assert_eq!(s.state(Windows), Stopping);
    assert!(ack(&mut s, power, Powerdown, Done).is_none());
    let audio = ack(&mut s, power, Powerdown, ProcessExited).unwrap();
    let graphics = ack(&mut s, audio, AttachGpu(Function::Audio), Done).unwrap();
    let memory = ack(&mut s, graphics, AttachGpu(Function::Graphics), Done).unwrap();
    let cpu = ack(&mut s, memory, GrowMemory, Done).unwrap();
    assert!(ack(&mut s, cpu, PlugCpus, Done).is_none());
    assert_eq!(s.state(Windows), Stopped);
    assert_eq!(s.state(Zorin), Running);
    assert_eq!(s.owner(), Owner::Zorin);
    assert_eq!(s.request(Windows, Stop, NOW), Ok(None));
}

#[test]
fn missing_device_deleted_rolls_back() {
    let mut s = zorin_running();
    let detach = through_cpus(&mut s);
    assert!(ack(&mut s, detach, DetachGpu, GpuDeleted(Function::Audio)).is_none());
    let rollback = s.tick(LIMIT).unwrap();
    assert!(matches!(s.owner(), Owner::InTransit(_)));
    assert!(
        s.observe(detach.ticket, GpuDeleted(Function::Graphics), LIMIT)
            .is_none()
    );
    assert!(matches!(
        rollback.operation,
        Reconcile {
            interrupted: Phase::DetachGpu,
            ..
        }
    ));
    assert!(s.observe(rollback.ticket, Done, LIMIT).is_none());
    assert_eq!(s.owner(), Owner::Zorin);
    assert_eq!(s.state(Windows), Failed);
}

#[test]
fn shrink_stall_rolls_back() {
    let mut s = zorin_running();
    let release = s.request(Windows, Start, NOW).unwrap().unwrap();
    assert_eq!(ack(&mut s, release, ReleaseGpu, Done).unwrap().operation, ShrinkMemory);
    let stalled = LIMIT * SHRINK_DEADLINE_FACTOR;
    let rollback = s.tick(stalled).unwrap();
    assert!(matches!(
        rollback.operation,
        Reconcile {
            interrupted: Phase::ShrinkMemory,
            ..
        }
    ));
    s.observe(rollback.ticket, Done, stalled);
    assert_eq!(s.owner(), Owner::Zorin);
    assert_eq!(s.state(Windows), Failed);
}

#[test]
fn crash_mid_start_restores_zorin() {
    let mut s = zorin_running();
    let launch = through_gpu(&mut s);
    let rollback = ack(&mut s, launch, Launch { gpu: true }, ProcessExited).unwrap();
    assert!(matches!(
        rollback.operation,
        Reconcile {
            interrupted: Phase::Launch,
            ..
        }
    ));
    s.observe(rollback.ticket, Done, NOW);
    assert_eq!(s.owner(), Owner::Zorin);
    assert_eq!(s.state(Windows), Failed);
}

#[test]
fn double_start_and_stop_during_start() {
    let mut s = zorin_running();
    let first = s.request(Windows, Start, NOW).unwrap().unwrap();
    assert_eq!(s.state(Windows), Starting);
    assert_eq!(s.request(Windows, Start, NOW), Ok(None));
    let rollback = s.request(Windows, Stop, NOW).unwrap().unwrap();
    assert_eq!(s.state(Windows), Stopping);
    assert_eq!(s.request(Windows, Stop, NOW), Ok(None));
    assert!(s.observe(first.ticket, Done, NOW).is_none());
    s.observe(rollback.ticket, Done, NOW);
    assert_eq!(s.state(Windows), Stopped);
    assert_eq!(s.owner(), Owner::Zorin);
}

#[test]
fn rollback_timeout_keeps_lease_blocked() {
    let mut s = zorin_running();
    through_cpus(&mut s);
    let rollback = s.tick(LIMIT).unwrap();
    assert!(s.tick(LIMIT * 2).is_none());
    assert_eq!(s.state(Windows), Failed);
    assert_eq!(s.owner(), Owner::InTransit(rollback.ticket.transaction));
    assert_eq!(s.request(Windows, Start, LIMIT * 2), Err(Busy));
    assert!(s.observe(rollback.ticket, Done, LIMIT * 2).is_none());
}

#[test]
fn stale_ack_cannot_skip_phase() {
    let mut s = zorin_running();
    let first = s.request(Windows, Start, NOW).unwrap().unwrap();
    let shrink = ack(&mut s, first, ReleaseGpu, Done).unwrap();
    assert!(s.observe(first.ticket, Done, NOW).is_none());
    assert_eq!(ack(&mut s, shrink, ShrinkMemory, Done).unwrap().operation, UnplugCpus);
}

#[test]
fn stop_escalates_and_waits_for_exit() {
    let mut s = zorin_running();
    windows_running(&mut s);
    s.request(Windows, Stop, NOW).unwrap();
    let quit = s.tick(LIMIT).unwrap();
    assert_eq!(quit.operation, Quit);
    assert!(s.observe(quit.ticket, Done, LIMIT).is_none());
    assert!(matches!(s.owner(), Owner::InTransit(_)));
    assert_eq!(
        s.observe(quit.ticket, ProcessExited, LIMIT).unwrap().operation,
        AttachGpu(Function::Audio)
    );
}

#[test]
fn zorin_lifecycle_leaves_windows_running() {
    let mut s = Supervisor::new(LIMIT);
    let launch = s.request(Windows, Start, NOW).unwrap().unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: true }, Done).unwrap();
    ack(&mut s, pin, PinAndResume, Done);

    let launch = s.request(Zorin, Start, NOW).unwrap().unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: false }, Done).unwrap();
    ack(&mut s, pin, PinAndResume, Done);
    let power = s.request(Zorin, Stop, NOW).unwrap().unwrap();
    assert!(ack(&mut s, power, Powerdown, ProcessExited).is_none());
    assert_eq!(s.state(Zorin), Stopped);
    assert_eq!(s.state(Windows), Running);
    assert_eq!(s.owner(), Owner::Windows);
}

#[test]
fn failed_gpu_return_requires_reconciliation() {
    let mut s = zorin_running();
    windows_running(&mut s);
    let power = s.request(Windows, Stop, NOW).unwrap().unwrap();
    let audio = ack(&mut s, power, Powerdown, ProcessExited).unwrap();
    let graphics = ack(&mut s, audio, AttachGpu(Function::Audio), Done).unwrap();
    let rollback = ack(&mut s, graphics, AttachGpu(Function::Graphics), Outcome::Failed).unwrap();
    assert_eq!(
        rollback.operation,
        Reconcile {
            command: Stop,
            interrupted: Phase::AttachGpu,
            previous_owner: Owner::Windows,
            final_owner: Owner::Zorin,
        }
    );
    assert!(matches!(s.owner(), Owner::InTransit(_)));
    s.observe(rollback.ticket, Done, NOW);
    assert_eq!(s.state(Windows), Failed);
    assert_eq!(s.owner(), Owner::Zorin);
}

#[test]
fn windows_can_start_and_return_resources_without_a_gpu() {
    let mut s = Supervisor::new(LIMIT);
    let launch = s.request_with_gpu(Zorin, Start, NOW, false).unwrap().unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: false }, Done).unwrap();
    finish_zorin_start(&mut s, pin);

    let shrink = s.request_with_gpu(Windows, Start, NOW, false).unwrap().unwrap();
    let cpu = ack(&mut s, shrink, ShrinkMemory, Done).unwrap();
    let launch = ack(&mut s, cpu, UnplugCpus, Done).unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: false }, Done).unwrap();
    ack(&mut s, pin, PinAndResume, Done);
    assert_eq!(s.state(Windows), Running);
    assert_eq!(s.owner(), Owner::Host);

    let power = s.request_with_gpu(Windows, Stop, NOW, false).unwrap().unwrap();
    let memory = ack(&mut s, power, Powerdown, ProcessExited).unwrap();
    let cpu = ack(&mut s, memory, GrowMemory, Done).unwrap();
    ack(&mut s, cpu, PlugCpus, Done);
    assert_eq!(s.state(Windows), Stopped);
    assert_eq!(s.owner(), Owner::Host);
}

#[test]
fn without_egpu_when_free_the_gpu_returns_to_the_host_not_zorin() {
    let mut s = Supervisor::new(LIMIT);
    s.set_egpu_when_free(false);
    let launch = s.request(Zorin, Start, NOW).unwrap().unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: false }, Done).unwrap();
    finish_zorin_start(&mut s, pin);
    assert_eq!(s.owner(), Owner::Host);

    for _ in 0..2 {
        let shrink = s.request(Windows, Start, NOW).unwrap().unwrap();
        let cpu = ack(&mut s, shrink, ShrinkMemory, Done).unwrap();
        let launch = ack(&mut s, cpu, UnplugCpus, Done).unwrap();
        let pin = ack(&mut s, launch, Launch { gpu: true }, Done).unwrap();
        ack(&mut s, pin, PinAndResume, Done);
        assert_eq!(s.owner(), Owner::Windows);

        let power = s.request(Windows, Stop, NOW).unwrap().unwrap();
        let memory = ack(&mut s, power, Powerdown, ProcessExited).unwrap();
        let cpu = ack(&mut s, memory, GrowMemory, Done).unwrap();
        assert!(ack(&mut s, cpu, PlugCpus, Done).is_none());
        assert_eq!(s.state(Windows), Stopped);
        assert_eq!(s.owner(), Owner::Host);
    }

    // A reaped Windows child does not hand the GPU to Zorin either.
    let shrink = s.request(Windows, Start, NOW).unwrap().unwrap();
    let cpu = ack(&mut s, shrink, ShrinkMemory, Done).unwrap();
    let launch = ack(&mut s, cpu, UnplugCpus, Done).unwrap();
    let pin = ack(&mut s, launch, Launch { gpu: true }, Done).unwrap();
    ack(&mut s, pin, PinAndResume, Done);
    let power = s.crashed(Windows, NOW, true, false).unwrap();
    let memory = ack(&mut s, power, Powerdown, ProcessExited).unwrap();
    assert_eq!(memory.operation, GrowMemory);
}

#[test]
fn a_windows_reboot_keeps_its_resources_for_the_restart() {
    let mut s = zorin_running();
    windows_running(&mut s);
    // Growing Zorin to give it all back seconds later is what timed out on the laptop.
    let power = s.crashed(Windows, NOW, true, true).unwrap();
    assert!(ack(&mut s, power, Powerdown, ProcessExited).is_none());
    assert_eq!(s.state(Windows), Failed);
    assert_eq!(s.state(Zorin), Running);
    assert_eq!(s.owner(), Owner::Host);
}

#[test]
fn shrinking_zorin_gets_a_longer_deadline_than_other_steps() {
    let mut s = zorin_running();
    let release = s.request(Windows, Start, NOW).unwrap().unwrap();
    assert_eq!(release.deadline, NOW + LIMIT);
    let shrink = ack(&mut s, release, ReleaseGpu, Done).unwrap();
    assert_eq!(shrink.operation, ShrinkMemory);
    // Guest page migration out of 21 GiB of movable blocks runs at roughly 0.25 GiB/s.
    assert_eq!(shrink.deadline, NOW + LIMIT * SHRINK_DEADLINE_FACTOR);
    assert!(s.tick(NOW + LIMIT).is_none());
    let cpu = ack(&mut s, shrink, ShrinkMemory, Done).unwrap();
    assert_eq!(cpu.deadline, NOW + LIMIT);
}
