use super::{Cell, FIRST_SHADE, Grid, Kind, Rng};
use std::f32::consts::TAU;

pub(super) struct Particles(State);

enum State {
    Matrix(Vec<Stream>),
    Starfield(Vec<Star>),
    Snow(Snow),
    Fireworks(Fireworks),
    Aquarium(Aquarium),
}

impl Particles {
    pub(super) fn new(kind: Kind, grid: Grid, rng: &mut Rng) -> Self {
        let count = grid.cols * grid.rows;
        Self(match kind {
            Kind::Matrix => State::Matrix(
                (0..grid.cols)
                    .map(|_| {
                        let mut stream = Stream::new(rng);
                        if rng.below(5) < 3 {
                            stream.head = rng.below(grid.rows as u32 + 21) as i32 * 16 - 16 * 14;
                        }
                        stream
                    })
                    .collect(),
            ),
            Kind::Starfield => State::Starfield(
                (0..(count / 35).clamp(8, 600))
                    .map(|_| Star::new(rng, true))
                    .collect(),
            ),
            Kind::Snow => State::Snow(Snow::new(grid, rng)),
            Kind::Fireworks => State::Fireworks(Fireworks::new(grid, rng)),
            Kind::Aquarium => State::Aquarium(Aquarium::new(grid, rng)),
            _ => unreachable!("field effects have no particle state"),
        })
    }

    pub(super) fn draw(&mut self, grid: Grid, tick: u32, cells: &mut [Cell], rng: &mut Rng) {
        if cells.is_empty() {
            return;
        }
        match &mut self.0 {
            State::Matrix(streams) => matrix(streams, grid, tick, cells, rng),
            State::Starfield(stars) => starfield(stars, grid, tick, cells, rng),
            State::Snow(snow) => snow.draw(grid, tick, cells, rng),
            State::Fireworks(fireworks) => fireworks.draw(grid, tick, cells, rng),
            State::Aquarium(aquarium) => aquarium.draw(grid, tick, cells, rng),
        }
    }
}

fn unit(rng: &mut Rng) -> f32 {
    (rng.next() >> 8) as f32 / 16_777_216.0
}

// Matrix follows StaticFX's independently timed columns and fading, mutating trails.
struct Stream {
    head: i32,
    speed: i32,
    length: i32,
    seed: u32,
}

impl Stream {
    fn new(rng: &mut Rng) -> Self {
        Self {
            head: -(rng.below(38) as i32) * 16,
            speed: 2 + rng.below(5) as i32,
            length: 7 + rng.below(22) as i32,
            seed: rng.next(),
        }
    }
}

fn matrix(streams: &mut [Stream], grid: Grid, tick: u32, cells: &mut [Cell], rng: &mut Rng) {
    const SYMBOLS: &[u8] = b"01478ACEF+*=|:<>";
    for (x, stream) in streams.iter_mut().enumerate() {
        stream.head += stream.speed;
        let head = stream.head.div_euclid(16);
        if head - stream.length >= grid.rows as i32 {
            *stream = Stream::new(rng);
            continue;
        }
        for y in (head - stream.length).max(0)..=head.min(grid.rows as i32 - 1) {
            let distance = head - y;
            let mutation = if distance <= 1 { tick / 5 } else { 0 };
            let key = stream.seed ^ (y as u32).wrapping_mul(0x9e37_79b9) ^ mutation;
            let narrow = (stream.seed & 3) == 0;
            let glyph = if narrow && distance > 1 {
                b':'
            } else {
                SYMBOLS[(key ^ (key >> 16)) as usize % SYMBOLS.len()]
            };
            let fade = (stream.length - distance) * 8 / stream.length;
            let (hue, level) = if distance == 0 {
                (10, 255)
            } else {
                (124, 29 + fade as u8 * if narrow { 16 } else { 25 })
            };
            grid.put(cells, x as i32, y, glyph, hue, level);
        }
    }
}

// Starfield adapts StaticFX's perspective projection, with tanim's drifting warp.
struct Star {
    x: f32,
    y: f32,
    z: f32,
    hue: u8,
}

impl Star {
    fn new(rng: &mut Rng, initial: bool) -> Self {
        Self {
            x: unit(rng) * 2.0 - 1.0,
            y: unit(rng) * 2.0 - 1.0,
            z: if initial { 0.1 + 0.9 * unit(rng) } else { 1.0 },
            hue: rng.below(256) as u8,
        }
    }
}

