use super::{Cell, FIRST_SHADE, Grid, Kind, gradient};

pub(super) fn draw(kind: Kind, grid: Grid, tick: u32, cells: &mut [Cell]) {
    if grid.cols == 0 || grid.rows == 0 {
        return;
    }
    match kind {
        Kind::Plasma => plasma(&grid, tick, cells),
        Kind::Synthwave => synthwave(&grid, tick, cells),
        Kind::Lava => lava(&grid, tick, cells),
        Kind::Dna => dna(&grid, tick, cells),
        _ => unreachable!(),
    }
}

// One full turn is 1024 units. A parabolic approximation avoids per-cell trig.
pub(super) fn wave(phase: i32) -> i32 {
    let half = phase & 511;
    let amplitude = (half * (512 - half)) >> 9;
    if phase & 512 == 0 {
        amplitude
    } else {
        -amplitude
    }
}

// A wide electric field with two narrow filaments woven through its falloff.
fn plasma(grid: &Grid, tick: u32, cells: &mut [Cell]) {
    let t = (tick & 1023) as i32;
    for x in 0..grid.cols {
        let u = (x * 1024 / grid.cols) as i32;
        let spine = |u| 710 - u * 2 / 5 + wave(2 * u + 2 * t) + wave(3 * u - 3 * t) / 4;
        let center = spine(u);
        let slope = spine(u + 9) - spine(u - 9);
        let direction = super::engraving::tangent(slope as f32 / 15.0);
        let split = 30 + wave(2 * u - 2 * t) / 3;
        let envelope = 128 - (u - 590).abs() / 7;
        for (y, row) in cells.chunks_exact_mut(grid.cols).enumerate() {
            let v = (y * 1024 / grid.rows) as i32;
            let distance = v - center;
            let field = (125 - distance.abs()).max(0);
            let edge = (35 - (distance - split).abs()).max(0);
            let return_arc = (24 - (distance + split + 30).abs()).max(0);
            let level = ((field + edge * 3 + return_arc * 3) * envelope / 100).clamp(0, 255) as u8;
            let hue = (82 + distance / 2 + (u - 500) / 9).clamp(0, 220) as u8;
            row[x] = if edge > 21 || return_arc > 17 {
                Cell {
                    glyph: direction,
                    hue,
                    level: level & 0xf8,
                }
            } else {
                gradient(hue, level)
            };
        }
    }
}

// StaticFX GridWave: a reciprocally projected plane with scrolling horizontal lines.
fn synthwave(grid: &Grid, tick: u32, cells: &mut [Cell]) {
    let horizon = grid.rows * 57 / 100;
    let radius = (grid.rows / 5).min(grid.cols / 4) as i32;
    let sun_y = horizon as i32 - radius * 4 / 5;
    let center = grid.cols as i32 * 57 / 100;
    let t = (tick & 1023) as i32;
    for (y, row) in cells.chunks_exact_mut(grid.cols).enumerate() {
        if y < horizon {
            let dy = y as i32 - sun_y;
            if dy.abs() > radius || (dy > 0 && (dy / 2) % 3 == 2) {
                continue;
            }
            let half = (radius * radius - dy * dy).isqrt();
            for x in -half..=half {
                row[(center + x) as usize] = Cell {
                    glyph: if dy < -radius / 3 {
                        b'+'
                    } else if dy < radius / 3 {
                        b':'
                    } else {
                        b'='
                    },
                    hue: (72 + dy * 50 / radius.max(1)) as u8 & 0xf8,
                    level: (199 - dy * 32 / radius.max(1)) as u8,
                };
            }
            continue;
        }
        let depth = ((y - horizon + 1) * 1024 / (grid.rows - horizon)).max(32) as i32;
        let inverse = 1_048_576 / depth;
        let bend = wave(inverse + t * 3) / 3;
        let crossbar = ((inverse * 2 + t * 16) & 1023) < 135;
        let level = (39 + depth / 7) as u8 & 0xf8;
        for (x, cell) in row.iter_mut().enumerate() {
            let offset = (x as i32 - center) * 4096 / grid.cols as i32;
            let across = ((offset + bend) * 3 * inverse / 1024) & 1023;
            let rail = !(65..=959).contains(&across);
            if crossbar || rail {
                let glyph = match (crossbar, rail) {
                    (true, true) => b'+',
                    (true, false) => b'-',
                    _ if offset < 0 => b'/',
                    _ => b'\\',
                };
                *cell = Cell {
                    glyph,
                    hue: 176,
                    level,
                };
            } else if depth < 230 && (x + y * 3) % 17 < 2 {
                *cell = Cell {
                    glyph: FIRST_SHADE,
                    hue: 176,
                    level: 82,
                };
            }
        }
    }
}

