use crate::{
    config::Config,
    effects::{Cell, Effect, FIRST_SHADE, Grid, Kind, engraving::Grade},
};
use font8x8::legacy::BASIC_LEGACY;

// Stipple density grows from 1/8 to 1/2, in the same 8×8 tile as the text glyphs.
const SHADE_GLYPHS: [[u8; 8]; 4] = [
    [0x11, 0, 0x44, 0, 0x11, 0, 0x44, 0],
    [0x55, 0, 0x55, 0, 0x55, 0, 0x55, 0],
    [0x55, 0x22, 0x55, 0x88, 0x55, 0x22, 0x55, 0x88],
    [0x55, 0xaa, 0x55, 0xaa, 0x55, 0xaa, 0x55, 0xaa],
];

#[derive(Clone, Copy, Default, PartialEq, Eq)]
struct PixelCell {
    glyph: u8,
    color: [u8; 4],
    bloom: [u8; 4],
}

struct Backdrop {
    pixel: [u8; 4],
    exposure: u16,
}

pub struct Renderer {
    width: u32,
    height: u32,
    cell: u32,
    grid: Grid,
    glyph_edges: [u32; 9],
    ink: Option<Ink>,
    effect: Effect,
    colors: Box<[[u8; 4]]>,
    background: [u8; 4],
    backdrop: Vec<Backdrop>,
    raw: Vec<Cell>,
    current: Vec<PixelCell>,
    presented: Vec<PixelCell>,
    buffers: [Vec<PixelCell>; 2],
    initialized: [bool; 2],
    has_presented: bool,
}

fn pixel([r, g, b]: [u8; 3]) -> [u8; 4] {
    ((u32::from(r) << 16) | (u32::from(g) << 8) | u32::from(b)).to_ne_bytes()
}

impl Renderer {
    pub fn new(width: u32, height: u32, cell: u32, config: &Config, kind: Kind, seed: u32) -> Self {
        let grid = Grid {
            cols: width.div_ceil(cell) as usize,
            rows: height.div_ceil(cell) as usize,
        };
        let area = grid.rows * grid.cols;
        let grade = kind.is_ascii().then(|| Grade::for_scene(kind));
        let background = config.theme.background();
        let colors = (0..=u8::MAX)
            .flat_map(|hue| {
                let accent = grade.as_ref().map_or_else(
                    || config.theme.accent(hue),
                    |grade| grade.pigment(config.theme, hue),
                );
                let brightness = if grade.is_some() {
                    u32::from(config.brightness) * 2
                } else {
                    u32::from(config.brightness)
                }
                .min(100);
                (0..=u8::MAX).map(move |level| {
                    let strength = i32::from(level) * brightness as i32;
                    pixel(std::array::from_fn(|c| {
                        let bg = i32::from(background[c]);
                        (bg + (i32::from(accent[c]) - bg) * strength / 25_500) as u8
                    }))
                })
            })
            .collect();
        Self {
            width,
            height,
            cell,
            grid,
            glyph_edges: std::array::from_fn(|i| (i as u64 * u64::from(cell)).div_ceil(8) as u32),
            ink: grade.as_ref().map(|_| Ink::new(cell)),
            colors,
            background: pixel(background),
            backdrop: (0..area)
                .map(|index| {
                    let x = (index % grid.cols) as u32 * cell;
                    let y = (index / grid.cols) as u32 * cell;
                    let u = (2 * x + cell.min(width - x)) as f32 / width as f32 - 1.0;
                    let v = (2 * y + cell.min(height - y)) as f32 / height as f32 - 1.0;
                    if let Some(grade) = &grade {
                        let (wash, exposure) = grade.backdrop(config.theme, u, v);
                        return Backdrop {
                            pixel: pixel(wash),
                            exposure,
                        };
                    }
                    let edge = (0.50 * u * u + 0.65 * v * v).min(1.0);
                    let edge = edge * edge * (3.0 - 2.0 * edge);
                    Backdrop {
                        pixel: pixel(
                            background.map(|c| (f32::from(c) * (1.0 - 0.39 * edge)).round() as u8),
                        ),
                        exposure: (256.0 - 136.0 * edge).round() as u16,
                    }
                })
                .collect(),
            effect: Effect::new(kind, grid, seed),
            raw: vec![Cell::default(); area],
            current: vec![PixelCell::default(); area],
            presented: vec![PixelCell::default(); area],
            buffers: std::array::from_fn(|_| vec![PixelCell::default(); area]),
            initialized: [false; 2],
            has_presented: false,
        }
    }

