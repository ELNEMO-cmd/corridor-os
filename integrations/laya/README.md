# Laya kademeli yönlendirici ve CPU duyma

`asistan/goose_loop.py:route(req, card)` eski `laya` / `goose` / `deny` dönüşlerini korur. `details=True` kademe, gerekçe, ekran ipucu ve spekülasyon bayrağı verir. `partial=True` plan veya araç çağırmaz. Kimlik doğrulanmış TCP `op="partial", text=...` yazma sürerken aynı seçimi yapar. Home giriş alanı 350 ms debounce ve en az 2 saniye istek aralığı kullanır. Final istek seçimi yeniden hesaplar; ara seçime yetki vermez.

| Kademe | Seçim ve çalışma yolu |
|---|---|
| T0 Laya | Güvenilir tek adımlı yerel işlem; mevcut kural/küçük model |
| T1 Goose | Site/mail/hesap, uygulama içi hedef, 2–3 eylem, düşük güven; Qwen3-VL-4B, 8020 |
| T2 Goose | ≥300 karakter, ≥50 sözcük, ≥4 fiil/adım veya ≥2 karmaşıklık ipucu; Qwen4-35B-A3B, 8006 |
| T3 ekran | `ekran_gorevi` çağrıldığında mevcut Home → osctl / hibrit ekran zinciri; koordinatör portunu değiştirmez |

T2 en çok 12 adım / 16 tur / 360 saniye; T1 mevcut 6 adım / 7 tur / 120 saniye sınırlarını korur. Hands v2 sınırı 600 saniyedir. Uzun model çağrılarında 5 saniyede bir `thinking` ilerlemesi gelir; T2 HTTP çağrısı en fazla 90 saniye bekler. Yerel istemci onayları, katalog ve makbuz denetimleri korunur. İstem uzunluğu 4000 karakterle sınırlıdır; TCP'nin mevcut 8192 bayt sınırı ayrıca geçerlidir. Eski istemcilerle `route()` uyumludur; yeni `thinking` bildirimlerini tüketmek için Home kopyası da güncellenmelidir.

Varsayılan `--whisper ~/models/fw-turbo`. Açıkça bir GGML dosyası verilirse eski whisper-cli yolu kullanılır. Faster-whisper, `~/.venvs/fw/bin/python` içinde kalıcı alt süreç olarak bir kez yüklenir; s16le PCM doğrudan numpy float32 / 16 kHz olarak çözülür. PyAV dosya çözücüsü çağrılmaz. CPU/int8, 16 thread, beam 1, kısa initial_prompt, VAD ve tek sıcaklık seçilidir. Ara çözümleme ilk 1,6 saniyeden itibaren istenir; biten işten sonra yeni ara istek alınır, kuyruk biriktirilmez. Nihai çözümleme süren bir ara çıkarımı bekleyebilir. Konuşma sınırı 120 saniye, sessizlik sonlandırması yaklaşık 600 ms. Gerçek ara metnin ne zaman geleceği çıkarım hızına bağlıdır.

`router-cpu.conf` isteğe bağlı servis drop-in örneğidir. `LAYA_GOOSE_PORT` T1, `LAYA_T2_PORT` T2, `LAYA_ASR_THREADS` ve `LAYA_FW_PYTHON` duyma yolunu ayarlar. Hazır T2 sunucusunun görsel/mmproj ayarları değiştirilmez; koordinatör metin/araç kullanır, ekran algılama T3'te kalır. Home `profile="hibrit"` varsayılanı OCR → Qwen3.5-0.8B LoRA → Vev INT8 hakem yoludur; kullanıcı açıkça başka profil seçtiyse bu seçim korunur.

Her komut `~/.local/share/laya/izler/YYYY-MM-DD.jsonl` altına metin, kademe, plan/araç, sonuç kodu ve süre bırakır. Dizin 0700, dosya 0600; e-posta, parola/token ve mail gövdesi gibi alanlar maskelenir, metinler 512 karaktere kesilir. Ham araç/ekran/pano çıktısı kaydedilmez. `phase=plan` yürütme başarısı değildir; `receipt` istemcinin doğrulanmış makbuz biçimini, `tool` Goose araç dönüş kodunu kaydeder. Kayıtlar dışarı gönderilmez. `LAYA_TRACE_DIR` test/yerel konum değişikliği içindir. Disk hatası komutu durdurmaz; maskeleme bütün serbest metindeki sırları tanıyacağının garantisi değildir. Günlük gün bazında döner; wakeadapt değişikliği ses ve JSONL dosyalarını birlikte 30 gün / 1 GB sınırında en eskiden başlayarak temizler.

Canlı kaynak bu çalışma alanının yazma kapsamı dışındadır. `live-router.patch`, canlı dizinin görev başındaki içeriğine karşı üretildi; çalışan servis değiştirilmedi. Uygulama konumu `~/yerel-ajan/asistan`, strip seviyesi `-p1`:

```sh
patch --dry-run -d ~/yerel-ajan/asistan -p1 < integrations/laya/live-router.patch
patch -d ~/yerel-ajan/asistan -p1 < integrations/laya/live-router.patch
```

Home tarafındaki karşılıklar `image/mkosi.extra/usr/lib/corridor/{home_agent,home_assistant,home_eller,home_voice}.py` içindedir; imaj/laptop kurulumu yapılmadı. Canlı kaynak görevden sonra değiştiyse yamayı önce tekrar kontrol edin. Varsayılan CT2 yolunu kullanmak için serviste varsa eski `--whisper ...ggml-small.bin` argümanı da kaldırılmalı/değiştirilmelidir; açık GGML tercihi korunur.

Sessiz CPU kıyası ve soketsiz testler:

