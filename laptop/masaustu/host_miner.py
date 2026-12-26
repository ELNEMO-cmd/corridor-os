#!/usr/bin/python3
"""Corridor host miner.

Runs SRBMiner in a tiny small guest (kernel, 1 MiB initramfs, read-only squashfs with driver and miner, ~1.3 GiB) that
borrows the RTX only while neither door needs it. Zorin no longer has to stay
open for mining, so its 7-28 GiB of RAM returns to Corridor.

Ownership rules (corridord stays the authority for the GPU):
  * start only when both doors are stopped, there is no lease, no transaction,
    no GPU problem and the eGPU is present;
  * stop at once when a door starts, a lease/transaction appears, a sway tick
    asks for a door or for eGPU detach, or the config disables mining.
Stopping asks the guest to unload the NVIDIA driver first, then powers off.
"""

import base64
import json
import os
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HOME = Path(os.environ.get("CORRIDOR_HOME", "/home/kullanici"))
ASSETS = HOME / ".local/share/corridor-local/miner"
CONFIG = HOME / ".config/corridor/host-miner.json"
RUN = Path("/run/corridor-miner")
STATUS = Path("/run/corridor-display/status.json")
EJECTED = RUN / "ejected"
GPU = ("0000:63:00.0", "0000:63:00.1")
API = "http://127.0.0.1:21550"
DEFAULT_ARGS = (
    "--disable-cpu --algorithm ALGORITMA --pool havuz.example.com:7048 "
    "--wallet CUZDAN_ADRESINIZ.isci "
    "--gpu-cclock0 1620 --gpu-mclock0 810 --gpu-plimit0 110"
)
DEFAULTS = {"enabled": True, "args": DEFAULT_ARGS, "memory_mib": 1280, "cpus": [10, 11, 22, 23],
            "start_delay": 8, "pause_on_battery_below": 0}
# Sway ticks that mean "a door or the eGPU is about to be needed".
URGENT_TICKS = ("nop corridor-start", "nop corridor-open", "nop corridor-gpu", "nop corridor-ultra",
                "nop corridor-windows", "nop corridor-close")


def log(*parts):
    print(time.strftime("%H:%M:%S"), *parts, flush=True)


def load_config():
    config = dict(DEFAULTS)
    try:
        config.update(json.loads(CONFIG.read_text()))
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        log("config ignored:", error)
    return config


def corridor_status():
    """Fresh corridord status or None. Falls back to the control socket via the CLI."""
    try:
        data = json.loads(STATUS.read_text())
        if data.get("ok") and abs(time.time() - data.get("timestamp", 0)) < 6:
            return data
    except (OSError, ValueError):
        pass
    try:
        out = subprocess.run(["/usr/bin/corridor", "status"], capture_output=True, text=True, timeout=5)
        data = json.loads(out.stdout)
        return data if data.get("ok") else None
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def gpu_free(status):
    """Why the miner may not hold the GPU, or None when it may."""
    if status is None:
        return "corridord status unavailable"
    for name, door in (status.get("doors") or {}).items():
        # A failed door has no QEMU process; it only waits for the next start.
        if door.get("state") not in ("stopped", "failed"):
            return f"{name} is {door.get('state')}"
        if door.get("state") == "failed" and door_process_alive(name):
            return f"{name} failed but its QEMU is still running"
    if status.get("lease") not in (None, "host"):
        return f"GPU lease: {status['lease']}"
    for key in ("transaction", "pending_foreground", "gpu_unavailable"):
        if status.get(key):
            return f"{key}: {status[key]}"
    for device in GPU:
        path = Path("/sys/bus/pci/devices", device)
        if not path.exists():
            return "eGPU not connected"
        driver = path / "driver"
        if not driver.exists() or os.path.basename(os.readlink(driver)) != "vfio-pci":
            return f"{device} not on vfio-pci"
    if Path("/run/corridor-eco-session/launch").exists():
        return "ultra power mode"
    return None


def gpu_present():
    return all(Path("/sys/bus/pci/devices", device).exists() for device in GPU)


