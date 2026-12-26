//! A three-lobed knot, sampled into a character grid with a depth test.
use super::{rgb, rgb8};

const AROUND: usize = 288;
const ACROSS: usize = 24;
const CELL_W: usize = 4;
const CELL_H: usize = 6;

#[derive(Clone, Copy)]
struct Sample {
    depth: f32,
    light: f32,
    tangent: f32,
    rib: bool,
}

const EMPTY: Sample = Sample {
    depth: f32::NEG_INFINITY,
    light: 0.0,
    tangent: 0.0,
    rib: false,
};

// Original 3×5 marks. The direction glyphs trace the flutes on the knot.
const DOT: [u8; 5] = [0, 0, 0, 0, 2];
const COLON: [u8; 5] = [0, 2, 0, 2, 0];
const DASH: [u8; 5] = [0, 0, 7, 0, 0];
const SLASH: [u8; 5] = [4, 4, 2, 1, 1];
const BACKSLASH: [u8; 5] = [1, 1, 2, 4, 4];
const STEM: [u8; 5] = [2; 5];
const PLUS: [u8; 5] = [0, 2, 7, 2, 0];
const HASH: [u8; 5] = [5, 7, 5, 7, 5];

struct Vertex {
    position: [f32; 3],
    normal: [f32; 3],
    rib: bool,
}

pub struct Mineral {
    width: usize,
    height: usize,
    columns: usize,
    rows: usize,
    depth: Vec<Sample>,
    mesh: Vec<([f32; 3], [Vertex; ACROSS])>,
}

impl Mineral {
    pub fn new(width: usize, height: usize) -> Self {
        let columns = width / CELL_W;
        let rows = height / CELL_H;
        let circle = |i, n| i as f32 * std::f32::consts::TAU / n as f32;
        let mesh = (0..AROUND)
            .map(|i| {
                let t = circle(i, AROUND);
                let (s, c) = (2.0 * t).sin_cos();
                let (rise, bulge) = (3.0 * t).sin_cos();
                let radius = 0.252 + 0.078 * bulge;
                let tangent = [
                    -2.0 * radius * s - 0.234 * rise * c,
                    2.0 * radius * c - 0.234 * rise * s,
                    0.351 * bulge,
                ];
                // Use the radial vector and the tangent to build a section
                // frame. The cross product is perpendicular to both.
                let binormal = [
                    -s * tangent[2],
                    c * tangent[2],
                    s * tangent[0] - c * tangent[1],
                ];
                let length = binormal.iter().map(|n| n * n).sum::<f32>().sqrt();
                let binormal = binormal.map(|n| n / length);
                let section = std::array::from_fn(|j| {
                    let a = circle(j, ACROSS) + t;
                    let (u, v) = a.sin_cos();
                    let normal = [
                        v * c + u * binormal[0],
                        v * s + u * binormal[1],
                        u * binormal[2],
                    ];
                    let flute = (a * 6.0 - t * 9.0).cos();
                    let width = 0.055 + 0.008 * bulge + 0.004 * flute;
                    let center = [radius * c, radius * s * 0.92, rise * 0.117];
                    Vertex {
                        position: std::array::from_fn(|axis| center[axis] + normal[axis] * width),
                        normal,
                        rib: flute > 0.37,
                    }
                });
                (tangent, section)
            })
            .collect();
        Self {
            width,
            height,
            columns,
            rows,
            depth: vec![EMPTY; columns * rows],
            mesh,
        }
    }

    pub fn draw(&mut self, canvas: &mut [[u8; 4]], time: f32, strength: f32) {
        self.depth.fill(EMPTY);
        let (spin_s, spin_c) = (0.32 + time * 0.07).sin_cos();
        let (tilt_s, tilt_c) = (0.50 + 0.24 * (time * 0.12).sin()).sin_cos();
        let (roll_s, roll_c) = (-0.33 + 0.13 * (time * 0.10).sin()).sin_cos();
        let radius = self.width.min(self.height) as f32 * 0.97;
        let (cx, cy) = (self.width as f32 * 0.55, self.height as f32 * 0.53);
        let turn = |[x, y, z]: [f32; 3]| {
            let x1 = x * spin_c - y * spin_s;
            let y1 = x * spin_s + y * spin_c;
            let y2 = y1 * tilt_c - z * tilt_s;
            let z2 = y1 * tilt_s + z * tilt_c;
            (x1 * roll_c - y2 * roll_s, x1 * roll_s + y2 * roll_c, z2)
        };

        for (direction, section) in &self.mesh {
            let (tx, ty, _) = turn(*direction);
            let tangent = ty / (tx.abs() + 0.025) * tx.signum();
            for vertex in section {
                let (x, y, z) = turn(vertex.position);
                let perspective = radius / (1.0 - z * 0.71);
                let col = ((cx + x * perspective) / CELL_W as f32).floor() as usize;
                let row = ((cy + y * perspective) / CELL_H as f32).floor() as usize;
                if col >= self.columns || row >= self.rows {
                    continue;
                }
                let cell = &mut self.depth[row * self.columns + col];
                if z <= cell.depth {
                    continue;
                }
                let (nx, ny, nz) = turn(vertex.normal);
                let diffuse = (-0.44 * nx - 0.60 * ny + 0.67 * nz).max(0.0);
                let edge = (1.0 - nz.abs()).powi(3);
                let fog = (z + 0.43).clamp(0.12, 0.88);
                *cell = Sample {
                    depth: z,
                    light: (0.16 + diffuse * 0.66 + edge * 0.31) * (0.67 + fog * 0.66),
                    tangent,
                    rib: vertex.rib,
                };
            }
        }

        for (i, sample) in self.depth.iter().enumerate() {
            if sample.depth == f32::NEG_INFINITY {
                continue;
            }
            let col = i % self.columns;
            let row = i / self.columns;
            let light = sample.light;
            // Keep the dither anchored to the grid. It breaks up tone bands
            // without making glyph selection flicker independently of the shape.
            let tone = light + (((col ^ row) & 1) as f32 - 0.5) * 0.12;
            let glyph = if sample.rib && tone > 0.28 {
                match sample.tangent {
                    t if t < -2.0 || t > 2.0 => STEM,
                    t if t < -0.28 => SLASH,
                    t if t > 0.28 => BACKSLASH,
                    _ => DASH,
                }
            } else if tone > 0.82 {
                HASH
            } else if tone > 0.62 {
                PLUS
            } else if tone > 0.36 {
                COLON
            } else {
                DOT
            };
            let z = (sample.depth + 0.36).clamp(0.0, 0.76);
            let tint = [96.0 + z * 113.0, 110.0 + z * 134.0, 169.0 + z * 120.0];
            for gy in 0..CELL_H {
                let bits = glyph.get(gy).copied().unwrap_or(0);
                for gx in 0..CELL_W {
                    let opacity = if bits & (1 << gx) == 0 { 0.075 } else { 0.94 };
                    let index = (row * CELL_H + gy) * self.width + col * CELL_W + gx;
                    let pixel = &mut canvas[index];
                    let bg = rgb(u32::from_ne_bytes(*pixel));
                    *pixel = rgb8(std::array::from_fn(|c| {
                        bg[c] + tint[c] * light * opacity * strength
                    }))
                    .to_ne_bytes();
                }
            }
        }
    }
}