// StaticFX LavaLamp: oscillating metaballs with inverse-square influence and a softened edge.
fn lava(grid: &Grid, tick: u32, cells: &mut [Cell]) {
    let t = (tick & 1023) as i32;
    let blobs: [(i32, i32, i32); 5] = std::array::from_fn(|i| {
        let i = i as i32;
        let radius = [87, 67, 45, 54, 30][i as usize];
        (
            290 - i * 96 + wave(t * (1 + i % 2) + i * 271) * 2,
            345 - i * 177 + wave(t * (2 + i % 2) + i * 315) / 2,
            radius * radius * 256,
        )
    });
    let aspect = (grid.cols as f32 / grid.rows as f32).clamp(0.5, 3.0);
    let width = (1024.0 * aspect) as i32;
    for (y, row) in cells.chunks_exact_mut(grid.cols).enumerate() {
        let py = (y * 1024 / grid.rows) as i32 - 512;
        let row_terms = blobs.map(|(x, y, strength)| (x, py - y, strength));
        for (x, cell) in row.iter_mut().enumerate() {
            let px = x as i32 * width / grid.cols as i32 - width * 38 / 100;
            let (mut field, mut dx, mut dy) = (0, 0, 0);
            for (bx, by, strength) in row_terms {
                let xx = px - bx;
                let denominator = xx * xx + by * by + 1100;
                let influence = strength / denominator;
                field += influence;
                dx += influence * xx;
                dy += influence * by;
            }
            if field < 84 {
                continue;
            }
            let shell = (field - 84) % 46;
            let rim = shell < 17 && field < 364;
            let level = ((field - 64) / 2 + if rim { 67 } else { 0 }).min(248) as u8;
            let hue = (172 - field / 3 + py / 13).clamp(0, 212) as u8;
            let slope = -dx as f32 / (dy.abs() as f32 + 100.0) * (dy as f32).signum();
            let glyph = if rim {
                super::engraving::tangent(slope)
            } else if field > 300 && (x ^ y) % 5 == 0 {
                b'+'
            } else {
                FIRST_SHADE + level / 64
            };
            *cell = Cell {
                glyph,
                hue,
                level: level & 0xf8,
            };
        }
    }
}

// ascii-splash DNAPattern: rotate opposed strands in depth and connect labeled base pairs.
fn dna(grid: &Grid, tick: u32, cells: &mut [Cell]) {
    let radius = (grid.cols as f32 * 0.23).min(grid.rows as f32 * 0.32);
    let center = grid.cols as f32 * 0.57;
    let t = (tick & 1023) as i32;
    let spacing = (grid.rows / 23).max(2);
    for y in 0..grid.rows {
        let v = y as f32 / grid.rows as f32;
        let phase = (v * 1960.0) as i32 + t * 3;
        let x = wave(phase) as f32 * radius / 128.0;
        let z = wave(phase + 256) as f32 / 128.0;
        let axis = center + (v - 0.5) * radius * 1.53;
        let first = axis + x / (1.0 - z * 0.22);
        let second = axis - x / (1.0 + z * 0.22);
        let base_pair = y.is_multiple_of(spacing);
        let ends = if base_pair {
            let left = first.min(second).ceil() as i32;
            let right = first.max(second).floor() as i32;
            for x in left + 1..right {
                let center_fade = (x - left).min(right - x);
                let glyph = if center_fade % 6 == 2 { b':' } else { b'-' };
                grid.put(
                    cells,
                    x,
                    y as i32,
                    glyph,
                    114,
                    (133 - center_fade * 4).max(46) as u8,
                );
            }
            [(b'A', b'T'), (b'G', b'C'), (b'T', b'A'), (b'C', b'G')][y / spacing % 4]
        } else {
            let direction = |slope: f32| {
                if slope.abs() < 0.27 {
                    b'|'
                } else if slope > 0.0 {
                    b'\\'
                } else {
                    b'/'
                }
            };
            (direction(z + 0.23), direction(-z + 0.23))
        };
        let fade = (v * 7.0).min((1.0 - v) * 7.0).clamp(0.05, 1.0);
        let strands = [
            (first, ends.0, 25, 173.0 + z * 66.0),
            (second, ends.1, 206, 173.0 - z * 66.0),
        ];
        let order = if z < 0.0 { [0, 1] } else { [1, 0] };
        for i in order {
            let (x, glyph, hue, level) = strands[i];
            grid.fade_point(
                cells,
                x,
                y as f32,
                Cell {
                    glyph,
                    hue,
                    level: (level * fade) as u8,
                },
            );
        }
    }
}
