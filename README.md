# Corridor OS

Tek dizüstü bilgisayarda **Zorin ve Windows'u yeniden başlatmadan, tuşla geçerek** kullanmak için yapılmış küçük bir işletim sistemi. Altta ince bir Fedora + KVM katmanı (“koridor”) durur; işlemciyi, belleği ve ekran kartını sanal makinelere (“kapılara”) dağıtır. Üstünde kendi masaüstü vardır: ana ekran, dock, pencere yönetimi, dosya yöneticisi ve sesle kullanılan bir [asistan](https://github.com/ELNEMO-cmd/corridor-asistan).

![Ana ekran](docs/resim/home.png)

| Apps (Windows tuşu) | Dosyalar |
|---|---|
| ![Apps sayfası](docs/resim/apps.png) | ![Dosya yöneticisi](docs/resim/dosyalar.png) |

> **Durum:** Deneysel. Şu an desteklenen tek donanım **ASUS Zenbook S16 (UM5606)** ve isteğe bağlı bir **NVIDIA RTX eGPU**. İmaj sürümü `2026.12.22-r3`. Bölüm kimlikleri örnektir; çekirdek dağılımı ve sürücüler bu modele göredir. Başka bir bilgisayara olduğu gibi kurma: disk düzenine dokunur.

## İçindekiler

