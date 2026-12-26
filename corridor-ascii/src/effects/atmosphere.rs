use super::{Cell, FIRST_SHADE, Grid, Kind, engraving::tangent};

const INK: &[u8] = b".,:;il+*";
const RAIN: &[u8] = b"01/\\:;+=<>";

pub(super) struct Scene {
    kind: Kind,
    grain: Vec<u8>,
    seed: u32,
}

impl Scene {
    pub(super) fn new(kind: Kind, grid: Grid, seed: u32) -> Option<Self> {
        matches!(
            kind,
            Kind::Aurora
                | Kind::Nebula
                | Kind::GlyphRain
                | Kind::Isobars
                | Kind::Tideline
                | Kind::Orbit
        )
        .then(|| Self {
            kind,
            grain: (0..grid.cols * grid.rows)
                .map(|index| (hash(seed.wrapping_add(index as u32)) >> 24) as u8)
                .collect(),
            seed,
        })
    }

    pub(super) fn draw(&self, grid: Grid, tick: u32, cells: &mut [Cell]) {
        let t = tick as f32;
        match self.kind {
            Kind::Aurora => self.aurora(grid, t, cells),
            Kind::Nebula => self.nebula(grid, t, cells),
            Kind::GlyphRain => self.rain(grid, t, cells),
            Kind::Isobars => self.isobars(grid, t, cells),
            Kind::Tideline => self.tideline(grid, t, cells),
            Kind::Orbit => self.orbit(grid, t, cells),
            _ => unreachable!(),
        }
    }

    fn aurora(&self, grid: Grid, t: f32, cells: &mut [Cell]) {
        for x in 0..grid.cols {
            let u = (x as f32 + 0.5) / grid.cols as f32;
            let turn = u * 7.7 - t * 0.006;
            let fold = (u * 15.0 + t * 0.009).sin();
            let front = 0.75 - 0.45 * u + 0.14 * turn.sin() + 0.04 * fold;
            let rear = 0.55 - 0.29 * u + 0.10 * (turn + 1.8).cos();
            let fibers = (u * 153.0 + fold * 3.3 - t * 0.023).cos();
            let filament = 0.75 + fibers * 0.25;
            let light = 0.55 + 0.45 * soft((u - 0.57) * 2.2);
            let slope = (-0.45 + 1.078 * turn.cos() + 0.60 * (u * 15.0 + t * 0.009).cos())
                * grid.rows as f32
                / grid.cols as f32;
            for y in 0..grid.rows {
                let v = (y as f32 + 0.5) / grid.rows as f32;
                let index = y * grid.cols + x;
                let grain = self.grain[index];
                let d = v - front;
                let curtain = 181.0 * soft(d * if d < 0.0 { 4.7 } else { 23.0 }) * filament;
                let hem = 105.0 * soft(d * 33.0);
                let back = 116.0 * soft((v - rear) * 9.0) * (1.0 - u * 0.37);
                let level = (curtain + hem + back * 0.76) * light;
                let hue = ((120.0 + 80.0 * soft(d * 11.0)) * (curtain + hem) + 35.0 * back)
                    / (curtain + hem + back).max(1.0);
                let mut cell = ink(hue as u8, level, grain);
                if hem > 61.0 && cell.level > 98 {
                    cell.glyph = tangent(slope);
                } else if d < 0.0 && filament > 0.88 && level > 93.0 {
                    cell.glyph = b':';
                } else if level < 20.0 && grain > 253 {
                    cell = Cell {
                        glyph: b'.',
                        hue: 26,
                        level: 134,
                    };
                }
                cells[index] = cell;
            }
        }
    }

    fn nebula(&self, grid: Grid, t: f32, cells: &mut [Cell]) {
        for (y, row) in cells.chunks_exact_mut(grid.cols).enumerate() {
            let v = (y as f32 + 0.5) / grid.rows as f32 - 0.54;
            for (x, cell) in row.iter_mut().enumerate() {
                let u = ((x as f32 + 0.5) / grid.cols as f32 - 0.60) * 1.57;
                let rx = u * 0.88 - v * 0.47;
                let ry = u * 0.47 + v * 0.88;
                let d = (rx * rx + 5.7 * ry * ry).sqrt();
                let angle = (2.05 * ry).atan2(rx);
                let twist = angle * 2.0 + d * 13.0 - t * 0.009;
                let bands = (0.50 + 0.50 * twist.sin()).powi(3);
                let plasma = soft((d - 0.27) * 2.16);
                let lane = soft((ry + 0.032 * (rx * 16.0).sin()) * 31.0) * soft(rx * 2.5);
                let core = 108.0 * soft(d * 3.1);
                let grain = self.grain[y * grid.cols + x];
                let tributary = bands * 143.0 * plasma * (1.0 + rx * 0.42);
                let level = (19.0 * plasma + core + tributary) * (1.0 - lane * 0.85);
                let hue = (105.0 + 65.0 * ((twist * 0.5).sin()) + 73.0 * soft(d * 3.6)) as u8;
                *cell = if (grain > 250 && lane < 0.44) || (grain > 246 && level > 100.0) {
                    Cell {
                        glyph: if grain > 253 { b'+' } else { b'.' },
                        hue: 182,
                        level: if grain > 253 { 192 } else { 134 },
                    }
                } else {
                    ink(hue, level, grain)
                };
            }
        }
    }

