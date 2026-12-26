//! Corridor OS configuration compiler.
//!
//! corridor.toml + host snapshot -> validated per-door QEMU argv, vCPU pinning,
//! VFIO/hugepage needs and the corridor kernel cmdline. Pure functions; no side effects.

use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use toml::{Table, Value};

pub mod control;
pub mod zorin_disk;

/// '0-3,12-15' -> [0, 1, 2, 3, 12, 13, 14, 15]
pub fn parse_cpulist(s: &str) -> Result<Vec<i64>, String> {
    let int = |x: &str| x.trim().parse::<i64>().map_err(|_| format!("bad cpu list {s:?}"));
    let mut out = Vec::new();
    for part in s.trim().split(',').filter(|p| !p.is_empty()) {
        let (a, b) = part.split_once('-').unwrap_or((part, ""));
        let a = int(a)?;
        let b = if b.is_empty() { a } else { int(b)? };
        out.extend(a..=b);
    }
    out.sort();
    Ok(out)
}

/// Field order is alphabetical so the JSON matches Python's `sort_keys=True`.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Host {
    pub bridges: Vec<String>,                // PCI addresses with class 0x0604xx
    pub clusters: Vec<Vec<i64>>,             // logical CPUs sharing one L3, sorted by first CPU
    pub iommu_groups: BTreeMap<String, i64>, // PCI address -> IOMMU group
    pub mem_total: u64,                      // bytes
    pub pci_ids: BTreeMap<String, String>,   // PCI address -> "vendor:device"
    pub siblings: BTreeMap<i64, Vec<i64>>,   // cpu -> its SMT sibling list (incl. itself)
}

impl Host {
    pub fn to_json(&self) -> String {
        to_json_indent1(self)
    }

    pub fn from_json(s: &str) -> Result<Host, String> {
        serde_json::from_str(s).map_err(|e| format!("host snapshot: {e}"))
    }
}

/// `json.dumps(x, indent=1)`
fn to_json_indent1<T: Serialize>(x: &T) -> String {
    let mut buf = Vec::new();
    let mut ser = serde_json::Serializer::with_formatter(&mut buf, serde_json::ser::PrettyFormatter::with_indent(b" "));
    x.serialize(&mut ser).expect("serializing plain data cannot fail");
    String::from_utf8(buf).expect("serde_json writes UTF-8")
}

fn read(p: &Path) -> Result<String, String> {
    fs::read_to_string(p).map_err(|e| format!("{}: {e}", p.display()))
}

/// Entries of a directory, or an empty list if it does not exist (like Path.glob).
fn entries(p: &Path) -> Vec<PathBuf> {
    fs::read_dir(p)
        .map(|rd| rd.flatten().map(|e| e.path()).collect())
        .unwrap_or_default()
}

fn name(p: &Path) -> String {
    p.file_name().unwrap_or_default().to_string_lossy().into_owned()
}

pub fn read_host(root: &Path) -> Result<Host, String> {
    let mut clusters = BTreeSet::new();
    let mut siblings = BTreeMap::new();
    for c in entries(&root.join("sys/devices/system/cpu")) {
        // glob "cpu[0-9]*"
        let Some(num) = name(&c)
            .strip_prefix("cpu")
            .filter(|n| n.starts_with(|ch: char| ch.is_ascii_digit()))
            .map(str::to_owned)
        else {
            continue;
        };
        let n: i64 = num
            .parse()
            .map_err(|_| format!("{}: bad cpu directory name", c.display()))?;
        clusters.insert(parse_cpulist(&read(&c.join("cache/index3/shared_cpu_list"))?)?);
        siblings.insert(n, parse_cpulist(&read(&c.join("topology/thread_siblings_list"))?)?);
    }

    let mut iommu_groups = BTreeMap::new();
    for g in entries(&root.join("sys/kernel/iommu_groups")) {
        for dev in entries(&g.join("devices")) {
            let n = name(&g)
                .parse()
                .map_err(|_| format!("{}: bad IOMMU group name", g.display()))?;
            iommu_groups.insert(name(&dev), n);
        }
    }

    let pci = root.join("sys/bus/pci/devices");
    let mut devs = fs::read_dir(&pci)
        .map_err(|e| format!("{}: {e}", pci.display()))?
        .flatten()
        .map(|e| e.path())
        .collect::<Vec<_>>();
    devs.sort();
    let (mut bridges, mut pci_ids) = (Vec::new(), BTreeMap::new());
    for dev in devs {
        if read(&dev.join("class"))?.trim().starts_with("0x0604") {
            bridges.push(name(&dev));
        }
        let id = |f: &str| read(&dev.join(f)).map(|s| s.trim().get(2..).unwrap_or_default().to_owned());
        pci_ids.insert(name(&dev), format!("{}:{}", id("vendor")?, id("device")?));
    }

    let meminfo = root.join("proc/meminfo");
    let mem_kb: u64 = read(&meminfo)?
        .lines()
        .find(|l| l.starts_with("MemTotal:"))
        .and_then(|l| l.split_whitespace().nth(1)?.parse().ok())
        .ok_or_else(|| format!("{}: no MemTotal", meminfo.display()))?;
    Ok(Host {
        clusters: clusters.into_iter().collect(),
        siblings,
        iommu_groups,
        bridges,
        pci_ids,
        mem_total: mem_kb * 1024,
    })
}

