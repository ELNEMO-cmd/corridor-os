use super::*;
use crate::state::{DoorState, Supervisor};

#[test]
fn manual_power_profiles_win_over_ac_and_workspace_changes() {
    let (mut state, mut effects) = fixture();
    transition(&mut state, &mut effects, Door::Windows, Command::Start);

    effects.backend.ac = true;
    effects.refresh_power(None).unwrap();
    effects.replace_power_profile(Some(PowerProfile::PowerSaver));
    effects.refresh_power(Some(Door::Windows)).unwrap();
    effects.backend.ac = false;
    effects.refresh_power(Some(Door::Zorin)).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().platform_profile, "low-power");
    assert_eq!(effects.backend.power.last().unwrap().epp[&0], "power");
    assert_eq!(effects.backend.power.last().unwrap().epp[&4], "power");

    effects.replace_power_profile(Some(PowerProfile::Balanced));
    effects.backend.ac = true;
    effects.refresh_power(Some(Door::Windows)).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().platform_profile, "balanced");
    assert_eq!(effects.backend.power.last().unwrap().epp[&0], "balance_performance");

    effects.replace_power_profile(Some(PowerProfile::Performance));
    effects.backend.ac = false;
    effects.refresh_power(Some(Door::Windows)).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().platform_profile, "performance");
    assert_eq!(effects.backend.power.last().unwrap().epp[&0], "performance");
    assert_eq!(effects.backend.power.last().unwrap().epp[&4], "balance_power");
}

#[test]
fn stored_power_profile_waits_for_the_firmware_driver() {
    let (_, mut effects) = fixture();
    effects.backend.power_error = Some(io::ErrorKind::NotFound);
    effects.replace_power_profile(Some(PowerProfile::Balanced));
    assert_eq!(effects.refresh_power(None).unwrap_err().kind(), io::ErrorKind::NotFound);

    effects.backend.power_error = None;
    effects.refresh_power(None).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().platform_profile, "balanced");
    assert_eq!(effects.backend.power.len(), 1);
    effects.refresh_power(None).unwrap();
    assert_eq!(effects.backend.power.len(), 1);
}

#[test]
fn power_policy_follows_ac_and_the_visible_door() {
    let (mut state, mut effects) = fixture();
    transition(&mut state, &mut effects, Door::Windows, Command::Start);

    effects.backend.ac = true;
    effects.refresh_power(None).unwrap();
    effects.refresh_power(Some(Door::Windows)).unwrap();
    effects.refresh_power(Some(Door::Zorin)).unwrap();
    effects.refresh_power(Some(Door::Zorin)).unwrap(); // No redundant sysfs updates.
    effects.refresh_power(Some(Door::Windows)).unwrap();

    effects.backend.ac = false;
    effects.refresh_power(Some(Door::Windows)).unwrap();

    let applied = effects
        .backend
        .power
        .iter()
        .map(|policy| (policy.platform_profile, policy.epp[&0], policy.epp[&4]))
        .collect::<Vec<_>>();
    assert_eq!(
        applied,
        [
            ("performance", "performance", "balance_performance"),
            ("performance", "performance", "balance_power"),
            ("performance", "balance_power", "balance_performance"),
            ("performance", "performance", "balance_power"),
            ("balanced", "balance_power", "balance_power"),
        ]
    );
    assert!(effects.backend.power.iter().all(|policy| !policy.epp.contains_key(&8)));
}

#[test]
fn power_policy_uses_assigned_cpus_and_restores_them_when_the_lender_stops() {
    let (mut state, mut effects) = fixture(); // Zorin has borrowed CPU 0.
    effects.backend.ac = true;

    effects.refresh_power(Some(Door::Zorin)).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().epp[&0], "balance_performance");

    transition(&mut state, &mut effects, Door::Zorin, Command::Stop);
    let [_, mut wide] = plans();
    wide.pins.push(4);
    wide.base_cpus = 2;
    let mut effects = effects.with_wide_windows(wide);
    effects.set_windows_wide(true);
    transition(&mut state, &mut effects, Door::Windows, Command::Start);
    effects.refresh_power(Some(Door::Windows)).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().epp[&4], "performance");

    transition(&mut state, &mut effects, Door::Windows, Command::Stop);
    effects.refresh_power(None).unwrap();
    assert_eq!(effects.backend.power.last().unwrap().epp[&4], "balance_performance");
}

#[test]
fn priorities_demote_the_hidden_door_before_promoting_the_visible_one() {
    let (mut state, mut effects) = fixture();
    transition(&mut state, &mut effects, Door::Windows, Command::Start);
    effects.backend.priorities.clear();

    effects.prioritize(Some(Door::Windows));
    effects.prioritize(Some(Door::Zorin));

    let (high, low) = (Priority::FOREGROUND, Priority::BACKGROUND);
    assert_eq!(
        effects.backend.priorities,
        [
            (Door::Zorin, low),
            (Door::Windows, high),
            (Door::Windows, low),
            (Door::Zorin, high)
        ]
    );
}

#[test]
fn a_new_door_starts_at_background_priority() {
    let (mut state, mut effects) = fixture();
    effects.prioritize(Some(Door::Zorin));
    effects.backend.priorities.clear();

    transition(&mut state, &mut effects, Door::Windows, Command::Start);

    assert_eq!(effects.backend.priorities, [(Door::Windows, Priority::BACKGROUND)]);
}

#[test]
fn door_cpusets_follow_vcpu_loans_and_include_emulator_cpus() {
    let (mut supervisor, mut effects) = stopped_fixture();
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);

    let updates: Vec<_> = effects
        .backend
        .log
        .iter()
        .filter(|entry| entry.starts_with("cpuset:"))
        .map(String::as_str)
        .collect();
    assert_eq!(
        updates,
        [
            "cpuset:Zorin:[4, 8]",
            "cpuset:Zorin:[0, 4, 8]",
            "cpuset:Zorin:[4, 8]",
            "cpuset:Windows:[0, 8]",
            "cpuset:Zorin:[0, 4, 8]",
        ]
    );
}

#[test]
fn start_orders_verified_resource_release() {
    let (mut supervisor, mut effects) = fixture();
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Windows);
    let log = &effects.backend.log;
    for pair in [
        "release",
        "qom-set",
        "device_del",
        "query-pci",
        "launch:Windows",
        "cont",
    ]
    .windows(2)
    {
        assert!(
            log.iter().position(|s| s == pair[0]).expect(pair[0]) < log.iter().position(|s| s == pair[1]).unwrap(),
            "{log:?}"
        );
    }
}

#[test]
fn windows_cold_plug_gpu_is_checked_by_qom_before_firmware_runs() {
    let (mut supervisor, mut effects) = fixture();
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(
        supervisor.state(Door::Windows),
        DoorState::Running,
        "{:?}",
        effects.backend.log
    );
}

#[test]
fn windows_without_its_gpu_devices_fails_to_start() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.windows_gpu_unrealized = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_ne!(supervisor.state(Door::Windows), DoorState::Running);
}

#[test]
fn missing_gpu_event_never_spawns_windows() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.missing_gpu_event = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert!(!effects.backend.alive[Door::Windows as usize]);
    assert_eq!(effects.backend.gpu, [true; 2]);
    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
}

#[test]
fn shrink_stall_leaves_zorin_running() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.stall = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.size, 16);
    assert!(!effects.backend.log.iter().any(|entry| entry == "device_del"));
}

