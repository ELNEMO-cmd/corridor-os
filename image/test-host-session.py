#!/usr/bin/env python3
"""Exercise offline imports, their backups, and compositor close routing."""
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parent / "mkosi.extra/usr/lib/corridor"
sys.path.insert(0, str(SCRIPTS))
import zorin_import_disk

loader = importlib.machinery.SourceFileLoader("zorin_import", str(SCRIPTS / "import-from-zorin"))
spec = importlib.util.spec_from_loader(loader.name, loader)
zorin_import = importlib.util.module_from_spec(spec)
loader.exec_module(zorin_import)


class ImportTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        home = self.home = Path(work.name) / "host"
        self.config = home / ".config"
        self.data = home / ".local/share"
        self.home.mkdir()
        self.export = Path(work.name) / "export"
        self.export.mkdir()

    def fixture(self, relative, contents):
        path = self.export / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(contents)
        return path

    def run_import(self, profile=None):
        backup, _ = zorin_import.import_files(self.export, profile, self.home, self.config, self.data)
        return backup

    def test_import_copies_settings_sessions_extensions_and_fonts(self):
        profile_root = Path(".config") / zorin_import.BRAVE
        fixtures = {
            Path(".zshrc"): self.home / ".zshrc",
            Path(".config/alacritty/alacritty.toml"): self.config / "alacritty/alacritty.toml",
            Path(".oh-my-zsh/custom/example.zsh"): self.home / ".oh-my-zsh/custom/example.zsh",
            Path("fonts/example.ttf"): self.data / "fonts/zorin-import/example.ttf",
        }
        for item in ("Local State", "Default/Bookmarks", "Default/Preferences", "Default/Sessions/Session_1",
                     "Profile 1/Preferences", "Profile 1/Extensions/sample/manifest.json"):
            fixtures[profile_root / item] = self.config / zorin_import.BRAVE / item
        for input_path in fixtures:
            self.fixture(input_path, "fixture")
        self.fixture(profile_root / "Default/Login Data", "local encryption")
        self.fixture(profile_root / "Default/Network/Cookies", "local encryption")
        self.fixture(profile_root / "Default/Cache/entry", "volatile")
        dangling = self.export / profile_root / "SingletonLock"
        dangling.symlink_to("old-lock")
        self.assertFalse(self.run_import())
        for output_path in fixtures.values():
            self.assertEqual(output_path.read_text(), "fixture")
        for omitted in ("SingletonLock", "Default/Login Data", "Default/Network/Cookies", "Default/Cache"):
            self.assertFalse((self.config / zorin_import.BRAVE / omitted).exists())

    def test_single_profile_and_repeated_import_preserve_previous_copy(self):
        profile = self.fixture("input-profile/Preferences", "{}").parent
        self.fixture(".zshrc", "first")
        self.assertFalse(self.run_import(profile))
        self.fixture(".zshrc", "second")
        self.assertTrue(self.run_import(profile))
        self.assertEqual((self.home / ".zshrc").read_text(), "second")
        [previous] = (self.home / ".local/state/corridor/imports").glob("import-*/previous/*/.zshrc")
        self.assertEqual(previous.read_text(), "first")
        self.assertTrue((self.config / zorin_import.BRAVE / "Default/Preferences").is_file())
        self.assertFalse(self.run_import(profile))
        self.assertEqual(list((self.home / ".local/state/corridor/imports").glob("import-*")), [previous.parents[2]])

    def test_invalid_profile_changes_no_earlier_items(self):
        self.fixture(".zshrc", "fixture")
        empty = self.export / "empty"
        empty.mkdir()
        with self.assertRaises(zorin_import.ImportErrorMessage):
            self.run_import(empty)
        self.assertFalse((self.home / ".zshrc").exists())

    def test_exports_do_not_copy_symbolic_links(self):
        source = self.fixture(".config/alacritty/alacritty.toml", "fixture")
        (source.parent / "symlink").symlink_to(source)
        self.assertFalse(self.run_import())
        self.assertFalse((self.config / "alacritty/symlink").is_symlink())

    def test_import_never_traverses_linked_export_or_destination_parents(self):
        private = self.home / "private"
        private.mkdir()
        (private / "alacritty").mkdir()
        (private / "alacritty" / "secret").write_text("private fixture")
        (self.export / ".config").symlink_to(private)
        self.fixture(".zshrc", "fixture")
        self.assertFalse(self.run_import())
        self.assertFalse((self.config / "alacritty").exists())
        (self.export / ".config").unlink()
        self.fixture(".config/alacritty/alacritty.toml", "fixture")
        self.config.symlink_to(private)
        with self.assertRaises(zorin_import.ImportErrorMessage):
            self.run_import()
        self.assertEqual((private / "alacritty" / "secret").read_text(), "private fixture")

    def export_stream(self, complete):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode="w|") as archive:
            zorin_import.write_export(archive, self.export)
            if complete:
                archive.addfile(tarfile.TarInfo(zorin_import.COMPLETE))
        stream.seek(0)
        return stream

    def test_streamed_import_reports_items_and_uses_the_same_allowlist(self):
        profile = Path(".config") / zorin_import.BRAVE
        self.fixture(".zshrc", "fixture")
        self.fixture(".local/share/fonts/sample.ttf", "fixture")
        self.fixture(profile / "Default/Preferences", "{}")
        self.fixture(profile / "Profile 1/Preferences", "{}")
        self.fixture(profile / "Default/Sessions/Session_1", "fixture")
        self.fixture(profile / "Default/Network/Cookies", "private fixture")
        self.fixture(profile / "Profile 1/Login Data", "private fixture")
        self.fixture(".config/alacritty/alacritty.toml", "fixture")
        self.fixture(".config/alacritty/.git/config", "private fixture")
        unrelated = self.fixture("unrelated", "private fixture")
        (self.export / ".config/alacritty/link").symlink_to(unrelated)
        stream = self.export_stream(complete=True)
        self.assertNotIn(b"private fixture", stream.getvalue())
        backup, items = zorin_import.receive_export(stream, self.home, self.config, self.data)
        self.assertFalse(backup)
        self.assertEqual(items, ["Alacritty", "zsh", "Fonts", "Brave profile"])
        self.assertTrue((self.home / profile / "Default/Sessions/Session_1").is_file())
        self.assertTrue((self.home / profile / "Profile 1/Preferences").is_file())
        self.assertFalse((self.home / profile / "Default/Network/Cookies").exists())
        self.assertFalse((self.home / profile / "Profile 1/Login Data").exists())
        self.assertFalse(list(self.home.glob(".zorin-import-*")))

    def test_streamed_import_requires_completed_reader_and_closed_brave(self):
        self.fixture(".zshrc", "fixture")
        self.fixture(Path(".config") / zorin_import.BRAVE / "Default/Preferences", "{}")
        with self.assertRaisesRegex(zorin_import.ImportErrorMessage, "interrupted"):
            zorin_import.receive_export(self.export_stream(complete=False), self.home, self.config, self.data)
        with patch.object(zorin_import, "active_brave", return_value=True):
            with self.assertRaisesRegex(zorin_import.ImportErrorMessage, "Close every host Brave"):
                zorin_import.receive_export(self.export_stream(complete=True), self.home, self.config, self.data)
        self.assertFalse((self.home / ".zshrc").exists())
        self.assertFalse(list(self.home.glob(".zorin-import-*")))

    def test_guest_accounts_are_real_owned_homes_on_the_zorin_root(self):
        self.fixture("usr/lib/os-release", 'ID="zorin"\n')
        (self.export / "etc").mkdir()
        (self.export / "etc/os-release").symlink_to("../usr/lib/os-release")
        self.assertTrue(zorin_import_disk.is_zorin(self.export))
        uid = max(1000, os.getuid())
        valid = self.export / "home/account"
        valid.mkdir(parents=True)
        if os.getuid() == 0:
            os.chown(valid, uid, -1)
        (self.export / "home/linked").symlink_to(valid)
        self.fixture("etc/passwd", "\n".join((
            f"account:x:{uid}:{uid}::/home/account:/bin/zsh",
            f"broken:x:{uid}:{uid}::/home/missing:/bin/zsh",
            f"linked:x:{uid}:{uid}::/home/linked:/bin/zsh",
            f"service:x:{uid}:{uid}::/home/account:/usr/sbin/nologin",
            f"elsewhere:x:{uid}:{uid}::/outside:/bin/zsh",
        )))
        self.assertEqual(zorin_import_disk.guest_homes(self.export), [(uid, "account", valid)])

    def test_read_only_view_unmounts_on_error_and_skips_journal_recovery(self):
        loop = self.export / "fake-loop"
        superblock = bytearray(2048)
        superblock[0x438:0x43C] = b"\x53\xef\x01\x00"
        loop.write_bytes(superblock)

        def fake_command(*args):
            output = str(loop) + "\n" if args[:2] == ("losetup", "--find") else ""
            return subprocess.CompletedProcess(args, 0, stdout=output)

        with patch.object(zorin_import_disk, "command", side_effect=fake_command) as command:
            with self.assertRaisesRegex(RuntimeError, "stream failed"):
                with zorin_import_disk.partition_view(512, 4096, self.export) as view:
                    self.assertEqual(view, (self.export, False))
                    raise RuntimeError("stream failed")
            commands = [call.args for call in command.call_args_list]
            self.assertIn("--read-only", commands[0])
            self.assertIn("ro,noload,nosuid,nodev,noexec", commands[1])
            self.assertEqual(commands[2], ("losetup", "--detach", str(loop)))
            self.assertEqual(commands[3], ("umount", "-n", str(self.export)))
            command.reset_mock()
            superblock[0x460] = 4
            loop.write_bytes(superblock)
            with zorin_import_disk.partition_view(512, 4096, self.export) as view:
                self.assertEqual(view, (None, True))
            self.assertEqual([call.args[0] for call in command.call_args_list], ["losetup", "losetup"])