def card_lost():
    """The cable was pulled: the device is gone or its configuration space reads as all ones."""
    try:
        with open(f"/sys/bus/pci/devices/{GPU[0]}/config", "rb") as file:
            return file.read(2) in (b"\xff\xff", b"")
    except OSError:
        return True


class CardWatch(threading.Thread):
    """The card may be unplugged at any moment. Let go of it at once: the kernel cannot finish
    removing the device (and find it again later) while a virtual machine still holds it."""

    def __init__(self, guest, wake):
        super().__init__(daemon=True)
        self.guest, self.wake = guest, wake

    def run(self):
        while True:
            time.sleep(.25)
            process = self.guest.process
            if process and process.poll() is None and card_lost():
                log("eGPU disappeared; killing the guest")
                process.kill()
                self.wake.set()


class Qmp:
    """The extra control socket of the Windows machine (qemu-ada.sh)."""

    def __init__(self, path="/run/corridor/windows-ada.qmp"):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(10)
        self.sock.connect(path)
        self.file = self.sock.makefile("rwb")
        self.file.readline()
        self.ask("qmp_capabilities")

    def ask(self, command, **arguments):
        self.file.write(json.dumps({"execute": command, **({"arguments": arguments} if arguments else {})}).encode() + b"\n")
        self.file.flush()
        while True:
            answer = json.loads(self.file.readline() or b'{"error": {"desc": "closed"}}')
            if "error" in answer:
                raise OSError(answer["error"].get("desc"))
            if "return" in answer:
                return answer["return"]

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.file.close()
        self.sock.close()


def return_card(lease):
    """The card is plugged in and Windows is running without it: hand it over. True when something was done."""
    with Qmp() as qmp:
        if any(item["name"] == "egpu-gfx" for item in qmp.ask("qom-list", path="/machine/peripheral")):
            return False
        if lease == "windows":
            # corridord did not notice that the cable was pulled. Put back what it believes is there, with the same names.
            qmp.ask("device_add", driver="vfio-pci", host=GPU[1], bus="rp_hp", addr="0x0.1", id="egpu-audio")
            qmp.ask("device_add", driver="vfio-pci", host=GPU[0], bus="rp_hp", addr="0x0.0", id="egpu-gfx",
                    multifunction=True, rombar=0)
            return True
    subprocess.run(["/usr/bin/corridor", "gpu", "attach"], capture_output=True, timeout=60, check=True)
    return True


def windows_rescan(path="/run/corridor/windows.qga"):
    """Windows notices a returned card only when asked; then the picture service has to look for it again."""
    script = "pnputil /scan-devices; Start-Sleep 15; Restart-Service 'Looking Glass (host)'"
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(10)
        sock.connect(path)
        file = sock.makefile("rwb")
        stamp = int(time.time())
        for request in ({"execute": "guest-sync", "arguments": {"id": stamp}},
                        {"execute": "guest-exec", "arguments": {"path": "powershell.exe", "arg": [
                            "-NoProfile", "-EncodedCommand", base64.b64encode(script.encode("utf-16le")).decode()]}}):
            file.write(json.dumps(request).encode() + b"\n")
            file.flush()
            while True:
                answer = json.loads(file.readline().lstrip(b"\xff") or b'{"error": "closed"}')
                if "error" in answer:
                    raise OSError(answer["error"])
                if request["execute"] != "guest-sync" or answer.get("return") == stamp:
                    break


def windows_card(status, was_present, seen):
    """Follow the card while Windows runs. Returns (present, time it was first seen again)."""
    present = gpu_present()
    if was_present and present and seen is None:
        return present, None   # it never went away
    door = ((status or {}).get("doors") or {}).get("windows") or {}
    if door.get("state") != "running" or not door.get("booted"):
        return present, None   # a machine that starts now finds the card by itself
    if was_present and not present and status.get("lease") == "windows":
        notify("Kart çıktı. Windows çalışıyor ama ekranı donuk kalır: kartı geri tak ya da Windows'u kapatıp yeniden aç.")
    if not present:
        return present, None
    seen = seen or time.time()
    if 3 <= time.time() - seen < 60 and all(
            os.path.basename(os.path.realpath(f"/sys/bus/pci/devices/{device}/driver")) == "vfio-pci" for device in GPU):
        try:
            return_card(status.get("lease"))      # corridord may already have done it
            windows_rescan()
            log("card given back to Windows")
            notify("Kart geri geldi, Windows onu yarım dakika içinde kullanmaya başlar.")
            seen = 1.0         # done until the card disappears again
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            log("card return:", error)
    return present, seen