fn starfield(stars: &mut [Star], grid: Grid, tick: u32, cells: &mut [Cell], rng: &mut Rng) {
    let t = (tick % 120_000) as f32;
    let warp = ((1.0 - (t * TAU / 600.0).cos()) * 0.5).powi(4);
    let speed = 0.003 + 0.008 * warp;
    let half_w = grid.cols as f32 * 0.5;
    let half_h = grid.rows as f32 * 0.5;
    let cx = half_w * (1.0 + 0.13 * (t * 0.005).sin());
    let cy = half_h * (1.0 + 0.13 * (t * 0.007).sin());
    for star in stars {
        star.z -= speed;
        if star.z <= 0.04 {
            *star = Star::new(rng, false);
            continue;
        }
        let dx = star.x * half_w * 0.65;
        let dy = star.y * half_h * 0.65;
        let x = cx + dx / star.z;
        let y = cy + dy / star.z;
        if x < 0.0 || y < 0.0 || x >= grid.cols as f32 || y >= grid.rows as f32 {
            *star = Star::new(rng, false);
            continue;
        }
        let level = 99 + ((1.0 - star.z) * 10.0) as u8 * 15;
        if warp > 0.2 && star.z < 0.7 {
            for i in (1..=4).rev() {
                let depth = star.z + speed * i as f32;
                let tx = (cx + dx / depth) as i32;
                let ty = (cy + dy / depth) as i32;
                if (tx, ty) != (x as i32, y as i32) {
                    let glyph = if dx.abs() >= dy.abs() { b'-' } else { b'|' };
                    grid.put(cells, tx, ty, glyph, star.hue, level / (i + 1));
                }
            }
        }
        let glyph = if star.z < 0.28 {
            b'*'
        } else if star.z < 0.58 {
            b'+'
        } else {
            b'.'
        };
        grid.fade_point(
            cells,
            x,
            y,
            Cell {
                glyph,
                hue: star.hue,
                level,
            },
        );
    }
}

// Snow adapts ascii-splash's wind and flake depth, and tanim's moonlit pines.
struct Snow {
    landscape: Vec<Cell>,
    flakes: Vec<Flake>,
}

struct Flake {
    x: f32,
    y: f32,
    depth: u8,
    phase: f32,
}

impl Flake {
    fn new(grid: Grid, rng: &mut Rng) -> Self {
        Self {
            x: unit(rng) * grid.cols as f32,
            y: -2.0 * unit(rng),
            depth: rng.below(3) as u8,
            phase: TAU * unit(rng),
        }
    }
}

impl Snow {
    fn new(grid: Grid, rng: &mut Rng) -> Self {
        let mut landscape = vec![Cell::default(); grid.cols * grid.rows];
        let ground = grid.rows as i32 - 1;
        let moon_x = grid.cols as i32 * 67 / 100;
        let moon_y = grid.rows as i32 * 34 / 100;
        let radius = (grid.rows as i32 / 13).clamp(1, 9);
        for y in -radius..=radius {
            for x in -radius..=radius {
                if x * x + y * y <= radius * radius {
                    let glyph = if (x + y) % 4 == 0 {
                        b'+'
                    } else {
                        FIRST_SHADE + 3
                    };
                    grid.put(
                        &mut landscape,
                        moon_x + x,
                        moon_y + y,
                        glyph,
                        197,
                        (199 - (x + y) * 3) as u8,
                    );
                }
            }
        }
        for x in 0..grid.cols as i32 {
            let u = x as f32 / grid.cols as f32;
            for (height, frequency, hue) in [(0.23, 12.0, 42), (0.13, 16.0, 97)] {
                let fold = (u * frequency + 1.8).cos();
                let ridge = ground
                    - ((height + 0.065 * fold + 0.027 * (u * 27.0).sin()) * ground as f32) as i32;
                for y in ridge..ground {
                    let glyph = if y == ridge {
                        super::engraving::tangent(fold)
                    } else {
                        FIRST_SHADE + 1
                    };
                    grid.put(
                        &mut landscape,
                        x,
                        y,
                        glyph,
                        hue,
                        if y == ridge { 120 } else { 85 },
                    );
                }
            }
        }
        let mut x = 1;
        while x < grid.cols as i32 && ground >= 7 {
            let height = (ground / 5 + rng.below(8) as i32).clamp(3, 20);
            for row in 0..height {
                let half = row / 5 + row % 5 / 2;
                let y = ground - height + row;
                for dx in -half..=half {
                    let glyph = match dx.cmp(&0) {
                        std::cmp::Ordering::Less => b'/',
                        std::cmp::Ordering::Equal => b'|',
                        std::cmp::Ordering::Greater => b'\\',
                    };
                    grid.put(
                        &mut landscape,
                        x + dx,
                        y,
                        glyph,
                        88,
                        if row % 5 == 4 { 164 } else { 112 },
                    );
                }
            }
            grid.put(&mut landscape, x, ground, b'|', 58, 60);
            x += height / 2 + 3 + rng.below(12) as i32;
        }
        let flakes = (0..(grid.cols * grid.rows / 65).clamp(8, 600))
            .map(|_| {
                let mut flake = Flake::new(grid, rng);
                flake.y = unit(rng) * grid.rows as f32;
                flake
            })
            .collect();
        Self { landscape, flakes }
    }

