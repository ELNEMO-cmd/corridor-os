use super::*;
use crate::{effects::tests::fixture, runtime::Runtime, state::Door};
use corridor::control::exchange;
use serde_json::Value;
use serde_json::json;

fn settings_request<B: Backend + Send + 'static>(runtime: &mut Runtime<B>, request: Value) -> Value {
    let (client, server) = UnixStream::pair().unwrap();
    let task = std::thread::spawn(move || exchange(client, &request).unwrap());
    serve_settings_connection(server, runtime).unwrap();
    task.join().unwrap()
}

#[test]
fn door_actions_reject_stale_confirmations_and_scope_operations() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    let generation = runtime.status()["doors"]["zorin"]["generation"].as_u64().unwrap();
    for request in [
        json!({"command":"door-actions","door":"zorin","action":"force-off","generation":generation}),
        json!({"command":"door-actions","door":"zorin","action":"force-off","confirmed":true,"generation":generation-1}),
        json!({"command":"door-actions","door":"zorin","action":"detach-gpu","generation":generation}),
        json!({"command":"door-actions","door":"zorin","action":"show","generation":generation}),
        json!({"command":"ready","door":"zorin","generation":generation,"input":true,"frame":true}),
    ] {
        assert_eq!(
            settings_request(&mut runtime, request.clone())["ok"],
            false,
            "{request}"
        );
    }
    assert_eq!(runtime.status()["doors"]["zorin"]["state"], "running");
}

#[test]
fn restart_waits_for_a_clean_stop_and_rejects_an_old_force_confirmation() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    let generation = runtime.status()["doors"]["zorin"]["generation"].clone();
    let request = json!({"command":"door-actions","door":"zorin","action":"restart",
                         "confirmed":true,"generation":generation});
    assert_eq!(settings_request(&mut runtime, request)["state"], "stopping");
    assert_eq!(runtime.status()["doors"]["zorin"]["restarting"], true);
    let after = settle(&mut runtime);
    assert_eq!(after["doors"]["zorin"]["state"], "running");
    assert_ne!(after["doors"]["zorin"]["generation"], generation);
    assert_eq!(after["doors"]["zorin"]["restarting"], false);
    let force = |generation: Value| {
        json!({"command":"door-actions","door":"zorin","action":"force-off",
                                          "confirmed":true,"generation":generation})
    };
    assert_eq!(settings_request(&mut runtime, force(generation))["ok"], false);
    let generation = after["doors"]["zorin"]["generation"].clone();
    assert_eq!(settings_request(&mut runtime, force(generation))["ok"], true);
    assert_eq!(settle(&mut runtime)["doors"]["zorin"]["state"], "stopped");
}

#[test]
fn graceful_shutdown_timeout_leaves_the_guest_running_until_force_off() {
    let (state, mut effects) = fixture();
    effects.backend.ignore_powerdown = true;
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    let send = |runtime: &mut Runtime<_>, action| {
        let generation = runtime.status()["doors"]["zorin"]["generation"].clone();
        settings_request(
            runtime,
            json!({"command":"door-actions","door":"zorin","action":action,
                                        "confirmed":true,"generation":generation}),
        )
    };
    assert_eq!(send(&mut runtime, "restart")["ok"], true);
    let after = settle(&mut runtime);
    assert_eq!(after["doors"]["zorin"]["state"], "running");
    assert_eq!(after["doors"]["zorin"]["restarting"], false);
    assert!(
        after["doors"]["zorin"]["last_error"]
            .as_str()
            .unwrap()
            .contains("Powerdown")
    );
    assert_eq!(after["lease"], "zorin");
    assert_eq!(send(&mut runtime, "force-off")["ok"], true);
    assert_eq!(settle(&mut runtime)["doors"]["zorin"]["state"], "stopped");
}

#[test]
fn import_refuses_a_running_zorin_and_restricts_socket_requests() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_zorin_import(|_| {
        panic!("no worker should start for these requests");
    });
    for request in [
        json!({"command":"zorin-import","action":"start"}),
        json!({"command":"zorin-import","action":"start","source":"/"}),
        json!({"command":"zorin-import","action":"start","uid":"1000"}),
        json!({"command":"start","door":"zorin"}),
    ] {
        let reply = settings_request(&mut runtime, request.clone());
        assert_eq!(reply["ok"], false, "{request}: {reply}");
        if request.as_object().unwrap().len() == 2 && request["command"] == "zorin-import" {
            assert!(reply["error"].as_str().unwrap().contains("Shut down"));
        }
    }
}

#[test]
fn an_import_keeps_zorin_offline_and_leaves_other_controls_responsive() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let (entered_tx, entered_rx) = std::sync::mpsc::channel();
    let (release_tx, release_rx) = std::sync::mpsc::channel();
    let release_rx = std::sync::Mutex::new(release_rx);
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_zorin_import(move |uid| {
        entered_tx.send(uid).unwrap();
        release_rx.lock().unwrap().recv().unwrap();
        json!({"ok":true,"state":"complete","imported":["zsh"]})
    });
    let start = json!({"command":"zorin-import","action":"start","uid":1000});
    let status = json!({"command":"zorin-import","action":"status"});
    assert_eq!(settings_request(&mut runtime, start.clone())["state"], "reading");
    assert_eq!(entered_rx.recv_timeout(Duration::from_secs(1)).unwrap(), Some(1000));
    assert_eq!(settings_request(&mut runtime, start)["state"], "reading");
    assert_eq!(settings_request(&mut runtime, status.clone())["state"], "reading");
    assert_eq!(runtime.dispatch(json!({"command":"start","door":"zorin"}))["ok"], false);
    runtime.door_start_both();
    assert_eq!(settle(&mut runtime)["doors"]["windows"]["state"], "running");
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["doors"]["zorin"]["state"],
        "stopped"
    );
    release_tx.send(()).unwrap();
    let deadline = std::time::Instant::now() + Duration::from_secs(1);
    loop {
        let reply = settings_request(&mut runtime, status.clone());
        if reply["state"] == "complete" {
            assert_eq!(reply["imported"], json!(["zsh"]));
            break;
        }
        assert!(std::time::Instant::now() < deadline, "{reply}");
        std::thread::sleep(Duration::from_millis(1));
    }
    assert_eq!(settle(&mut runtime)["doors"]["zorin"]["state"], "running");
}

