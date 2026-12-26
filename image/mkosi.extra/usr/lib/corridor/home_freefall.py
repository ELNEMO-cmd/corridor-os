"""Home-side Freefall configuration and cancellable private process bridge.

GTK keeps a small compatibility bridge; execution and approval run in Rust.
"""
from dataclasses import asdict, dataclass
import json
import os
from pathlib import Path
import re
import select
import shutil
import signal
import stat
import subprocess
import threading
import uuid
import time

from home_eller import LocalResult

TIMEOUT = 270



def native_binary(settings=None):
    """Use the image binary, or restore a verified small binary onto exec tmpfs."""
    import hashlib
    import tempfile
    explicit = getattr(settings, "binary", "") or os.environ.get("CORRIDOR_ASSISTANT_BIN", "")
    if explicit and explicit != "runtime":
        path = Path(explicit)
    elif explicit != "runtime" and Path("/usr/bin/corridor-assistant").is_file():
        path = Path("/usr/bin/corridor-assistant")
    else:
        store = Path.home() / ".local/share/corridor/freefall"
        manifest = json.loads((store / "native.json").read_text())
        if not isinstance(manifest, dict) or "corridor-assistant" not in manifest:
            raise ValueError("Rust yürütücüsü manifesti eksik.")
        target = runtime() / "native"
        target.mkdir(mode=0o700, exist_ok=True)
        for name, digest in manifest.items():
            if name not in ("corridor-assistant", "grim") or not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                raise ValueError("Rust yürütücüsü manifesti geçersiz.")
            installed = target / name
            if installed.is_file() and hashlib.sha256(installed.read_bytes()).hexdigest() == digest:
                continue
            source = store / "bin" / name
            raw = source.read_bytes()
            if hashlib.sha256(raw).hexdigest() != digest:
                raise ValueError("Rust yürütücüsünün dosya doğrulaması başarısız.")
            with tempfile.NamedTemporaryFile(dir=target, delete=False) as f:
                f.write(raw); f.flush(); os.fsync(f.fileno())
                temporary = Path(f.name)
            temporary.chmod(0o700)
            os.replace(temporary, installed)
        path = target / "corridor-assistant"
    info = path.stat()
    if (not path.is_absolute() or not stat.S_ISREG(info.st_mode) or info.st_uid not in (0, os.getuid())
            or stat.S_IMODE(info.st_mode) & 0o022 or not os.access(path, os.X_OK)):
        raise ValueError("Rust yürütücüsünün yolu veya izinleri geçersiz.")
    return str(path)


def confirm_dialog(kind, detail, cancel, settings=None):
    command = [native_binary(settings), "confirm"]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env={k: v for k, v in os.environ.items() if k not in {
                              "LD_PRELOAD", "DESKTOP_STARTUP_ID", "XDG_ACTIVATION_TOKEN",
                              "GIO_LAUNCHED_DESKTOP_FILE", "GIO_LAUNCHED_DESKTOP_FILE_PID"}} | {
                                  "GTK_THEME": "Adwaita:dark",
                                  "XDG_CONFIG_HOME": str(Path(__file__).resolve().parent / "dialog-style")}) as proc:
        proc.stdin.write((json.dumps(dict(kind=kind, detail=detail), ensure_ascii=False) + "\n").encode())
        proc.stdin.close()
        try:
            while proc.poll() is None:
                if cancel.wait(.08):
                    return False
            raw = proc.stdout.read(1025)
            answer = json.loads(raw) if len(raw) <= 1024 else None
            # Exact bool: {"approve": 1} must not count as consent.
            return (proc.returncode == 0 and isinstance(answer, dict) and set(answer) == {"approve"}
                    and answer["approve"] is True)
        except (ValueError, OSError):
            return False
        finally:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=.5)
                except subprocess.TimeoutExpired: proc.kill(); proc.wait()


@dataclass(frozen=True)
class Settings:
    python: str
    provider: str
    cwd: str
    terminal: bool = True
    confirm_screen: bool = True
    auto_approve: bool = False  # Oturum, ekran ve sınırlı durum sorguları
    output: str = ""
    decider: str = "local"
    timeout: int = 240
    max_turns: int = 20
    key_file: str = ""
    binary: str = ""
    profile: str = "hibrit"
    screen_mode: str = "auto"  # Per-task act/observe contract, not a global permission.