#[test]
fn shrink_accepts_a_small_unpluggable_remainder() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.shortfall = 1;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(
        supervisor.state(Door::Windows),
        DoorState::Running,
        "{:?}",
        effects.backend.log
    );
    assert_eq!(effects.backend.size, 1);
}

#[test]
fn zorin_starts_alone_with_the_windows_loan() {
    let (mut supervisor, mut effects) = stopped_fixture();
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert_eq!(
        effects.assignment(Door::Zorin).map(|a| (a.cpus.as_slice(), a.memory)),
        Some((&[4, 0][..], 23))
    );
    assert_eq!(effects.backend.requested, 16);
}

#[test]
fn slow_guest_memory_hotplug_does_not_consume_the_start_deadline() {
    // At 18 GiB configured, a booting guest can still take >30 seconds to
    // service the virtio-mem request. QMP itself need not be stalled.
    const GIB: u64 = 1 << 30;
    let (mut supervisor, mut effects) = stopped_fixture();
    effects.plans[0].base_memory = 7 * GIB;
    effects.plans[0].extra_memory = 11 * GIB;
    effects.backend.available_memory = Some(22 * GIB);
    effects.backend.stall = true;
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);

    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.requested, 11 * GIB);
    assert_eq!(effects.assignment(Door::Zorin).unwrap().memory, 7 * GIB);
    assert!(effects.backend.now() < Duration::from_secs(1));

    effects.backend.size = 5 * GIB;
    effects.backend.time += Duration::from_secs(31);
    assert!(effects.growth_refresh_due());
    effects.refresh_growth();
    assert_eq!(effects.assignment(Door::Zorin).unwrap().memory, 12 * GIB);

    effects.backend.size = 11 * GIB;
    effects.backend.time += Duration::from_secs(2);
    effects.refresh_growth();
    assert_eq!(effects.assignment(Door::Zorin).unwrap().memory, 18 * GIB);
    assert!(effects.pending_growth.is_none());
}

#[test]
fn disconnected_startup_memory_loan_keeps_the_already_resumed_zorin_running() {
    let (mut supervisor, mut effects) = stopped_fixture();
    effects.backend.disconnect_after_grow = true;
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);

    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert!(effects.backend.alive[Door::Zorin as usize]);
    assert!(!effects.backend.zorin_paused);
    assert_eq!(effects.backend.log.iter().filter(|cmd| *cmd == "cont").count(), 1);
}

#[test]
fn failed_startup_cpu_loan_reconciles_memory_and_cpu_and_resumes_zorin() {
    let (mut supervisor, mut effects) = stopped_fixture();
    effects.backend.fail_loan_pin = true;
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);

    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert!(effects.backend.alive[Door::Zorin as usize]);
    assert!(!effects.backend.zorin_paused);
    assert!(!effects.backend.loan);
    assert_eq!(effects.backend.requested, 0);
    assert_eq!(
        effects.assignment(Door::Zorin).map(|a| (a.cpus.as_slice(), a.memory)),
        Some((&[4][..], 7))
    );
}

#[test]
fn stop_reaps_before_returning_resources() {
    let (mut supervisor, mut effects) = fixture();
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    effects.backend.log.clear();
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(supervisor.state(Door::Windows), DoorState::Stopped);
    let log = &effects.backend.log;
    assert!(
        log.iter().position(|s| s == "exit:Windows").unwrap() < log.iter().position(|s| s == "device_add").unwrap()
    );
}

#[test]
fn windows_stop_limits_zorin_growth_to_available_host_memory_after_exit() {
    for (available, expected) in [
        (None, 0),
        (Some(4 << 30), 0),
        (Some((6 << 30) + 8), 8),
        (Some((6 << 30) + 16), 16),
    ] {
        let (mut supervisor, mut effects) = fixture();
        transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
        effects.backend.available_memory = available;
        effects.backend.log.clear();

        transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);

        assert_eq!(supervisor.state(Door::Windows), DoorState::Stopped);
        assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
        assert_eq!(effects.backend.requested, expected, "MemAvailable: {available:?}");
        assert_eq!(effects.backend.size, expected);
        if expected > 0 {
            assert_eq!(supervisor.owner(), Owner::Zorin);
            let log = &effects.backend.log;
            assert!(
                log.iter().position(|s| s == "exit:Windows").unwrap()
                    < log.iter().position(|s| s == "qom-set").unwrap()
            );
        } else {
            assert_eq!(supervisor.owner(), Owner::Host);
            assert!(!effects.backend.log.iter().any(|entry| entry == "qom-set"));
        }
    }
}

#[test]
fn laptop_growth_counts_unfaulted_guest_ram_with_both_desktops() {
    const MIB: u64 = 1 << 20;
    const GIB: u64 = 1 << 30;
    const HOST: u64 = 31 * GIB;
    const OTHER_USE: u64 = 2 * GIB;
    const RESIDENT_OVERHEAD: u64 = GIB;
    for (gpu, base, desired, resident, guard_error, expected_total) in [
        (true, 7, 28, 7, false, 22),
        (false, 7, 28, 7, false, 22),
        (true, 7, 28, 5, false, 20),
        (true, 9, 10, 9, false, 10),
        (true, 7, 28, 7, true, 7),
    ] {
        let (mut supervisor, mut effects) = stopped_fixture();
        supervisor.set_egpu_when_free(gpu);
        effects.plans[0].argv.push(corridor::NATIVE_CONTEXT_GPU.into());
        effects.plans[0].base_memory = base * GIB;
        effects.plans[0].extra_memory = (desired - base) * GIB;
        let available = HOST - OTHER_USE - RESIDENT_OVERHEAD - base * GIB;
        effects.backend.available_memory = Some(HOST - OTHER_USE);
        effects.backend.resident_shmem = Some(resident * GIB);
        effects.backend.growth_guard_error = guard_error;
        effects.backend.memory_block = Some(2 * MIB);
        // Give the budget an odd number of MiB to exercise rounding down.
        effects.backend.memory_available_after_zorin_launch = Some(available + MIB);
        transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);

        assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
        assert!(effects.backend.loan);
        let target = effects.backend.requested;
        assert_eq!(target, (expected_total - base) * GIB, "gpu={gpu} resident={resident}");
        if target != 0 {
            let charge = available + MIB - GROWTH_GUARD_RESERVE;
            assert_eq!(effects.backend.guarded_charge, Some(charge));
            let worst_case_charge = (base - resident) * GIB + target + ZORIN_OVERHEAD;
            assert!(worst_case_charge <= available + MIB - HOST_RESERVE);
            assert!(charge >= worst_case_charge + GIB);
            let log = &effects.backend.log;
            assert!(log.iter().position(|s| s == "growth guard") < log.iter().position(|s| s == "qom-set"));
        }
    }
}

#[test]
fn laptop_legacy_aperture_costs_eight_gib_only_with_vfio() {
    const MIB: u64 = 1 << 20;
    const GIB: u64 = 1 << 30;
    let available = 31 * GIB - 2 * GIB - GIB - 7 * GIB;
    let hostmem = 8 * GIB;
    assert_eq!(zorin_guest_ceiling(available, 7 * GIB, hostmem, true), 14 * GIB);
    assert_eq!(zorin_guest_ceiling(available, 7 * GIB, hostmem, false), 22 * GIB);

    // The failed stock request would charge more than the old hard limit
    // once the requested guest RAM and the entire aperture became resident.
    let old_target = 19_606 * MIB;
    let old_hard_limit = 28_269_604_864;
    let oom_rss = (8_463_244 + 18_979_632) * 1024;
    assert!(old_hard_limit - oom_rss < 256 * MIB);
    assert!(old_target + hostmem + GIB > old_hard_limit);
}

