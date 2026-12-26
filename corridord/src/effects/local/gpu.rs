use crate::{
    config::{gpu_addresses, pci_address},
    effects::Result,
};
use std::{
    fs, io,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};

const PROBE_TIMEOUT: Duration = Duration::from_secs(10);
const PROBE_INTERVAL: Duration = Duration::from_millis(100);

pub struct GpuSelector {
    pci: PathBuf,
    configured: [String; 2],
    ids: [Option<String>; 2],
    by_identity: bool,
}

impl GpuSelector {
    pub fn new(windows: &corridor::Door, host: &corridor::Host, root: &Path) -> Result<Self> {
        let configured = gpu_addresses(windows)?;
        let by_identity = !windows.vfio_ids.is_empty();
        let ids = if by_identity {
            let ids = configured
                .each_ref()
                .map(|address| windows.vfio_ids.get(address).cloned());
            if windows.vfio_ids.len() != 2
                || ids.iter().any(|id| !id.as_deref().is_some_and(valid_id))
                || ids[0] == ids[1]
            {
                return Err("windows: vfio_ids must give distinct vendor:device IDs for both GPU functions".into());
            }
            ids
        } else {
            // BDF-only configurations keep their fixed addresses and any known identities.
            configured.each_ref().map(|address| host.pci_ids.get(address).cloned())
        };
        Ok(Self {
            pci: root.join("sys/bus/pci/devices"),
            configured,
            ids,
            by_identity,
        })
    }

    fn unavailable(&self, reason: &str) -> String {
        format!("unavailable: GPU {} {reason}", self.configured[1])
    }

    pub(crate) fn resolve(&self) -> Result<[String; 2]> {
        let devices = if self.by_identity {
            let mut matches: [Vec<String>; 2] = Default::default();
            let scan_error = |e| self.unavailable(&format!("scan failed: {e}"));
            for entry in fs::read_dir(&self.pci).map_err(scan_error)? {
                let entry = entry.map_err(scan_error)?;
                let address = entry.file_name().to_string_lossy().into_owned();
                if !pci_address(&address) {
                    continue;
                }
                let identity = match read_identity(&entry.path()) {
                    Ok(id) => id,
                    // Another device can disappear during the scan.
                    Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                    Err(e) => return Err(scan_error(e)),
                };
                for (id, addresses) in self.ids.iter().zip(&mut matches) {
                    if id.as_ref() == Some(&identity) {
                        addresses.push(address.clone());
                    }
                }
            }
            if matches.iter().any(|addresses| addresses.len() > 1) {
                return Err(self.unavailable("has more than one matching PCI function"));
            }
            let [[audio], [graphics]] = matches.each_ref().map(Vec::as_slice) else {
                return Err(self.unavailable("absent"));
            };
            [audio.clone(), graphics.clone()]
        } else {
            if self.configured.iter().any(|address| !self.pci.join(address).exists()) {
                return Err(self.unavailable("absent"));
            }
            if self.ids.iter().any(Option::is_none) {
                return Err(self.unavailable("has no known PCI identity; set windows vfio_ids"));
            }
            self.configured.clone()
        };

        self.check(&devices, false).map_err(|error| {
            if error.kind() == io::ErrorKind::NotFound && devices.iter().any(|address| !self.pci.join(address).exists())
            {
                self.unavailable("absent")
            } else {
                self.unavailable(&error.to_string())
            }
        })?;
        Ok(devices)
    }

    pub(crate) fn verify(&self, devices: &[String; 2]) -> Result<()> {
        self.check(devices, true)
            .map_err(|error| self.unavailable(&error.to_string()))
    }

    pub(crate) fn bind(&self, devices: &[String; 2]) -> Result<()> {
        self.bind_with_probe(devices, PROBE_TIMEOUT, write_attribute)
    }

