use serde_json::{Map, Value, json};
use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
};

const FILE: &str = "preferences.json";
const MAX_BYTES: u64 = 4096;

pub struct Appearance {
    directory: PathBuf,
    library: PathBuf,
}

impl Appearance {
    pub fn new(directory: &Path, library: &Path) -> Self {
        Self {
            directory: directory.into(),
            library: library.into(),
        }
    }

    pub(crate) fn request(&self, request: &Value) -> Result<Value, String> {
        if request["action"] != "save" {
            return Err("Unknown appearance action.".into());
        }
        let changes = request["changes"]
            .as_object()
            .filter(|changes| !changes.is_empty())
            .ok_or("Choose at least one appearance setting.")?;
        for (key, value) in changes {
            if !self.valid(key, value) {
                return Err("Invalid appearance setting.".into());
            }
        }
        self.save(changes).map_err(|error| {
            eprintln!("Save appearance preferences: {error}");
            "Persistent appearance settings could not be saved.".to_owned()
        })?;
        Ok(json!({"ok": true}))
    }

    fn valid(&self, key: &str, value: &Value) -> bool {
        let name = value.as_str().unwrap_or_default();
        match key {
            "background" => matches!(name, "scene" | "photo" | "solid"),
            "transition" => matches!(
                name,
                "wipe" | "slide" | "iris" | "fade" | "shutter" | "scanline" | "ripple" | "off"
            ),
            "effect" => valid_name(name) && self.library.join("scenes").join(format!("{name}.png")).is_file(),
            "photo" => {
                name.strip_suffix(".jpg").is_some_and(valid_name)
                    && self.library.join("wallpapers").join(name).is_file()
            }
            "solid" | "accent" => value.as_str().is_some_and(|color| {
                (key == "accent" && color.is_empty())
                    || color
                        .strip_prefix('#')
                        .is_some_and(|hex| hex.len() == 6 && hex.bytes().all(|byte| byte.is_ascii_hexdigit()))
            }),
            "transition_ms" => value.as_u64().is_some_and(|ms| (100..=800).contains(&ms)),
            "motion_style" => matches!(name, "calm" | "glide" | "glass" | "snappy"),
            "home_layout" => matches!(name, "classic" | "minimal" | "dashboard"),
            "agent_url" => valid_agent_url(name),
            "reduce_motion" | "agent_visible" => value.is_boolean(),
            "widget_opacity" => value.as_u64().is_some_and(|opacity| (20..=100).contains(&opacity)),
            _ => false,
        }
    }

    fn save(&self, changes: &Map<String, Value>) -> io::Result<()> {
        let metadata = fs::symlink_metadata(&self.directory)?;
        if !metadata.is_dir() || metadata.uid() != unsafe { libc::geteuid() } || metadata.mode() & 0o7777 != 0o2750 {
            return Err(io::Error::other("appearance directory must be protected"));
        }

        let destination = self.directory.join(FILE);
        let mut preferences = match OpenOptions::new()
            .read(true)
            .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK)
            .open(&destination)
        {
            Ok(file) => {
                let metadata = file.metadata()?;
                if !metadata.is_file()
                    || metadata.uid() != unsafe { libc::geteuid() }
                    || metadata.mode() & 0o022 != 0
                    || metadata.len() > MAX_BYTES
                {
                    return Err(io::Error::other("appearance file must be protected"));
                }
                let mut stored: Map<String, Value> = serde_json::from_reader(file.take(MAX_BYTES))?;
                stored.retain(|key, value| self.valid(key, value));
                stored
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => Map::new(),
            Err(error) => return Err(error),
        };
        preferences.extend(changes.clone());
        let temporary = destination.with_extension("tmp");
        match fs::remove_file(&temporary) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => return Err(error),
        }
        let result = (|| {
            let mut file = OpenOptions::new()
                .write(true)
                .create_new(true)
                .mode(0o644)
                .open(&temporary)?;
            // The parent restricts readers to the current kiosk group, even after a GID change.
            file.set_permissions(fs::Permissions::from_mode(0o644))?;
            serde_json::to_writer(&mut file, &preferences)?;
            file.write_all(b"\n")?;
            file.sync_all()?;
            fs::rename(&temporary, &destination)?;
            File::open(&self.directory)?.sync_all()
        })();
        if result.is_err() {
            let _ = fs::remove_file(temporary);
        }
        result
    }
}

