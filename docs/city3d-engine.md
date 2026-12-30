# 3D CITY ENGINE — yerel model alıcısı

Bu bileşen DATA katalog taramasından bağımsızdır. Değişmez 3B geometri modelini
doğrulanmış ZIP olarak alır ve yerel THERMALIS terminalinde görüntüler.
Risk Engine veya analiz sonuçları bu model teslimatıyla üretilmiş sayılmaz.

## Özel bulut sözleşmesi

Ayrı ad alanı: models/CITY3D_VIEWER/<CITY>/<RELEASE>/ (DATA releases/ dizini değildir).
Her sürümde model.zip, MANIFEST.json ve en son yazılan release.json bulunur.
Commit işareti şeması thermalis.city3d.release.v1; alanlar release, object_key,
archive_bytes, archive_sha256, manifest_key, manifest_sha256, asset_count, entrypoint,
runtime, access_class=RESTRICTED, readback_verified=true, verified_at_utc.
Anahtarlar yalnız aynı sürüm önekindeki model.zip ve MANIFEST.json olabilir.
Kimlik bilgileri mevcut CloudSettings/keyring profilinden okunur; uygulama anahtarı
tarayıcıya göndermez. Üretim deposu yapılandırmasında kullanılan publisher rolüyle
yalnız okuma çağrıları yapılır; gerçek kova yetkisi makinenin operatörüne bağlıdır.

## Kurulum

Önce terminalin mevcut R2 uç noktası, kova ve OS kimlik deposu profili yapılandırılır.
Belirli sürüm kullanıcı tarafından seçilir; otomatik "latest" veya DATA taraması yoktur.

    pixi run city3d pull --city <CITY> --release <RELEASE>

Alternatif olarak yetkili yerel ZIP teslimi:

    pixi run city3d import --city <CITY> --release <RELEASE> --archive <ZIP> --manifest <MANIFEST> --archive-sha256 <SHA> --manifest-sha256 <SHA>

Her iki yol da değişmez manifest kimliğini, arşiv SHA-256 ve boyutunu, her üyenin
yolunu ve SHA-256'sını, fiziksel yerel geri okumayı doğrular. Geçersiz/ek üyeler,
ZIP traversal, symlink, Windows ayrıştırma ve büyük arşiv sınırları reddedilir.
Geçici klasörde kurulum tamamlandıktan sonra aynı disk üzerinde yeni sürüm
klasörüne taşınır. Var olan sürüm değiştirilmez. Aynı kimlik yeniden istenirse
yerel varlıkların tamamı yeniden doğrulanır. Kaynak ZIP değişmez.

Yerel konum: ayarlardaki veri kökü / city3d/models/<CITY>/<RELEASE>/payload.
Manifest ve doğrulama makbuzu payload dışında kalır. Bunlar DATA FileGDB kayıtları değildir.

## Terminal

Normal pixi run start ile açılan yetkili arayüz oturumunda 3D CITY ENGINE (/city3d)
kurulu modelleri gösterir; birden çok sürüm varsa kullanıcı seçer. Kurulumdan sonra
Refresh / Model listesini yenile. Modelin şehri ve sürümü gösterilir, aktif proje
ile bir bilimsel ilişki varsayılmaz. Doğrulanmış model yoksa dürüst boş ekran.
Yerel bileşen belirteci veya mevcut HttpOnly arayüz oturumu olmadan model envanteri
ve fiziksel varlıklar reddedilir. /api/city3d/v1/models ve
/api/city3d/v1/viewer/<CITY>/<RELEASE>/<asset> yalnız yerel sunucuda çalışır.
Sadece manifestte bulunan varlık sunulabilir; ZIP, kimlik bilgileri, makbuz ve ham
coğrafi veriler HTTP ile paylaşılmaz. Öğeler aynı kök altında bağıl olarak yüklenir;
internet bağlantısı olmayan makinede doğrulanmış kurulu model kullanılabilir.
