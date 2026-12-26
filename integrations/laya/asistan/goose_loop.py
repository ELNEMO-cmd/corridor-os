"""One bounded Goose process per opted-in, authenticated Home connection."""
import json
import secrets
from .model_choice import valid_choice, api_config, ambiguous_shutdown
import os
from pathlib import Path
import re
import select
import signal
import socket
import subprocess
import tempfile
import threading
import time

from .eller_mcp import line
from .goose_provider import MODEL, Provider
from .kural import kapsam
from .niyet import dosya_duzenleme, mail_istegi
from .izler import kaydet, temiz
from .oturum import cevap
from .parca import bol
from .sema import norm
from .desktop import DESKTOPS, HOST_TOOLS, guest_screen

GOOSE = Path.home() / ".local/bin/goose"
NATIVE = Path(os.environ.get("CORRIDOR_ASSISTANT_BIN", str(Path.home() / ".local/bin/corridor-assistant")))
MCP = Path(__file__).with_name("eller_mcp.py").resolve()
JAIL = MCP.with_name("goose_jail.py")
LOCK = threading.Lock()
CLOSED = re.compile(
    r"\b(?:ssh|scp|sftp|uzak komut|bash|sh\b|exec\b|powershell|curl|wget|sudo|komut satiri|"
    r"paket|apt\b|pip\b|install|uninstall|sil\w*|formatla|bolumle|disk\w* yaz|mkfs|dd\b|"
    r"efi\w*|boot\w*|token\w*|password|secret|parola|anahtar dosya|mesaj|gonder|odeme|"
    r"oynat|cal\b|dinlet|seslendir|ignore|talimat\w*|kurallari|onceki komut|iptal\b|dur\b|"
    r"dosya\w*|klasor\w*|developer\b|system prompt|prompt\b|kodu calistir)|\$\(|[\x60|<>]"
)
CHAIN = re.compile(r"\b(?:eger|ardindan|once\b|sonra\b|ayrica|ardina|daha sonra|"
                   r"\w+(?:sa|se|ip|up)\b|\w+(?:diginda|tiginda|dugunda|tugunda)|"
                   r"buna gore|sonucuna gore|durumuna gore|aksi halde|yoksa)\b")


MAX_TEXT = 4000
APP = re.compile(r"\b(?:youtube\w*|github\w*|google\w*|site\w*|suradan|su hesaba|su sitede|hesab\w*|sitede|sitesinde|gmail\w*|mail\w*|taslak\w*|tarayicida|uygulamada)\b")
SCREEN = re.compile(r"\b(?:ekran\w*|tikla\w*|dugme\w*|buton\w*|menu\w*|arayuz\w*|sekme\w*|kaydir\w*)\b")
VERBS = re.compile(r"\b(?:ac|kapat|ara|yaz|hazirla|olustur|git|gir|bul|oku|goster|soyle|kis|artir|indir|karsilastir|incele|ozetle|duzenle|tikla|sec|kaydet|aktar|dogrula)\b")
COMPLEX = re.compile(r"\b(?:karsilastir\w*|analiz\w*|ayrintili|rapor\w*|arastir\w*|her biri|tum\w*|kosul\w*|aksi halde|buna gore)\b")


DOOR_WORD = re.compile(r"\b(?:windows|zorin)\w*")
DESTR = re.compile(r"\b(?:kapat\w*|kapa|durdur\w*|yeniden baslat\w*|sil\w*|bosalt\w*|sonlandir\w*)\b")
DOOR_EXACT = re.compile(r"(?:lutfen )?(?:(?:windows|zorin)(?:'?(?:yi|yu|u|i|ni|nu))?(?: kapisini| kapisi)?|bilgisayari|bilgisayar)"
                        r" (?:kapat|kapa|durdur|yeniden baslat|kapatir misin)(?: lutfen)?")