class CloseTests(unittest.TestCase):
    def test_focused_host_leaf_only(self):
        with tempfile.TemporaryDirectory() as work:
            directory = Path(work)
            fixture = directory / "tree.json"
            log = directory / "commands"
            for cmd, script in {
                "swaymsg": 'case "$2" in get_tree) cat "$TREE";; get_workspaces) cat "$WORKSPACES";; *) printf "%s\\n" "$*" >>"$LOG";; esac',
                "gapplication": 'printf "%s\\n" "$*" >>"$LOG"',
            }.items():
                file = directory / cmd
                file.write_text("#!/bin/sh\n" + script + "\n")
                file.chmod(0o700)
            workspaces = directory / "workspaces.json"
            env = dict(os.environ, PATH=f"{directory}:{os.environ['PATH']}", TREE=str(fixture), LOG=str(log),
                       WORKSPACES=str(workspaces))
            for workspace, app, focused, expected in (
                ("ultra", "Alacritty", True, "-q [con_id=42] kill\n"),
                ("3", "brave-browser", True, "-q [con_id=42] kill\n"),
                ("ultra", "org.corridor.Home", True, "action org.corridor.Home close-settings\n"),
                ("ultra", "Alacritty", False, "action org.corridor.Home close-settings\n"),
                ("3", "Alacritty", False, ""),
                ("ultra", "corridor-zorin", True, ""),
                ("ultra", "corridor-windows", True, ""),
                ("zorin", "corridor-zorin", True, ""),
                ("windows", "corridor-windows", True, ""),
            ):
                with self.subTest(workspace=workspace, app=app, focused=focused):
                    fixture.write_text(json.dumps({
                        "nodes": [{"type": "workspace", "name": workspace, "floating_nodes": [
                            {"app_id": app, "focused": focused, "id": 42, "shell": "xdg_shell"},
                            {"app_id": "unfocused", "focused": False, "id": 41, "shell": "xdg_shell"},
                        ]}]
                    }))
                    workspaces.write_text(json.dumps([{"name": workspace, "focused": True}]))
                    log.write_text("")
                    subprocess.run([SCRIPTS / "close-host-window"], check=True, env=env)
                    self.assertEqual(log.read_text(), expected)


