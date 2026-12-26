# Ajan küresi ve Laya

Home üstündeki küreye tıklayın veya **Ctrl+K** ile kartı açın. Türkçe komutu yazıp **Enter** tuşuna basın. Model ev-sunucu üzerinde CPU’da çalışır. Kart yalnız kuru deneme sunar. Örneğin “Firefox’u aç” komutu tanınırsa uygulama açma planını görürsünüz. Uygulama çalışmaz.

## Bağlantı

Bağlantı varsayılan olarak kapalıdır. Yapılandırma yoksa kart “Asistan yapılandırılmadı” der. Panel açılırken önce `$XDG_CONFIG_HOME/corridor/assistant.toml` (normalde `~/.config/corridor/assistant.toml`), bu dosya yoksa `/etc/corridor/assistant.toml` okunur. Corridor’un kalıcı kiosk ev dizinini tercih edin. Sistem dizini köke özel olabilir ve kök dosya sistemindeki değişiklikler yeniden başlatmada kaybolabilir.

1. ev-sunucu üzerinde asistanın `RAPOR4.md` dosyasındaki kurulumla bir token üretin. Daemon’u `--daemon --tcp IP:8766 --token-file DOSYA` ile yapılandırın. Yalnız belirtilen yerel IP dinlenir.
2. Token dosyasını güvenli bir kanaldan kiosk hesabına aktarın. `$XDG_STATE_HOME/corridor/assistant.token` (normalde `~/.local/state/corridor/assistant.token`) kiosk kullanıcısına ait, 0600 izinli normal dosya olmalı. Dizin için 0700 kullanın. Tokenı imaja, tercihlere veya TOML içine yazmayın.
3. `/usr/share/corridor/assistant.example.toml` örneğini kullanıcı yapılandırmasına kopyalayın. `host` alanına sunucunun erişilebilir LAN veya Tailscale adresini yazın. Port sunucuyla aynı olmalı. Gerekirse `token_file` ile tam dosya yolunu verin. Paneli yeniden açın.

```toml
enabled = true
host = "ev-sunucu"
port = 8766
```

**TCP katmanında TLS yoktur.** Token ve komutlar düz metin olarak taşınır. Tailscale veya yalnız güvendiğiniz, erişimi kısıtlı yerel ağı kullanın. İnternete port açmayın. Paylaşılan token istemciyi doğrular. Sunucu kimliğini uygulama katmanında doğrulamaz.

## Kart davranışı

| Durum | Kullanım |
| --- | --- |
| `idle` | En çok 500 karakterlik komut yazın. |
| `thinking` | Yanıt beklenir. İkinci gönderim engellenir. |
| `unsure` | Sunulan en fazla üç araçtan birini düğme veya 1–3 tuşlarıyla seçin. “Yeniden yaz” ile hedefi açıklayın. |
| `confirm` | Planın adımlarını ve hedeflerini kontrol edin. Varsayılan odak “Vazgeç” üzerindedir. “Önizle” yalnız saklanan planı gösterir. |
| `done` | Kuru deneme sonucunu okuyun. |
| `rejected` | Ret veya iptal nedenini okuyun. |
| `offline` | Bağlantı, token, model veya yanıt hatası gösterilir. Yalnız sağlık kontrolü 1, 2, 4, 8, 16, 32, ardından 60 saniye arayla yinelenir. |

**Esc** komut alanını temizler, seçimi iptal eder, onaya olumsuz yanıt verir veya kartı kapatır. Devam eden isteği geri almaz. Son 20 komut ve yanıt panel belleğinde tutulur. **Settings → Ajan** üzerinden geçmişi temizleyebilir ve küreyi gizleyebilirsiniz. Eski HTTP adresi panel bağlantısını belirlemez.

## İletişim ve test

Her TCP bağlantısında UTF-8 JSON biçiminde, LF dahil en çok 8192 baytlık tek istek ve `token` alanı gerekir. `health` hazır olduğunda `ok=true`, `status=idle` ve `dry_run=true` döndürür. `ask` isteği `text` ve `source=typed` taşır. İlk yanıt `thinking`, ikinci yanıt karardır. `choose` yalnız `id` ve sunulan `tool`, `confirm` yalnız `id` ve mantıksal `approve` gönderir. Kart son yanıtta `dry_run=true` arar. Yanıt sınırı satır başına 64 KiB, toplam bekleme süresi 20 saniyedir.

```sh
cd image
for test in test-home-*.py; do python3 -B "$test" || exit 1; done
python3 -B mkosi.extra/usr/lib/corridor/home-panel --self-test
```

`test-home-agent.py` geçici bir loopback TCP sunucusuyla kartı sınar. Eski HTTP testleri için `ajan-mock-server.py` korunmuştur. Küre bu sunucuya bağlanmaz.

## İsteğe bağlı Jarvis

Sunucuda ayrıca `--ses` gerekir. Ses için `host` alanına ev-sunucu'nun sayısal LAN veya Tailscale IP'sini yazın. Mikrofon her açılışta kapalıdır. Home kartında **Mikrofon kapalı · Aç** seçildiğinde sunucu kabulünden sonra `parecord` başlar. Dinleme açıkken “Jarvis” öncesi dahil tüm mikrofon sesi sunucuya gider. Tailscale veya izole LAN kullanın. Her iki uç da ses verisini yalnız bellekte tutar.

- Üst kürede boş halka kapalı, sarı nokta bağlantı bekliyor, yeşil nokta dinleme açık demektir. Kart açıkken düğme durumu yazar.
- “Jarvis” deyip **Dinliyorum** durumunu bekleyin. Komutu söyleyin, ardından kısa süre susun. Uzun cümlede görülen ilk metin geçici olabilir. Tek başına “dur” komutu iptal eder.
- Akışı kesmek için Home odağındayken **F8** veya karttaki **Kapat** düğmesini kullanın. Sesli komut sırasında **Esc** de akışı keser. Kartı kapatmak tek başına mikrofonu kapatmaz. Ajanı gizlemek, panel penceresini gizlemek ve seçim veya onay aşamasına geçmek akışı durdurur.
- Ağ koparsa yakalama durur. Dinleme isteği sürüyorsa sunucuya yeniden bağlanınca yeni yakalama başlar. Eski komut yeniden gönderilmez. İstemci yalnız Python standart kütüphanesini ve kullanıcı oturumundaki PipeWire/PulseAudio kaynağını kullanır. Ayrıntılar sunucu projesindeki RAPOR3.md ve ARAYUZ.md dosyalarındadır.
