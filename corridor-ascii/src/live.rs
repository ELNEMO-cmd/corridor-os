//! Low-resolution animation. The compositor scales these opaque buffers to the
//! output. All coordinates are composed in surface space, independent of scale.
mod silicate;

use std::time::Duration;

use crate::{config::Config, effects::Kind};

pub const POSTER: Duration = Duration::from_secs(2);
type Rgb = [f32; 3];

pub fn frame_rate(kind: Kind) -> u32 {
    match kind {
        Kind::Meridian | Kind::IonVeil => 8,
        Kind::GlassTide => 10,
        Kind::LanternDrift | Kind::Silicate => 12,
        _ => unreachable!("only Live scenes have a fixed frame cap"),
    }
}

pub fn size(kind: Kind, width: u32, height: u32) -> (u32, u32) {
    // The thin contour lines need a finer sampling grid than the soft fields.
    let long_edge = if kind == Kind::Meridian { 480 } else { 384 };
    let edge = width.max(height).min(long_edge);
    let scale = |n| (u64::from(n) * u64::from(edge) / u64::from(width.max(height))).max(1) as u32;
    (scale(width), scale(height))
}

/// At large integer scales Sway may sample the wallpaper with nearest-neighbor
/// filtering. Give the continuous fields a cheap interpolated stage first.
pub fn interpolation(kind: Kind, output: (u32, u32), source: (u32, u32)) -> u32 {
    if kind != Kind::Silicate && output.0 / source.0 >= 2 && output.1 / source.1 >= 2 {
        2
    } else {
        1
    }
}

pub struct Surface {
    scene: Live,
    damage: Damage,
    source: Vec<u8>,
    scale: u32,
}

impl Surface {
    pub fn new(
        kind: Kind,
        width: u32,
        height: u32,
        scale: u32,
        config: &Config,
        seed: u32,
    ) -> Self {
        Self {
            scene: Live::new(kind, width, height, config, seed),
            damage: Damage::new(width, height),
            source: if scale == 2 {
                vec![0; (width * height * 4) as usize]
            } else {
                Vec::new()
            },
            scale,
        }
    }

    pub fn paint(
        &mut self,
        elapsed: Duration,
        canvas: &mut [u8],
        mut invalidate: impl FnMut(i32, i32, i32, i32),
    ) -> bool {
        if self.scale == 1 {
            self.scene.paint(elapsed, canvas);
            return self.damage.update(canvas, invalidate);
        }
        self.scene.paint(elapsed, &mut self.source);
        let changed = self.damage.update(&self.source, |x, y, w, h| {
            invalidate(x * 2, y * 2, w * 2, h * 2);
        });
        if changed {
            interpolate(&self.source, canvas, self.scene.width);
        }
        changed
    }
}

fn average(a: u32, b: u32) -> u32 {
    // Drop each channel's low bit before shifting so RGB channels stay separate.
    (a & b) + (((a ^ b) & 0xfefe_fefe) >> 1)
}

fn interpolate(source: &[u8], canvas: &mut [u8], width: usize) {
    let source = source.as_chunks::<4>().0;
    let canvas = canvas.as_chunks_mut::<4>().0;
    for (y, pair) in canvas.chunks_exact_mut(width * 4).enumerate() {
        let (top, bottom) = pair.split_at_mut(width * 2);
        let upper = &source[y * width..][..width];
        let lower = &source
            .get((y + 1) * width..)
            .filter(|row| !row.is_empty())
            .unwrap_or(upper)[..width];
        let mut above = u32::from_ne_bytes(upper[0]);
        let mut between = average(above, u32::from_ne_bytes(lower[0]));
        for x in 0..width {
            let neighbor = (x + 1).min(width - 1);
            let across = u32::from_ne_bytes(upper[neighbor]);
            let diagonal = average(across, u32::from_ne_bytes(lower[neighbor]));
            top[2 * x] = above.to_ne_bytes();
            top[2 * x + 1] = average(above, across).to_ne_bytes();
            bottom[2 * x] = between.to_ne_bytes();
            bottom[2 * x + 1] = average(between, diagonal).to_ne_bytes();
            above = across;
            between = diagonal;
        }
    }
}