- [Neden?](#neden)
- [Neler var?](#neler-var)
- [Mimari](#mimari)
- [Güvenilir açılış ve güncelleme](#güvenilir-açılış-ve-güncelleme)
- [Kapılar: Zorin ve Windows](#kapılar-zorin-ve-windows)
- [Masaüstü ve kısayollar](#masaüstü-ve-kısayollar)
- [Depo düzeni](#depo-düzeni)
- [Derleme, imzalama, kurulum](#derleme-imzalama-kurulum)
- [Ayarlar](#ayarlar)
- [Testler](#testler)
- [Güvenlik notları](#güvenlik-notları)
- [Bilinen sınırlar ve yapılacaklar](#bilinen-sınırlar-ve-yapılacaklar)

## Neden?

Çift açılışlı bilgisayarda Zorin'den Windows'a geçmek her şeyi kapatıp yeniden başlatmak demek. O yüzden oyun ya da Windows'ta yapılacak iş hep erteleniyor. Corridor'da iki sistem de sanal makine olarak hazır durur, tuşla geçilir.

Öncelikler sırasıyla: **başarım**, **hızlı geçiş**, **eşitlik** (hiçbiri öbürünün ev sahibi değil). Sıfırdan bir hipervizör yazmak yerine en küçük Linux + KVM seçildi.

## Neler var?

- **Değişmez, imzalı sistem.** `/` salt okunur bir erofs imajıdır, dm-verity ile doğrulanır, Secure Boot açıkken başlar.
- **İki kapı.** Zorin ve Windows; kendi çekirdekleri, bellekleri ve diskleriyle.
- **Ekran kartı devri.** eGPU Windows'a verilir, Windows kapanınca geri alınır; kart takılı değilken de Windows açılır.
- **Kendi masaüstü.** Sway üzerinde ana ekran, dock, üst çubuk, serbest pencereler, masaüstleri görünümü.
- **Dosyalar.** Sürükle-bırak, çöp kutusu, geri alma, arama; tarayıcıya dosya bırakma.
- **Asistan.** Ayrı depoda: [corridor-asistan](https://github.com/ELNEMO-cmd/corridor-asistan).
- **Günlük yedek.** Kod ve ayarlar günde bir kez, doğrulanmadan sayılmayan bir kopyayla sunucuya gider.

## Mimari

```mermaid
flowchart TB
    UEFI["UEFI · Secure Boot"] --> SHIM["shim + kendi MOK anahtarın"] --> UKI["imzalı UKI<br/>çekirdek + initrd"]
    UKI -->|dm-verity| ROOT["root.erofs · salt okunur sistem<br/>+ RAM'de geçici katman"]
    ROOT --> CD["corridord (Rust)<br/>kapılar, CPU, bellek, eGPU, güç"]
    ROOT --> SWAY["Sway oturumu"]
    CD -->|QEMU/KVM| Z["🚪 Zorin<br/>virtio-gpu (AMD)"]
    CD -->|QEMU/KVM + VFIO| W["🚪 Windows<br/>RTX eGPU + Looking Glass"]
    SWAY --> HOME["Home · dock · pencereler · Dosyalar · asistan"]
    Z -.tam ekran.-> SWAY
    W -.tam ekran.-> SWAY
    DATA[("kalıcı bölüm<br/>/home, ayarlar, Wi-Fi, SSH kimliği")] --> ROOT
```

- **corridord** kapıların yaşam döngüsünü, işlemci ve bellek dağılımını, ekran kartının kimde olduğunu, güç ve fanı yönetir.
- **compiler-rs** (`corridor compile`) ayar dosyasını denetleyip QEMU komutlarına çevirir. Çakışan çekirdek, bölünmüş SMT eşi, eksik IOMMU grubu ya da fazla bellek varsa hepsini listeleyip durur.
- **Looking Glass** Windows'un görüntüsünü paylaşımlı bellekten, sıkıştırmadan gösterir.
- `/usr` ve `/etc` her açılışta tertemizdir. Kalıcı olan yalnız veri bölümüdür; `/home` **noexec** bağlanır.

## Güvenilir açılış ve güncelleme

1. Firmware yalnız imzalı UKI'yi başlatır.
2. initrd, komut satırında adı yazan imajı (`corridor.image=…`) ve doğrulama ağacını bulur. Tek bir bayt değişmişse sistem açılmaz, nedenini söyler.
3. Yeni sürüm eskisinin **yanına** konur ve önce **bir kez** denenir (`BootNext`). Beğenilirse kalıcı yapılır. Takılırsa sonraki açılış eski sürüme döner.

## Kapılar: Zorin ve Windows

| | Zorin | Windows |
|---|---|---|
| Çekirdekler | Zen 5c (12 iş parçacığı); Windows kapalıyken hepsi | Zen 5 (8); Zorin kapalıyken 16 |
| Bellek | 7–28 GB, çalışırken büyür | en çok 20 GB, en az 8 GB; masaüstüne 6 GB kalır |
| Görüntü | AMD iGPU, virtio-gpu | RTX (VFIO) + Looking Glass; kart yoksa sade ekran |
| Geçiş | Ctrl+Super+F1 | Ctrl+Super+F2 |

Windows ekran kartını istediğinde Corridor önce kartı çalışan Zorin'den almayı dener. Kart bırakılmazsa Zorin'i kapatır, **30 saniyede kapanmazsa zorla kapatır.**

> [!IMPORTANT]
> Windows'a geçmeden önce Zorin'deki işini kaydet.

Vanguard gibi sanal makineyi reddeden hile korumaları desteklenmez; gizlenmek bilinçli olarak hedef dışıdır.

## Masaüstü ve kısayollar

| Kısayol | İşlev |
|---|---|
| **Super** (Windows tuşu) | Uygulamalar: adını yaz, Enter |
| Super+Tab | Masaüstleri görünümü |
| Super+1…9 / Super+Shift+1…9 | Masaüstüne git / pencereyi taşı |
| Super+← → ↑ ↓ | Yarıya yasla, büyüt, geri al |
| Super+H · Alt+F4 · Alt+Tab | Küçült · kapat · pencere değiştir |
| Super+fare | Pencereyi taşı, boyutlandır |
| Ctrl+Super+F1 / F2 / F3 | Zorin / Windows / Home |
| Ctrl+Super+Shift+F1 / F2 | Kapıyı kapat |
| Üç parmak | Sola/sağa masaüstü, yukarı genel görünüm |
| Ctrl+Alt+F | Terminal |
| Ctrl+Super+J · Copilot tuşu | Asistana yaz · konuş |

## Depo düzeni

| Klasör | İçinde |
|---|---|
| `image/` | mkosi imaj tanımı, initrd, `/usr` içeriği (`mkosi.extra`), imzalama, kurulum (`image/install`), imaj testleri |
| `corridord/` | Kapı yöneticisi (Rust) |
| `compiler-rs/` | Ayar derleyicisi ve bölünmüş Zorin diski (Rust) |
| `corridor-ascii/` | Hareketli duvar kâğıdı ve geçişler (Rust) |
| `assistant-rs/` | İlk kuşak ekran kullanma aracı (Rust) |
| `examples/` | Örnek ayarlar: `um5606.toml`, disk düzeni |
| `windows/` · `zorin-guest/` | Sanal makinelerin içine kurulanlar, Windows'u taşıma |
| `kernel/` | ASUS fan modu için çekirdek modülü |
| `integrations/` | Model, ses ve ekran denemeleri; yardımcı servisler |
| `laptop/` | İmajın üstüne ev klasöründen eklenenler (aşağıda) |
| `docs/` | Konu belgeleri ve ekran görüntüleri; `docs/gelistirme.md` eski geliştirici notları |

**`laptop/`**: imajı yeniden derlemeden gelen yenilikler burada; sonraki imaja taşınacaklar.

| Klasör | İçinde |
|---|---|
| `masaustu/` | Dock, pencere yönetimi, üst çubuk, dokunmatik hareketler, Windows başlatma katmanı (`qemu-ada.sh`), eGPU devri |
| `genel-bakis/` | Masaüstleri görünümü (Super+Tab) |
| `dosyalar/` | Dosya yöneticisi |
| `yedek/` | Günlük yedek |
| `oturum/` · `koruma/` · `kamera/` | Oturum duyurusu, SSH koruması, kamera sürücüsünü yükleme |
| `servisler/` | systemd kullanıcı birimleri |

Home panelinin güncel hâli asistan deposundadır (`corridor-asistan/home`), çünkü asistanın kartını o çizer.

## Derleme, imzalama, kurulum

Derleme için: Linux, `mkosi`, `cargo`, root yetkisi, `sbsigntools`. Paketler ve araçlar sürüm ve özet (hash) ile sabitlenmiştir.

```sh
# Rust parçaları ve ayar denetimi
(cd compiler-rs && cargo test && cargo build --release)
compiler-rs/target/release/corridor host-snapshot > host.json
compiler-rs/target/release/corridor compile examples/um5606.toml --host host.json

# imaj
sudo mkosi -C image -f build            # → image/mkosi.output/
image/sign.sh                           # MOK anahtarıyla imzalar; anahtar depo dışında durur

# laptopa koymadan önce sanal makinede sına
image/test-verity.sh
image/test-secureboot.sh
```

Kurulum betiği çalışan sürüme dokunmaz:

```sh
sudo bash image/install/kur.sh kontrol  # hiçbir şey yazmadan denetler
sudo bash image/install/kur.sh dene     # yerleştirir, yalnız bir sonraki açılışta dener
sudo bash image/install/kur.sh kalici   # yeni sürüm açıkken varsayılan yapar
sudo bash image/install/kur.sh geri     # eski sürüme döner
```

Betikteki sürüm adı, bölüm kimliği (`PART`) ve açılış numaraları örnektir; `image/mkosi.conf` içindeki `corridor.part` ile birlikte kendi diskine göre değiştir. Açılış bölümü Zorin'in diskiyle ortak olduğundan kurulum sırasında Zorin'in açık olması gerekir.

`laptop/` parçaları `~/.local/share/corridor-local/` altında çalışır: `masaustu → ada` ve `dock`, `genel-bakis → masaustu`, `oturum → session`, `koruma → guard`, `kamera → camera`. Birimler `~/.config/systemd/user/` içine kopyalanır.

## Ayarlar

Kapılar ve kaynaklar tek dosyada: [`examples/um5606.toml`](examples/um5606.toml).

```toml
[door.windows]
os = "windows"
cpus = [0,1,2,3, 12,13,14,15]
memory = { size = "16G", kind = "fixed" }
vfio = ["0000:63:00.0", "0000:63:00.1"]
display = "looking-glass"
autostart = false
```

Güç, fan ve şarj sınırı (varsayılan %80) Home → **Settings → Power & Fan** içindedir. Ayrıntılar: [güç](docs/power-modes.md) · [ses](docs/audio.md) · [oturum](docs/host-session.md) · [Looking Glass](docs/looking-glass.md) · [oyun kolu](docs/bluetooth-gamepads.md).

## Testler

| Ne | Nasıl |
|---|---|
| Rust (350'den fazla test) | `cargo test` (`corridord`, `compiler-rs`, `assistant-rs`) |
| Açılış, verity, Secure Boot | `image/test-*.sh` (QEMU) |
| Home ve oturum | `image/test-*.py` |
| Dock ve pencereler | `cd laptop/masaustu && python3 -m unittest test_dock2 test_pencere` |
| Windows belleği | `bash laptop/masaustu/test_qemu_ada.sh` |
| Dosyalar | `cd laptop/dosyalar && python3 -m unittest test_isler test_dosyalar` |

`laptop/` altındaki `test_*.sh` dosyaları masaüstünü **gizli bir Sway oturumunda** gerçek tıklama ve tuşlarla dener. Bunlar laptoptaki klasör adlarını ve gizli oturumu açan yardımcıyı bekler.

## Güvenlik notları

- Kapı ve donanım işlerinin bir bölümü `sudo -n` ile çalışır. Hangi komutlara izin vereceğine kendi `sudoers` kuralınla sen karar ver; depodaki örnek kural parola ister.
- SSH yalnız Tailscale üzerinden kabul edilir. Kural kullanıcı oturumuyla yüklendiği için açılışta birkaç saniye geç gelir.
- Zorin, açılış dosyalarının durduğu EFI bölümüne yazabilir.
- Depoda anahtar, parola ya da Wi-Fi bilgisi yoktur. İmza anahtarı depo dışındadır.

## Bilinen sınırlar ve yapılacaklar

- [ ] Zorin kapanmazsa zorla kapatmak yerine sormak
- [ ] Kalıcı bölüm bağlanamazsa geçici oturumu açık bir uyarıyla başlatmak
- [ ] SSH kuralını `sshd`'den önce yüklemek
- [ ] Zorin'e kendi EFI bölümünü vermek
- [ ] Windows bellek hesabını ve eGPU devrini `corridord` içinde birleştirmek
- [ ] `laptop/` içindekileri imaja taşımak
- [ ] Başka donanımları desteklemek

## Üçüncü taraf ve lisans

Kullanılan projeler, fotoğraflar ve lisansları: [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md). Bu projenin kendi kodu [MIT lisansı](LICENSE) altındadır. Ayrı lisanslı parçalar kendi koşullarında kalır: `kernel/` altındaki Linux yaması GPL-2.0, duvar kâğıdı fotoğrafları, Oh My Zsh, Freefall'dan gelen ayrıştırıcı ve `corridor-ascii` içindeki uyarlanan efektler.

---

Büyük bölümü yapay zekâ yardımcılarıyla (Claude Code ve OpenAI Codex) birlikte yazıldı.
