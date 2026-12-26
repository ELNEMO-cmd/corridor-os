# CPU hibrit / Vev ekran karar adaptörü

Güncel varsayılan `profile="hibrit"`: [kurulum ve eğitim kılavuzu](../hibrit/README.md).
Aşağıdaki Vev tek model
sözleşmesi `--profile vev` ile de kullanılabilir; servis şablonu hibriti seçer.

Model indirmez; GPU görünürlüğünü kapatır. Ekran görüntüsü + kullanıcı görevi + son
Rust işlem gözlemini upstream Vev `engine.run(state, questions)` sözleşmesine taşır.
Tesseract sparse-line adayları `choice` kriterleridir. Yalnız click/say/done üretilir;
terminal eylemleri Rust'ın ayrı, onaylı terminal yolunda kalır. OCR kutuları piksel
koordinatlarıdır. Rust yeniden ayrıştırır, ekran sınırlarını ve act/observe kipini
kontrol eder; mevcut onay, uygulama, yeniden gözlem ve işlem kayıt akışı sürer.
`act` ve işlem makbuzu yokken `done` seçenek değildir. `observe` tıklama sunmaz.

Şablonu sistemd **kullanıcı** servisi olarak kullanın; otomatik kurulum yapılmadı.
`vev-cpu.env.example` dosyasını `~/.config/corridor/vev-cpu.env` olarak uyarlayın.
Servis `127.0.0.1:8019` üzerinde `/v1/screen-decision` sunar; bu ekran adaptörü
upstream `/v1/systemone` HTTP sunucusu değildir. İçeride aynı SystemOne choice
sözleşmesi çağrılır. Güncel Rust ayarları: `profile="hibrit"`,
`provider="openai-compatible:hibrit-cpu"`; Rust ortamı:
`FREEFALL_OPENAI_COMPATIBLE_BASE_URL=http://127.0.0.1:8019/v1`.

Servis 16 iş parçacığı kullanır; Nice=5 diğer işleri önceler. İstekler seri işlenir.
Güncel hibrit servisinde küçük model FP32 LoRA, Vev INT8/65536 piksel/kısa seçenekler/tek okuma
seçilidir. Tek model CLI'nin bayraksız Vev varsayılanı FP32 ve 147456 pikseldir.
`--int8`, `--single-read`, `--visual-compact` ve `--max-pixels` ayrıca ölçülebilir. BF16/AMX olmayan bu makinede
FP32 kullanılır. Transformers 5.27 için `decision_runtime.py`, upstream görüntü
satır kodlayıcısını kullanır; model ağırlıkları veya bidirectional maskesi değişmez.

Model lisansları: Vev ve ReadPoint CC BY-NC 4.0; Qwen tabanının lisansı tek başına
adapter/son ağırlık kullanım iznini belirlemez. Vev kaynak kodu Apache-2.0, Grad MIT.

Eğitim: `python3 image/make-decision-training.py --output integrations/vev/training`.
320 sentetik kayıt, grup ayrımlı 246 train/74 dev. Üretici bench kodunu veya
fikstürlerini okumaz. 11 görsel vaka yalnız değerlendirmede kullanılır. Yerel Grad
0.5.2 küçük Qwen tabanını DecisionModelRecipe için desteklemiyor; destek sağlanana
kadar bu verilerle Grad eğitimi tamamlandı denemez. Bunun yerine
`image/train-hybrid-decision.py` ile transformers+peft CPU LoRA eğitimi gerçekten
tamamlandı: 246 train, ayrı dev 74/74. Adaptörün servis kopyası git tarafından
yok sayılan `.freefall-test/hibrit-20261218-lora/` altındadır.

## Güncel hibrit varsayılan

`profile="hibrit"` ve CPU LoRA yolu eklendi. Kurulum, eğitim ve yeni portlar için
[hibrit kılavuzu](../hibrit/README.md) esas alınmalıdır.
Yukarıdaki Vev tek model/Grad engeli açıklamaları önceki deneyin durumudur.
