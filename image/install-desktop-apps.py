#!/usr/bin/env python3
"""Build-only installer. --archives permits fully offline, hash-checked installation.

Never runs Debian maintainer scripts or imports their repositories/services.
Logs control metadata, desktop entries, original paths and installed byte counts.
"""
import argparse
import configparser
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import tarfile
import tempfile

IMAGE = Path(__file__).resolve().parent


def launcher_elf(launcher):
    """The ELF a tiny `exec "$(dirname "$(readlink -f "$0")")/NAME" "$@"` launcher starts, else None."""
    if not launcher.is_file() or launcher.stat().st_size > 512 or not os.access(launcher, os.X_OK):
        return None
    lines = [l for l in launcher.read_text(errors="replace").splitlines() if l.strip()]
    if len(lines) != 2 or lines[0] != "#!/bin/sh":
        return None
    prefix, suffix = 'exec "$(dirname "$(readlink -f "$0")")/', '" "$@"'
    if not (lines[1].startswith(prefix) and lines[1].endswith(suffix)):
        return None
    name = lines[1][len(prefix):-len(suffix)]
    elf = (launcher.parent / name).resolve()
    if "/" in name or not elf.is_relative_to(launcher.parent.resolve()) or not elf.is_file() \
            or not os.access(elf, os.X_OK):
        return None
    with elf.open("rb") as source:
        return elf if source.read(4) == b"\x7fELF" else None


def unpack(archive, target):
    # Inspect tar paths before filtered extraction (including data.tar.zst on Fedora Python).
    listing = subprocess.check_output(["tar", "-tf", str(archive)], text=True)
    for name in listing.splitlines():
        path = Path(name)
        if path.is_absolute() or ".." in path.parts:
            raise ValueError(f"unsafe archive member: {name}")
    # Python's data filter rejects links escaping the extraction root and special files.
    # Debian's /usr/bin symlinks may be absolute; resolve them only as metadata below.
    with tarfile.open(archive) as source:
        members = source.getmembers()
        for member in members:
            if member.issym() and member.linkname.startswith("/"):
                member.linkname = os.path.relpath(target / member.linkname.lstrip("/"),
                                                 target / Path(member.name).parent)
        source.extractall(target, members=members, filter="data")


def deb_payload(archive, work, spec):
    members = subprocess.check_output(["ar", "t", str(archive)], text=True).splitlines()
    for kind in ("control", "data"):
        member, = [name for name in members if name.startswith(kind + ".tar")]
        compressed = work / member
        with compressed.open("wb") as output:
            subprocess.run(["ar", "p", str(archive), member], stdout=output, check=True)
        folder = work / kind
        folder.mkdir()
        unpack(compressed, folder)
    control = (work / "control/control").read_text()
    fields = dict(line.split(": ", 1) for line in control.splitlines()
                  if ": " in line and not line.startswith(" "))
    for key, expected in (("Package", spec["package"]), ("Version", spec["version"]),
                          ("Architecture", "amd64")):
        if fields.get(key) != expected:
            raise ValueError(f"unexpected {key}: {fields.get(key)!r}")
    print(control, flush=True)
    return work / "data"


