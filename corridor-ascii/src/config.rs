use crate::{effects::Kind, transition::Mode};
use std::{
    env, fs, io,
    path::{Path, PathBuf},
    time::Duration,
};

// /etc/corridor is root-only (it holds the SSH password hash), so the override lives beside it.
const SYSTEM_CONFIG: &str = "/etc/corridor-ascii.toml";
const DEFAULT_SHARE: &str = "/usr/share/corridor";

pub fn share_directory() -> PathBuf {
    env::var_os("CORRIDOR_SHARE").map_or_else(|| PathBuf::from(DEFAULT_SHARE), PathBuf::from)
}

pub const FALLBACK_SOLID: [u8; 3] = [16, 16, 23];

pub fn user_config() -> Option<PathBuf> {
    env::var_os("XDG_CONFIG_HOME")
        .map(PathBuf::from)
        .filter(|root| root.is_absolute())
        .or_else(|| env::var_os("HOME").map(|home| PathBuf::from(home).join(".config")))
        .map(|root| root.join("corridor/wallpaper.toml"))
}

pub fn appearance_config() -> PathBuf {
    env::var_os("CORRIDOR_APPEARANCE").map_or_else(
        || PathBuf::from("/run/corridor-display/appearance/preferences.json"),
        PathBuf::from,
    )
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub enum Background {
    #[default]
    Scene,
    Photo,
    Solid,
}

impl Background {
    pub fn name(self) -> &'static str {
        match self {
            Self::Scene => "scene",
            Self::Photo => "photo",
            Self::Solid => "solid",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Theme {
    Mocha,
    Neon,
    Green,
    Mono,
}

impl Theme {
    pub fn background(self) -> [u8; 3] {
        match self {
            Self::Mocha => [0x11, 0x11, 0x1b],
            Self::Neon => [0x09, 0x08, 0x16],
            Self::Green => [0x05, 0x10, 0x09],
            Self::Mono => [0x10, 0x10, 0x10],
        }
    }

    pub fn accent(self, hue: u8) -> [u8; 3] {
        let stops: [[u8; 3]; 8] = match self {
            Self::Mocha => [
                [203, 166, 247],
                [180, 190, 254],
                [137, 180, 250],
                [137, 220, 235],
                [166, 227, 161],
                [249, 226, 175],
                [250, 179, 135],
                [245, 194, 231],
            ],
            Self::Neon => [
                [252, 37, 196],
                [150, 100, 255],
                [43, 174, 255],
                [51, 230, 245],
                [39, 255, 164],
                [153, 249, 85],
                [255, 225, 58],
                [255, 114, 139],
            ],
            Self::Green => [
                [129, 255, 109],
                [71, 223, 104],
                [35, 205, 87],
                [51, 231, 125],
                [77, 255, 146],
                [127, 255, 150],
                [191, 255, 131],
                [165, 255, 112],
            ],
            Self::Mono => return [235; 3],
        };
        let index = usize::from(hue >> 5);
        let fraction = u16::from(hue & 31);
        std::array::from_fn(|c| {
            ((u16::from(stops[index][c]) * (32 - fraction)
                + u16::from(stops[(index + 1) % stops.len()][c]) * fraction
                + 16)
                / 32) as u8
        })
    }
}

#[derive(Clone)]
pub struct Config {
    pub background: Background,
    pub photo: Option<String>,
    pub solid: [u8; 3],
    pub accent: Option<[u8; 3]>,
    pub transition: Mode,
    pub motion_style: Option<Mode>,
    pub(crate) legacy_transition: bool,
    pub reduce_motion: bool,
    pub transition_duration: Duration,
    pub effect: Option<Kind>,
    pub cycle: Duration,
    pub theme: Theme,
    pub fps: u32,
    pub cell: u32,
    pub brightness: u8,
    pub pause_on_battery: bool,
}

impl Default for Config {
    fn default() -> Self {
        Self {
            background: Background::Scene,
            photo: None,
            solid: [19, 27, 37],
            accent: None,
            transition: Mode::Wipe,
            motion_style: None,
            legacy_transition: false,
            reduce_motion: false,
            transition_duration: Duration::from_millis(280),
            effect: Some(Kind::Aurora),
            cycle: Duration::from_secs(5 * 60),
            theme: Theme::Mocha,
            fps: 15,
            cell: 16,
            brightness: 36,
            pause_on_battery: false,
        }
    }
}

fn number(value: &str, name: &str, min: u32, max: u32) -> Result<u32, String> {
    match value.parse::<u32>() {
        Ok(n) if (min..=max).contains(&n) => Ok(n),
        _ => Err(format!("{name} must be an integer in {min}..={max}")),
    }
}

pub fn hex(rgb: [u8; 3]) -> String {
    let [r, g, b] = rgb;
    format!("#{r:02x}{g:02x}{b:02x}")
}

fn color(value: &str) -> Result<[u8; 3], String> {
    let invalid = || String::from("color must be a #RRGGBB hex triplet");
    let digits = value.strip_prefix('#').ok_or_else(invalid)?;
    if digits.len() != 6 || !digits.bytes().all(|byte| byte.is_ascii_hexdigit()) {
        return Err(invalid());
    }
    let raw = u32::from_str_radix(digits, 16).map_err(|_| invalid())?;
    let [_, r, g, b] = raw.to_be_bytes();
    Ok([r, g, b])
}

fn photo_name(value: &str) -> bool {
    let extensions = [".jpg", ".jpeg", ".png", ".webp"];
    extensions.iter().any(|extension| {
        value.strip_suffix(extension).is_some_and(|stem| {
            !stem.is_empty()
                && stem
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
        })
    })
}

impl Config {
    pub fn load() -> Result<Self, String> {
        Self::load_using(user_config().as_deref())
    }

    pub fn load_using(user: Option<&Path>) -> Result<Self, String> {
        let mut config = Self::default();
        config.load_file(&share_directory().join("ascii.toml"), false)?;
        config.load_file(Path::new(SYSTEM_CONFIG), false)?;
        if let Some(path) = user {
            // Keep a malformed user override from interrupting workspace switching.
            // Apply the whole edit or keep the inherited defaults.
            let mut selected = config.clone();
            match selected.load_file(path, true) {
                Ok(()) => config = selected,
                Err(error) => eprintln!("corridor-ascii: {error}"),
            }
        }
        let appearance = appearance_config();
        match fs::read(&appearance) {
            Ok(data) => {
                if let Err(error) = config.apply_appearance(&data) {
                    eprintln!("corridor-ascii: {}: {error}", appearance.display());
                }
            }
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(error) => eprintln!("corridor-ascii: {}: {error}", appearance.display()),
        }
        Ok(config)
    }

    fn apply_appearance(&mut self, data: &[u8]) -> Result<(), String> {
        let entries: serde_json::Map<String, serde_json::Value> =
            serde_json::from_slice(data).map_err(|error| error.to_string())?;
        let mut selected = self.clone();
        for (key, value) in entries {
            match value {
                serde_json::Value::String(value) => selected.apply(&key, &value)?,
                serde_json::Value::Number(value) if key == "transition_ms" => {
                    selected.apply(&key, &value.to_string())?;
                }
                serde_json::Value::Bool(value) if key == "reduce_motion" => {
                    selected.reduce_motion = value;
                }
                _ if key == "widget_opacity" => {}
                _ => return Err(format!("invalid appearance setting {key:?}")),
            }
        }
        *self = selected;
        Ok(())
    }

    fn load_file(&mut self, path: &Path, user: bool) -> Result<(), String> {
        let data = match fs::read_to_string(path) {
            Ok(data) => data,
            Err(error) if error.kind() == io::ErrorKind::NotFound => return Ok(()),
            Err(error) => return Err(format!("{}: {error}", path.display())),
        };
        self.apply_file(&data, user)
            .map_err(|error| format!("{}:{error}", path.display()))
    }

    fn apply_file(&mut self, data: &str, user: bool) -> Result<(), String> {
        let mut selects_scene = false;
        let mut selects_background = false;
        for (index, line) in data.lines().enumerate() {
            let line = line.trim();
            if line.is_empty() || line.starts_with('#') {
                continue;
            }
            let at_line = |error| format!("{}: {error}", index + 1);
            let (key, value) = line
                .split_once('=')
                .ok_or_else(|| at_line(String::from("expected key = value")))?;
            let value = value.trim();
            let value = if value.starts_with(['"', '\'']) {
                let (literal, rest) = value[1..]
                    .split_once(char::from(value.as_bytes()[0]))
                    .ok_or_else(|| at_line(String::from("unterminated quoted value")))?;
                if !rest.trim().is_empty() && !rest.trim_start().starts_with('#') {
                    return Err(at_line(String::from("expected comment after quoted value")));
                }
                literal
            } else {
                value
                    .split_once('#')
                    .map_or(value, |(value, _)| value)
                    .trim()
            };
            let key = key.trim();
            selects_scene |= key == "effect";
            selects_background |= key == "background";
            self.apply_entry(key, value, user).map_err(at_line)?;
        }
        // Older overrides selected a scene by specifying an effect alone.
        if selects_scene && !selects_background {
            self.background = Background::Scene;
        }
        Ok(())
    }

    pub fn scene_at(&self, elapsed: Duration) -> (Kind, u64) {
        if let Some(kind) = self.effect {
            return (kind, 0);
        }
        let epoch = elapsed.as_secs() / self.cycle.as_secs();
        (
            Kind::CYCLE[(epoch % Kind::CYCLE.len() as u64) as usize],
            epoch,
        )
    }

    pub fn active_accent(&self) -> [u8; 3] {
        self.accent.unwrap_or_else(|| self.theme.accent(0))
    }

    pub fn desktop_settings(&self) -> serde_json::Value {
        let (mode, duration) = self.shell_transition();
        serde_json::json!({
            "background": self.background.name(),
            "effect": self.effect.map_or("cycle", Kind::name),
            "photo": self.photo.as_deref().unwrap_or_default(),
            "solid": hex(self.solid),
            "transition": mode.name(),
            "transition_ms": duration.as_millis(),
            "accent": hex(self.active_accent()),
        })
    }

    pub(crate) fn shell_transition(&self) -> (Mode, Duration) {
        if self.reduce_motion {
            return (Mode::Off, Duration::ZERO);
        }
        let style = self
            .motion_style
            .or_else(|| (!self.legacy_transition).then_some(Mode::Calm));
        let duration = match style {
            Some(Mode::Calm) => Duration::from_millis(290),
            Some(Mode::Glide) => Duration::from_millis(325),
            Some(Mode::Glass) => Duration::from_millis(300),
            Some(Mode::Snappy) => Duration::from_millis(165),
            _ => self.transition_duration,
        };
        (style.unwrap_or(self.transition), duration)
    }

    pub fn apply(&mut self, key: &str, value: &str) -> Result<(), String> {
        self.apply_entry(key, value, false)
    }

    fn apply_entry(&mut self, key: &str, value: &str, ignore_unknown: bool) -> Result<(), String> {
        match key {
            "effect" if value == "cycle" => self.effect = None,
            "effect" => {
                self.effect = Some(
                    Kind::ALL
                        .into_iter()
                        .find(|kind| kind.name() == value)
                        .ok_or_else(|| format!("unknown effect {value:?}; see --list"))?,
                );
            }
            "background" => {
                self.background = match value {
                    "scene" => Background::Scene,
                    "photo" => Background::Photo,
                    "solid" => Background::Solid,
                    _ => return Err("background must be scene, photo or solid".into()),
                };
            }
            "photo" if value.is_empty() => self.photo = None,
            "photo" if photo_name(value) => self.photo = Some(value.to_owned()),
            "photo" => return Err("photo must be a wallpaper filename".into()),
            "solid" => self.solid = color(value)?,
            "accent" if value.is_empty() => self.accent = None,
            "accent" => self.accent = Some(color(value)?),
            "transition" => {
                self.transition = value.parse()?;
                self.legacy_transition = true;
            }
            "motion_style" => {
                self.motion_style = Some(match value {
                    "calm" => Mode::Calm,
                    "glide" => Mode::Glide,
                    "glass" => Mode::Glass,
                    "snappy" => Mode::Snappy,
                    _ => return Err("unknown shell motion style".into()),
                });
            }
            "home_layout" if matches!(value, "classic" | "minimal" | "dashboard") => {}
            "reduce_motion" => {
                self.reduce_motion = value
                    .parse()
                    .map_err(|_| "reduce_motion must be true or false")?;
            }
            "transition_ms" => {
                self.transition_duration =
                    Duration::from_millis(number(value, key, 100, 800)?.into())
            }
            "theme" => {
                self.theme = match value {
                    "catppuccin-mocha" => Theme::Mocha,
                    "neon" => Theme::Neon,
                    "green-terminal" => Theme::Green,
                    "mono" => Theme::Mono,
                    _ => return Err(format!("unknown theme {value:?}")),
                }
            }
            "cycle_minutes" => {
                self.cycle = Duration::from_secs(u64::from(number(value, key, 1, 1440)?) * 60)
            }
            "fps" => self.fps = number(value, key, 1, u32::MAX)?.min(30),
            "cell_size" => self.cell = number(value, key, 8, 128)?,
            "brightness" => self.brightness = number(value, key, 0, 100)? as u8,
            "pause_on_battery" => {
                self.pause_on_battery = value
                    .parse()
                    .map_err(|_| String::from("pause_on_battery must be true or false"))?
            }
            _ if ignore_unknown => {}
            _ => return Err(format!("unknown setting {key:?}")),
        }
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rotation_includes_every_live_scene_without_reordering_the_existing_slots() {
        let mut config = Config::default();
        config.apply("effect", "cycle").unwrap();
        let rotation: Vec<_> = (0..Kind::CYCLE.len() as u32)
            .map(|index| {
                let (kind, epoch) = config.scene_at(config.cycle * index);
                assert_eq!(epoch, u64::from(index));
                kind
            })
            .collect();
        assert_eq!(
            &rotation[..7],
            &[
                Kind::Aurora,
                Kind::Nebula,
                Kind::GlyphRain,
                Kind::Eclipse,
                Kind::Dunes,
                Kind::Starfield,
                Kind::Synthwave,
            ]
        );
        assert_eq!(
            rotation[7..],
            Kind::ALL
                .into_iter()
                .filter(|kind| kind.is_live())
                .collect::<Vec<_>>(),
        );
        assert_eq!(
            config.scene_at(config.cycle * rotation.len() as u32).0,
            Kind::Aurora
        );
        config
            .apply_appearance(br#"{"background":"scene","effect":"silicate"}"#)
            .unwrap();
        assert_eq!(config.scene_at(config.cycle * 42), (Kind::Silicate, 0));
    }

    #[test]
    fn applies_daemon_settings_over_legacy_config_as_one_edit() {
        let mut config = Config::default();
        config.apply("effect", "snow").unwrap();
        config
            .apply_appearance(br##"{"background":"solid","solid":"#1d2224","transition_ms":420,"widget_opacity":80}"##)
            .unwrap();
        assert_eq!(config.background, Background::Solid);
        assert_eq!(config.solid, [29, 34, 36]);
        assert_eq!(config.effect, Some(Kind::Snow));
        assert_eq!(config.transition_duration, Duration::from_millis(420));
        assert!(
            config
                .apply_appearance(br#"{"background":"scene","transition_ms":2}"#)
                .is_err()
        );
        assert_eq!(config.background, Background::Solid);
    }

    #[test]
    fn shell_profile_overrides_legacy_transition_for_the_door() {
        assert_eq!(Config::default().shell_transition().0, Mode::Calm);

        let mut config = Config::default();
        config.apply("transition", "wipe").unwrap();
        config.apply("transition_ms", "420").unwrap();
        assert_eq!(
            config.shell_transition(),
            (Mode::Wipe, Duration::from_millis(420))
        );
        config
            .apply_appearance(
                br#"{"motion_style":"snappy","home_layout":"dashboard","widget_opacity":20}"#,
            )
            .unwrap();
        assert_eq!(
            config.shell_transition(),
            (Mode::Snappy, Duration::from_millis(165))
        );
        assert_eq!(config.desktop_settings()["transition"], "snappy");
        config.reduce_motion = true;
        assert_eq!(config.shell_transition(), (Mode::Off, Duration::ZERO));
        assert!(
            config
                .apply_appearance(br#"{"motion_style":"slide"}"#)
                .is_err()
        );
    }

    #[test]
    fn user_scalars_override_stock_and_support_hex_color_and_other_home_keys() {
        let mut config = Config::default();
        config
            .apply_file(
                "effect = 'starfield'\ntransition = 'fade' # admin default\n",
                false,
            )
            .unwrap();
        config
            .apply_file(
                r##"
            # Home's user file
            background = "solid"
            solid = "#1122aa" # Keep the hash in the literal.
            accent = "#a0b0c0"
            transition = "iris"
            transition_ms = 480
            widget_opacity = 76
        "##,
                true,
            )
            .unwrap();
        assert_eq!(config.effect, Some(Kind::Starfield));
        assert_eq!(config.background, Background::Solid);
        assert_eq!(config.solid, [17, 34, 170]);
        assert_eq!(config.active_accent(), [160, 176, 192]);
        assert_eq!(config.transition, Mode::Iris);
        assert_eq!(config.transition_duration, Duration::from_millis(480));
    }

    #[test]
    fn config_validates_duration_and_packaged_photo_names() {
        let mut config = Config::default();
        for bad in ["../atr.jpg", "/tmp/file.png", "photo.jpeg.png", ".jpg"] {
            assert!(config.apply("photo", bad).is_err(), "{bad}");
        }
        assert!(config.apply("photo", "night-1.jpg").is_ok());
        assert!(config.apply("photo", "").is_ok());
        assert!(config.apply("transition_ms", "0").is_err());
        assert!(config.apply("transition_ms", "801").is_err());
    }
}