#[test]
fn vfio_cold_start_checks_the_complete_base_before_spawn() {
    const GIB: u64 = 1 << 30;
    for available in [None, Some(13 * GIB - 1)] {
        let (mut supervisor, mut effects) = stopped_fixture();
        effects.plans[0].argv.push(corridor::NATIVE_CONTEXT_GPU.into());
        effects.plans[0].base_memory = 7 * GIB;
        effects.backend.available_memory = available;
        transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
        assert_eq!(supervisor.state(Door::Zorin), DoorState::Failed);
        assert_eq!(supervisor.owner(), Owner::Host);
        assert!(effects.backend.bound_gpu.is_none());
        assert!(!effects.backend.alive[Door::Zorin as usize]);
    }
}

#[test]
fn windows_stop_leaves_the_egpu_free_for_zorin_with_an_eight_gib_aperture() {
    let (mut supervisor, mut effects) = stopped_fixture();
    effects.plans[0].argv.push(corridor::NATIVE_CONTEXT_GPU.into());
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
    assert_eq!(effects.zorin_hostmem, 8 << 30);
    assert_eq!(effects.backend.gpu, [false; 2]);

    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);
    assert_eq!(supervisor.state(Door::Windows), DoorState::Stopped);
    assert_eq!(supervisor.owner(), Owner::Host);
    assert_eq!(effects.backend.gpu, [false; 2]);
    assert_eq!(effects.backend.requested, 16);
    assert!(effects.backend.loan);

    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Stop);
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
    assert_eq!(effects.zorin_hostmem, 0);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.gpu, [true; 2]);

    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.gpu, [true; 2]);
}

#[test]
fn growth_replaces_a_pending_request_when_host_pressure_rises() {
    let (mut supervisor, mut effects) = stopped_fixture();
    effects.backend.stall = true;
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
    assert_eq!(effects.backend.requested, 16);

    effects.backend.requested = 16;
    effects.backend.size = 8;
    effects.backend.available_memory = None;
    effects.deadline = effects.backend.now() + Duration::from_secs(1);
    effects.grow_memory(16).unwrap();
    assert_eq!(effects.backend.requested, 8);
    assert_eq!(effects.backend.size, 8);
}

#[test]
fn asynchronous_growth_withdraws_the_unfilled_budget_under_pressure() {
    const GIB: u64 = 1 << 30;
    let (mut supervisor, mut effects) = stopped_fixture();
    effects.plans[0].base_memory = 7 * GIB;
    effects.plans[0].extra_memory = 21 * GIB;
    effects.backend.available_memory = Some(21 * GIB);
    effects.backend.stall = true;
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);

    effects.backend.size = 4 * GIB;
    effects.backend.available_memory = Some(3 * GIB + GIB / 2);
    effects.backend.time += Duration::from_secs(2);
    effects.backend.qmp_disconnected = true;
    effects.refresh_growth();
    assert!(effects.pending_growth.is_some());
    effects.backend.qmp_disconnected = false;
    effects.backend.time += Duration::from_secs(2);
    effects.refresh_growth();
    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert_eq!(effects.backend.requested, 4 * GIB);
    assert_eq!(effects.assignment(Door::Zorin).unwrap().memory, 11 * GIB);
    assert!(effects.pending_growth.is_none());
}

#[test]
fn mid_start_exit_reconciles_resources() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.crash = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.gpu, [true; 2]);
    assert_eq!(effects.backend.size, 16);
}

#[test]
fn double_start_and_stop_during_start() {
    let (mut supervisor, mut effects) = fixture();
    let action = supervisor
        .request(Door::Windows, Command::Start, Duration::ZERO)
        .unwrap()
        .unwrap();
    assert!(
        supervisor
            .request(Door::Windows, Command::Start, Duration::ZERO)
            .unwrap()
            .is_none()
    );
    let outcome = effects.run(action);
    let action = supervisor.observe(action.ticket, outcome, Duration::ZERO).unwrap();
    let outcome = effects.run(action);
    assert_eq!(effects.backend.size, 0);
    let stale = supervisor.observe(action.ticket, outcome, Duration::ZERO).unwrap();
    let rollback = supervisor
        .request(Door::Windows, Command::Stop, Duration::ZERO)
        .unwrap()
        .unwrap();
    assert!(
        supervisor
            .observe(stale.ticket, Outcome::Done, Duration::ZERO)
            .is_none()
    );
    drive(&mut supervisor, &mut effects, Some(rollback));
    assert_eq!(supervisor.state(Door::Windows), DoorState::Stopped);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.size, 16);
}

#[test]
fn wide_windows_binds_and_launches_with_the_resolved_gpu() {
    let (mut supervisor, effects) = stopped_fixture();
    let mut effects = effects.with_wide_windows(plans()[Door::Windows as usize].clone());
    assert!(effects.set_windows_wide(true));
    let resolved = ["0000:74:00.1".to_string(), "0000:74:00.0".to_string()];
    effects.set_gpu(resolved.clone());

    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);

    assert_eq!(supervisor.state(Door::Windows), DoorState::Running);
    assert_eq!(effects.backend.bound_gpu, Some(resolved.clone()));
    assert_eq!(effects.backend.launched_gpu, Some(resolved));
}

#[derive(Clone, Copy, Debug)]
pub(crate) enum ReleaseFailure {
    Missing,
    MissingDependency,
    Script,
    Holders,
    Timeout,
    Qga,
}

impl ReleaseFailure {
    pub(crate) const ALL: [Self; 6] = [
        Self::Missing,
        Self::MissingDependency,
        Self::Script,
        Self::Holders,
        Self::Timeout,
        Self::Qga,
    ];
}

#[derive(Default)]
pub(crate) struct Fake {
    usb: Option<std::path::PathBuf>,
    pads: [BTreeMap<String, Value>; 2],
    pad_requests: Vec<(String, Value)>,
    lose_pad_add_reply: bool,
    lose_pad_delete_reply: bool,
    pad_unattached: bool,
    usb_resets: usize,
    ac: bool,
    power: Vec<PowerPolicy>,
    power_error: Option<io::ErrorKind>,
    /// vCPUs the last Windows launch plan asked for (the wide plan has more).
    windows_vcpus: usize,
    bound_gpu: Option<[String; 2]>,
    launched_gpu: Option<[String; 2]>,
    pub(crate) available_memory: Option<u64>,
    memory_available_after_zorin_launch: Option<u64>,
    resident_shmem: Option<u64>,
    growth_guard_error: bool,
    guarded_charge: Option<u64>,
    memory_block: Option<u64>,
    pub(crate) priorities: Vec<(Door, Priority)>,
    /// Shared so a test can plug the eGPU after the runtime owns the backend.
    pub(crate) gpu_absent: std::sync::Arc<std::sync::atomic::AtomicBool>,
    /// Shared so a test can end the running Windows child with a QMP SHUTDOWN reason.
    pub(crate) windows_exit: std::sync::Arc<std::sync::Mutex<Option<&'static str>>>,
    pub(crate) zorin_mapping_fault: std::sync::Arc<std::sync::atomic::AtomicBool>,
    reset: bool,
    time: Duration,
    log: Vec<String>,
    alive: [bool; 2],
    gpu: [bool; 2],
    windows_gpu: [bool; 2],
    size: u64,
    requested: u64,
    loan: bool,
    events: Vec<Value>,
    missing_gpu_event: bool,
    windows_gpu_unrealized: bool,
    stall: bool,
    fail_loan_pin: bool,
    disconnect_after_grow: bool,
    qmp_disconnected: bool,
    zorin_paused: bool,
    /// Bytes a shrink leaves plugged, like unmovable pages in ZONE_NORMAL blocks.
    shortfall: u64,
    pub(crate) crash: bool,
    pub(crate) windows_launch_error: Option<&'static str>,
    pub(crate) ignore_powerdown: bool,
    pub(crate) occupied_qmp: Option<&'static str>,
    pub(crate) release_failure: Option<ReleaseFailure>,
    pub(crate) legacy_release_only: bool,
    pub(crate) release_gate: Option<(std::sync::mpsc::Sender<()>, std::sync::mpsc::Receiver<()>)>,
    pub(crate) miner_running: std::sync::Arc<std::sync::atomic::AtomicBool>,
    fail_zorin_quit: bool,
    fail_zorin_kill: bool,
}