def install(archive, dest, app, spec):
    with archive.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != spec["sha256"]:
        raise ValueError(f"{app}: SHA-256 mismatch")
    with tempfile.TemporaryDirectory(prefix="desktop-payload-") as temporary:
        work = Path(temporary)
        if spec["format"] == "deb":
            payload = deb_payload(archive, work, spec)
        else:
            payload = work / "data"
            payload.mkdir()
            unpack(archive, payload)
        entries = []
        for path in sorted(payload.rglob("*.desktop")):
            parser = configparser.ConfigParser(interpolation=None, strict=False)
            parser.read(path)
            if parser.has_section("Desktop Entry"):
                entry = dict(parser["Desktop Entry"])
                entries.append(entry)
                print(f"{app}: {path.relative_to(payload)}: {entry}", flush=True)
        # Resolve the original Debian desktop launcher, including usr/bin -> opt links.
        candidates = set()
        launch_entries = []
        for entry in entries:
            command = shlex.split(entry.get("exec", ""))
            if not command:
                continue
            candidate = payload / command[0].lstrip("/")
            if not command[0].startswith("/"):
                candidate = payload / "usr/bin" / command[0]
            candidate = candidate.resolve()
            if (candidate.is_relative_to(payload.resolve()) and candidate.is_file()
                    and os.access(candidate, os.X_OK)
                    and (candidate.parent / "chrome-sandbox").is_file()):
                candidates.add(candidate)
                launch_entries.append(entry)
            elif candidate.is_relative_to(payload.resolve()) and (elf := launcher_elf(candidate)):
                # Chromium bundles without chrome-sandbox (ChatGPT) use the user-namespace sandbox.
                candidates.add(elf)
                launch_entries.append(entry)
        if spec["format"] != "deb" and not candidates:
            # Electron tarballs need not ship a desktop entry. Discover the unique main
            # ELF beside chrome-sandbox; never guess an executable path or run the payload.
            for sandbox in payload.rglob("chrome-sandbox"):
                for candidate in sandbox.parent.iterdir():
                    if (not candidate.is_file() or candidate.is_symlink()
                            or not os.access(candidate, os.X_OK)
                            or candidate.name in ("chrome-sandbox", "chrome_crashpad_handler", "crashpad_handler")
                            or ".so" in candidate.name):
                        continue
                    with candidate.open("rb") as source:
                        if source.read(4) == b"\x7fELF":
                            candidates.add(candidate.resolve())
        if len(candidates) != 1:
            raise ValueError(f"{app}: expected one Electron launcher, found {sorted(map(str, candidates))}")
        binary, = candidates
        bundle = binary.parent
        icons = []
        for entry in entries:
            icon = entry.get("icon", "")
            if icon:
                icons.extend(p for p in payload.rglob("*") if p.is_file()
                             and p.suffix in (".png", ".svg")
                             and (p.stem == icon or str(p.relative_to(payload)) == icon.lstrip("/")))
        if not icons:
            icons = [p for p in bundle.rglob("*") if p.is_file()
                     and p.suffix in (".png", ".svg")
                     and p.stem.lower() in ("icon", "code", "antigravity", "antigravity-ide")]
        if not icons:
            # Some tarballs only ship .ico icons; use the image-owned fallback instead.
            fallback = IMAGE / "desktop-apps" / (app + ".svg")
            if not fallback.is_file():
                raise ValueError(f"{app}: package icon not found")
            icons = [fallback]
        icon = max(icons, key=lambda p: p.stat().st_size)
        target = dest / "usr/lib" / app
        target.parent.mkdir(parents=True, exist_ok=True)
        # No absolute symlinks or links outside the relocated bundle may survive.
        for link in bundle.rglob("*"):
            if link.is_symlink() and (os.path.isabs(os.readlink(link))
                                      or not link.resolve().is_relative_to(bundle.resolve())):
                raise ValueError(f"{app}: external bundle symlink: {link}")
        shutil.copytree(bundle, target, symlinks=True)
        (target / "corridor-executable").symlink_to(binary.name)
        # Image-managed versions: do not carry electron-builder update feeds.
        for update in target.rglob("app-update.yml"):
            update.unlink()
        product = target / "resources/app/product.json"
        if product.is_file():
            data = json.loads(product.read_text())
            data.pop("updateUrl", None)
            product.write_text(json.dumps(data, indent=2) + "\n")
        sandbox = target / "chrome-sandbox"
        if sandbox.is_file():
            os.chown(sandbox, 0, 0)
            sandbox.chmod(0o4755)
        icons_dir = dest / "usr/share/pixmaps"
        icons_dir.mkdir(parents=True, exist_ok=True)
        # Stable pixmaps name, independent of the upstream icon theme name.
        icon_target = icons_dir / (app + icon.suffix)
        shutil.copyfile(icon, icon_target)
        desktop = dest / "usr/share/applications" / (app + ".desktop")
        desktop.parent.mkdir(parents=True, exist_ok=True)
        template = IMAGE / "desktop-apps" / desktop.name
        text = template.read_text()
        # Preserve upstream login URL handlers and window identity, keeping our Exec.
        for field in ("MimeType", "StartupWMClass"):
            values = {entry[field.lower()] for entry in launch_entries if field.lower() in entry}
            if len(values) > 1:
                raise ValueError(f"{app}: conflicting desktop {field}: {values}")
            if values:
                text += field + "=" + values.pop() + "\n"
        desktop.write_text(text)
        wrapper = dest / "usr/bin" / app
        wrapper.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(IMAGE / "mkosi.extra/usr/bin" / app, wrapper)
        wrapper.chmod(0o755)
        licenses = payload / "usr/share/doc"
        if licenses.is_dir():
            for path in licenses.rglob("*"):
                if path.is_file() and (path.name == "copyright" or path.name.upper().startswith("LICENSE")):
                    output = dest / "usr/share/licenses" / app / path.relative_to(licenses)
                    output.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(path, output)
        with binary.open("rb") as source:
            executable_sha256 = hashlib.file_digest(source, "sha256").hexdigest()
        metadata = {"version": spec["version"], "sha256": actual,
                    "executable_sha256": executable_sha256,
                    "original_binary": str(binary.relative_to(payload)),
                    "executable": binary.name,
                    "installed_bytes": sum(p.stat().st_size for p in target.rglob("*") if p.is_file() and not p.is_symlink())}
        (target / "corridor-package.json").write_text(json.dumps(metadata, indent=2) + "\n")
        print(f"{app}: {metadata}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dest", required=True, type=Path)
    parser.add_argument("--archives", type=Path, help="directory containing <app>.deb or <app>.tar.gz")
    args = parser.parse_args()
    specs = json.loads((IMAGE / "desktop-apps.json").read_text())
    with tempfile.TemporaryDirectory(prefix="desktop-download-") as temporary:
        for app, spec in specs.items():
            filename = app + "." + spec["format"]
            archive = (args.archives or Path(temporary)) / filename
            if args.archives is None:
                subprocess.run(["curl", "-fsSL", "--retry", "3", "--proto", "=https",
                                "--proto-redir", "=https", "-o", str(archive), spec["url"]], check=True)
            install(archive, args.dest, app, spec)
            if args.archives is None:
                archive.unlink()
    subprocess.run(["update-desktop-database", str(args.dest / "usr/share/applications")], check=True)


if __name__ == "__main__":
    main()
