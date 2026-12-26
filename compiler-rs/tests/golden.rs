//! The binary must print exactly the reviewed outputs in tests/golden/*.json.

use std::path::Path;
use std::process::Command;

fn golden(name: &str) {
    let repo = Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
    let out = Command::new(env!("CARGO_BIN_EXE_corridor"))
        .arg("compile")
        .arg(repo.join(format!("examples/{name}.toml")))
        .arg("--host")
        .arg(repo.join("tests/fixtures/um5606.json"))
        .output()
        .unwrap();
    assert!(out.status.success(), "{}", String::from_utf8_lossy(&out.stderr));
    let want = std::fs::read_to_string(repo.join(format!("tests/golden/{name}.json"))).unwrap();
    let got: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(got, serde_json::from_str::<serde_json::Value>(&want).unwrap());
}

#[test]
fn golden_um5606() {
    golden("um5606");
}

#[test]
fn golden_um5606_wide() {
    golden("um5606-wide");
}

#[test]
fn control_commands_round_trip() {
    use std::{
        io::{BufRead, BufReader, Write},
        os::unix::net::UnixStream,
    };
    for (command, argument) in [
        ("status", None),
        ("start", Some("windows")),
        ("stop", Some("windows")),
        ("show", Some("zorin")),
        ("eco", Some("on")),
        ("eco", Some("off")),
        ("eco", Some("status")),
        ("gpu", Some("attach")),
        ("gpu", Some("detach")),
    ] {
        let (client, server) = UnixStream::pair().unwrap();
        let server = std::thread::spawn(move || {
            let mut server = std::fs::File::from(std::os::fd::OwnedFd::from(server));
            let mut line = String::new();
            BufReader::new(&server).read_line(&mut line).unwrap();
            let request: serde_json::Value = serde_json::from_str(&line).unwrap();
            assert_eq!(request["command"], command);
            let field = if matches!(command, "eco" | "gpu") {
                "action"
            } else {
                "door"
            };
            assert_eq!(request[field].as_str(), argument);
            writeln!(server, "{{\"ok\":true}}").unwrap();
        });
        let mut args = vec![command.to_owned()];
        args.extend(argument.map(str::to_owned));
        args.extend(["--socket".to_owned(), "test.sock".to_owned()]);
        let mut out = Vec::new();
        let mut err = Vec::new();
        assert_eq!(
            corridor::run_with_control(&args, &mut out, &mut err, |path| {
                assert_eq!(path, Path::new("test.sock"));
                Ok(client)
            }),
            0,
            "{}",
            String::from_utf8_lossy(&err)
        );
        assert_eq!(serde_json::from_slice::<serde_json::Value>(&out).unwrap()["ok"], true);
        server.join().unwrap();
    }
}