impl Backend for Fake {
    fn usb_devices(&self) -> Option<&Path> {
        self.usb.as_deref()
    }

    fn reconnect_usb_input(&mut self, _: &gamepads::Identity, _: gamepads::Address) -> io::Result<()> {
        self.usb_resets += 1;
        Ok(())
    }

    fn on_ac(&mut self) -> bool {
        self.ac
    }

    fn set_power_policy(&mut self, policy: &PowerPolicy) -> io::Result<()> {
        if let Some(error) = self.power_error {
            return Err(error.into());
        }
        self.power.push(policy.clone());
        Ok(())
    }

    fn priority(&mut self, door: Door, policy: Priority) {
        self.priorities.push((door, policy));
    }

    fn cpuset(&mut self, door: Door, cpus: &[i64]) {
        self.log.push(format!("cpuset:{door:?}:{cpus:?}"));
    }

    fn available_memory(&self) -> Option<u64> {
        self.available_memory
    }

    fn zorin_resident_shmem(&self) -> u64 {
        self.resident_shmem.unwrap_or(u64::MAX)
    }

    fn guard_zorin_growth(&mut self, charge: u64) -> Result<()> {
        self.log.push("growth guard".into());
        if self.growth_guard_error {
            return Err("memory controller unavailable".into());
        }
        self.guarded_charge = Some(charge);
        Ok(())
    }

    fn now(&self) -> Duration {
        self.time
    }

    fn check_qmp_closed(&self, path: &Path) -> io::Result<()> {
        if self.occupied_qmp.is_some_and(|occupied| path == Path::new(occupied)) {
            return Err(io::Error::other("wide Windows QMP is occupied"));
        }
        Ok(())
    }

    fn launch(&mut self, door: Door, plan: &LaunchPlan, has_gpu: bool, _: Duration) -> Result<()> {
        self.cpuset(door, &plan.allowed_cpus(&plan.pins[..plan.base_cpus]));
        self.log.push(format!("launch:{door:?}"));
        self.launched_gpu = has_gpu.then(|| plan.gpu.clone());
        if door == Door::Windows {
            if let Some(reason) = self.windows_launch_error.take() {
                return Err(reason.into());
            }
            self.windows_vcpus = plan.base_cpus;
        }
        self.alive[door as usize] = true;
        self.pads[door as usize].clear();
        if door == Door::Zorin {
            if let Some(available) = self.memory_available_after_zorin_launch {
                self.available_memory = Some(available);
            }
            self.gpu = [has_gpu; 2];
            self.miner_running.store(has_gpu, std::sync::atomic::Ordering::Relaxed);
            self.size = 0;
            self.requested = 0;
            self.loan = false;
        } else {
            self.windows_gpu = [has_gpu && !self.windows_gpu_unrealized; 2];
        }
        Ok(())
    }

    fn exited(&mut self, door: Door) -> Result<bool> {
        if door == Door::Windows
            && let Some(reason) = self.windows_exit.lock().unwrap().take()
        {
            self.alive[door as usize] = false;
            self.reset = reason == "guest-reset";
        }
        if door == Door::Zorin && self.zorin_mapping_fault.load(std::sync::atomic::Ordering::Relaxed) {
            self.alive[door as usize] = false;
        }
        Ok(!self.alive[door as usize])
    }

    fn exit_description(&self, door: Door) -> Option<String> {
        self.exit_failure(door)
    }

    fn exit_failure(&self, door: Door) -> Option<String> {
        (door == Door::Zorin && self.zorin_mapping_fault.load(std::sync::atomic::Ordering::Relaxed))
            .then(|| "Zorin stopped: graphics/RTX mapping error".into())
    }

    fn take_guest_reset(&mut self, door: Door) -> bool {
        door == Door::Windows && std::mem::take(&mut self.reset)
    }

    fn kill(&mut self, door: Door, _: Duration) -> Result<()> {
        if door == Door::Zorin {
            if self.fail_zorin_kill {
                return Err("cannot kill Zorin QEMU".into());
            }
            self.miner_running.store(false, std::sync::atomic::Ordering::Relaxed);
        }
        self.log.push(format!("exit:{door:?}"));
        self.alive[door as usize] = false;
        Ok(())
    }

