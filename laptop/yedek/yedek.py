#!/usr/bin/python3
"""Nightly copy of what exists only on the laptop, to a server (ev-sunucu, through Zorin).

python3 yedek.py            once an hour from yedek.timer: does something only when the last good copy is older than 20 hours
python3 yedek.py simdi      now
python3 yedek.py durum      when was the last good copy
python3 yedek.py paketle F  only build the archive F, send nothing

In it: the git repositories with their whole history, changes not committed yet, and a white list of settings. Never in it: keys, passwords, tokens,
the assistant's conversations. Whatever looks like a secret stops the copy instead of being left out silently.
A copy counts only when the server has unpacked it, checked every hash and cloned every repository from it."""
import base64
import hashlib
import io
import json
import os
import re
import subprocess as sp
import sys
import tarfile
import tempfile
import time
from pathlib import Path

HOME = Path.home()
LOCAL = HOME / ".local/share/corridor-local"
STATE = Path(__file__).resolve().parent / "durum.json"
REPOS = ["asistan", "ada", "masaustu", "yedek", "dosyalar"]
FILES = [(LOCAL, ["dock/*", "wm/*", "session/*", "camera/*", "tools/*", "night/*.sh", "miner/*.sh", "miner/*.py", "guard/*", "asistan/ev/hafiza.md", "asistan/ev/kisayollar.json", "asistan/ev/duzenler.json"]),
         (HOME / ".local/share/corridor/freefall/home-lib", ["*.py", "*.css", "home-panel"]),
         (HOME / ".config/corridor", ["apps.json", "assistant.toml", "ekran-olcegi", "agent-model", "agent-wake", "agent-sounds", "host-miner.json"]),
         (HOME / ".local/share/applications", ["brave-browser.desktop", "chatgpt.desktop", "dosyalar.desktop"]),
         (HOME / ".config/systemd/user", ["*.service", "*.timer", "*.target", "*.d/*.conf"]),
         (HOME / ".claude/projects/-home-kullanici-workspace/memory", ["*.md"])]
KEYS = [HOME / ".config/corridor" / n for n in ("freefall-api.key", "kaggle-llm.key", "backup.pass")] + [HOME / ".local/state/corridor/assistant.token"]
NEVER = re.compile(r"\.(?:key|pass|pem|token)$|(?:^|/)(?:id_\w+|auth\.json|kaggle\.json|konusma\.json|son_istekler\.json|\.env)$|\.before-|__pycache__", re.I)
SECRET = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----\s+[A-Za-z0-9+/=]{40}|\bgh[pousr]_[A-Za-z0-9]{30,}|\bhf_[A-Za-z0-9]{30,}|\bsk-(?:ant-|proj-)?[A-Za-z0-9_-]{32,}|\bAIza[0-9A-Za-z_-]{35}|\bAKIA[0-9A-Z]{16}\b|\btskey-[a-z]+-[A-Za-z0-9-]{20,}")
EVERY, LATE, KEEP, PIECE, LIMIT = 20 * 3600, 3 * 86400, 14, 400_000, 80_000_000


class Hata(Exception):
    pass


def run(*args, **more):
    done = sp.run(args, capture_output=True, **more)
    if done.returncode:
        raise Hata(f"{args[0]} {args[1] if len(args) > 1 else ''}: {done.stderr.decode(errors='replace').strip()[-300:]}")
    return done.stdout


def own_secrets():
    """The real keys of this machine, only to be recognised if one has slipped into a file. They are never printed or stored."""
    found = []
    for path in KEYS:
        try:
            value = path.read_bytes().strip()
        except OSError:
            continue
        if len(value) >= 8:
            found.append(value)
    return found


def check(name, data, secrets):
    if SECRET.search(data) or any(s in data for s in secrets):
        raise Hata(f"{name} içinde gizli anahtara benzeyen bir şey var. Hiçbir şey göndermedim.")