    fn isobars(&self, grid: Grid, t: f32, cells: &mut [Cell]) {
        let summit = 0.68 + 0.09 * (t * 0.004).sin();
        for (y, row) in cells.chunks_exact_mut(grid.cols).enumerate() {
            let v = (y as f32 + 0.5) / grid.rows as f32;
            let valley = 0.09 * (v * 8.0 - t * 0.008).cos();
            for (x, cell) in row.iter_mut().enumerate() {
                let u = (x as f32 + 0.5) / grid.cols as f32;
                let rise = (u - summit + valley) * 1.65;
                let fall = (v - 0.55 + (u * 9.0 + t * 0.006).sin() * 0.09) * 1.12;
                let altitude = (rise * rise + fall * fall).sqrt() * 14.0 - t * 0.006;
                let contour = altitude - altitude.round();
                let envelope = soft(rise * 1.0) * soft(fall * 1.2);
                let ridge = 165.0 * soft(contour * 5.2);
                let major = if (altitude.round() as i32).rem_euclid(4) == 0 {
                    44.0
                } else {
                    0.0
                };
                let hue = 92.0 + 26.0 * (v - u).clamp(-1.0, 1.0);
                let grain = self.grain[y * grid.cols + x];
                *cell = glow(
                    hue as u8,
                    envelope * (24.0 + ridge + major * soft(contour * 3.2)),
                    grain,
                );
                if (y % 12 == 0) && (x % 18 == 0) && cell.level < 48 {
                    *cell = Cell {
                        glyph: b'+',
                        hue: 76,
                        level: 50,
                    };
                }
            }
        }
    }

    fn tideline(&self, grid: Grid, t: f32, cells: &mut [Cell]) {
        let swell = 0.06 * (t * 0.006).sin();
        for x in 0..grid.cols {
            let u = (x as f32 + 0.5) / grid.cols as f32;
            let shelf = 0.84 - 0.36 * u + swell + 0.09 * (u * 6.7 - t * 0.009).sin();
            let fold = (u * 14.0 - t * 0.011).cos();
            let reflection = soft((u - 0.62 - 0.14 * (t * 0.004).sin()) * 1.9);
            for y in 0..grid.rows {
                let v = (y as f32 + 0.5) / grid.rows as f32;
                let distance = v - shelf;
                let surf = soft((distance + 0.02 * fold) * 24.0);
                let tide = (distance * 65.0 + fold * 1.28 - t * 0.038).cos();
                let water = soft((distance - 0.08) * 5.0) * tide.max(0.0);
                let foam = surf * (68.0 + reflection * 112.0);
                let glowbed = 41.0 * reflection * soft((distance - 0.15) * 3.2);
                let level = foam + water * (78.0 + reflection * 47.0) + glowbed;
                let hue = (82.0 + 59.0 * surf - 12.0 * reflection) as u8;
                let index = y * grid.cols + x;
                cells[index] = glow(hue, level, self.grain[index]);
            }
        }
    }

    fn orbit(&self, grid: Grid, t: f32, cells: &mut [Cell]) {
        let ratio = grid.cols as f32 / grid.rows as f32;
        let center_x = 0.66 + 0.045 * (t * 0.005).sin();
        let center_y = 0.52 + 0.030 * (t * 0.004).cos();
        let tilt = 0.49;
        let (sin, cos) = (-0.32f32).sin_cos();
        let satellites = [0.18, 0.33, 0.50].map(|r| {
            let (y, x) = (t * 0.010 * (1.0 - r) + 13.0 * r).sin_cos();
            (r * x, r * y * tilt)
        });
        for (y, row) in cells.chunks_exact_mut(grid.cols).enumerate() {
            let v = (y as f32 + 0.5) / grid.rows as f32 - center_y;
            for (x, cell) in row.iter_mut().enumerate() {
                let u = ((x as f32 + 0.5) / grid.cols as f32 - center_x) * ratio;
                let rx = cos * u - sin * v;
                let ry = sin * u + cos * v;
                let r = (rx * rx + (ry / tilt).powi(2)).sqrt();
                let envelope = soft(r * 1.45);
                let ring = [0.18f32, 0.33, 0.50, 0.59]
                    .into_iter()
                    .map(|band| soft((r - band) * 54.0))
                    .sum::<f32>();
                let glint = satellites
                    .iter()
                    .map(|(x, y)| soft(((rx - x).powi(2) + (ry - y).powi(2)).sqrt() * 49.0))
                    .fold(0.0f32, f32::max);
                let grain = self.grain[y * grid.cols + x];
                let level = envelope * (38.0 + 184.0 * ring) * (1.0 - rx * 0.5) + glint * 220.0;
                let level = level + 38.0 * soft(r * 14.0);
                *cell = if glint > 0.50 {
                    Cell {
                        glyph: b'+',
                        hue: 169,
                        level: 247,
                    }
                } else if level < 30.0 && grain > 253 {
                    Cell {
                        glyph: b'.',
                        hue: 74,
                        level: 63,
                    }
                } else {
                    glow((54.0 + (rx * 90.0).clamp(-43.0, 72.0)) as u8, level, grain)
                };
            }
        }
    }