fn valid_agent_url(url: &str) -> bool {
    if url.len() > 256 {
        return false;
    }
    let Some(origin) = url.strip_prefix("http://").or_else(|| url.strip_prefix("https://")) else {
        return false;
    };
    let origin = origin.strip_suffix('/').unwrap_or(origin);
    let port = if let Some(ipv6) = origin.strip_prefix('[') {
        let Some((host, port)) = ipv6.split_once(']') else {
            return false;
        };
        if !host.bytes().all(|byte| byte.is_ascii_hexdigit() || byte == b':')
            || host.parse::<std::net::Ipv6Addr>().is_err()
        {
            return false;
        }
        port
    } else {
        let (host, port) = origin.find(':').map_or((origin, ""), |index| origin.split_at(index));
        if host.is_empty()
            || !host.bytes().all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'-' | b'_'))
        {
            return false;
        }
        port
    };
    port.is_empty()
        || port.strip_prefix(':').is_some_and(|port| {
            port.len() <= 5 && port.bytes().all(|byte| byte.is_ascii_digit())
                && port.parse::<u16>().is_ok_and(|value| value != 0)
        })
}

fn valid_name(name: &str) -> bool {
    !name.is_empty() && name.len() <= 64 && name.bytes().all(|byte| byte.is_ascii_lowercase() || byte == b'-')
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::SystemTime;

    #[test]
    fn validates_agent_origins() {
        for address in ["http://127.0.0.1:8765", "https://agent.local/", "http://[::1]:8765"] {
            assert!(valid_agent_url(address));
        }
        for address in [
            "http://user@agent.local",
            "http://agent.local:0",
            "http://agent.local:65536",
            "http://agent.local/ask",
            "http://agent.local?",
            "http://[invalid]",
            "",
        ] {
            assert!(!valid_agent_url(address));
        }
    }

    #[test]
    fn saves_partial_updates_and_rejects_invalid_values_before_writing() {
        let stamp = SystemTime::now()
            .duration_since(SystemTime::UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let directory = std::env::temp_dir().join(format!("corridor-appearance-{}-{stamp}", std::process::id()));
        fs::create_dir(&directory).unwrap();
        fs::set_permissions(&directory, fs::Permissions::from_mode(0o2750)).unwrap();
        let appearance = Appearance::new(&directory, &directory);
        let save = |changes| appearance.request(&json!({"action":"save", "changes":changes}));
        assert_eq!(
            save(json!({"background":"solid", "solid":"#1d2224"})).unwrap()["ok"],
            true
        );
        Appearance::new(&directory, &directory)
            .request(&json!({
                "action":"save", "changes":{
                    "transition":"slide", "widget_opacity":20, "motion_style":"glass", "home_layout":"minimal",
                    "agent_url":"http://127.0.0.1:8765", "agent_visible":false
                }
            }))
            .unwrap();
        let path = directory.join(FILE);
        let previous = fs::read(&path).unwrap();
        assert_eq!(
            serde_json::from_slice::<Value>(&previous).unwrap(),
            json!({
                "background":"solid", "solid":"#1d2224", "transition":"slide", "widget_opacity":20,
                "motion_style":"glass", "home_layout":"minimal",
                "agent_url":"http://127.0.0.1:8765", "agent_visible":false
            })
        );
        assert!(save(json!({"photo":"../../private.jpg", "widget_opacity":78})).is_err());
        assert!(save(json!({"transition_ms":801})).is_err());
        assert!(save(json!({"home_layout":"grid", "motion_style":"calm"})).is_err());
        assert!(save(json!({"widget_opacity":19})).is_err());
        assert!(save(json!({"motion_style":"off", "reduce_motion":true})).is_err());
        assert!(save(json!({"agent_url":"ftp://localhost", "agent_visible":true})).is_err());
        assert!(save(json!({"agent_visible":"false"})).is_err());
        assert_eq!(fs::read(&path).unwrap(), previous);
        assert_eq!(fs::metadata(path).unwrap().mode() & 0o777, 0o644);
        fs::remove_dir_all(directory).unwrap();
    }
}
