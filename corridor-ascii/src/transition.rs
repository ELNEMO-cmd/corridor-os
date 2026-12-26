use std::{
    error::Error,
    ffi::{OsStr, OsString},
    io::{Read, Write},
    ops::Range,
    os::unix::{net::UnixStream, process::CommandExt},
    process::Command,
    str::FromStr,
    time::{Duration, Instant},
};

use crate::{config::Config, wayland::Overlay};

pub const FRAME: Duration = Duration::from_nanos(8_333_333);

pub fn phase(total: Duration, outgoing: bool) -> Duration {
    let cover = total * 3 / 7;
    if outgoing { total - cover } else { cover }
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
pub enum Direction {
    Left,
    Right,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    Off,
    Fade,
    Wipe,
    Slide,
    Iris,
    Shutter,
    Scanline,
    Ripple,
    Calm,
    Glide,
    Glass,
    Snappy,
}

impl Mode {
    const ALL: [Self; 8] = [
        Self::Off,
        Self::Fade,
        Self::Wipe,
        Self::Slide,
        Self::Iris,
        Self::Shutter,
        Self::Scanline,
        Self::Ripple,
    ];

    pub fn name(self) -> &'static str {
        match self {
            Self::Off => "off",
            Self::Fade => "fade",
            Self::Wipe => "wipe",
            Self::Slide => "slide",
            Self::Iris => "iris",
            Self::Shutter => "shutter",
            Self::Scanline => "scanline",
            Self::Ripple => "ripple",
            Self::Calm => "calm",
            Self::Glide => "glide",
            Self::Glass => "glass",
            Self::Snappy => "snappy",
        }
    }
}

impl FromStr for Mode {
    type Err = String;

    fn from_str(name: &str) -> Result<Self, Self::Err> {
        Self::ALL.into_iter()
            .find(|mode| mode.name() == name)
            .ok_or_else(|| format!("unknown transition {name:?}; choose off, fade, wipe, slide, iris, shutter, scanline or ripple"))
    }
}

type Arguments<'a, T> = (Direction, Option<&'a str>, &'a [T]);

fn parse<T: AsRef<OsStr>>(args: &[T]) -> Result<Arguments<'_, T>, &'static str> {
    let direction = match args.first().and_then(|arg| arg.as_ref().to_str()) {
        Some("left") => Direction::Left,
        Some("right") => Direction::Right,
        _ => return Err("transition direction must be left or right"),
    };
    let (target, rest) = match &args[1..] {
        [flag, target, rest @ ..] if flag.as_ref() == "--target" => {
            let target = target
                .as_ref()
                .to_str()
                .filter(|s| !s.is_empty() && *s != "--")
                .ok_or("transition target must be a nonempty workspace name")?;
            (Some(target), rest)
        }
        rest => (None, rest),
    };
    match rest {
        [separator, command @ ..]
            if separator.as_ref() == "--"
                && command.first().is_some_and(|s| !s.as_ref().is_empty()) =>
        {
            Ok((direction, target, command))
        }
        _ => Err("expected [--target WORKSPACE] -- COMMAND [ARG...]"),
    }
}

pub fn coverage(elapsed: Duration, duration: Duration, mode: Mode) -> f64 {
    let t = (elapsed.as_secs_f64() / duration.as_secs_f64()).min(1.0);
    match mode {
        Mode::Glide => 1.0 - (1.0 - t).powi(3) * (1.0 + 0.3 * t),
        Mode::Snappy => 1.0 - (1.0 - t).powi(2),
        _ => t * t * (3.0 - 2.0 * t),
    }
}

fn span(width: usize, covered: usize, from_right: bool) -> Range<usize> {
    if from_right {
        width - covered..width
    } else {
        0..covered
    }
}

