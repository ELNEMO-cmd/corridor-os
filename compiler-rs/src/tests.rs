//! Compiler tests (first ported 1:1 from the retired Python test suite).

use super::*;
use std::fs;
use std::path::PathBuf;

fn repo() -> PathBuf {
    Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap().to_path_buf()
}
fn fixture() -> PathBuf {
    repo().join("tests/fixtures/um5606.json")
}
fn host() -> Host {
    Host::from_json(&fs::read_to_string(fixture()).unwrap()).unwrap()
}

/// Unique temp dir, removed on drop (std-only stand-in for tempfile.TemporaryDirectory).
struct TempDir(PathBuf);
impl TempDir {
    fn new(tag: &str) -> TempDir {
        let p = std::env::temp_dir().join(format!("corridor-test-{}-{tag}", std::process::id()));
        let _ = fs::remove_dir_all(&p);
        fs::create_dir_all(&p).unwrap();
        TempDir(p)
    }
}
impl Drop for TempDir {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

/// 4 cpus, L3 {0,2} and {1,3}, siblings 0-2 / 1-3, two PCI devices in group 5.
fn make_fake_root(tmp: &Path) -> &Path {
    let w = |rel: &str, text: &str| {
        let p = tmp.join(rel);
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, text).unwrap();
    };
    for (c, l3, sib) in [
        (0, "0,2", "0,2"),
        (1, "1,3", "1,3"),
        (2, "0,2", "0,2"),
        (3, "1,3", "1,3"),
    ] {
        w(
            &format!("sys/devices/system/cpu/cpu{c}/cache/index3/shared_cpu_list"),
            &format!("{l3}\n"),
        );
        w(
            &format!("sys/devices/system/cpu/cpu{c}/topology/thread_siblings_list"),
            &format!("{sib}\n"),
        );
    }
    for (addr, cls, ven, dev) in [
        ("0000:01:00.0", "0x030000", "0x10de", "0x2482"),
        ("0000:00:01.1", "0x060400", "0x1022", "0x150a"),
    ] {
        w(&format!("sys/bus/pci/devices/{addr}/class"), &format!("{cls}\n"));
        w(&format!("sys/bus/pci/devices/{addr}/vendor"), &format!("{ven}\n"));
        w(&format!("sys/bus/pci/devices/{addr}/device"), &format!("{dev}\n"));
        let g = tmp.join("sys/kernel/iommu_groups/5/devices");
        fs::create_dir_all(&g).unwrap();
        fs::write(g.join(addr), "").unwrap();
    }
    w("proc/meminfo", "MemTotal:       1024 kB\nMemFree: 1 kB\n");
    tmp
}

// --- TestHost ---

#[test]
fn test_read_host_fake_sysfs() {
    let t = TempDir::new("sysfs");
    let h = read_host(make_fake_root(&t.0)).unwrap();
    assert_eq!(h.clusters, vec![vec![0, 2], vec![1, 3]]);
    assert_eq!(h.siblings[&0], vec![0, 2]);
    assert_eq!(h.iommu_groups["0000:01:00.0"], 5);
    assert_eq!(h.bridges, vec!["0000:00:01.1"]);
    assert_eq!(h.pci_ids["0000:01:00.0"], "10de:2482");
    assert_eq!(h.mem_total, 1024 * 1024);
}

#[test]
fn test_json_roundtrip() {
    let h = Host::from_json(&fs::read_to_string(fixture()).unwrap()).unwrap();
    assert_eq!(Host::from_json(&h.to_json()).unwrap(), h);
}

#[test]
fn test_um5606_fixture() {
    let h = Host::from_json(&fs::read_to_string(fixture()).unwrap()).unwrap();
    assert!(h.clusters.contains(&vec![0, 1, 2, 3, 12, 13, 14, 15]));
    assert!(
        h.clusters
            .contains(&vec![4, 5, 6, 7, 8, 9, 10, 11, 16, 17, 18, 19, 20, 21, 22, 23])
    );
    assert_eq!(h.iommu_groups["0000:63:00.0"], h.iommu_groups["0000:62:00.0"]);
}

// --- TestValidate ---

const G: u64 = 1 << 30;

fn example() -> PathBuf {
    repo().join("examples/um5606.toml")
}
fn example_wide() -> PathBuf {
    repo().join("examples/um5606-wide.toml")
}
fn door<'a>(cfg: &'a mut Config, name: &str) -> &'a mut Door {
    cfg.doors.iter_mut().find(|d| d.name == name).unwrap()
}
fn cfg() -> Config {
    load_config(&example()).unwrap()
}
fn errs(cfg: &Config) -> String {
    validate(cfg, &host()).join("\n")
}

#[test]
fn test_example_is_valid() {
    assert_eq!(validate(&cfg(), &host()), Vec::<String>::new());
}