def build(out):
    secrets, inside, refs = own_secrets(), {}, {}
    with tempfile.TemporaryDirectory() as tmp, tarfile.open(out, "w:gz") as tar:
        def put(name, data):
            check(name, data, secrets)
            inside[name] = hashlib.sha256(data).hexdigest()
            info = tarfile.TarInfo(name)
            info.size, info.mtime, info.mode = len(data), int(time.time()), 0o600
            tar.addfile(info, io.BytesIO(data))
        for repo in REPOS:
            git = ["git", "-C", str(LOCAL / repo)]
            # Left out silently, it would be gone for good once KEEP newer copies without it had pushed out the last one with it.
            if not (LOCAL / repo / ".git").exists() or not run(*git, "for-each-ref"):
                raise Hata(f"{repo} deposu eksik ya da bozuk. Yeni yedek almadım, eski yedekler duruyor.")
            check(repo + " geçmişi", run(*git, "log", "--all", "-p", "--no-color", "--text"), secrets)      # a key deleted long ago is still in the history
            bundle = Path(tmp) / (repo + ".bundle")
            run(*git, "bundle", "create", str(bundle), "--all")
            refs[repo] = run(*git, "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags").decode().split("\n")[:-1]
            put(f"depolar/{repo}.bundle", bundle.read_bytes())
            if change := run(*git, "diff", "HEAD", "--binary"):
                put(f"depolar/{repo}.diff", change)
        for base, patterns in FILES:
            for pattern in patterns:
                for path in sorted(base.glob(pattern)):
                    name = str(path.relative_to(HOME))
                    if path.is_symlink() or not path.is_file() or NEVER.search(name) or path.stat().st_size > 5_000_000:
                        continue
                    put("ev/" + name, path.read_bytes())
        put("liste.json", json.dumps({"zaman": time.strftime("%Y-%m-%dT%H:%M:%S"), "dosyalar": inside, "dallar": refs}, ensure_ascii=False, indent=1).encode())
    os.chmod(out, 0o600)
    if Path(out).stat().st_size > LIMIT:
        raise Hata("Yedek beklenenden çok büyük, göndermedim.")
    return hashlib.sha256(Path(out).read_bytes()).hexdigest(), len(inside)


# What the server does with it. Nothing replaces a good copy before the new one has been proved.
RECEIVE = r'''
import hashlib, json, os, shutil, subprocess as sp, sys, tarfile, tempfile
from pathlib import Path
name, want, keep = sys.argv[1], sys.argv[2], int(sys.argv[3])
root = Path.home() / "corridor-yedek"; part = root / "gelen" / (name + ".tar.gz")
assert hashlib.sha256(part.read_bytes()).hexdigest() == want, "ozet tutmuyor"
tmp = Path(tempfile.mkdtemp(dir=root / "gelen"))
try:
    with tarfile.open(part) as tar:
        assert all(m.isfile() and not m.name.startswith("/") and ".." not in Path(m.name).parts for m in tar), "beklenmeyen ad"
        tar.extractall(tmp / "ac", filter="data")
    told = json.loads((tmp / "ac/liste.json").read_text())
    for f, h in told["dosyalar"].items():
        if f != "liste.json": assert hashlib.sha256((tmp / "ac" / f).read_bytes()).hexdigest() == h, f
    for repo, refs in told["dallar"].items():
        sp.run(["git", "clone", "-q", "--mirror", str(tmp / "ac/depolar" / (repo + ".bundle")), str(tmp / repo)], check=True, capture_output=True)
        have = sp.run(["git", "-C", str(tmp / repo), "for-each-ref", "--format=%(objectname) %(refname)", "refs/heads", "refs/tags"], check=True, capture_output=True, text=True).stdout.split("\n")[:-1]
        assert sorted(have) == sorted(refs), repo + " dallari tutmuyor"
        sp.run(["git", "-C", str(tmp / repo), "fsck", "--full"], check=True, capture_output=True)
    os.replace(part, root / (name + ".tar.gz"))
finally:
    shutil.rmtree(tmp, ignore_errors=True)
for old in sorted(root.glob("*.tar.gz"))[:-keep]: old.unlink()
print("MAKBUZ", name, want, len(told["dosyalar"]), len(told["dallar"]))
'''


