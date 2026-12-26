"""Root side of the Settings import, in a private mount namespace."""

from contextlib import contextmanager, ExitStack
import json
import os
from pathlib import Path
import pwd
import re
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib

LAYOUT = Path("/usr/share/corridor/examples/zorin-disk.toml")
MAPPER = Path("/dev/mapper/zorin-disk")
RUN = Path("/run/corridor")
LINUX_DATA = "0fc63daf-8483-4772-8e79-3d69d8477de4"


class ZorinDiskError(Exception):
    pass


def command(*args):
    return subprocess.run(args, stdin=subprocess.DEVNULL, capture_output=True, text=True, check=False)


def linux_extents(layout, table):
    """Translate the layout's Linux partitions to offsets in the live composite."""
    for partition in layout["partitions"]:
        if partition["type_guid"].lower() != LINUX_DATA:
            continue
        device = Path(partition["device"]).stat()
        if not stat.S_ISBLK(device.st_mode):
            continue
        backing = f"{os.major(device.st_rdev)}:{os.minor(device.st_rdev)}"
        size = partition["size_sectors"]
        rows = [row for row in table if row[1:] == [str(size), "linear", backing, "0"]]
        if len(rows) == 1:
            yield int(rows[0][0]) * 512, size * 512


@contextmanager
def partition_view(offset, size, mountpoint):
    # The dm-linear composite holds the physical partitions. Make a separate
    # kernel-enforced read-only slice of that composite for the filesystem.
    result = command("losetup", "--find", "--show", "--read-only",
                     "--offset", str(offset), "--sizelimit", str(size), str(MAPPER))
    if result.returncode:
        raise ZorinDiskError("The Zorin disk could not be opened read-only.")
    loop = result.stdout.strip()
    mounted = False
    try:
        with open(loop, "rb") as source:
            source.seek(1024)
            superblock = source.read(1024)
        if superblock[0x38:0x3A] != b"\x53\xef":
            yield None, False
            return
        state = int.from_bytes(superblock[0x3A:0x3C], "little")
        flags = int.from_bytes(superblock[0x60:0x64], "little")
        if state != 1 or flags & 4:
            yield None, True
            return
        mounted = not command("mount", "-i", "-n", "-t", "ext4",
                              "-o", "ro,noload,nosuid,nodev,noexec", loop, str(mountpoint)).returncode
        if not mounted:
            raise ZorinDiskError("The Zorin filesystem could not be mounted read-only.")
        # Detach while mounted to mark the loop for automatic cleanup, even
        # if the worker exits before it can explicitly unmount.
        if command("losetup", "--detach", loop).returncode:
            raise ZorinDiskError("The temporary Zorin disk view could not be released.")
        loop = None
        yield mountpoint, False
    finally:
        try:
            if mounted and command("umount", "-n", str(mountpoint)).returncode:
                raise ZorinDiskError("The temporary Zorin disk view could not be unmounted.")
        finally:
            if loop is not None:
                command("losetup", "--detach", loop)


def regular_text(path, max_bytes=1 << 20):
    if path.resolve() != path or not path.is_file():
        return ""
    with path.open(encoding="utf-8", errors="replace") as stream:
        text = stream.read(max_bytes + 1)
        return text if len(text) <= max_bytes else ""


def is_zorin(root):
    return any(re.search(r'^ID=(?:"zorin"|\'zorin\'|zorin)$', regular_text(root / path), re.MULTILINE)
               for path in ("etc/os-release", "usr/lib/os-release"))


def guest_homes(root):
    home = root / "home"
    if home.is_symlink() or not home.is_dir():
        return []
    accounts = []
    for line in regular_text(root / "etc/passwd").splitlines():
        fields = line.split(":")
        if len(fields) != 7:
            continue
        name, _, uid, _, _, directory, shell = fields
        if re.fullmatch(r"[0-9]{1,10}", uid) is None or not 1000 <= int(uid) < 65534:
            continue
        if (re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,31}", name) is None
                or Path(shell).name in ("false", "nologin")):
            continue
        path = root / directory.lstrip("/")
        if not directory.startswith("/home/") or path.parent != home or path.resolve() != path:
            continue
        if path.is_dir() and path.stat().st_uid == int(uid):
            accounts.append((int(uid), name, path))
    return sorted(accounts)


def kiosk_receiver():
    try:
        account = pwd.getpwnam((RUN / "username").read_text().strip())
    except (OSError, KeyError):
        raise ZorinDiskError("The persistent kiosk home is unavailable.") from None
    home = Path(account.pw_dir)
    if account.pw_uid == 0 or home.parent != Path("/home") or not home.is_mount():
        raise ZorinDiskError("The persistent kiosk home is unavailable.")
    return subprocess.Popen(
        [sys.executable, "-I", sys.argv[0], "--receive"],
        user=account.pw_uid, group=account.pw_gid, extra_groups=[],
        env={"HOME": str(home), "PATH": "/usr/bin"},
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
    )


@contextmanager
def temporary_mountpoint():
    directory = Path(tempfile.mkdtemp(prefix="zorin-import-", dir=RUN))
    try:
        yield directory
    finally:
        # Never recursively remove anything at a mountpoint, even on failure.
        if not directory.is_mount():
            directory.rmdir()


def import_disk(uid, write_export, complete):
    if not MAPPER.is_block_device():
        raise ZorinDiskError("The Zorin door disk is unavailable on this host.")
    with LAYOUT.open("rb") as source:
        layout = tomllib.load(source)
    table = command("dmsetup", "table", MAPPER.name)
    if table.returncode:
        raise ZorinDiskError("The Zorin door disk is unavailable on this host.")
    extents = list(linux_extents(layout, [line.split() for line in table.stdout.splitlines()]))
    if not extents:
        raise ZorinDiskError("The Zorin door disk does not match the installed layout.")
    with temporary_mountpoint() as directory, ExitStack() as processes:
        worker = None
        dirty = False
        for offset, size in extents:
            with partition_view(offset, size, directory) as (root, needs_recovery):
                dirty |= needs_recovery
                if root is None or not is_zorin(root):
                    continue
                homes = guest_homes(root)
                if not homes:
                    raise ZorinDiskError("No Zorin account with a home folder was found.")
                if uid is None and len(homes) > 1:
                    return {"ok": True, "state": "choose",
                            "accounts": [{"uid": number, "name": name} for number, name, _ in homes]}
                selected = [path for number, _, path in homes if uid is None or uid == number]
                if len(selected) != 1:
                    raise ZorinDiskError("That Zorin account is unavailable. Start a new import to choose again.")
                worker = processes.enter_context(kiosk_receiver())
                archive = processes.enter_context(tarfile.open(fileobj=worker.stdin, mode="w|"))
                write_export(archive, selected[0])
            break
        if worker is None:
            if dirty:
                raise ZorinDiskError("Start Zorin and shut it down normally before importing.")
            raise ZorinDiskError("A Zorin root filesystem was not found on the door disk.")
        # Only let the kiosk install after every source mount has been released.
        archive.addfile(tarfile.TarInfo(complete))
        archive.close()
        worker.stdin.close()
        response = worker.stdout.read()
        if worker.wait():
            raise ZorinDiskError("The kiosk could not finish importing its files.")
        return json.loads(response)
