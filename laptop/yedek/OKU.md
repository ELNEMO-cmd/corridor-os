# Yedek
Her gün bir kez, Zorin açıkken ev-sunucu'da `~/corridor-yedek/` içine gider; son 14 yedek kalır. Sunucu açıp her dosyayı ve depoyu doğrulamadan yedek sayılmaz.
- Şimdi al: `python3 yedek.py simdi` · Ne durumda: `python3 yedek.py durum`
- İçinde yok: anahtarlar, parolalar, asistanın konuşmaları, büyük dosyalar (disk imajı, modeller).
- Geri yükleme: sunucudaki son `.tar.gz` dosyasını al, `tar xzf`; her depo için `git clone depolar/ADI.bundle ADI`, varsa `git -C ADI apply ../depolar/ADI.diff`; `ev/` altındakiler ev dizinine kopyalanır.
  Kurulum kopyaları (home-lib, dock) da `ev/` içindedir. Anahtarları kullanıcı yeniden koyar.
