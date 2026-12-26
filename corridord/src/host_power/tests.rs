use super::*;
use crate::{control::serve_settings_connection, effects::tests::fixture, runtime::Runtime};
use corridor::control::exchange;
use std::{
    os::unix::{
        fs::{DirBuilderExt, PermissionsExt, symlink},
        net::UnixStream,
    },
    time::{SystemTime, UNIX_EPOCH},
};

struct PowerTree {
    root: PathBuf,
    sys: PathBuf,
    state: PathBuf,
}

impl PowerTree {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "corridord-power-{}-{}",
            std::process::id(),
            SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
        ));
        let sys = root.join("sys");
        let state = root.join("state");
        fs::create_dir_all(&sys).unwrap();
        fs::DirBuilder::new().mode(0o700).create(&state).unwrap();
        Self { root, sys, state }
    }

    fn write(&self, path: &str, value: &str) {
        let target = self.sys.join(path);
        fs::create_dir_all(target.parent().unwrap()).unwrap();
        fs::write(target, value).unwrap();
    }

    fn power(&self) -> HostPower {
        HostPower::new(&self.sys, &self.state)
    }
}

impl Drop for PowerTree {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.root);
    }
}

const FAN1: &str = "class/hwmon/hwmon9/pwm1_enable";
const FAN2: &str = "class/hwmon/hwmon9/pwm2_enable";

#[test]
fn sensors_are_selected_by_driver_and_ppt_label_and_report_units() {
    let tree = PowerTree::new();
    for (path, value) in [
        ("class/hwmon/hwmon1/name", "asus_custom_fan_curve\n"),
        ("class/hwmon/hwmon1/pwm1_enable", "1\n"),
        ("class/hwmon/hwmon9/name", "asus\n"),
        ("class/hwmon/hwmon9/fan1_input", "2300\n"),
        ("class/hwmon/hwmon9/fan2_input", "0\n"),
        (FAN1, "2\n"),
        (FAN2, "2\n"),
        ("class/hwmon/hwmon3/name", "k10temp\n"),
        ("class/hwmon/hwmon3/temp1_input", "41250\n"),
        ("class/hwmon/hwmon4/name", "amdgpu\n"),
        ("class/hwmon/hwmon4/power1_label", "Other\n"),
        ("class/hwmon/hwmon4/power1_input", "99750000\n"),
        ("class/hwmon/hwmon5/name", "amdgpu\n"),
        ("class/hwmon/hwmon5/power1_label", "PPT\n"),
        ("class/hwmon/hwmon5/power1_input", "13750000\n"),
        (PROFILE_CHOICES, "quiet balanced performance\n"),
        (PLATFORM_PROFILE, "quiet\n"),
        (CHARGE_LIMIT, "95\n"),
    ] {
        tree.write(path, value);
    }
    let mut power = tree.power();
    let status = power.status();
    assert_eq!(status["profile"], "quiet");
    assert_eq!(status["profile_choices"], json!(["quiet", "balanced", "performance"]));
    assert_eq!(status["charge_limit"], 95);
    assert_eq!(status["package_watts"], 13.75);
    assert_eq!(status["tctl_celsius"], 41.25);
    assert_eq!(status["fan_rpm"], json!([2300, 0]));
    assert_eq!(status["fan"], "auto");
    assert_eq!(status["fan_control"], true);

    power.set_fan(&json!("full"), DoorState::Stopped).unwrap();
    assert_eq!(fs::read_to_string(tree.sys.join(FAN1)).unwrap(), "0\n");
    assert_eq!(fs::read_to_string(tree.sys.join(FAN2)).unwrap(), "2\n");
    assert_eq!(power.status()["fan"], "full");
}

#[test]
fn power_choices_restore_after_hardware_resets() {
    let tree = PowerTree::new();
    tree.write("class/hwmon/hwmon9/name", "asus\n");
    tree.write(FAN1, "2\n");
    tree.write(CHARGE_LIMIT, "100\n");
    let mut power = tree.power();
    power.set_fan(&json!("full"), DoorState::Stopped).unwrap();
    power.set_charge(&json!(80)).unwrap();
    power.save_profile(PowerProfile::Balanced).unwrap();

    tree.write(FAN1, "2\n");
    tree.write(CHARGE_LIMIT, "100\n");
    let mut fresh = tree.power();
    assert_eq!(fresh.restore(), Some(PowerProfile::Balanced));
    assert_eq!(fresh.status()["fan"], "full");
    assert_eq!(fresh.status()["charge_limit"], 80);
    fresh.set_fan(&json!("auto"), DoorState::Stopped).unwrap();
    assert_eq!(fresh.status()["fan"], "auto");
}

