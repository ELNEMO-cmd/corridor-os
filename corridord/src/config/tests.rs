use super::*;
use std::path::Path;

#[test]
fn launch_plan_reuses_compiler_pins() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let host =
        corridor::Host::from_json(&std::fs::read_to_string(root.join("tests/fixtures/um5606.json")).unwrap()).unwrap();
    let cfg = corridor::load_config(&root.join("examples/um5606.toml")).unwrap();
    let plan = compile_door(&cfg, &host, Door::Zorin).unwrap();
    let zorin = cfg.doors.iter().find(|d| d.name == "zorin").unwrap();
    assert_eq!(plan.pins, corridor::pinning(zorin, &host));
    assert!(plan.argv.ends_with(&["-S".into()]));
    assert!(plan.argv.iter().any(|arg| arg.contains("pref64-reserve=1G")));
}

#[test]
fn zorin_cold_launch_selects_the_desktop_for_the_realized_vfio_devices() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let host =
        corridor::Host::from_json(&std::fs::read_to_string(root.join("tests/fixtures/um5606.json")).unwrap()).unwrap();
    let cfg = corridor::load_config(&root.join("examples/um5606.toml")).unwrap();
    let plan = compile_door(&cfg, &host, Door::Zorin).unwrap();
    for (gpu, device, bytes) in [
        (
            false,
            "virtio-gpu-gl-pci,hostmem=8G,blob=on,drm_native_context=on",
            8 << 30,
        ),
        (true, "virtio-gpu-gl-pci,blob=off", 0),
    ] {
        let argv = plan.paused_argv(gpu);
        assert_eq!(plan.hostmem(gpu), bytes);
        assert_eq!(
            argv.iter().filter(|arg| arg.starts_with("vfio-pci,")).count(),
            if gpu { 2 } else { 0 }
        );
        assert_eq!(argv.iter().filter(|arg| arg.starts_with("virtio-gpu")).count(), 1);
        assert!(argv.windows(2).any(|args| args == ["-device", device]));
        assert!(argv.windows(2).any(|args| args == ["-display", "sdl,gl=on"]));
    }
}

#[test]
fn cold_plugged_rtx_skips_its_option_rom() {
    // A used RTX behind the eGPU link hangs or resets OVMF when its GOP ROM runs again.
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let host =
        corridor::Host::from_json(&std::fs::read_to_string(root.join("tests/fixtures/um5606.json")).unwrap()).unwrap();
    let cfg = corridor::load_config(&root.join("examples/um5606.toml")).unwrap();
    let argv = compile_door(&cfg, &host, Door::Windows).unwrap().paused_argv(true);
    let gfx = argv.iter().find(|arg| arg.contains("id=egpu-gfx")).unwrap();
    assert!(gfx.ends_with(",rombar=0"), "{gfx}");
    let audio = argv.iter().find(|arg| arg.contains("id=egpu-audio")).unwrap();
    assert!(!audio.contains("rombar"), "{audio}");
}

#[test]
fn emulator_threads_stay_off_the_other_doors_cores() {
    // QEMU's main loop, vhost and render threads otherwise float onto Windows vCPU cores.
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let host =
        corridor::Host::from_json(&std::fs::read_to_string(root.join("tests/fixtures/um5606.json")).unwrap()).unwrap();
    let cfg = corridor::load_config(&root.join("examples/um5606.toml")).unwrap();
    let windows = compile_door(&cfg, &host, Door::Windows).unwrap();
    assert_eq!(windows.emulator, vec![10, 11, 22, 23]);
    let zorin = compile_door(&cfg, &host, Door::Zorin).unwrap();
    assert_eq!(
        zorin.emulator,
        vec![4, 5, 6, 7, 8, 9, 10, 11, 16, 17, 18, 19, 20, 21, 22, 23]
    );
}

#[test]
fn wide_windows_takes_zorins_base_cores_and_most_of_its_memory() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let host =
        corridor::Host::from_json(&std::fs::read_to_string(root.join("tests/fixtures/um5606.json")).unwrap()).unwrap();
    let cfg = corridor::load_config(&root.join("examples/um5606.toml")).unwrap();
    let wide = compile_wide_windows(&cfg, &host).unwrap();
    let mut cpus = wide.pins.clone();
    cpus.sort_unstable();
    // Equal cores per L3 cluster: four Zen 5 plus four of Zorin's six Zen 5c cores.
    assert_eq!(cpus, [0, 1, 2, 3, 4, 5, 6, 7, 12, 13, 14, 15, 16, 17, 18, 19]);
    assert_eq!(wide.base_cpus, 16);
    assert_eq!(wide.base_memory, 24 << 30);
    assert!(wide.argv.iter().any(|a| a.starts_with("16,")), "{:?}", wide.argv);
    assert!(wide.argv.iter().any(|a| a == "24G"), "{:?}", wide.argv);
    assert_eq!(wide.emulator, vec![10, 11, 22, 23]);
}
