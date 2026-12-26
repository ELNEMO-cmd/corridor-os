use super::*;
use serde_json::json;
use std::io::Write;
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt, symlink};
use std::time::{SystemTime, UNIX_EPOCH};

const UUID: &str = "01234567-89ab-cdef-0123-456789abcdef";
const PARTUUID: &str = "12345678-9abc-def0-1234-56789abcdef0";

struct Fixture(PathBuf);

impl Fixture {
    fn new() -> Self {
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let root = std::env::temp_dir().join(format!("corridor-windows-{}-{nonce}", std::process::id()));
        fs::DirBuilder::new().mode(0o700).create(&root).unwrap();
        fs::DirBuilder::new().mode(0o700).create(root.join("tpm")).unwrap();
        let fixture = Self(root);
        for (path, data) in [
            ("smbios.uuid", UUID),
            ("disk.partuuid", PARTUUID),
            ("windows.vars.fd", "fake OVMF vars"),
            ("OVMF_CODE.secboot.fd", "fake OVMF code"),
            ("tpm/tpm2-00.permall", "fake swtpm state"),
        ] {
            fixture.write(path, data);
        }
        fixture
    }

    fn write(&self, path: &str, data: &str) {
        fs::OpenOptions::new()
            .write(true)
            .create(true)
            .truncate(true)
            .mode(0o600)
            .open(self.0.join(path))
            .unwrap()
            .write_all(data.as_bytes())
            .unwrap();
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

#[test]
fn emits_imported_identity_and_retains_qga() {
    let fixture = Fixture::new();
    fixture.write("smbios.uuid", &format!("{UUID}\n"));
    let identity = Identity::load(&fixture.0).unwrap();
    assert_eq!(identity.partuuid, PARTUUID);
    assert_eq!(identity.tpm, fixture.0.join("tpm"));
    let qga = "virtserialport,chardev=qga,name=org.qemu.guest_agent.0";
    let mut argv = [
        "-machine",
        "q35,accel=kvm,memory-backend=mem0",
        "-drive",
        "if=pflash,format=raw,readonly=on,file=/fake/code",
        "-drive",
        "if=pflash,format=raw,file=/fake/vars",
        "-drive",
        "file=/fake/disk,if=none,id=d0,format=raw,cache=none,aio=io_uring",
        "-netdev",
        "tap,id=n0,ifname=cor-windows,script=no",
        "-device",
        qga,
        "-device",
        "tpm-crb,tpmdev=tpm0",
    ]
    .map(str::to_owned)
    .to_vec();
    identity.qemu_args(&mut argv, Path::new("/dev/fixture")).unwrap();
    assert!(argv.windows(2).any(|pair| pair == ["-uuid", UUID]));
    assert!(argv.contains(&"q35,accel=kvm,memory-backend=mem0,smm=on".into()));
    assert!(argv.contains(&"driver=cfi.pflash01,property=secure,value=on".into()));
    assert!(argv.contains(&format!("if=pflash,format=raw,unit=1,file={}", identity.vars.display())));
    assert!(argv.contains(&format!(
        "if=pflash,format=raw,unit=0,readonly=on,file={}",
        identity.firmware.display()
    )));
    assert!(argv.contains(&"file=/dev/fixture,if=none,id=d0,format=raw,cache=none,aio=threads".into()));
    // The door-net service gives cor-windows NAT and DHCP like cor-zorin.
    assert!(argv.contains(&"tap,id=n0,ifname=cor-windows,script=no".into()));
    assert!(argv.contains(&qga.into()));
}

#[test]
fn rejects_partial_invalid_and_symlinked_state() {
    let fixture = Fixture::new();
    assert!(Identity::load(&fixture.0.join("missing")).is_err());
    fixture.write("smbios.uuid", &format!("{UUID}\nsecond-line"));
    assert!(Identity::load(&fixture.0).is_err());
    fixture.write("smbios.uuid", UUID);
    let tpm = fixture.0.join("tpm/tpm2-00.permall");
    fs::remove_file(&tpm).unwrap();
    assert!(Identity::load(&fixture.0).is_err());
    symlink(fixture.0.join("smbios.uuid"), tpm).unwrap();
    assert!(Identity::load(&fixture.0).is_err());
}

#[test]
fn selects_only_the_original_unmounted_partition() {
    let original = json!({
        "path":"/dev/fixture",
        "type":"part",
        "partlabel":"corridor-windows",
        "partuuid":PARTUUID,
        "mountpoints":[null]
    });
    let mut devices = json!({"blockdevices":[original.clone()]});
    assert_eq!(disk_path(&devices, PARTUUID).unwrap(), Path::new("/dev/fixture"));
    assert!(disk_path(&devices, UUID).is_err());
    devices["blockdevices"][0]["mountpoints"] = json!(["/mnt/fixture"]);
    assert!(disk_path(&devices, PARTUUID).is_err());
    devices["blockdevices"] = json!([original.clone(), original]);
    assert!(disk_path(&devices, PARTUUID).is_err());
}

#[test]
fn no_tpm_marker_drops_the_tpm_arguments() {
    let fixture = Fixture::new();
    fixture.write("no-tpm", "");
    let identity = Identity::load(&fixture.0).unwrap();
    assert!(identity.no_tpm);
    let mut argv = [
        "-machine",
        "q35,accel=kvm,memory-backend=mem0",
        "-drive",
        "if=pflash,format=raw,readonly=on,file=/fake/code",
        "-drive",
        "if=pflash,format=raw,file=/fake/vars",
        "-drive",
        "file=/fake/disk,if=none,id=d0,format=raw,cache=none,aio=io_uring",
        "-netdev",
        "tap,id=n0,ifname=cor-windows,script=no",
        "-chardev",
        "socket,id=chrtpm,path=/run/corridor/windows.swtpm",
        "-tpmdev",
        "emulator,id=tpm0,chardev=chrtpm",
        "-device",
        "tpm-crb,tpmdev=tpm0",
        "-vga",
        "none",
    ]
    .map(str::to_owned)
    .to_vec();
    identity.qemu_args(&mut argv, Path::new("/dev/fixture")).unwrap();
    assert!(!argv.iter().any(|a| a.contains("tpm") || a.contains("swtpm")));
    assert!(argv.windows(2).any(|pair| pair == ["-vga", "none"]));
}