    fn rain(&self, grid: Grid, t: f32, cells: &mut [Cell]) {
        let light_x = 0.50 + 0.28 * (t * 0.0032).sin();
        for depth in 0..3 {
            let spacing = 3 + depth * 3;
            let tail = (grid.rows as f32 * (0.17 + depth as f32 * 0.066)).max(3.0);
            let period = grid.rows as f32 + tail + grid.rows as f32 * 0.33;
            for column in (0..grid.cols).step_by(spacing) {
                let lane = hash(self.seed ^ (column as u32 * 101 + depth as u32 * 7919));
                let x = column + lane as usize % spacing;
                if x >= grid.cols {
                    continue;
                }
                let speed = (0.027 + depth as f32 * 0.038) * grid.rows as f32 / 75.0;
                let phase = (lane >> 16) as f32 / 65536.0;
                let head = (phase * period + t * speed).rem_euclid(period);
                let u = (x as f32 + 0.5) / grid.cols as f32;
                let light = soft((u - light_x) * 2.7);
                let first = (head - tail).ceil().max(0.0) as usize;
                let last = (head as usize + 1).min(grid.rows);
                for y in first..last {
                    let distance = head - y as f32;
                    let fade = (1.0 - distance / tail).powi(2);
                    let headlight = 75.0 * soft(distance * 0.84);
                    let level = fade * (67.0 + depth as f32 * 46.0 + light * 91.0) + headlight;
                    let hue = 62 + depth as u8 * 30 + (light * 13.0) as u8;
                    let index = y * grid.cols + x;
                    let grain = self.grain[index];
                    let mut cell = ink(hue, level, grain);
                    if level > 95.0 && depth > 0 {
                        cell.glyph =
                            RAIN[(usize::from(grain) + lane as usize % RAIN.len()) % RAIN.len()];
                    }
                    if cell.level > cells[index].level {
                        cells[index] = cell;
                    }
                }
            }
        }
    }
}

fn soft(distance: f32) -> f32 {
    let edge = (1.0 - distance * distance).max(0.0);
    edge * edge
}

fn glow(hue: u8, level: f32, grain: u8) -> Cell {
    // Stable spatial dithering breaks up contour bands without frame-to-frame speckle.
    let level = (level + f32::from(grain & 15) - 7.0) as u8;
    let glyph = match level {
        0..=15 => return Cell::default(),
        16..=39 => b'.',
        40..=95 => FIRST_SHADE,
        96..=143 => FIRST_SHADE + 1,
        144..=191 => FIRST_SHADE + 2,
        _ if grain & 3 == 0 => INK[usize::from(grain >> 5)],
        _ => FIRST_SHADE + 3,
    };
    Cell {
        glyph,
        hue: hue & 0xf8,
        level: level & 0xf0,
    }
}

fn ink(hue: u8, level: f32, grain: u8) -> Cell {
    let level = (level + f32::from(grain & 15) - 7.0) as u8;
    let glyph = match level {
        0..=23 => return Cell::default(),
        24..=53 => FIRST_SHADE,
        54..=89 => b'.',
        90..=124 => FIRST_SHADE + 1,
        125..=157 => b':',
        158..=186 => FIRST_SHADE + 2,
        187..=217 => b'+',
        _ => b'*',
    };
    Cell {
        glyph,
        hue: hue & 0xf8,
        level: level & 0xf8,
    }
}

fn hash(mut value: u32) -> u32 {
    value = (value ^ (value >> 16)).wrapping_mul(0x7feb_352d);
    value = (value ^ (value >> 15)).wrapping_mul(0x846c_a68b);
    value ^ (value >> 16)
}
