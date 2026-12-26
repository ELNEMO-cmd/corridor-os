use serde_json::Value;
use std::{
    fs,
    io::{self, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};

#[derive(Default)]
pub(super) struct StatusFile {
    last: Option<(PathBuf, Value, u64)>,
}

impl StatusFile {
    pub(super) fn publish(&mut self, directory: &Path, snapshot: Value) -> io::Result<()> {
        let timestamp = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map_err(io::Error::other)?
            .as_secs();
        self.publish_at(directory, snapshot, timestamp)
    }

    fn publish_at(&mut self, directory: &Path, snapshot: Value, timestamp: u64) -> io::Result<()> {
        let path = directory.join("status.json");
        let changed = self
            .last
            .as_ref()
            .is_none_or(|(previous_path, previous, _)| previous_path != &path || previous != &snapshot);
        if !changed && self.last.as_ref().is_some_and(|(_, _, last)| *last == timestamp) {
            return Ok(());
        }
        let metadata = fs::symlink_metadata(directory)?;
        if !metadata.is_dir() || metadata.uid() != unsafe { libc::geteuid() } || metadata.mode() & 0o7777 != 0o2750 {
            return Err(io::Error::other("status requires a protected setgid display directory"));
        }

        let mut published = snapshot.clone();
        published["timestamp"] = timestamp.into();
        Self::write(&path, &published)?;
        if changed {
            // Replace the signal only when the status payload changes. The
            // bar watches for this event without reading every heartbeat.
            Self::write(&path.with_file_name("door-status.changed"), &Value::Null)?;
        }
        self.last = Some((path, snapshot, timestamp));
        Ok(())
    }

    fn write(path: &Path, snapshot: &Value) -> io::Result<()> {
        // The daemon lock serializes publishers. The setgid directory supplies the file's group.
        let temporary = path.with_extension("tmp");
        let mut file = fs::OpenOptions::new()
            .mode(0o600)
            .custom_flags(libc::O_NOFOLLOW)
            .write(true)
            .create(true)
            .truncate(true)
            .open(&temporary)?;
        let result = (|| {
            serde_json::to_writer(&mut file, snapshot)?;
            file.write_all(b"\n")?;
            file.set_permissions(fs::Permissions::from_mode(0o640))?;
            fs::rename(&temporary, path)
        })();
        if result.is_err() {
            let _ = fs::remove_file(temporary);
        }
        result
    }
}

impl Drop for StatusFile {
    fn drop(&mut self) {
        let Some((path, _, _)) = &self.last else { return };
        for path in [path.clone(), path.with_file_name("door-status.changed")] {
            if let Err(error) = fs::remove_file(path)
                && error.kind() != io::ErrorKind::NotFound
            {
                eprintln!("remove display status: {error}");
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn status_file_has_a_heartbeat_and_is_removed_when_publisher_exits() {
        let now = SystemTime::now().duration_since(UNIX_EPOCH).unwrap();
        let directory =
            std::env::temp_dir().join(format!("corridor-heartbeat-{}-{}", std::process::id(), now.as_nanos()));
        fs::create_dir(&directory).unwrap();
        fs::set_permissions(&directory, fs::Permissions::from_mode(0o2750)).unwrap();
        let path = directory.join("status.json");
        let marker = directory.join("door-status.changed");
        let mut publisher = StatusFile::default();
        publisher.publish(&directory, json!({"ok":true})).unwrap();
        let value: Value = serde_json::from_reader(fs::File::open(&path).unwrap()).unwrap();
        let timestamp = value["timestamp"].as_u64();
        drop(publisher);
        let removed = !path.exists() && !marker.exists();
        fs::remove_dir_all(directory).unwrap();
        assert!(timestamp.is_some_and(|timestamp| timestamp >= now.as_secs()));
        assert!(removed);
    }

    #[test]
    fn status_file_replaces_changed_snapshots_or_heartbeats() {
        let nonce = SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos();
        let directory = std::env::temp_dir().join(format!("corridor-status-{}-{nonce}", std::process::id()));
        fs::create_dir(&directory).unwrap();
        fs::set_permissions(&directory, fs::Permissions::from_mode(0o2750)).unwrap();
        let path = directory.join("status.json");
        let marker = directory.join("door-status.changed");
        let mut publisher = StatusFile::default();
        let mut stopped = json!({"doors":{"windows":{"state":"stopped"}},"windows_wide":false});
        let mut starting = json!({"doors":{"windows":{"state":"starting"}},"windows_wide":true});

        publisher.publish_at(&directory, stopped.clone(), 1).unwrap();
        let previous_signal = fs::File::open(&marker).unwrap();
        let previous = fs::File::open(&path).unwrap();
        let metadata = previous.metadata().unwrap();
        assert_eq!(metadata.mode() & 0o777, 0o640);
        assert_eq!(metadata.uid(), fs::metadata(&directory).unwrap().uid());
        assert_eq!(metadata.gid(), fs::metadata(&directory).unwrap().gid());
        publisher.publish_at(&directory, stopped.clone(), 1).unwrap();
        assert_eq!(fs::metadata(&path).unwrap().ino(), metadata.ino());
        publisher.publish_at(&directory, stopped.clone(), 2).unwrap();
        assert_ne!(fs::metadata(&path).unwrap().ino(), metadata.ino());
        assert_eq!(
            fs::metadata(&marker).unwrap().ino(),
            previous_signal.metadata().unwrap().ino()
        );
        publisher.publish_at(&directory, starting.clone(), 2).unwrap();
        assert_ne!(
            fs::metadata(&marker).unwrap().ino(),
            previous_signal.metadata().unwrap().ino()
        );
        stopped["timestamp"] = 1.into();
        starting["timestamp"] = 2.into();
        assert_eq!(serde_json::from_reader::<_, Value>(&previous).unwrap(), stopped);
        assert_eq!(
            serde_json::from_reader::<_, Value>(fs::File::open(&path).unwrap()).unwrap(),
            starting
        );
        assert_eq!(fs::read_dir(&directory).unwrap().count(), 2);
        fs::remove_dir_all(directory).unwrap();
    }
}