def configuration(config):
    data = config.get("freefall", {})
    if not isinstance(data, dict):
        raise ValueError("Freefall ayarları geçersiz.")
    if data.get("enabled") is not True:
        return None
    python = data.get("python", "runtime")
    cwd = data.get("cwd", str(Path.home()))
    provider = data.get("provider", "openai-compatible:hibrit-cpu")
    if (not isinstance(python, str) or (python != "runtime" and not os.path.isabs(python)) or "\0" in python
            or not isinstance(cwd, str) or not os.path.isabs(cwd) or "\0" in cwd
            or not isinstance(provider, str) or not re.fullmatch(r"[a-z][a-z-]*:[^\s\x00-\x1f]*", provider)
            or len(provider) > 200):
        raise ValueError("Freefall yolları veya model adı geçersiz.")
    for key in ("terminal", "confirm_screen", "auto_approve"):
        if key in data and type(data[key]) is not bool:
            raise ValueError("Freefall izinleri true/false olmalı.")
    for key, low, high in (("timeout", 30, 240), ("max_turns", 1, 30)):
        if key in data and (type(data[key]) is not int or not low <= data[key] <= high):
            raise ValueError("Freefall sınırı geçersiz.")
    output, decider = data.get("output", ""), data.get("decider", "local")
    if (not isinstance(output, str) or len(output) > 128 or not output.isascii()
            or any(not c.isalnum() and c not in "-_." for c in output)
            or not isinstance(decider, str) or len(decider) > 200 or not decider.isprintable()):
        raise ValueError("Freefall ekran veya karar modeli geçersiz.")
    key_file = data.get("key_file", "")
    if not isinstance(key_file, str) or (key_file and not os.path.isabs(key_file)) or "\0" in key_file:
        raise ValueError("Freefall anahtar dosyası yolu geçersiz.")
    binary = data.get("binary", "")
    if not isinstance(binary, str) or "\0" in binary or (binary and binary != "runtime" and not os.path.isabs(binary)):
        raise ValueError("Rust yürütücüsü yolu geçersiz.")
    if data.get("profile", "hibrit") not in ("freefall", "qwen3-vl", "vev", "hibrit"):
        raise ValueError("Görsel model profili geçersiz.")
    return Settings(python, provider, cwd, **{k: data[k] for k in (
        "terminal", "confirm_screen", "auto_approve", "output", "decider", "timeout", "max_turns", "key_file", "binary", "profile") if k in data})


def runtime():
    base = Path(os.environ.get("XDG_RUNTIME_DIR") or Path.home() / ".local/run")
    root = base / "corridor-freefall"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700):
        raise ValueError("Freefall çalışma dizini kullanıcıya özel olmalı.")
    return root


def request_stop():
    path = runtime() / "stop"
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    os.close(fd)


def stop_process(proc):
    # Kill the process group even if its leader already exited: terminal
    # grandchildren must not outlive a cancelled/finished Home request.
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        proc.wait(timeout=.5)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.wait(timeout=2)


def _no_new_privs():
    # The worker and every model-requested terminal command it spawns run
    # with PR_SET_NO_NEW_PRIVS: sudo/pkexec/setuid binaries cannot raise
    # privileges, even with auto_approve.
    import ctypes
    if ctypes.CDLL(None, use_errno=True).prctl(38, 1, 0, 0, 0) != 0:  # PR_SET_NO_NEW_PRIVS
        os._exit(126)


# auto_approve covers screen steps, not arbitrary commands: the planner reads untrusted
# pages. Only these status commands, with flag-only arguments (no file paths), run unasked.
SYSTEM_PATH = "/usr/bin:/bin"
# Only short switches that consume no value, including inside a cluster.
HARMLESS = {
    "df": "ahHiklmPT", "free": "bkmghtw", "uptime": "ps", "date": "uR",
    "uname": "asnrvmpio", "whoami": "", "id": "ugGnr", "nproc": "",
}


def harmless_command(detail):
    if not isinstance(detail, dict) or set(detail) - {"argv", "cwd", "timeout"}:
        return False
    argv = detail.get("argv")
    if (not isinstance(argv, list) or not 1 <= len(argv) <= 64
            or not all(isinstance(a, str) and len(a) <= 8192 for a in argv)
            or sum(map(len, argv)) > 16384 or argv[0] not in HARMLESS):
        return False
    flags = HARMLESS[argv[0]]
    return all(len(a) > 1 and a.startswith("-") and all(c in flags for c in a[1:]) for a in argv[1:])