#[test]
fn test_invalid_battery_charge_limits_are_rejected() {
    let tmp = TempDir::new("battery-limits");
    let path = tmp.0.join("machine.toml");
    let text = fs::read_to_string(example_wide()).unwrap();
    for limit in ["0", "101", "\"80\""] {
        fs::write(
            &path,
            text.replace("[corridor]", &format!("[corridor]\nbattery_charge_limit = {limit}")),
        )
        .unwrap();
        let error = load_config(&path).expect_err("invalid battery charge limit");
        assert!(error.0.contains("corridor.battery_charge_limit"), "{error:?}");
    }
}

#[test]
fn test_battery_charge_limit_defaults_to_eighty_and_accepts_overrides() {
    let tmp = TempDir::new("battery-limit-override");
    let path = tmp.0.join("machine.toml");
    let text = fs::read_to_string(example_wide()).unwrap();
    assert_eq!(load_config(&example_wide()).unwrap().battery_charge_limit, 80);
    fs::write(
        &path,
        text.replace("[corridor]", "[corridor]\nbattery_charge_limit = 75"),
    )
    .unwrap();
    assert_eq!(load_config(&path).unwrap().battery_charge_limit, 75);
}

#[test]
fn test_example_fields() {
    let mut c = cfg();
    let win = door(&mut c, "windows").clone();
    let zorin = door(&mut c, "zorin").clone();
    assert_eq!(win.mem, 16 * G);
    assert_eq!(win.mem_kind, "fixed");
    assert_eq!(zorin.mem, 7 * G);
    assert_eq!(zorin.mem_max, 28 * G);
    assert_eq!(zorin.grow_cpus, vec![0, 1, 2, 3, 12, 13, 14, 15]);
    assert_eq!(win.os, "windows");
    assert_eq!(c.corridor_cpus, vec![10, 11, 22, 23]);
    // Owner decisions for host boot and the shared eGPU.
    assert!(!win.autostart && !zorin.autostart);
    assert!(zorin.egpu_when_free);
}

#[test]
fn test_cpu_overlap() {
    let mut c = cfg();
    door(&mut c, "windows").cpus.extend([4, 16]);
    let e = errs(&c);
    assert!(
        e.contains("cpu 4") && e.contains("zorin") && e.contains("windows"),
        "{e}"
    );
}

#[test]
fn test_corridor_overlap() {
    let mut c = cfg();
    c.corridor_cpus = vec![11, 23, 0, 12];
    let e = errs(&c);
    assert!(
        e.contains("cpu 0") && e.contains("corridor") && e.contains("windows"),
        "{e}"
    );
}

#[test]
fn test_split_smt_sibling() {
    let mut c = cfg();
    door(&mut c, "windows").cpus = vec![0, 1, 2, 3];
    assert!(errs(&c).contains("sibling 12 of cpu 0"));
}

#[test]
fn test_wide_profile_valid() {
    assert_eq!(
        validate(&load_config(&example_wide()).unwrap(), &host()),
        Vec::<String>::new()
    );
}

#[test]
fn test_uneven_dies() {
    let mut c = cfg();
    door(&mut c, "windows").cpus = vec![0, 1, 2, 3, 12, 13, 14, 15, 4, 16];
    door(&mut c, "zorin").cpus = vec![5, 6, 7, 8, 9, 17, 18, 19, 20, 21];
    let e = errs(&c);
    assert!(e.contains("windows") && e.contains("unequal cores per cluster"), "{e}");
}

#[test]
fn test_grow_must_be_other_doors_cpus() {
    let mut c = cfg();
    door(&mut c, "zorin").grow_cpus = vec![0, 12];
    let e = errs(&c);
    assert!(e.contains("grow cpus") && e.contains("must equal"), "{e}");
}

#[test]
fn test_vfio_group_incomplete() {
    let mut c = cfg();
    door(&mut c, "windows").vfio = vec!["0000:63:00.0".into()];
    let e = errs(&c);
    assert!(
        e.contains("0000:63:00.1") && e.contains("group 16") && e.contains("not assigned"),
        "{e}"
    );
}

#[test]
fn test_vfio_bridge_ok() {
    let h = host();
    assert!(h.bridges.contains(&"0000:62:00.0".to_string()));
    assert_eq!(h.iommu_groups["0000:62:00.0"], 16);
    assert!(!errs(&cfg()).contains("0000:62:00.0"));
}

#[test]
fn test_memory_both_open() {
    let mut c = cfg();
    let w = door(&mut c, "windows");
    (w.mem, w.mem_max) = (28 * G, 28 * G);
    let e = errs(&c);
    assert!(e.contains("memory") && e.contains("exceeds"), "{e}");
}

#[test]
fn test_memory_grow() {
    let mut c = cfg();
    door(&mut c, "zorin").mem_max = 31 * G;
    let e = errs(&c);
    assert!(e.contains("zorin") && e.contains("exceeds"), "{e}");
}

#[test]
fn test_vfio_device_in_two_doors() {
    let mut c = cfg();
    door(&mut c, "zorin").vfio = vec!["0000:63:00.0".into(), "0000:63:00.1".into()];
    let e = errs(&c);
    assert!(e.contains("0000:63:00.0") && e.contains("assigned to both"), "{e}");
}

