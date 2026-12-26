use super::*;
use serde_json::json;
use std::io::{BufRead, BufReader, Write};
use std::thread;

const WAIT: Duration = Duration::from_secs(2);
const SHORT: Duration = Duration::from_millis(40);

struct Peer(BufReader<File>);

impl Peer {
    fn send(&mut self, value: Value) {
        writeln!(self.0.get_mut(), "{value}").unwrap();
    }

    fn recv(&mut self) -> Value {
        let mut line = String::new();
        self.0.read_line(&mut line).unwrap();
        serde_json::from_str(&line).unwrap()
    }

    fn handshake(&mut self) {
        self.send(json!({"QMP":{"version":{},"capabilities":[]}}));
        let request = self.recv();
        assert_eq!(request["execute"], "qmp_capabilities");
        assert!(request["id"].is_u64());
        self.send(json!({"return":{},"id":request["id"]}));
    }
}

fn fake(run: impl FnOnce(&mut Peer) + Send + 'static) -> (UnixStream, thread::JoinHandle<()>) {
    let (client, server) = UnixStream::pair().unwrap();
    (
        client,
        thread::spawn(move || {
            let mut peer = Peer(BufReader::new(File::from(OwnedFd::from(server))));
            peer.handshake();
            run(&mut peer);
        }),
    )
}

#[test]
fn handshake_and_interleaved_event() {
    let (stream, server) = fake(|peer| {
        let request = peer.recv();
        assert_eq!(request["execute"], "device_del");
        assert_eq!(request["arguments"]["id"], "graphics");
        peer.send(json!({"event":"STOP"}));
        peer.send(json!({"event":"DEVICE_DELETED","data":{"device":"graphics"}}));
        peer.send(json!({"return":{},"id":request["id"]}));
    });
    let mut qmp = Qmp::from_stream(stream, WAIT).unwrap();
    assert_eq!(
        qmp.execute("device_del", Some(json!({"id":"graphics"})), WAIT).unwrap(),
        json!({})
    );
    assert_eq!(
        qmp.wait_event(|e| e["event"] == "DEVICE_DELETED", WAIT).unwrap()["data"]["device"],
        "graphics"
    );
    assert_eq!(qmp.wait_event(|_| true, WAIT).unwrap()["event"], "STOP");
    server.join().unwrap();
}

#[test]
fn late_reply_and_fragment_survive_timeout() {
    let (stream, server) = fake(|peer| {
        let first = peer.recv();
        peer.0.get_mut().write_all(b"{\"event\":").unwrap();
        let second = peer.recv();
        assert_ne!(first["id"], second["id"]);
        peer.0.get_mut().write_all(b"\"RESUME\"}\r\n").unwrap();
        peer.send(json!({"return":"stale","id":first["id"]}));
        peer.send(json!({"return":"current","id":second["id"]}));
    });
    let mut qmp = Qmp::from_stream(stream, WAIT).unwrap();
    assert!(matches!(qmp.execute("first", None, SHORT), Err(Error::Timeout)));
    assert_eq!(qmp.execute("second", None, WAIT).unwrap(), "current");
    assert_eq!(qmp.wait_event(|_| true, WAIT).unwrap()["event"], "RESUME");
    server.join().unwrap();
}

#[test]
fn command_error_and_eof() {
    let (stream, server) = fake(|peer| {
        let request = peer.recv();
        peer.send(json!({"error":{"class":"DeviceNotFound","desc":"missing"},"id":request["id"]}));
    });
    let mut qmp = Qmp::from_stream(stream, WAIT).unwrap();
    assert!(matches!(qmp.execute("device_del", None, WAIT),
        Err(Error::Command(error)) if error["class"] == "DeviceNotFound"));
    server.join().unwrap();
    assert!(matches!(qmp.wait_event(|_| true, WAIT), Err(Error::Disconnected)));
}

#[test]
fn greeting_and_event_deadlines() {
    let (stream, _silent) = UnixStream::pair().unwrap();
    assert!(matches!(Qmp::from_stream(stream, SHORT), Err(Error::Timeout)));
    let (stream, server) = fake(|peer| {
        peer.recv(); // Hold the connection open until the client disconnects.
    });
    let mut qmp = Qmp::from_stream(stream, WAIT).unwrap();
    assert!(matches!(qmp.wait_event(|_| true, SHORT), Err(Error::Timeout)));
    qmp.execute("finish", None, WAIT).unwrap_err();
    server.join().unwrap();
}

#[test]
fn guest_reset_is_read_from_the_last_shutdown_event() {
    for (reason, reset) in [("guest-reset", true), ("guest-shutdown", false)] {
        let (stream, server) = fake(move |peer| {
            peer.send(json!({"event":"SHUTDOWN","data":{"guest":true,"reason":reason}}));
        });
        let mut qmp = Qmp::from_stream(stream, WAIT).unwrap();
        server.join().unwrap();
        assert_eq!(qmp.guest_reset(), reset, "{reason}");
    }
    let (stream, server) = fake(|_| {});
    let mut qmp = Qmp::from_stream(stream, WAIT).unwrap();
    server.join().unwrap();
    assert!(!qmp.guest_reset(), "an exit without SHUTDOWN is no reboot");
}
