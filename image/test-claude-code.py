#!/usr/bin/env python3
"""Check the host launcher and wrapper, and optionally a built mkosi root."""

import argparse
import configparser
import hashlib
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest


IMAGE = Path(__file__).resolve().parent
EXTRA = IMAGE / "mkosi.extra"
WRAPPER = "usr/bin/claude"
BINARY = "usr/lib/claude-code/claude"
LAUNCHER = "usr/lib/corridor/claude-code-terminal"
DESKTOP = "usr/share/applications/claude-code.desktop"


class ClaudeCodeTests(unittest.TestCase):
    root = None

    def run_with_stub(self, script, target, stub, *args, **env):
        with tempfile.TemporaryDirectory() as work:
            work = Path(work)
            command = work / "command"
            backend = work / "backend"
            home = work / "test home"
            home.mkdir()
            code = (EXTRA / script).read_text()
            self.assertIn(f"exec /{target} ", code)
            command.write_text(code.replace(f"exec /{target} ", f'exec "{backend}" '))
            backend.write_text("#!/bin/sh\n" + stub)
            backend.chmod(0o755)
            result = subprocess.run(["/bin/sh", command, *args], env={"HOME": str(home), **env},
                                    capture_output=True, text=True, check=True)
            return result.stdout.splitlines(), home

    def test_wrapper_sets_environment_and_forwards_arguments(self):
        self.assertTrue(os.access(EXTRA / WRAPPER, os.X_OK))
        flags = {"DISABLE_AUTOUPDATER": "1", "DISABLE_UPDATES": "1", "DISABLE_INSTALLATION_CHECKS": "1",
                 "USE_BUILTIN_RIPGREP": "0"}
        fields = (*flags, "CLAUDE_CONFIG_DIR", "@")
        stub = "printf '%s\\n' " + " ".join(f'"${field}"' for field in fields)
        output, home = self.run_with_stub(WRAPPER, BINARY, stub, "--version", "two words",
                                          **dict.fromkeys(fields[:-1], "inherited"))
        self.assertEqual(output, [*flags.values(), str(home / ".claude"), "--version", "two words"])

    def test_desktop_entry_opens_claude_in_home(self):
        desktop = configparser.ConfigParser(interpolation=None)
        desktop.read(EXTRA / DESKTOP)
        entry = desktop["Desktop Entry"]
        self.assertEqual(entry["Type"], "Application")
        self.assertEqual(entry["Name"], "Claude Code")
        self.assertEqual(entry["Exec"], f"/{LAUNCHER}")
        self.assertEqual(entry["TryExec"], f"/{WRAPPER}")
        self.assertFalse(entry.getboolean("Terminal"))
        for key in ("Hidden", "NoDisplay", "OnlyShowIn", "NotShowIn"):
            self.assertNotIn(key, entry)
        self.assertTrue(os.access(EXTRA / LAUNCHER, os.X_OK))
        output, home = self.run_with_stub(LAUNCHER, "usr/lib/corridor/terminal", 'printf "%s\\n" "$@"')
        self.assertEqual(output, ["--working-directory", str(home), "-e", f"/{WRAPPER}"])

    def test_built_root(self):
        if self.root is None:
            self.skipTest("pass --root to check the built image")
        for relative in (WRAPPER, BINARY, LAUNCHER, "usr/bin/rg", "usr/bin/git"):
            with self.subTest(path=relative):
                path = self.root / relative
                self.assertTrue(path.is_file() and os.access(path, os.X_OK))
        for relative in (WRAPPER, LAUNCHER, DESKTOP):
            self.assertEqual((self.root / relative).read_bytes(), (EXTRA / relative).read_bytes(), relative)
        build = (IMAGE / "mkosi.build.chroot").read_text()
        pin, = re.findall(r"^\s*claude_sha256=([0-9a-f]{64})$", build, re.MULTILINE)
        with (self.root / BINARY).open("rb") as binary:
            self.assertEqual(hashlib.file_digest(binary, "sha256").hexdigest(), pin)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, help="directory tree of the built image")
    ClaudeCodeTests.root = parser.parse_args().root
    unittest.main(argv=[__file__], verbosity=2)
