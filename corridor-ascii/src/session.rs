use std::{
    env,
    error::Error,
    fs,
    mem::MaybeUninit,
    path::{Path, PathBuf},
    process::{Child, Command},
    time::Duration,
};

use rustix::{
    event::{PollFd, PollFlags, poll},
    fd::OwnedFd,
    fs::inotify::{self, CreateFlags, ReadFlags, WatchFlags},
    io::Errno,
    process::{Pid, PidfdFlags, pidfd_open},
};
use smithay_client_toolkit::reexports::client::Connection;

use crate::{
    config::{
        Background, Config, FALLBACK_SOLID, Theme, appearance_config, hex, share_directory,
        user_config,
    },
    effects::Kind,
};

type Result<T> = std::result::Result<T, Box<dyn Error>>;

#[derive(Debug, PartialEq, Eq)]
enum Wallpaper {
    Scene {
        effect: Option<Kind>,
        theme: Theme,
        cycle: Duration,
        fps: u32,
        cell: u32,
        brightness: u8,
        pause_on_battery: bool,
        reduce_motion: bool,
    },
    Photo(PathBuf),
    Solid([u8; 3]),
}

impl Wallpaper {
    fn choose(config: &Config, wallpapers: &Path) -> Self {
        let scene = || Self::Scene {
            effect: config.effect,
            theme: config.theme,
            cycle: config.cycle,
            fps: config.fps,
            cell: config.cell,
            brightness: config.brightness,
            pause_on_battery: config.pause_on_battery,
            reduce_motion: config.reduce_motion,
        };
        match config.background {
            Background::Scene => scene(),
            Background::Photo => config
                .photo
                .as_ref()
                .map(|name| wallpapers.join(name))
                .filter(|path| path.is_file())
                .map_or_else(scene, Self::Photo),
            Background::Solid => Self::Solid(config.solid),
        }
    }

    fn launch(&self) -> Result<Renderer> {
        let mut command = Command::new("/usr/bin/swaybg");
        match self {
            Self::Scene { .. } => {
                command = Command::new(env::current_exe()?);
                command.arg("--session-scene");
            }
            Self::Photo(path) => {
                command
                    .args(["-c", &hex(FALLBACK_SOLID), "-m", "fill", "-i"])
                    .arg(path);
            }
            Self::Solid(rgb) => {
                command.args(["-c", &hex(*rgb)]);
            }
        }
        let mut child = command.spawn()?;
        match pidfd_open(Pid::from_child(&child), PidfdFlags::empty()) {
            Ok(pidfd) => Ok(Renderer { child, pidfd }),
            Err(error) => {
                let _ = child.kill();
                let _ = child.wait();
                Err(error.into())
            }
        }
    }
}

struct Renderer {
    child: Child,
    pidfd: OwnedFd,
}

impl Drop for Renderer {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

impl Renderer {
    fn start(wallpaper: &Wallpaper) -> Result<Self> {
        let mut renderer = wallpaper.launch()?;
        // Let the new background map before dropping the previous surface. If a
        // decoder exits immediately the previous background stays visible.
        std::thread::sleep(Duration::from_millis(180));
        if let Some(status) = renderer.child.try_wait()? {
            return Err(format!("wallpaper renderer exited with {status}").into());
        }
        Ok(renderer)
    }
}

pub fn run() -> Result<()> {
    let path = user_config().ok_or("no user config directory")?;
    let parent = path.parent().ok_or("no wallpaper settings directory")?;
    fs::create_dir_all(parent)?;
    let inotify = inotify::init(CreateFlags::CLOEXEC | CreateFlags::NONBLOCK)?;
    let watch = WatchFlags::CLOSE_WRITE | WatchFlags::MOVED_TO | WatchFlags::DELETE;
    inotify::add_watch(&inotify, parent, watch)?;
    let appearance = appearance_config();
    if let Some(directory) = appearance.parent() {
        match inotify::add_watch(&inotify, directory, watch) {
            Ok(_) | Err(Errno::NOENT) => {}
            Err(error) => eprintln!("corridor-ascii: watch appearance settings: {error}"),
        }
    }
    let wallpapers = share_directory().join("wallpapers");
    let selected = || {
        let config = Config::load_using(Some(&path)).unwrap_or_else(|error| {
            eprintln!("corridor-ascii: {error}");
            Config::default()
        });
        Wallpaper::choose(&config, &wallpapers)
    };
    let mut wallpaper = selected();
    let mut renderer = Renderer::start(&wallpaper).or_else(|error| {
        eprintln!("corridor-ascii: {error}");
        wallpaper = Wallpaper::Solid(FALLBACK_SOLID);
        Renderer::start(&wallpaper)
    })?;

    let mut buffer = [MaybeUninit::uninit(); 4096];
    let mut events = inotify::Reader::new(&inotify, &mut buffer);
    loop {
        let mut fds = [
            PollFd::new(&inotify, PollFlags::IN),
            PollFd::new(&renderer.pidfd, PollFlags::IN),
        ];
        match poll(&mut fds, None) {
            Ok(_) => {}
            Err(Errno::INTR) => continue,
            Err(error) => return Err(error.into()),
        }
        let exited = !fds[1].revents().is_empty();
        let mut changed = false;
        if fds[0].revents().contains(PollFlags::IN) {
            loop {
                match events.next() {
                    Ok(event) if event.events().contains(ReadFlags::IGNORED) => {
                        return Err("wallpaper configuration directory disappeared".into());
                    }
                    Ok(event) => {
                        changed |= event.events().contains(ReadFlags::QUEUE_OVERFLOW)
                            || event.file_name().is_some_and(|name| {
                                matches!(name.to_bytes(), b"wallpaper.toml" | b"preferences.json")
                            });
                    }
                    Err(Errno::AGAIN) => break,
                    Err(Errno::INTR) => continue,
                    Err(error) => return Err(error.into()),
                }
            }
        }
        if exited {
            if renderer
                .child
                .try_wait()?
                .is_some_and(|status| status.success())
                || !Connection::connect_to_env().is_ok_and(|conn| conn.roundtrip().is_ok())
            {
                return Ok(());
            }
            wallpaper = Wallpaper::Solid(FALLBACK_SOLID);
            renderer = Renderer::start(&wallpaper)?;
        }
        if changed {
            let wanted = selected();
            if wanted != wallpaper {
                match Renderer::start(&wanted) {
                    Ok(next) => {
                        renderer = next;
                        wallpaper = wanted;
                    }
                    Err(error) => eprintln!("corridor-ascii: {error}"),
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn switch_or_accent_edits_do_not_restart_the_scene() {
        let mut config = Config::default();
        let directory = Path::new("/usr/share/corridor/wallpapers");
        let before = Wallpaper::choose(&config, directory);
        config.apply("transition", "ripple").unwrap();
        config.apply("accent", "#606da0").unwrap();
        assert_eq!(before, Wallpaper::choose(&config, directory));
        config.apply("effect", "snow").unwrap();
        assert_ne!(before, Wallpaper::choose(&config, directory));
    }

    #[test]
    fn missing_photo_resolves_to_the_selected_scene() {
        let config = Config {
            background: Background::Photo,
            photo: Some("absent.jpg".into()),
            ..Config::default()
        };
        assert_eq!(
            Wallpaper::choose(&config, Path::new("/usr/share/corridor/wallpapers")),
            Wallpaper::choose(
                &Config::default(),
                Path::new("/usr/share/corridor/wallpapers")
            ),
        );
    }
}