def request(settings, op, text="", *, execute=False, cancel=None, progress=lambda _: None,
            confirm=lambda *_: False, trace=None):
    if op not in {"ask", "health", "terminal"}:
        raise ValueError("Freefall işlemi geçersiz.")
    if op == "ask" and (not isinstance(text, str) or not text.strip() or len(text) > 4000
                        or any(not c.isprintable() and c not in "\n\t" for c in text)):
        raise ValueError("Komut geçersiz.")
    cancel = cancel or threading.Event()
    root = runtime()
    proc = None
    try:
        if cancel.is_set():
            return LocalResult(status="cancelled", message="Durduruldu.")
        executable = native_binary(settings)
        env = dict(os.environ)
        # Keep the bundled grim as a fallback, never ahead of system tools.
        native = Path(executable).parent
        env["PATH"] = SYSTEM_PATH
        if native == root / "native" and ":" not in str(native):
            env["PATH"] += ":" + str(native)
        proc = subprocess.Popen([executable, "worker"], cwd=Path.home(), env=env,
                                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                start_new_session=True, bufsize=0, preexec_fn=_no_new_privs)
        deadline = time.monotonic() + (12 if op == "health" else settings.timeout + 10)
        os.set_blocking(proc.stdin.fileno(), False)

        def remaining():
            if cancel.is_set():
                raise ConnectionAbortedError
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            return left

        def send(message):
            buf = memoryview((json.dumps(message, ensure_ascii=False) + "\n").encode())
            while buf:
                if select.select([], [proc.stdin], [], min(.08, remaining()))[1]:
                    remaining()  # Cancellation or deadline may have occurred during select.
                    count = proc.stdin.write(buf)
                    if count:
                        buf = buf[count:]

        send(dict(op=op, text=text, settings=dict(asdict(settings), execute=execute is True), trace=trace or uuid.uuid4().hex[:16]))
        pending = bytearray()
        approval_id = 0
        while True:
            if cancel.is_set():
                cancel.set()
                return LocalResult(status="cancelled", message="Durduruldu. Başlamış işlemler geri alınmadı.")
            if time.monotonic() >= deadline:
                raise TimeoutError
            if not select.select([proc.stdout], [], [], .08)[0]:
                continue
            raw = os.read(proc.stdout.fileno(), 4096)
            if not raw:
                raise ValueError("Freefall sonuç vermeden kapandı. Kurulumu kontrol edin.")
            pending.extend(raw)
            if len(pending) > 65536:
                raise ValueError("Freefall yanıt sınırını aştı.")
            while b"\n" in pending:
                line, _, rest = pending.partition(b"\n")
                pending[:] = rest
                data = json.loads(line)
                if not isinstance(data, dict):
                    raise ValueError("Freefall yanıtı geçersiz.")
                event = data.get("event")
                if event == "progress":
                    value = data.get("text")
                    if not isinstance(value, str) or len(value) > 1000:
                        raise ValueError("Freefall ilerlemesi geçersiz.")
                    progress(value)
                elif event == "confirm":
                    uid, kind, detail = data.get("id"), data.get("kind"), data.get("detail")
                    if ((execute is not True and kind != "session") or type(uid) is not int or uid != approval_id + 1
                            or (kind == "terminal" and settings.terminal is not True)
                            or (op == "terminal" and kind != "terminal")
                            or kind not in ("screen", "terminal", "session", "irreversible") or not isinstance(detail, dict)):
                        raise ValueError("Freefall onay isteği geçersiz.")
                    approval_id = uid
                    # Send/delete/purchase steps always need a fresh human decision,
                    # even when the user pre-approved ordinary screen actions.
                    automatic = kind in ("screen", "session")
                    if kind == "terminal" and harmless_command(detail):
                        automatic = (env["PATH"] == SYSTEM_PATH or
                                     shutil.which(detail["argv"][0], path=SYSTEM_PATH) is not None)
                    if settings.auto_approve is True and automatic:
                        send(dict(op="approve", id=uid, approve=True))
                        continue
                    # The UI must keep checking this shared Event while it
                    # waits; global Super+Escape uses the same cancellation.
                    result = []
                    done = threading.Event()

                    def ask(k=kind, d=detail):
                        try:
                            result.append(confirm(k, d, cancel) is True)
                        finally:
                            done.set()

                    threading.Thread(target=ask, daemon=True).start()
                    while not done.wait(.08):
                        if cancel.is_set() or (root / "stop").exists() or time.monotonic() >= deadline:
                            cancel.set()
                            return LocalResult(status="cancelled", message="Onay beklerken durduruldu.")
                    if cancel.is_set():
                        return LocalResult(status="cancelled", message="Durduruldu.")
                    send(dict(op="approve", id=uid, approve=bool(result and result[0])))
                elif event == "receipt":
                    if data.get("kind") == "terminal":
                        progress("Terminal · çıkış " + str(data.get("exit_code")))
                    else:
                        progress("Freefall · Ekran işlemi uygulandı.")
                elif event == "result":
                    if data.get("status") not in ("done", "error", "cancelled", "rejected", "failed", "inconclusive"):
                        raise ValueError("Freefall sonuç durumu geçersiz.")
                    for key, limit in (("message", 4000), ("result", 6000)):
                        value = data.get(key)
                        if value is not None and (not isinstance(value, str) or len(value) > limit):
                            raise ValueError("Freefall sonuç metni geçersiz.")
                    if "clarification" in data:
                        fields = data["clarification"]
                        if (not isinstance(fields, list) or not 1 <= len(fields) <= 5
                                or any(field not in ("recipient", "content", "target") for field in fields)):
                            raise ValueError("Freefall netleştirme alanları geçersiz.")
                    if op == "health":
                        if data.get("ok") is not True:
                            raise ValueError(data.get("message") or "Freefall hazır değil.")
                        return dict(ok=True, status="idle", dry_run=not execute)
                    return LocalResult({k: data[k] for k in ("status", "message", "result", "clarification") if k in data})
                else:
                    raise ValueError("Freefall olayı geçersiz.")
    finally:
        if proc is not None:
            stop_process(proc)
            proc.stdin.close()
            proc.stdout.close()
