use corridor::{LOOKING_GLASS_SHM, LOOKING_GLASS_SPICE};
use std::{
    ffi::OsString,
    fs::{self, OpenOptions},
    io,
    os::unix::{
        fs::{FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt},
        net::UnixStream,
    },
    path::{Path, PathBuf},
    process::Command,
};

fn kiosk_runtime() -> io::Result<(PathBuf, u32)> {
    let username = fs::read_to_string("/run/corridor/username").unwrap_or_else(|_| "corridor".into());
    let result = Command::new("/usr/bin/id")
        .args(["-u", "--", username.trim()])
        .output()?;
    let uid = std::str::from_utf8(&result.stdout)
        .ok()
        .filter(|_| result.status.success())
        .and_then(|value| value.trim().parse::<u32>().ok())
        .filter(|uid| *uid != 0)
        .ok_or_else(|| io::Error::other("could not resolve kiosk UID"))?;
    let directory = PathBuf::from(format!("/run/user/{uid}"));
    let metadata = fs::symlink_metadata(&directory)?;
    if !metadata.is_dir() || metadata.uid() != uid || metadata.mode() & 0o077 != 0 {
        return Err(io::Error::other("kiosk runtime directory must be private"));
    }

    Ok((directory, uid))
}

fn kiosk_socket(directory: &Path, uid: u32, prefix: &str) -> io::Result<PathBuf> {
    for socket in fs::read_dir(directory)? {
        let socket = socket?.path();
        if socket
            .file_name()
            .unwrap()
            .as_encoded_bytes()
            .starts_with(prefix.as_bytes())
            && fs::symlink_metadata(&socket).is_ok_and(|entry| entry.file_type().is_socket() && entry.uid() == uid)
            && UnixStream::connect(&socket).is_ok()
        {
            return Ok(socket);
        }
    }
    Err(io::Error::other(format!("no active kiosk {prefix} socket")))
}

pub fn sway_socket() -> io::Result<PathBuf> {
    let (directory, uid) = kiosk_runtime()?;
    kiosk_socket(&directory, uid, "sway-ipc.")
}

fn pulse_socket(runtime: &Path, uid: u32) -> Option<PathBuf> {
    let directory = runtime.join("pulse");
    let metadata = fs::symlink_metadata(&directory).ok()?;
    if !metadata.is_dir() || metadata.uid() != uid || metadata.mode() & 0o077 != 0 {
        return None;
    }

    let socket = directory.join("native");
    let metadata = fs::symlink_metadata(&socket).ok()?;
    if !private_socket(&metadata, uid) {
        return None;
    }
    UnixStream::connect(&socket).ok()?;
    Some(socket)
}

fn private_socket(metadata: &fs::Metadata, uid: u32) -> bool {
    metadata.file_type().is_socket() && metadata.uid() == uid && metadata.mode() & 0o077 == 0
}

fn configure_qemu_audio(argv: &mut [String], socket: Option<&Path>) {
    for index in 1..argv.len() {
        if argv[index - 1] != "-audiodev" {
            continue;
        }
        let arg = &mut argv[index];
        if arg != "pa,id=snd" && !arg.starts_with("pa,id=snd,") {
            continue;
        }
        // An absolute address lets root connect to the private socket. Headless
        // launches can proceed before the kiosk starts.
        *arg = match socket {
            Some(path) => format!("{arg},server=unix:{}", path.display()),
            None => "none,id=snd".into(),
        };
    }
}

pub(crate) fn qemu_environment(argv: &mut [String]) -> io::Result<Vec<(&'static str, OsString)>> {
    let sdl = argv.windows(2).any(|p| p == ["-display", corridor::ZORIN_DISPLAY]);
    let mut env = Vec::new();
    let runtime = kiosk_runtime();
    let pulse = runtime.as_ref().ok().and_then(|(path, uid)| pulse_socket(path, *uid));
    configure_qemu_audio(argv, pulse.as_deref());
    if sdl {
        let (directory, uid) = runtime?;
        // An absolute path lets root connect without changing the user runtime directory's mode.
        let wayland = kiosk_socket(&directory, uid, "wayland-")?;
        env.extend([
            ("WAYLAND_DISPLAY", wayland.into_os_string()),
            ("SDL_VIDEODRIVER", "wayland".into()),
            ("SDL_APP_ID", "corridor-zorin".into()),
            ("SDL_VIDEO_WAYLAND_WMCLASS", "corridor-zorin".into()),
            // Mesa must not wait for compositor frame callbacks on hidden workspaces.
            ("vblank_mode", "0".into()),
        ]);
    }
    Ok(env)
}

