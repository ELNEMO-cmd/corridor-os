//! Exercises real QEMU without starting a guest. Prefer a pathname socket;
//! sandboxed runs that deny bind can still exercise QMP over a socket pair.
use corridord::{process::QemuChild, qmp::Qmp};
use std::{
    io,
    os::{
        fd::OwnedFd,
        unix::net::{UnixListener, UnixStream},
    },
    path::Path,
    process::{Command, Stdio},
    time::{Duration, Instant},
};

#[test]
fn real_qemu_status_and_quit() {
    const QEMU: &str = "qemu-system-x86_64";
    if Command::new(QEMU).arg("--version").output().is_err() {
        return;
    }
    let dir = std::env::temp_dir().join(format!("corridord-qmp-{}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let socket = dir.join("q.sock");
    let argv = [
        QEMU,
        "-machine",
        "none",
        "-nodefaults",
        "-display",
        "none",
        "-S",
        "-qmp",
    ];
    let timeout = Duration::from_secs(5);
    match UnixListener::bind(&socket) {
        Ok(probe) => {
            drop(probe);
            std::fs::remove_file(&socket).unwrap();
            let argv = argv
                .into_iter()
                .map(str::to_owned)
                .chain([format!("unix:{},server=on,wait=off", socket.display())])
                .collect::<Vec<_>>();
            let mut child = QemuChild::spawn(Path::new(QEMU), &argv).unwrap();
            let start = Instant::now();
            let mut qmp = loop {
                assert!(child.poll_exit().unwrap().is_none(), "QEMU exited during startup");
                let left = timeout
                    .checked_sub(start.elapsed())
                    .expect("connect to real QMP socket");
                match Qmp::connect(&socket, left) {
                    Ok(qmp) => break qmp,
                    Err(corridord::qmp::Error::Io(error))
                        if matches!(error.kind(), io::ErrorKind::NotFound | io::ErrorKind::ConnectionRefused) =>
                    {
                        std::thread::sleep(Duration::from_millis(10))
                    }
                    Err(error) => panic!("connect to real QMP socket: {error}"),
                }
            };
            check_status_and_quit(&mut qmp, timeout);
            let start = Instant::now();
            loop {
                if let Some(status) = child.poll_exit().unwrap() {
                    assert!(status.success());
                    break;
                }
                assert!(start.elapsed() < timeout, "QEMU did not exit after quit");
                std::thread::sleep(Duration::from_millis(10));
            }
        }
        Err(error) if error.kind() == io::ErrorKind::PermissionDenied => {
            eprintln!("pathname socket bind denied; running real QEMU QMP over an inherited socket pair");
            let (client, guest) = UnixStream::pair().unwrap();
            let stdout = guest.try_clone().unwrap();
            let mut child = Command::new(QEMU)
                .args(&argv[1..])
                .arg("stdio")
                .stdin(Stdio::from(OwnedFd::from(guest)))
                .stdout(Stdio::from(OwnedFd::from(stdout)))
                .spawn()
                .unwrap();
            let result = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| {
                let mut qmp = Qmp::from_stream(client, timeout).unwrap();
                check_status_and_quit(&mut qmp, timeout);
                let start = Instant::now();
                loop {
                    if let Some(status) = child.try_wait().unwrap() {
                        assert!(status.success());
                        break;
                    }
                    assert!(start.elapsed() < timeout, "QEMU did not exit after quit");
                    std::thread::sleep(Duration::from_millis(10));
                }
            }));
            if let Err(failure) = result {
                let _ = child.kill();
                let _ = child.wait();
                std::panic::resume_unwind(failure);
            }
        }
        Err(error) => panic!("probe pathname socket: {error}"),
    }
    std::fs::remove_dir_all(dir).unwrap();
}

fn check_status_and_quit(qmp: &mut Qmp, timeout: Duration) {
    let status = qmp.execute("query-status", None, timeout).unwrap();
    assert_eq!(status["status"], "prelaunch", "{status}");
    qmp.execute("quit", None, timeout).unwrap();
}
