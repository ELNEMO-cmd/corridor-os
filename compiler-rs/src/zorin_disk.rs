//! Build a synthetic GPT around whole host partition devices.

use serde::Deserialize;
use std::collections::BTreeSet;
use std::fmt::Write as _;
use std::fs::{self, File};
use std::io::Write as _;
use std::path::Path;

const SECTOR: usize = 512;
const ALIGN: u64 = 2048; // sectors per MiB
const ENTRY_COUNT: usize = 128;
const ENTRY_SIZE: usize = 128;
const ARRAY_SECTORS: u64 = (ENTRY_COUNT * ENTRY_SIZE / SECTOR) as u64;
const FIRST_USABLE: u64 = 2 + ARRAY_SECTORS;
const HEADER_SIZE: usize = 92;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Layout {
    disk_sectors: u64,
    sector_size: u64,
    disk_guid: String,
    partitions: Vec<Partition>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Partition {
    device: String,
    start_sector: u64,
    size_sectors: u64,
    type_guid: String,
    unique_guid: String,
    name: String,
    attributes: Attributes,
}

#[derive(Deserialize)]
#[serde(untagged)]
enum Attributes {
    Integer(u64),
    Hex(String),
}

impl Attributes {
    fn bits(&self) -> Result<u64, String> {
        match self {
            Self::Integer(bits) => Ok(*bits),
            Self::Hex(value) => value
                .strip_prefix("0x")
                .and_then(|hex| u64::from_str_radix(hex, 16).ok())
                .ok_or_else(|| format!("invalid GPT attributes {value:?}")),
        }
    }
}

fn guid(field: &str, value: &str) -> Result<[u8; 16], String> {
    let bad = || format!("invalid {field} GUID {value:?}");
    let bytes = value.as_bytes();
    if bytes.len() != 36 {
        return Err(bad());
    }

    let mut hex = [0; 32];
    let mut len = 0;
    for (index, &byte) in bytes.iter().enumerate() {
        if matches!(index, 8 | 13 | 18 | 23) {
            if byte != b'-' {
                return Err(bad());
            }
        } else {
            hex[len] = char::from(byte).to_digit(16).ok_or_else(bad)? as u8;
            len += 1;
        }
    }

    let mut guid = [0; 16];
    for (byte, digits) in guid.iter_mut().zip(hex.as_chunks::<2>().0) {
        *byte = digits[0] << 4 | digits[1];
    }
    if guid == [0; 16] {
        return Err(bad());
    }
    // GPT stores the first three GUID fields in little-endian order.
    guid[..4].reverse();
    guid[4..6].reverse();
    guid[6..8].reverse();
    Ok(guid)
}

fn crc32(bytes: &[u8]) -> u32 {
    // Reflected IEEE CRC-32, updated four bits at a time.
    const TABLE: [u32; 16] = [
        0x00000000, 0x1db71064, 0x3b6e20c8, 0x26d930ac, 0x76dc4190, 0x6b6b51f4, 0x4db26158, 0x5005713c, 0xedb88320,
        0xf00f9344, 0xd6d6a3e8, 0xcb61b38c, 0x9b64c2b0, 0x86d3d2d4, 0xa00ae278, 0xbdbdf21c,
    ];
    let mut crc = !0u32;
    for &byte in bytes {
        crc ^= u32::from(byte);
        crc = (crc >> 4) ^ TABLE[(crc & 0xf) as usize];
        crc = (crc >> 4) ^ TABLE[(crc & 0xf) as usize];
    }
    !crc
}

fn protective_mbr(last_lba: u64) -> [u8; SECTOR] {
    let mut mbr = [0; SECTOR];
    mbr[447..454].copy_from_slice(&[0, 2, 0, 0xee, 0xff, 0xff, 0xff]);
    mbr[454..458].copy_from_slice(&1u32.to_le_bytes());
    mbr[458..462].copy_from_slice(&u32::try_from(last_lba).unwrap_or(u32::MAX).to_le_bytes());
    mbr[510..].copy_from_slice(&[0x55, 0xaa]);
    mbr
}

fn header(
    current: u64,
    alternate: u64,
    array_lba: u64,
    last_usable: u64,
    disk_guid: [u8; 16],
    array_crc: u32,
) -> [u8; SECTOR] {
    let mut h = [0; SECTOR];
    h[..8].copy_from_slice(b"EFI PART");
    h[8..12].copy_from_slice(&0x0001_0000u32.to_le_bytes());
    h[12..16].copy_from_slice(&(HEADER_SIZE as u32).to_le_bytes());
    h[24..32].copy_from_slice(&current.to_le_bytes());
    h[32..40].copy_from_slice(&alternate.to_le_bytes());
    h[40..48].copy_from_slice(&FIRST_USABLE.to_le_bytes());
    h[48..56].copy_from_slice(&last_usable.to_le_bytes());
    h[56..72].copy_from_slice(&disk_guid);
    h[72..80].copy_from_slice(&array_lba.to_le_bytes());
    h[80..84].copy_from_slice(&(ENTRY_COUNT as u32).to_le_bytes());
    h[84..88].copy_from_slice(&(ENTRY_SIZE as u32).to_le_bytes());
    h[88..92].copy_from_slice(&array_crc.to_le_bytes());
    let crc = crc32(&h[..HEADER_SIZE]);
    h[16..20].copy_from_slice(&crc.to_le_bytes());
    h
}

fn validate_device<'a>(device: &'a str, devices: &mut BTreeSet<&'a str>) -> Result<(), String> {
    if device.is_empty() || !device.bytes().all(|byte| byte.is_ascii_graphic()) {
        return Err(format!("invalid device token {device:?}"));
    }
    if !devices.insert(device) {
        return Err(format!("duplicate device {device:?}"));
    }
    Ok(())
}

