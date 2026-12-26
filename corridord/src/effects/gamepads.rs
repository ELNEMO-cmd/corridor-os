use super::*;
use std::{
    fs,
    os::{
        fd::AsRawFd,
        unix::fs::{FileTypeExt, MetadataExt, OpenOptionsExt},
    },
    path::PathBuf,
};

const DOORS: [Door; 2] = [Door::Zorin, Door::Windows];

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd)]
pub struct Address {
    bus: u8,
    number: u8,
}

impl Address {
    fn read(path: &Path) -> Option<Self> {
        let bus = attribute(path, "busnum")?.trim().parse().ok()?;
        let number = attribute(path, "devnum")?.trim().parse().ok()?;
        (bus > 0 && (1..=127).contains(&number)).then_some(Self { bus, number })
    }

    fn qmp_id(self) -> String {
        format!("pad-{}-{}", self.bus, self.number)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub(crate) enum UsbOwner {
    Host,
    Guest(Door),
}

impl UsbOwner {
    pub(crate) fn parse(value: &str) -> Option<Self> {
        Some(match value {
            "host" => Self::Host,
            "zorin" => Self::Guest(Door::Zorin),
            "windows" => Self::Guest(Door::Windows),
            _ => return None,
        })
    }

    fn name(self) -> &'static str {
        match self {
            Self::Host => "host",
            Self::Guest(Door::Zorin) => "zorin",
            Self::Guest(Door::Windows) => "windows",
        }
    }

    fn label(self) -> &'static str {
        match self {
            Self::Host => "Host",
            Self::Guest(Door::Zorin) => "Zorin",
            Self::Guest(Door::Windows) => "Windows",
        }
    }
}

pub(crate) enum UsbAction {
    Move { id: String, owner: UsbOwner },
    Reconnect { id: String },
}

#[derive(Clone, Copy, Debug, Default)]
struct InputKinds {
    controller: bool,
    keyboard: bool,
    pointer: bool,
    touch: bool,
    other: bool,
}

impl InputKinds {
    fn merge(&mut self, other: Self) {
        self.controller |= other.controller;
        self.keyboard |= other.keyboard;
        self.pointer |= other.pointer;
        self.touch |= other.touch;
        self.other |= other.other;
    }

