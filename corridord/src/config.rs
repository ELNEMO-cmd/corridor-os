use crate::state::{Door, Function};
use std::path::PathBuf;

pub const GPU_PORT: &str = "rp_hp";

pub fn gpu_id(function: Function) -> &'static str {
    match function {
        Function::Audio => "egpu-audio",
        Function::Graphics => "egpu-gfx",
    }
}

#[derive(Clone, Debug)]
pub struct LaunchPlan {
    pub argv: Vec<String>,
    pub qmp: PathBuf,
    pub usb_gamepads: bool,
    pub qga: PathBuf,
    pub pins: Vec<i64>,
    pub housekeeping: Vec<i64>,
    /// CPUs for QEMU's non-vCPU threads: never the Windows cores, and Zorin's own base cores for Zorin.
    pub emulator: Vec<i64>,
    pub base_cpus: usize,
    pub base_memory: u64,
    pub extra_memory: u64,
    pub gpu: [String; 2],
}

impl LaunchPlan {
    pub(crate) fn hostmem(&self, vfio: bool) -> u64 {
        if !vfio && self.argv.iter().any(|arg| arg == corridor::NATIVE_CONTEXT_GPU) {
            corridor::NATIVE_CONTEXT_HOSTMEM
        } else {
            0
        }
    }

    pub(crate) fn allowed_cpus(&self, pins: &[i64]) -> Vec<i64> {
        let mut allowed = self.emulator.clone();
        allowed.extend_from_slice(pins);
        allowed.sort_unstable();
        allowed.dedup();
        allowed
    }

    pub fn paused_argv(&self, gpu: bool) -> Vec<String> {
        let mut argv = self.argv.clone();
        if gpu {
            for arg in argv
                .iter_mut()
                .filter(|arg| arg.as_str() == corridor::NATIVE_CONTEXT_GPU)
            {
                *arg = corridor::VFIO_DESKTOP_GPU.into();
            }
            for function in [Function::Audio, Function::Graphics] {
                let (addr, multifunction) = match function {
                    Function::Audio => ("0x0.1", ""),
                    // rombar=0: re-running the RTX GOP ROM after a door used the card hangs or resets OVMF.
                    Function::Graphics => ("0x0.0", ",multifunction=on,rombar=0"),
                };
                argv.extend([
                    "-device".to_owned(),
                    format!(
                        "vfio-pci,host={},bus={GPU_PORT},addr={addr},id={}{multifunction}",
                        self.gpu[function as usize],
                        gpu_id(function)
                    ),
                ]);
            }
        }
        argv
    }
}

pub fn compile_door(cfg: &corridor::Config, host: &corridor::Host, door: Door) -> Result<LaunchPlan, String> {
    let name = match door {
        Door::Zorin => "zorin",
        Door::Windows => "windows",
    };
    let find = |name| {
        cfg.doors
            .iter()
            .find(|d| d.name == name)
            .ok_or_else(|| format!("missing {name} door"))
    };
    let selected = find(name)?;
    let windows = find("windows")?;
    let zorin = find("zorin")?;
    if windows.os != "windows"
        || windows.mem_kind != "fixed"
        || zorin.os != "linux"
        || zorin.mem_kind != "virtio-mem"
        || cfg.doors.len() != 2
        || !zorin.vfio.is_empty()
        || !zorin.vfio_ids.is_empty()
    {
        return Err("expected fixed Windows and virtio-mem Zorin with one Windows GPU pair".into());
    }
    let gpu = gpu_addresses(windows)?;
    let mut launch_cfg = cfg.clone();
    for door in &mut launch_cfg.doors {
        door.vfio.clear();
    }
    let errors = corridor::validate(&launch_cfg, host);
    if !errors.is_empty() {
        return Err(errors.join("\n"));
    }
    let selected = launch_cfg.doors.iter().find(|door| door.name == selected.name).unwrap();

    let mut argv = corridor::qemu_argv(selected, &launch_cfg, host);
    let mut index = 1;
    while index + 1 < argv.len() {
        if argv[index] == "-nodefaults" {
            index += 1;
            continue;
        }
        if argv[index + 1].starts_with("pcie-root-port,id=rp_hp,") {
            argv[index + 1].push_str(",mem-reserve=64M,pref64-reserve=1G");
        }
        index += 2;
    }
    argv.push("-S".into());
    let pins = corridor::pinning(selected, host);
    let mut emulator = cfg.corridor_cpus.clone();
    if selected.name == "zorin" {
        emulator.extend(&pins[..selected.cpus.len()]);
    }
    emulator.sort_unstable();
    emulator.dedup();
    Ok(LaunchPlan {
        argv,
        usb_gamepads: selected.usb_gamepads,
        qmp: format!("/run/corridor/{name}.qmp").into(),
        qga: format!("/run/corridor/{name}.qga").into(),
        pins,
        housekeeping: cfg.corridor_cpus.clone(),
        emulator,
        base_cpus: selected.cpus.len(),
        base_memory: selected.mem,
        extra_memory: selected.mem_max - selected.mem,
        gpu,
    })
}

/// Windows opened while Zorin is off takes Zorin's base cores and its memory ceiling less
/// headroom. Windows cannot hot-add CPUs and VFIO pins its RAM, so the size is fixed at launch.
pub fn compile_wide_windows(cfg: &corridor::Config, host: &corridor::Host) -> Result<LaunchPlan, String> {
    const HEADROOM: u64 = 4 << 30;
    let zorin = cfg
        .doors
        .iter()
        .find(|d| d.name == "zorin")
        .ok_or("missing zorin door")?;
    // Zorin's base pins come in SMT sibling pairs; take as many pairs as keep the topology valid.
    let pairs = corridor::pinning(zorin, host)[..zorin.cpus.len()].to_vec();
    let mut last = String::new();
    for take in (1..=pairs.len() / 2).rev() {
        let mut wide = cfg.clone();
        for door in &mut wide.doors {
            if door.name == "zorin" {
                door.cpus.retain(|cpu| !pairs[..take * 2].contains(cpu));
                door.grow_cpus.clear();
                // Zorin is off while this plan runs; count none of its memory.
                door.mem = 0;
            } else if door.name == "windows" {
                door.cpus.extend(&pairs[..take * 2]);
                door.cpus.sort_unstable();
                door.mem = door.mem.max(zorin.mem_max.saturating_sub(HEADROOM));
                door.mem_max = door.mem;
            }
        }
        match compile_door(&wide, host, Door::Windows) {
            Ok(plan) => return Ok(plan),
            Err(error) => last = error,
        }
    }
    Err(last)
}

pub fn gpu_addresses(windows: &corridor::Door) -> Result<[String; 2], String> {
    let [first, second] = windows.vfio.as_slice() else {
        return Err("expected both GPU functions".into());
    };
    let (graphics, audio) = if first.ends_with(".0") {
        (first, second)
    } else {
        (second, first)
    };
    let Some(slot) = graphics.strip_suffix(".0") else {
        return Err("expected GPU functions 0 and 1 on one PCI slot".into());
    };
    if audio.strip_suffix(".1") != Some(slot) || !pci_address(graphics) {
        return Err("expected GPU functions 0 and 1 on one PCI slot".into());
    }
    Ok([audio.clone(), graphics.clone()])
}

pub(crate) fn pci_address(s: &str) -> bool {
    s.len() == 12
        && s.bytes().enumerate().all(|(i, b)| match i {
            4 | 7 => b == b':',
            10 => b == b'.',
            11 => matches!(b, b'0'..=b'7'),
            _ => b.is_ascii_hexdigit(),
        })
}

#[cfg(test)]
mod tests;