#[test]
fn status_reports_confirmed_assignments() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    let (client, server) = UnixStream::pair().unwrap();
    let task = std::thread::spawn(move || exchange(client, &json!({"command":"status"})).unwrap());
    serve_connection(server, &mut runtime).unwrap();
    let reply = task.join().unwrap();
    assert_eq!(reply["doors"]["zorin"]["cpus"], json!([4, 0]));
    assert_eq!(reply["doors"]["zorin"]["memory_bytes"], 23);
    assert_eq!(reply["lease"], "zorin");
}

#[test]
fn status_reports_wide_windows_during_the_lifecycle() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()));
    let status = json!({"command":"status"});
    assert_eq!(runtime.dispatch(status.clone())["windows_wide"], false);
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["state"],
        "starting"
    );
    runtime.poll().unwrap();
    let reply = runtime.dispatch(status);
    assert_eq!(reply["doors"]["windows"]["state"], "starting");
    assert_eq!(reply["windows_wide"], true);
    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["windows"]["state"], "running");
    assert_eq!(reply["windows_wide"], true);

    assert_eq!(
        runtime.dispatch(json!({"command":"stop","door":"windows"}))["state"],
        "stopping"
    );
    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["windows"]["state"], "stopped");
    assert_eq!(reply["windows_wide"], false);
}

#[test]
fn control_repeated_start_is_idempotent() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["changed"],
        true
    );
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["changed"],
        false
    );
}

#[test]
fn show_waits_for_current_input_ready() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |door| {
        assert_eq!(door, Door::Zorin);
        Ok(())
    });
    let generation = runtime.dispatch(json!({"command":"status"}))["doors"]["zorin"]["generation"]
        .as_u64()
        .unwrap();
    assert_eq!(
        runtime.dispatch(json!({"command":"show","door":"zorin"}))["pending"],
        true
    );
    runtime.dispatch(json!({"command":"ready","door":"zorin","generation":generation+1,"frame":true,"input":true}));
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["foreground"], Value::Null);
    runtime.dispatch(json!({"command":"ready","door":"zorin","generation":generation,"frame":true,"input":false}));
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["foreground"], Value::Null);
    runtime.dispatch(json!({"command":"ready","door":"zorin","generation":generation,"frame":false,"input":true}));
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["foreground"], "zorin");
}

#[test]
fn stop_cancels_an_in_flight_start() {
    use crate::effects::tests::ReleaseFailure;
    use std::sync::{atomic::Ordering, mpsc};

    for failure in [None, Some(ReleaseFailure::Qga)] {
        let (state, mut effects) = fixture();
        let miner = effects.backend.miner_running.clone();
        effects.backend.release_failure = failure;
        let (entered_tx, entered_rx) = mpsc::channel();
        let (proceed_tx, proceed_rx) = mpsc::channel();
        effects.backend.release_gate = Some((entered_tx, proceed_rx));
        let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
        assert_eq!(
            runtime.dispatch(json!({"command":"start","door":"windows"}))["changed"],
            true
        );
        runtime.poll().unwrap();
        entered_rx.recv_timeout(Duration::from_secs(1)).unwrap();
        assert!(!miner.load(Ordering::Relaxed));
        assert_eq!(
            runtime.dispatch(json!({"command":"stop","door":"windows"}))["state"],
            "stopping"
        );
        proceed_tx.send(()).unwrap();
        let status = settle(&mut runtime);
        assert_eq!(status["doors"]["windows"]["state"], "stopped");
        assert_eq!(status["doors"]["zorin"]["state"], "running");
        assert_eq!(status["lease"], "zorin");
        assert_eq!(status["doors"]["zorin"]["memory_bytes"], 23);
        assert!(miner.load(Ordering::Relaxed));
    }
}

#[test]
fn eco_on_refuses_while_zorin_runs() {
    let (state, effects) = fixture();
    let eco = crate::eco::Eco::new(
        |_| panic!("a running door must prevent the eco session from starting"),
        || Ok(false),
    );
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_eco(eco);
    let reply = runtime.dispatch(json!({"command":"eco","action":"on"}));
    assert_eq!(reply["ok"], false);
    assert!(
        reply["error"]
            .as_str()
            .unwrap()
            .contains("close the Zorin and Windows doors")
    );
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["doors"]["zorin"]["state"],
        "running"
    );
}

#[test]
fn sway_workspace_changes_track_the_visible_door_and_host() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| panic!("workspace already changed"));

    runtime.observe_workspace(Some(Door::Zorin));
    runtime.poll().unwrap();
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["foreground"], "zorin");

    runtime.observe_workspace(None);
    runtime.poll().unwrap();
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["foreground"], Value::Null);
}

