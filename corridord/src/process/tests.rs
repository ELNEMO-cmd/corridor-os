use super::*;
use std::os::unix::{ffi::OsStrExt, fs::PermissionsExt};

#[test]
fn spawn_uses_compiled_argv() {
    let template = std::env::temp_dir().join("corridor-qemu-argv-XXXXXX");
    let mut template = std::ffi::CString::new(template.as_os_str().as_encoded_bytes())
        .unwrap()
        .into_bytes_with_nul();
    assert!(!unsafe { libc::mkdtemp(template.as_mut_ptr().cast()) }.is_null());
    let directory = Path::new(std::ffi::OsStr::from_bytes(&template[..template.len() - 1]));
    let path = directory.join("fake-qemu");
    std::fs::write(
        &path,
        "#!/bin/sh\n[ \"$#\" = 2 ] && [ \"$1\" = '-name' ] && [ \"$2\" = 'door with spaces' ]\n",
    )
    .unwrap();
    std::fs::set_permissions(&path, std::fs::Permissions::from_mode(0o700)).unwrap();
    let mut child = QemuChild::spawn(&path, &["ignored".into(), "-name".into(), "door with spaces".into()]).unwrap();
    let status = child.0.wait().unwrap();
    std::fs::remove_dir_all(directory).unwrap();
    assert!(status.success());
}

#[test]
fn crash_is_reaped() {
    let mut child = QemuChild::spawn(Path::new("/bin/sh"), &["qemu".into(), "-c".into(), "exit 17".into()]).unwrap();
    let deadline = Instant::now() + Duration::from_secs(2);
    loop {
        if let Some(status) = child.poll_exit().unwrap() {
            assert_eq!(status.code(), Some(17));
            assert_eq!(child.kill_and_reap().unwrap(), status);
            break;
        }
        assert!(Instant::now() < deadline);
        std::thread::yield_now();
    }
}

#[test]
fn pins_qmp_indices_using_thread_ids() {
    let mut calls = Vec::new();
    pin_threads(
        &serde_json::json!([{"cpu-index":1,"thread-id":78},{"cpu-index":0,"thread-id":76}]),
        &[2, 14],
        &mut |tid, mask: &[i64]| {
            calls.push((tid, mask.to_vec()));
            Ok(())
        },
    )
    .unwrap();
    assert_eq!(calls, [(78, vec![14]), (76, vec![2])]);
}

#[test]
fn spawn_starts_every_qemu_thread_on_the_emulator_cpus() {
    let out = std::env::temp_dir().join(format!("corridor-affinity-{}", std::process::id()));
    let script = format!("grep Cpus_allowed_list /proc/self/status > {}", out.display());
    let mut child = QemuChild::spawn_pinned(
        Path::new("/bin/sh"),
        &["qemu".into(), "-c".into(), script],
        [],
        None,
        &[0],
    )
    .unwrap();
    assert!(child.0.wait().unwrap().success());
    assert!(std::fs::read_to_string(&out).unwrap().trim_end().ends_with("\t0"));
    std::fs::remove_file(out).unwrap();
}

#[test]
fn door_process_has_core_dumps_disabled_at_exec() {
    let mut child = QemuChild::spawn(
        Path::new("/bin/sh"),
        &[
            "qemu".into(),
            "-c".into(),
            r#"[ "$(ulimit -Sc)" = 0 ] && [ "$(ulimit -Hc)" = 0 ]"#.into(),
        ],
    )
    .unwrap();
    assert!(child.0.wait().unwrap().success());
}

#[test]
fn vfio_abort_is_detected_across_reads_while_preserving_the_journal_bytes() {
    let mut output = vec![b'x'; 8170];
    output.extend_from_slice(VFIO_MAPPING_ERROR);
    output.extend_from_slice(b"\nregister dump\n");
    let (sender, receiver) = mpsc::channel();
    let mut journal = Vec::new();
    relay_stderr(output.as_slice(), &mut journal, sender);
    assert_eq!(journal, output);
    assert!(receiver.recv().unwrap());

    let (sender, receiver) = mpsc::channel();
    relay_stderr(&b"vfio warning: cannot map optional BAR"[..], io::sink(), sender);
    assert!(!receiver.recv().unwrap());
}