    pub fn step(&mut self) -> usize {
        self.effect.step(&mut self.raw);
        let bloom_divisor = self.effect.bloom_divisor();
        let mut changed = 0;
        for (((new, &old), cell), backdrop) in self
            .current
            .iter_mut()
            .zip(&self.presented)
            .zip(&self.raw)
            .zip(&self.backdrop)
        {
            let level = (u16::from(cell.level) * backdrop.exposure) >> 8;
            let ramp = &self.colors[usize::from(cell.hue) * 256..][..256];
            let color = ramp[usize::from(level)];
            *new = if cell.glyph <= b' ' || color == self.background {
                PixelCell::default()
            } else {
                PixelCell {
                    glyph: cell.glyph,
                    color,
                    // Lay a faint wash under the stipple. Add it to the static vignette
                    // so the darkest backdrop pixels still fall away at the edges.
                    bloom: if let Some(divisor) = bloom_divisor {
                        let wash = ramp[usize::from(level / divisor)];
                        std::array::from_fn(|c| wash[c].saturating_sub(self.background[c]))
                    } else {
                        [0; 4]
                    },
                }
            };
            changed += usize::from(!self.has_presented || *new != old);
        }
        changed
    }

    pub fn paint(&mut self, slot: usize, canvas: &mut [u8]) {
        let previous = &mut self.buffers[slot];
        let stride = self.width as usize * 4;
        for (index, (&new, old)) in self.current.iter().zip(previous).enumerate() {
            if self.initialized[slot] && new == *old {
                continue;
            }
            let x = (index % self.grid.cols) as u32 * self.cell;
            let y = (index / self.grid.cols) as u32 * self.cell;
            let canvas = &mut canvas[y as usize * stride + x as usize * 4..];
            let width = (self.width - x).min(self.cell);
            let height = (self.height - y).min(self.cell);
            let backing =
                std::array::from_fn(|c| self.backdrop[index].pixel[c].saturating_add(new.bloom[c]));
            if let Some(ink) = &self.ink
                && new.glyph != 0
            {
                ink.paint(
                    canvas,
                    stride,
                    (width as usize, height as usize),
                    new,
                    backing,
                );
            } else {
                blit_cell(
                    canvas,
                    stride,
                    &self.glyph_edges,
                    width,
                    height,
                    new,
                    backing,
                );
            }
            *old = new;
        }
        self.initialized[slot] = true;
    }

    pub fn damage(&self, mut emit: impl FnMut(i32, i32, i32, i32)) {
        if !self.has_presented {
            emit(0, 0, self.width as i32, self.height as i32);
            return;
        }
        for (row, (current, previous)) in self
            .current
            .chunks(self.grid.cols)
            .zip(self.presented.chunks(self.grid.cols))
            .enumerate()
        {
            let y = row as u32 * self.cell;
            let mut start = None;
            for x in 0..=self.grid.cols {
                if x < self.grid.cols && current[x] != previous[x] {
                    start.get_or_insert(x);
                } else if let Some(first) = start.take() {
                    let left = first as u32 * self.cell;
                    let right = (x as u32 * self.cell).min(self.width);
                    emit(
                        left as i32,
                        y as i32,
                        (right - left) as i32,
                        self.cell.min(self.height - y) as i32,
                    );
                }
            }
        }
    }

    pub fn mark_presented(&mut self) {
        self.presented.copy_from_slice(&self.current);
        self.has_presented = true;
    }
}

struct Ink {
    cell_size: usize,
    mask_size: usize,
    masks: Vec<Vec<u8>>,
}

