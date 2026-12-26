"""Explicit typed model choices and opt-in external API configuration; no shell eval."""
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

MODELS = ("auto", "t0", "t1", "t2", "t3", "t4")


def valid_choice(req):
    value = req.get("model", "auto")
    return isinstance(value, str) and value in MODELS and (
        req.get("source", "typed") == "typed" or value == "auto")


def api_config():
    path = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "laya-asistan/api.env"
    try:
        fields = {}
        for line in path.read_text().splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, sep, value = line.partition("=")
            if not sep or key not in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_MODEL"):
                return None
            fields[key] = value.strip().strip("\"'")
        url = urlsplit(fields.get("OPENAI_BASE_URL", "https://api.openai.com/v1"))
        key, model = fields.get("OPENAI_API_KEY", ""), fields.get("OPENAI_MODEL", "")
        if (url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment
                or not key or not key.isascii() or not key.isprintable() or not model or not model.isprintable()):
            return None
        return dict(host=url.hostname, port=url.port or 443, path=url.path.rstrip("/") + "/chat/completions",
                    key=key, model=model)
    except (OSError, UnicodeError, ValueError):
        return None


def ambiguous_shutdown(text):
    from .sema import norm
    n = norm(text).replace("’", "'").strip(" .!")
    return bool(re.search(r"\b(?:windows|zorin)\w*", n) and
                re.search(r"\b(?:kapat\w*|kapa|durdur\w*|yeniden baslat\w*|sil\w*|bosalt\w*|sonlandir\w*)\b", n) and
                not re.fullmatch(r"(?:lutfen )?(?:(?:windows|zorin)(?:'?(?:yi|yu|u|i|ni|nu))?(?: kapisini| kapisi)?|bilgisayari|bilgisayar)"
                                 r" (?:kapat|kapa|durdur|yeniden baslat|kapatir misin)(?: lutfen)?", n))