pub struct Live {
    kind: Kind,
    width: usize,
    height: usize,
    strength: f32,
    texture: Vec<Texture>,
    still_background: Vec<[u8; 4]>,
    columns: Vec<[f32; 4]>,
    particles: Vec<Particle>,
    mineral: Option<silicate::Mineral>,
}

struct Texture {
    ambient: Rgb,
    vignette: f32,
    grain: f32,
}

struct Particle {
    x: f32,
    y: f32,
    depth: f32,
    light: f32,
    warm: bool,
}

fn hash(mut n: u32) -> u32 {
    n ^= n >> 16;
    n = n.wrapping_mul(0x7feb_352d);
    n ^= n >> 15;
    n = n.wrapping_mul(0x846c_a68b);
    n ^ (n >> 16)
}

fn random(n: u32) -> f32 {
    (hash(n) >> 8) as f32 * (1.0 / 16_777_216.0)
}

fn satin(distance: f32) -> f32 {
    let fade = (1.0 - distance.abs()).max(0.0);
    fade * fade * (3.0 - 2.0 * fade)
}

fn exposure(x: f32, y: f32) -> f32 {
    let corners = (x - 0.53).powi(2) + (y - 0.50).powi(2) * 0.66;
    let clock = satin((x - 0.13) * 3.1) * satin((y - 0.28) * 3.6);
    1.0 - corners * 1.05 - clock * 0.43
}

fn rgb8(c: Rgb) -> u32 {
    let [r, g, b] = c.map(|c| c.clamp(0.0, 255.0) as u32);
    r << 16 | g << 8 | b
}

fn rgb(pixel: u32) -> Rgb {
    let [_, r, g, b] = pixel.to_be_bytes();
    [f32::from(r), f32::from(g), f32::from(b)]
}

