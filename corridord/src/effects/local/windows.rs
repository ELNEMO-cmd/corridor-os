use crate::{config::LaunchPlan, effects::Result};
use serde_json::Value;
use std::{
    fs,
    io::Read,
    os::unix::fs::{FileTypeExt, MetadataExt},
    path::{Path, PathBuf},
    process::Command,
};

struct Identity {
    uuid: String,
    partuuid: String,
    vars: PathBuf,
    firmware: PathBuf,
    tpm: PathBuf,
    no_tpm: bool,
}

fn private_entry(path: &Path, directory: bool) -> Result<()> {
    let entry = fs::symlink_metadata(path).map_err(|error| format!("{}: {error}", path.display()))?;
    if entry.uid() != unsafe { libc::geteuid() }
        || entry.mode() & 0o077 != 0
        || if directory {
            !entry.is_dir()
        } else {
            !entry.is_file() || entry.len() == 0 || entry.nlink() != 1
        }
    {
        return Err(format!("invalid Windows identity entry {}", path.display()));
    }
    Ok(())
}

fn read_uuid(path: &Path) -> Result<String> {
    private_entry(path, false)?;
    let mut bytes = Vec::with_capacity(38);
    fs::File::open(path)
        .and_then(|file| file.take(38).read_to_end(&mut bytes))
        .map_err(|error| format!("{}: {error}", path.display()))?;
    let token = bytes.strip_suffix(b"\n").unwrap_or(&bytes);
    if token.len() != 36
        || !token.iter().enumerate().all(|(index, &byte)| match index {
            8 | 13 | 18 | 23 => byte == b'-',
            _ => matches!(byte, b'0'..=b'9' | b'a'..=b'f'),
        })
    {
        return Err(format!("invalid UUID in {}", path.display()));
    }
    Ok(String::from_utf8_lossy(token).into_owned())
}

impl Identity {
    fn load(root: &Path) -> Result<Self> {
        private_entry(root, true).map_err(|error| format!("{error} (run windows/import-door.sh first)"))?;
        let uuid = read_uuid(&root.join("smbios.uuid"))?;
        let partuuid = read_uuid(&root.join("disk.partuuid"))?;
        let vars = root.join("windows.vars.fd");
        let firmware = root.join("OVMF_CODE.secboot.fd");
        let tpm = root.join("tpm");
        private_entry(&vars, false)?;
        private_entry(&firmware, false)?;
        private_entry(&tpm, true)?;
        private_entry(&tpm.join("tpm2-00.permall"), false)?;
        for entry in fs::read_dir(&tpm).map_err(|error| error.to_string())? {
            let path = entry.map_err(|error| error.to_string())?.path();
            let entry = fs::symlink_metadata(&path).map_err(|error| error.to_string())?;
            if !entry.is_file() || entry.uid() != unsafe { libc::geteuid() } || entry.nlink() != 1 {
                return Err(format!("invalid TPM state entry {}", path.display()));
            }
        }
        Ok(Self {
            uuid,
            partuuid,
            vars,
            firmware,
            tpm,
            // A TPM (even the imported one) sends this Windows install into recovery; the marker runs it without.
            no_tpm: root.join("no-tpm").exists(),
        })
    }