fn row_mask(
    mode: Mode,
    width: usize,
    height: usize,
    y: usize,
    amount: f64,
    from_right: bool,
) -> Range<usize> {
    if amount <= 0.0 || mode == Mode::Off {
        return 0..0;
    }
    if amount >= 1.0 {
        return 0..width;
    }
    let y_norm = (y as f64 + 0.5) / height as f64;
    let envelope = 4.0 * amount * (1.0 - amount);
    let extent = match mode {
        Mode::Off | Mode::Fade | Mode::Calm | Mode::Glass | Mode::Glide => return 0..width,
        Mode::Snappy => {
            return if (2.0 * y_norm - 1.0).abs() >= 1.0 - amount {
                0..width
            } else {
                0..0
            };
        }
        Mode::Wipe => amount,
        Mode::Slide => amount + 0.27 * (0.5 - y_norm) * envelope,
        Mode::Iris => {
            // An ellipse zooms from focus to the corners, independently of aspect ratio.
            let delta = 2.0 * y_norm - 1.0;
            let radius_squared = 2.0 * amount * amount;
            if radius_squared < delta * delta {
                return 0..0;
            }
            let half = 0.5 * (radius_squared - delta * delta).sqrt();
            let start = ((0.5 - half).max(0.0) * width as f64).round() as usize;
            return start..width - start;
        }
        Mode::Shutter => {
            return if shutter_edge(height, y, amount, from_right) >= 0.0 {
                0..width
            } else {
                0..0
            };
        }
        Mode::Scanline => {
            let stripe = y / 6;
            // Keep the jitter locked to the display rows, so no frame flashes fully.
            let variation = ((stripe.wrapping_mul(37) ^ stripe.rotate_left(5)) % 101) as f64;
            amount + (variation / 100.0 - 0.5) * 0.30 * envelope
        }
        Mode::Ripple => {
            let wave = (y_norm * 17.0 - amount * 7.0).sin();
            let curve = 2.0 * y_norm - 1.0;
            amount + (0.21 - 0.49 * curve * curve + 0.055 * wave) * envelope
        }
    };
    let covered = (width as f64 * extent.clamp(0.0, 1.0)).round() as usize;
    span(width, covered, from_right)
}

fn shutter_edge(height: usize, y: usize, amount: f64, from_right: bool) -> f64 {
    let slat_height = height.div_ceil(10);
    let slat = y / slat_height;
    let delay = ((slat * 7) % 10) as f64 / 10.0;
    let extension = (amount * 1.28 - 0.28 * delay).clamp(0.0, 1.0);
    let slat_phase = (y % slat_height) as f64 / slat_height as f64;
    let closes = if slat.is_multiple_of(2) ^ from_right {
        slat_phase
    } else {
        1.0 - slat_phase
    };
    (extension - closes) * slat_height as f64
}

fn tinted(base: [u8; 3], accent: [u8; 3], strength: f64) -> [u8; 3] {
    std::array::from_fn(|c| {
        (f64::from(base[c]) * (1.0 - strength) + f64::from(accent[c]) * strength).round() as u8
    })
}

fn premultiplied(rgb: [u8; 3], alpha: u8) -> [u8; 4] {
    let [r, g, b] = rgb.map(|c| (u16::from(c) * u16::from(alpha) / 255) as u8);
    u32::from_be_bytes([alpha, r, g, b]).to_ne_bytes()
}

fn paint_veil(
    canvas: &mut [u8],
    width: usize,
    amount: f64,
    mode: Mode,
    from_right: bool,
    background: [u8; 3],
    accent: [u8; 3],
) {
    // Smooth, low-frequency film over the workspace. All geometry and tint
    // are procedural, with no readback from a door or compositor blur.
    let height = canvas.len() / (width * 4);
    let alpha = (255.0 * amount).round() as u8;
    let base = tinted(
        background,
        accent,
        if mode == Mode::Glass { 0.13 } else { 0.07 },
    );
    let pulse = 4.0 * amount * (1.0 - amount);
    let center = if from_right {
        1.10 - amount * 0.68
    } else {
        amount * 0.68 - 0.10
    };
    let sheen = if mode == Mode::Glass { 0.46 } else { 0.30 };
    let colors: [[u8; 4]; 256] = std::array::from_fn(|value| {
        premultiplied(tinted(base, accent, value as f64 / 255.0 * sheen), alpha)
    });
    let across: Vec<f64> = (0..width)
        .step_by(4)
        .map(|x| {
            let x = x as f64 / width as f64;
            if mode == Mode::Glass {
                (1.0 - (x - center).abs() / 0.58).max(0.0).powi(3)
            } else {
                // A soft matte scales up from the center as it fades in.
                let half = 0.34 + 0.20 * amount;
                ((half - (x - 0.5).abs()) * 14.0).clamp(0.0, 1.0)
            }
        })
        .collect();
    let mut field = vec![[0u8; 4]; width];
    for (band, rows) in canvas.chunks_mut(width * 4 * 3).enumerate() {
        let y = band as f64 * 3.0 / height as f64;
        let down = if mode == Mode::Glass {
            0.47 + 0.52 * (1.0 - y).powi(2)
        } else {
            let half = 0.30 + 0.24 * amount;
            ((half - (y - 0.5).abs()) * 14.0).clamp(0.0, 1.0) * 0.70
        };
        for (columns, across) in field.chunks_mut(4).zip(&across) {
            columns.fill(colors[(255.0 * down * across * pulse) as usize]);
        }
        for row in rows.chunks_exact_mut(width * 4) {
            row.copy_from_slice(field.as_flattened());
        }
    }
}

