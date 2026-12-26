# Laya, Goose ve Freefall: Rust yürütücüsü

Laptopun terminal, ekran ve onay penceresi `assistant-rs/` içindeki **corridor-assistant** Rust programına taşındı. Goose zaten Rust kullanıyor; MCP bağlantısı da artık aynı yerel ikilide. Home GTK arayüzü, Laya yönlendiricisi ve mevcut ses/model sunucuları Python kullanmaya devam eder. Bu değişiklik bütün ML yığınının yeniden yazılması değildir.

```mermaid
flowchart LR
  Home[Home / Jarvis] --> Laya[Laya ve Goose koordinatörü]
  Laya --> MCP[Rust MCP]
  MCP --> Home
  Home --> Native[Rust yürütücü ve GTK4 onay]
  Native --> Terminal[Laptop terminali]
  Native --> Sway[Sway ekran ve giriş]
  Native --> Tunnel[Özel SSH tüneli]
  Tunnel --> Planner[llama.cpp CUDA yerel API]
  Planner --> Model[Qwen3-VL-4B-Instruct Q4_K_M]
```

## Bileşenler

- `assistant-rs/src/worker.rs`: özel JSONL protokolü, ekran döngüsü, tur/süre sınırları, her adımın gerçek sonucu. Bütün model yanıtı doğrulanmadan işlem yapılmaz. Her eylemden sonra ekran yeniden okunur.
- `terminal.rs`, `process.rs`: açık argv/cwd, temizlenmiş ortam, etkileşimsiz stdin, bounded çıktı, gerçek exit_code, süreç grubu ve ana süreç ölünce alt süreç temizliği. Shell gerekiyorsa açıkça `/bin/bash -lc ...` ve aynı onay gerekir.
- `desktop.rs`, `input.rs`: grim yakalaması, JPEG dönüştürme, Sway odak/ekran kimliği, hedef görüntü kontrolü, Rust Wayland sanal işaretçi/klavye. Unicode metin için sistemdeki `wtype` kullanılır. Yakalama ve giriş aynı wl_output üzerindedir.
- `confirm.rs`: sistem GTK4 kitaplığıyla küçük yerel onay penceresi; varsayılan seçim Vazgeç. Kendi penceresini etkin çalışma alanına taşır; Home'un `ultra` kuralı onayı gizleyemez.
- `vision.rs`: OpenAI uyumlu HTTP/SSE; HTTPS veya tam loopback HTTP adresi. Anahtar curl argv'sine yazılmaz, görüntü dosyası diske kaydedilmez. Eksik/bozuk akışta kısmi plan uygulanmaz.
- `provider.rs`: Goose için stdio MCP. Eski Codex köprüsü kaynakta isteğe bağlı kip olarak kalır; çalışan asistan bunu başlatmaz ve ona geri düşmez. Görsel çıkarım, sunucudaki yerel llama.cpp CUDA servisidir.
- `local_prompt.txt` ve `integrations/local-vision/freefall.gbnf`: yerel görsel yanıt modelinden tek kısa ekran kararı alınır. `profile = "qwen3-vl"`, modelin 0–1000 koordinatlarını onaydan önce gerçek görüntü pikseline çevirir. Geçersiz koordinat/batch reddedilir; doğrudan `act` ve diğer profiller piksel sözleşmesini korur.
- `home_freefall.py`: Home'un küçük Python ayar/JSONL uyumluluk katmanı. Rust ikilisini başlatır; model SDK'sı veya Python sanal ortamı yüklemez.
- `integrations/laya/asistan/goose_loop.py`, `goose_jail.py`: mevcut gerçek Goose kodu, Landlock sınırı ve Rust MCP yolu. Goose'un yerleşik shell aracı açılmaz. Sunucu terminal işi çalıştırmaz; işlemler laptopta yapılır.

Freefall'ın `8fc22dd0255aebf05d1aa777dd2920ebdcdd472a` sürümündeki Rust komut ayrıştırıcısı kullanılır; MIT lisansı `assistant-rs/FREEFALL-LICENSE` içindedir. macOS uygulaması, mikrofon arayüzü ve upstream Python sağlayıcı paketleri üretim yürütücüsünün bağımlılığı değildir. Eski Python modülleri karşılaştırma testleri ve geri dönüş için kaynakta tutulur.

## Yetki ve doğrulama

