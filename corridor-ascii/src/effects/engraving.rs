//! Color grading for the character-cell scenes. Subject lighting and the quiet
//! exposure behind the clock are painted at cell resolution with the artwork.
use super::Kind;
use crate::config::Theme;

pub(crate) struct Grade {
    pub(crate) shadow: [u8; 3],
    pub(crate) air: [u8; 3],
    pub(crate) ink: [[u8; 3]; 3],
    pub(crate) light: (f32, f32),
}

impl Grade {
    pub(crate) fn for_scene(kind: Kind) -> Self {
        let (shadow, air, ink, light) = match kind {
            Kind::Aurora => (
                [6, 12, 22],
                [15, 32, 49],
                [[135, 155, 236], [86, 188, 198], [154, 223, 177]],
                (0.25, 0.02),
            ),
            Kind::Nebula => (
                [10, 9, 23],
                [33, 24, 58],
                [[187, 131, 215], [117, 153, 241], [237, 180, 143]],
                (0.32, 0.10),
            ),
            Kind::GlyphRain => (
                [6, 13, 23],
                [18, 35, 54],
                [[141, 171, 230], [101, 178, 229], [191, 237, 233]],
                (0.19, 0.08),
            ),
            Kind::Eclipse => (
                [8, 10, 20],
                [32, 25, 43],
                [[244, 179, 105], [245, 196, 160], [152, 144, 217]],
                (0.16, -0.02),
            ),
            Kind::Dunes => (
                [14, 12, 23],
                [49, 31, 41],
                [[242, 173, 118], [227, 119, 105], [158, 133, 186]],
                (0.24, 0.23),
            ),
            Kind::Starfield => (
                [6, 10, 23],
                [17, 26, 51],
                [[174, 201, 255], [101, 163, 238], [247, 203, 151]],
                (0.18, 0.08),
            ),
            Kind::Synthwave => (
                [13, 8, 23],
                [45, 21, 49],
                [[245, 140, 171], [234, 117, 143], [176, 127, 219]],
                (0.10, 0.07),
            ),
            Kind::Matrix => (
                [5, 15, 16],
                [11, 33, 30],
                [[171, 242, 193], [75, 171, 132], [121, 218, 172]],
                (0.22, -0.15),
            ),
            Kind::Plasma => (
                [10, 9, 23],
                [31, 23, 55],
                [[139, 151, 246], [111, 190, 218], [222, 144, 206]],
                (0.25, 0.10),
            ),
            Kind::Lava => (
                [16, 10, 22],
                [44, 21, 36],
                [[249, 167, 107], [203, 92, 113], [179, 123, 191]],
                (0.14, 0.16),
            ),
            Kind::Snow => (
                [7, 14, 27],
                [28, 44, 66],
                [[100, 146, 174], [154, 198, 215], [226, 234, 240]],
                (0.20, 0.12),
            ),
            Kind::Fireworks => (
                [11, 11, 26],
                [37, 27, 55],
                [[234, 172, 103], [177, 154, 232], [227, 142, 171]],
                (0.22, 0.15),
            ),
            Kind::Aquarium => (
                [5, 16, 25],
                [17, 45, 62],
                [[225, 176, 135], [79, 169, 167], [137, 213, 227]],
                (0.39, -0.46),
            ),
            Kind::Dna => (
                [9, 11, 24],
                [28, 32, 58],
                [[139, 213, 234], [173, 144, 228], [235, 159, 189]],
                (0.20, 0.02),
            ),
            _ => unreachable!("only character scenes have an ink grade"),
        };
        Self {
            shadow,
            air,
            ink,
            light,
        }
    }

    pub(crate) fn backdrop(&self, theme: Theme, u: f32, v: f32) -> ([u8; 3], u16) {
        let distance = (u - self.light.0).powi(2) + (v - self.light.1).powi(2) * 0.84;
        let light = (1.0 - 0.69 * distance).max(0.0).powi(2);
        let clock = (1.0 - (u + 0.72).powi(2) * 2.8 - (v + 0.45).powi(2) * 2.2).max(0.0);
        let light = light * (1.0 - 0.42 * clock);
        let shadow = if theme == Theme::Mocha {
            self.shadow
        } else {
            theme.background()
        };
        let air = if theme == Theme::Mocha {
            self.air
        } else {
            theme.accent(63).map(|c| c / 6)
        };
        let bg = std::array::from_fn(|c| {
            (f32::from(shadow[c]) + f32::from(air[c]) * light * 0.61).round() as u8
        });
        (bg, (160.0 + 92.0 * light - 40.0 * clock) as u16)
    }

    pub(crate) fn pigment(&self, theme: Theme, hue: u8) -> [u8; 3] {
        if theme != Theme::Mocha {
            return theme.accent(hue);
        }
        let index = usize::from(hue) / 96;
        let mix = f32::from(hue % 96) / 96.0;
        let a = self.ink[index];
        let b = self.ink[(index + 1).min(2)];
        std::array::from_fn(|c| (f32::from(a[c]) * (1.0 - mix) + f32::from(b[c]) * mix) as u8)
    }
}

pub(super) fn tangent(slope: f32) -> u8 {
    if slope < -0.30 {
        b'/'
    } else if slope > 0.30 {
        b'\\'
    } else {
        b'-'
    }
}