impl Live {
    pub fn new(kind: Kind, width: u32, height: u32, config: &Config, seed: u32) -> Self {
        let width = width as usize;
        let height = height as usize;
        let texture: Vec<Texture> = (0..width * height)
            .map(|index| {
                let x = (index % width) as f32 / width as f32;
                let y = (index / width) as f32 / height as f32;
                let vignette = exposure(x, y);
                let grain = random(index as u32) - 0.25;
                let ambient = match kind {
                    Kind::IonVeil => {
                        let haze = satin((y - 0.70 + x * 0.24) * 2.5);
                        let violet = satin((y - 0.30 - x * 0.48) * 3.5);
                        [5.0 + 8.0 * violet, 11.0 + 13.0 * haze, 23.0 + 18.0 * violet]
                    }
                    Kind::GlassTide => {
                        let blue = satin((y - 0.72 + x * 0.27) * 2.1);
                        [6.0 + 6.0 * blue, 12.0 + 19.0 * blue, 24.0 + 34.0 * blue]
                    }
                    Kind::LanternDrift => {
                        let path = y - 0.66 + x * 0.25 + 0.14 * (x * 6.0).sin();
                        let dust = satin(path * 3.8) * satin((x - 0.66) * 1.55);
                        let filament = satin((path + 0.065 * (x * 19.0).sin()) * 13.0);
                        let tint = satin((x - 0.83) * 2.0);
                        [
                            8.0 + dust * (17.0 + 25.0 * tint + 8.0 * filament),
                            9.0 + dust * (12.0 + 12.0 * tint + 5.0 * filament),
                            20.0 + dust * (36.0 - 8.0 * tint + 6.0 * filament),
                        ]
                    }
                    Kind::Meridian => {
                        let glow = satin((x - 0.64) * 1.56) * satin((y - 0.56) * 1.58);
                        [9.0 + glow * 16.0, 14.0 + glow * 18.0, 20.0 + glow * 19.0]
                    }
                    Kind::Silicate => {
                        let haze = satin((x - 0.60) * 2.1) * satin((y - 0.52) * 1.75);
                        [7.0 + haze * 9.0, 9.0 + haze * 14.0, 20.0 + haze * 24.0]
                    }
                    _ => unreachable!("legacy scenes use the cell renderer"),
                };
                Texture {
                    ambient: ambient.map(|c| c * (0.62 + 0.38 * vignette) + grain),
                    vignette,
                    grain,
                }
            })
            .collect();
        let particles = if matches!(kind, Kind::IonVeil | Kind::LanternDrift) {
            (0..if kind == Kind::IonVeil { 60 } else { 480 })
                .map(|i| {
                    let key = seed.wrapping_add(i * 19);
                    let x = random(key + 1);
                    let depth = random(key + 2);
                    let y = if kind == Kind::IonVeil || random(key + 3) < 0.28 {
                        random(key + 4)
                    } else {
                        let spread = random(key + 4) + random(key + 5) - 1.0;
                        0.66 - x * 0.25 - 0.14 * (x * 6.0).sin() + spread * 0.32
                    };
                    Particle {
                        x,
                        y,
                        depth,
                        light: 0.30 + 0.70 * random(key + 6).powi(3),
                        warm: random(key + 7) < 0.52,
                    }
                })
                .collect()
        } else {
            Vec::new()
        };
        let (texture, still_background) = if matches!(kind, Kind::LanternDrift | Kind::Silicate) {
            let pixels = texture
                .into_iter()
                .map(|texture: Texture| rgb8(texture.ambient).to_ne_bytes())
                .collect();
            (Vec::new(), pixels)
        } else {
            (texture, Vec::new())
        };
        Self {
            kind,
            width,
            height,
            strength: (f32::from(config.brightness) / 36.0).min(1.43),
            texture,
            still_background,
            columns: vec![[0.0; 4]; width],
            particles,
            mineral: (kind == Kind::Silicate).then(|| silicate::Mineral::new(width, height)),
        }
    }

    pub fn paint(&mut self, elapsed: Duration, bytes: &mut [u8]) {
        let time = elapsed.as_secs_f32();
        // The GL and software compositor both consume the same native-endian XRGB.
        let canvas = bytes.as_chunks_mut::<4>().0;
        match self.kind {
            Kind::IonVeil => self.veil(time, canvas),
            Kind::GlassTide => self.tide(time, canvas),
            Kind::Meridian => self.meridian(time, canvas),
            Kind::LanternDrift | Kind::Silicate => canvas.copy_from_slice(&self.still_background),
            _ => unreachable!(),
        }
        for particle in &self.particles {
            let drift = if self.kind == Kind::IonVeil {
                0.00015
            } else {
                0.0015
            };
            let speed = drift * (0.25 + particle.depth * 1.7);
            let x =
                (f64::from(particle.x) + elapsed.as_secs_f64() * f64::from(speed)).fract() as f32;
            let x = x.min(1.0 - f32::EPSILON);
            let y = (particle.y + 0.009 * (time * 0.28 + particle.x * 17.0).sin()).rem_euclid(1.0);
            let power = particle.light
                * (0.35 + particle.depth * 0.65)
                * (0.85 + 0.15 * (time * 0.7 + particle.y * 19.0).sin())
                * exposure(x, y)
                * (x.min(1.0 - x) * 35.0).min(1.0)
                * self.strength;
            let tint = if particle.warm && self.kind != Kind::IonVeil {
                [188.0, 115.0, 76.0]
            } else {
                [111.0, 142.0, 186.0]
            };
            let px = x * (self.width - 1) as f32;
            let py = y * (self.height - 1) as f32;
            let index = py as usize * self.width + px as usize;
            let fx = px.fract();
            let fy = py.fract();
            for (offset, opacity) in [
                (0, (1.0 - fx) * (1.0 - fy)),
                (1, fx * (1.0 - fy)),
                (self.width, (1.0 - fx) * fy),
                (self.width + 1, fx * fy),
            ] {
                if opacity > 0.0 {
                    let pixel = &mut canvas[index + offset];
                    let old = rgb(u32::from_ne_bytes(*pixel));
                    *pixel = rgb8(std::array::from_fn(|i| old[i] + tint[i] * power * opacity))
                        .to_ne_bytes();
                }
            }
        }
        if let Some(mineral) = &mut self.mineral {
            mineral.draw(canvas, time, self.strength);
        }
    }

