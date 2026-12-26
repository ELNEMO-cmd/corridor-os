use super::{Cell, FIRST_SHADE, Grid, Kind, engraving::tangent};

pub(super) fn draw(kind: Kind, grid: Grid, tick: u32, cells: &mut [Cell]) {
    let t = (tick % 120_000) as f32;
    for (index, cell) in cells.iter_mut().enumerate() {
        let star = (index as u32).wrapping_add(53).wrapping_mul(0x9e37_79b9);
        let star = (star ^ (star >> 16)).wrapping_mul(0x85eb_ca6b);
        if star & 127 == 0 {
            let blink = (t * 0.018 + (star >> 24) as f32).sin();
            *cell = Cell {
                glyph: b'.',
                hue: 186,
                level: (94.0 + 38.0 * blink) as u8 & 0xf0,
            };
        }
    }
    match kind {
        Kind::Eclipse => eclipse(grid, t, cells),
        Kind::Dunes => dunes(grid, t, cells),
        _ => unreachable!(),
    }
}

fn eclipse(grid: Grid, t: f32, cells: &mut [Cell]) {
    let cx = 0.59 + 0.022 * (t * 0.006).sin();
    let cy = 0.50 + 0.017 * (t * 0.007).sin();
    let aspect = grid.cols as f32 / grid.rows as f32;
    for (row, cells) in cells.chunks_exact_mut(grid.cols).enumerate() {
        let y = (row as f32 + 0.5) / grid.rows as f32 - cy;
        for (col, cell) in cells.iter_mut().enumerate() {
            let x = ((col as f32 + 0.5) / grid.cols as f32 - cx) * aspect;
            let r = (x * x + y * y).sqrt();
            if r < 0.215 {
                *cell = Cell::default();
                continue;
            }
            if r > 0.44 {
                continue;
            }
            let angle = y.atan2(x);
            let corona = (1.0 + (angle * 7.0 + t * 0.016 + (angle * 3.0).sin()).cos()) * 0.5;
            let filament = (1.0 + (angle * 25.0 - t * 0.029).sin()) * 0.5;
            let ray =
                (0.45 + corona * 0.49 + filament * 0.12) * (0.63 + 0.37 * (angle + 1.8).cos());
            let d = r - 0.218;
            let edge = (1.0 - d.abs() * 67.0).max(0.0);
            let tail = (1.0 - d / (0.055 + ray * 0.18)).max(0.0).powi(3);
            let level = (edge * 207.0 + tail * (60.0 + ray * 120.0)) as u8;
            let glyph = if edge > 0.34 {
                tangent(-x / (y.abs() + 0.001) * y.signum())
            } else if level > 117 {
                b':'
            } else if level > 55 {
                b'.'
            } else if level > 21 {
                FIRST_SHADE
            } else {
                continue;
            };
            *cell = Cell {
                glyph,
                hue: (24.0 + 128.0 * d + 46.0 * (angle - 0.8).cos().max(0.0)) as u8 & 0xf8,
                level: level & 0xf8,
            };
        }
    }
}

fn dunes(grid: Grid, t: f32, cells: &mut [Cell]) {
    let layers = [
        (0.46, 169, 0.09, 0.15, 0.0025),
        (0.62, 115, 0.12, 0.43, 0.0030),
        (0.76, 63, 0.15, 0.63, 0.0040),
        (0.91, 20, 0.16, 0.86, 0.0045),
    ];
    for x in 0..grid.cols {
        let u = (x as f32 + 0.5) / grid.cols as f32;
        let mut occlusion = grid.rows;
        for (height, hue, amp, peak, speed) in layers.into_iter().rev() {
            let phase = (u - peak) * 7.1 + t * speed;
            let crest = height - amp * (0.66 * phase.cos() + 0.28 * (phase * 1.7 + 0.9).cos())
                + 0.068 * (0.5 - u);
            let ridge = (crest * grid.rows as f32).ceil() as usize;
            let slope = (amp * (4.68 * phase.sin() + 3.38 * (phase * 1.7 + 0.9).sin()) - 0.068)
                * grid.rows as f32
                / grid.cols as f32;
            let flank = (0.60 - 0.45 * phase.sin()).clamp(0.17, 1.0);
            for y in ridge..occlusion {
                let depth = (y as f32 + 0.5) / grid.rows as f32 - crest;
                let rake = depth * (17.0 + flank * 23.0) + phase * 0.11;
                let stripe = (1.0 - (rake - rake.round()).abs() * 4.1).max(0.0);
                let falloff = (1.0 - depth * 3.3).max(0.0);
                let level = (54.0 + stripe * 101.0 + flank * 70.0) * falloff;
                let glyph = if y == ridge {
                    tangent(slope)
                } else if stripe > 0.56 && level > 64.0 {
                    tangent(slope - 0.14)
                } else if level > 98.0 {
                    b':'
                } else {
                    FIRST_SHADE
                };
                cells[y * grid.cols + x] = Cell {
                    glyph,
                    hue,
                    level: (if y == ridge {
                        140.0 + flank * 110.0
                    } else {
                        level
                    }) as u8
                        & 0xf8,
                };
            }
            occlusion = occlusion.min(ridge);
        }
    }
}