#[test]
fn coldplug_retry_replays_old_limits_and_respects_new_owner_choices() {
    let tree = PowerTree::new();
    let mut power = tree.power();
    power.save(FAN_FILE, "full").unwrap();
    power.save(CHARGE_FILE, "80").unwrap();
    power.restore();
    assert!(power.restore.is_some());
    tree.write("class/hwmon/hwmon9/name", "asus\n");
    tree.write(FAN1, "2\n");
    tree.write(CHARGE_LIMIT, "100\n");
    power.set_charge(&json!(95)).unwrap();
    power.retry_restore(Instant::now() + Duration::from_secs(2));
    assert_eq!(power.status()["fan"], "full");
    assert_eq!(power.status()["charge_limit"], 95);
    assert!(power.restore.is_none());
}

#[test]
fn invalid_or_unsupported_requests_have_no_side_effects() {
    let tree = PowerTree::new();
    tree.write(PROFILE_CHOICES, "balanced\n");
    tree.write(PLATFORM_PROFILE, "balanced\n");
    let mut power = tree.power();
    assert_eq!(power.status()["fan_control"], false);
    assert_eq!(power.status()["fan_rpm"], json!([null, null]));
    assert!(power.status()["package_watts"].is_null());
    assert!(power.profile_choice(&json!("quiet")).is_err());
    assert!(power.profile_choice(&json!("../../platform_profile")).is_err());
    assert!(power.set_fan(&json!("full"), DoorState::Stopped).is_err());
    assert!(power.set_fan(&json!("1"), DoorState::Stopped).is_err());
    assert!(power.set_charge(&json!(80)).is_err());
    tree.write(CHARGE_LIMIT, "100\n");
    for bad_value in [json!(101), json!(-10), json!(0), json!(42.7), json!("80")] {
        assert!(power.set_charge(&bad_value).is_err());
    }
    assert_eq!(power.status()["charge_limit"], 100);
    assert_eq!(fs::read_dir(&tree.state).unwrap().count(), 0);
}

#[test]
fn charging_remains_at_the_previous_limit_if_state_cannot_be_saved() {
    let tree = PowerTree::new();
    tree.write(CHARGE_LIMIT, "100\n");
    fs::create_dir(tree.state.join(CHARGE_FILE)).unwrap();
    let mut power = tree.power();
    assert!(power.set_charge(&json!(65)).unwrap_err().starts_with("Save"));
    assert_eq!(power.status()["charge_limit"], 100);
}

#[test]
fn storage_replaces_stale_links_with_private_files_and_declines_linked_state() {
    let tree = PowerTree::new();
    let target = tree.state.join("unrelated");
    fs::write(&target, "balanced\n").unwrap();
    fs::set_permissions(&target, fs::Permissions::from_mode(0o600)).unwrap();
    let profile = tree.state.join(PROFILE_FILE);
    symlink(&target, profile.with_extension("tmp")).unwrap();
    let mut power = tree.power();
    power.save_profile(PowerProfile::PowerSaver).unwrap();

    assert_eq!(fs::read_to_string(&target).unwrap(), "balanced\n");
    assert_eq!(fs::symlink_metadata(&profile).unwrap().mode() & 0o777, 0o600);
    assert_eq!(power.restore(), Some(PowerProfile::PowerSaver));
    fs::remove_file(&profile).unwrap();
    symlink(&target, &profile).unwrap();
    assert!(power.restore().is_none());
}

#[test]
fn restricted_socket_dispatches_power_commands_and_blocks_door_lifecycle() {
    let tree = PowerTree::new();
    tree.write(CHARGE_LIMIT, "100\n");
    tree.write(PROFILE_CHOICES, "low-power balanced performance\n");
    tree.write(PLATFORM_PROFILE, "low-power\n");
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_host_power(tree.power());
    for (request, allowed) in [
        (json!({"command":"power", "action":"profile", "value":"quiet"}), true),
        (json!({"command":"power", "action":"charge", "value":80}), true),
        (json!({"command":"power", "action":"profile", "value":"manual"}), false),
        (json!({"command":"power", "action":"otherwise"}), false),
        (json!({"command":"start", "door":"windows"}), false),
        (json!({"command":"show", "door":"zorin"}), false),
        (json!({"command":"gpu", "action":"detach"}), false),
        (
            json!({"command":"ready", "door":"windows", "input":true, "frame":true}),
            false,
        ),
    ] {
        let (client, server) = UnixStream::pair().unwrap();
        let task = std::thread::spawn(move || exchange(client, &request).unwrap());
        serve_settings_connection(server, &mut runtime).unwrap();
        let reply = task.join().unwrap();
        assert_eq!(reply["ok"], allowed, "{reply}");
    }
    assert_eq!(tree.power().restore(), Some(PowerProfile::PowerSaver));
    assert_eq!(tree.power().status()["charge_limit"], 80);
}

#[test]
fn quiet_prefers_the_explicit_quiet_firmware_setting() {
    assert_eq!(kernel_profile("low-power", "balanced quiet low-power"), "quiet");
    assert_eq!(kernel_profile("low-power", "balanced low-power"), "low-power");
    assert_eq!(kernel_profile("balanced", "balanced quiet"), "balanced");
}