def load_eject():
    try:
        return float(EJECTED.read_text())
    except (OSError, ValueError):
        return 0.0


def save_eject(stamp):
    """Survives a restart of this service, not a reboot."""
    if stamp:
        RUN.mkdir(mode=0o755, exist_ok=True)
        EJECTED.write_text(str(stamp))
    else:
        EJECTED.unlink(missing_ok=True)
    return stamp


def notify(text):
    """Desktop message for the kiosk user."""
    try:
        uid = next(p for p in Path("/run/user").iterdir() if any(p.glob("sway-ipc.*.sock"))).name
        subprocess.Popen(["sudo", "-n", "-u", f"#{uid}", "env", f"DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/{uid}/bus",
                          "notify-send", "-a", "Corridor", "eGPU", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except (OSError, StopIteration) as error:
        log("notify:", error)


def door_process_alive(name):
    try:
        out = subprocess.run(["pgrep", "-f", f"qemu-system-x86_64 -name {name} "], capture_output=True, timeout=3)
        return out.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return True


def preempted_start(status, guest_window):
    """A door start that failed at Launch while the miner held the GPU, so it can be retried."""
    error = (status or {}).get("last_error") or {}
    door = error.get("door")
    if not door or error.get("action") != "start" or "Launch" not in str(error.get("step")):
        return None
    if ((status.get("doors") or {}).get(door) or {}).get("state") != "failed":
        return None
    stamp = float(error.get("timestamp") or 0)
    held_from, held_until = guest_window
    if held_from and held_from - 1 <= stamp <= (held_until or time.time()) + 15:
        return door, stamp
    return None


def battery_low(threshold):
    if not threshold:
        return False
    try:
        online = Path("/sys/class/power_supply/ACAD/online")
        if online.exists() and online.read_text().strip() == "1":
            return False
        return int(Path("/sys/class/power_supply/BAT0/capacity").read_text()) < threshold
    except (OSError, ValueError):
        return False


class SwayTicks(threading.Thread):
    """Wake the supervisor the moment a door is requested, before corridord needs the GPU."""

    def __init__(self, urgent, eject):
        super().__init__(daemon=True)
        self.urgent = urgent
        self.eject = eject

    def socket_path(self):
        for path in Path("/run/user").glob("*/sway-ipc.*.sock"):
            try:                       # a crashed session leaves its socket behind
                with socket.socket(socket.AF_UNIX) as probe:
                    probe.settimeout(1)
                    probe.connect(str(path))
                return str(path)
            except OSError:
                continue
        return None

    def run(self):
        header = struct.Struct("<6sII")
        while True:
            path = self.socket_path()
            if not path:
                time.sleep(5)
                continue
            try:
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.connect(path)
                    # The menu sends a tick, but Ctrl+Super+G is only a key binding.
                    body = b'["tick","binding"]'
                    sock.sendall(header.pack(b"i3-ipc", len(body), 2) + body)
                    while True:
                        head = self.recv(sock, header.size)
                        _, length, _ = header.unpack(head)
                        payload = json.loads(self.recv(sock, length) or b"{}")
                        tick = payload.get("payload") or (payload.get("binding") or {}).get("command") or ""
                        if tick.startswith("nop corridor-gpu-detach"):
                            self.eject.set()
                        if tick.startswith(URGENT_TICKS):
                            log("sway tick:", tick)
                            self.urgent.set()
            except (OSError, ValueError, struct.error):
                time.sleep(3)

    @staticmethod
    def recv(sock, size):
        data = b""
        while len(data) < size:
            chunk = sock.recv(size - len(data))
            if not chunk:
                raise OSError("sway closed")
            data += chunk
        return data


class Guest:
    def __init__(self):
        self.process = None
        self.started = 0.0
        self.stopped = None

    @property
    def running(self):
        return self.process is not None and self.process.poll() is None

    def start(self, config):
        RUN.mkdir(mode=0o755, exist_ok=True)
        for name in ("ctl.sock", "qmp.sock"):
            (RUN / name).unlink(missing_ok=True)
        console = RUN / "console.log"
        if console.exists() and console.stat().st_size > 4 << 20:
            console.write_text("")
        args = base64.b64encode(config["args"].encode()).decode()
        append = (f"console=ttyS0 rdinit=/init quiet loglevel=3 pci=realloc "
                  f"corridor.time={int(time.time())} corridor.args={args}")
        argv = [
            "qemu-system-x86_64", "-name", "corridor-miner", "-nodefaults", "-no-user-config",
            "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "2", "-m", f"{int(config['memory_mib'])}M",
            "-kernel", str(ASSETS / "vmlinuz"), "-initrd", str(ASSETS / "initramfs-small.cpio.gz"),
            "-drive", f"file={ASSETS / 'payload.sqfs'},format=raw,if=virtio,readonly=on",
            "-append", append, "-display", "none", "-vga", "none",
            "-chardev", f"file,id=con,path={console},append=on", "-serial", "chardev:con",
            "-qmp", f"unix:{RUN / 'qmp.sock'},server=on,wait=off",
            "-device", "virtio-serial-pci",
            "-chardev", f"socket,id=ctl,path={RUN / 'ctl.sock'},server=on,wait=off",
            "-device", "virtserialport,chardev=ctl,name=org.corridor.miner.ctl",
            "-netdev", "user,id=n0,hostfwd=tcp:127.0.0.1:21550-:21550",
            "-device", "virtio-net-pci,netdev=n0",
            "-device", "pcie-root-port,id=rp,chassis=1,slot=1",
            "-device", f"vfio-pci,host={GPU[0]},bus=rp,addr=0x0.0,multifunction=on,rombar=0",
            "-device", f"vfio-pci,host={GPU[1]},bus=rp,addr=0x0.1",
        ]
        cpus = ",".join(str(cpu) for cpu in config.get("cpus") or [])
        if cpus:
            argv = ["taskset", "-c", cpus] + argv
        log("starting guest")
        self.process = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                        stderr=subprocess.STDOUT, text=True)
        threading.Thread(target=self.pump, args=(self.process,), daemon=True).start()
        self.started = time.time()
        self.stopped = None

    @staticmethod
    def pump(process):
        for line in process.stdout:
            log("qemu:", line.rstrip())

    def stop(self, reason, graceful=True):
        if not self.running:
            return
        log("stopping guest:", reason)
        if graceful:
            try:
                with socket.socket(socket.AF_UNIX) as sock:
                    sock.settimeout(1)
                    sock.connect(str(RUN / "ctl.sock"))
                    sock.sendall(b"stop\n")
            except OSError as error:
                log("graceful stop unavailable:", error)
            try:
                self.process.wait(timeout=14)       # the guest itself waits up to 10 s for the miner, then unloads the driver
            except subprocess.TimeoutExpired:
                pass
        if self.running:
            self.process.terminate()
            try:
                self.process.wait(timeout=4)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.stopped = time.time()
        log("guest stopped, exit", self.process.returncode)


def miner_stats():
    try:
        with urllib.request.urlopen(API, timeout=2) as response:
            data = json.loads(response.read())
    except (OSError, ValueError):
        return None
    out = {"uptime": data.get("mining_time") or data.get("uptime")}
    for algo in data.get("algorithms") or []:
        rate = (algo.get("hashrate") or {}).get("gpu") or {}
        out["algorithm"] = algo.get("name")
        out["hashrate"] = rate.get("total") or rate.get("gpu0")
        shares = algo.get("shares") or {}
        out["accepted"] = shares.get("accepted")
        out["rejected"] = shares.get("rejected")
        out["pool"] = (algo.get("pool") or {}).get("pool")
        break
    gpus = data.get("gpu_devices") or []
    if gpus:
        out["temperature"] = gpus[0].get("temperature")
        out["power"] = gpus[0].get("asic_power") or gpus[0].get("power")
    return out


def write_status(state, reason=None, stats=None):
    RUN.mkdir(mode=0o755, exist_ok=True)
    data = {"state": state, "reason": reason, "stats": stats, "timestamp": int(time.time())}
    tmp = RUN / ".status.json"
    tmp.write_text(json.dumps(data))
    os.chmod(tmp, 0o644)
    tmp.replace(RUN / "status.json")


def main():
    if os.geteuid() != 0:
        sys.exit("run as root")
    for name in ("vmlinuz", "initramfs-small.cpio.gz", "payload.sqfs"):
        if not (ASSETS / name).is_file():
            sys.exit(f"missing {ASSETS / name}")
    urgent = threading.Event()
    eject = threading.Event()
    SwayTicks(urgent, eject).start()
    ejected = load_eject()   # time of an eject request; the RTX is left alone until it was unplugged and is back
    guest = Guest()
    CardWatch(guest, urgent).start()
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    free_since = None
    hold_until = 0.0
    last_stats = 0.0
    stats = None
    retried = set()
    present, seen = gpu_present(), None
    while not stop.is_set():
        config = load_config()
        status = corridor_status()
        present, seen = windows_card(status, present, None if ejected else seen)
        preempted = preempted_start(status, (guest.started, None if guest.running else guest.stopped))
        if preempted and preempted not in retried:
            retried.add(preempted)
            door = preempted[0]
            log(f"{door} start lost the GPU race; releasing the RTX and retrying the start")
            guest.stop(f"{door} needs the GPU")
            write_status("paused", f"handing the RTX to {door}")
            time.sleep(1)
            subprocess.run(["/usr/bin/corridor", "start", door], capture_output=True, timeout=30)
            hold_until = time.time() + 60
            continue
        blocked = None if config.get("enabled", True) else "disabled in host-miner.json"
        blocked = blocked or gpu_free(status)
        if not blocked and battery_low(config.get("pause_on_battery_below")):
            blocked = "battery low"
        if eject.is_set():
            eject.clear()
            ejected = save_eject(time.time())
            if guest.running:
                # corridord announces "safe to unplug" right away, so do not take seconds to shut down nicely.
                guest.stop("eGPU eject requested", graceful=False)
                notify("Madenci durdu, kart boşta.")
        if ejected and (not gpu_present() or time.time() - ejected > 1800):
            ejected = save_eject(0.0)
        if urgent.is_set():
            urgent.clear()
            hold_until = time.time() + 20  # let corridord finish whatever the tick asked for
            if guest.running:
                # The guest never finished its own shutdown within 8 s, so the wait only held the card while the door
                # failed. QEMU resets the card when it exits.
                guest.stop("door or eGPU requested", graceful=False)
        if not blocked and ejected:
            blocked = "eGPU ejected; waiting until it is unplugged and connected again"
        if not blocked and time.time() < hold_until:
            blocked = "waiting after a door request"
        if blocked:
            free_since = None
            if guest.running:
                guest.stop(blocked)
            write_status("paused", blocked)
        else:
            free_since = free_since or time.time()
            if not guest.running and time.time() - free_since >= config.get("start_delay", 8):
                if guest.process is not None and time.time() - guest.started < 60:
                    write_status("error", f"guest exited ({guest.process.returncode}); retrying")
                    hold_until = time.time() + 60
                else:
                    guest.start(config)
            if guest.running:
                if time.time() - last_stats > 10:
                    stats = miner_stats()
                    last_stats = time.time()
                write_status("mining" if stats and stats.get("hashrate") else "starting", None, stats)
        urgent.wait(1)
    guest.stop("supervisor exit")
    write_status("stopped", "supervisor exit")


if __name__ == "__main__":
    main()