    fn veil(&mut self, time: f32, canvas: &mut [[u8; 4]]) {
        for (i, column) in self.columns.iter_mut().enumerate() {
            let x = i as f32 / self.width as f32;
            let slow = time * 0.13;
            let curl = (x * 9.4 + slow * 0.48).sin();
            let seam = 0.72 - 0.40 * x + 0.103 * curl + 0.047 * (x * 16.0 - slow * 0.65).sin();
            let ray = (x * 153.0 + slow * 0.33 + 1.6 * (x * 29.0 - slow).sin()).sin();
            let curtain = 0.46 + 0.54 * satin((x - 0.64) * 1.7);
            *column = [
                seam,
                curtain * (0.76 + 0.18 * ray + 0.08 * (x * 79.0 + slow).sin()),
                0.48 - x * 0.29 - 0.085 * (x * 9.4 - slow * 0.82).cos(),
                curtain,
            ];
        }
        for (row, (pixels, textures)) in canvas
            .chunks_exact_mut(self.width)
            .zip(self.texture.chunks_exact(self.width))
            .enumerate()
        {
            let y = row as f32 / self.height as f32;
            for ((pixel, tx), &[seam, pleat, echo, curtain]) in
                pixels.iter_mut().zip(textures).zip(&self.columns)
            {
                let d = seam - y;
                let tail = satin(d * if d > 0.0 { 3.6 } else { 19.0 });
                let rim = satin(d * 25.0);
                let blue_air = satin((echo - y) * 5.0) * curtain;
                let a = (tail * 0.69 + rim * 0.31) * pleat * tx.vignette * self.strength;
                let b = blue_air * tx.vignette * self.strength;
                let [r, g, b0] = tx.ambient;
                *pixel = rgb8([
                    r + 36.0 * a + 18.0 * b,
                    g + 112.0 * a + 22.0 * b,
                    b0 + 79.0 * a + 52.0 * b,
                ])
                .to_ne_bytes();
            }
        }
    }

    fn tide(&mut self, time: f32, canvas: &mut [[u8; 4]]) {
        for (i, column) in self.columns.iter_mut().enumerate() {
            let x = i as f32 / self.width as f32;
            let slow = time * 0.17;
            let swell = (x * 7.9 - slow * 0.58).sin();
            let crossing = (x * 13.9 + slow * 0.49).sin();
            let lift = (x * 4.1 - slow * 0.38).cos();
            let crest = 0.63 - 0.24 * x + 0.123 * swell + 0.045 * crossing;
            *column = [
                crest,
                crest + 0.14 + 0.067 * (x * 7.8 + slow * 0.75).cos(),
                0.89 - 0.22 * x - 0.085 * swell + 0.092 * lift,
                0.69 + 0.23 * lift,
            ];
        }
        for (row, (pixels, textures)) in canvas
            .chunks_exact_mut(self.width)
            .zip(self.texture.chunks_exact(self.width))
            .enumerate()
        {
            let y = row as f32 / self.height as f32;
            for ((pixel, tx), &[crest, fold, bed, sheen]) in
                pixels.iter_mut().zip(textures).zip(&self.columns)
            {
                let d = y - crest;
                let light = satin(d * if d > 0.0 { 4.7 } else { 14.0 });
                let silver = (satin(d * 55.0) + 0.22 * satin((d - 0.028) * 42.0)) * sheen;
                let inner = satin((y - fold) * 14.0);
                let lower = satin((y - bed) * 9.0);
                let strength = self.strength * tx.vignette;
                let [r, g, b] = tx.ambient;
                *pixel = rgb8([
                    r + (21.0 * light + 57.0 * silver + 12.0 * inner + 18.0 * lower) * strength,
                    g + (43.0 * light + 61.0 * silver + 51.0 * inner + 23.0 * lower) * strength,
                    b + (73.0 * light + 55.0 * silver + 37.0 * inner + 45.0 * lower) * strength,
                ])
                .to_ne_bytes();
            }
        }
    }

