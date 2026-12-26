use super::*;
use crate::{
    config::compile_door,
    control::serve_connection,
    eco::Eco,
    effects::{Effects, LocalBackend},
    runtime::Runtime,
    state::Door,
};
use serde_json::json;
use std::{
    os::unix::{fs::symlink, net::UnixStream},
    sync::atomic::{AtomicUsize, Ordering},
    time::Duration,
};

static NEXT_TREE: AtomicUsize = AtomicUsize::new(0);

struct Sysfs(PathBuf);

impl Sysfs {
    fn new() -> Self {
        let root = std::env::temp_dir().join(format!(
            "cdr-sys-{}-{}",
            std::process::id(),
            NEXT_TREE.fetch_add(1, Ordering::Relaxed)
        ));
        fs::create_dir(&root).unwrap();
        fs::create_dir_all(root.join("sys/bus/pci/devices")).unwrap();
        Self(root)
    }

    fn device(&self, address: &str, vendor: &str, id: &str, class: &str, group: &Path) -> PathBuf {
        let path = self.0.join("sys/bus/pci/devices").join(address);
        fs::create_dir(&path).unwrap();
        fs::write(path.join("vendor"), vendor).unwrap();
        fs::write(path.join("device"), id).unwrap();
        fs::write(path.join("class"), class).unwrap();
        symlink("../../drivers/vfio-pci", path.join("driver")).unwrap();
        symlink(group, path.join("iommu_group")).unwrap();
        symlink(&path, group.join("devices").join(address)).unwrap();
        path
    }

    fn pair(&self, slot: &str, number: usize) -> PathBuf {
        let group = self.0.join(format!("sys/kernel/iommu_groups/{number}"));
        fs::create_dir_all(group.join("devices")).unwrap();
        fs::write(group.join("reserved_regions"), "0x0 0x10 msi\n").unwrap();
        self.device(&format!("{slot}.0"), "0x10de\n", "0x2482\n", "0x030000\n", &group);
        self.device(&format!("{slot}.1"), "0x10de\n", "0x228b\n", "0x040300\n", &group);
        self.device(&format!("{slot}.2"), "0x1b21\n", "0x2461\n", "0x060400\n", &group);
        group
    }
}

impl Drop for Sysfs {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.0).unwrap();
    }
}

fn config() -> (corridor::Config, corridor::Host) {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let cfg = corridor::load_config(&root.join("examples/um5606.toml")).unwrap();
    let mut host =
        corridor::Host::from_json(&fs::read_to_string(root.join("tests/fixtures/um5606.json")).unwrap()).unwrap();
    host.pci_ids.retain(|address, _| !address.starts_with("0000:63:00"));
    host.iommu_groups
        .retain(|address, _| !address.starts_with("0000:63:00"));
    (cfg, host)
}

#[test]
fn resolver_follows_replug_and_refuses_ambiguous_pairs() {
    let sys = Sysfs::new();
    let (cfg, host) = config();
    let windows = cfg.doors.iter().find(|door| door.name == "windows").unwrap();
    let selector = GpuSelector::new(windows, &host, &sys.0).unwrap();
    assert_eq!(selector.resolve().unwrap_err(), "unavailable: GPU 0000:63:00.0 absent");

    let group = sys.pair("0000:74:00", 30);
    assert_eq!(selector.resolve().unwrap(), ["0000:74:00.1", "0000:74:00.0"]);
    for function in 0..=2 {
        fs::remove_dir_all(selector.pci.join(format!("0000:74:00.{function}"))).unwrap();
    }
    fs::remove_dir_all(group).unwrap();
    let group = sys.pair("0000:75:00", 31);
    assert_eq!(selector.resolve().unwrap(), ["0000:75:00.1", "0000:75:00.0"]);
    sys.device("0000:77:00.0", "0x10de\n", "0x2482\n", "0x030000\n", &group);
    assert!(selector.resolve().unwrap_err().contains("more than one"));
}

#[test]
fn resolver_preserves_vfio_isolation_checks() {
    let sys = Sysfs::new();
    let (cfg, host) = config();
    let windows = cfg.doors.iter().find(|door| door.name == "windows").unwrap();
    let selector = GpuSelector::new(windows, &host, &sys.0).unwrap();

    let group = sys.pair("0000:74:00", 30);
    fs::write(group.join("reserved_regions"), "0x0 0x10 direct\n").unwrap();
    assert!(selector.resolve().unwrap_err().contains("direct reserved regions"));
    fs::write(group.join("reserved_regions"), "0x0 0x10 msi\n").unwrap();
    sys.device("0000:76:00.0", "0x10de\n", "0x1010\n", "0x030000\n", &group);
    assert!(selector.resolve().unwrap_err().contains("shares the GPU IOMMU group"));
    fs::remove_file(group.join("devices/0000:76:00.0")).unwrap();
    let driver = selector.pci.join("0000:74:00.0/driver");
    fs::remove_file(&driver).unwrap();
    symlink("../../drivers/nouveau", driver).unwrap();
    let devices = selector.resolve().unwrap();
    assert!(selector.verify(&devices).unwrap_err().contains("outside vfio-pci"));
}