class DesktopTests(unittest.TestCase):
    def test_open_app_creates_a_numbered_workspace_only_from_home(self):
        with tempfile.TemporaryDirectory() as work:
            folder = Path(work)
            command = folder / "swaymsg"
            command.write_text(
                '#!/bin/sh\nif [ "$1" = -r ]; then cat "$WORKSPACES"; else printf "%s\\n" "$*" > "$LOG"; fi\n'
            )
            command.chmod(0o700)
            ws, log = folder / "workspaces", folder / "log"
            env = dict(os.environ, PATH=f"{folder}:{os.environ['PATH']}", WORKSPACES=str(ws), LOG=str(log))
            for focus, expected in (("ultra", "2"), ("1", ""), ("windows", "")):
                with self.subTest(focus=focus):
                    ws.write_text(json.dumps([{"name": name, "focused": name == focus}
                                              for name in ("ultra", "1", "3", "windows")]))
                    result = subprocess.run([SCRIPTS / "host-desktop", "open-app"], env=env, check=True,
                                            text=True, capture_output=True)
                    self.assertEqual(result.stdout.strip(), expected)
                    if expected:
                        self.assertEqual(log.read_text(), "-q workspace --no-auto-back-and-forth 2; mode default\n")
                        log.unlink()
                    else:
                        self.assertFalse(log.exists())


if __name__ == "__main__":
    os.umask(0o077)
    unittest.main()