struct Plan {
    head: Vec<u8>,
    tail: Vec<u8>,
    table: String,
}

impl Layout {
    fn plan(&self, head_device: &str, tail_device: &str) -> Result<Plan, String> {
        if self.sector_size != SECTOR as u64 {
            return Err("sector_size must be 512".into());
        }
        if !(1..=ENTRY_COUNT).contains(&self.partitions.len()) {
            return Err(format!("expected 1 to {ENTRY_COUNT} partitions"));
        }
        let disk_guid = guid("disk", &self.disk_guid)?;
        let mut ids = BTreeSet::new();
        let mut devices = BTreeSet::new();
        validate_device(head_device, &mut devices)?;
        validate_device(tail_device, &mut devices)?;

        let mut host_ranges = Vec::new();
        let mut entries = vec![0; ENTRY_COUNT * ENTRY_SIZE];
        let mut table = format!("0 {ALIGN} linear {head_device} 0\n");
        let mut next = ALIGN;
        let too_large = || "virtual disk size exceeds the supported range".to_string();
        for (partition, entry) in self.partitions.iter().zip(entries.as_chunks_mut::<ENTRY_SIZE>().0) {
            let device = &partition.device;
            validate_device(device, &mut devices)?;
            let start = partition.start_sector;
            let size = partition.size_sectors;
            if start == 0 || !start.is_multiple_of(ALIGN) {
                return Err(format!(
                    "{device}: start sector must be a positive multiple of {ALIGN} for 1 MiB alignment"
                ));
            }
            if size == 0 {
                return Err(format!("{device}: partition size must be positive"));
            }
            let end = start
                .checked_add(size)
                .filter(|&end| end <= self.disk_sectors)
                .ok_or_else(|| format!("{device}: partition exceeds the source disk size"))?;
            host_ranges.push((start, end, device));

            let kind = guid("partition type", &partition.type_guid)?;
            let id = guid("unique partition", &partition.unique_guid)?;
            if !ids.insert(id) {
                return Err(format!("{device}: duplicate unique partition GUID"));
            }

            let padding = (ALIGN - next % ALIGN) % ALIGN;
            let first = next.checked_add(padding).ok_or_else(too_large)?;
            if padding != 0 {
                writeln!(table, "{next} {padding} zero").unwrap();
            }
            next = first.checked_add(size).ok_or_else(too_large)?;
            writeln!(table, "{first} {size} linear {device} 0").unwrap();

            entry[..16].copy_from_slice(&kind);
            entry[16..32].copy_from_slice(&id);
            entry[32..40].copy_from_slice(&first.to_le_bytes());
            entry[40..48].copy_from_slice(&(next - 1).to_le_bytes());
            entry[48..56].copy_from_slice(&partition.attributes.bits()?.to_le_bytes());
            for (index, code) in partition.name.encode_utf16().enumerate() {
                let offset = 56 + 2 * index;
                if code == 0 || offset >= ENTRY_SIZE {
                    return Err(format!(
                        "{device}: GPT name must fit in 36 UTF-16 code units without NUL"
                    ));
                }
                entry[offset..offset + 2].copy_from_slice(&code.to_le_bytes());
            }
        }
        host_ranges.sort_unstable_by_key(|range| range.0);
        for pair in host_ranges.windows(2) {
            if pair[0].1 > pair[1].0 {
                return Err(format!("source partitions {} and {} overlap", pair[0].2, pair[1].2));
            }
        }

        writeln!(table, "{next} {ALIGN} linear {tail_device} 0").unwrap();
        let sectors = next
            .checked_add(ALIGN)
            .filter(|&sectors| sectors <= i64::MAX as u64 / SECTOR as u64)
            .ok_or_else(too_large)?;
        let last = sectors - 1;
        let backup_array = last - ARRAY_SECTORS;
        let last_usable = backup_array - 1;
        let array_crc = crc32(&entries);

        let image_size = ALIGN as usize * SECTOR;
        let mut head = vec![0; image_size];
        head[..SECTOR].copy_from_slice(&protective_mbr(last));
        head[SECTOR..2 * SECTOR].copy_from_slice(&header(1, last, 2, last_usable, disk_guid, array_crc));
        head[2 * SECTOR..2 * SECTOR + entries.len()].copy_from_slice(&entries);

        let mut tail = vec![0; image_size];
        let backup_header_offset = image_size - SECTOR;
        tail[backup_header_offset - entries.len()..backup_header_offset].copy_from_slice(&entries);
        tail[backup_header_offset..].copy_from_slice(&header(last, 1, backup_array, last_usable, disk_guid, array_crc));
        Ok(Plan { head, tail, table })
    }
}