// --- config -----------------------------------------------------------------

pub const CORRIDOR_RESERVE: u64 = 1 << 30;

#[derive(Debug)]
pub struct ConfigError(pub String);

/// Python `repr()` of a str, for error messages.
/// shortcut: escapes quotes, backslash and ASCII control chars only (not other non-printables); fine for config text.
fn py_str_repr(s: &str) -> String {
    let q = if s.contains('\'') && !s.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(q);
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c == q => out.extend(['\\', c]),
            c if (c as u32) < 0x20 || c == '\x7f' => out.push_str(&format!("\\x{:02x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push(q);
    out
}

/// Python `repr()` of an optional TOML value (`None` when missing).
fn py_repr(v: Option<&Value>) -> String {
    match v {
        None => "None".into(),
        Some(Value::String(s)) => py_str_repr(s),
        Some(Value::Boolean(b)) => if *b { "True" } else { "False" }.into(),
        Some(v) => v.to_string(),
    }
}

/// Python `str(list)` of numbers: `[1, 2]`.
fn py_list<T: std::fmt::Display>(v: &[T]) -> String {
    format!("[{}]", v.iter().map(T::to_string).collect::<Vec<_>>().join(", "))
}

/// Python `bool(x)` of a TOML value.
fn bad_size(repr: String, key: &str) -> ConfigError {
    ConfigError(format!("{key}: bad size {repr} (use e.g. 512M, 16G)"))
}

/// `^\d+[KMG]$` -> bytes. shortcut: ASCII digits only (Python's \d also takes other Unicode digits).
pub fn parse_size(s: &str, key: &str) -> Result<u64, ConfigError> {
    let unit = match s.as_bytes().last() {
        Some(b'K') => 1 << 10,
        Some(b'M') => 1 << 20,
        Some(b'G') => 1 << 30,
        _ => return Err(bad_size(py_str_repr(s), key)),
    };
    let num = &s[..s.len() - 1];
    if num.is_empty() || !num.bytes().all(|b| b.is_ascii_digit()) {
        return Err(bad_size(py_str_repr(s), key));
    }
    // overflow (> 16 EiB) is a bad size here; Python would accept it and fail validation instead
    num.parse::<u64>()
        .ok()
        .and_then(|n| n.checked_mul(unit))
        .ok_or_else(|| bad_size(py_str_repr(s), key))
}

#[derive(Debug, Clone, PartialEq)]
pub struct Door {
    pub name: String,
    pub cpus: Vec<i64>,
    pub mem: u64,
    pub mem_max: u64,
    pub mem_kind: String, // "fixed" | "virtio-mem"
    pub disk: String,
    pub os: String, // "linux" | "windows"
    pub grow_cpus: Vec<i64>,
    pub vfio: Vec<String>,
    pub vfio_ids: BTreeMap<String, String>, // configured PCI address -> "vendor:device"
    pub gpu: Option<String>,
    pub display: Option<String>,
    pub tpm: bool,
    pub usb_gamepads: bool,
    /// May the eGPU go to this door while Windows does not hold it.
    pub egpu_when_free: bool,
    pub autostart: bool,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Config {
    pub corridor_cpus: Vec<i64>,
    pub battery_charge_limit: u8,
    pub doors: Vec<Door>,
}

fn cpu_list(v: &Value, key: &str) -> Result<Vec<i64>, ConfigError> {
    let mut out = v
        .as_array()
        .and_then(|a| a.iter().map(Value::as_integer).collect::<Option<Vec<_>>>())
        .ok_or_else(|| ConfigError(format!("{key}: must be a list of cpu numbers")))?;
    out.sort();
    Ok(out)
}

fn door_from(name: &str, t: &Value) -> Result<Door, ConfigError> {
    let k = format!("door.{name}");
    let t = t
        .as_table()
        .ok_or_else(|| ConfigError(format!("{k}: must be a table")))?;
    let get = |key: &str| t.get(key).ok_or_else(|| ConfigError(format!("{k}: missing {key}")));
    let (cpus, mem, disk) = (get("cpus")?, get("memory")?, get("disk")?);
    let (base, grow) = match cpus {
        Value::Table(c) => (
            c.get("base")
                .ok_or_else(|| ConfigError(format!("{k}.cpus: missing base")))?,
            c.get("grow"),
        ),
        v => (v, None),
    };
    let cpus = cpu_list(base, &format!("{k}.cpus"))?;
    // Python crashes on this later (IndexError in qemu_argv); a clean error is kinder
    if cpus.is_empty() {
        return Err(ConfigError(format!("{k}.cpus: must not be empty")));
    }
    let grow_cpus = grow
        .map(|g| cpu_list(g, &format!("{k}.cpus.grow")))
        .transpose()?
        .unwrap_or_default();

    let mem = mem
        .as_table()
        .ok_or_else(|| ConfigError(format!("{k}.memory: must be a table")))?;
    let kind = mem.get("kind");
    let mem_kind = match kind.and_then(Value::as_str) {
        Some(m @ ("fixed" | "virtio-mem")) => m.to_owned(),
        Some("hugepages-1G") => {
            return Err(ConfigError(format!(
                "{k}.memory.kind: \"hugepages-1G\" is gone, use \"fixed\" \
                 (THP-backed RAM; VFIO cannot long-term pin hugetlb CMA pages)"
            )));
        }
        _ => {
            return Err(ConfigError(format!(
                "{k}.memory.kind: must be fixed or virtio-mem, got {}",
                py_repr(kind)
            )));
        }
    };
    let size = |field: &str| {
        let key = format!("{k}.memory.{field}");
        let n = match mem.get(field) {
            Some(Value::String(s)) => parse_size(s, &key)?,
            v => return Err(bad_size(py_repr(v), &key)),
        };
        if n == 0 {
            return Err(ConfigError(format!("{key}: must be above 0")));
        }
        // QEMU memory backends and virtio-mem blocks want 2 MiB granularity
        if n % (2 << 20) != 0 {
            return Err(ConfigError(format!("{key}: must be a multiple of 2M")));
        }
        Ok(n)
    };
    let (lo, hi) = if mem_kind == "fixed" {
        if !mem.contains_key("size") || mem.contains_key("base") || mem.contains_key("grow_to") {
            return Err(ConfigError(format!(
                "{k}.memory: fixed memory takes size = \"...\" only"
            )));
        }
        let s = size("size")?;
        (s, s)
    } else {
        if mem.contains_key("size") {
            return Err(ConfigError(format!(
                "{k}.memory: virtio-mem memory takes base and grow_to, not size"
            )));
        }
        let (base, grow_to) = (size("base")?, size("grow_to")?);
        if base >= grow_to {
            return Err(ConfigError(format!(
                "{k}.memory.grow_to: {} must be above base {} (use kind = \"fixed\" for a fixed size)",
                sz(grow_to),
                sz(base)
            )));
        }
        (base, grow_to)
    };
    let os = match t.get("os").map(Value::as_str) {
        None => "linux",
        Some(Some(o @ ("linux" | "windows"))) => o,
        _ => return Err(ConfigError(format!("{k}.os: must be linux or windows"))),
    };
    let disk = disk
        .as_str()
        .ok_or_else(|| ConfigError(format!("{k}.disk: must be a string")))?;
    let vfio = match t.get("vfio") {
        None => vec![],
        Some(v) => v
            .as_array()
            .and_then(|a| a.iter().map(|x| x.as_str().map(str::to_owned)).collect())
            .ok_or_else(|| ConfigError(format!("{k}.vfio: must be a list of PCI addresses")))?,
    };
    let vfio_ids = match t.get("vfio_ids") {
        None => BTreeMap::new(),
        Some(v) => v
            .as_table()
            .and_then(|ids| {
                ids.iter()
                    .map(|(address, id)| Some((address.clone(), id.as_str()?.to_ascii_lowercase())))
                    .collect()
            })
            .ok_or_else(|| ConfigError(format!("{k}.vfio_ids: must map PCI addresses to vendor:device IDs")))?,
    };
    let text = |key: &str| t.get(key).and_then(Value::as_str).map(str::to_owned);
    let flag = |key: &str, default: bool| match t.get(key) {
        None => Ok(default),
        Some(Value::Boolean(b)) => Ok(*b),
        Some(_) => Err(ConfigError(format!("{k}.{key}: must be true or false"))),
    };
    Ok(Door {
        name: name.to_owned(),
        cpus,
        grow_cpus,
        mem: lo,
        mem_max: hi,
        mem_kind,
        disk: disk.to_owned(),
        os: os.to_owned(),
        vfio,
        vfio_ids,
        gpu: text("gpu"),
        display: text("display"),
        tpm: flag("tpm", false)?,
        usb_gamepads: flag("usb_gamepads", false)?,
        egpu_when_free: flag("egpu_when_free", true)?,
        autostart: flag("autostart", false)?,
    })
}

pub fn load_config(path: &Path) -> Result<Config, ConfigError> {
    let at = |m: &dyn std::fmt::Display| ConfigError(format!("{}: {m}", path.display()));
    let text = fs::read_to_string(path).map_err(|e| match e.raw_os_error() {
        // Python's OSError text: "[Errno 2] No such file or directory: 'c.toml'"
        Some(n) => ConfigError(format!(
            "[Errno {n}] {}: {}",
            e.to_string().trim_end_matches(&format!(" (os error {n})")),
            py_str_repr(&path.display().to_string())
        )),
        None => at(&e),
    })?;
    let data: Table = text.parse().map_err(|e: toml::de::Error| {
        // one line, like tomllib: "<message> (at line L, column C)"
        let msg = e.message().trim().replace('\n', " ");
        match e.span() {
            Some(sp) => {
                let before = &text[..sp.start];
                let col = before.chars().rev().take_while(|&c| c != '\n').count() + 1;
                at(&format!(
                    "{msg} (at line {}, column {col})",
                    before.matches('\n').count() + 1
                ))
            }
            None => at(&msg),
        }
    })?;
    let corridor = data.get("corridor").and_then(Value::as_table);
    let corridor_cpus = match corridor.and_then(|c| c.get("cpus")) {
        Some(v) => cpu_list(v, "corridor.cpus")?,
        None => return Err(ConfigError("corridor: missing cpus".into())),
    };
    let battery_charge_limit = match corridor.and_then(|c| c.get("battery_charge_limit")) {
        None => 80,
        Some(value) => value
            .as_integer()
            .filter(|limit| (1..=100).contains(limit))
            .map(|limit| limit as u8)
            .ok_or_else(|| ConfigError("corridor.battery_charge_limit: must be an integer from 1 to 100".into()))?,
    };
    let doors = match data.get("door").and_then(Value::as_table) {
        Some(t) => t.iter().map(|(n, t)| door_from(n, t)).collect::<Result<Vec<_>, _>>()?,
        None => vec![],
    };
    if doors.is_empty() {
        return Err(ConfigError("no [door.*] sections".into()));
    }
    Ok(Config {
        corridor_cpus,
        battery_charge_limit,
        doors,
    })
}

/// Becomes tap "cor-<name>", IFNAMSIZ 15: `[a-z0-9][a-z0-9-]{0,10}`.
fn valid_door_name(n: &str) -> bool {
    let b = n.as_bytes();
    (1..=11).contains(&b.len())
        && b.iter()
            .enumerate()
            .all(|(i, &c)| c.is_ascii_lowercase() || c.is_ascii_digit() || (i > 0 && c == b'-'))
}

pub fn validate(cfg: &Config, host: &Host) -> Vec<String> {
    let mut errs = Vec::new();
    if cfg.corridor_cpus.is_empty() {
        errs.push("corridor: needs at least one core for the host".to_owned());
    }
    let mut owners: Vec<(&str, &Vec<i64>)> = vec![("corridor", &cfg.corridor_cpus)];
    owners.extend(cfg.doors.iter().map(|d| (d.name.as_str(), &d.cpus)));

    let mut seen: BTreeMap<i64, &str> = BTreeMap::new();
    for &(owner, cpus) in &owners {
        for c in cpus {
            if !host.siblings.contains_key(c) {
                errs.push(format!("{owner}: cpu {c} does not exist on this host"));
            } else if let Some(o) = seen.get(c) {
                errs.push(format!("cpu {c} is owned by both {o} and {owner}"));
            } else {
                seen.insert(*c, owner);
            }
            if host.siblings.contains_key(c) && !host.clusters.iter().any(|cl| cl.contains(c)) {
                errs.push(format!("{owner}: cpu {c} is in no L3 cluster of the host snapshot"));
            }
            for s in host.siblings.get(c).into_iter().flatten() {
                if !cpus.contains(s) {
                    errs.push(format!(
                        "{owner}: SMT sibling {s} of cpu {c} must be owned by {owner} too"
                    ));
                }
            }
        }
    }

    let mut vfio_owner: BTreeMap<&str, &str> = BTreeMap::new();
    let mut disk_owner: BTreeMap<&str, &str> = BTreeMap::new();
    for (i, d) in cfg.doors.iter().enumerate() {
        let n = &d.name;
        if n == "corridor" {
            errs.push("door name 'corridor' is reserved for the host".to_owned());
        }
        // QEMU splits -drive on ',': keep the path a single plain absolute path
        if !d.disk.starts_with('/') || d.disk.chars().any(|c| c == ',' || c.is_control()) {
            errs.push(format!(
                "{n}: disk {}: must be an absolute path without ',' or control characters",
                py_str_repr(&d.disk)
            ));
        }
        if let Some(o) = disk_owner.insert(&d.disk, n) {
            errs.push(format!("disk {} is used by both {o} and {n}", d.disk));
        }
        if !valid_door_name(n) {
            errs.push(format!("door name {}: use 1-11 chars of a-z, 0-9, '-'", py_str_repr(n)));
        }
        for dev in &d.vfio {
            if let Some(o) = vfio_owner.insert(dev, n) {
                errs.push(format!("vfio device {dev} is assigned to both {o} and {n}"));
            }
        }
        if d.os == "windows" {
            let mine: BTreeSet<_> = d.cpus.iter().collect();
            let per: Vec<usize> = (host.clusters.iter())
                .map(|cl| cl.iter().collect::<BTreeSet<_>>().intersection(&mine).count())
                .filter(|&n| n > 0)
                .collect();
            if per.iter().collect::<BTreeSet<_>>().len() > 1 {
                errs.push(format!(
                    "{n}: unequal cores per cluster {} (one die per cluster)",
                    py_list(&per)
                ));
            }
        }
        if !d.grow_cpus.is_empty() {
            let mut other: Vec<i64> = cfg
                .doors
                .iter()
                .enumerate()
                .filter(|&(j, _)| j != i)
                .flat_map(|(_, o)| o.cpus.clone())
                .collect();
            other.sort();
            if d.grow_cpus != other {
                errs.push(format!(
                    "{n}: grow cpus {} must equal the other doors' cpus {}",
                    py_list(&d.grow_cpus),
                    py_list(&other)
                ));
            }
        }
        for dev in &d.vfio {
            if !host.pci_ids.contains_key(dev) {
                errs.push(format!("{n}: vfio device {dev} has no PCI id in the host snapshot"));
            }
            let Some(g) = host.iommu_groups.get(dev) else {
                errs.push(format!("{n}: vfio device {dev} not found or has no IOMMU group"));
                continue;
            };
            for (m, mg) in &host.iommu_groups {
                if mg == g && !d.vfio.contains(m) && !host.bridges.contains(m) {
                    errs.push(format!(
                        "{n}: {m} shares IOMMU group {g} with {dev} but is not assigned to {n}"
                    ));
                }
            }
        }
        // u128: Python ints do not overflow
        if d.mem_max as u128 + CORRIDOR_RESERVE as u128 > host.mem_total as u128 {
            errs.push(format!(
                "{n}: memory max {} MiB + corridor exceeds host {} MiB",
                d.mem_max >> 20,
                host.mem_total >> 20
            ));
        }
    }

    let start = cfg.doors.iter().map(|d| d.mem as u128).sum::<u128>() + CORRIDOR_RESERVE as u128;
    if start > host.mem_total as u128 {
        errs.push(format!(
            "memory: doors' starting memory + corridor = {} MiB exceeds host {} MiB",
            start >> 20,
            host.mem_total >> 20
        ));
    }
    errs
}

// --- QEMU -------------------------------------------------------------------

const RUN: &str = "/run/corridor";
const OVMF: &str = "/usr/share/edk2/ovmf"; // Fedora edk2-ovmf; verified in Plan 2

const HYPERV: &str = "hv-relaxed,hv-vapic,hv-spinlocks=0x1fff,hv-vpindex,hv-runtime,hv-synic,hv-stimer,\
hv-stimer-direct,hv-time,hv-frequencies,hv-reset,hv-tlbflush,hv-tlbflush-ext,hv-ipi,hv-xmm-input,hv-avic,\
hv-no-nonarch-coresharing=on";

fn sz(n: u64) -> String {
    if n.is_multiple_of(1 << 30) {
        format!("{}G", n >> 30)
    } else {
        format!("{}M", n >> 20)
    }
}

pub const NATIVE_CONTEXT_HOSTMEM: u64 = 8 << 30;
pub const NATIVE_CONTEXT_GPU: &str = "virtio-gpu-gl-pci,hostmem=8G,blob=on,drm_native_context=on";
// Virgl accelerates guest OpenGL without the hostmem BAR that VFIO tries to DMA-map.
pub const VFIO_DESKTOP_GPU: &str = "virtio-gpu-gl-pci,blob=off";
pub const ZORIN_DISPLAY: &str = "sdl,gl=on";

/// `vec!` of Strings from &str / String items.
macro_rules! sv {
    ($($x:expr),* $(,)?) => { vec![$($x.to_string()),*] };
}

/// vCPU index -> host CPU. QEMU numbers threads fastest, so SMT siblings sit at 2k, 2k+1.
/// Panics on a cpu missing from the host; run `validate` first.
pub fn pinning(door: &Door, host: &Host) -> Vec<i64> {
    let mut out = Vec::new();
    for &c in door.cpus.iter().chain(&door.grow_cpus) {
        if !out.contains(&c) {
            out.push(c);
            out.extend(host.siblings[&c].iter().filter(|&&s| s != c));
        }
    }
    out
}

/// Panics on a cpu missing from the host; run `validate` first.
pub fn qemu_argv(door: &Door, cfg: &Config, host: &Host) -> Vec<String> {
    let n = &door.name;
    let threads = host.siblings[&door.cpus[0]].len();
    let (vcpus, maxcpus) = (door.cpus.len(), door.cpus.len() + door.grow_cpus.len());
    let smp = if door.os == "windows" {
        let dies = host
            .clusters
            .iter()
            .filter(|cl| cl.iter().any(|c| door.cpus.contains(c)))
            .count();
        format!(
            "{vcpus},sockets=1,dies={dies},cores={},threads={threads}",
            vcpus / threads / dies
        )
    } else {
        let max = if door.grow_cpus.is_empty() {
            String::new()
        } else {
            format!(",maxcpus={maxcpus}")
        };
        format!("{vcpus}{max},sockets=1,cores={},threads={threads}", maxcpus / threads)
    };

    // both kinds put base RAM on an explicit backend mem0
    let machine = "q35,accel=kvm,memory-backend=mem0";
    let mem = if door.mem_kind == "fixed" {
        // THP-backed, not hugetlb: VFIO cannot long-term pin hugetlb CMA pages
        sv![
            "-m",
            sz(door.mem),
            "-object",
            format!("memory-backend-ram,id=mem0,size={},prealloc=on", sz(door.mem))
        ]
    } else {
        sv![
            "-m",
            format!("{},slots=1,maxmem={}", sz(door.mem), sz(door.mem_max)),
            // memfd: native-context blobs / udmabuf need it
            "-object",
            format!("memory-backend-memfd,id=mem0,size={}", sz(door.mem)),
            "-object",
            format!(
                "memory-backend-memfd,id=vmem0,size={},reserve=off",
                sz(door.mem_max - door.mem)
            ),
            "-device",
            "virtio-mem-pci,id=vm0,memdev=vmem0,requested-size=0",
        ]
    };

    let win = door.os == "windows";
    let audio = if n == "zorin" && !win {
        // Give Zorin playback more jitter headroom and refill it every 5 ms.
        // 30 ms preserves the Pulse capture buffer ceiling at this timer period.
        "pa,id=snd,timer-period=5000,in.latency=30000,out.latency=50000,out.frequency=48000"
    } else {
        "pa,id=snd,in.latency=20000,out.latency=20000"
    };
    // Keep an explicit Hyper-V feature list for a stable guest interface.
    // hv-avic allows AVIC to operate with SynIC enabled.
    let cpu = if win {
        format!("host,topoext=on,{HYPERV}")
    } else {
        "host,topoext=on".to_string()
    };
    let code = if door.tpm {
        "OVMF_CODE.secboot.fd"
    } else {
        "OVMF_CODE.fd"
    };
    let cid = 3 + cfg.doors.iter().position(|d| d == door).expect("door belongs to cfg");
    let mut a = sv![
        "qemu-system-x86_64",
        "-name",
        n,
        "-nodefaults",
        "-machine",
        machine,
        "-global",
        "kvm-pit.lost_tick_policy=discard", // PIT reinject (the default) inhibits AVIC
        "-cpu",
        cpu,
        "-smp",
        smp
    ];
    a.extend(mem);
    a.extend(sv![
        "-drive",
        format!("if=pflash,format=raw,readonly=on,file={OVMF}/{code}"),
        "-drive",
        format!("if=pflash,format=raw,file=/var/lib/corridor/{n}.vars.fd"),
        "-qmp",
        format!("unix:{RUN}/{n}.qmp,server=on,wait=off"),
        "-chardev",
        format!("socket,id=qga,path={RUN}/{n}.qga,server=on,wait=off"),
        "-device",
        "virtio-serial-pci",
        "-device",
        "virtserialport,chardev=qga,name=org.qemu.guest_agent.0",
        "-device",
        format!("vhost-vsock-pci,guest-cid={cid}"),
        "-object",
        "iothread,id=io0",
        "-drive",
        format!("file={},if=none,id=d0,format=raw,cache=none,aio=io_uring", door.disk),
        "-device",
        "virtio-blk-pci,drive=d0,iothread=io0,bootindex=0",
        "-netdev",
        format!("tap,id=n0,ifname=cor-{n},script=no,downscript=no,vhost=on"),
        "-device",
        "virtio-net-pci,netdev=n0",
        "-audiodev",
        audio,
        "-device",
        "pcie-root-port,id=rp_hp,chassis=1,slot=1", // spare slot for eGPU hot-plug
        "-device",
        "ich9-intel-hda",
        "-device",
        "hda-micro,audiodev=snd",
    ]);
    if door.usb_gamepads {
        a.extend(sv!["-device", "qemu-xhci,id=usb0"]);
    }
    if !door.vfio.is_empty() {
        a.extend(sv!["-device", "pcie-root-port,id=rp_gpu,chassis=2,slot=2"]);
        for (i, dev) in door.vfio.iter().enumerate() {
            let mf = if i == 0 { ",multifunction=on" } else { "" };
            a.extend(sv![
                "-device",
                format!("vfio-pci,host={dev},bus=rp_gpu,addr=0x0.{i}{mf}")
            ]);
        }
    }
    if door.tpm {
        a.extend(sv![
            "-chardev",
            format!("socket,id=chrtpm,path={RUN}/{n}.swtpm"),
            "-tpmdev",
            "emulator,id=tpm0,chardev=chrtpm",
            "-device",
            "tpm-crb,tpmdev=tpm0",
        ]);
    }
    if matches!(door.display.as_deref(), Some("looking-glass" | "looking-glass-kvmfr")) {
        let frame_path = if door.display.as_deref() == Some("looking-glass-kvmfr") {
            "/dev/kvmfr0"
        } else {
            LOOKING_GLASS_SHM
        };
        a.extend(sv![
            "-display",
            "none",
            "-vga",
            "none",
            "-object",
            format!("memory-backend-file,id=lg,share=on,mem-path={frame_path},size=128M"),
            "-device",
            "ivshmem-plain,memdev=lg",
            "-device",
            "virtio-keyboard-pci",
            "-device",
            "virtio-mouse-pci",
            "-spice",
            format!("unix=on,addr={LOOKING_GLASS_SPICE},disable-ticketing=on,disable-copy-paste=on,disable-agent-file-xfer=on"),
        ]);
    } else if door.gpu.as_deref() == Some("igpu-native-context") {
        let device = if door.vfio.is_empty() {
            NATIVE_CONTEXT_GPU
        } else {
            VFIO_DESKTOP_GPU
        };
        a.extend(sv![
            "-device",
            device,
            "-device",
            "virtio-keyboard-pci",
            "-device",
            "virtio-tablet-pci",
            "-display",
            ZORIN_DISPLAY
        ]);
    } else {
        a.extend(sv!["-display", "none"]);
    }
    if win {
        // A warm reboot with the vfio eGPU hangs Windows boot; corridord cold-starts it instead.
        a.extend(sv!["-action", "reboot=shutdown"]);
    }
    a
}

pub const LOOKING_GLASS_SHM: &str = "/run/corridor-display/windows.shm";
pub const LOOKING_GLASS_SPICE: &str = "/run/corridor-display/windows.spice";

// --- kernel cmdline + CLI ---------------------------------------------------

/// [0,1,2,3,12,13] -> '0-3,12-13'
pub fn format_cpulist(cpus: &[i64]) -> String {
    let cs: Vec<i64> = cpus.iter().copied().collect::<BTreeSet<_>>().into_iter().collect();
    let mut parts = Vec::new();
    let mut i = 0;
    while i < cs.len() {
        let mut j = i;
        while j + 1 < cs.len() && cs[j + 1] == cs[j] + 1 {
            j += 1;
        }
        parts.push(if i == j {
            cs[i].to_string()
        } else {
            format!("{}-{}", cs[i], cs[j])
        });
        i = j + 1;
    }
    parts.join(",")
}

/// Panics on a vfio device missing from `host.pci_ids`; run `validate` first.
pub fn kernel_cmdline(cfg: &Config, host: &Host) -> String {
    let mut ids: Vec<&str> = Vec::new();
    for dev in cfg.doors.iter().flat_map(|d| &d.vfio) {
        let id = host.pci_ids[dev].as_str();
        if !ids.contains(&id) {
            ids.push(id);
        }
    }
    let mut parts = sv!["iommu=pt"]; // the AMD IOMMU is on by default; "amd_iommu=on" is not a valid value
    if !ids.is_empty() {
        parts.push(format!("vfio-pci.ids={}", ids.join(",")));
    }
    let door_cpus: Vec<i64> = cfg.doors.iter().flat_map(|d| d.cpus.clone()).collect();
    parts.push(format!("irqaffinity={}", format_cpulist(&cfg.corridor_cpus)));
    parts.push(format!("rcu_nocbs={}", format_cpulist(&door_cpus)));
    let fixed_cpus: Vec<i64> = cfg
        .doors
        .iter()
        .filter(|d| d.mem_kind == "fixed")
        .flat_map(|d| d.cpus.clone())
        .collect();
    if !fixed_cpus.is_empty() {
        parts.push(format!("nohz_full={}", format_cpulist(&fixed_cpus)));
    }
    // Fedora defaults shmem THP to never; memfd-backed door RAM would sit on 4K pages
    parts.push("transparent_hugepage_shmem=advise".into());
    parts.join(" ")
}

const USAGE: &str = "usage: corridor host-snapshot
       corridor compile CONFIG [--host HOST_JSON]
       corridor zorin-disk plan INPUT --out-dir DIR --head-device DEVICE --tail-device DEVICE";
const HELP: &str = "
  host-snapshot  print this machine's topology as JSON
  compile        validate a corridor.toml and print per-door QEMU argv as JSON
                 --host HOST_JSON: host snapshot JSON (default: read this machine)
  status        show door states and assignments
  start DOOR    start Zorin or Windows
  stop DOOR     power down a door
  show DOOR     focus a ready door
  eco ACTION    turn ultra power mode on or off, or show its status
  gpu ACTION    hot-attach the eGPU to running Windows, or detach it before unplugging
  brightness    get, raise (up), or lower (down) the host panel brightness
  zorin-disk     generate GPT images and a dm-linear table from a TOML or JSON disk layout";

/// The `corridor` CLI (argv without the program name). Returns the exit code:
/// 0 ok, 2 bad usage / config / validation, 1 unreadable host (Python dies with a traceback there).
pub fn run(args: &[String], out: &mut dyn Write, err: &mut dyn Write) -> i32 {
    run_with_control(args, out, err, |path| std::os::unix::net::UnixStream::connect(path))
}

pub fn run_with_control(
    args: &[String],
    out: &mut dyn Write,
    err: &mut dyn Write,
    connect: impl FnOnce(&Path) -> std::io::Result<std::os::unix::net::UnixStream>,
) -> i32 {
    if matches!(
        args.first().map(String::as_str),
        Some("status" | "start" | "stop" | "show" | "eco" | "gpu" | "brightness")
    ) && !args.iter().any(|a| a == "-h" || a == "--help")
    {
        return control::run(args, out, err, connect);
    }
    let mut usage = |msg: &str| {
        let _ = writeln!(err, "{USAGE}\ncorridor: error: {msg}");
        2
    };
    if args.iter().any(|a| a == "-h" || a == "--help") {
        let _ = writeln!(out, "{USAGE}\n{HELP}");
        return 0;
    }
    let (mut config, mut host_json) = (None, None);
    match args.first().map(String::as_str) {
        None => return usage("the following arguments are required: cmd"),
        Some("host-snapshot") if args.len() > 1 => {
            return usage(&format!("unrecognized arguments: {}", args[1..].join(" ")));
        }
        Some("host-snapshot") => {
            return match read_host(Path::new("/")) {
                Ok(h) => {
                    let _ = writeln!(out, "{}", h.to_json());
                    0
                }
                Err(e) => {
                    let _ = writeln!(err, "error: {e}");
                    1
                }
            };
        }
        Some("zorin-disk") => {
            return match zorin_disk::run(&args[1..]) {
                Ok(()) => 0,
                Err(e) => usage(&e),
            };
        }
        Some("compile") => {
            let mut it = args[1..].iter();
            while let Some(a) = it.next() {
                if a == "--host" {
                    match it.next() {
                        Some(v) => host_json = Some(v.as_str()),
                        None => return usage("argument --host: expected one argument"),
                    }
                } else if let Some(v) = a.strip_prefix("--host=") {
                    host_json = Some(v);
                } else if a.starts_with('-') && a != "-" || config.is_some() {
                    return usage(&format!("unrecognized arguments: {a}"));
                } else {
                    config = Some(a.as_str());
                }
            }
        }
        Some(c) => {
            return usage(&format!(
                "argument cmd: invalid choice: {} (choose from host-snapshot, compile, zorin-disk)",
                py_str_repr(c)
            ));
        }
    }
    let Some(config) = config else {
        return usage("the following arguments are required: config");
    };

    let cfg = match load_config(Path::new(config)) {
        Ok(c) => c,
        Err(e) => {
            let _ = writeln!(err, "error: {}", e.0);
            return 2;
        }
    };
    let host = match host_json {
        Some(p) => read(Path::new(p)).and_then(|s| Host::from_json(&s)),
        None => read_host(Path::new("/")),
    };
    let host = match host {
        Ok(h) => h,
        Err(e) => {
            let _ = writeln!(err, "error: {e}");
            return 1;
        }
    };
    let errs = validate(&cfg, &host);
    if !errs.is_empty() {
        for e in errs {
            let _ = writeln!(err, "error: {e}");
        }
        return 2;
    }
    let mut doors = serde_json::Map::new();
    for d in &cfg.doors {
        doors.insert(
            d.name.clone(),
            serde_json::json!({"argv": qemu_argv(d, &cfg, &host), "pinning": pinning(d, &host),
                               "vfio": d.vfio}),
        );
    }
    let result = serde_json::json!({"cmdline": kernel_cmdline(&cfg, &host), "doors": doors});
    let _ = writeln!(out, "{}", to_json_indent1(&result));
    0
}

#[cfg(test)]
mod tests;