    fn draw(&mut self, grid: Grid, tick: u32, cells: &mut [Cell], rng: &mut Rng) {
        cells.copy_from_slice(&self.landscape);
        let t = (tick % 120_000) as f32;
        let wind = (t * 0.017).sin() * 0.12;
        for flake in &mut self.flakes {
            let depth = flake.depth as f32;
            flake.x = (flake.x + wind + (t * 0.062 + flake.phase).sin() * (0.12 + depth * 0.08))
                .rem_euclid(grid.cols as f32);
            flake.y += 0.07 + depth * 0.07;
            if flake.y >= grid.rows as f32 {
                *flake = Flake::new(grid, rng);
            }
            let (glyph, level) = [(b'.', 105), (b'+', 150), (b'*', 205)][flake.depth as usize];
            grid.fade_point(
                cells,
                flake.x,
                flake.y,
                Cell {
                    glyph,
                    hue: 185,
                    level,
                },
            );
        }
    }
}

// Fireworks adapts tanim's skyline, ballistic rockets, and ring and willow shells.
struct Fireworks {
    city: Vec<Cell>,
    rockets: Vec<Rocket>,
    sparks: Vec<Spark>,
    countdown: u32,
}

const MAX_ROCKETS: usize = 6;
const MAX_SPARKS: usize = 900;

#[derive(Clone, Copy)]
struct Rocket {
    x: f32,
    y: f32,
    dx: f32,
    dy: f32,
    hue: u8,
    shell: u32,
}

struct Spark {
    x: f32,
    y: f32,
    dx: f32,
    dy: f32,
    hue: u8,
    life: u8,
    willow: bool,
}

impl Fireworks {
    fn new(grid: Grid, rng: &mut Rng) -> Self {
        let mut city = vec![Cell::default(); grid.cols * grid.rows];
        let mut x = 0;
        let h = grid.rows as i32;
        while x < grid.cols as i32 && h >= 12 {
            let width = 3 + rng.below(9) as i32;
            let roof = h - 3 - rng.below((h / 5) as u32) as i32;
            for px in x..x + width {
                grid.put(&mut city, px, roof, b'_', 154, 104);
                for y in roof + 1..h {
                    if px == x || px == x + width - 1 {
                        grid.put(&mut city, px, y, b'|', 155, 89);
                    } else if px % 2 == 0 && y % 2 == 0 && rng.below(4) != 0 {
                        grid.put(&mut city, px, y, b':', 30, 103 + rng.below(78) as u8);
                    }
                }
            }
            x += width + rng.below(4) as i32;
        }
        let mut scene = Self {
            city,
            rockets: Vec::with_capacity(MAX_ROCKETS),
            sparks: Vec::with_capacity(MAX_SPARKS),
            countdown: 0,
        };
        // Open on a fading shell so the skyline never starts on its own.
        for (u, v, hue, shell, age) in [(0.64, 0.39, 38, 0, 7.0), (0.50, 0.30, 154, 1, 21.0)] {
            let from = scene.sparks.len();
            scene.burst(
                grid,
                Rocket {
                    x: grid.cols as f32 * u,
                    y: grid.rows as f32 * v,
                    dx: 0.0,
                    dy: 0.0,
                    hue,
                    shell,
                },
                rng,
            );
            for spark in &mut scene.sparks[from..] {
                spark.x += spark.dx * age;
                spark.y += spark.dy * age;
            }
        }
        scene
    }