#[test]
fn runtime_accepts_windows_start_with_missing_gpu() {
    let sys = Sysfs::new();
    let (cfg, host) = config();
    let windows = cfg.doors.iter().find(|door| door.name == "windows").unwrap();
    let selector = GpuSelector::new(windows, &host, &sys.0).unwrap();
    let plans = [Door::Zorin, Door::Windows].map(|door| {
        let mut plan = compile_door(&cfg, &host, door).unwrap();
        plan.qmp = sys.0.join(plan.qmp.file_name().unwrap());
        plan
    });
    let backend = LocalBackend::new("unused".into(), selector);
    let mut runtime = Runtime::new(Effects::new(backend, plans), Duration::from_secs(1), |_| Ok(()))
        .with_eco(Eco::new(|_| Ok(()), || Ok(false)));

    let absent = "unavailable: GPU 0000:63:00.0 absent";
    let (client, server) = UnixStream::pair().unwrap();
    let task = std::thread::spawn(move || corridor::control::exchange(client, &json!({"command":"status"})).unwrap());
    serve_connection(server, &mut runtime).unwrap();
    let status = task.join().unwrap();
    assert_eq!(status["doors"]["windows"]["state"], "stopped");
    assert_eq!(status["gpu_unavailable"], absent);
    assert_eq!(status["doors"]["zorin"]["state"], "stopped");
    assert_eq!(
        runtime.dispatch(json!({"command":"eco","action":"status"}))["enabled"],
        false
    );
    assert_eq!(runtime.dispatch(json!({"command":"eco","action":"off"}))["ok"], true);
    assert_eq!(
        runtime.dispatch(json!({"command":"start","door":"windows"}))["state"],
        "starting"
    );
}

fn unbind_pair(selector: &GpuSelector, devices: &[String; 2]) {
    for address in devices {
        let path = selector.pci.join(address);
        fs::remove_file(path.join("driver")).unwrap();
        fs::write(path.join("driver_override"), "").unwrap();
    }
}

#[test]
fn bind_retries_transient_probe_errors() {
    let sys = Sysfs::new();
    let (cfg, host) = config();
    let windows = cfg.doors.iter().find(|door| door.name == "windows").unwrap();
    let selector = GpuSelector::new(windows, &host, &sys.0).unwrap();
    sys.pair("0000:74:00", 30);
    let devices = selector.resolve().unwrap();
    unbind_pair(&selector, &devices);

    let mut attempts = Vec::new();
    selector
        .bind_with_probe(&devices, Duration::from_secs(10), |path, address| {
            assert_eq!(path, selector.pci.with_file_name("drivers_probe"));
            attempts.push(address.to_owned());
            match attempts.len() {
                1 => Err(io::Error::from_raw_os_error(libc::ENODEV)),
                2 => Err(io::Error::from_raw_os_error(libc::EBUSY)),
                _ => symlink("../../drivers/vfio-pci", selector.pci.join(address).join("driver")),
            }
        })
        .unwrap();

    assert_eq!(
        attempts,
        [
            devices[0].as_str(),
            devices[0].as_str(),
            devices[0].as_str(),
            devices[1].as_str()
        ]
    );
    selector.verify(&devices).unwrap();
}

#[test]
fn bind_does_not_retry_other_errors_or_after_deadline() {
    let sys = Sysfs::new();
    let (cfg, host) = config();
    let windows = cfg.doors.iter().find(|door| door.name == "windows").unwrap();
    let selector = GpuSelector::new(windows, &host, &sys.0).unwrap();
    sys.pair("0000:74:00", 30);
    let devices = selector.resolve().unwrap();
    unbind_pair(&selector, &devices);

    for (errno, timeout) in [(libc::EACCES, Duration::from_secs(10)), (libc::ENODEV, Duration::ZERO)] {
        let mut attempts = 0;
        let failure = selector
            .bind_with_probe(&devices, timeout, |_, _| {
                attempts += 1;
                Err(io::Error::from_raw_os_error(errno))
            })
            .unwrap_err();

        assert_eq!(attempts, 1);
        assert!(failure.contains("drivers_probe"));
        assert!(failure.contains(&io::Error::from_raw_os_error(errno).to_string()));
    }
}