impl Ink {
    fn new(cell: u32) -> Self {
        let cell_size = cell as usize;
        let size = cell_size.min(32);
        let masks = (0..FIRST_SHADE + 4)
            .map(|code| {
                let bitmap = if code < FIRST_SHADE {
                    &BASIC_LEGACY[usize::from(code)]
                } else {
                    // Finer authored marks with increasing ink coverage.
                    &[
                        [0, 0, 0, 8, 0, 0, 0, 0],
                        [0, 0, 8, 0, 0, 16, 0, 0],
                        [0, 0, 18, 0, 0, 36, 0, 0],
                        [0, 18, 0, 36, 0, 18, 0, 0],
                    ][usize::from(code - FIRST_SHADE)]
                };
                let extent = size as f32;
                (0..size * size)
                    .map(|i| {
                        let x = (i % size) as f32;
                        let y = (i / size) as f32;
                        let mut alpha = 0;
                        for sy in [0.125, 0.375, 0.625, 0.875] {
                            for sx in [0.125, 0.375, 0.625, 0.875] {
                                let u = (x + sx - extent * 0.13) * 10.1 / extent;
                                let v = (y + sy - extent * 0.08) * 9.1 / extent;
                                if (0.0..8.0).contains(&u)
                                    && (0.0..8.0).contains(&v)
                                    && bitmap[v as usize] & (1 << u as usize) != 0
                                {
                                    alpha += 1;
                                }
                            }
                        }
                        alpha
                    })
                    .collect()
            })
            .collect();
        Self {
            cell_size,
            mask_size: size,
            masks,
        }
    }

    fn paint(
        &self,
        canvas: &mut [u8],
        stride: usize,
        (width, height): (usize, usize),
        cell: PixelCell,
        backing: [u8; 4],
    ) {
        let colors: [[u8; 4]; 17] = std::array::from_fn(|a| {
            std::array::from_fn(|c| {
                ((usize::from(backing[c]) * (16 - a)
                    + usize::from(cell.color[c].max(backing[c])) * a
                    + 8)
                    >> 4) as u8
            })
        });
        let mask = &self.masks[usize::from(cell.glyph)];
        for y in 0..height {
            let start = y * stride;
            let row = canvas[start..start + width * 4].as_chunks_mut::<4>().0;
            let mask_y = y * self.mask_size / self.cell_size;
            let source = &mask[mask_y * self.mask_size..][..self.mask_size];
            if self.mask_size == self.cell_size {
                for (pixel, &alpha) in row.iter_mut().zip(source) {
                    *pixel = colors[usize::from(alpha)];
                }
            } else {
                for (x, pixel) in row.iter_mut().enumerate() {
                    let alpha = source[x * self.mask_size / self.cell_size];
                    *pixel = colors[usize::from(alpha)];
                }
            }
        }
    }
}

fn blit_cell(
    canvas: &mut [u8],
    stride: usize,
    edges: &[u32; 9],
    width: u32,
    height: u32,
    foreground: PixelCell,
    background: [u8; 4],
) {
    let width_bytes = width as usize * 4;
    if foreground.glyph == 0 {
        canvas[..width_bytes]
            .as_chunks_mut::<4>()
            .0
            .fill(background);
        copy_scanlines(canvas, stride, width_bytes, 0, height);
        return;
    }
    let glyph = if foreground.glyph >= FIRST_SHADE {
        &SHADE_GLYPHS[usize::from(foreground.glyph - FIRST_SHADE)]
    } else {
        &BASIC_LEGACY[usize::from(foreground.glyph)]
    };
    // Generate each distinct glyph row once, then copy it into its repeated scanlines.
    for (row, &bits) in glyph.iter().enumerate() {
        let y = edges[row];
        if y >= height {
            break;
        }
        let first = y as usize * stride;
        let pixels = canvas[first..first + width_bytes].as_chunks_mut::<4>().0;
        for (x, span) in edges.windows(2).enumerate() {
            if span[0] >= width {
                break;
            }
            let color = if bits & (1 << x) == 0 {
                background
            } else {
                foreground.color
            };
            pixels[span[0] as usize..span[1].min(width) as usize].fill(color);
        }
        copy_scanlines(canvas, stride, width_bytes, y, edges[row + 1].min(height));
    }
}