fn settle<B: crate::effects::Backend + Send + 'static>(runtime: &mut Runtime<B>) -> Value {
    let started = std::time::Instant::now();
    loop {
        runtime.poll().unwrap();
        let reply = runtime.dispatch(json!({"command":"status"}));
        let doors = &reply["doors"];
        if reply["transaction"].is_null()
            && ["zorin", "windows"]
                .iter()
                .all(|d| !matches!(doors[d]["state"].as_str(), Some("starting" | "stopping")))
        {
            return reply;
        }
        assert!(started.elapsed() < Duration::from_secs(1), "{reply}");
        std::thread::sleep(Duration::from_millis(1));
    }
}

#[test]
fn egpu_hot_attaches_to_a_running_windows_door_and_detaches_safely() {
    use std::sync::{Arc, Mutex, atomic::Ordering};
    let (state, effects) = fixture();
    let absent = effects.backend.gpu_absent.clone();
    absent.store(true, Ordering::Relaxed);
    let notes = Arc::new(Mutex::new(Vec::<String>::new()));
    let seen = notes.clone();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()))
        .with_notify(move |message| seen.lock().unwrap().push(message.into()));
    let gpu = |runtime: &mut Runtime<_>, action| runtime.dispatch(json!({"command":"gpu","action":action}));

    runtime.dispatch(json!({"command":"stop","door":"zorin"}));
    assert_eq!(settle(&mut runtime)["lease"], "host");
    assert_eq!(gpu(&mut runtime, "attach")["ok"], false, "no running Windows door");

    // Windows starts without the eGPU.
    let reply = runtime.dispatch(json!({"command":"start","door":"windows"}));
    assert_eq!(reply["ok"], true, "{reply}");
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "running");
    assert_eq!(status["lease"], "host");
    assert_eq!(status["gpu_unavailable"], "unavailable: absent");

    absent.store(false, Ordering::Relaxed);
    assert_eq!(gpu(&mut runtime, "attach")["changed"], true);
    assert_eq!(gpu(&mut runtime, "attach")["changed"], false);
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["lease"], "windows");

    assert_eq!(gpu(&mut runtime, "detach")["changed"], true);
    assert_eq!(runtime.dispatch(json!({"command":"status"}))["lease"], "host");
    assert_eq!(gpu(&mut runtime, "detach")["changed"], false);
    assert_eq!(gpu(&mut runtime, "bogus")["ok"], false);
    assert!(
        notes.lock().unwrap().iter().any(|n| n.contains("safe to unplug")),
        "{notes:?}"
    );
}

#[test]
fn autostart_starts_windows_then_zorin_once_windows_runs() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_autostart([Door::Windows, Door::Zorin]);
    let started = std::time::Instant::now();
    loop {
        runtime.poll().unwrap();
        let reply = runtime.dispatch(json!({"command":"status"}));
        let doors = &reply["doors"];
        if doors["zorin"]["state"] != "stopped" {
            assert_eq!(doors["windows"]["state"], "running", "{reply}");
        }
        if doors["zorin"]["state"] == "running" {
            assert_eq!(reply["lease"], "windows");
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(1), "{reply}");
        std::thread::sleep(Duration::from_millis(1));
    }
}

#[test]
fn autostart_continues_past_a_door_that_fails_to_start() {
    let (state, mut effects) = crate::effects::tests::stopped_fixture();
    effects.backend.crash = true;
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_autostart([Door::Windows, Door::Zorin]);
    let started = std::time::Instant::now();
    loop {
        let reply = settle(&mut runtime);
        if reply["doors"]["zorin"]["state"] == "running" {
            assert_eq!(reply["doors"]["windows"]["state"], "failed", "{reply}");
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(1), "{reply}");
    }
}

#[test]
fn a_windows_guest_reboot_is_a_cold_restart_and_a_poweroff_is_a_stop() {
    let (state, effects) = fixture();
    let exit = effects.backend.windows_exit.clone();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_egpu_when_free(false);
    runtime.dispatch(json!({"command":"start","door":"windows"}));
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "running");
    let generation = status["doors"]["windows"]["generation"].as_u64().unwrap();

    *exit.lock().unwrap() = Some("guest-reset");
    let started = std::time::Instant::now();
    loop {
        let status = settle(&mut runtime);
        if status["doors"]["windows"]["generation"].as_u64().unwrap() > generation {
            assert_eq!(status["doors"]["windows"]["state"], "running", "{status}");
            assert_eq!(status["lease"], "windows");
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(1), "{status}");
    }

    *exit.lock().unwrap() = Some("guest-shutdown");
    settle(&mut runtime);
    for _ in 0..20 {
        runtime.poll().unwrap();
    }
    let status = settle(&mut runtime);
    assert_ne!(status["doors"]["windows"]["state"], "running", "{status}");
    assert_eq!(status["lease"], "host");
}

