#!/usr/bin/env python3
"""Install the hidden interactive UIA daemon through the laptop's QGA socket.

Run on the laptop: python3 install_uiad.py [--qga /run/corridor/windows.qga]
The adjacent uiad.ps1 is uploaded; no external QGA helper is needed.
"""

import argparse
import base64
import json
from pathlib import Path
import socket
import time


GUEST_DIR = r"C:\Users\corridor"
POWERSHELL = r"C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe"
SCHTASKS = r"C:\Windows\System32\schtasks.exe"
VBS = '''Set shell = CreateObject("WScript.Shell")
shell.Run "powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -WindowStyle Hidden -File C:\\Users\\corridor\\uiad.ps1", 0, True
'''
# inp.ps1 used to start as `powershell -WindowStyle Hidden` directly: with Windows
# Terminal as the default console host (Windows 11) that left a visible, clickable
# black terminal window. wscript Run(..., 0) creates no window at all.
INP_VBS = VBS.replace("uiad.ps1", "inp.ps1")


class QGA:
    def __init__(self, path):
        self.path = path

    def request(self, command, arguments=None, timeout=15):
        payload = {"execute": command}
        if arguments is not None:
            payload["arguments"] = arguments
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(timeout)
            client.connect(self.path)
            client.sendall(json.dumps(payload).encode() + b"\n")
            with client.makefile("rb") as response:
                line = response.readline(4 * 1024 * 1024)
        if not line.endswith(b"\n"):
            raise RuntimeError("Incomplete QGA response")
        reply = json.loads(line)
        if "error" in reply:
            raise RuntimeError(f"QGA {command}: {reply['error']}")
        return reply["return"]

    def put(self, path, data):
        handle = self.request("guest-file-open", {"path": path, "mode": "wb"})
        try:
            offset = 0
            while offset < len(data):
                chunk = data[offset:offset + 192 * 1024]
                result = self.request("guest-file-write", {
                    "handle": handle, "buf-b64": base64.b64encode(chunk).decode("ascii"),
                }, timeout=60)
                count = result["count"]
                if not 0 < count <= len(chunk):
                    raise RuntimeError("Invalid QGA write count")
                offset += count
        finally:
            self.request("guest-file-close", {"handle": handle})

    def run(self, path, arguments, check=True, timeout=60):
        pid = self.request("guest-exec", {
            "path": path, "arg": arguments, "capture-output": True,
        })["pid"]
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            result = self.request("guest-exec-status", {"pid": pid})
            if result.get("exited"):
                code = result.get("exitcode", -1)
                stdout, stderr = (
                    base64.b64decode(result.get(key, "")).decode(errors="replace")
                    for key in ("out-data", "err-data")
                )
                if check and code:
                    raise RuntimeError(f"{path} exited {code}: {stdout}\n{stderr}")
                return code, stdout, stderr
            time.sleep(0.25)
        raise TimeoutError(f"Guest process {pid} did not exit within {timeout}s")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qga", default="/run/corridor/windows.qga")
    args = parser.parse_args()
    # Read before any remote mutation, so a missing source leaves the guest alone.
    daemon = Path(__file__).with_name("uiad.ps1").read_text(encoding="utf-8-sig")
    # inp.ps1 must match uia_host.py's mailbox protocol too (a stale copy rejected all text).
    inp = Path(__file__).with_name("inp.ps1").read_text(encoding="utf-8-sig")
    qga = QGA(args.qga)
    qga.run(SCHTASKS, ["/end", "/tn", "uiad"], check=False)
    qga.run(SCHTASKS, ["/end", "/tn", "inpd"], check=False)
    # /end stops the task's wscript launcher, not an older daemon started another way;
    # that one keeps the Global\corridor-uiad mutex and the new daemon exits at once
    # (seen live: an outdated uiad without SCREENSHOT survived reinstall).
    qga.run(POWERSHELL, [
        "-NoProfile", "-NonInteractive", "-Command",
        "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'powershell.exe' -and "
        "($_.CommandLine -like '*\\uiad.ps1*' -or $_.CommandLine -like '*\\inp.ps1*') } | "
        "ForEach-Object { Stop-Process -Id $_.ProcessId -Force }",
    ], check=False)
    qga.run(POWERSHELL, [
        "-NoProfile", "-NonInteractive", "-Command",
        f"New-Item -ItemType Directory -Force '{GUEST_DIR}' -ErrorAction Stop | Out-Null",
    ])
    qga.put(GUEST_DIR + r"\uiad.ps1", daemon.encode("utf-8-sig"))
    qga.put(GUEST_DIR + r"\uiad.vbs", VBS.replace("\n", "\r\n").encode("ascii"))
    qga.run(SCHTASKS, [
        "/create", "/f", "/tn", "uiad", "/sc", "onlogon", "/ru", "corridor", "/it",
        "/tr", r"wscript.exe //B C:\Users\corridor\uiad.vbs",
    ])
    qga.run(SCHTASKS, ["/run", "/tn", "uiad"])
    qga.put(GUEST_DIR + r"\inp.ps1", inp.encode("utf-8-sig"))
    qga.put(GUEST_DIR + r"\inp.vbs", INP_VBS.replace("\n", "\r\n").encode("ascii"))
    qga.run(SCHTASKS, [
        "/create", "/f", "/tn", "inpd", "/sc", "onlogon", "/ru", "corridor", "/it",
        "/tr", r"wscript.exe //B C:\Users\corridor\inp.vbs",
    ])
    qga.run(SCHTASKS, ["/run", "/tn", "inpd"])
    print("Installed uiad.ps1 + inp.ps1 with hidden .vbs launchers; scheduled tasks started.")


if __name__ == "__main__":
    main()