fn paint_glide(
    canvas: &mut [u8],
    width: usize,
    amount: f64,
    from_right: bool,
    background: [u8; 3],
    accent: [u8; 3],
) {
    const FEATHER: usize = 96;
    let extent = ((width + FEATHER) as f64 * amount).round() as usize;
    let visible = span(width, extent.min(width), from_right);
    let base = premultiplied(tinted(background, accent, 0.09), 255);
    let edge: [[u8; 4]; FEATHER] = std::array::from_fn(|distance| {
        let t = (distance as f64 + 0.5) / FEATHER as f64;
        let alpha = (255.0 * t * (2.0 - t)).round() as u8;
        premultiplied(
            tinted(background, accent, 0.09 + 0.26 * (1.0 - t).powi(2)),
            alpha,
        )
    });
    let edge = &edge[extent.saturating_sub(width).min(FEATHER)..];
    for row in canvas.chunks_exact_mut(width * 4) {
        row[..visible.start * 4].fill(0);
        row[visible.end * 4..].fill(0);
        let covered = row[visible.start * 4..visible.end * 4]
            .as_chunks_mut::<4>()
            .0;
        covered.fill(base);
        if from_right {
            for (pixel, &shade) in covered.iter_mut().zip(edge) {
                *pixel = shade;
            }
        } else {
            for (pixel, &shade) in covered.iter_mut().rev().zip(edge) {
                *pixel = shade;
            }
        }
    }
}

pub fn paint(
    canvas: &mut [u8],
    width: usize,
    config: &Config,
    direction: Direction,
    amount: f64,
    outgoing: bool,
) {
    let mode = config.transition;
    let background = config.theme.background();
    let accent = config.active_accent();
    let height = canvas.len() / (width * 4);
    let from_right = matches!(
        (direction, outgoing),
        (Direction::Left, false) | (Direction::Right, true)
    );
    if matches!(mode, Mode::Calm | Mode::Glass) {
        paint_veil(canvas, width, amount, mode, from_right, background, accent);
        return;
    }
    if mode == Mode::Glide {
        paint_glide(canvas, width, amount, from_right, background, accent);
        return;
    }
    let progressing = amount > 0.0 && amount < 1.0;
    let alpha = if mode == Mode::Fade {
        (amount * 255.0).round() as u8
    } else {
        255
    };
    const EDGE: usize = 22;
    let pulse = 0.58 * (4.0 * amount * (1.0 - amount)).sqrt();
    let edge_pixels: [[u8; 4]; EDGE] = std::array::from_fn(|offset| {
        let decay = 1.0 - offset as f64 / EDGE as f64;
        let strength = 0.13 + pulse * decay.powi(3);
        premultiplied(tinted(background, accent, strength), alpha)
    });
    for (y, row) in canvas.chunks_exact_mut(width * 4).enumerate() {
        let range = row_mask(mode, width, height, y, amount, from_right);
        if range.is_empty() {
            row.fill(0);
            continue;
        }
        let down = y as f64 / height as f64;
        let wash = 0.07 + 0.081 * (1.0 - down).powi(2);
        let shade = |strength| premultiplied(tinted(background, accent, strength), alpha);
        let base = shade(wash);
        row[..range.start * 4].fill(0);
        row[range.end * 4..].fill(0);
        let pixels = row[range.start * 4..range.end * 4].as_chunks_mut::<4>().0;
        pixels.fill(base);
        let drift = if mode == Mode::Slide {
            range.start + range.end
        } else {
            0
        };
        if mode != Mode::Snappy && (y % 24) < 2 {
            let speck = shade(wash + 0.13);
            let stagger = 12 * (y / 24 % 2);
            let first = (drift + stagger + 24 - range.start % 24) % 24;
            for x in (first..pixels.len()).step_by(24) {
                pixels[x] = speck;
            }
        }
        if progressing && mode == Mode::Shutter {
            let distance = shutter_edge(height, y, amount, from_right) as usize;
            if let Some(&strip) = edge_pixels.get(distance) {
                pixels.fill(strip);
            }
        } else if progressing && mode != Mode::Fade {
            // Light just inside the moving seam makes the direction legible. The
            // trailing falloff is precomputed once and only touches a few pixels.
            if range.start > 0 {
                for (pixel, &glow) in pixels.iter_mut().zip(&edge_pixels) {
                    *pixel = glow;
                }
            }
            if range.end < width {
                for (pixel, &glow) in pixels.iter_mut().rev().zip(&edge_pixels) {
                    *pixel = glow;
                }
            }
        }
    }
}