#[test]
fn door_hotkeys_parse_open_and_close_bindings() {
    use crate::runtime::door_hotkey;
    assert_eq!(door_hotkey("nop corridor-open zorin"), Some((Door::Zorin, true)));
    assert_eq!(door_hotkey("nop corridor-show zorin"), Some((Door::Zorin, true)));
    assert_eq!(door_hotkey("nop corridor-show windows"), Some((Door::Windows, true)));
    assert_eq!(door_hotkey("nop corridor-close windows"), Some((Door::Windows, false)));
    assert_eq!(
        door_hotkey(r#"nop corridor-open windows; [app_id="^corridor-windows$"] focus"#),
        Some((Door::Windows, true))
    );
    assert_eq!(door_hotkey("nop corridor-gpu-detach"), None);
    assert_eq!(door_hotkey("nop corridor-open host"), None);
}

#[test]
fn open_hotkey_starts_a_stopped_door_in_the_background() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["doors"]["windows"]["state"],
        "stopped"
    );
    runtime.door_key(Door::Windows, true);
    let reply = runtime.dispatch(json!({"command":"status"}));
    assert_eq!(reply["doors"]["windows"]["state"], "starting");
    // The boot stays off-screen; the bar shows a loading pill until the guest answers.
    assert_eq!(reply["pending_foreground"], Value::Null);
}

#[test]
fn close_hotkey_powers_down_a_running_door() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["doors"]["zorin"]["state"],
        "running"
    );
    runtime.door_key(Door::Zorin, false);
    assert_eq!(settle(&mut runtime)["doors"]["zorin"]["state"], "stopped");
}

#[test]
fn close_hotkey_waits_for_the_other_door_transaction() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    runtime.door_key(Door::Windows, true);
    runtime.door_key(Door::Zorin, false);

    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["windows"]["state"], "running");
    assert_eq!(reply["doors"]["zorin"]["state"], "stopped");
}

#[test]
fn close_hotkey_cancels_stopped_door_autostart() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_autostart([Door::Windows, Door::Zorin]);
    runtime.door_key(Door::Windows, false);

    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["zorin"]["state"], "running");
    assert_eq!(reply["doors"]["windows"]["state"], "stopped");
}

#[test]
fn open_hotkey_supersedes_a_deferred_close() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    runtime.door_key(Door::Windows, true);
    runtime.door_key(Door::Zorin, false);
    runtime.door_key(Door::Zorin, true);

    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["windows"]["state"], "running");
    assert_eq!(reply["doors"]["zorin"]["state"], "running");
}

#[test]
fn open_hotkey_leaves_a_running_door_to_sway_focus() {
    // Waiting for readiness on a running door would strand the switch.
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| panic!("sway focuses running doors itself"));
    runtime.door_key(Door::Zorin, true);
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["pending_foreground"],
        Value::Null
    );
}

#[test]
fn open_tick_focuses_a_ready_running_viewer_only() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    let mut switched = Vec::new();
    runtime.door_tick(Door::Zorin, true, |_| panic!("a booting viewer cannot take focus"));
    let generation = runtime.boot_probe_generation(Door::Zorin).unwrap();
    runtime.set_booted(Door::Zorin, generation);
    runtime.door_tick(Door::Zorin, true, |door| {
        switched.push(door);
        Ok(())
    });
    runtime.door_tick(Door::Windows, true, |door| {
        switched.push(door);
        Ok(())
    });
    runtime.door_tick(Door::Windows, true, |door| {
        switched.push(door);
        Ok(())
    });

    assert_eq!(switched, [Door::Zorin]);
    let reply = runtime.status();
    assert_eq!(reply["doors"]["windows"]["state"], "starting");
    assert_eq!(reply["pending_foreground"], Value::Null);

    runtime.door_tick(Door::Windows, false, |_| unreachable!());
    runtime.door_tick(Door::Windows, true, |_| unreachable!());
    assert_eq!(settle(&mut runtime)["doors"]["windows"]["state"], "stopped");
}

#[test]
fn door_switch_failure_is_scoped_and_clears_on_retry() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    let generation = runtime.boot_probe_generation(Door::Zorin).unwrap();
    runtime.set_booted(Door::Zorin, generation);
    runtime.door_tick(Door::Zorin, true, |_| Err(std::io::Error::other("viewer missing")));
    let status = runtime.status();
    assert_eq!(
        status["doors"]["zorin"]["last_error"],
        "Switch · focus viewer: viewer missing"
    );
    assert_eq!(status["doors"]["windows"]["last_error"], Value::Null);
    runtime.door_tick(Door::Zorin, true, |_| Ok(()));
    assert_eq!(runtime.status()["doors"]["zorin"]["last_error"], Value::Null);
}

fn with_wide_windows(
    effects: crate::effects::Effects<crate::effects::tests::Fake>,
) -> crate::effects::Effects<crate::effects::tests::Fake> {
    let normal = crate::effects::tests::plans()[1].clone();
    effects.with_wide_windows(crate::config::LaunchPlan {
        pins: vec![0, 4],
        base_cpus: 2,
        base_memory: normal.base_memory + (8 << 30),
        ..normal
    })
}

#[test]
fn wide_windows_requires_host_memory_headroom() {
    use std::sync::{Arc, Mutex};
    let threshold = 12_u64 << 30;
    for (available, wide) in [(Some(threshold - 1), false), (Some(threshold), true), (None, false)] {
        let (state, mut effects) = crate::effects::tests::stopped_fixture();
        effects.backend.available_memory = available;
        let notes = Arc::new(Mutex::new(Vec::<String>::new()));
        let seen = notes.clone();
        let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()))
            .with_notify(move |message| seen.lock().unwrap().push(message.into()));

        assert_eq!(
            runtime.dispatch(json!({"command":"start","door":"windows"}))["ok"],
            true
        );
        let status = settle(&mut runtime);
        assert_eq!(status["doors"]["windows"]["state"], "running");
        assert_eq!(status["windows_wide"], wide, "MemAvailable={available:?}");
        assert_eq!(
            status["doors"]["windows"]["cpus"],
            if wide { json!([0, 4]) } else { json!([0]) }
        );
        assert_eq!(
            status["doors"]["windows"]["memory_bytes"],
            if wide { json!(16 + (8_u64 << 30)) } else { json!(16) }
        );
        assert_eq!(notes.lock().unwrap().len(), usize::from(!wide));
    }
}