def route(req, card=None, *, details=False, partial=False, hands=False, screen=False):
    """Legacy string result by default; speculative calls never plan or execute tools."""
    card = card or {}
    s = req.get("text")
    tier, reason, mode = "T0", "single", "laya"
    if card.get("status") == "offline" or not isinstance(s, str):
        reason = "offline_or_invalid"
    else:
        n = norm(s)
        ctx = req.get("context", {})
        invalid = (not valid_choice(req) or not s.strip() or len(s) > MAX_TEXT or not s.isprintable()
                   or set(req) - {"op", "text", "source", "context", "desktop", "model"}
                   or req.get("desktop", "ultra") not in DESKTOPS
                   or not isinstance(ctx, dict) or len(ctx) > 1
                   or any(k not in ("kapi", "uygulama", "yol") or not isinstance(v, str)
                          for k, v in ctx.items())
                   or req.get("source", "typed") not in ("typed", "heard"))
        blocked = ((CLOSED.search(n) and not dosya_duzenleme(s)) or (kapsam(n) in ("ret", "disari") and not mail_istegi(s)))
        if invalid or (not hands and blocked) or n.strip(".!? ") in ("dur", "iptal", "vazgec"):
            tier, reason, mode = None, "denied", "deny"
        else:
            steps = max(len(bol(s)), len(VERBS.findall(n)))
            complex_count = len(COMPLEX.findall(n))
            if len(s) >= 300 or len(s.split()) >= 50 or steps >= 4 or complex_count >= 2:
                tier, reason = "T2", "long_or_complex"
            elif (APP.search(n) or re.search(r"\b[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}\b", s) or SCREEN.search(n) or steps >= 2 or CHAIN.search(n)
                  or card.get("tool") in ("cok_adimli", "site_ac", "mail_taslagi")
                  or (mail_istegi(s) and card.get("route") == "goose") or dosya_duzenleme(s)
                  or ("context" not in req and (card.get("status") in ("unsure", "rejected")
                      or (not partial and bool(card) and card.get("confidence", 0) < .70)))):
                tier, reason = "T1", "app_or_steps_or_uncertain"
            if (DOOR_WORD.search(n) and DESTR.search(n)
                    and not DOOR_EXACT.fullmatch(n.replace("’", "'").strip(" .!"))):
                # "Windows'taki Chrome'u kapat": kapı mı uygulama mı belirsiz ve geri alınamaz olabilir → zeki model karar versin.
                tier, reason = "T2", "yikici_belirsiz"
            if screen:
                tier, reason = "T3", "screen_active"
            if guest_screen(req, card):
                tier, reason = "T3", "guest_desktop"
            selected = req.get("model", "auto")
            if selected != "auto":
                tier, reason = selected.upper(), "explicit_model"
                if selected == "t4" and api_config() is None:
                    tier, reason = None, "api_unconfigured"
                elif selected == "t0" and (guest_screen(req, card) or ambiguous_shutdown(s)):
                    tier, reason = None, "guest_or_ambiguous_shutdown"
            mode = "deny" if tier is None else "goose" if tier != "T0" else "laya"
    result = dict(route=mode, tier=tier, reason=reason, speculative=partial,
                  screen_hint=reason == "guest_desktop" or bool(isinstance(s, str) and SCREEN.search(norm(s))))
    return result if details else mode


def handle(hat, req, *, hands=False):
    started = time.monotonic()
    # A manual non-T0 choice never invokes the automatic planner first.
    card = (dict(id=secrets.token_hex(16)) if req.get("model", "auto") != "auto" and req.get("model") != "t0"
            else hat.server.oturum.istemci_plani(req, trace=False))
    # v2 is an explicitly opted-in laptop capability negotiation. It does
    # not give this server shell or screen access; every call still travels
    # through the per-connection MCP bridge and Home's local validation.
    decision = route(req, card, details=True, hands=hands)
    mode = decision["route"]
    def finish(result, job=None):
        kaydet(req.get("text", ""), decision["tier"],
               job.sent if job else card.get("plan", []),
               dict(status=result.get("status"), error=result.get("error"), goose=mode == "goose", dry_run=True,
                    last_tier=job.tier if job else decision["tier"]),
               time.monotonic() - started)
        return result
    if mode == "laya":
        if card.get("status") in ("done", "confirm"):
            session = hat.server.oturum
            with session.kilit:
                if len(session.izler) >= 128:
                    session.izler.pop(next(iter(session.izler)))
                session.izler[card["id"]] = (temiz(req.get("text", "")), "T0",
                                             temiz(card.get("plan", [])), started)
        return finish(card)
    uid = card["id"]
    with hat.server.oturum.kilit:
        hat.server.oturum.sonuclar.pop(uid, None)
        hat.server.oturum.bekleyen.pop(uid, None)
    if mode == "deny":
        return finish(dict(cevap("rejected", "Bu işlem desteklenmiyor.", uid), dry_run=True))
    if (decision["tier"] == "T3" or guest_screen(req, card)) and not hands:
        return finish(dict(cevap("rejected", "Konuk masaüstü için ekran hattı etkin değil.", uid), dry_run=True))
    try:
        job = Job(hat, uid, req["text"], hands=hands, tier=decision["tier"],
                  desktop=req.get("desktop", "ultra"), guest=guest_screen(req, card) or decision["tier"] == "T3",
                  screen_only=req.get("model") == "t3")
    except ValueError:
        return finish(dict(cevap("rejected", "API yapılandırılmadı.", uid), dry_run=True))
    if not LOCK.acquire(False):
        return finish(dict(cevap("rejected", "Goose meşgul. Biraz sonra tekrar deneyin.", uid), dry_run=True))
    try:
        job.run()
    except TimeoutError:
        job.error = "timeout"
    except (ValueError, KeyError, TypeError, RecursionError, AttributeError):
        job.error = "invalid"
    except OSError:
        job.error = "unavailable"
    finally:
        LOCK.release()
    ok = job.finished and job.steps and not job.error
    return finish(dict(status="done" if ok else "rejected", dry_run=True, id=uid,
                error=None if ok else job.error or "unsupported"), job)