    fn qemu_args(&self, argv: &mut Vec<String>, disk: &Path) -> Result<()> {
        let qemu_path = |path: &Path| {
            path.to_str()
                .filter(|value| !value.contains(','))
                .map(str::to_owned)
                .ok_or_else(|| format!("invalid QEMU path {}", path.display()))
        };
        let mut found = [false; 5];
        for arg in argv.iter_mut() {
            if arg.starts_with("q35,accel=kvm,") {
                arg.push_str(",smm=on");
                found[0] = true;
            } else if arg.starts_with("if=pflash,format=raw,readonly=on,") {
                *arg = format!(
                    "if=pflash,format=raw,unit=0,readonly=on,file={}",
                    qemu_path(&self.firmware)?
                );
                found[1] = true;
            } else if arg.starts_with("if=pflash,format=raw,file=") {
                *arg = format!("if=pflash,format=raw,unit=1,file={}", qemu_path(&self.vars)?);
                found[2] = true;
            } else if arg.contains(",if=none,id=d0,") {
                let (_, options) = arg.split_once(",if=none,id=d0,").unwrap();
                // io_uring on the raw partition stalled Windows' boot reads; plain threads do not.
                let options = options.replace("aio=io_uring", "aio=threads");
                *arg = format!("file={},if=none,id=d0,{options}", qemu_path(disk)?);
                found[3] = true;
            } else if arg.starts_with("tap,id=n0,") {
                found[4] = true;
            }
        }
        if found.contains(&false) || !argv.iter().any(|arg| arg == "tpm-crb,tpmdev=tpm0") {
            return Err("Windows identity requires Q35/Secure Boot, a virtio disk, network and TPM".into());
        }
        if self.no_tpm {
            let start = argv
                .iter()
                .position(|arg| arg.starts_with("socket,id=chrtpm,"))
                .ok_or("TPM arguments missing")?
                - 1;
            argv.drain(start..start + 6);
        }
        argv.extend([
            "-uuid".into(),
            self.uuid.clone(),
            "-global".into(),
            "driver=cfi.pflash01,property=secure,value=on".into(),
        ]);
        Ok(())
    }
}

fn disk_path(devices: &Value, partuuid: &str) -> Result<PathBuf> {
    let devices = devices["blockdevices"].as_array().ok_or("invalid lsblk output")?;
    let mut matching = devices.iter().filter(|d| d["partlabel"] == "corridor-windows");
    let device = matching.next().ok_or("no partition with PARTLABEL corridor-windows")?;
    if matching.next().is_some() || device["partuuid"] != partuuid || device["type"] != "part" {
        return Err("corridor-windows partition is ambiguous or has a different PARTUUID".into());
    }
    let mountpoints = device["mountpoints"].as_array().ok_or("missing disk mountpoints")?;
    if mountpoints.iter().any(|m| !m.is_null()) {
        return Err("corridor-windows partition is mounted".into());
    }
    let path = device["path"].as_str().ok_or("missing disk path")?;
    let name = path.strip_prefix("/dev/").ok_or("invalid Windows disk path")?;
    if name.is_empty() || !name.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-') {
        return Err("invalid Windows disk path".into());
    }
    Ok(path.into())
}

pub(super) fn prepare(plan: &LaunchPlan, argv: &mut Vec<String>) -> Result<Option<(PathBuf, PathBuf)>> {
    let run = plan.qmp.parent().ok_or("QMP socket requires a runtime directory")?;
    let identity = Identity::load(&run.join("windows"))?;
    let output = Command::new("lsblk")
        .args([
            "--json",
            "--list",
            "--paths",
            "--output",
            "PATH,TYPE,PARTLABEL,PARTUUID,MOUNTPOINTS",
        ])
        .output()
        .map_err(|error| format!("lsblk: {error}"))?;
    if !output.status.success() {
        return Err(format!("lsblk failed: {}", output.status));
    }
    let disks = serde_json::from_slice(&output.stdout).map_err(|error| format!("lsblk: {error}"))?;
    let disk = disk_path(&disks, &identity.partuuid)?;
    let disk_status = fs::symlink_metadata(&disk).map_err(|error| error.to_string())?;
    if !disk_status.file_type().is_block_device() {
        return Err("corridor-windows is no longer a block device".into());
    }
    let holders = Path::new("/sys/dev/block")
        .join(format!(
            "{}:{}",
            libc::major(disk_status.rdev()),
            libc::minor(disk_status.rdev())
        ))
        .join("holders");
    if fs::read_dir(holders)
        .map_err(|error| error.to_string())?
        .next()
        .is_some()
    {
        return Err("corridor-windows partition has block-device holders".into());
    }
    identity.qemu_args(argv, &disk)?;
    Ok((!identity.no_tpm).then(|| (identity.tpm, run.join("windows.swtpm"))))
}

#[cfg(test)]
mod tests;
