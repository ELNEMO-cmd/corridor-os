"""Persistent hot-update launcher for an already-installed Corridor image.

The signed image supplies GTK, assets and the Home entrypoint. Pure Python
overrides live in the user's persistent noexec home. On boot, replace only
that user's old Home process after Sway has started; do not restart Sway,
the guest OSes, browser or terminal.
"""
import os
from pathlib import Path
import re
import shlex
import signal
import socket
import subprocess
import sys
import time


def previous_home():
    result = []
    for path in Path("/proc").iterdir():
        if not path.name.isdigit():
            continue
        try:
            if path.stat().st_uid != os.getuid():
                continue
            argv = (path / "cmdline").read_bytes().split(b"\0")
            script = b"/usr/lib/corridor/home-panel"
            if os.path.basename(argv[0]).startswith(b"python"):
                argv = argv[1:]
                while argv and argv[0].startswith(b"-") and argv[0] not in (b"-c", b"-m"):
                    argv = argv[1:]
            if argv and argv[0] == script:
                result.append(int(path.name))
        except (OSError, ValueError):
            pass
    return result


def alive(path):
    """A crashed or killed compositor leaves its socket behind; only a live one accepts a connection."""
    with socket.socket(socket.AF_UNIX) as probe:
        probe.settimeout(1)
        try:
            probe.connect(str(path))
            return True
        except OSError:
            return False


def main():
    runtime = Path("/run/user") / str(os.getuid())
    end = time.monotonic() + 90
    while time.monotonic() < end:
        sockets = [p for p in sorted(runtime.glob("sway-ipc.*.sock")) if alive(p)]
        try:
            displays = [p for p in sorted(runtime.glob("wayland-*")) if p.is_socket() and alive(p)]
        except FileNotFoundError:
            displays = []
        if sockets and displays:
            break
        time.sleep(.25)
    else:
        raise SystemExit("Sway oturumu hazır değil.")
    # Sway's own startup command may still be launching the image's Home.
    time.sleep(2)
    lib = Path(__file__).resolve().parent
    if not re.fullmatch(r"[\w./ +@-]+", str(lib)):
        raise SystemExit("Sway komutu için geçersiz dizin.")
    env = dict(os.environ, HOME=str(Path.home()), XDG_RUNTIME_DIR=str(runtime),
               WAYLAND_DISPLAY=displays[0].name, SWAYSOCK=str(sockets[0]),
               DBUS_SESSION_BUS_ADDRESS="unix:path=" + str(runtime / "bus"),
               XDG_SESSION_TYPE="wayland", LD_PRELOAD="libgtk4-layer-shell.so.0")
    command = "bindsym --inhibited --no-repeat Mod4+Escape exec /usr/bin/python3 -B " + shlex.quote(str(lib / "freefall-stop"))
    subprocess.run(["swaymsg", command], env=env, stdout=subprocess.DEVNULL, check=True, timeout=5)
    for pid in previous_home():
        try:
            os.kill(pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
    bootstrap = ("import sys,runpy; sys.path[:0]=" + repr([str(lib), "/usr/lib/corridor"]) +
                 "; runpy.run_path(" + repr(str(lib / "home-panel")) + ",run_name='__main__')")
    os.execve("/usr/bin/python3", ["/usr/bin/python3", "-B", "-c", bootstrap], env)


if __name__ == "__main__":
    main()