fn copy_scanlines(canvas: &mut [u8], stride: usize, width_bytes: usize, first: u32, end: u32) {
    let start = first as usize * stride;
    for y in first + 1..end {
        canvas.copy_within(start..start + width_bytes, y as usize * stride);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vignette_darkens_corners_and_zero_brightness_hides_glyphs() {
        let config = Config {
            brightness: 0,
            ..Config::default()
        };
        assert_eq!(config.effect, Some(Kind::Aurora));
        for kind in [Kind::Aurora, Kind::Isobars] {
            let mut renderer = Renderer::new(80, 80, 16, &config, kind, 421);
            renderer.step();
            assert!(renderer.current.iter().all(|cell| cell.glyph == 0));
            assert!(renderer.backdrop[0].exposure < renderer.backdrop[12].exposure);
            assert_ne!(renderer.backdrop[0].pixel, renderer.backdrop[12].pixel);
            if kind == Kind::Isobars {
                assert_eq!(renderer.backdrop[0].pixel, renderer.backdrop[24].pixel);
            }
        }
    }

    #[test]
    fn shade_glyphs_increase_coverage() {
        let edges = std::array::from_fn(|i| i as u32);
        for (shade, expected) in [(0x80, 8), (0x81, 16), (0x82, 24), (0x83, 32)] {
            let mut canvas = [0; 8 * 8 * 4];
            blit_cell(
                &mut canvas,
                32,
                &edges,
                8,
                8,
                PixelCell {
                    glyph: shade,
                    color: [255; 4],
                    ..PixelCell::default()
                },
                [0; 4],
            );
            assert_eq!(
                canvas
                    .as_chunks::<4>()
                    .0
                    .iter()
                    .filter(|pixel| **pixel == [255; 4])
                    .count(),
                expected,
            );
        }
    }

    #[test]
    fn damage_merges_adjacent_cells_with_clipped_edges() {
        let mut renderer = Renderer::new(25, 17, 8, &Config::default(), Kind::Aurora, 1);
        let mut rects = Vec::new();
        renderer.damage(|x, y, w, h| rects.push((x, y, w, h)));
        assert_eq!(rects, [(0, 0, 25, 17)]);
        renderer.mark_presented();
        for index in [0, 1, 3, 10, 11] {
            renderer.current[index].glyph = b'X';
        }
        rects.clear();
        renderer.damage(|x, y, w, h| rects.push((x, y, w, h)));
        assert_eq!(rects, [(0, 0, 16, 8), (24, 0, 1, 8), (16, 16, 9, 1)]);
    }

    #[test]
    fn glyph_scales_lsb_first_and_leaves_pixels_outside_untouched() {
        let mut bytes = vec![0x77; 80 * 16];
        let foreground = PixelCell {
            glyph: b'F',
            color: [1, 2, 3, 0],
            ..PixelCell::default()
        };
        let background = [4, 5, 6, 0];
        let edges = std::array::from_fn(|i| i as u32 * 2);
        blit_cell(&mut bytes, 80, &edges, 13, 15, foreground, background);
        assert!(bytes[15 * 80..].iter().all(|&b| b == 0x77));
        for (y, row) in bytes.as_chunks::<80>().0.iter().take(15).enumerate() {
            for (x, p) in row.as_chunks::<4>().0.iter().enumerate() {
                let expected = if x >= 13 {
                    [0x77; 4]
                } else if BASIC_LEGACY[b'F' as usize][y / 2] & (1 << (x / 2)) != 0 {
                    foreground.color
                } else {
                    background
                };
                assert_eq!(*p, expected);
            }
        }
    }

    #[test]
    fn stale_double_buffer_restores_pixels_without_display_damage() {
        let mut renderer = Renderer::new(8, 8, 8, &Config::default(), Kind::Aurora, 1);
        let mut first = [0; 256];
        let mut second = first;
        renderer.current[0] = PixelCell {
            glyph: b'X',
            color: [255; 4],
            ..PixelCell::default()
        };
        renderer.paint(0, &mut first);
        renderer.mark_presented();
        renderer.current[0] = PixelCell::default();
        renderer.paint(1, &mut second);
        renderer.mark_presented();
        renderer.paint(0, &mut first);
        assert_eq!(first, second);
        renderer.damage(|_, _, _, _| panic!("unexpected damage"));
    }
}
