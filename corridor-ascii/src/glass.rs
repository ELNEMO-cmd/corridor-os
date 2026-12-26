//! Low-resolution wallpaper color for static, screen-aligned glass surfaces.
use image::{ImageEncoder, ImageReader, Rgb, RgbImage, codecs::png::PngEncoder, imageops};
use std::{
    error::Error,
    fs::{self, File},
    io::{self, BufWriter, Write},
    path::Path,
};

fn texture_size(width: u32, height: u32) -> (u32, u32) {
    (width.div_ceil(10), height.div_ceil(10))
}

fn soften(image: &RgbImage, output: impl Write) -> image::ImageResult<()> {
    let softened = imageops::blur(image, 1.65);
    PngEncoder::new(output).write_image(
        softened.as_raw(),
        softened.width(),
        softened.height(),
        image::ExtendedColorType::Rgb8,
    )
}

pub fn photo(path: &Path, width: u32, height: u32) -> Result<(), Box<dyn Error>> {
    let source = ImageReader::open(path)?.with_guessed_format()?.decode()?;
    // swaybg's fill mode centers a cover crop. Crop at source resolution to
    // retain the exact output aspect ratio before reducing to texture size.
    let scale = (f64::from(width) / f64::from(source.width()))
        .max(f64::from(height) / f64::from(source.height()));
    let crop_width = (f64::from(width) / scale).round().max(1.0) as u32;
    let crop_height = (f64::from(height) / scale).round().max(1.0) as u32;
    let crop = source.crop_imm(
        (source.width() - crop_width) / 2,
        (source.height() - crop_height) / 2,
        crop_width,
        crop_height,
    );
    let (width, height) = texture_size(width, height);
    let miniature = crop
        .resize_exact(width, height, imageops::FilterType::Triangle)
        .into_rgb8();
    let mut output = BufWriter::new(io::stdout().lock());
    soften(&miniature, &mut output)?;
    output.flush()?;
    Ok(())
}

pub fn scene(
    connector: &str,
    name: &str,
    (width, height): (u32, u32),
    (logical_width, logical_height): (u32, u32),
    pixels: &[u8],
) -> Result<(), Box<dyn Error>> {
    let Some(runtime) = std::env::var_os("XDG_RUNTIME_DIR") else {
        return Ok(());
    };
    if connector.is_empty()
        || !connector
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'-' | b'_'))
    {
        return Ok(());
    }
    let directory = Path::new(&runtime);
    let path = directory.join(format!("corridor-glass-{connector}-{name}.png"));
    let pending = directory.join(format!(
        ".corridor-glass-{}-{connector}.png",
        std::process::id()
    ));
    let (columns, rows) = texture_size(logical_width, logical_height);
    let miniature = RgbImage::from_fn(columns, rows, |x, y| {
        let grid = 4;
        let mut sum = [0; 3];
        for i in 0..grid {
            for j in 0..grid {
                let px = (x * grid + i) * width / (columns * grid);
                let py = (y * grid + j) * height / (rows * grid);
                let index = ((py * width + px) * 4) as usize;
                let [_, r, g, b] =
                    u32::from_ne_bytes(pixels[index..index + 4].try_into().unwrap()).to_be_bytes();
                for (sum, byte) in sum.iter_mut().zip([r, g, b]) {
                    *sum += u32::from(byte);
                }
            }
        }
        Rgb(sum.map(|value| (value / (grid * grid)) as u8))
    });
    let result = (|| -> Result<(), Box<dyn Error>> {
        let mut output = BufWriter::new(File::create(&pending)?);
        soften(&miniature, &mut output)?;
        output.flush()?;
        fs::rename(&pending, path)?;
        Ok(())
    })();
    if result.is_err() {
        let _ = fs::remove_file(pending);
    }
    result
}