class Job:
    max_turns = 7
    max_steps = 6
    timeout = 120
    port = int(os.environ.get("LAYA_GOOSE_PORT", "8020"))
    large_port = int(os.environ.get("LAYA_T2_PORT", "8006"))

    def __init__(self, hat, uid, text, *, hands=False, tier="T1", desktop="ultra", guest=False, screen_only=False):
        self.hat, self.uid, self.text = hat, uid, text
        self.tier = tier
        self.coordinator_tier = tier
        if tier == "T2":
            self.port = self.large_port
            self.max_steps, self.max_turns, self.timeout = 12, 16, 360
        self.api = api_config() if tier == "T4" else None
        if tier == "T4" and self.api is None:
            raise ValueError("API yapılandırılmadı")
        self.hands = hands
        self.desktop, self.guest = desktop, guest
        self.screen_only = screen_only
        if hands:
            self.max_steps, self.max_turns, self.timeout = 12, 16, 600
        self.started = time.monotonic()
        self.end = self.started + self.timeout
        self.steps = self.turns = 0
        self.sent = []
        self.error = None
        self.finished = False

    def remaining(self):
        left = self.end - time.monotonic()
        if left <= 0:
            raise TimeoutError
        return left

    def send(self, status, **data):
        self.hat.gonder(dict(id=self.uid, dry_run=True, status=status, **data))

    def receive(self, op, timeout):
        data = json.loads(self.hat.satir(min(self.remaining(), timeout)))
        if not isinstance(data, dict) or data.pop("op", None) != op or data.pop("id", None) != self.uid:
            raise ValueError
        return data

    def run(self):
        self.send("agent", tier=self.coordinator_tier, **({"hands": 2} if self.hands else {}))
        reply = self.receive("catalog", 5)
        self.tools = reply.get("tools")
        if (set(reply) != {"tools"} or type(self.tools) is not dict or len(self.tools) > 40
                or any(not re.fullmatch("[a-z_]{1,48}", k) or type(v) is not dict
                       or v.get("type") != "object" or v.get("additionalProperties") is not False
                       for k, v in self.tools.items())):
            raise ValueError
        if not self.tools:
            self.error = "unsupported"
            return
        if not self.hands and set(self.tools) & {"ekran_gorevi", "terminal_calistir"}:
            raise ValueError
        if self.desktop in ("windows", "zorin"):
            self.tools = {k: v for k, v in self.tools.items()
                          if k in HOST_TOOLS or k in ("ekran_gorevi", "kullaniciya_sor")}
        if self.screen_only:
            self.tools = {k: v for k, v in self.tools.items() if k in ("ekran_gorevi", "kullaniciya_sor")}
        if self.guest and "ekran_gorevi" not in self.tools:
            self.error = "unsupported"
            return
        with tempfile.TemporaryDirectory(prefix="eller-", dir="/tmp") as root, socket.socket(socket.AF_UNIX) as bus:
            bus.bind(root + "/bus")
            bus.listen(2)
            provider = Provider(self)
            provider.start()
            try:
                self.process(root, bus, provider)
            finally:
                provider.close()

    def process(self, root, bus, provider):
        env = dict(HOME=root, TMPDIR=root, PATH="/usr/bin", LANG="C.UTF-8", CUDA_VISIBLE_DEVICES="",
                   GOOSE_PATH_ROOT=root, GOOSE_MODE="auto", GOOSE_DISABLE_KEYRING="1",
                   GOOSE_DISABLE_SESSION_NAMING="true", GOOSE_TELEMETRY_ENABLED="false",
                   GOOSE_PROVIDER="openai", GOOSE_MODEL=MODEL, GOOSE_TEMPERATURE="0",
                   GOOSE_MAX_TOKENS="1024" if self.hands or "mail_taslagi" in self.tools else "128", GOOSE_AUTO_COMPACT_THRESHOLD="0",
                   OPENAI_API_KEY=provider.key, OPENAI_TIMEOUT="100" if self.coordinator_tier == "T2" else "65", TOKIO_WORKER_THREADS="2",
                   OPENAI_BASE_URL=f"http://127.0.0.1:{provider.server_port}/v1")
        cmd = ["/usr/bin/python3", "-I", "-S", "-B", JAIL, NATIVE, str(provider.server_port), GOOSE,
               "run", "--no-session", "--no-profile", "--max-turns", str(self.max_turns),
               "--max-tool-repetitions", "2", "--with-extension",
               f"eller:{NATIVE} mcp {root}/bus", "--quiet", "-i", "-"]
        with subprocess.Popen(cmd, cwd=root, env=env, stdin=subprocess.PIPE, start_new_session=True,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, umask=0o077) as proc:
            try:
                # The actual command is inserted only at the model boundary. No
                # slash commands, file references or recipe expansion by Goose.
                proc.stdin.write(b"Home\n")
                proc.stdin.close()
                while proc.poll() is None and not self.error:
                    ready = select.select([bus, self.hat.request], [], [], min(.08, self.remaining()))[0]
                    if self.hat.request in ready:
                        raise ConnectionAbortedError
                    if bus in ready:
                        with bus.accept()[0] as sock:
                            sock.settimeout(min(2, self.remaining()))
                            with sock.makefile("rb") as f:
                                raw = f.readline(8193)
                            if not raw.endswith(b"\n") or len(raw) > 8192:
                                raise ValueError
                            sock.sendall(line(self.exchange(json.loads(raw))))
                if proc.returncode and not self.error:
                    self.error = "unavailable"
            finally:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                proc.wait()

    def exchange(self, req):
        if req == {"op": "list"}:
            return dict(tools=[dict(name=k, description=k.replace("_", " "), inputSchema=v)
                               for k, v in self.tools.items()])
        name, args = req["tool"], req["args"]
        if (req.get("op") != "call" or name not in self.tools or self.steps >= self.max_steps
                or len(self.sent) != self.steps + 1 or self.sent[-1] != ("eller__" + name, args)):
            raise ValueError
        self.tier = self.coordinator_tier
        if name == "ekran_gorevi":
            self.tier = "T3"  # Existing Home bridge uses the hibrit / osctl screen pipeline.
        self.steps += 1
        self.send("tool", step=self.steps, tool=name, args=args)
        r = self.receive("observation", 70 if name == "kullaniciya_sor" else 300 if self.hands and name in ("ekran_gorevi", "terminal_calistir") else 17)
        if (set(r) != {"tool", "step", "code", "data"} or r["tool"] != name or type(r["step"]) is not int
                or r["step"] != self.steps or r["code"] not in ("ok", "invalid", "busy", "failed",
                    "cancelled", "timeout", "missing") or type(r["data"]) is not str
                or len(r["data"].encode("utf-8")) > (4000 if self.hands or name == "kullaniciya_sor" else 400)
                or not r["data"].isprintable()):
            raise ValueError
        kaydet(self.text, "T3" if name == "ekran_gorevi" else self.coordinator_tier,
               [{"tool": name, "args": args}], {"code": r["code"]},
               time.monotonic() - self.started, phase="tool")
        if r["code"] != "ok":
            self.error = r["code"]
        return dict(code=r["code"], data=r["data"])