    fn qmp(&mut self, door: Door, cmd: &str, args: Option<Value>, _: Duration) -> Result<Value> {
        self.log.push(cmd.into());
        if door == Door::Zorin && self.qmp_disconnected {
            return Err("QMP disconnected".into());
        }
        let args = args.unwrap_or_default();
        let delete = |id: &str| {
            json!({"event":"DEVICE_DELETED","data":{
            "device":id,"path":format!("/machine/peripheral/{id}")}})
        };
        Ok(match cmd {
            // A paused (-S) guest has no bus numbers yet, so QEMU lists nothing behind the
            // Windows root port, exactly as on the laptop.
            "query-pci" if door == Door::Windows => json!([{"devices":[{"qdev_id":"rp_hp"}]}]),
            "query-pci" => {
                let devices: Vec<_> = GPU
                    .into_iter()
                    .zip(self.gpu)
                    .filter(|(_, exists)| *exists)
                    .map(|(f, _)| json!({"qdev_id":gpu_id(f)}))
                    .collect();
                json!([{"devices":[{"pci_bridge":{"devices":devices}}]}])
            }
            "qom-list" => {
                assert_eq!(args["path"], "/machine/peripheral");
                let mut list = vec![json!({"name":"rp_hp","type":"child<pcie-root-port>"})];
                let present = if door == Door::Zorin {
                    self.gpu
                } else {
                    self.windows_gpu
                };
                for (f, _) in GPU.into_iter().zip(present).filter(|(_, exists)| *exists) {
                    list.push(json!({"name":gpu_id(f),"type":"child<vfio-pci>"}));
                }
                list.extend(
                    self.pads[door as usize]
                        .keys()
                        .map(|id| json!({"name":id,"type":"child<usb-host>"})),
                );
                json!(list)
            }
            "query-cpus-fast" => {
                if door == Door::Windows && self.crash {
                    self.alive[door as usize] = false;
                    return Err("QEMU crashed".into());
                }
                let mut cpus = vec![json!({"cpu-index":0,"thread-id":10})];
                if door == Door::Windows {
                    cpus.extend((1..self.windows_vcpus).map(|i| json!({"cpu-index":i,"thread-id":20 + i})));
                }
                if door == Door::Zorin && self.loan {
                    cpus.push(json!({"cpu-index":1,"thread-id":11}));
                }
                json!(cpus)
            }
            "query-iothreads" => json!([{"id":"io0","thread-id":12}]),
            "query-status" => json!({
                "status": if door == Door::Zorin && self.zorin_paused { "paused" } else { "running" }
            }),
            "query-hotpluggable-cpus" => json!([
                {"type":"host-x86_64-cpu","vcpus-count":1,"props":{"socket-id":0,"core-id":1,"thread-id":0},
                    "qom-path":self.loan.then_some("/machine/peripheral/loan-cpu-1")},
                {"type":"host-x86_64-cpu","vcpus-count":1,"props":{"socket-id":0,"core-id":0,"thread-id":0},"qom-path":"/machine/base"}
            ]),
            "qom-get" if args["property"] == "block-size" => json!(self.memory_block.unwrap_or(1)),
            "qom-get" if args["property"] == "attached" => {
                let id = args["path"]
                    .as_str()
                    .unwrap()
                    .strip_prefix("/machine/peripheral/")
                    .unwrap();
                assert!(self.pads[door as usize].contains_key(id));
                json!(!self.pad_unattached)
            }
            "qom-get" => json!(self.requested),
            "qom-set" => {
                self.requested = args["value"].as_u64().unwrap();
                if self.requested > self.size && self.disconnect_after_grow {
                    self.qmp_disconnected = true;
                    return Err("QMP disconnected".into());
                }
                if !self.stall {
                    let shortfall = if self.requested < self.size { self.shortfall } else { 0 };
                    self.size = self.requested + shortfall;
                    self.events
                        .push(json!({"event":"MEMORY_DEVICE_SIZE_CHANGE","data":{"id":"vm0"}}));
                }
                json!({})
            }
            "query-memory-devices" => json!([{"type":"virtio-mem","data":{"id":"vm0","size":self.size}}]),
            "device_add" | "device_del" if args["id"].as_str().is_some_and(|id| id.starts_with("pad-")) => {
                assert!(self.alive[door as usize]);
                let id = args["id"].as_str().unwrap();
                self.pad_requests.push((cmd.into(), args.clone()));
                if cmd == "device_add" {
                    assert!(self.pads[door as usize].insert(id.into(), args.clone()).is_none());
                    if std::mem::take(&mut self.lose_pad_add_reply) {
                        return Err("QMP response timeout".into());
                    }
                } else {
                    assert!(self.pads[door as usize].remove(id).is_some());
                    if std::mem::take(&mut self.lose_pad_delete_reply) {
                        return Err("QMP response timeout".into());
                    }
                    self.events.push(delete(id));
                }
                json!({})
            }
            "device_del" if args["id"] == "egpu-gfx" => {
                if !self.missing_gpu_event {
                    if door == Door::Windows {
                        self.windows_gpu = [false; 2];
                    } else {
                        self.gpu = [false; 2];
                    }
                    self.events.extend([delete("egpu-gfx"), delete("egpu-audio")]);
                }
                json!({})
            }
            "device_del" => {
                assert_eq!(args["id"], "loan-cpu-1");
                assert!(!self.zorin_paused, "CPU eject requires a running guest");
                self.loan = false;
                self.events.push(delete("loan-cpu-1"));
                json!({})
            }
            "device_add" => {
                let gpu = if door == Door::Windows {
                    &mut self.windows_gpu
                } else {
                    &mut self.gpu
                };
                match args["id"].as_str().unwrap() {
                    "egpu-audio" => gpu[0] = true,
                    "egpu-gfx" => {
                        assert!(gpu[0]);
                        assert_eq!(args["rombar"], 0, "GOP ROM must not run on a used RTX");
                        gpu[1] = true;
                    }
                    "loan-cpu-1" => self.loan = true,
                    other => panic!("unexpected device {other}"),
                }
                json!({})
            }
            "system_powerdown" | "quit" => {
                if cmd == "quit" && door == Door::Zorin && self.fail_zorin_quit {
                    return Err("QMP quit failed".into());
                }
                if cmd == "quit" || !self.ignore_powerdown {
                    self.kill(door, Duration::ZERO)?;
                }
                json!({})
            }
            "cont" | "stop" => {
                if door == Door::Zorin {
                    self.zorin_paused = cmd == "stop";
                }
                json!({})
            }
            _ => panic!("unexpected QMP command {cmd}"),
        })
    }

    fn event(&mut self, _: Door, matches: &mut dyn FnMut(&Value) -> bool, deadline: Duration) -> Result<Value> {
        let Some(index) = self.events.iter().position(matches) else {
            self.time = deadline;
            return Err("event timed out".into());
        };
        Ok(self.events.remove(index))
    }

    fn guest_gpu_tool(&mut self, tool: GuestGpuTool, deadline: Duration) -> Result<bool> {
        match tool {
            GuestGpuTool::ResumeMiner if self.legacy_release_only => return Err("unsupported miner command".into()),
            GuestGpuTool::ResumeMiner | GuestGpuTool::MinerEvent => {
                self.log.push(format!("{tool:?}"));
                assert_eq!(self.gpu, [true; 2]);
                self.miner_running.store(true, std::sync::atomic::Ordering::Relaxed);
                return Ok(true);
            }
            _ => {}
        }
        if matches!(self.release_failure, Some(ReleaseFailure::Missing))
            || (self.legacy_release_only && tool == GuestGpuTool::Release)
        {
            self.log.push(format!("missing:{tool:?}"));
            return Ok(false);
        }
        self.log.push("release".into());
        self.miner_running.store(false, std::sync::atomic::Ordering::Relaxed);
        if let Some((entered, proceed)) = self.release_gate.take() {
            entered.send(()).unwrap();
            proceed.recv_timeout(Duration::from_secs(2)).unwrap();
        }
        Err(match self.release_failure {
            None => return Ok(true),
            Some(ReleaseFailure::Missing) => unreachable!(),
            Some(ReleaseFailure::MissingDependency) => "GPU release requires fuser",
            Some(ReleaseFailure::Script) => "GPU release script failed with exit code 1",
            Some(ReleaseFailure::Holders) => "NVIDIA devices are still in use",
            Some(ReleaseFailure::Timeout) => {
                self.time = self.time.max(deadline);
                "GPU release timed out"
            }
            Some(ReleaseFailure::Qga) => "QGA connection lost after guest-exec",
        }
        .into())
    }

    fn resolve_gpu(&self, configured: &[String; 2]) -> Result<[String; 2]> {
        if self.gpu_absent.load(std::sync::atomic::Ordering::Relaxed) {
            return Err("unavailable: absent".into());
        }
        Ok(configured.clone())
    }

    fn bind_gpu(&mut self, devices: &[String; 2]) -> Result<()> {
        self.bound_gpu = Some(devices.clone());
        self.verify_binding(devices)
    }

    fn verify_binding(&mut self, _: &[String; 2]) -> Result<()> {
        Ok(())
    }

    fn affinity(&mut self, door: Door, tid: i32, _: &[i64]) -> io::Result<()> {
        if door == Door::Zorin && tid == 11 && self.fail_loan_pin {
            return Err(io::Error::other("loan vCPU pin failed"));
        }
        Ok(())
    }

    fn pause(&mut self) {
        self.time += Duration::from_millis(1);
    }
}