    fn name(self) -> &'static str {
        if self.keyboard {
            "keyboard"
        } else if self.pointer || self.touch {
            "pointer"
        } else if self.controller {
            "gamepad"
        } else {
            "input"
        }
    }

    fn has_input(self) -> bool {
        self.controller || self.keyboard || self.pointer || self.touch || self.other
    }

    fn dedicated_controller(self) -> bool {
        self.controller && !(self.keyboard || self.pointer || self.touch || self.other)
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Identity {
    path: PathBuf,
    inode: u64,
    vendor: u16,
    product: u16,
}

impl Identity {
    fn read(path: PathBuf) -> Option<Self> {
        Some(Self {
            inode: fs::metadata(&path).ok()?.ino(),
            vendor: hex(&path, "idVendor")?,
            product: hex(&path, "idProduct")?,
            path,
        })
    }

    fn id(&self, address: Address) -> String {
        format!(
            "{}-{:x}-{:04x}-{:04x}",
            address.qmp_id(),
            self.inode,
            self.vendor,
            self.product
        )
    }

    fn present(&self, address: Address) -> bool {
        Address::read(&self.path) == Some(address) && Self::read(self.path.clone()).as_ref() == Some(self)
    }

    pub(super) fn reset(&self, address: Address) -> io::Result<()> {
        let path = format!("/dev/bus/usb/{:03}/{:03}", address.bus, address.number);
        let fd = fs::OpenOptions::new()
            .read(true)
            .write(true)
            .custom_flags(libc::O_NOFOLLOW)
            .open(path)?;
        let metadata = fd.metadata()?;
        if !metadata.file_type().is_char_device()
            || libc::major(metadata.rdev()) != 189 // usbfs character devices
            || libc::minor(metadata.rdev()) != (u32::from(address.bus) - 1) * 128 + u32::from(address.number) - 1
            || !self.present(address)
        {
            return Err(io::Error::new(io::ErrorKind::NotFound, "USB device changed"));
        }
        // USBDEVFS_RESET is _IO('U', 20). The kernel needs only the validated usbfs descriptor.
        const USBDEVFS_RESET: libc::c_ulong = (b'U' as libc::c_ulong) << 8 | 20;
        let result = unsafe { libc::ioctl(fd.as_raw_fd(), USBDEVFS_RESET) };
        if result == -1 {
            return Err(io::Error::last_os_error());
        }
        Ok(())
    }
}

#[derive(Clone)]
struct UsbDevice {
    identity: Identity,
    name: String,
    port: String,
    input: InputKinds,
    movable: bool,
    choice: Option<UsbOwner>,
    reconnect: bool,
    notice: Option<&'static str>,
}

impl UsbDevice {
    fn target(&self, automatic: bool) -> UsbOwner {
        self.choice
            .unwrap_or(if automatic && self.movable && self.input.dedicated_controller() {
                UsbOwner::Guest(Door::Windows)
            } else {
                UsbOwner::Host
            })
    }
}

struct Lease {
    identity: Identity,
    door: Door,
    confirmed: bool,
}

#[derive(Default)]
pub(super) struct Usb {
    inventory: BTreeMap<Address, UsbDevice>,
    leases: BTreeMap<Address, Lease>,
    last_error: Option<String>,
}

impl<B: Backend> Effects<B> {
    pub(crate) fn sync_usb(&mut self, action: Option<UsbAction>) {
        if action.is_some() {
            self.usb.last_error = None;
        }
        if let Err(error) = self.sync_usb_inner(action) {
            self.usb.last_error = Some(error);
        }
    }

    pub(crate) fn usb_error(&self) -> Option<String> {
        self.usb.last_error.clone()
    }

    fn sync_usb_inner(&mut self, action: Option<UsbAction>) -> Result<()> {
        let Some(root) = self.backend.usb_devices() else {
            return Ok(());
        };
        self.usb.inventory =
            scan(root, &self.usb).map_err(|error| format!("Could not scan USB input devices: {error}"))?;
        let result = action.map(|action| self.apply_usb_action(action)).transpose();
        let previous = std::mem::replace(&mut self.deadline, self.backend.now() + Duration::from_secs(2));
        self.reconcile_usb(None);
        self.deadline = previous;
        result.map(|_| ())
    }

    fn apply_usb_action(&mut self, action: UsbAction) -> Result<()> {
        let (id, owner) = match action {
            UsbAction::Move { id, owner } => (id, Some(owner)),
            UsbAction::Reconnect { id } => (id, None),
        };
        if let Some(UsbOwner::Guest(door)) = owner
            && !self.plan(door).usb_gamepads
        {
            return Err(format!("USB input is disabled for {}", UsbOwner::Guest(door).label()));
        }
        let automatic = self.plan(Door::Windows).usb_gamepads;
        let (address, device) = self
            .usb
            .inventory
            .iter_mut()
            .find(|(address, device)| device.identity.id(**address) == id)
            .ok_or("Device unplugged or changed modes. Select it again.")?;
        if !device.movable {
            return Err("This device is reserved for the host".into());
        }
        device.notice = None;
        if let Some(owner) = owner {
            device.choice = Some(owner);
        } else if device.target(automatic) != UsbOwner::Host || self.usb.leases.contains_key(address) {
            device.reconnect = true;
        } else {
            device.notice = Some(match self.backend.reconnect_usb_input(&device.identity, *address) {
                Ok(()) => "Reconnected to Host",
                Err(error) => {
                    eprintln!("USB {} reconnect: {error}", address.qmp_id());
                    "Could not reconnect. Unplug the device and plug it in again."
                }
            });
        }
        Ok(())
    }

    pub(super) fn release_usb(&mut self, door: Door) {
        let deadline = self.deadline.min(self.backend.now() + Duration::from_secs(2));
        let previous = std::mem::replace(&mut self.deadline, deadline);
        self.reconcile_usb(Some(door));
        self.deadline = previous;
    }

    pub(super) fn forget_usb(&mut self, door: Door) {
        self.usb.leases.retain(|_, lease| lease.door != door);
    }

    fn reconcile_usb(&mut self, releasing: Option<Door>) {
        let automatic = self.plan(Door::Windows).usb_gamepads;
        let mut available = [false; 2];
        for door in DOORS {
            if releasing.is_some_and(|releasing| releasing != door) {
                continue;
            }
            let index = door as usize;
            available[index] = self.assignment(door).is_some() && self.plan(door).usb_gamepads;
            if !available[index] || !self.usb.leases.values().any(|lease| lease.door == door) {
                continue;
            }
            // An unacknowledged add/delete can still have changed QEMU. Look before acting.
            let peripherals = match self.q(door, "qom-list", Some(json!({"path":"/machine/peripheral"}))) {
                Ok(Value::Array(entries)) => entries,
                _ => {
                    available[index] = false;
                    for (address, lease) in &self.usb.leases {
                        if lease.door == door
                            && let Some(device) = self.usb.inventory.get_mut(address)
                        {
                            device.notice = Some("Door is busy. Corridor will retry.");
                        }
                    }
                    continue;
                }
            };
            let addresses: Vec<_> = self
                .usb
                .leases
                .iter()
                .filter_map(|(&address, lease)| (lease.door == door).then_some(address))
                .collect();
            for address in addresses {
                let id = address.qmp_id();
                let lease = &self.usb.leases[&address];
                if !peripherals.iter().any(|entry| entry["name"] == id) {
                    self.usb.leases.remove(&address);
                    continue;
                }
                let keep = releasing != Some(door)
                    && self.usb.inventory.get(&address).is_some_and(|device| {
                        device.identity == lease.identity
                            && device.target(automatic) == UsbOwner::Guest(door)
                            && !device.reconnect
                    });
                if keep {
                    self.verify_usb(door, address);
                } else {
                    self.detach_usb(door, address);
                }
            }
        }
        // During shutdown, release the departing door only. A future scan handles queued moves.
        if releasing.is_some() {
            return;
        }
        let attach: Vec<_> = self
            .usb
            .inventory
            .iter()
            .filter_map(|(&address, device)| {
                let UsbOwner::Guest(door) = device.target(automatic) else {
                    return None;
                };
                (available[door as usize] && !self.usb.leases.contains_key(&address)).then_some((address, door))
            })
            .collect();
        for (address, door) in attach {
            self.attach_usb(door, address);
        }
    }

    fn detach_usb(&mut self, door: Door, address: Address) {
        let id = address.qmp_id();
        let result = self
            .q(door, "device_del", Some(json!({"id": id})))
            .and_then(|_| self.deleted(door, &id));
        let device = self.usb.inventory.get_mut(&address);
        match result {
            Ok(()) => {
                self.usb.leases.remove(&address);
                if let Some(device) = device {
                    device.reconnect = false;
                    device.notice = None;
                }
            }
            Err(error) => {
                eprintln!("USB {id} detach: {error}");
                if let Some(device) = device {
                    device.notice = Some("The previous door still holds this device. Corridor will retry.");
                }
            }
        }
    }

    fn attach_usb(&mut self, door: Door, address: Address) {
        let device = &self.usb.inventory[&address];
        if !device.identity.present(address) {
            return;
        }
        let id = address.qmp_id();
        let args = json!({
            "driver": "usb-host", "bus": "usb0.0", "id": id,
            "hostbus": address.bus, "hostaddr": address.number, "hostport": device.port,
            "vendorid": device.identity.vendor, "productid": device.identity.product,
        });
        // Keep even an unacknowledged device_add as a lease until QOM confirms its absence.
        self.usb.leases.insert(
            address,
            Lease {
                identity: device.identity.clone(),
                door,
                confirmed: false,
            },
        );
        let result = self.q(door, "device_add", Some(args));
        let device = self.usb.inventory.get_mut(&address).unwrap();
        device.reconnect = false;
        match result {
            Ok(_) => self.verify_usb(door, address),
            Err(error) => {
                eprintln!("USB {id} attach: {error}");
                device.notice = Some("Could not connect to the door. Try Fix or plug it in again.");
            }
        }
    }

    fn verify_usb(&mut self, door: Door, address: Address) {
        // Realizing a usb-host object can succeed while libusb is still looking for the device.
        let path = format!("/machine/peripheral/{}", address.qmp_id());
        let attached = self.q(door, "qom-get", Some(json!({"path":path,"property":"attached"})));
        let lease = self.usb.leases.get_mut(&address).unwrap();
        let device = self.usb.inventory.get_mut(&address).unwrap();
        match attached {
            Ok(Value::Bool(true)) => {
                lease.confirmed = true;
                device.notice = None;
            }
            Ok(Value::Bool(false)) => {
                lease.confirmed = false;
                device.notice = Some("The door has not picked up this device. Try Fix or plug it in again.");
            }
            _ => device.notice = Some("Could not confirm the USB connection. Corridor will retry."),
        }
    }

    pub(crate) fn usb_status(&self) -> Vec<Value> {
        let automatic = self.plan(Door::Windows).usb_gamepads;
        self.usb
            .inventory
            .iter()
            .map(|(&address, device)| {
                let target = device.target(automatic);
                let owner = self
                    .usb
                    .leases
                    .get(&address)
                    .filter(|lease| lease.confirmed && lease.identity == device.identity)
                    .map_or(UsbOwner::Host, |lease| UsbOwner::Guest(lease.door));
                let status = if let Some(notice) = device.notice {
                    notice.to_owned()
                } else if !device.movable {
                    "Reserved for the host".into()
                } else if let UsbOwner::Guest(door) = target
                    && self.assignment(door).is_none()
                {
                    format!("Connects when {} starts", target.label())
                } else if owner != target {
                    format!("Waiting to connect to {}", target.label())
                } else {
                    format!("Connected to {}", owner.label())
                };
                json!({"id":device.identity.id(address),"name":device.name,"kind":device.input.name(),
                    "owner":owner.name(),"target":target.name(),"movable":device.movable,"status":status})
            })
            .collect()
    }
}

fn scan(root: &Path, previous: &Usb) -> io::Result<BTreeMap<Address, UsbDevice>> {
    let mut devices = BTreeMap::new();
    for entry in fs::read_dir(root)?.flatten() {
        let path = entry.path();
        let Some(address) = Address::read(&path) else { continue };
        let Some(identity) = Identity::read(path) else { continue };
        let previous_device = previous
            .inventory
            .get(&address)
            .filter(|device| device.identity == identity);
        if previous
            .leases
            .get(&address)
            .is_some_and(|lease| lease.identity == identity)
            && let Some(device) = previous_device
        {
            // libusb unbinds host drivers, so HID descriptors can disappear while attached.
            devices.insert(address, device.clone());
            continue;
        }
        if let Some(mut device) = identify(identity) {
            if let Some(old) = previous_device {
                device.choice = old.choice.filter(|_| device.movable);
                device.reconnect = old.reconnect && device.movable;
                device.notice = old.notice;
            }
            devices.insert(address, device);
        }
    }
    Ok(devices)
}

fn attribute(path: &Path, name: &str) -> Option<String> {
    fs::read_to_string(path.join(name)).ok()
}

fn hex(path: &Path, name: &str) -> Option<u16> {
    u16::from_str_radix(attribute(path, name)?.trim(), 16).ok()
}

fn identify(identity: Identity) -> Option<UsbDevice> {
    let path = &identity.path;
    // Composite/input/vendor classes can describe gamepads, but a hub itself is never assignable.
    let class = hex(path, "bDeviceClass")?;
    if class == 0x09 {
        return None;
    }
    let count = attribute(path, "bNumInterfaces")?.trim().parse::<usize>().ok()?;
    let port = attribute(path, "devpath")?.trim().to_owned();
    if port.is_empty() || !port.bytes().all(|byte| byte.is_ascii_digit() || byte == b'.') {
        return None;
    }
    let prefix = format!("{}:", path.file_name()?.to_str()?);
    let mut input = InputKinds::default();
    let mut complete = true;
    let mut interfaces = 0;
    let mut audio_or_vendor = false;
    let mut unrelated = false;
    for entry in fs::read_dir(path).ok()?.flatten() {
        if !entry.file_name().to_str().is_some_and(|name| name.starts_with(&prefix)) {
            continue;
        }
        interfaces += 1;
        let iface = entry.path();
        let interface = (
            hex(&iface, "bInterfaceClass")?,
            hex(&iface, "bInterfaceSubClass")?,
            hex(&iface, "bInterfaceProtocol")?,
        );
        match interface {
            // Older XInput, Xbox 360 wired/wireless and Xbox One/Series GIP respectively.
            (0x58, 0x42, 0) | (0xff, 0x5d, 0x01 | 0x47 | 0x81) | (0xff, 0x47, 0xd0) => input.controller = true,
            (0xff, _, _) if fs::read_link(iface.join("driver")).is_ok_and(|driver| driver.ends_with("xpad")) => {
                input.controller = true;
            }
            (0x03, _, _) => {
                let mut hid = hid_input(&iface);
                match interface {
                    (0x03, 0x01, 0x01) => hid.get_or_insert_with(InputKinds::default).keyboard = true,
                    (0x03, 0x01, 0x02) => hid.get_or_insert_with(InputKinds::default).pointer = true,
                    _ => {}
                }
                if let Some(hid) = hid {
                    input.merge(hid);
                } else {
                    complete = false;
                }
            }
            (0x01 | 0xff, _, _) => audio_or_vendor = true,
            _ => unrelated = true,
        }
    }
    if !input.has_input() {
        return None;
    }
    let removable = attribute(path, "removable");
    let external = match removable.as_deref().map(str::trim) {
        Some("removable") => true,
        Some("fixed") => false,
        _ => input.dedicated_controller(),
    };
    let movable = interfaces == count
        && complete
        && (matches!(class, 0x00 | 0x03 | 0xef | 0xff) || class == 0x58 && input.dedicated_controller())
        && attribute(path, "bNumConfigurations").is_some_and(|value| value.trim() == "1")
        && !unrelated
        && (!audio_or_vendor || input.dedicated_controller())
        && external;
    let name = attribute(path, "product")
        .map(|value| {
            value
                .trim()
                .chars()
                .filter(|ch| !ch.is_control())
                .take(48)
                .collect::<String>()
        })
        .filter(|name| !name.is_empty())
        .unwrap_or_else(|| format!("USB {}", input.name()));
    Some(UsbDevice {
        identity,
        name,
        port,
        input,
        movable,
        choice: None,
        reconnect: false,
        notice: None,
    })
}

fn hid_input(interface: &Path) -> Option<InputKinds> {
    let mut descriptors = 0;
    let mut input = InputKinds::default();
    for child in fs::read_dir(interface).ok()?.flatten() {
        let path = child.path();
        // USB HID children are named 0003:VID:PID.INSTANCE.
        if !child.file_name().to_str().is_some_and(|name| name.starts_with("0003:")) {
            continue;
        }
        descriptors += 1;
        input.merge(parse_descriptor(&fs::read(path.join("report_descriptor")).ok()?)?);
    }
    (descriptors > 0).then_some(input)
}

// Read top-level HID Application collections. Vendor-defined collections can coexist with
// gamepads, as on DualSense. A keyboard/mouse collection prevents automatic routing.
fn parse_descriptor(mut bytes: &[u8]) -> Option<InputKinds> {
    let mut page = 0;
    let mut pages = Vec::new();
    let mut usage = None;
    let mut depth = 0u32;
    let mut input = InputKinds::default();
    while let Some((&header, rest)) = bytes.split_first() {
        if header == 0xfe {
            let (&len, rest) = rest.split_first()?;
            bytes = rest.get(usize::from(len) + 1..)?;
            continue;
        }
        let size = [0, 1, 2, 4][usize::from(header & 3)];
        let (data, rest) = rest.split_at_checked(size)?;
        bytes = rest;
        let mut value = [0; 4];
        value[..size].copy_from_slice(data);
        let value = u32::from_le_bytes(value);
        match header & 0xfc {
            0x04 => page = value,
            0xa4 => pages.push(page),
            0xb4 => page = pages.pop()?,
            0x08 => {
                let qualified = if size == 4 { value } else { page << 16 | value };
                usage.get_or_insert(qualified);
            }
            0xa0 => {
                if depth == 0 && value == 1 {
                    match usage? {
                        0x0001_0004 | 0x0001_0005 | 0x0001_0008 => input.controller = true,
                        0x0001_0006 | 0x0001_0007 => input.keyboard = true,
                        0x0001_0001 | 0x0001_0002 => input.pointer = true,
                        0x000d_0000..=0x000d_ffff => input.touch = true,
                        0xff00_0000..=u32::MAX => {}
                        _ => input.other = true,
                    }
                }
                depth += 1;
            }
            0xc0 => depth = depth.checked_sub(1)?,
            _ => {}
        }
        if header & 0x0c == 0 {
            usage = None;
        }
    }
    (depth == 0 && pages.is_empty()).then_some(input)
}