    fn bind_with_probe(
        &self,
        devices: &[String; 2],
        timeout: Duration,
        mut probe: impl FnMut(&Path, &str) -> io::Result<()>,
    ) -> Result<()> {
        self.check(devices, false)
            .map_err(|error| self.unavailable(&error.to_string()))?;
        let deadline = Instant::now() + timeout;
        let probe_path = self.pci.with_file_name("drivers_probe");
        for address in devices {
            let path = self.pci.join(address);
            let driver = path.join("driver");
            match fs::read_link(&driver) {
                Ok(target) if target.file_name() == Some("vfio-pci".as_ref()) => continue,
                Ok(_) => {
                    write_sysfs(&path.join("driver_override"), "vfio-pci")?;
                    write_sysfs(&driver.join("unbind"), address)?;
                }
                Err(error) if error.kind() == io::ErrorKind::NotFound => {
                    write_sysfs(&path.join("driver_override"), "vfio-pci")?;
                }
                Err(error) => return Err(format!("{}: {error}", driver.display())),
            }
            while let Err(error) = probe(&probe_path, address) {
                let failure = || format!("{}: {error}", probe_path.display());
                if !matches!(error.raw_os_error(), Some(libc::ENODEV | libc::EBUSY)) {
                    return Err(failure());
                }
                // USB4 enumeration or another driver probe can finish independently.
                if bound_to_vfio(&driver) {
                    break;
                }
                if deadline.saturating_duration_since(Instant::now()) <= PROBE_INTERVAL {
                    return Err(failure());
                }
                std::thread::sleep(PROBE_INTERVAL);
                self.check(devices, false)
                    .map_err(|error| self.unavailable(&error.to_string()))?;
                if Instant::now() >= deadline {
                    return Err(failure());
                }
            }
        }
        self.verify(devices)
    }

    pub(crate) fn disconnected(&self, devices: &[String; 2]) -> bool {
        devices.iter().all(|address| !self.pci.join(address).exists())
    }

    fn check(&self, devices: &[String; 2], require_vfio: bool) -> io::Result<()> {
        let [audio, graphics] = devices;
        if graphics
            .strip_suffix(".0")
            .is_none_or(|slot| audio.strip_suffix(".1") != Some(slot))
        {
            return Err(io::Error::other("functions are not on the same PCI slot"));
        }

        let mut group = None;
        for (address, expected) in devices.iter().zip(&self.ids) {
            let path = self.pci.join(address);
            let identity = read_identity(&path)?;
            if expected.as_ref().is_some_and(|id| *id != identity) {
                return Err(io::Error::other(format!("PCI identity changed for {address}")));
            }
            if require_vfio && !bound_to_vfio(&path.join("driver")) {
                return Err(io::Error::other(format!("{address} is outside vfio-pci")));
            }
            let live = path
                .join("iommu_group")
                .canonicalize()
                .map_err(|e| io::Error::other(format!("{address} has no usable IOMMU group: {e}")))?;
            if group.as_ref().is_some_and(|previous| *previous != live) {
                return Err(io::Error::other("functions do not share an IOMMU group"));
            }
            group = Some(live);
        }

        let group = group.unwrap();
        for address in devices {
            if !group.join("devices").join(address).exists() {
                return Err(io::Error::other(format!("{address} is missing from its IOMMU group")));
            }
        }
        for entry in fs::read_dir(group.join("devices"))? {
            let entry = entry?;
            if !devices.iter().any(|address| entry.file_name() == address.as_str())
                && !fs::read_to_string(entry.path().join("class"))?
                    .trim()
                    .starts_with("0x0604")
            {
                return Err(io::Error::other(format!(
                    "{} shares the GPU IOMMU group",
                    entry.file_name().to_string_lossy()
                )));
            }
        }
        let regions = fs::read_to_string(group.join("reserved_regions"))?;
        if regions.lines().any(|line| {
            line.split_whitespace()
                .last()
                .is_some_and(|kind| kind.starts_with("direct"))
        }) {
            return Err(io::Error::other("IOMMU group has direct reserved regions"));
        }
        Ok(())
    }
}

fn bound_to_vfio(driver: &Path) -> bool {
    fs::read_link(driver).is_ok_and(|target| target.file_name() == Some("vfio-pci".as_ref()))
}

fn write_sysfs(path: &Path, value: &str) -> Result<()> {
    write_attribute(path, value).map_err(|error| format!("{}: {error}", path.display()))
}

fn write_attribute(path: &Path, value: &str) -> io::Result<()> {
    // Open an existing sysfs attribute. A disappearing PCI function must not be recreated.
    use std::io::Write;
    fs::OpenOptions::new()
        .write(true)
        .open(path)
        .and_then(|mut file| writeln!(file, "{value}"))
}

fn valid_id(id: &str) -> bool {
    id.split_once(':').is_some_and(|(vendor, device)| {
        [vendor, device]
            .iter()
            .all(|part| part.len() == 4 && part.bytes().all(|b| b.is_ascii_hexdigit()))
    })
}

fn read_identity(path: &Path) -> io::Result<String> {
    let vendor = fs::read_to_string(path.join("vendor"))?;
    let device = fs::read_to_string(path.join("device"))?;
    Ok(format!(
        "{}:{}",
        vendor.trim().trim_start_matches("0x"),
        device.trim().trim_start_matches("0x")
    ))
}

#[cfg(test)]
mod tests;