#[test]
fn windows_takes_zorins_cores_when_it_opens_without_zorin() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()));
    runtime.dispatch(json!({"command":"stop","door":"zorin"}));
    settle(&mut runtime);
    runtime.dispatch(json!({"command":"start","door":"windows"}));
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["cpus"], json!([0, 4]), "{status}");
}

#[test]
fn windows_keeps_its_own_cores_beside_a_running_zorin() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()));
    runtime.dispatch(json!({"command":"start","door":"windows"}));
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["cpus"], json!([0]), "{status}");
}

#[test]
fn zorin_will_not_open_beside_a_wide_windows() {
    use std::sync::{Arc, Mutex};
    let (state, effects) = fixture();
    let notes = Arc::new(Mutex::new(Vec::<String>::new()));
    let seen = notes.clone();
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()))
        .with_notify(move |message| seen.lock().unwrap().push(message.into()));
    runtime.dispatch(json!({"command":"stop","door":"zorin"}));
    settle(&mut runtime);
    runtime.dispatch(json!({"command":"start","door":"windows"}));
    settle(&mut runtime);
    let reply = runtime.dispatch(json!({"command":"start","door":"zorin"}));
    assert_eq!(reply["ok"], false, "{reply}");
    assert_eq!(settle(&mut runtime)["doors"]["zorin"]["state"], "stopped");
    assert!(
        notes.lock().unwrap().iter().any(|n| n.contains("restart Windows")),
        "{notes:?}"
    );
    // Once Windows is closed, Zorin opens again.
    runtime.dispatch(json!({"command":"stop","door":"windows"}));
    settle(&mut runtime);
    assert_eq!(runtime.dispatch(json!({"command":"start","door":"zorin"}))["ok"], true);
}

#[test]
fn autostart_keeps_windows_normal_when_zorin_follows() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime =
        Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(())).with_autostart([Door::Windows, Door::Zorin]);
    let started = std::time::Instant::now();
    loop {
        let reply = settle(&mut runtime);
        if reply["doors"]["zorin"]["state"] == "running" {
            assert_eq!(reply["doors"]["windows"]["cpus"], json!([0]), "{reply}");
            break;
        }
        assert!(started.elapsed() < Duration::from_secs(1), "{reply}");
    }
}

#[test]
fn bar_clicks_arrive_as_sway_ticks_with_the_hotkey_command() {
    use crate::runtime::sway_command;
    let tick = json!({"first": false, "payload": "nop corridor-open zorin"});
    assert_eq!(
        sway_command(&tick).and_then(crate::runtime::door_hotkey),
        Some((Door::Zorin, true))
    );
    let binding = json!({"change": "run", "binding": {"command": "nop corridor-close windows"}});
    assert_eq!(
        sway_command(&binding).and_then(crate::runtime::door_hotkey),
        Some((Door::Windows, false))
    );
    // The first tick only acknowledges the subscription.
    assert_eq!(sway_command(&json!({"first": true, "payload": ""})), None);
}

#[test]
fn opening_an_off_door_stays_on_home_even_when_its_viewer_maps() {
    use std::sync::atomic::Ordering;

    let (state, effects) = crate::effects::tests::stopped_fixture();
    effects.backend.gpu_absent.store(true, Ordering::Relaxed);
    let mut runtime = Runtime::from_parts(state, effects, |_| panic!("a boot must not take the screen"));
    runtime.door_tick(Door::Windows, true, |_| panic!("door was stopped"));
    runtime.observe_viewer(Door::Windows, true);
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "running");
    assert_eq!(status["foreground"], Value::Null);
    assert_eq!(status["pending_foreground"], Value::Null);
}

#[test]
fn status_reports_the_last_rejected_kiosk_request() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    assert_eq!(runtime.status()["last_error"], Value::Null);
    runtime.door_key(Door::Zorin, true);
    runtime.door_tick(Door::Windows, true, |_| panic!("request must be rejected"));
    let status = runtime.status();
    assert_eq!(status["doors"]["windows"]["state"], "stopped");
    assert_eq!(status["last_error"]["door"], "windows");
    assert_eq!(status["last_error"]["action"], "open");
    assert_eq!(
        status["last_error"]["reason"],
        "lifecycle transaction busy or lease quarantined"
    );
    assert!(status["last_error"]["timestamp"].as_f64().unwrap() > 0.0);
    assert_eq!(status["pending_foreground"], Value::Null);
}

#[test]
fn ultra_windows_tick_stops_eco_before_opening_wide_windows() {
    use std::sync::atomic::{AtomicBool, Ordering};

    static ACTIVE: AtomicBool = AtomicBool::new(true);
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let eco = crate::eco::Eco::new(
        |enabled| {
            assert!(!enabled);
            assert!(ACTIVE.swap(false, Ordering::SeqCst));
            Ok(())
        },
        || Ok(ACTIVE.load(Ordering::SeqCst)),
    );
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["ok"], true, "{reply}");
    assert!(!ACTIVE.load(Ordering::SeqCst));
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "running", "{status}");
    assert_eq!(status["doors"]["windows"]["cpus"], json!([0, 4]));
    assert_eq!(status["doors"]["zorin"]["state"], "stopped");
    assert_eq!(status["pending_foreground"], "windows");
}