Home, mevcut kimliği doğrulanmış TCP bağlantısında `agent=true, hands=2` gönderir. Yerel `execute`, `agent` ve `[freefall].enabled` birlikte açık olmalıdır. `ekran_gorevi(gorev, mode?)` ekran alt görevidir; terminal yetkisi verilmez. Varsayılan `mode="act"` gerçek bir değişiklik yapan işlem olmadan tamamlanamaz. Yalnız okuma `mode="observe"` ile yapılır ve giriş komutu uygulanamaz. Yerel decoder bu sözleşmeye göre daraltılır; Rust ayrıca kontrol eder. `terminal_calistir(argv,cwd?,timeout?)` ayrı yerel onay ister.

Her terminal çağrısında argv, çözülmüş çalışma dizini ve süre gösterilir. Varsayılan süre 30, üst sınır 120 saniyedir. Anahtarlar ve yükleyici/Python ortam değişkenleri terminale aktarılmaz. Uzun çıktının başı/sonu, `truncated` ve gerçek çıkış kodu korunur; sınır aşımı tek başına komutu yarıda kesmez.

Görüntü modele gönderilmeden model adıyla ekran paylaşımı izni alınır. Rust yürütücü her değişiklik yapan ekran işlemi için ayrıca onay ister; eski `confirm_screen=false` ayarı bu kapıyı kaldırmaz. Onay beklerken odak veya hedef değişirse eski komut uygulanmaz. Ekrandaki terminale yazarak terminal onayı atlanamaz. Dur, Esc veya Super+Esc işi keser; tamamlanmış işlemler geri alınmaz.

v2: 4000 UTF-8 bayt gözlem, 12 araç, 16 model turu, 600 saniye toplam görev sınırı. Ekran alt görevi en çok 240 saniye/20 turdur. Goose'un 8k bağlamı için son iki tam araç alışverişi ve eski çağrıların kısa kaydı tutulur. Serbest model özeti başarı kanıtı değildir; Home kartı gerçek yerel araç sonuçlarından oluşur.

## Kurulum

```sh
cargo build --release --locked --manifest-path assistant-rs/Cargo.toml
python3 image/install-freefall.py --configure
```

Kurucuyu masaüstü kullanıcısıyla çalıştırın. `--binary /tam/yol/corridor-assistant` ve eski imajda grim yoksa `--grim /tam/yol/grim` verilebilir. Program `~/.local/share/corridor/freefall/bin/` altına SHA-256 manifestiyle kurulur. `binary = "runtime"` noexec ev dizinindeki bu dosyaları özel yürütülebilir tmpfs'e, `$XDG_RUNTIME_DIR/corridor-freefall/native/` altına atomik ve doğrulanmış olarak geri yükler. Yeniden açılışta Python ABI'sine, pip'e veya arşiv açmaya ihtiyaç yoktur. İmaj derlemesi programı doğrudan `/usr/bin/corridor-assistant` olarak kurar.

Mevcut host, sağlayıcı, token, yorumlar ve diğer izinler korunur; ayar yedeği `assistant.toml.before-rust` olur. Örnek ayar `image/mkosi.extra/usr/share/corridor/assistant.example.toml` içindedir. Yerel uyumlu sağlayıcılar Ollama, LM Studio, vLLM; uzak uyumlu uçlar HTTPS kullanır. Upstream'e özgü doğrudan `chatgpt:`/diğer vendor SDK'ları yerine uyumlu köprü seçilmelidir.

Laptopta kullanılan sağlayıcı `openai-compatible:corridor-qwen3-vl-4b`, profil `qwen3-vl`:

```toml
# ~/.config/freefall/config.toml
[base_urls]
openai-compatible = "http://127.0.0.1:18796/v1"
```

Laptop yalnız yerel API için ayrı 0600 izinli kimlik doğrulama tokenını tutar. Görsel model **Qwen3-VL-4B-Instruct Q4_K_M + F16 mmproj**, sunucunun RTX 3080 Ti GPU’sunda çalışır. Goose koordinatörü aynı Qwen3-VL-4B ağırlıklarını birinci GPU’da yalnız metin/tool-call kipinde kullanır (loopback 18797, alias `laya-tools`). Görsel kip ikinci GPU’da ayrı servis/bağlam olarak çalışır (18796). Eski CPU Qwen4 süreci bu akışta kullanılmaz. Codex/ücretli model çağrısı ve otomatik bulut yedeği yoktur. Laptop–sunucu bağlantısı için LAN/Tailscale/SSH bağlantısı gerekir; model çıkarımı için harici API gerekmez. Model üretim gecikmesi, Rust başlangıç kazancından ayrıdır.

