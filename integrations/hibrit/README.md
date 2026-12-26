# CPU hibrit ekran profili

Rust ve Home varsayılanı `profile="hibrit"`. Rust JSON sözleşmesi `profil` takma
adını da kabul eder. Varsayılan loopback uç `http://127.0.0.1:8019/v1`;
açık provider URL ayarı varsa önceliğini korur. Kurulu kullanıcı yapılandırmaları
kendiliğinden değiştirilmez; `assistant.toml.example` seçimi gösterir.

1. Çift Tesseract OCR, tam ve tekil basit metin hedefini eşler.
2. Qwen3.5-0.8B + CPU LoRA tek forward ile seçenek sembollerinin logitlerini okur.
   Eşik 0.98, ilk iki seçenek farkı 0.90. Bu eşikler kalibre edilmiş güvenlik
   garantisi değildir; eksik/geçersiz dağılım ve model hatası görsele yükseltilir.
3. Vev görüntü hakemi; OCR metni olmayan kontroller için piksel renk bileşenlerinden
   bölge adayları da alır. Bunlar tam bir ikon algılayıcı değildir. Uygun aday
   üretilemiyorsa `say` ile kaçınabilir. Tamamlama ve yokluk görsel hakeme gider.

Hiçbir model servisinde eylem uygulaması yoktur. Tek click/say/done Rust'a döner;
piksel sınırları, oturum/işlem onayı, execute=false, act/observe ve gerçek işlem
makbuzu Rust'ta kalır. Yeni ekranlar arasında KV veya yanıt önbelleği paylaşılmaz.

Servis şablonu `../vev/corridor-vev-cpu.service`, env örneği yanındadır.
Ölçülen varsayılan 16 iş parçacığı, Vev INT8/65536 piksel/kısa seçenekler/tek okuma,
küçük model FP32 + LoRA kullanır. Model yükleme dinleme başlamadan tamamlanır; ilk model yükleme gecikmesi mikro-kıyas
süresine dahil değildir ve raporda ayrı verilir. Sunucu seri istek işler.
Hiçbir şablon bu görevde kurulmadı veya başlatılmadı.

Eğitim (yalnız sentetik train/dev; benchmark içe aktarılmaz):

```bash
/home/kullanici/yerel-ajan/strands-venv/bin/python image/train-hybrid-decision.py --output /tmp/cx-vev/hybrid-lora --threads 16
```

246 train, 74 ayrı dev kaydı; tüm 320 kaydı eğitime karıştırmaz. Model CPU FP32,
PEFT LoRA rank=4, alpha=8, bir epoch. Eğitim çıktısı /tmp altında, servis için aynı hashli kopya git tarafından yok sayılan
`.freefall-test/hibrit-20261218-lora/` altındadır. PrivateTmp=true servisi /tmp
çıktısını göremeyeceğinden env örneği bu çalışma kopyasını kullanır. Kalıcı kurulum
öncesi adaptörü yerel kalıcı dizine taşıyın, env'deki SMALL_ADAPTER yolunu güncelleyin.

Tekrarlı ekran ölçümü:

```bash
/home/kullanici/yerel-ajan/strands-venv/bin/python image/bench-hybrid.py --adapter /tmp/cx-vev/hybrid-lora --threads 16 --visual-int8 --visual-compact --single-read --max-pixels 65536 --repeats 3 --output /tmp/cx-vev/hybrid-repeat.json
```

Vev hız varyantı `--visual-int8 --visual-compact --single-read --max-pixels 65536`;
bu, checkpoint'in çift okuma düzeninden ayrılır; açık hedef ile ilgisiz OCR
seçeneklerinin elenmesiyle birlikte kullanılır. Tüm ekran
akışına uygulanacaksa sonuç raporundaki doğruluk ve p95 birlikte değerlendirilir.

Küçük koordinatör şablonu **deneyseldir**: `corridor-small-coordinator-cpu.service`
8021 portunu kullanır. Q4 pilotu araç seçimi hataları verdiği için 8020'deki mevcut
4B CPU şablonunun yerine geçirilmedi. Gerçek Goose HTTP/GTK zinciri bu sandbox'ta
çalıştırılamaz; `/tmp/cx-vev/ISTEK.md` Claude doğrulamasını listeler.

8018/8020 CPU llama.cpp şablonlarında açık `--device none`, sıfır katman offload
ve işlem offload yasağı vardır. 8019 Python yolu bütün parametreleri CPU'ya yükler.
Servis/env şablonlarından eski 18796/18797 ve CUDA göndermeleri kaldırıldı.

Deneysel Goose CPU istemi `LAYA_GOOSE_COMPACT=1` ile açılır; kısa araç sözleşmesi,
256 token sınırı ve thinking kapalı istek kullanır. Ayrı test instance drop-in
örneği `laya-asistan-small-coordinator.conf`; bu ayar çalışan servislere uygulanmadı.