    fn draw(&mut self, grid: Grid, tick: u32, cells: &mut [Cell], rng: &mut Rng) {
        const GRAVITY: f32 = 0.14;
        cells.copy_from_slice(&self.city);
        if self.countdown == 0 && self.rockets.len() < MAX_ROCKETS {
            let w = grid.cols as f32;
            let h = grid.rows as f32;
            self.rockets.push(Rocket {
                x: w * (0.15 + 0.7 * unit(rng)),
                y: (h - 1.0).max(0.0),
                dx: (unit(rng) - 0.5) * 0.36,
                dy: -(2.0 * GRAVITY * (h * (0.45 + 0.35 * unit(rng)))).sqrt(),
                hue: rng.below(256) as u8,
                shell: rng.below(3),
            });
            self.countdown = 29 + rng.below(26);
        }
        self.countdown = self.countdown.saturating_sub(1);
        let mut index = 0;
        while index < self.rockets.len() {
            let rocket = &mut self.rockets[index];
            rocket.x += rocket.dx;
            rocket.y += rocket.dy;
            rocket.dy += GRAVITY;
            if rocket.dy >= 0.0 {
                let burst = self.rockets.swap_remove(index);
                self.burst(grid, burst, rng);
                continue;
            }
            grid.put(
                cells,
                rocket.x as i32,
                rocket.y as i32,
                b'^',
                rocket.hue,
                235,
            );
            grid.put(
                cells,
                rocket.x as i32,
                (rocket.y - rocket.dy) as i32,
                b'.',
                26,
                132,
            );
            index += 1;
        }
        self.sparks.retain_mut(|spark| {
            spark.x += spark.dx;
            spark.y += spark.dy;
            spark.dx *= if spark.willow { 0.975 } else { 0.946 };
            spark.dy = spark.dy * 0.965 + 0.021;
            spark.life -= 1;
            if spark.life == 0 || spark.y >= grid.rows as f32 {
                return false;
            }
            let age = spark.life;
            let glyph = if age > 23 {
                b'*'
            } else if age > 10 {
                b'+'
            } else {
                b'.'
            };
            let level =
                (93 + age / 5 * 17).saturating_sub(8 * ((tick & u32::from(age)) == 0) as u8);
            grid.put(
                cells,
                spark.x.floor() as i32,
                spark.y.floor() as i32,
                glyph,
                spark.hue,
                level,
            );
            if age > 28 && spark.willow {
                grid.put(
                    cells,
                    (spark.x - spark.dx * 2.0).floor() as i32,
                    (spark.y - spark.dy * 2.0).floor() as i32,
                    b'.',
                    spark.hue,
                    level / 2,
                );
            }
            true
        });
    }

    fn burst(&mut self, grid: Grid, rocket: Rocket, rng: &mut Rng) {
        let radius = (grid.rows.min(grid.cols) as f32 * 0.31).clamp(1.0, 29.0);
        let count = (radius * 5.2) as usize + 8;
        let count = count.min(MAX_SPARKS - self.sparks.len());
        for i in 0..count {
            let angle = TAU * (i as f32 + unit(rng)) / count as f32;
            let (dy, dx) = angle.sin_cos();
            let speed = radius
                * 0.065
                * match rocket.shell {
                    0 => 0.9 + 0.12 * unit(rng),
                    1 => 0.36 + 0.55 * unit(rng),
                    _ => 0.12 + 0.85 * unit(rng),
                };
            let willow = rocket.shell == 1;
            self.sparks.push(Spark {
                x: rocket.x,
                y: rocket.y,
                dx: dx * speed,
                dy: dy * speed * if rocket.shell == 0 { 0.7 } else { 1.0 },
                hue: rocket.hue.wrapping_add(rng.below(30) as u8),
                life: 30 + rng.below(15) as u8 + if willow { 4 } else { 0 },
                willow,
            });
        }
    }
}

// Aquarium adapts ascii-splash's directional glyph sprites, swaying plants, and bubbles.
struct Aquarium {
    floor: Vec<Cell>,
    fish: Vec<Fish>,
    plants: Vec<Plant>,
    bubbles: Vec<Bubble>,
}

struct Fish {
    x: f32,
    y: f32,
    speed: f32,
    phase: f32,
    hue: u8,
    species: usize,
}

struct Plant {
    x: i32,
    height: i32,
    phase: f32,
}

struct Bubble {
    x: f32,
    y: f32,
    phase: f32,
}