Sunucuda Rust ikilisini `~/.local/bin/corridor-assistant` olarak kurun. CUDA llama.cpp dizinine `~/.local/opt/corridor-vision` bağlantısı, `~/.config/corridor-freefall/local-vision.env` ve `freefall.gbnf` gerekir. Örnekler ve sabit model SHA-256/revizyonları `integrations/local-vision/` altındadır. `configure-laptop.py`, mevcut token ve izinleri koruyarak sağlayıcı/profili seçer. `CORRIDOR_ASSISTANT_BIN` Goose MCP yolunu geliştirme/test için değiştirebilir. Mevcut servisler:

- `corridor-freefall-provider.service`: yalnız yerel Qwen3-VL/llama.cpp CUDA, loopback 18796; özel API tokenı ve grammar ile.
- `corridor-freefall-tunnel.service`: özel SSH ters tüneli; kopunca yeniden bağlanır.
- `laya-asistan.service --ses --goose`: mevcut Laya/Jarvis sunucusu.
- `laya-goose-model.service`: GPU0 Qwen3-VL-4B metin koordinatörü; hazır olana kadar health beklenir. `laya-asistan-local-model.conf` drop-in dosyası Laya’ya `LAYA_GOOSE_PORT=18797` verir. Eski 18795 varsayılanı eski kurulumlarla uyumluluk içindir.
- Laptopta `corridor-freefall-home.service`: kalıcı güncel Home modüllerini yükler; Sway ve konuk işletim sistemlerini yeniden başlatmaz.

## Testler ve ölçüm

```sh
cargo fmt --manifest-path assistant-rs/Cargo.toml --check
cargo clippy --manifest-path assistant-rs/Cargo.toml --all-targets -- -D warnings
cargo test --locked --manifest-path assistant-rs/Cargo.toml
python3 -B image/test-native-assistant.py
python3 -B image/test-native-install.py
python3 -B image/test-home-agent.py
python3 -B image/test-home-tools.py
```

Laya'nın 50 testi `integrations/laya` altında `python -B -m unittest test_asistan test_tcp test_home test_goose` ile çalışır. `PANEL_LIB` ve `CORRIDOR_ASSISTANT_BIN` tam yollarla verilebilir. Eski Python referansıyla 17 karşılaştırma testi için upstream Freefall/PIL/httpx geliştirme ortamı gerekir; bunlar laptop üretim bağımlılığı değildir.

`image/test-freefall-sway.py` özel headless Sway/GTK3 oturumunda gerçek Türkçe metin, Ctrl+A, tıklama, Goose/MCP/TCP/terminal/ekran zinciri ve odak değişikliği/onay reddini sınar. GTK3 typelibs, dbus-daemon, grim, wtype ve referans geliştirme ortamı gerekir. `FREEFALL_REAL_MODELS=1` gerçek modelleri, `FREEFALL_TEST_BASE_URL` test ucunu seçer. Yerel seçim için `FREEFALL_TEST_MODEL=corridor-qwen3-vl-4b FREEFALL_TEST_PROFILE=qwen3-vl FREEFALL_TEST_GOOSE_PORT=18797` verilir; bunlar güncel testin varsayılan yerel seçimidir. Kullanıcının masaüstü yakalanmaz. `image/test-freefall-gtk4.py` gerçek laptop GTK4 onayını ve işaretçisini ayrıca yalıtılmış Sway oturumunda sınar; üretim Python sanal ortamı istemez. Laptopta `FREEFALL_REAL_MODELS=1` ile gerçek yerel görsel model + tünel + yeniden görüntü doğrulaması da sınanır.

`image/bench-assistant.py` aynı laptopta dönüşümlü 30 onay reddi ölçümü yapar; komut çalıştırmaz, ekran/model kullanmaz. Başlangıç ve kapanış dahil süre, GNU time ile süreç tepe belleği raporlanır.

## Geri dönüş

Yerel modele geçiş yedekleri `*.before-local-vision`, eski provider birimi `corridor-freefall-provider.service.before-local`, eski CPU koordinatör birimi `laya-goose-model.service.before-local-response` olarak saklanır. Önceki geliştirme yedekleri de `home-lib.before-rust/` ve `~/yerel-ajan/asistan/freefall-rust-backup-20261217/` altındadır. Tokenlar korunur.

Güncel Qwen profili, koordinat dönüşümü ve act/observe sözleşmesini destekleyen istemci/Rust motoru gerektirir. Geri dönüşte uyumlu istemci, motor, ayar ve model birlikte seçilmelidir. Görsel servis kullanılamadığında görev hata verir; ücretli modele otomatik geçiş yapılmaz. Eski Codex birimi kullanıcı açıkça istemeden geri etkinleştirilmez.
