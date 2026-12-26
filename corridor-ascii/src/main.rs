mod config;
mod effects;
mod glass;
mod live;
mod render;
mod session;
mod transition;
mod visibility;
mod wayland;

use config::Config;
use effects::Kind;
use render::Renderer;
use std::{
    error::Error,
    hint::black_box,
    path::Path,
    time::{Duration, Instant},
};

const USAGE: &str = "Usage: corridor-ascii [--effect NAME|cycle] [--theme THEME] [--fps FPS]
                      [--cell-size PIXELS] [--brightness PERCENT]
                      [--cycle-minutes MINUTES] [--pause-on-battery true|false]
       corridor-ascii --transition left|right [--target WORKSPACE] -- COMMAND [ARG...]
       corridor-ascii --session | --settings | --print-accent | --list
       corridor-ascii --bench N [--width PIXELS] [--height PIXELS] [options]
       corridor-ascii --preview [--width PIXELS] [--height PIXELS] [options]

Themes: catppuccin-mocha, neon, green-terminal, mono.
Bench defaults to 2880x1800. Cell size uses logical pixels in Wayland.
The config directory's corridor/wallpaper.toml overrides /etc/corridor-ascii.toml.";

fn main() {
    if let Err(error) = run() {
        eprintln!("corridor-ascii: {error}");
        std::process::exit(1);
    }
}

fn run() -> Result<(), Box<dyn Error>> {
    let mut raw = std::env::args_os().skip(1);
    if raw.next().is_some_and(|flag| flag == "--transition") {
        return transition::run(&raw.collect::<Vec<_>>());
    }
    let mut args = std::env::args().skip(1).peekable();
    match args.peek().map(String::as_str) {
        Some("--help" | "-h") => {
            println!("{USAGE}");
            return Ok(());
        }
        Some("--print-accent") => {
            println!("{}", config::hex(Config::load()?.active_accent()));
            return Ok(());
        }
        Some("--settings") => {
            println!("{}", Config::load()?.desktop_settings());
            return Ok(());
        }
        Some("--session") => return session::run(),
        Some("--session-scene") => return wayland::run(Config::load().unwrap_or_default()),
        Some("--photo-glass") => {
            let arguments: Vec<_> = args.skip(1).collect();
            let [path, width, height] = arguments.as_slice() else {
                return Err("expected --photo-glass PHOTO WIDTH HEIGHT".into());
            };
            let (width, height) = (width.parse()?, height.parse()?);
            if !(1..=7680).contains(&width) || !(1..=7680).contains(&height) {
                return Err("glass dimensions must be in 1..=7680".into());
            }
            return glass::photo(Path::new(path), width, height);
        }
        Some("--list") => {
            for kind in Kind::ALL {
                println!("{}", kind.name());
            }
            println!("cycle");
            return Ok(());
        }
        _ => {}
    }

    let preview = args.next_if_eq("--preview").is_some();
    let mut config = if preview {
        Config::default()
    } else {
        Config::load()?
    };
    let mut frames = None;
    let (mut width, mut height) = if preview { (384, 240) } else { (2880, 1800) };
    let mut custom_size = false;
    while let Some(flag) = args.next() {
        let value = args
            .next()
            .ok_or_else(|| format!("{flag} requires a value"))?;
        match flag.as_str() {
            "--bench" => {
                let count = value.parse::<u32>()?;
                if count == 0 {
                    return Err("--bench requires a positive frame count".into());
                }
                frames = Some(count);
            }
            "--width" | "--height" => {
                let dimension = value.parse::<u32>()?;
                if !(1..=7680).contains(&dimension) {
                    return Err(format!("{flag} must be in 1..=7680").into());
                }
                if flag == "--width" {
                    width = dimension;
                } else {
                    height = dimension;
                }
                custom_size = true;
            }
            _ => {
                let key = flag
                    .strip_prefix("--")
                    .ok_or_else(|| format!("unknown option {flag}"))?;
                config.apply(&key.replace('-', "_"), &value)?;
            }
        }
    }

    if preview {
        write_preview(&config, width, height)?;
    } else if let Some(frames) = frames {
        benchmark(&config, frames, width, height);
    } else {
        if custom_size {
            return Err("--width and --height require --bench or --preview".into());
        }
        wayland::run(config)?;
    }
    Ok(())
}