pub(crate) struct LookingGlass {
    shared_file: bool,
}

impl LookingGlass {
    pub(crate) fn prepare(argv: &[String]) -> io::Result<Option<Self>> {
        if !argv
            .windows(2)
            .any(|p| p[0] == "-spice" && p[1].contains(LOOKING_GLASS_SPICE))
        {
            return Ok(None);
        }
        let directory = Path::new(LOOKING_GLASS_SPICE).parent().unwrap();
        let metadata = fs::symlink_metadata(directory)?;
        if !metadata.is_dir() || metadata.uid() != 0 || metadata.mode() & 0o2777 != 0o2750 {
            return Err(io::Error::other(
                "Looking Glass needs the protected corridor-display directory",
            ));
        }
        let shared_file = argv.iter().any(|arg| arg.contains(LOOKING_GLASS_SHM));
        let display = Self { shared_file };
        remove(LOOKING_GLASS_SPICE)?;
        remove(LOOKING_GLASS_SHM)?;
        if shared_file {
            // The setgid directory gives the file the kiosk group. The guest and client
            // can share the mapping, but only root can replace the pathname.
            let file = OpenOptions::new()
                .create_new(true)
                .write(true)
                .mode(0o660)
                .open(LOOKING_GLASS_SHM)?;
            file.set_permissions(fs::Permissions::from_mode(0o660))?;
            file.set_len(128 * 1024 * 1024)?;
        }
        Ok(Some(display))
    }

    pub(crate) fn enable_input(&self) -> io::Result<()> {
        if !fs::symlink_metadata(LOOKING_GLASS_SPICE)?.file_type().is_socket() {
            return Err(io::Error::other("QEMU did not open the Looking Glass input socket"));
        }
        fs::set_permissions(LOOKING_GLASS_SPICE, fs::Permissions::from_mode(0o660))
    }
}

impl Drop for LookingGlass {
    fn drop(&mut self) {
        let _ = remove(LOOKING_GLASS_SPICE);
        if self.shared_file {
            let _ = remove(LOOKING_GLASS_SHM);
        }
    }
}

fn remove(path: &str) -> io::Result<()> {
    match fs::remove_file(path) {
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(()),
        result => result,
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::fd::OwnedFd;

    const ZORIN_AUDIO: &str = "pa,id=snd,timer-period=5000,in.latency=30000,out.latency=50000,out.frequency=48000";
    const WINDOWS_AUDIO: &str = "pa,id=snd,in.latency=20000,out.latency=20000";

    #[test]
    fn pulse_socket_requires_private_permissions_and_kiosk_owner() {
        // A socket pair supports real socket metadata even when pathname bind is sandboxed.
        let (socket, _peer) = UnixStream::pair().unwrap();
        let file = fs::File::from(OwnedFd::from(socket));
        file.set_permissions(fs::Permissions::from_mode(0o666)).unwrap();
        let metadata = file.metadata().unwrap();
        let uid = metadata.uid();
        assert!(!private_socket(&metadata, uid));

        file.set_permissions(fs::Permissions::from_mode(0o600)).unwrap();
        let metadata = file.metadata().unwrap();
        assert!(private_socket(&metadata, uid));
        assert!(!private_socket(&metadata, uid.wrapping_add(1)));
    }

    #[test]
    fn qemu_audio_keeps_each_door_profile_on_the_kiosk_pulse_socket() {
        let socket = Path::new("/run/user/123/pulse/native");
        for profile in [ZORIN_AUDIO, WINDOWS_AUDIO] {
            let mut argv = ["-audiodev".to_owned(), profile.to_owned()];
            configure_qemu_audio(&mut argv, Some(socket));
            assert_eq!(
                argv,
                [
                    "-audiodev".to_owned(),
                    format!("{profile},server=unix:{}", socket.display())
                ]
            );
        }
    }

    #[test]
    fn qemu_audio_allows_headless_launch_without_a_kiosk_session() {
        for backend in ["pa,id=snd", ZORIN_AUDIO, WINDOWS_AUDIO] {
            let mut argv = ["-audiodev".to_owned(), backend.to_owned()];
            configure_qemu_audio(&mut argv, None);
            assert_eq!(argv, ["-audiodev", "none,id=snd"]);
        }
    }

    #[test]
    fn qemu_audio_leaves_other_options_and_backends_alone() {
        let args = [
            "-name",
            "pa,id=snd",
            "-audiodev",
            "none,id=snd",
            "-audiodev",
            "pa,id=snd-test",
        ];
        let mut argv = args.map(str::to_owned);
        configure_qemu_audio(&mut argv, None);
        assert_eq!(argv, args);
    }
}