#[test]
fn test_door_name_fits_tap_ifname() {
    let mut c = cfg();
    door(&mut c, "windows").name = "windows-gaming".into();
    assert!(errs(&c).contains("door name 'windows-gaming'"));
}

#[test]
fn test_bad_sizes() {
    for s in ["16", "16GB", "1.5G", ""] {
        let e = parse_size(s, "door.windows.memory.size").unwrap_err();
        assert!(e.0.contains("door.windows.memory.size"), "{}", e.0);
    }
    assert_eq!(parse_size("512M", "k").unwrap(), 512 << 20);
}

fn load_edited(tag: &str, from: &str, to: &str) -> Result<Config, ConfigError> {
    let t = TempDir::new(tag);
    let p = t.0.join("c.toml");
    let text = fs::read_to_string(example()).unwrap();
    assert!(text.contains(from), "{from}");
    fs::write(&p, text.replace(from, to)).unwrap();
    load_config(&p)
}

#[test]
fn test_hugepages_kind_replaced_by_fixed() {
    let e = load_edited("huge", r#"kind = "fixed""#, r#"kind = "hugepages-1G""#).unwrap_err();
    assert!(
        e.0.contains("door.windows.memory.kind") && e.0.contains(r#"use "fixed""#),
        "{}",
        e.0
    );
}

#[test]
fn test_memory_base_above_grow_to() {
    let e = load_edited(
        "grow",
        r#"base = "7G", grow_to = "28G""#,
        r#"base = "8G", grow_to = "4G""#,
    )
    .unwrap_err();
    assert!(e.0.contains("door.zorin.memory.grow_to"), "{}", e.0);
}

#[test]
fn test_bad_size_in_file_names_key() {
    let t = TempDir::new("badsize");
    let p = t.0.join("c.toml");
    fs::write(
        &p,
        fs::read_to_string(example())
            .unwrap()
            .replace(r#"size = "16G""#, r#"size = "16GB""#),
    )
    .unwrap();
    let e = load_config(&p).unwrap_err();
    assert!(e.0.contains("door.windows.memory.size"), "{}", e.0);
}

// --- TestQemu ---

fn get(cfg: &Config, name: &str) -> Door {
    cfg.doors.iter().find(|d| d.name == name).unwrap().clone()
}

#[test]
fn test_windows_pinning() {
    assert_eq!(
        pinning(&get(&cfg(), "windows"), &host()),
        vec![0, 12, 1, 13, 2, 14, 3, 15]
    );
}

#[test]
fn test_zorin_pinning() {
    let p = pinning(&get(&cfg(), "zorin"), &host());
    assert_eq!(p[..12], [4, 16, 5, 17, 6, 18, 7, 19, 8, 20, 9, 21]);
    assert_eq!(p[12..], [0, 12, 1, 13, 2, 14, 3, 15]);
}

#[test]
fn test_windows_argv() {
    let c = cfg();
    let a = qemu_argv(&get(&c, "windows"), &c, &host()).join(" ");
    for s in [
        "-smp 8,sockets=1,dies=1,cores=4,threads=2",
        "-machine q35,accel=kvm,memory-backend=mem0 ",
        "-m 16G -object memory-backend-ram,id=mem0,size=16G,prealloc=on -",
        "vfio-pci,host=0000:63:00.0",
        "vfio-pci,host=0000:63:00.1",
        "format=raw,cache=none,aio=io_uring",
        "iothread=",
        "tpm-crb",
        "/run/corridor/windows.swtpm",
        "mem-path=/run/corridor-display/windows.shm",
        "size=128M",
        "vhost-vsock-pci,guest-cid=4",
        "/run/corridor/windows.qmp",
        "/run/corridor/windows.qga",
        "virtio-keyboard-pci",
        "virtio-mouse-pci",
        "unix=on,addr=/run/corridor-display/windows.spice,disable-ticketing=on",
        "tap,id=n0,ifname=cor-windows",
        "vhost=on",
        "-cpu host,topoext=on,hv-relaxed,hv-vapic,hv-spinlocks=0x1fff,hv-vpindex,hv-runtime,hv-synic,hv-stimer,hv-stimer-direct,hv-time,hv-frequencies,hv-reset,hv-tlbflush,hv-tlbflush-ext,hv-ipi,hv-xmm-input,hv-avic,hv-no-nonarch-coresharing=on -smp ",
        "OVMF_CODE.secboot.fd",
        "-audiodev pa,id=snd,in.latency=20000,out.latency=20000",
        "-device ich9-intel-hda -device hda-micro,audiodev=snd",
        "-display none",
        "-action reboot=shutdown",
    ] {
        assert!(a.contains(s), "{s}");
    }
    assert!(!a.contains("hugepages") && !a.contains("hv-passthrough"), "{a}");
}

#[test]
fn test_zorin_argv() {
    let c = cfg();
    let a = qemu_argv(&get(&c, "zorin"), &c, &host()).join(" ");
    for s in [
        "-smp 12,maxcpus=20,sockets=1,cores=10,threads=2",
        "-m 7G,slots=1,maxmem=28G",
        "virtio-mem-pci",
        "requested-size=0",
        "-machine q35,accel=kvm,memory-backend=mem0 ",
        "-cpu host,topoext=on -smp ",
        "-m 7G,slots=1,maxmem=28G -object memory-backend-memfd,id=mem0,size=7G \
         -object memory-backend-memfd,id=vmem0,size=21G,reserve=off \
         -device virtio-mem-pci,id=vm0,memdev=vmem0,requested-size=0 ",
        "virtio-gpu-gl-pci,hostmem=8G,blob=on,drm_native_context=on",
        "-display sdl,gl=on",
        "pcie-root-port",
        "vhost-vsock-pci,guest-cid=3",
        "-audiodev pa,id=snd,timer-period=5000,in.latency=30000,out.latency=50000,out.frequency=48000 ",
        "-device ich9-intel-hda -device hda-micro,audiodev=snd",
    ] {
        assert!(a.contains(s), "{s}");
    }
    assert!(!a.contains("hv-passthrough"));
    assert!(!a.contains("vfio-pci"));
    assert!(!a.contains("-action"), "Zorin keeps normal reboots");
}

#[test]
fn test_vfio_uses_blob_free_virgl_desktop() {
    let mut c = cfg();
    let vfio = get(&c, "windows").vfio;
    let zorin = c.doors.iter_mut().find(|door| door.name == "zorin").unwrap();
    zorin.vfio = vfio;
    let argv = qemu_argv(&get(&c, "zorin"), &c, &host());
    for args in [
        ["-device", "virtio-gpu-gl-pci,blob=off"],
        ["-display", "sdl,gl=on"],
        ["-device", "virtio-keyboard-pci"],
        ["-device", "virtio-tablet-pci"],
    ] {
        assert!(argv.windows(2).any(|pair| pair == args));
    }
    assert!(argv.iter().any(|arg| arg.starts_with("vfio-pci,")));
    assert!(
        !argv
            .iter()
            .any(|arg| arg.contains("hostmem=") || arg.contains("drm_native_context"))
    );
}

#[test]
fn test_wide_windows_smp() {
    let c = load_config(&example_wide()).unwrap();
    let w = get(&c, "windows");
    assert!(
        qemu_argv(&w, &c, &host())
            .join(" ")
            .contains("-smp 16,sockets=1,dies=2,cores=4,threads=2")
    );
    assert_eq!(
        pinning(&w, &host()),
        vec![0, 12, 1, 13, 2, 14, 3, 15, 4, 16, 5, 17, 6, 18, 7, 19]
    );
}

#[test]
fn test_every_door_lets_avic_work() {
    // kvm-pit reinject (the default lost_tick_policy=delay) inhibits AVIC
    for c in [cfg(), load_config(&example_wide()).unwrap()] {
        for d in &c.doors {
            assert!(
                qemu_argv(d, &c, &host())
                    .join(" ")
                    .contains("-global kvm-pit.lost_tick_policy=discard")
            );
        }
    }
}

#[test]
fn test_never_hides_hypervisor() {
    for c in [cfg(), load_config(&example_wide()).unwrap()] {
        for d in &c.doors {
            let a = qemu_argv(d, &c, &host()).join(" ");
            for bad in [
                "kvm=off",
                "hv-vendor-id",
                "hv_vendor_id",
                "hypervisor=off",
                "-hypervisor",
                "-svm",
            ] {
                assert!(!a.contains(bad), "{bad}");
            }
        }
    }
}

// --- TestCli ---

fn run_main(args: &[&str]) -> (i32, String, String) {
    let (mut out, mut err) = (Vec::new(), Vec::new());
    let args: Vec<String> = args.iter().map(|s| s.to_string()).collect();
    let code = run(&args, &mut out, &mut err);
    (code, String::from_utf8(out).unwrap(), String::from_utf8(err).unwrap())
}

#[test]
fn test_format_cpulist() {
    assert_eq!(format_cpulist(&[0, 1, 2, 3, 12, 13, 14, 15]), "0-3,12-15");
    assert_eq!(format_cpulist(&[11, 23]), "11,23");
}

#[test]
fn test_cmdline() {
    assert_eq!(
        kernel_cmdline(&cfg(), &host()),
        "iommu=pt vfio-pci.ids=10de:2482,10de:228b irqaffinity=10-11,22-23 \
         rcu_nocbs=0-9,12-21 nohz_full=0-3,12-15 transparent_hugepage_shmem=advise"
    );
}

#[test]
fn test_wide_cmdline() {
    assert_eq!(
        kernel_cmdline(&load_config(&example_wide()).unwrap(), &host()),
        "iommu=pt vfio-pci.ids=10de:2482,10de:228b irqaffinity=10-11,22-23 \
         rcu_nocbs=0-9,12-21 nohz_full=0-7,12-19 transparent_hugepage_shmem=advise"
    );
}

#[test]
fn test_compile_ok() {
    let (code, out, _) = run_main(&[
        "compile",
        example().to_str().unwrap(),
        "--host",
        fixture().to_str().unwrap(),
    ]);
    assert_eq!(code, 0);
    let d: serde_json::Value = serde_json::from_str(&out).unwrap();
    assert!(d["doors"]["windows"].get("hugepages_1g").is_none());
    assert_eq!(
        d["doors"]["windows"]["pinning"],
        serde_json::json!([0, 12, 1, 13, 2, 14, 3, 15])
    );
    assert_eq!(
        d["doors"]["windows"]["vfio"],
        serde_json::json!(["0000:63:00.0", "0000:63:00.1"])
    );
    assert_eq!(d["doors"]["zorin"]["argv"][0], "qemu-system-x86_64");
    // amd_iommu=on is not a valid amd_iommu= value (the AMD IOMMU is on by default)
    assert!(d["cmdline"].as_str().unwrap().starts_with("iommu=pt "));
    assert!(!d["cmdline"].as_str().unwrap().contains("amd_iommu"));
}

#[test]
fn test_compile_invalid() {
    let t = TempDir::new("invalid");
    let p = t.0.join("c.toml");
    let text = fs::read_to_string(example()).unwrap();
    fs::write(
        &p,
        text.replace("cpus = [0,1,2,3, 12,13,14,15]", "cpus = [0,1,2,3,4, 12,13,14,15,16]"),
    )
    .unwrap();
    let (code, out, err) = run_main(&["compile", p.to_str().unwrap(), "--host", fixture().to_str().unwrap()]);
    assert_eq!(code, 2);
    assert_eq!(out, "");
    assert!(err.contains("cpu 4"), "{err}");
}

#[test]
fn test_compile_bad_size_is_clean_error() {
    let t = TempDir::new("badsize-cli");
    let p = t.0.join("c.toml");
    fs::write(
        &p,
        fs::read_to_string(example())
            .unwrap()
            .replace(r#"size = "16G""#, r#"size = "16""#),
    )
    .unwrap();
    let (code, _, err) = run_main(&["compile", p.to_str().unwrap(), "--host", fixture().to_str().unwrap()]);
    assert_eq!(code, 2);
    assert!(err.contains("door.windows.memory.size"), "{err}");
}

// --- Independent review findings (validation gaps) ---

#[test]
fn test_door_named_corridor_is_reserved() {
    let mut c = cfg();
    door(&mut c, "zorin").name = "corridor".into();
    assert!(errs(&c).contains("door name 'corridor' is reserved"), "{}", errs(&c));
}

#[test]
fn test_corridor_needs_cpus() {
    let mut c = cfg();
    c.corridor_cpus = vec![];
    assert!(errs(&c).contains("corridor: needs at least one core"), "{}", errs(&c));
}

#[test]
fn test_virtio_mem_must_grow() {
    let e = load_edited(
        "vmeq",
        r#"base = "7G", grow_to = "28G""#,
        r#"base = "7G", grow_to = "7G""#,
    )
    .unwrap_err();
    assert!(
        e.0.contains("door.zorin.memory.grow_to") && e.0.contains("use kind = \"fixed\""),
        "{}",
        e.0
    );
}

#[test]
fn test_zero_memory_rejected() {
    let e = load_edited("zero", r#"size = "16G""#, r#"size = "0G""#).unwrap_err();
    assert!(
        e.0.contains("door.windows.memory.size") && e.0.contains("must be above 0"),
        "{}",
        e.0
    );
}

#[test]
fn test_memory_must_be_2mib_aligned() {
    let e = load_edited("frac", r#"size = "16G""#, r#"size = "16777217K""#).unwrap_err();
    assert!(
        e.0.contains("door.windows.memory.size") && e.0.contains("multiple of 2M"),
        "{}",
        e.0
    );
}

#[test]
fn test_fixed_memory_takes_size_only() {
    let e = load_edited(
        "fixgrow",
        r#"size = "16G", kind = "fixed""#,
        r#"base = "7G", grow_to = "16G", kind = "fixed""#,
    )
    .unwrap_err();
    assert!(
        e.0.contains("door.windows.memory") && e.0.contains("fixed memory takes size"),
        "{}",
        e.0
    );
}

#[test]
fn test_disk_path_must_be_plain_absolute() {
    for bad in ["/var/lib/corridor/a,b.img", "relative.img", "/x/\ny.img", ""] {
        let mut c = cfg();
        door(&mut c, "zorin").disk = bad.into();
        assert!(errs(&c).contains("zorin: disk"), "{bad:?}: {}", errs(&c));
    }
}

#[test]
fn test_disk_shared_by_two_doors() {
    let mut c = cfg();
    let z = door(&mut c, "zorin").disk.clone();
    door(&mut c, "windows").disk = z;
    assert!(errs(&c).contains("is used by both"), "{}", errs(&c));
}

#[test]
fn test_door_flags_default_and_must_be_boolean() {
    let c = load_edited("flags", "autostart = false\n", "").unwrap();
    let zorin = get(&c, "zorin");
    assert!(zorin.egpu_when_free && !zorin.autostart);
    let c = load_edited("enabled", "autostart = false", "autostart = true").unwrap();
    assert!(get(&c, "zorin").autostart);
    let e = load_edited("autostart", "autostart = false", r#"autostart = "yes""#).unwrap_err();
    assert!(
        e.0.contains("door.zorin.autostart") && e.0.contains("true or false"),
        "{}",
        e.0
    );
}

#[test]
fn test_tpm_must_be_boolean() {
    let e = load_edited("tpm", "tpm = true", r#"tpm = "false""#).unwrap_err();
    assert!(
        e.0.contains("door.windows.tpm") && e.0.contains("true or false"),
        "{}",
        e.0
    );
}

#[test]
fn test_vfio_device_without_pci_id_is_an_error_not_a_panic() {
    let mut h = host();
    h.pci_ids.remove("0000:63:00.0");
    let e = validate(&cfg(), &h).join("\n");
    assert!(e.contains("0000:63:00.0") && e.contains("no PCI id"), "{e}");
}

#[test]
fn test_cpu_outside_every_cluster_is_an_error_not_a_panic() {
    let mut h = host();
    h.clusters.retain(|cl| !cl.contains(&0));
    let e = validate(&cfg(), &h).join("\n");
    assert!(e.contains("cpu 0") && e.contains("no L3 cluster"), "{e}");
}

fn zorin_plan(input: &Path, output: &Path) -> (i32, String) {
    let args = [
        "zorin-disk",
        "plan",
        input.to_str().unwrap(),
        "--out-dir",
        output.to_str().unwrap(),
        "--head-device",
        "/dev/loop10",
        "--tail-device",
        "/dev/loop11",
    ]
    .map(String::from);
    let mut err = Vec::new();
    let status = run(&args, &mut Vec::new(), &mut err);
    (status, String::from_utf8(err).unwrap())
}

fn zorin_example(output: &Path) {
    let (status, err) = zorin_plan(&repo().join("examples/zorin-disk.toml"), output);
    assert_eq!(status, 0, "{err}");
}

#[test]
fn zorin_disk_table_golden() {
    let tmp = TempDir::new("zorin-golden");
    zorin_example(&tmp.0);
    assert_eq!(
        fs::read_to_string(tmp.0.join("dm.table")).unwrap(),
        include_str!("../../tests/golden/zorin-disk.dm.table")
    );
}

#[test]
fn zorin_disk_gpt_bytes() {
    fn u32_at(bytes: &[u8], offset: usize) -> u32 {
        u32::from_le_bytes(bytes[offset..offset + 4].try_into().unwrap())
    }

    fn u64_at(bytes: &[u8], offset: usize) -> u64 {
        u64::from_le_bytes(bytes[offset..offset + 8].try_into().unwrap())
    }

    // Bitwise reference for the reflected IEEE CRC32 used by GPT.
    fn crc32(bytes: &[u8]) -> u32 {
        let mut crc = !0u32;
        for &byte in bytes {
            crc ^= u32::from(byte);
            for _ in 0..8 {
                crc = if crc & 1 == 1 {
                    (crc >> 1) ^ 0xedb88320
                } else {
                    crc >> 1
                };
            }
        }
        !crc
    }

    let tmp = TempDir::new("zorin-gpt");
    zorin_example(&tmp.0);
    let head = fs::read(tmp.0.join("head.img")).unwrap();
    let tail = fs::read(tmp.0.join("tail.img")).unwrap();
    assert_eq!(head.len(), 1024 * 1024);
    assert_eq!(tail.len(), 1024 * 1024);
    let last = 615_411_711;
    assert_eq!(&head[510..512], &[0x55, 0xaa]);
    assert_eq!(head[446], 0);
    assert_eq!(head[450], 0xee);
    assert_eq!(u32_at(&head, 454), 1);
    assert_eq!(u32_at(&head, 458), last as u32);
    assert_eq!(&head[462..510], &[0; 48]);

    let entries = &head[1024..1024 + 128 * 128];
    assert_eq!(entries, &tail[tail.len() - 33 * 512..tail.len() - 512]);
    let primary = &head[512..1024];
    let backup = &tail[tail.len() - 512..];
    for (header, current, other, array) in [(primary, 1, last, 2), (backup, last, 1, last - 32)] {
        assert_eq!(&header[..8], b"EFI PART");
        assert_eq!(u32_at(header, 8), 0x0001_0000);
        assert_eq!(u32_at(header, 12), 92);
        assert_eq!(u32_at(header, 20), 0);
        assert_eq!(u64_at(header, 24), current);
        assert_eq!(u64_at(header, 32), other);
        assert_eq!(u64_at(header, 40), 34);
        assert_eq!(u64_at(header, 48), last - 33);
        assert_eq!(
            &header[56..72],
            &[
                0x01, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x01
            ]
        );
        assert_eq!(u64_at(header, 72), array);
        assert_eq!(u32_at(header, 80), 128);
        assert_eq!(u32_at(header, 84), 128);
        assert_eq!(u32_at(header, 88), crc32(entries));
        let mut crc_input = header[..92].to_vec();
        crc_input[16..20].fill(0);
        assert_eq!(u32_at(header, 16), crc32(&crc_input));
        assert!(header[92..].iter().all(|&byte| byte == 0));
    }

    let esp = [
        0x28, 0x73, 0x2a, 0xc1, 0x1f, 0xf8, 0xd2, 0x11, 0xba, 0x4b, 0x00, 0xa0, 0xc9, 0x3e, 0xc9, 0x3b,
    ];
    let linux = [
        0xaf, 0x3d, 0xc6, 0x0f, 0x83, 0x84, 0x72, 0x47, 0x8e, 0x79, 0x3d, 0x69, 0xd8, 0x47, 0x7d, 0xe4,
    ];
    let expected = [
        (
            esp,
            [
                0x02, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02,
            ],
            2048,
            534_527,
        ),
        (
            linux,
            [
                0x04, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x04,
            ],
            534_528,
            205_809_663,
        ),
        (
            linux,
            [
                0x03, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x40, 0x80, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x03,
            ],
            205_809_664,
            615_409_663,
        ),
    ];
    for (entry, (kind, id, first, last)) in entries.as_chunks::<128>().0.iter().zip(expected) {
        assert_eq!(entry[..16], kind);
        assert_eq!(entry[16..32], id);
        assert_eq!(u64_at(entry, 32), first);
        assert_eq!(u64_at(entry, 40), last);
    }
    let data_name = "linux-data"
        .encode_utf16()
        .flat_map(u16::to_le_bytes)
        .collect::<Vec<_>>();
    assert_eq!(&entries[128 + 56..128 + 56 + data_name.len()], data_name);
    assert!(entries[3 * 128..].iter().all(|&byte| byte == 0));
}

#[test]
fn zorin_disk_sparse_round_trip() {
    use std::io::{Seek, SeekFrom};
    use std::process::Command;

    fn command(program: &str, args: &[&str], disk: &Path) -> Option<String> {
        match Command::new(program).env("LC_ALL", "C").args(args).arg(disk).output() {
            Ok(output) => {
                let stdout = String::from_utf8_lossy(&output.stdout);
                assert!(
                    output.status.success(),
                    "{program}: {stdout}\n{}",
                    String::from_utf8_lossy(&output.stderr)
                );
                Some(stdout.into_owned())
            }
            Err(err) if err.kind() == std::io::ErrorKind::NotFound => {
                eprintln!("{program} unavailable");
                None
            }
            Err(err) => panic!("could not run {program}: {err}"),
        }
    }

    let tmp = TempDir::new("zorin-round-trip");
    zorin_example(&tmp.0);
    let disk_path = tmp.0.join("disk.img");
    let mut disk = fs::File::create(&disk_path).unwrap();
    disk.write_all(&fs::read(tmp.0.join("head.img")).unwrap()).unwrap();
    disk.seek(SeekFrom::Start(615_409_664 * 512)).unwrap();
    disk.write_all(&fs::read(tmp.0.join("tail.img")).unwrap()).unwrap();
    drop(disk);

    if let Some(dump) = command("sfdisk", &["--dump"], &disk_path) {
        assert!(dump.contains("label: gpt"), "{dump}");
        let upper = dump.to_ascii_uppercase();
        assert!(
            upper.contains("LABEL-ID: 00000001-0000-4000-8000-000000000001"),
            "{dump}"
        );
        let partitions = [
            (
                2048,
                532_480,
                "C12A7328-F81F-11D2-BA4B-00A0C93EC93B",
                "00000002-0000-4000-8000-000000000002",
            ),
            (
                534_528,
                205_275_136,
                "0FC63DAF-8483-4772-8E79-3D69D8477DE4",
                "00000004-0000-4000-8000-000000000004",
            ),
            (
                205_809_664,
                409_600_000,
                "0FC63DAF-8483-4772-8E79-3D69D8477DE4",
                "00000003-0000-4000-8000-000000000003",
            ),
        ];
        let lines: Vec<_> = upper.lines().filter(|line| line.contains("START=")).collect();
        assert_eq!(lines.len(), partitions.len(), "{dump}");
        for (line, (start, size, kind, id)) in lines.into_iter().zip(partitions) {
            let line: String = line.chars().filter(|c| !c.is_whitespace()).collect();
            assert!(
                line.contains(&format!("START={start},SIZE={size},TYPE={kind},UUID={id}")),
                "{line}"
            );
        }
    }
    if let Some(report) = command("sgdisk", &["-v"], &disk_path) {
        assert!(report.contains("No problems found"), "{report}");
    } else if let Some(report) = command("gdisk", &["-l"], &disk_path) {
        assert!(report.contains("Found valid GPT with protective MBR"), "{report}");
    }
}

fn zorin_json_fixture() -> serde_json::Value {
    serde_json::json!({
        "disk_sectors": 1_048_576,
        "sector_size": 512,
        "disk_guid": "12345678-9abc-4def-8123-456789abcdef",
        "partitions": [
            {
                "device": "/dev/p1",
                "start_sector": 2048,
                "size_sectors": 4096,
                "type_guid": "C12A7328-F81F-11D2-BA4B-00A0C93EC93B",
                "unique_guid": "00000002-0000-4000-8000-000000000002",
                "name": "",
                "attributes": 0
            },
            {
                "device": "/dev/p2",
                "start_sector": 8192,
                "size_sectors": 2048,
                "type_guid": "0FC63DAF-8483-4772-8E79-3D69D8477DE4",
                "unique_guid": "00000003-0000-4000-8000-000000000003",
                "name": "",
                "attributes": 0
            }
        ]
    })
}

#[test]
fn zorin_disk_rejects_invalid_layouts() {
    let mut overlap = zorin_json_fixture();
    overlap["partitions"][1]["start_sector"] = 4096.into();
    let mut unaligned = zorin_json_fixture();
    unaligned["partitions"][0]["start_sector"] = 2049.into();
    let mut empty = zorin_json_fixture();
    empty["partitions"][0]["size_sectors"] = 0.into();
    let mut disk_guid = zorin_json_fixture();
    disk_guid["disk_guid"] = "bad-guid".into();
    let mut type_guid = zorin_json_fixture();
    type_guid["partitions"][0]["type_guid"] = "C12A7328-F81F-11D2-BA4B-00A0C93EC93Z".into();
    let mut unique_guid = zorin_json_fixture();
    unique_guid["partitions"][1]["unique_guid"] = "cd673de4d2e84cfdbb99b99c5bc77d2f".into();
    let mut too_many = zorin_json_fixture();
    too_many["partitions"] = (1..=129u64)
        .map(|number| {
            let mut partition = too_many["partitions"][1].clone();
            partition["device"] = format!("/dev/p{number}").into();
            partition["start_sector"] = (2048 * number).into();
            partition["unique_guid"] = format!("cd673de4-d2e8-4cfd-bb99-{number:012x}").into();
            partition
        })
        .collect::<Vec<_>>()
        .into();
    for (name, value, diagnostic) in [
        ("overlap", overlap, "overlap"),
        ("unaligned", unaligned, "align"),
        ("empty", empty, "size"),
        ("disk-guid", disk_guid, "guid"),
        ("type-guid", type_guid, "guid"),
        ("unique-guid", unique_guid, "guid"),
        ("too-many", too_many, "128"),
    ] {
        let tmp = TempDir::new(name);
        let input = tmp.0.join("input.json");
        fs::write(&input, value.to_string()).unwrap();
        let (status, err) = zorin_plan(&input, &tmp.0);
        assert_eq!(status, 2, "{name}: {err}");
        assert!(err.to_ascii_lowercase().contains(diagnostic), "{name}: {err}");
        assert!(!tmp.0.join("head.img").exists(), "{name}");
    }
}

#[test]
fn zorin_disk_json_aligns_partitions_and_preserves_metadata() {
    let tmp = TempDir::new("zorin-json");
    let input = tmp.0.join("input.json");
    let mut json = zorin_json_fixture();
    json["partitions"][0]["size_sectors"] = 4097.into();
    json["partitions"][1]["start_sector"] = 10_240.into();
    json["partitions"][1]["attributes"] = (1u64 << 63).into();
    json["partitions"][1]["name"] = "Zorin 🐧".into();
    fs::write(&input, json.to_string()).unwrap();
    let (status, err) = zorin_plan(&input, &tmp.0);
    assert_eq!(status, 0, "{err}");

    let table = fs::read_to_string(tmp.0.join("dm.table")).unwrap();
    assert!(table.contains("2048 4097 linear /dev/p1 0\n"), "{table}");
    assert!(
        table.contains("6145 2047 zero\n8192 2048 linear /dev/p2 0\n"),
        "{table}"
    );
    let head = fs::read(tmp.0.join("head.img")).unwrap();
    let second = &head[1024 + 128..1024 + 256];
    assert_eq!(&second[48..56], &(1u64 << 63).to_le_bytes());
    let name = "Zorin 🐧".encode_utf16().flat_map(u16::to_le_bytes).collect::<Vec<_>>();
    assert_eq!(&second[56..56 + name.len()], name);
    assert!(second[56 + name.len()..].iter().all(|&byte| byte == 0));
}

#[test]
fn usb_input_controllers_are_opt_in_per_door() {
    let host = host();
    let config = cfg();
    let has_usb = |config: &Config, name| {
        qemu_argv(&get(config, name), config, &host)
            .windows(2)
            .any(|pair| pair == ["-device", "qemu-xhci,id=usb0"])
    };
    assert!(has_usb(&config, "windows"));
    assert!(has_usb(&config, "zorin"));
    let disabled = load_edited("usb-default", "usb_gamepads = true\n", "").unwrap();
    assert!(!has_usb(&disabled, "windows"));
    assert!(!has_usb(&disabled, "zorin"));
    let disabled = load_edited(
        "usb-disabled",
        "tpm = true\nusb_gamepads = true",
        "tpm = true\nusb_gamepads = false",
    )
    .unwrap();
    assert!(has_usb(&disabled, "zorin"));
    assert!(!has_usb(&disabled, "windows"));
    let invalid = load_edited("usb-invalid", "usb_gamepads = true", r#"usb_gamepads = "true""#).unwrap_err();
    assert!(invalid.0.contains("door.zorin.usb_gamepads"));
}
