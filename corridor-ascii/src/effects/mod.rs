mod atmosphere;
pub(crate) mod engraving;
mod fields;
mod particles;
mod showpieces;

pub(crate) const FIRST_SHADE: u8 = 0x80;

fn gradient(hue: u8, level: u8) -> Cell {
    if level < 16 {
        return Cell::default();
    }
    Cell {
        glyph: FIRST_SHADE + level / 64,
        hue: hue & 0xf0,
        level: level & 0xf0,
    }
}

#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct Cell {
    pub glyph: u8,
    pub hue: u8,
    pub level: u8,
}

#[derive(Clone, Copy)]
pub struct Grid {
    pub cols: usize,
    pub rows: usize,
}

impl Grid {
    fn put(self, cells: &mut [Cell], x: i32, y: i32, glyph: u8, hue: u8, level: u8) {
        if (x as usize) < self.cols && (y as usize) < self.rows {
            cells[y as usize * self.cols + x as usize] = Cell { glyph, hue, level };
        }
    }
    /// Cross-fade a moving mark between the nearest character cells.
    fn fade_point(self, cells: &mut [Cell], x: f32, y: f32, mark: Cell) {
        let fx = x - x.floor();
        let fy = y - y.floor();
        let x = x.floor() as i32;
        let y = y.floor() as i32;
        let weights = [
            (1.0 - fx) * (1.0 - fy),
            fx * (1.0 - fy),
            (1.0 - fx) * fy,
            fx * fy,
        ];
        for (i, weight) in weights.into_iter().enumerate() {
            let x = (x + (i % 2) as i32) as usize;
            let y = (y + (i / 2) as i32) as usize;
            let level = (f32::from(mark.level) * weight.sqrt()) as u8 & 0xf8;
            if level > 23 && x < self.cols && y < self.rows {
                let cell = &mut cells[y * self.cols + x];
                if level > cell.level {
                    *cell = Cell { level, ..mark };
                }
            }
        }
    }
}

pub struct Rng(u32);

impl Rng {
    fn next(&mut self) -> u32 {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 17;
        self.0 ^= self.0 << 5;
        self.0
    }

    fn below(&mut self, limit: u32) -> u32 {
        self.next() % limit.max(1)
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Kind {
    Aurora,
    Nebula,
    GlyphRain,
    Matrix,
    Plasma,
    Starfield,
    Synthwave,
    Lava,
    Snow,
    Fireworks,
    Aquarium,
    Dna,
    Eclipse,
    Dunes,
    Isobars,
    Tideline,
    Orbit,
    IonVeil,
    GlassTide,
    LanternDrift,
    Meridian,
    Silicate,
}

impl Kind {
    pub const ALL: [Self; 22] = [
        Self::Aurora,
        Self::Nebula,
        Self::GlyphRain,
        Self::Matrix,
        Self::Plasma,
        Self::Starfield,
        Self::Synthwave,
        Self::Lava,
        Self::Snow,
        Self::Fireworks,
        Self::Aquarium,
        Self::Dna,
        Self::Eclipse,
        Self::Dunes,
        Self::Isobars,
        Self::Tideline,
        Self::Orbit,
        Self::IonVeil,
        Self::GlassTide,
        Self::LanternDrift,
        Self::Meridian,
        Self::Silicate,
    ];

    pub const CYCLE: [Self; 12] = [
        Self::Aurora,
        Self::Nebula,
        Self::GlyphRain,
        Self::Eclipse,
        Self::Dunes,
        Self::Starfield,
        Self::Synthwave,
        Self::IonVeil,
        Self::GlassTide,
        Self::LanternDrift,
        Self::Meridian,
        Self::Silicate,
    ];

    pub fn is_live(self) -> bool {
        matches!(
            self,
            Self::IonVeil | Self::GlassTide | Self::LanternDrift | Self::Meridian | Self::Silicate
        )
    }

    pub fn is_ascii(self) -> bool {
        !self.is_live() && !matches!(self, Self::Isobars | Self::Tideline | Self::Orbit)
    }

    pub fn poster_steps(self) -> usize {
        if self == Self::Fireworks { 28 } else { 24 }
    }

    pub fn name(self) -> &'static str {
        match self {
            Self::Aurora => "aurora",
            Self::Nebula => "nebula",
            Self::GlyphRain => "glyph-rain",
            Self::Matrix => "matrix",
            Self::Plasma => "plasma",
            Self::Starfield => "starfield",
            Self::Synthwave => "synthwave",
            Self::Lava => "lava",
            Self::Snow => "snow",
            Self::Fireworks => "fireworks",
            Self::Aquarium => "aquarium",
            Self::Dna => "dna",
            Self::Eclipse => "eclipse",
            Self::Dunes => "dunes",
            Self::Isobars => "isobars",
            Self::Tideline => "tideline",
            Self::Orbit => "orbit",
            Self::IonVeil => "ion-veil",
            Self::GlassTide => "glass-tide",
            Self::LanternDrift => "lantern-drift",
            Self::Meridian => "meridian",
            Self::Silicate => "silicate",
        }
    }
}

pub struct Effect {
    grid: Grid,
    kind: Kind,
    tick: u32,
    rng: Rng,
    atmosphere: Option<atmosphere::Scene>,
    particles: Option<particles::Particles>,
}

impl Effect {
    pub fn new(kind: Kind, grid: Grid, seed: u32) -> Self {
        let mut rng = Rng(seed.max(1));
        let particles = match kind {
            Kind::Matrix | Kind::Starfield | Kind::Snow | Kind::Fireworks | Kind::Aquarium => {
                Some(particles::Particles::new(kind, grid, &mut rng))
            }
            _ => None,
        };
        Self {
            grid,
            kind,
            tick: 0,
            rng,
            atmosphere: atmosphere::Scene::new(kind, grid, seed),
            particles,
        }
    }

