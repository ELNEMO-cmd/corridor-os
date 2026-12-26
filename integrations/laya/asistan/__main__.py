"""Tek komut, Unix soketi veya isteğe bağlı TCP karar servisi."""

import argparse
import json
import signal
import sys
from pathlib import Path

from .daemon import sun, varsayilan
from .tcp import adres, anahtar_oku
from .model import Laya, ortam, MODEL
from .e2b import E2B
from .yonlendir import YavasYol
from .oturum import Oturum


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("metin", nargs="*")
    parser.add_argument("--daemon", action="store_true")
    parser.add_argument("--tcp", type=adres, metavar="IP:PORT",
                        help="Yalnız güvenilir LAN/Tailscale, TLS yok. Kuru deneme.")
    parser.add_argument("--token-file", type=Path, metavar="DOSYA",
                        help="TCP için 0600 izinli paylaşılan token dosyası")
    parser.add_argument("--goose", action="store_true", help="Home için sınırlı Goose döngüsü")
    parser.add_argument("--ses", action="store_true", help="Tokenlı TCP hattında Jarvis'i aç")
    parser.add_argument("--ses-dil", choices=("tr", "en", "auto"), default="tr")
    parser.add_argument("--whisper", type=Path, default=Path.home()/"models/fw-turbo",
                        help="CT2 model dizini (faster-whisper); açık GGML dosyası legacy CLI kullanır")
    parser.add_argument("--soket", type=Path, default=varsayilan())
    parser.add_argument(
        "--http",
        type=int,
        metavar="PORT",
        help="Panel uyumu için yalnız loopback kuru deneme",
    )
    parser.add_argument(
        "--calistir",
        action="store_true",
        help="Desteklenen yerel araçları etkinleştir.",
    )
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--isci", type=int, default=16, help="Laya CPU iş parçacığı sayısı")
    parser.add_argument("--model", type=Path, default=MODEL, help="Yerel Laya dizini")
    parser.add_argument("--e2b", action="store_true", help="Deneysel ikinci görüş")
    parser.add_argument("--esik", type=float, default=.70, help="E2B yönlendirme eşiği")
    parser.add_argument("--e2b-isci", type=int, default=12, help="llama-server CPU iş parçacığı")
    parser.add_argument("--yonlendirme", choices=("guven", "belirsiz", "disari", "zincir"),
                        default="guven", help="Düşük güven ve ek olarak sorgulanacak durumlar")
    parser.add_argument("--uzlasma", type=float, default=.20,
                        help="İki model aynı aracı seçtiğinde gereken E2B güveni (1 ile kapalı)")
    args = parser.parse_args()
    if args.goose and not args.tcp:
        parser.error("--goose yalnız tokenlı TCP ile açılır.")
    if args.ses and not args.tcp:
        parser.error("--ses yalnız tokenlı TCP ile açılır.")
    if bool(args.tcp) != bool(args.token_file):
        parser.error("--tcp ve --token-file birlikte gerekli.")
    if args.tcp:
        if not args.daemon or args.calistir:
            parser.error("TCP yalnız --daemon ile kuru denemede kullanılabilir.")
        try:
            args.tcp = (args.tcp, anahtar_oku(args.token_file))
        except (OSError, ValueError):
            parser.error("Token okunamadı. Sahibini, 0600 iznini ve biçimi kontrol et.")
    if args.http and (not args.daemon or args.calistir):
        parser.error("HTTP yalnız --daemon ile kuru denemede kullanılabilir.")
    if args.daemon == bool(args.metin):
        parser.error("Bir komut veya --daemon belirt.")
    if not (1 <= args.isci <= 64 and 1 <= args.e2b_isci <= 64
            and 0 <= args.esik <= 1 and 0 <= args.uzlasma <= 1):
        parser.error("İş parçacığı 1–64, eşikler 0–1 olmalı.")
    ortam("asistan", args.isci)
    try:
        model = Laya(args.model, args.isci)
        if args.daemon:
            model.isit()
    except (ImportError, OSError, RuntimeError, ValueError):
        model = None
        print("Laya çevrimdışı. V3 modeli ve sanal ortamı kontrol et.", file=sys.stderr)
    e2b = E2B(args.e2b_isci) if args.e2b and model else None
    if args.daemon:
        # SIGTERM de soket ve alt süreç temizliğinden geçsin.
        def dur(sig, frame):
            raise SystemExit(0)
        signal.signal(signal.SIGTERM, dur)
    try:
        if e2b and args.daemon:
            try:
                e2b.baslat()
            except OSError:
                print("E2B çevrimdışı. Laya kullanılacak.", file=sys.stderr)
                e2b.kapat()
                e2b = None
        yavas = None
        if e2b:
            kip = args.yonlendirme
            yavas = YavasYol(e2b, args.esik, belirsiz=kip != "guven",
                             disari=kip in ("disari", "zincir"), zincir=kip == "zincir",
                             uzlasma=args.uzlasma if args.uzlasma < 1 else None)
        calis(args, Oturum(model, args.calistir, yavas=yavas))
    finally:
        if e2b:
            e2b.kapat()


def calis(args, o):
    if args.daemon:
        if args.tcp:
            ses = None
            if args.ses:
                from .ses import Ses
                if o.tahmin is None:
                    raise SystemExit("Ses için Laya yüklenemedi.")
                ses = Ses.yukle(args.whisper, args.ses_dil)
            sun(o, args.soket, args.http, args.tcp, ses, args.goose)
        else:
            sun(o, args.soket, args.http)
        return
    r = o.iste({"text": " ".join(args.metin)})
    if args.calistir and any(
        p["tool"] in ("hatirlatici_kur", "zamanlayici_kur", "bildirim_gonder")
        for p in r["plan"]
    ):
        r.update(
            status="rejected",
            needs_confirm=False,
            message="Oturum içi bildirimler için daemon kullanın.",
        )
    if (
        args.calistir
        and r["status"] == "confirm"
        and sys.stdin.isatty()
        and not args.json
    ):
        print(r["message"])
        r = o.iste(
            {
                "op": "confirm",
                "id": r["id"],
                "approve": input("Onay için EVET yazın > ").strip() == "EVET",
            }
        )
    if args.json:
        print(json.dumps(r, ensure_ascii=False))
    else:
        print(r["message"])
        if r["result"]:
            print(r["result"])
        if r["alternatives"]:
            print(" / ".join(v["tool"].replace("_", " ") for v in r["alternatives"]))


if __name__ == "__main__":
    main()