#[test]
fn ultra_windows_tick_reports_failed_eco_stop_without_starting_windows() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let eco = crate::eco::Eco::new(|_| Err(io::Error::other("could not stop Ultra")), || Ok(true));
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["ok"], false, "{reply}");
    assert_eq!(reply["error"], "could not stop Ultra");
    let status = settle(&mut runtime);
    assert_eq!(status["ultra_windows_error"], reply["error"]);
    assert_eq!(status["doors"]["windows"]["state"], "stopped");
    assert_eq!(status["pending_foreground"], Value::Null);
}

#[test]
fn ultra_windows_tick_refuses_to_stop_eco_if_zorin_has_a_queued_start() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let eco = crate::eco::Eco::new(|_| panic!("a queued Zorin start blocks the transition"), || Ok(true));
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()))
        .with_autostart([Door::Zorin])
        .with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["ok"], false, "{reply}");
    assert!(reply["error"].as_str().unwrap().contains("Zorin"));
    assert_eq!(runtime.status()["doors"]["windows"]["state"], "stopped");
}

#[test]
fn ultra_windows_tick_rejects_an_unavailable_wide_plan_before_stopping_eco() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let eco = crate::eco::Eco::new(|_| panic!("a missing wide plan blocks the transition"), || Ok(true));
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["ok"], false, "{reply}");
    assert!(reply["error"].as_str().unwrap().contains("wide Windows plan"));
    assert_eq!(runtime.status()["doors"]["windows"]["state"], "stopped");
}

#[test]
fn ultra_windows_tick_keeps_eco_on_without_wide_memory_headroom() {
    let (state, mut effects) = crate::effects::tests::stopped_fixture();
    effects.backend.available_memory = Some(3 << 30);
    let eco = crate::eco::Eco::new(|_| panic!("insufficient memory blocks Ultra stop"), || Ok(true));
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["ok"], false, "{reply}");
    assert!(reply["error"].as_str().unwrap().contains("memory headroom"));
    assert_eq!(runtime.status()["doors"]["windows"]["state"], "stopped");
}

#[test]
fn ultra_windows_tick_requires_a_confirmed_eco_stop() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let eco = crate::eco::Eco::new(
        |enabled| {
            assert!(!enabled);
            Ok(())
        },
        || Ok(true),
    );
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["ok"], false, "{reply}");
    assert!(reply["error"].as_str().unwrap().contains("ultra power mode off"));
    assert_eq!(runtime.status()["doors"]["windows"]["state"], "stopped");
}

#[test]
fn ultra_windows_tick_publishes_a_later_launch_failure_without_retrying_a_queued_start() {
    use std::sync::atomic::{AtomicBool, Ordering};

    static ACTIVE: AtomicBool = AtomicBool::new(true);
    let (state, mut effects) = crate::effects::tests::stopped_fixture();
    effects.backend.windows_launch_error = Some("Windows storage is unavailable");
    let eco = crate::eco::Eco::new(
        |enabled| {
            ACTIVE.store(enabled, Ordering::SeqCst);
            Ok(())
        },
        || Ok(ACTIVE.load(Ordering::SeqCst)),
    );
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()))
        .with_autostart([Door::Windows])
        .with_eco(eco);
    assert_eq!(runtime.ultra_windows_tick()["ok"], true);
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "failed", "{status}");
    assert_eq!(status["ultra_windows_error"], "Windows storage is unavailable");
}

#[test]
fn ultra_windows_tick_rejects_an_inactive_eco_session() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let eco = crate::eco::Eco::new(|_| panic!("Ultra is already off"), || Ok(false));
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["error"], "ultra power mode is not active");
    assert_eq!(runtime.status()["ultra_windows_error"], reply["error"]);
    assert_eq!(runtime.status()["doors"]["windows"]["state"], "stopped");
}

#[test]
fn ultra_windows_tick_checks_a_distinct_wide_plan_socket_before_stopping_eco() {
    let (state, mut effects) = crate::effects::tests::stopped_fixture();
    effects.backend.occupied_qmp = Some("occupied-wide-qmp");
    let effects = effects.with_wide_windows(crate::config::LaunchPlan {
        qmp: "occupied-wide-qmp".into(),
        ..crate::effects::tests::plans()[1].clone()
    });
    let eco = crate::eco::Eco::new(|_| panic!("the wide plan QMP is occupied"), || Ok(true));
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_eco(eco);
    let reply = runtime.ultra_windows_tick();
    assert_eq!(reply["error"], "wide Windows QMP is occupied");
    assert_eq!(runtime.status()["doors"]["windows"]["state"], "stopped");
}

#[test]
fn start_failure_retains_the_original_step_after_reconciliation() {
    let (state, mut effects) = crate::effects::tests::stopped_fixture();
    effects.backend.windows_launch_error = Some("open KVM: Permission denied (os error 13)");
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["ok"],
        true
    );
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "failed");
    assert_eq!(status["last_error"]["action"], "start");
    assert_eq!(status["last_error"]["step"], "Launch { gpu: true }");
    assert_eq!(
        status["last_error"]["reason"],
        "open KVM: Permission denied (os error 13)"
    );
    assert!(
        status["doors"]["windows"]["last_error"]
            .as_str()
            .unwrap()
            .contains("Permission denied")
    );
}