fn benchmark(config: &Config, frames: u32, width: u32, height: u32) {
    let (kind, _) = config.scene_at(Duration::ZERO);
    if kind.is_live() {
        let (source_width, source_height) = live::size(kind, width, height);
        let scale = live::interpolation(kind, (width, height), (source_width, source_height));
        let (buffer_width, buffer_height) = (source_width * scale, source_height * scale);
        let mut scene = live::Surface::new(kind, source_width, source_height, scale, config, 421);
        let mut buffer = vec![0; (buffer_width * buffer_height * 4) as usize];
        let fps = config.fps.min(live::frame_rate(kind));
        let start = Instant::now();
        for frame in 0..frames {
            scene.paint(
                Duration::from_secs_f64(f64::from(frame) / f64::from(fps)),
                &mut buffer,
                |_, _, _, _| {},
            );
            black_box(&buffer);
        }
        let milliseconds = start.elapsed().as_secs_f64() * 1000.0 / f64::from(frames);
        println!(
            "{} | {width}x{height} | {source_width}x{source_height} scene | {buffer_width}x{buffer_height} buffer | {fps} fps | {frames} frames | {milliseconds:.3} ms/frame",
            kind.name()
        );
        return;
    }
    let mut renderer = Renderer::new(width, height, config.cell, config, kind, 421);
    let mut buffers = [
        vec![0; (width * height * 4) as usize],
        vec![0; (width * height * 4) as usize],
    ];
    // Initialize both buffers outside the timed interval.
    renderer.step();
    for (slot, buffer) in buffers.iter_mut().enumerate() {
        renderer.paint(slot, buffer);
    }
    renderer.mark_presented();

    let mut changed = 0u64;
    let start = Instant::now();
    for frame in 1..=frames {
        let dirty = renderer.step();
        changed += dirty as u64;
        if dirty > 0 {
            let buffer = frame as usize % 2;
            renderer.paint(buffer, &mut buffers[buffer]);
            renderer.damage(|x, y, w, h| {
                black_box((x, y, w, h));
            });
            renderer.mark_presented();
        }
    }
    black_box(&buffers);
    let cells = u64::from(width.div_ceil(config.cell)) * u64::from(height.div_ceil(config.cell));
    println!(
        "{} | {width}x{height} | cell {} | {frames} frames | {:.3} ms/frame | {:.2}% changed cells",
        config.effect.map_or("cycle", Kind::name),
        config.cell,
        start.elapsed().as_secs_f64() * 1_000.0 / f64::from(frames),
        100.0 * changed as f64 / (u64::from(frames) * cells) as f64,
    );
}

fn write_preview(config: &Config, width: u32, height: u32) -> std::io::Result<()> {
    use std::io::Write;

    let (kind, _) = config.scene_at(Duration::ZERO);
    if kind.is_live() {
        let (source_width, source_height) = live::size(kind, width, height);
        let mut scene = live::Live::new(kind, source_width, source_height, config, 421);
        let mut canvas = vec![0; (source_width * source_height * 4) as usize];
        scene.paint(live::POSTER, &mut canvas);
        let mut image = image::RgbImage::new(source_width, source_height);
        for (src, dst) in canvas.as_chunks::<4>().0.iter().zip(image.pixels_mut()) {
            let [_, r, g, b] = u32::from_ne_bytes(*src).to_be_bytes();
            *dst = image::Rgb([r, g, b]);
        }
        if (width, height) != (source_width, source_height) {
            image = image::imageops::resize(
                &image,
                width,
                height,
                image::imageops::FilterType::Triangle,
            );
        }
        let mut output = std::io::BufWriter::new(std::io::stdout().lock());
        write!(output, "P6\n{width} {height}\n255\n")?;
        output.write_all(image.as_raw())?;
        return output.flush();
    }
    // Render at desktop scale, then average the pixels to preserve the texture in thumbnails.
    let factor = (1920 / width).clamp(1, 5);
    let source_width = width * factor;
    let source_height = height * factor;
    let mut renderer = Renderer::new(source_width, source_height, config.cell, config, kind, 421);
    let mut canvas = vec![0; (source_width * source_height * 4) as usize];
    for _ in 0..kind.poster_steps() {
        renderer.step();
    }
    renderer.paint(0, &mut canvas);
    let stdout = std::io::stdout();
    let mut output = std::io::BufWriter::new(stdout.lock());
    write!(output, "P6\n{width} {height}\n255\n")?;
    for y in 0..height {
        for x in 0..width {
            let mut rgb = [0; 3];
            for dy in 0..factor {
                for dx in 0..factor {
                    let i = (((y * factor + dy) * source_width + x * factor + dx) * 4) as usize;
                    let [_, r, g, b] =
                        u32::from_ne_bytes(canvas[i..i + 4].try_into().unwrap()).to_be_bytes();
                    for (c, byte) in rgb.iter_mut().zip([r, g, b]) {
                        *c += u32::from(byte);
                    }
                }
            }
            output.write_all(&rgb.map(|c| (c / (factor * factor)) as u8))?;
        }
    }
    output.flush()
}