/// Both doors stopped and the eGPU on the host, as right after boot.
pub(crate) fn stopped_fixture() -> (Supervisor, Effects<Fake>) {
    (
        Supervisor::new(Duration::from_secs(1)),
        Effects::new(
            Fake {
                available_memory: Some(u64::MAX),
                ..Fake::default()
            },
            plans(),
        ),
    )
}

pub(crate) fn plans() -> [LaunchPlan; 2] {
    let zorin = LaunchPlan {
        argv: vec![],
        qmp: "fake-qmp".into(),
        qga: "fake-qga".into(),
        pins: vec![4, 0],
        housekeeping: vec![8],
        emulator: vec![4, 8],
        base_cpus: 1,
        base_memory: 7,
        usb_gamepads: false,
        extra_memory: 16,
        gpu: ["fake-audio".into(), "fake-gfx".into()],
    };
    let windows = LaunchPlan {
        pins: vec![0],
        emulator: vec![8],
        base_memory: 16,
        extra_memory: 0,
        ..zorin.clone()
    };
    [zorin, windows]
}

pub(crate) fn fixture() -> (Supervisor, Effects<Fake>) {
    let (mut supervisor, mut effects) = stopped_fixture();
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Start);
    effects.backend.log.clear();
    (supervisor, effects)
}

fn transition(supervisor: &mut Supervisor, effects: &mut Effects<Fake>, door: Door, command: Command) {
    let action = supervisor.request(door, command, effects.backend.now()).unwrap();
    drive(supervisor, effects, action);
}

fn drive(supervisor: &mut Supervisor, effects: &mut Effects<Fake>, mut action: Option<Action>) {
    while let Some(step) = action {
        let outcome = effects.run(step);
        action = supervisor.observe(step.ticket, outcome, effects.backend.now());
    }
}

#[test]
fn gpu_less_zorin_lends_resources_without_gpu_release() {
    let (mut supervisor, mut effects) = fixture();
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Stop);
    let start = supervisor
        .request_with_gpu(Door::Zorin, Command::Start, Duration::ZERO, false)
        .unwrap();
    drive(&mut supervisor, &mut effects, start);
    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert_eq!(supervisor.owner(), Owner::Host);
    assert_eq!(effects.backend.gpu, [false; 2]);

    effects.backend.log.clear();
    effects.backend.crash = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Host);
    assert_eq!(effects.backend.gpu, [false; 2]);
    assert_eq!(effects.backend.size, 16);
    assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
    assert!(!effects.backend.log.iter().any(|entry| entry == "release"));

    effects.backend.crash = false;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Windows);
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);
    assert_eq!(supervisor.owner(), Owner::Zorin);
    assert_eq!(effects.backend.gpu, [true; 2]);
    assert_eq!(effects.backend.size, 16);
}

#[test]
fn windows_hot_add_and_confirmed_hot_delete_use_both_functions() {
    let (mut supervisor, mut effects) = fixture();
    transition(&mut supervisor, &mut effects, Door::Zorin, Command::Stop);
    let launch = supervisor
        .request_with_gpu(Door::Windows, Command::Start, Duration::ZERO, false)
        .unwrap();
    drive(&mut supervisor, &mut effects, launch);
    assert_eq!(effects.backend.windows_gpu, [false; 2]);

    effects.attach_windows_gpu().unwrap();
    assert_eq!(effects.backend.windows_gpu, [true; 2]);
    effects.detach_running_gpu(Door::Windows).unwrap();
    assert_eq!(effects.backend.windows_gpu, [false; 2]);
    assert!(
        !effects
            .backend
            .events
            .iter()
            .any(|event| event["event"] == "DEVICE_DELETED")
    );
}

#[test]
fn windows_hot_delete_requires_both_events() {
    let (mut supervisor, mut effects) = fixture();
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    effects.backend.missing_gpu_event = true;
    assert!(effects.detach_running_gpu(Door::Windows).is_err());
    assert_eq!(effects.backend.windows_gpu, [true; 2]);
}

#[test]
fn windows_gamepads_follow_usb_and_guest_lifecycle() {
    use std::fs;

    let sysfs = UsbFixture::new();
    let gamepad = [0x05, 1, 0x09, 5, 0xa1, 1, 0xc0];
    let pointer = [0x05, 1, 0x09, 2, 0xa1, 1, 0xc0];
    let keyboard = [0x05, 1, 0x09, 6, 0xa1, 1, 0xc0];
    let mixed = [0x05, 1, 0x09, 5, 0xa1, 1, 0xc0, 0x09, 2, 0xa1, 1, 0xc0];
    let vendor_only = [0x06, 0, 0xff, 0x09, 5, 0xa1, 1, 0xc0];
    sysfs.device("2", 1, &[("ff", "5d", "01", None), ("ff", "fd", "13", None)]); // Xbox 360 wired.
    sysfs.device("2.1", 2, &[("ff", "5d", "81", None)]); // Wireless receiver behind a hub.
    sysfs.device("2.2", 3, &[("ff", "47", "d0", None)]); // Xbox One / Series.
    sysfs.device("2.3", 4, &[("ff", "5d", "47", None)]); // 8BitDo XInput mode.
    fs::write(sysfs.0.join("1-2.3/idVendor"), "2dc8").unwrap();
    fs::write(sysfs.0.join("1-2.3/bDeviceClass"), "ff").unwrap();
    sysfs.device(
        "3",
        5,
        &[
            ("01", "01", "00", None),
            ("01", "02", "00", None),
            ("03", "00", "00", Some(&gamepad)),
        ],
    );
    fs::write(sysfs.0.join("1-3/idVendor"), "054c").unwrap(); // DualSense with audio.
    sysfs.device("4", 6, &[("03", "00", "00", Some(&[0x0b, 4, 0, 1, 0, 0xa1, 1, 0xc0]))]); // Extended usage.
    sysfs.device(
        "5",
        7,
        &[
            ("03", "01", "02", Some(&pointer)),
            ("03", "00", "00", Some(&vendor_only)),
        ],
    );
    sysfs.device("6", 8, &[("03", "01", "01", Some(&keyboard))]);
    fs::write(sysfs.0.join("1-6/removable"), "fixed").unwrap();
    sysfs.device(
        "7",
        9,
        &[("03", "00", "00", Some(&[0x05, 0x0d, 0x09, 5, 0xa1, 1, 0xc0]))],
    );
    for (port, addr, class) in [("8", 10, "0e"), ("9", 11, "09"), ("10", 12, "08")] {
        sysfs.device(port, addr, &[(class, "00", "00", None), ("ff", "5d", "47", None)]);
    }
    fs::write(sysfs.0.join("1-9/bDeviceClass"), "09").unwrap();
    sysfs.device("11", 13, &[("03", "00", "00", Some(&mixed))]);
    sysfs.device("12", 14, &[("03", "00", "00", Some(&vendor_only))]);
    sysfs.device("13", 15, &[("ff", "5d", "47", None)]);
    fs::write(sysfs.0.join("1-13/bNumConfigurations"), "2").unwrap();

    let (mut supervisor, mut effects) = stopped_fixture();
    effects.backend.usb = Some(sysfs.0.clone());
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    effects.sync_usb(None);
    assert!(effects.backend.pad_requests.is_empty());
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);

    effects.plans[Door::Windows as usize].usb_gamepads = true;
    effects.sync_usb(None);
    assert!(effects.backend.pad_requests.is_empty());
    assert_eq!(effects.usb_status()[0]["owner"], "host");
    assert_eq!(effects.usb_status()[0]["status"], "Connects when Windows starts");
    assert_eq!(effects.usb_status()[7]["movable"], false); // Built-in keyboard.

    effects.backend.lose_pad_add_reply = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    effects.sync_usb(None);
    let win = Door::Windows as usize;
    assert_eq!(
        effects.backend.pads[win].keys().map(String::as_str).collect::<Vec<_>>(),
        ["pad-1-1", "pad-1-2", "pad-1-3", "pad-1-4", "pad-1-5", "pad-1-6"]
    );
    assert_eq!(
        effects.backend.pads[win]["pad-1-2"],
        json!({
            "id":"pad-1-2","driver":"usb-host","bus":"usb0.0","hostbus":1,"hostaddr":2,
            "hostport":"2.1","vendorid":4660,"productid":22136
        })
    );
    assert_eq!(effects.usb_status()[0]["owner"], "host"); // Reply was lost, verify first.

    // Claiming a USB device unbinds host drivers and removes their HID nodes.
    fs::remove_dir_all(sysfs.0.join("1-3/1-3:1.2/0003:1234:5678.0001")).unwrap();
    effects.sync_usb(None);
    assert_eq!(effects.usb_status()[0]["owner"], "windows");
    assert_eq!(effects.usb_status()[4]["owner"], "windows");
    assert_eq!(effects.backend.pad_requests.len(), 6);

    fs::remove_dir_all(sysfs.0.join("1-2")).unwrap();
    // A replacement keyboard can reuse the former pad's bus and address.
    sysfs.device("17", 1, &[("03", "00", "00", Some(&keyboard))]);
    fs::remove_dir_all(sysfs.0.join("1-2.3")).unwrap();
    sysfs.device("2.3", 16, &[("03", "00", "00", Some(&gamepad))]); // Switch to HID on the same port.
    effects.sync_usb(None);
    assert_eq!(
        effects.backend.pad_requests[6..]
            .iter()
            .map(|(command, args)| (command.as_str(), args["id"].as_str().unwrap()))
            .collect::<Vec<_>>(),
        [
            ("device_del", "pad-1-1"),
            ("device_del", "pad-1-4"),
            ("device_add", "pad-1-16")
        ]
    );

    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);
    assert!(effects.backend.pads[win].is_empty());
    assert_eq!(effects.backend.pad_requests.len(), 14);
    effects.sync_usb(None);
    assert_eq!(effects.backend.pad_requests.len(), 14);

    // The test removed the HID node to emulate QEMU claiming it, restore it as the host would.
    let hid = sysfs.0.join("1-3/1-3:1.2/0003:1234:5678.0001");
    fs::create_dir(&hid).unwrap();
    fs::write(hid.join("report_descriptor"), gamepad).unwrap();
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    effects.sync_usb(None);
    assert_eq!(effects.backend.pads[win].len(), 5);
    effects.backend.alive[win] = false;
    assert!(effects.reap(Door::Windows).unwrap());
    assert!(effects.usb_status().iter().all(|device| device["owner"] == "host"));
}