const MAX_BUBBLES: usize = 100;

impl Fish {
    fn new(grid: Grid, rng: &mut Rng, initial: bool) -> Self {
        let direction = if rng.below(2) == 0 { -1.0 } else { 1.0 };
        Self {
            x: if initial {
                unit(rng) * grid.cols as f32
            } else if direction > 0.0 {
                -6.0
            } else {
                grid.cols as f32
            },
            y: (0.23 + unit(rng) * 0.52) * grid.rows as f32,
            speed: direction * (0.075 + 0.16 * unit(rng)),
            phase: TAU * unit(rng),
            hue: rng.below(256) as u8,
            species: rng.below(3) as usize,
        }
    }
}

impl Aquarium {
    fn new(grid: Grid, rng: &mut Rng) -> Self {
        let mut floor = vec![Cell::default(); grid.cols * grid.rows];
        for x in 0..grid.cols as i32 {
            let y = grid.rows as i32 - 1 - (x / 8 % 2);
            let glyph = b"._:"[rng.below(3) as usize];
            grid.put(&mut floor, x, y, glyph, 28, 62 + rng.below(55) as u8);
        }
        let plants = (0..(grid.cols / 9).clamp(1, 36))
            .map(|_| Plant {
                x: rng.below(grid.cols.max(1) as u32) as i32,
                height: 2 + rng.below((grid.rows / 4).clamp(1, 22) as u32) as i32,
                phase: unit(rng) * TAU,
            })
            .collect();
        let fish = (0..(grid.cols * grid.rows / 1150).clamp(2, 18))
            .map(|_| Fish::new(grid, rng, true))
            .collect();
        Self {
            floor,
            fish,
            plants,
            bubbles: Vec::with_capacity(MAX_BUBBLES),
        }
    }

    fn draw(&mut self, grid: Grid, tick: u32, cells: &mut [Cell], rng: &mut Rng) {
        cells.copy_from_slice(&self.floor);
        let t = (tick % 120_000) as f32;
        for (row, line) in cells.chunks_exact_mut(grid.cols).enumerate() {
            let v = row as f32 / grid.rows as f32;
            if v > 0.78 {
                break;
            }
            for (x, cell) in line.iter_mut().enumerate() {
                let u = x as f32 / grid.cols as f32;
                let ray = u - 0.72 + v * 0.31 + 0.023 * (v * 8.0 + t * 0.033).sin();
                let shaft = (1.0 - (ray * 14.0).abs()).max(0.0);
                let echo = (1.0 - ((ray + 0.14 - v * 0.06) * 22.0).abs()).max(0.0);
                let level = ((shaft * 81.0 + echo * 49.0) * (1.0 - v * 1.27)) as u8;
                if level > 22 && (x + row * 3) % 4 != 0 {
                    *cell = Cell {
                        glyph: FIRST_SHADE + level / 43,
                        hue: 175,
                        level: level & 0xf8,
                    };
                }
            }
        }
        skate(grid, t, cells);
        for plant in &self.plants {
            let mut last_x = plant.x;
            for row in 0..plant.height {
                let sway = (plant.phase + t * 0.06 + row as f32 * 0.36).sin();
                let x = plant.x + (sway * row as f32 * 0.23).round() as i32;
                let y = grid.rows as i32 - row - 2;
                let glyph = if x < last_x {
                    b'\\'
                } else if x > last_x {
                    b'/'
                } else {
                    b'|'
                };
                grid.put(
                    cells,
                    x,
                    y,
                    glyph,
                    101,
                    100 + (row * 88 / plant.height) as u8,
                );
                if row > 1 && row % 3 != 0 {
                    let side = if row % 4 < 2 { -1 } else { 1 };
                    grid.put(
                        cells,
                        x + side,
                        y,
                        if side < 0 { b'\\' } else { b'/' },
                        118,
                        125,
                    );
                }
                last_x = x;
            }
        }
        for fish in &mut self.fish {
            fish.x += fish.speed;
            if fish.x < -10.0 || fish.x > grid.cols as f32 {
                *fish = Fish::new(grid, rng, false);
            }
            let x = fish.x.floor() as i32;
            let y = (fish.y + (t * 0.08 + fish.phase).sin()).round() as i32;
            let left = fish.speed < 0.0;
            let (sprite, tail): (&[u8], usize) = match (fish.species, left) {
                (0, false) => (b"><>", 0),
                (0, true) => (b"<><", 2),
                (1, false) => (b">-{:o>", 0),
                (1, true) => (b"<o:}-<", 5),
                (2, false) => (b">=={::o>", 0),
                _ => (b"<o::}==<", 7),
            };
            let depth = [0.63, 0.74, 0.89][fish.species];
            for (offset, &body) in sprite.iter().enumerate() {
                let glyph = if offset == tail && (t * 0.3 + fish.phase).sin() > 0.0 {
                    b'}'
                } else {
                    body
                };
                grid.put(
                    cells,
                    x + offset as i32,
                    y,
                    glyph,
                    fish.hue,
                    (if offset == tail { 155.0 } else { 220.0 } * depth) as u8,
                );
            }
            if fish.species > 0 {
                let center = x + sprite.len() as i32 / 2;
                grid.put(cells, center - 1, y - 1, b'/', fish.hue, 140);
                grid.put(cells, center, y - 1, b'\\', fish.hue, 157);
                grid.put(cells, center + 1, y + 1, b'\\', fish.hue, 146);
            }
            if self.bubbles.len() < MAX_BUBBLES && rng.below(90) == 0 {
                self.bubbles.push(Bubble {
                    x: if left { x - 1 } else { x + sprite.len() as i32 } as f32,
                    y: y as f32,
                    phase: TAU * unit(rng),
                });
            }
        }
        self.bubbles.retain_mut(|bubble| {
            bubble.y -= 0.29;
            if bubble.y < 1.0 {
                return false;
            }
            let x = (bubble.x + (t * 0.16 + bubble.phase).sin() * 0.7).round() as i32;
            let glyph = if bubble.y < grid.rows as f32 * 0.35 {
                b'o'
            } else {
                b'.'
            };
            grid.put(cells, x, bubble.y as i32, glyph, 160, 135);
            true
        });
    }
}