impl Plan {
    fn write(&self, dir: &Path) -> std::io::Result<()> {
        fs::create_dir_all(dir)?;
        let mut created = Vec::new();
        let result = (|| {
            for (name, contents) in [
                ("head.img", self.head.as_slice()),
                ("tail.img", self.tail.as_slice()),
                ("dm.table", self.table.as_bytes()),
            ] {
                let path = dir.join(name);
                let mut file = File::create_new(&path)?;
                created.push(path);
                file.write_all(contents)?;
            }
            Ok(())
        })();
        if result.is_err() {
            for path in created {
                let _ = fs::remove_file(path);
            }
        }
        result
    }
}

pub fn run(args: &[String]) -> Result<(), String> {
    let [plan, input, options @ ..] = args else {
        return Err("expected zorin-disk plan INPUT".into());
    };
    if plan != "plan" || input.starts_with('-') {
        return Err("expected zorin-disk plan INPUT".into());
    }
    let (mut dir, mut head, mut tail) = (None, None, None);
    let mut options = options.iter();
    while let Some(flag) = options.next() {
        let slot = match flag.as_str() {
            "--out-dir" => &mut dir,
            "--head-device" => &mut head,
            "--tail-device" => &mut tail,
            _ => return Err(format!("unknown option {flag}")),
        };
        if slot.is_some() {
            return Err(format!("duplicate option {flag}"));
        }
        *slot = Some(
            options
                .next()
                .filter(|value| !value.is_empty() && !value.starts_with("--"))
                .ok_or_else(|| format!("expected a value for {flag}"))?,
        );
    }
    let (Some(dir), Some(head), Some(tail)) = (dir, head, tail) else {
        return Err("expected --out-dir, --head-device and --tail-device".into());
    };

    let source = fs::read_to_string(input).map_err(|e| format!("{input}: {e}"))?;
    let layout: Layout = if source.trim_start().starts_with('{') {
        serde_json::from_str(&source).map_err(|e| format!("{input}: {e}"))?
    } else {
        toml::from_str(&source).map_err(|e| format!("{input}: {e}"))?
    };
    layout
        .plan(head, tail)?
        .write(Path::new(dir))
        .map_err(|e| format!("{dir}: {e}"))
}