#[test]
fn usb_move_and_reconnect_recover_from_ambiguous_qmp_replies() {
    use super::gamepads::{UsbAction, UsbOwner};

    let sysfs = UsbFixture::new();
    sysfs.device("2", 2, &[("ff", "47", "d0", None)]);
    let (mut supervisor, mut effects) = fixture();
    effects.backend.usb = Some(sysfs.0.clone());
    effects.plans[Door::Zorin as usize].usb_gamepads = true;
    effects.plans[Door::Windows as usize].usb_gamepads = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    effects.backend.pad_unattached = true;
    effects.sync_usb(None);
    let status = effects.usb_status();
    assert_eq!(status[0]["owner"], "host");
    assert_eq!(status[0]["target"], "windows");
    assert!(status[0]["status"].as_str().unwrap().contains("Try Fix"));
    let id = status[0]["id"].as_str().unwrap().to_owned();
    effects.backend.pad_unattached = false;
    effects.sync_usb(Some(UsbAction::Reconnect { id: id.clone() }));
    assert_eq!(effects.usb_status()[0]["owner"], "windows");

    effects.backend.lose_pad_delete_reply = true;
    effects.sync_usb(Some(UsbAction::Move {
        id: id.clone(),
        owner: UsbOwner::Guest(Door::Zorin),
    }));
    assert_eq!(effects.usb_status()[0]["target"], "zorin");
    assert!(effects.backend.pads[Door::Zorin as usize].is_empty());
    effects.sync_usb(None);
    assert_eq!(effects.usb_status()[0]["owner"], "zorin");
    assert!(effects.backend.pads[Door::Windows as usize].is_empty());

    effects.sync_usb(Some(UsbAction::Move {
        id: id.clone(),
        owner: UsbOwner::Host,
    }));
    effects.sync_usb(None);
    assert_eq!(effects.usb_status()[0]["owner"], "host");
    assert_eq!(effects.usb_status()[0]["target"], "host");
    assert!(effects.backend.pads[Door::Zorin as usize].is_empty());
    assert!(effects.backend.pads[Door::Windows as usize].is_empty());

    effects.sync_usb(Some(UsbAction::Reconnect { id: id.clone() }));
    assert_eq!(effects.usb_status()[0]["status"], "Reconnected to Host");
    assert_eq!(effects.backend.usb_resets, 1);

    std::fs::remove_dir_all(sysfs.0.join("1-2")).unwrap();
    sysfs.device("3", 2, &[("03", "01", "01", None)]);
    effects.sync_usb(Some(UsbAction::Move {
        id,
        owner: UsbOwner::Guest(Door::Windows),
    }));
    assert!(
        effects
            .usb_error()
            .unwrap()
            .contains("Device unplugged or changed modes")
    );
    assert_eq!(effects.usb_status()[0]["kind"], "keyboard");
    assert!(effects.backend.pads[Door::Windows as usize].is_empty());
}

#[test]
fn settings_socket_moves_usb_devices_without_focusing_or_starting_doors() {
    use crate::{control::serve_settings_connection, runtime::Runtime};
    use corridor::control::exchange;
    use std::{os::unix::net::UnixStream, time::Instant};

    let sysfs = UsbFixture::new();
    sysfs.device("2", 2, &[("ff", "5d", "01", None)]);
    sysfs.device("3", 3, &[("03", "01", "01", None)]);
    std::fs::write(sysfs.0.join("1-3/removable"), "fixed").unwrap();
    let (supervisor, mut effects) = fixture();
    effects.backend.usb = Some(sysfs.0.clone());
    effects.plans[Door::Zorin as usize].usb_gamepads = true;
    effects.plans[Door::Windows as usize].usb_gamepads = true;
    let mut runtime = Runtime::from_parts(supervisor, effects, |_| panic!("USB must never focus a door"));
    let send = |runtime: &mut Runtime<Fake>, command: Value| {
        let (client, server) = UnixStream::pair().unwrap();
        let task = std::thread::spawn(move || exchange(client, &command).unwrap());
        serve_settings_connection(server, runtime).unwrap();
        task.join().unwrap()
    };
    let wait = |runtime: &mut Runtime<Fake>| {
        let began = Instant::now();
        loop {
            runtime.poll().unwrap();
            let reply = send(runtime, json!({"command":"usb","action":"list"}));
            if reply["pending"] == false && reply["devices"].as_array().is_some_and(|devices| !devices.is_empty()) {
                break reply;
            }
            assert!(began.elapsed() < Duration::from_secs(2), "{reply}");
            std::thread::sleep(Duration::from_millis(1));
        }
    };
    runtime.usb_changed();
    let original = wait(&mut runtime);
    assert_eq!(original["devices"][0]["owner"], "host");
    let controller = original["devices"][0]["id"].clone();
    let keyboard = original["devices"][1]["id"].clone();
    assert_eq!(
        send(
            &mut runtime,
            json!({"command":"usb","action":"move","id":keyboard,"owner":"zorin"})
        )["ok"],
        false
    );
    let move_to = |runtime: &mut Runtime<Fake>, owner| {
        let reply = send(
            runtime,
            json!({"command":"usb","action":"move","id":controller,"owner":owner}),
        );
        assert_eq!(reply["pending"], true);
        wait(runtime)
    };
    assert_eq!(move_to(&mut runtime, "zorin")["devices"][0]["owner"], "zorin");
    let waiting = move_to(&mut runtime, "windows");
    assert_eq!(waiting["devices"][0]["owner"], "host");
    assert_eq!(waiting["devices"][0]["target"], "windows");
    let status = runtime.dispatch(json!({"command":"status"}));
    assert_eq!(status["doors"]["windows"]["state"], "stopped");
    assert_eq!(status["foreground"], Value::Null);
    assert_eq!(move_to(&mut runtime, "host")["devices"][0]["target"], "host");
}

