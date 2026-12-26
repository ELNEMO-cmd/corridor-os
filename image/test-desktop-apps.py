#!/usr/bin/env python3
"""Offline host desktop integration checks; optionally inspect an existing --root."""
import argparse
import configparser
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import tarfile
import tempfile
import unittest
from unittest.mock import patch

IMAGE = Path(__file__).resolve().parent
EXTRA = IMAGE / "mkosi.extra"
SPECS = json.loads((IMAGE / "desktop-apps.json").read_text())
module = importlib.util.spec_from_file_location("desktop_installer", IMAGE / "install-desktop-apps.py")
installer = importlib.util.module_from_spec(module)
module.loader.exec_module(installer)


class DesktopTests(unittest.TestCase):
    root = None

    def test_pins_and_build_hook(self):
        expected = {
            "chatgpt": ("26.1215.41732", "35f490c7ccc48228f34078d1f226149cd768b306c2015d8e0538b11101041ba1"),
            "claude-desktop": ("19.39161.4", "ddd61c133cdafbc7b025a6ef030efe71c2fc99fb78bab394f346dba8a4a686a5"),
            "antigravity": ("2.42.0-6194469217894400", "3d676365baf5620584ddd81e14f25b62d6886f8dd75305ec06d2827cbf8987b2"),
            "antigravity-ide": ("2.10.0-5643617398816768", "f95d60362a342e7a19186825b4dde57d5031eb9d1c820519a967ed2fc824d09d"),
        }
        self.assertEqual(set(SPECS), set(expected))
        for app, spec in SPECS.items():
            self.assertEqual((spec["version"], spec["sha256"]), expected[app])
            self.assertTrue(spec["url"].startswith("https://"))
            self.assertIn(spec["version"], spec["url"])
        build = (IMAGE / "mkosi.build.chroot").read_text()
        self.assertIn('python3 "$SRCDIR/image/install-desktop-apps.py" --dest "$DESTDIR"', build)
        self.assertIn('visudo -cf "$DESTDIR/etc/sudoers.d/90-workbench"', build)

    def test_wrappers(self):
        for app in SPECS:
            with self.subTest(app=app), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                backend = work / "backend"
                backend.write_text('#!/bin/sh\nprintf "%s\\n" "$PWD" "$XDG_CONFIG_HOME" "$DISABLE_AUTOUPDATER" "$DISABLE_UPDATES" "$TMPDIR" "$@"\n')
                backend.chmod(0o755)
                bus = work / "dbus-update-activation-environment"
                bus.write_text('#!/bin/sh\nprintf "%s\n" "$XDG_CURRENT_DESKTOP" "$WAYLAND_DISPLAY" "$@" > "$DBUS_TEST_LOG"\n')
                bus.chmod(0o755)
                wrapper = EXTRA / "usr/bin" / app
                self.assertTrue(os.access(wrapper, os.X_OK))
                text = wrapper.read_text()
                self.assertNotIn("--no-sandbox", text)
                text = text.replace(f"exec /usr/lib/{app}/corridor-executable ", f'exec "{backend}" ')
                command = work / "wrapper"
                command.write_text(text)
                for config in (None, str(work / "custom config")):
                    env = {"HOME": str(work / "test home"), "PATH": os.defpath,
                           "DISABLE_AUTOUPDATER": "0", "DISABLE_UPDATES": "0", "TMPDIR": "/bad"}
                    if config:
                        env.update(XDG_CONFIG_HOME=config, WAYLAND_DISPLAY="wayland-test",
                                   PATH=str(work) + ":" + os.defpath, DBUS_TEST_LOG=str(work / "bus.log"))
                    result = subprocess.run(["sh", command, "two words", "--version"], env=env,
                                            capture_output=True, text=True, check=True)
                    self.assertEqual(result.stdout.splitlines(), ["/tmp", config or env["HOME"] + "/.config",
                                     "1", "1", "/tmp", "--ozone-platform=wayland",
                                     "--enable-features=UseOzonePlatform", "--disable-updates", "two words", "--version"])
                    if config:
                        self.assertEqual((work / "bus.log").read_text().splitlines(),
                                         ["sway", "wayland-test", "--systemd", "XDG_CURRENT_DESKTOP", "WAYLAND_DISPLAY"])

    def test_home_desktop_visibility(self):
        home = (EXTRA / "usr/lib/corridor/home_apps.py").read_text()
        self.assertIn("app.should_show() and executable(app)", home)
        for app in SPECS:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read(IMAGE / "desktop-apps" / (app + ".desktop"))
            entry = parser["Desktop Entry"]
            self.assertEqual(entry["Type"], "Application")
            self.assertEqual(entry["Exec"], f"/usr/bin/{app} %U")
            self.assertEqual(entry["TryExec"], f"/usr/bin/{app}")
            self.assertEqual(entry["Icon"], app)
            self.assertFalse(entry.getboolean("Terminal"))
            for field in ("Hidden", "NoDisplay", "OnlyShowIn", "NotShowIn"):
                self.assertNotIn(field, entry)

    def test_sudoers(self):
        path = IMAGE / "workbench.sudoers"
        build = (IMAGE / "mkosi.build.chroot").read_text()
        self.assertIn('install -Dm440 "$SRCDIR/image/workbench.sudoers"', build)
        rules = [line for line in path.read_text().splitlines() if line and not line.startswith("#")]
        self.assertEqual(rules, ["kullanici ALL=(ALL:ALL) ALL"])
        if shutil.which("visudo"):
            subprocess.run(["visudo", "-cf", path], check=True, capture_output=True)

    def test_runtime_packages(self):
        conf = (IMAGE / "mkosi.conf").read_text()
        packages = {line.strip() for line in conf.split("\nPackages=\n", 1)[1].split("\nKernelModules=", 1)[0].splitlines()
                    if line.strip() and not line.strip().startswith("#")}
        required = "sudo nodejs nodejs-npm python3-pip gcc make tmux htop nano vim-minimal unzip zip tar which openssh-clients file less bind-utils iputils gtk3 nss nspr atk at-spi2-atk at-spi2-core cups-libs libnotify mesa-libgbm alsa-lib libXScrnSaver libsecret libxkbcommon xdg-utils xdg-desktop-portal xdg-desktop-portal-gtk tpm2-tss libusb1"
        self.assertLessEqual(set(required.split()), packages)
        self.assertIn("WithRecommends=no", conf)

    def archive_fixture(self, work, app, deb):
        payload = work / "payload"
        bundle = payload / ("opt/Test App" if deb else "Antigravity IDE")
        bundle.mkdir(parents=True)
        binary = bundle / "arbitrary-electron-name"
        binary.write_bytes(b"\x7fELFfixture-not-executed")
        binary.chmod(0o755)
        (bundle / "chrome-sandbox").write_bytes(b"sandbox fixture")
        (bundle / "chrome-sandbox").chmod(0o755)
        (bundle / "chrome_crashpad_handler").write_bytes(b"\x7fELFhelper")
        (bundle / "chrome_crashpad_handler").chmod(0o755)
        resources = bundle / "resources/app"
        resources.mkdir(parents=True)
        (resources / "product.json").write_text('{"updateUrl":"https://invalid","nameShort":"Test"}')
        (bundle / "resources/app-update.yml").write_text("url: https://invalid\n")
        (bundle / "icon.png").write_bytes(b"fixture icon")
        spec = {"version": "1.2.3", "format": "deb" if deb else "tar.gz", "package": app}
        if deb:
            link = payload / "usr/bin" / app
            link.parent.mkdir(parents=True)
            link.symlink_to("/opt/Test App/arbitrary-electron-name")
            desktop = payload / "usr/share/applications/test.desktop"
            desktop.parent.mkdir(parents=True)
            desktop.write_text(f'[Desktop Entry]\nExec=/usr/bin/{app} %U\nIcon=/opt/Test App/icon.png\nMimeType=x-scheme-handler/test;\n')
            control = work / "control"
            control.mkdir()
            (control / "control").write_text(f"Package: {app}\nVersion: 1.2.3\nArchitecture: amd64\nDepends: libgtk-3-0, libnss3\n")
            (work / "debian-binary").write_text("2.0\n")
            for source, name in ((control, "control.tar.gz"), (payload, "data.tar.xz")):
                with tarfile.open(work / name, "w:gz" if "gz" in name else "w:xz") as tar:
                    tar.add(source, arcname=".")
            archive = work / "fixture.deb"
            subprocess.run(["ar", "rc", archive, work / "debian-binary", work / "control.tar.gz", work / "data.tar.xz"], check=True)
        else:
            archive = work / "fixture.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(payload, arcname=".")
        spec["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
        return archive, spec

    def test_install_deb_and_tar_without_running_payload(self):
        for app, deb in (("chatgpt", True), ("antigravity-ide", False)):
            with self.subTest(app=app), tempfile.TemporaryDirectory() as temporary:
                work = Path(temporary)
                archive, spec = self.archive_fixture(work, app, deb)
                dest = work / "dest"
                with patch.object(installer.os, "chown") as chown:
                    installer.install(archive, dest, app, spec)
                target = dest / "usr/lib" / app
                chown.assert_called_once_with(target / "chrome-sandbox", 0, 0)
                self.assertEqual(stat.S_IMODE((target / "chrome-sandbox").stat().st_mode), 0o4755)
                self.assertEqual((target / "corridor-executable").read_bytes(), b"\x7fELFfixture-not-executed")
                self.assertNotIn("updateUrl", json.loads((target / "resources/app/product.json").read_text()))
                self.assertFalse((target / "resources/app-update.yml").exists())
                self.assertEqual((dest / "usr/share/pixmaps" / (app + ".png")).read_bytes(), b"fixture icon")
                desktop = (dest / "usr/share/applications" / (app + ".desktop")).read_text()
                self.assertTrue(desktop.startswith((IMAGE / "desktop-apps" / (app + ".desktop")).read_text()))
                if deb:
                    self.assertIn("MimeType=x-scheme-handler/test;", desktop)

    def test_hash_rejected_before_extraction(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            archive = work / "bad.deb"
            archive.write_bytes(b"this must not reach ar/tar")
            with patch.object(installer, "deb_payload") as unpack:
                with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                    installer.install(archive, work / "dest", "chatgpt", SPECS["chatgpt"])
                unpack.assert_not_called()
            self.assertFalse((work / "dest").exists())

    def test_wrong_deb_version_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            archive, spec = self.archive_fixture(work, "chatgpt", True)
            spec["version"] = "wrong"
            with self.assertRaisesRegex(ValueError, "unexpected Version"):
                installer.install(archive, work / "dest", "chatgpt", spec)

    def test_unsafe_tar_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            archive = work / "bad.tar.gz"
            with tarfile.open(archive, "w:gz") as tar:
                member = tarfile.TarInfo("../escape")
                member.size = 3
                tar.addfile(member, io.BytesIO(b"bad"))
            with self.assertRaisesRegex(ValueError, "unsafe archive member"):
                installer.unpack(archive, work / "payload")
            self.assertFalse((work / "escape").exists())

    def test_ambiguous_tar_launcher_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            archive, spec = self.archive_fixture(work, "antigravity-ide", False)
            second = work / "payload/Antigravity IDE/second-main"
            second.write_bytes(b"\x7fELFsecond")
            second.chmod(0o755)
            with tarfile.open(archive, "w:gz") as tar:
                tar.add(work / "payload", arcname=".")
            spec["sha256"] = hashlib.sha256(archive.read_bytes()).hexdigest()
            with self.assertRaisesRegex(ValueError, "expected one Electron launcher"):
                installer.install(archive, work / "dest", "antigravity-ide", spec)
            self.assertFalse((work / "dest").exists())

    def test_artifact_budget(self):
        with tempfile.TemporaryDirectory() as temporary:
            work = Path(temporary)
            for name in ("root.erofs", "root.erofs.verity", "corridor.efi"):
                (work / name).write_bytes(b"12345")
            command = ["python3", str(IMAGE / "check-image-budget.py"), "--new", str(work),
                       "--previous", str(work), "--reserve-mib", "0"]
            result = subprocess.run([*command, "--capacity-gib", str(30 / 2**30)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            result = subprocess.run([*command, "--capacity-gib", str(29 / 2**30)], capture_output=True, text=True)
            self.assertEqual(result.returncode, 1)
            self.assertIn("exceed capacity", result.stderr)

    def test_built_root(self):
        if self.root is None:
            self.skipTest("pass --root to check an already built image")
        for app, spec in SPECS.items():
            target = self.root / "usr/lib" / app
            meta = json.loads((target / "corridor-package.json").read_text())
            self.assertEqual(meta["sha256"], spec["sha256"])
            self.assertEqual(meta["version"], spec["version"])
            self.assertTrue(os.access(target / "corridor-executable", os.X_OK))
            with (target / "corridor-executable").open("rb") as binary:
                self.assertEqual(hashlib.file_digest(binary, "sha256").hexdigest(), meta["executable_sha256"])
            sandbox = (target / "chrome-sandbox").stat()
            self.assertEqual((sandbox.st_uid, sandbox.st_gid, stat.S_IMODE(sandbox.st_mode)), (0, 0, 0o4755))
            relative = f"usr/bin/{app}"
            self.assertEqual((self.root / relative).read_bytes(), (EXTRA / relative).read_bytes())
            relative = f"usr/share/applications/{app}.desktop"
            self.assertTrue((self.root / relative).read_text().startswith((IMAGE / "desktop-apps" / (app + ".desktop")).read_text()))
            self.assertTrue(any((self.root / "usr/share/pixmaps").glob(app + ".*")))
        sudo = self.root / "etc/sudoers.d/90-workbench"
        self.assertEqual(sudo.read_bytes(), (IMAGE / "workbench.sudoers").read_bytes())
        self.assertEqual((sudo.stat().st_uid, sudo.stat().st_gid, stat.S_IMODE(sudo.stat().st_mode)), (0, 0, 0o440))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path)
    DesktopTests.root = parser.parse_args().root
    unittest.main(argv=[__file__], verbosity=2)