#[test]
fn an_unexpected_vfio_abort_keeps_the_reason_after_door_reconciliation() {
    use std::sync::atomic::Ordering;
    let (state, effects) = fixture();
    let fault = effects.backend.zorin_mapping_fault.clone();
    let (notify, notifications) = std::sync::mpsc::channel();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_notify(move |reason| {
        notify.send(reason.to_owned()).unwrap();
    });
    fault.store(true, Ordering::Relaxed);
    let status = settle(&mut runtime);
    let reason = "Zorin stopped: graphics/RTX mapping error";
    assert_eq!(status["doors"]["zorin"]["state"], "failed");
    assert_eq!(status["last_error"]["reason"], reason);
    assert!(
        status["doors"]["zorin"]["last_error"]
            .as_str()
            .unwrap()
            .ends_with(reason)
    );
    assert_eq!(notifications.try_recv().unwrap(), reason);
}

#[test]
fn rejected_lifecycle_request_exposes_its_action_and_step() {
    let (state, mut effects) = crate::effects::tests::stopped_fixture();
    effects.backend.available_memory = Some(12 << 30);
    let mut runtime = Runtime::from_parts(state, with_wide_windows(effects), |_| Ok(()));
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["ok"],
        true
    );
    let response = runtime.dispatch(json!({"command":"start","door":"zorin"}));
    assert_eq!(response["ok"], false);
    let error = &runtime.status()["last_error"];
    assert_eq!(error["door"], "zorin");
    assert_eq!(error["action"], "start");
    assert_eq!(error["step"], "request");
    assert_eq!(error["reason"], response["error"]);
}

#[test]
fn start_ticks_open_both_doors_without_changing_the_screen() {
    use crate::runtime::door_start_tick;
    assert_eq!(door_start_tick("nop corridor-start zorin"), Some(Door::Zorin));
    assert_eq!(door_start_tick("nop corridor-start windows"), Some(Door::Windows));
    assert_eq!(door_start_tick("nop corridor-open zorin"), None);
    assert_eq!(door_start_tick("nop corridor-start host"), None);

    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    runtime.door_start(Door::Zorin);
    runtime.door_start(Door::Windows);
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["pending_foreground"],
        Value::Null
    );

    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["zorin"]["state"], "running");
    assert_eq!(reply["doors"]["windows"]["state"], "running");
    assert_eq!(reply["pending_foreground"], Value::Null);
    assert_eq!(reply["foreground"], Value::Null);
}

#[test]
fn start_both_tick_starts_windows_normally_then_zorin() {
    use crate::runtime::door_start_both_tick;
    assert!(door_start_both_tick("nop corridor-start both"));
    assert!(!door_start_both_tick("nop corridor-start zorin"));

    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    runtime.door_start_both();
    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["zorin"]["state"], "running");
    assert_eq!(reply["doors"]["windows"]["state"], "running");
    assert_eq!(reply["windows_wide"], false);
    assert_eq!(reply["pending_foreground"], Value::Null);
}

#[test]
fn a_running_door_reports_booted_once_its_guest_agent_answers() {
    let (state, effects) = crate::effects::tests::stopped_fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    assert!(runtime.boot_probe_generation(Door::Windows).is_none());
    runtime.door_start(Door::Windows);
    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["windows"]["state"], "running");
    assert_eq!(reply["doors"]["windows"]["booted"], false);
    let generation = runtime.boot_probe_generation(Door::Windows).unwrap();
    runtime.set_booted(Door::Windows, generation - 1);
    assert_eq!(runtime.boot_probe_generation(Door::Windows), Some(generation));
    runtime.set_booted(Door::Windows, generation);
    assert!(runtime.boot_probe_generation(Door::Windows).is_none());
    assert_eq!(
        runtime.dispatch(json!({"command":"status"}))["doors"]["windows"]["booted"],
        true
    );

    runtime.door_key(Door::Windows, false);
    let reply = settle(&mut runtime);
    assert_eq!(reply["doors"]["windows"]["state"], "stopped");
    assert_eq!(reply["doors"]["windows"]["booted"], false);
}

#[test]
fn host_shutdown_powers_down_every_door_and_drops_queued_starts() {
    let (state, effects) = fixture();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));
    runtime.dispatch(json!({"command":"stop","door":"zorin"}));
    settle(&mut runtime);
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["ok"],
        true
    );
    settle(&mut runtime);
    runtime.door_start(Door::Zorin);
    let started = std::time::Instant::now();
    while runtime.shut_down_doors() {
        runtime.poll().unwrap();
        assert!(started.elapsed() < Duration::from_secs(1));
        std::thread::sleep(Duration::from_millis(1));
    }
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["zorin"]["state"], "stopped", "{status}");
    assert_eq!(status["doors"]["windows"]["state"], "stopped", "{status}");
}