type UsbInterface<'a> = (&'a str, &'a str, &'a str, Option<&'a [u8]>);

struct UsbFixture(std::path::PathBuf);

impl UsbFixture {
    fn new() -> Self {
        static SEQUENCE: std::sync::atomic::AtomicU32 = std::sync::atomic::AtomicU32::new(0);
        let sequence = SEQUENCE.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!("corridord-usb-{}-{sequence}", std::process::id()));
        std::fs::create_dir(&path).unwrap();
        Self(path)
    }

    fn device(&self, port: &str, address: u8, interfaces: &[UsbInterface<'_>]) {
        use std::{fs, os::unix::fs::symlink};

        let name = format!("1-{port}");
        let path = self.0.join(&name);
        fs::create_dir(&path).unwrap();
        fs::write(path.join("busnum"), "1\n").unwrap();
        fs::write(path.join("devpath"), port).unwrap();
        fs::write(path.join("idVendor"), "1234").unwrap();
        fs::write(path.join("idProduct"), "5678").unwrap();
        fs::write(path.join("removable"), "removable").unwrap();
        fs::write(path.join("devnum"), format!("{address}\n")).unwrap();
        fs::write(path.join("bDeviceClass"), "00\n").unwrap();
        fs::write(path.join("bNumConfigurations"), "1\n").unwrap();
        fs::write(path.join("bNumInterfaces"), format!("{}\n", interfaces.len())).unwrap();
        for (index, (class, subclass, protocol, descriptor)) in interfaces.iter().enumerate() {
            let interface = path.join(format!("{name}:1.{index}"));
            fs::create_dir(&interface).unwrap();
            fs::write(interface.join("bInterfaceClass"), class).unwrap();
            fs::write(interface.join("bInterfaceSubClass"), subclass).unwrap();
            fs::write(interface.join("bInterfaceProtocol"), protocol).unwrap();
            if let Some(descriptor) = descriptor {
                let hid = interface.join("0003:1234:5678.0001");
                let raw = hid.join("hidraw/hidraw0");
                fs::create_dir_all(&raw).unwrap();
                symlink("../..", raw.join("device")).unwrap();
                fs::write(hid.join("report_descriptor"), descriptor).unwrap();
            }
        }
    }
}

impl Drop for UsbFixture {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn shrink_asks_the_zorin_agent_to_drop_its_page_cache() {
    use std::io::{BufRead, BufReader};
    use std::os::unix::net::UnixListener;

    let dir = std::env::temp_dir().join(format!("corridor-drop-{}", std::process::id()));
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join("zorin.qga");
    let listener = UnixListener::bind(&path).unwrap();
    let agent = std::thread::spawn(move || {
        let (stream, _) = listener.accept().unwrap();
        let mut line = String::new();
        BufReader::new(&stream).read_line(&mut line).unwrap();
        std::io::Write::write_all(&mut &stream, b"{\"return\": {\"pid\": 7}}\n").unwrap();
        line
    });
    let started = std::time::Instant::now();
    super::drop_guest_page_cache(&path);
    assert!(
        started.elapsed() < Duration::from_millis(700),
        "reply was not read promptly"
    );
    let line = agent.join().unwrap();
    let request: serde_json::Value = serde_json::from_str(&line).unwrap();
    assert_eq!(request["execute"], "guest-exec");
    assert_eq!(request["arguments"]["path"], "/bin/sh");
    assert!(request["arguments"]["arg"][1].as_str().unwrap().contains("drop_caches"));
    // A missing agent socket is not an error: the shrink just runs slower.
    super::drop_guest_page_cache(&dir.join("missing.qga"));
    std::fs::remove_dir_all(&dir).unwrap();
}

#[test]
fn legacy_guest_resumes_the_miner_after_both_functions_return() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.legacy_release_only = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Windows);
    assert!(effects.backend.log.iter().any(|entry| entry == "missing:Release"));
    effects.backend.log.clear();

    transition(&mut supervisor, &mut effects, Door::Windows, Command::Stop);

    assert_eq!(supervisor.owner(), Owner::Zorin);
    let log = &effects.backend.log;
    let pair_attached = log
        .iter()
        .enumerate()
        .filter(|(_, entry)| *entry == "device_add")
        .nth(1)
        .unwrap()
        .0;
    let miner_resumed = log.iter().position(|entry| entry == "MinerEvent").unwrap();
    assert!(pair_attached < miner_resumed);
}

#[test]
fn fallback_escalates_to_quit_then_kill_before_windows_boots() {
    let (mut supervisor, mut effects) = fixture();
    effects.backend.release_failure = Some(ReleaseFailure::Script);
    effects.backend.ignore_powerdown = true;
    effects.backend.fail_zorin_quit = true;
    transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
    assert_eq!(supervisor.owner(), Owner::Windows);
    assert_eq!(supervisor.state(Door::Windows), DoorState::Running);
    let log = &effects.backend.log;
    for pair in ["release", "system_powerdown", "quit", "exit:Zorin", "launch:Windows"].windows(2) {
        let index = |entry| log.iter().position(|value| value == entry).unwrap();
        assert!(index(pair[0]) < index(pair[1]), "{log:?}");
    }
}

#[test]
fn all_release_failures_resume_the_miner_if_zorin_cannot_be_stopped() {
    for failure in ReleaseFailure::ALL {
        let (mut supervisor, mut effects) = fixture();
        effects.backend.release_failure = Some(failure);
        effects.backend.ignore_powerdown = true;
        effects.backend.fail_zorin_quit = true;
        effects.backend.fail_zorin_kill = true;
        transition(&mut supervisor, &mut effects, Door::Windows, Command::Start);
        assert_eq!(supervisor.state(Door::Windows), DoorState::Failed, "{failure:?}");
        assert_eq!(supervisor.state(Door::Zorin), DoorState::Running);
        assert_eq!(supervisor.owner(), Owner::Zorin);
        assert_eq!(effects.backend.gpu, [true; 2]);
        assert!(effects.backend.miner_running.load(std::sync::atomic::Ordering::Relaxed));
        assert_eq!(effects.backend.log.last().unwrap(), "ResumeMiner");
        assert!(!effects.backend.log.iter().any(|entry| entry == "launch:Windows"));
    }
}