def server(script, seconds=120):
    """A script for the server's bash, through Zorin. Returns what it printed."""
    order = json.dumps({"sunucu": script, "sure": seconds}).encode()
    done = sp.run(["sudo", "-n", "/usr/bin/python3", "-I", str(LOCAL / "asistan/misafir.py")], input=order, capture_output=True, timeout=seconds + 50)
    out = done.stdout.decode(errors="replace").strip()
    if done.returncode or re.search(r"^HATA:|^ssh: |Permission denied", out, re.M):
        raise Hata("Sunucuya ulaşamadım: " + (out or "yanıt yok")[:200])
    return out


def send(path, digest, talk=server):
    name, data = time.strftime("%Y%m%d-%H%M%S"), Path(path).read_bytes()
    part = f'"$HOME/corridor-yedek/gelen/{name}.tar.gz"'
    talk(f'umask 077; mkdir -p "$HOME/corridor-yedek/gelen"; find "$HOME/corridor-yedek/gelen" -mindepth 1 -mmin +600 -delete; : > {part}; echo ok')
    for start in range(0, len(data), PIECE):
        piece = base64.b64encode(data[start:start + PIECE]).decode()
        size = min(len(data), start + PIECE)
        told = talk(f"base64 -d >> {part} <<'SON'\n{piece}\nSON\nstat -c %s {part}")
        if told.split()[-1:] != [str(size)]:                # never append blindly after a doubtful piece
            raise Hata("Aktarım yarıda bozuldu, yarın baştan denerim.")
    receive = base64.b64encode(RECEIVE.encode()).decode()
    told = talk(f'umask 077; f=$(mktemp); echo {receive} | base64 -d > "$f"; python3 -I "$f" {name} {digest} {KEEP}; rm -f "$f"', 300)
    if f"MAKBUZ {name} {digest}" not in told:
        raise Hata("Sunucu yedeği doğrulayamadı: " + told[-200:])
    return name


def state():
    try:
        value = json.loads(STATE.read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def note(**new):
    tmp = STATE.with_suffix(".yeni")
    tmp.write_text(json.dumps({**state(), **new}, ensure_ascii=False))
    tmp.replace(STATE)


def zorin_up():
    try:
        return json.loads(Path("/run/corridor-display/status.json").read_text())["doors"]["zorin"].get("booted") is True
    except (OSError, ValueError, KeyError):
        return False


def tell(title, text):
    sp.run(["notify-send", "-a", "Yedek", title, text], stdout=sp.DEVNULL, stderr=sp.DEVNULL, timeout=5)


def main(op):
    now, old = time.time(), state()
    good = old.get("son", 0)
    if op == "durum":
        print(time.strftime("Son sağlam yedek: %d.%m.%Y %H:%M", time.localtime(good)) + f" ({old.get('ad')}, {old.get('boy', 0) / 1e6:.1f} MB)" if good else "Henüz sağlam yedek yok.")
        if old.get("hata"):
            print("Son deneme olmadı:", old["hata"])
        return 0
    if op != "simdi" and now - good < EVERY:
        return 0
    try:
        if not zorin_up():
            raise Hata("Zorin kapalı, sunucuya yol yok.")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "y.tar.gz"
            digest, count = build(path)
            name = send(path, digest)
            note(son=now, ad=name, boy=path.stat().st_size, dosya=count, hata="", uyari=0)
        print(f"Yedek alındı ve sunucuda doğrulandı: {name}, {count} dosya.")
        return 0
    except (Hata, OSError, sp.SubprocessError) as error:
        note(hata=str(error)[:300], deneme=now, ilk=old.get("ilk") or now)
        print("HATA:", error, file=sys.stderr)
        # A key in a file or a lost repository has to be known at once; a closed Zorin only after three days, and then once a day.
        if ("gizli" in str(error) or "deposu eksik" in str(error) or now - (good or old.get("ilk") or now) > LATE) and now - old.get("uyari", 0) > 86400:
            note(uyari=now)
            tell("Yedek alınamıyor", str(error)[:200])
        return 0 if op != "simdi" else 1


if __name__ == "__main__":
    if sys.argv[1:2] == ["paketle"]:
        print(*build(sys.argv[2]))
    else:
        sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else ""))