fn focused_workspace(target: &str, budget: Duration) -> Result<bool, Box<dyn Error>> {
    let mut socket = UnixStream::connect(std::env::var_os("SWAYSOCK").ok_or("SWAYSOCK is unset")?)?;
    let timeout = budget.min(Duration::from_millis(40));
    socket.set_read_timeout(Some(timeout))?;
    socket.set_write_timeout(Some(timeout))?;
    socket.write_all(b"i3-ipc\0\0\0\0\x01\0\0\0")?;
    let mut header = [0; 14];
    socket.read_exact(&mut header)?;
    let len = u32::from_le_bytes(header[6..10].try_into()?) as usize;
    if &header[..6] != b"i3-ipc" || header[10..] != [1, 0, 0, 0] || len > 1024 * 1024 {
        return Err("invalid Sway workspace response".into());
    }
    let mut body = vec![0; len];
    socket.read_exact(&mut body)?;
    let workspaces: Vec<serde_json::Value> = serde_json::from_slice(&body)?;
    Ok(workspaces
        .iter()
        .any(|entry| entry["focused"] == true && entry["name"] == target))
}

pub fn run(args: &[OsString]) -> Result<(), Box<dyn Error>> {
    let (direction, target, argv) = parse(args)?;
    let mut command = Command::new(&argv[0]);
    command.args(&argv[1..]);
    let setup = (|| {
        let mut config = Config::load()?;
        (config.transition, config.transition_duration) = config.shell_transition();
        if config.transition == Mode::Off {
            return Ok(None);
        }
        let mut overlay = Overlay::new(config, direction)?;
        overlay.animate(false)?;
        Ok::<_, Box<dyn Error>>(Some(overlay))
    })();
    let mut overlay = match setup {
        Ok(Some(overlay)) => overlay,
        Ok(None) => return Err(command.exec().into()),
        Err(error) => {
            eprintln!("corridor-ascii: transition unavailable: {error}");
            return Err(command.exec().into());
        }
    };

    let result = command.status();
    if result.as_ref().is_ok_and(|status| status.success())
        && let Some(target) = target
    {
        let deadline = Instant::now() + Duration::from_millis(1500);
        while let Some(remaining) = deadline
            .checked_duration_since(Instant::now())
            .filter(|d| !d.is_zero())
        {
            match focused_workspace(target, remaining) {
                Ok(false) => std::thread::sleep(remaining.min(Duration::from_millis(16))),
                _ => break,
            }
        }
    }
    if let Err(error) = overlay.animate(true) {
        eprintln!("corridor-ascii: could not reveal workspace: {error}");
    }
    let status = result?;
    if !status.success() {
        std::process::exit(status.code().unwrap_or(1));
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn arguments_preserve_command_tokens() {
        let args = ["left", "--target", "2", "--", "swaymsg", "workspace 2"];
        let (direction, target, command) = parse(&args).unwrap();
        assert_eq!(direction, Direction::Left);
        assert_eq!(target, Some("2"));
        assert_eq!(command, ["swaymsg", "workspace 2"]);
        assert!(parse(&["up", "--", "true"]).is_err());
        assert!(parse(&["right", "--"]).is_err());
        assert!(parse(&["right", "true"]).is_err());
        assert!(parse(&["right", "--target", "", "--", "true"]).is_err());
        assert_eq!(parse(&["right", "--", "true"]).unwrap().1, None);
    }

    #[test]
    fn command_arguments_can_contain_non_utf8_bytes() {
        use std::os::unix::ffi::OsStrExt;

        let raw = OsStr::from_bytes(b"arg-\xff");
        let args = [
            OsStr::new("left"),
            OsStr::new("--"),
            OsStr::new("true"),
            raw,
        ];
        assert_eq!(parse(&args).unwrap().2[1], raw);
    }

    #[test]
    fn wipe_pixels_cover_the_correct_side_and_fade_is_premultiplied() {
        let mut row = [0; 32 * 4];
        let mut config = Config::default();
        paint(&mut row, 32, &config, Direction::Left, 0.25, false);
        assert!(row[..96].iter().all(|&byte| byte == 0));
        assert!(
            row[96..]
                .as_chunks::<4>()
                .0
                .iter()
                .all(|&pixel| u32::from_ne_bytes(pixel) >> 24 >= 222)
        );

        config.transition = Mode::Fade;
        paint(&mut row, 32, &config, Direction::Right, 0.5, false);
        for &pixel in row.as_chunks::<4>().0 {
            let [alpha, red, green, blue] = u32::from_ne_bytes(pixel).to_be_bytes();
            assert_eq!(alpha, 128);
            assert!(red.max(green).max(blue) <= alpha);
        }
    }

    #[test]
    fn each_mode_covers_the_switch_and_clears_the_view_then_has_distinct_motion() {
        let mut middle = Vec::new();
        let profiles = [Mode::Calm, Mode::Glide, Mode::Glass, Mode::Snappy];
        for mode in Mode::ALL
            .into_iter()
            .filter(|mode| *mode != Mode::Off)
            .chain(profiles)
        {
            let config = Config {
                transition: mode,
                ..Config::default()
            };
            let mut canvas = vec![255; 97 * 63 * 4];
            for direction in [Direction::Left, Direction::Right] {
                for outgoing in [false, true] {
                    paint(&mut canvas, 97, &config, direction, 0.0, outgoing);
                    assert!(canvas.iter().all(|byte| *byte == 0), "{mode:?}");
                    paint(&mut canvas, 97, &config, direction, 1.0, outgoing);
                    assert!(
                        canvas
                            .as_chunks::<4>()
                            .0
                            .iter()
                            .all(|&pixel| u32::from_ne_bytes(pixel) >> 24 == 255),
                        "{mode:?}"
                    );
                }
            }
            paint(&mut canvas, 97, &config, Direction::Right, 0.45, false);
            for &pixel in canvas.as_chunks::<4>().0 {
                let [alpha, red, green, blue] = u32::from_ne_bytes(pixel).to_be_bytes();
                assert!(red.max(green).max(blue) <= alpha, "{mode:?}");
            }
            assert!(!middle.contains(&canvas), "{mode:?}");
            middle.push(canvas);
        }
    }

    #[test]
    fn coverage_and_direction_are_continuous() {
        let total = Duration::from_millis(280);
        let cover = phase(total, false);
        assert_eq!(cover, Duration::from_millis(120));
        assert_eq!(cover + phase(total, true), total);
        assert_eq!(coverage(Duration::ZERO, cover, Mode::Wipe), 0.0);
        assert_eq!(coverage(cover / 2, cover, Mode::Wipe), 0.5);
        assert_eq!(coverage(cover + FRAME, cover, Mode::Wipe), 1.0);
        assert!(coverage(cover / 4, cover, Mode::Wipe) < 0.25);
        assert_eq!(span(100, 25, true), 75..100);
        assert_eq!(span(100, 25, false), 0..25);
    }
}