#[test]
fn journal_replay_requires_confirmation_and_excludes_zorin_lifecycle() {
    use std::{fs, sync::mpsc, time::SystemTime};

    let stamp = SystemTime::now()
        .duration_since(SystemTime::UNIX_EPOCH)
        .unwrap()
        .as_nanos();
    let marker = std::env::temp_dir().join(format!("corridor-zorin-recovery-{stamp}"));
    fs::write(&marker, "").unwrap();
    let status = json!({"command":"zorin-recovery","action":"status"});
    let confirm = json!({"command":"zorin-recovery","action":"confirm-replay"});
    let (state, effects) = fixture();
    let mut running = Runtime::from_parts(state, effects, |_| Ok(())).with_zorin_repair(marker.clone(), || {
        panic!("no repair should start with Zorin running");
    });
    assert_eq!(settings_request(&mut running, status.clone())["can_repair"], false);
    assert_eq!(settings_request(&mut running, confirm.clone())["ok"], false);

    let (state, effects) = crate::effects::tests::stopped_fixture();
    let (entered_tx, entered_rx) = mpsc::channel();
    let (release_tx, release_rx) = mpsc::channel();
    let release_rx = std::sync::Mutex::new(release_rx);
    let mut stopped = Runtime::from_parts(state, effects, |_| Ok(()))
        .with_zorin_repair(marker.clone(), move || {
            entered_tx.send(()).unwrap();
            release_rx.lock().unwrap().recv_timeout(Duration::from_secs(3)).unwrap();
            Ok(())
        })
        .with_zorin_import(|_| panic!("no import should start during journal replay"));
    assert_eq!(settings_request(&mut stopped, status.clone())["state"], "needed");
    assert_eq!(
        settings_request(
            &mut stopped,
            json!({"command":"zorin-recovery","action":"confirm-replay","device":"/dev/test"})
        )["ok"],
        false
    );
    assert!(entered_rx.try_recv().is_err());
    fs::remove_file(marker).unwrap();
    assert_eq!(settings_request(&mut stopped, confirm.clone())["state"], "repairing");
    entered_rx.recv_timeout(Duration::from_secs(1)).unwrap();
    assert_eq!(settings_request(&mut stopped, confirm)["state"], "repairing");
    assert_eq!(stopped.dispatch(json!({"command":"start","door":"zorin"}))["ok"], false);
    stopped.door_start_both();
    stopped.poll().unwrap();
    assert_eq!(
        stopped.dispatch(json!({"command":"status"}))["doors"]["windows"]["state"],
        "stopped"
    );
    assert_eq!(
        settings_request(&mut stopped, json!({"command":"zorin-import","action":"start"}))["ok"],
        false
    );
    assert!(stopped.shut_down_doors());
    release_tx.send(()).unwrap();
    let deadline = std::time::Instant::now() + Duration::from_secs(1);
    while settings_request(&mut stopped, status.clone())["state"] != "complete" {
        assert!(std::time::Instant::now() < deadline);
        std::thread::sleep(Duration::from_millis(1));
    }
    assert_eq!(stopped.dispatch(json!({"command":"start","door":"zorin"}))["ok"], true);
}

#[test]
fn failed_live_release_hands_off_to_windows_and_restarts_zorin_with_the_miner() {
    use crate::effects::tests::ReleaseFailure;
    use std::sync::{Arc, Mutex, atomic::Ordering};

    for (failure, ignore_acpi) in ReleaseFailure::ALL
        .into_iter()
        .flat_map(|failure| [(failure, false), (failure, true)])
    {
        let (state, mut effects) = fixture();
        effects.backend.release_failure = Some(failure);
        effects.backend.legacy_release_only = matches!(failure, ReleaseFailure::Script);
        effects.backend.ignore_powerdown = ignore_acpi;
        let miner = effects.backend.miner_running.clone();
        let notices = Arc::new(Mutex::new(Vec::new()));
        let delivered = Arc::clone(&notices);
        let mut runtime = Runtime::from_parts(state, effects, |_| Ok(())).with_notify(move |message| {
            delivered.lock().unwrap().push(message.to_owned());
        });

        assert_eq!(
            runtime.dispatch(json!({"command":"start","door":"windows"}))["ok"],
            true
        );
        let status = settle(&mut runtime);
        assert_eq!(status["doors"]["windows"]["state"], "running", "{failure:?}: {status}");
        assert_eq!(status["doors"]["zorin"]["state"], "stopped");
        assert!(status["doors"]["windows"]["last_error"].is_null());
        assert_eq!(status["lease"], "windows");
        assert!(!miner.load(Ordering::Relaxed));
        assert_eq!(*notices.lock().unwrap(), ["Zorin stopped to hand the RTX to Windows"]);

        assert_eq!(runtime.dispatch(json!({"command":"stop","door":"windows"}))["ok"], true);
        let status = settle(&mut runtime);
        assert_eq!(status["doors"]["windows"]["state"], "stopped");
        assert_eq!(status["doors"]["zorin"]["state"], "running");
        assert_eq!(status["lease"], "zorin");
        assert!(miner.load(Ordering::Relaxed));
    }
}

#[test]
fn failed_windows_launch_after_the_fallback_restarts_zorin_with_the_gpu() {
    use crate::effects::tests::ReleaseFailure;
    use std::sync::atomic::Ordering;

    let (state, mut effects) = fixture();
    effects.backend.release_failure = Some(ReleaseFailure::Holders);
    effects.backend.windows_launch_error = Some("Windows launch failed");
    let miner = effects.backend.miner_running.clone();
    let mut runtime = Runtime::from_parts(state, effects, |_| Ok(()));

    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["ok"],
        true
    );
    let status = settle(&mut runtime);
    assert_eq!(status["doors"]["windows"]["state"], "failed");
    assert_eq!(status["doors"]["zorin"]["state"], "running");
    assert_eq!(status["lease"], "zorin");
    assert!(miner.load(Ordering::Relaxed));
}