    fn meridian(&mut self, time: f32, canvas: &mut [[u8; 4]]) {
        let t = time * 0.12;
        let pulse = t.sin();
        for (i, column) in self.columns.iter_mut().enumerate() {
            let x = i as f32 / self.width as f32 - 0.64;
            *column = [
                x,
                x * x * (1.0 + 0.1 * pulse),
                (x * 9.4 + t * 0.40).cos() * 0.039,
                satin(x * 1.45),
            ];
        }
        for (row, (pixels, textures)) in canvas
            .chunks_exact_mut(self.width)
            .zip(self.texture.chunks_exact(self.width))
            .enumerate()
        {
            let y = row as f32 / self.height as f32 - 0.57;
            let shear = y * (0.89 + 0.13 * pulse);
            let y2 = y * y * 1.68;
            let contour = (y * 14.0 - t * 0.67).sin() * 0.031;
            for ((pixel, tx), &[x, x2, twist, fade]) in
                pixels.iter_mut().zip(textures).zip(&self.columns)
            {
                let radius = (x2 + y2 + x * shear).max(0.0).sqrt();
                let curve =
                    radius * 17.0 + (twist + contour) * (2.0 + 13.0 * radius) - 0.22 * pulse;
                // The displacement at the center is bounded above -0.5.
                // A truncation after adding 0.5 is sufficient for the nearest ring.
                let tooth = curve - (curve + 0.5) as i32 as f32;
                let envelope = satin((radius - 0.31) * 2.5) * fade * tx.vignette * self.strength;
                let wire = satin(tooth * (5.0 + radius * 1.5)) * envelope;
                let emboss = satin((tooth - 0.20) * 2.5) * envelope;
                let warm = (0.51 + x * 0.54 - y * 0.83).clamp(0.0, 1.0);
                let [r, g, b] = tx.ambient;
                *pixel = rgb8(
                    [
                        r + wire * (23.0 + 81.0 * warm) + emboss * 12.0 * warm,
                        g + wire * (63.0 + 35.0 * warm) + emboss * 16.0,
                        b + wire * (77.0 - 24.0 * warm) + emboss * 22.0,
                    ]
                    .map(|c| c + tx.grain * 0.45),
                )
                .to_ne_bytes();
            }
        }
    }
}

/// Damage is expressed in source pixels. The one-pixel margin covers the
/// compositor's bilinear sampling at a changed tile's edges.
pub struct Damage {
    width: usize,
    height: usize,
    previous: Vec<u8>,
}

impl Damage {
    pub fn new(width: u32, height: u32) -> Self {
        Self {
            width: width as usize,
            height: height as usize,
            previous: Vec::new(),
        }
    }

