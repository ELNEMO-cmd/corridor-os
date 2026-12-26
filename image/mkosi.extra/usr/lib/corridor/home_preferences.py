"""User-owned appearance preferences and the shared shell accent."""

import json
import os
import re
import subprocess
import tempfile
import tomllib
from pathlib import Path
from urllib.parse import urlsplit


ASCII = Path(os.environ.get("CORRIDOR_ASCII", "/usr/bin/corridor-ascii"))
LIBRARY = Path(os.environ.get("CORRIDOR_SHARE", "/usr/share/corridor"))
APPEARANCE = Path(os.environ.get("CORRIDOR_APPEARANCE",
                                "/run/corridor-display/appearance/preferences.json"))
DEFAULT_AGENT_URL = "http://127.0.0.1:8765"
AGENT_ORIGIN = re.compile(r"https?://(?:[a-zA-Z0-9._-]+|\[[0-9a-fA-F:]+\])(?::[0-9]{1,5})?/?\Z")
DEFAULTS = {
    "agent_url": DEFAULT_AGENT_URL,
    "agent_visible": True,
    "background": "scene",
    "effect": "aurora",
    "photo": "",
    "solid": "#131b25",
    "transition": "wipe",
    "transition_ms": 280,
    "accent": "",
    "widget_opacity": 58,
    "motion_style": "calm",
    "home_layout": "classic",
    "reduce_motion": False,
}
COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")
DEFAULT_ACCENT = "#8ddbd6"
MOTION_STYLES = {"calm": "Calm", "glide": "Glide", "glass": "Glass", "snappy": "Snappy", "reduced": "Reduce motion"}
HOME_LAYOUTS = {"classic": "Classic", "minimal": "Minimal", "dashboard": "Dashboard"}


def valid_agent_url(address):
    if len(address) > 256 or not AGENT_ORIGIN.fullmatch(address):
        return False
    try:
        return urlsplit(address).port != 0
    except ValueError:
        return False


def motion_style(preferences):
    return "reduced" if preferences["reduce_motion"] else preferences["motion_style"]


def preferences_path():
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "corridor/wallpaper.toml"


def read_toml(path):
    try:
        return tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def effective_preferences():
    values = DEFAULTS | read_toml(LIBRARY / "ascii.toml")
    for path in (Path("/etc/corridor-ascii.toml"), preferences_path()):
        overrides = read_toml(path)
        if "effect" in overrides:
            overrides.setdefault("background", "scene")
        values.update(overrides)
    try:
        managed = json.loads(APPEARANCE.read_text(encoding="utf-8"))
        if isinstance(managed, dict):
            values.update(managed)
    except (OSError, ValueError):
        pass
    result = {key: values[key] if type(values[key]) is type(default) else default
              for key, default in DEFAULTS.items()}
    for key in ("accent", "solid"):
        if not COLOR.fullmatch(result[key]):
            result[key] = DEFAULTS[key]
    for key, choices in (("motion_style", MOTION_STYLES), ("home_layout", HOME_LAYOUTS)):
        if result[key] not in choices or result[key] == "reduced":
            result[key] = DEFAULTS[key]
    result["widget_opacity"] = min(100, max(20, result["widget_opacity"]))
    result["transition_ms"] = min(800, max(100, result["transition_ms"]))
    if not valid_agent_url(result["agent_url"]):
        result["agent_url"] = DEFAULT_AGENT_URL
    return result


def atomic_text(path, data):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
            temporary.replace(path)
            directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
        finally:
            temporary.unlink(missing_ok=True)


def renderer_accent():
    try:
        result = subprocess.run([ASCII, "--print-accent"], capture_output=True, text=True, timeout=1, check=True)
        color = result.stdout.strip()
        if COLOR.fullmatch(color):
            return color
    except (OSError, subprocess.SubprocessError):
        pass
    return DEFAULT_ACCENT


def readable_accent(accent):
    # Maintain contrast against the brightest glass even for custom colors.
    channels = [int(accent[index:index + 2], 16) / 255 for index in (1, 3, 5)]
    for white in range(18, 101, 2):
        rgb = [channel + (1 - channel) * white / 100 for channel in channels]
        lum = sum(weight * (value / 12.92 if value <= .04045 else ((value + .055) / 1.055) ** 2.4)
                  for value, weight in zip(rgb, (.2126, .7152, .0722), strict=True))
        if lum >= .71:
            return "#" + "".join(f"{round(value * 255):02x}" for value in rgb)
    return "#ffffff"


def sync_waybar(accent, reduce_motion=False):
    runtime = os.environ.get("XDG_RUNTIME_DIR")
    if not runtime:
        return None
    if not COLOR.fullmatch(accent):
        accent = renderer_accent()
    base = (LIBRARY / "ultra/waybar.css").read_text(encoding="utf-8")
    target = Path(runtime) / "corridor-waybar.css"
    suffix = f"\n@define-color accent {readable_accent(accent)};\n"
    if reduce_motion:
        suffix += "\n* { transition-duration: 0ms; animation-duration: 0ms; }\n"
    atomic_text(target, base + suffix)
    return target


if __name__ == "__main__":
    prefs = effective_preferences()
    print(sync_waybar(prefs["accent"], prefs["reduce_motion"]) or "")