// The wider, slower foreground silhouette gives the schools and kelp a scale.
fn skate(grid: Grid, time: f32, cells: &mut [Cell]) {
    let width = (grid.cols as f32 * 0.38).min(grid.rows as f32 * 0.64);
    if width < 7.0 {
        return;
    }
    let cx = grid.cols as f32 * (0.62 + 0.13 * (time * 0.009).sin());
    let cy = grid.rows as f32 * (0.50 + 0.06 * (time * 0.015).sin());
    let fin = (time * 0.044).sin();
    for x in (cx - width * 0.5).floor() as i32..=(cx + width * 0.5).ceil() as i32 {
        let span = ((x as f32 - cx) * 2.0 / width).clamp(-1.0, 1.0);
        let taper = (1.0 - span.abs()).powf(0.76);
        let curve = cy + width * 0.10 * (span + span * span * (0.62 + fin * 0.40));
        let front = curve - width * (0.113 + span * 0.018) * taper;
        let back = curve + width * (0.129 - span * 0.023) * taper;
        for y in front.floor() as i32..=back.ceil() as i32 {
            let thickness = (back - front).max(0.01);
            let across = (y as f32 - front) / thickness;
            let surface = (1.0 - (across - 0.39).abs() * 1.58).clamp(0.0, 1.0);
            let nose = across < 0.13;
            let glyph = if nose || across > 0.84 {
                super::engraving::tangent(0.22 + span * (0.52 + fin * 0.21))
            } else if (x + y * 2).rem_euclid(5) < 2 {
                b':'
            } else if surface > 0.74 {
                b'+'
            } else {
                FIRST_SHADE + 2
            };
            let edge = (1.0 - (across - across.clamp(0.0, 1.0)).abs() * thickness).max(0.0);
            let level = ((109.0 + surface * 94.0 + if nose { 18.0 } else { 0.0 }) * edge) as u8;
            if level > 24 {
                grid.put(
                    cells,
                    x,
                    y,
                    glyph,
                    (180.0 - surface * 46.0) as u8,
                    level & 0xf8,
                );
            }
        }
    }
    for i in 0..(width * 0.36) as i32 {
        let d = i as f32 / width;
        let x = cx - width * 0.09 - i as f32 * 0.44;
        let y = cy + width * 0.10 + i as f32 * 0.85 + d * 1.4 * (fin + d).sin();
        grid.fade_point(
            cells,
            x,
            y,
            Cell {
                glyph: b'|',
                hue: 138,
                level: (163.0 - 290.0 * d) as u8,
            },
        );
    }
}