```sh
CUDA_VISIBLE_DEVICES='' ~/.venvs/fw/bin/python -B integrations/laya/bench_router_asr.py ~/yerel-ajan/asistan/npu/ornek.wav
CUDA_VISIBLE_DEVICES='' LAYA_TRACE_DIR=/tmp/laya-test-traces PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=integrations/laya ~/.venvs/fw/bin/python -m unittest integrations.laya.test_router_stream integrations.laya.test_goose.Protocol integrations.laya.test_asistan.Cekirdek integrations.laya.test_asistan.OturumTest
PYTHONDONTWRITEBYTECODE=1 python3 image/test-goose-cpu-prompt.py
PYTHONDONTWRITEBYTECODE=1 python3 image/test-home-agent.py
```


Home artık son `/ask` isteğinde ayrı `desktop="ultra"|"windows"|"zorin"` alanı gönderir.
`context` mevcut tek hedef tamamlama sözlüğü olarak kalır; alanı göndermeyen eski
istemciler `ultra` davranışını kullanır. Odaktaki Sway penceresinin `corridor-windows`
/ `corridor-zorin` kimliği ve çalışma alanı esas alınır; Sway okunamıyorsa yalnız
güncel `/run/corridor-display/status.json` foreground bilgisi kullanılır.
Konuk uygulama/site/mail/terminal istekleri T3 `ekran_gorevi` hattındadır; hem yerel
hem sunucu kataloğu host uygulama/URL/terminal araçlarını çıkarır. Hands v2 ekran
hattı yoksa işlem reddedilir. Ses, parlaklık ve kapı araçları host üzerinde kalır.
Sesli sonucun eski host planı konukta doğrudan uygulanmaz; yeni odakla `/ask` açılır.

Canlı masaüstü değişiklikleri [live-desktop.patch](live-desktop.patch) içindedir;
canlı kaynağın bu görevdeki içeriğine karşı üretildi ve `/tmp` kopyasına uygulanarak
doğrulandı. Canlı servis değiştirilmedi. Uygulama konumu yine `~/yerel-ajan/asistan`,
strip seviyesi `-p1`; önce `patch --dry-run` ile kontrol edin. Home dosyaları ve
`corridord` da birlikte güncellenmelidir: kapı başlatma `corridor-start`, hazır
kapıya geçiş `corridor-show` tick'i kullanır (`corridor-open` uyumluluğu sürer).
Tek adımlı kapı başlatma/geçiş planı ek onay istemez. Başlatma tick'i kapıyı arka
planda başlatır; hazır olunca geçiş komutu verilir.

Masaüstü testleri: `python3 image/test-desktop-context.py` ve
`PYTHONPATH=integrations/laya python3 -m unittest integrations.laya.test_desktop`.
Gerçek konuk/görsel model denenmedi. Odak istek başında örneklenir; görev sırasında
masaüstü değiştirmek görsel hedefi etkileyebilir. Sway ve durum dosyası birlikte
okunamazsa mevcut Home varsayımı (`ultra`) kullanılır.


> Sesle eğitilen uyanma modeli (`modeller/ses/ek.onnx`) ve kayıt etiketleri (`wake-user/`) depoda yoktur; `asistan/ses_egit.py` ile kendi modelini üretebilirsin.

Kullanıcı sesine uyarlama ve sesli günlük paketi:
`apply-wakeadapt.py --check` canlı kaynağa yalnız kuru kontrol yapar;
`python3 apply-wakeadapt.py` kaynak yamasını ve yerel ONNX adayını uygular,
`modeller/ses/ek.onnx.before-user` yedeğini ilk kurulumda korur. Servis yeniden başlatılmaz.
Canlı yama bu görevdeki mevcut canlı kaynağa karşıdır; eski router/desktop yamalarıyla
körlemesine üst üste uygulanmamalıdır. Önce kuru kontrol yapılmalıdır.

Ses kaydı varsayılan olarak açıktır: 16 kHz mono s16le WAV,
`~/.local/share/laya/izler/ses/YYYY-MM-DD/`, dizin 0700 / dosya 0600.
`LAYA_TRACE_AUDIO=0` ses dosyalarını, `LAYA_WAKE_AUDIT=0` uyanış öncesi/bekleme
ASR analizini kapatır; mikrofonun açık/kapalı tercihini değiştirmez.
Ses dosyaları hamdır; metindeki gizli bilgi maskelemesi sese uygulanamaz.
`python -m asistan.izler ozet` anlaşılmayanları, kullanıcı tarafından yanlış
anlaşıldı işaretlenenleri, kaçan uyanışları, kuyruk kayıplarını ve kademeleri gösterir.
`python -m asistan.izler degerlendir ID yanlis` veya `dogru` yerel değerlendirme ekler.
“Anlaşıldı” plan/sonuçtan türetilir; niyetin doğru anlaşıldığının garantisi değildir.
Makbuzdaki `istek_id` planın `sonuc.istek_id` alanıyla eşleşir; ses plan satırındadır.

Uyanış öncesinde enerjili konuşma 8 saniyelik parçalarla incelenir. İki elemanlık
kuyruk dolarsa en eski parça düşer ve `gap/audit_queue_full` yazılır.
ASR tek CPU işçisini komutlarla paylaşır; çalışmaya başlamış bir inceleme komutu
geciktirebilir. Akış kapandığında tamamlanmamış cümlelerin kaydı garanti değildir.
Bu inceleme bir eylem başlatmaz; metinde Jarvis/Carvis varsa yalnız `missed_wake`
kaydı bırakır. Uyanışla başlayan komut klibine iki saniyeye kadar önceki ses de
bağlanır. Sadece uyanıp komut alamayan oturumlar boş/timeout olarak sesle kaydedilir.