#[test]
fn windows_fan_policy_respects_explicit_auto_and_full_for_every_door_state() {
    for (state, expected) in [
        (DoorState::Starting, FanMode::Full),
        (DoorState::Running, FanMode::Full),
        (DoorState::Stopping, FanMode::Auto),
        (DoorState::Stopped, FanMode::Auto),
        (DoorState::Failed, FanMode::Auto),
    ] {
        assert_eq!(requested_fan(state, None), expected);
        for choice in [FanMode::Auto, FanMode::Full] {
            assert_eq!(requested_fan(state, Some(choice)), choice);
        }
    }
}

fn finish_fan_update(power: &mut HostPower, state: DoorState, now: Instant) {
    power.follow_windows_fan(state, now);
    let deadline = Instant::now() + Duration::from_secs(2);
    while power.fan_worker.is_some() {
        assert!(Instant::now() < deadline, "fan worker did not finish");
        thread::sleep(Duration::from_millis(1));
        power.follow_windows_fan(state, now);
    }
}

#[test]
fn automatic_fan_retries_for_coldplug_and_reselecting_follow_windows_restores_policy() {
    let tree = PowerTree::new();
    let mut power = tree.power();
    let now = Instant::now();
    finish_fan_update(&mut power, DoorState::Starting, now);
    assert!(power.fan_failed);
    tree.write("class/hwmon/hwmon9/name", "asus\n");
    tree.write(FAN1, "2\n");

    let retry = now + Duration::from_secs(5);
    finish_fan_update(&mut power, DoorState::Running, retry);
    assert_eq!(power.status()["fan"], "full");
    assert_eq!(power.status()["fan_preference"], "windows");
    assert!(!power.fan_failed);

    finish_fan_update(&mut power, DoorState::Failed, retry);
    assert_eq!(power.status()["fan"], "auto");

    power.set_fan(&json!("auto"), DoorState::Running).unwrap();
    let mut restored = tree.power();
    restored.restore();
    finish_fan_update(&mut restored, DoorState::Starting, retry);
    assert_eq!(restored.status()["fan"], "auto");
    assert_eq!(restored.status()["fan_preference"], "auto");

    restored.set_fan(&json!("windows"), DoorState::Running).unwrap();
    assert_eq!(restored.status()["fan"], "full");
    let mut restored = tree.power();
    restored.restore();
    finish_fan_update(&mut restored, DoorState::Stopped, retry);
    assert_eq!(restored.status()["fan"], "auto");
    assert_eq!(restored.status()["fan_preference"], "windows");
}

#[test]
fn unavailable_fan_does_not_block_windows_start_or_stop() {
    let tree = PowerTree::new();
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_host_power(tree.power());
    for (command, expected) in [("start", "running"), ("stop", "stopped")] {
        let reply = runtime.dispatch(json!({"command":command, "door":"windows"}));
        assert_eq!(reply["ok"], true, "{reply}");
        let deadline = Instant::now() + Duration::from_secs(2);
        loop {
            runtime.poll().unwrap();
            let status = runtime.status();
            if status["doors"]["windows"]["state"] == expected {
                break;
            }
            assert!(Instant::now() < deadline, "{status}");
            thread::sleep(Duration::from_millis(1));
        }
    }
    assert!(!tree.sys.join(FAN1).exists());
}

#[test]
fn panel_brightness_defaults_restores_and_clamps() {
    let tree = PowerTree::new();
    let attribute = "class/backlight/panel/brightness";
    tree.write(attribute, "1000\n");
    tree.write("class/backlight/panel/max_brightness", "1000\n");
    let request = |action, value| tree.power().brightness(&json!({"action":action, "value":value}));
    let level = || number::<u32>(&tree.sys.join(attribute)).unwrap();
    tree.power().restore_brightness(Some("unrelated")).unwrap();
    assert_eq!(level(), 1000);
    tree.power().restore_brightness(Some("panel")).unwrap();
    assert_eq!(level(), 400);
    assert_eq!(request("set", 63).unwrap()["percent"], 63);
    assert_eq!(request("up", 0).unwrap()["percent"], 68);
    tree.write(attribute, "1000\n");
    tree.power().restore_brightness(None).unwrap();
    assert_eq!(level(), 680);
    assert!(request("set", 101).is_err());
    assert_eq!(level(), 680);
    assert_eq!(request("set", 0).unwrap()["percent"], 2);
    assert_eq!(request("down", 0).unwrap()["minimum"], 2);
    assert_eq!(level(), 20);
    for (saved, expected) in [("0", 20), ("4000", 1000), ("invalid", 400)] {
        tree.power().save("brightness", saved).unwrap();
        tree.power().restore_brightness(None).unwrap();
        assert_eq!(level(), expected);
    }
    tree.write("class/backlight/panel/max_brightness", "2\n");
    tree.power().save("brightness", "0").unwrap();
    tree.power().restore_brightness(None).unwrap();
    assert_eq!(level(), 1);
}