    pub fn update(&mut self, canvas: &[u8], mut damage: impl FnMut(i32, i32, i32, i32)) -> bool {
        const TILE: usize = 16;
        let width = self.width;
        let height = self.height;
        if self.previous.is_empty() {
            self.previous.extend_from_slice(canvas);
            damage(0, 0, width as i32, height as i32);
            return true;
        }
        let mut changed = false;
        for top in (0..height).step_by(TILE) {
            let bottom = (top + TILE).min(height);
            let mut start = None;
            for left in (0..=width.next_multiple_of(TILE)).step_by(TILE) {
                let right = (left + TILE).min(width);
                let dirty = left < width
                    && (top..bottom).any(|y| {
                        let range = (y * width + left) * 4..(y * width + right) * 4;
                        self.previous[range.clone()] != canvas[range]
                    });
                if dirty {
                    start.get_or_insert(left);
                } else if let Some(first) = start.take() {
                    let x = first.saturating_sub(1);
                    let y = top.saturating_sub(1);
                    let w = (left + 1).min(width) - x;
                    let h = (bottom + 1).min(height) - y;
                    damage(x as i32, y as i32, w as i32, h as i32);
                    changed = true;
                }
            }
        }
        if changed {
            self.previous.copy_from_slice(canvas);
        }
        changed
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn damage_only_covers_changed_tiles_and_bilinear_neighbors() {
        let mut damage = Damage::new(72, 50);
        let mut canvas = vec![0; 72 * 50 * 4];
        let mut regions = Vec::new();
        let mut update = |damage: &mut Damage, canvas: &[u8]| {
            regions.clear();
            damage.update(canvas, |x, y, w, h| regions.push((x, y, w, h)));
            regions.clone()
        };
        assert_eq!(update(&mut damage, &canvas), [(0, 0, 72, 50)]);
        assert!(update(&mut damage, &canvas).is_empty());
        canvas[(43 * 72 + 33) * 4] = 128;
        canvas[(43 * 72 + 65) * 4] = 128;
        assert_eq!(
            update(&mut damage, &canvas),
            [(31, 31, 18, 18), (63, 31, 9, 18)]
        );
        assert!(update(&mut damage, &canvas).is_empty());
    }

    #[test]
    fn interpolation_keeps_anchors_and_blends_channels_independently() {
        let a = 0x00ff_0014_u32.to_ne_bytes();
        let b = 0x0000_f050_u32.to_ne_bytes();
        let c = 0x00ff_0032_u32.to_ne_bytes();
        let d = 0x0000_0014_u32.to_ne_bytes();
        let mut expanded = [0; 64];
        interpolate(&[a, b, c, d].concat(), &mut expanded, 2);
        let pixels: Vec<_> = expanded
            .as_chunks::<4>()
            .0
            .iter()
            .copied()
            .map(u32::from_ne_bytes)
            .collect();
        assert_eq!(
            pixels,
            [
                0xff0014, 0x7f7832, 0x00f050, 0x00f050, 0xff0023, 0x7f3c2a, 0x007832, 0x007832,
                0xff0032, 0x7f0023, 0x000014, 0x000014, 0xff0032, 0x7f0023, 0x000014, 0x000014,
            ]
        );
    }

    #[test]
    fn sizing_preserves_orientation_and_does_not_upscale_small_outputs() {
        assert_eq!(size(Kind::IonVeil, 1920, 1200), (384, 240));
        assert_eq!(size(Kind::Meridian, 1920, 1200), (480, 300));
        assert_eq!(size(Kind::Silicate, 900, 1600), (216, 384));
        assert_eq!(size(Kind::Meridian, 40, 30), (40, 30));
        assert_eq!(size(Kind::LanternDrift, 1, 2000), (1, 384));
    }

    #[test]
    fn every_live_scene_is_deterministic_and_moves_with_elapsed_time() {
        for kind in Kind::ALL.into_iter().filter(|kind| kind.is_live()) {
            let (width, height) = size(kind, 1920, 1200);
            let mut canvas = vec![0; (width * height * 4) as usize];
            let mut scene = Live::new(kind, width, height, &Config::default(), 421);
            let start = Duration::from_secs(2);
            scene.paint(start, &mut canvas);
            let initial = canvas.clone();
            scene.paint(start + Duration::from_secs(6), &mut canvas);
            assert!(initial != canvas, "{kind:?}");
            scene.paint(start, &mut canvas);
            assert!(initial == canvas, "{kind:?}");
            let mut tiny = Live::new(kind, 1, 1, &Config::default(), 1);
            tiny.paint(start, &mut [0; 4]);
        }
    }
}