    pub fn bloom_divisor(&self) -> Option<u16> {
        match self.kind {
            Kind::Tideline => Some(3),
            Kind::Isobars | Kind::Orbit => Some(4),
            _ => self.atmosphere.as_ref().map(|_| 6),
        }
    }

    pub fn step(&mut self, cells: &mut [Cell]) {
        cells.fill(Cell::default());
        if let Some(particles) = &mut self.particles {
            particles.draw(self.grid, self.tick, cells, &mut self.rng);
        } else if let Some(scene) = &mut self.atmosphere {
            scene.draw(self.grid, self.tick, cells);
        } else if matches!(self.kind, Kind::Eclipse | Kind::Dunes) {
            showpieces::draw(self.kind, self.grid, self.tick, cells);
        } else {
            fields::draw(self.kind, self.grid, self.tick, cells);
        }
        self.tick = self.tick.wrapping_add(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn showpieces_are_available_by_name() {
        for name in ["aurora", "nebula", "glyph-rain", "eclipse", "dunes"] {
            let mut config = crate::config::Config::default();
            config.apply("effect", name).unwrap();
            assert_eq!(config.effect.unwrap().name(), name);
        }
    }

    #[test]
    fn seeded_effects_are_deterministic_and_animate() {
        for grid in [Grid { cols: 64, rows: 36 }, Grid { cols: 1, rows: 1 }] {
            for kind in Kind::ALL.into_iter().filter(|kind| !kind.is_live()) {
                let mut a = Effect::new(kind, grid, 421);
                let mut b = Effect::new(kind, grid, 421);
                let mut left = vec![Cell::default(); grid.cols * grid.rows];
                let mut right = left.clone();
                a.step(&mut left);
                b.step(&mut right);
                assert_eq!(left, right, "{}", kind.name());
                let first = left.clone();
                let mut animated = false;
                for _ in 0..180 {
                    a.step(&mut left);
                    b.step(&mut right);
                    assert_eq!(left, right, "{}", kind.name());
                    animated |= left != first;
                }
                if grid.cols > 1 {
                    assert!(animated, "{}", kind.name());
                }
            }
        }
    }
}
