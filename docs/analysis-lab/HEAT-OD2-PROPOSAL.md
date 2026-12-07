# HEAT OD-2 — Çözüm önerisi v1 (karara bağlandı: OD-2 v2)

Durum: **SUPERSEDED_BY_OWNER_DECISION**. Sahip 2026-12-07'de OD-2'yi **v2 `ACCEPTED_FIT_FOR_PURPOSE`** olarak
kabul etti; kayıt `src/thermalis/analysis/heat/resources/owner_decisions/istanbul.json` içindedir (`decisions.OD-2`,
`supersedes` alanında v1 `UNRESOLVED` aynen korunur; CP00 kapanış kaydı `cp00_acceptance` değişmez). Aşağıdaki öneri
tarihsel kayıttır. Kabul önerden şu noktalarda **daha dardır**:

- Yetkili kullanım yalnız **kent ölçeği Landsat termal haritalama**dır. İlçe istatistiği sınır duyarlılığı doğrulaması,
  mahalle / kıyı / piksel düzeyi kullanımlar ayrı değerlendirme ister (öneride "uygun" sayılmıştı).
- "≤ 3 m" kanıtlanmış en büyük hata olarak kullanılmaz; karar belirsizlik bileşenlerini ayrı ayrı kaydeder
  (`accuracy_statement`).
- Ulusal çerçeve tanımı (BKG CRS-EU: TUREF, 2005.0 epokunda ITRF96 ile çakışık) ile belediye verisinin **belgelenmemiş**
  gerçekleştirimi/epoku ayrıdır; epok beyanı açık bir kaynak gereksinimidir, engel değildir. HGK yönetmelik PDF'i
  alınmış ancak metni çıkarılamadığı için bağımsız okunmuş sayılmaz.
- TM30 tanımı EPSG:5254 kullanım alanının 0,544° batısına uzanır; alan boyunca sayısal uygunluk doğrulandı (nokta
  ölçeği ≤ 357 ppm, alan ≤ 715 ppm, gidiş-dönüş 1,9e-9 m).
- `released_families` boştur: hiçbir çapraz-CRS aile otomatik yükseltilmez (kapı kuralı `acceptance.py`).
- Kadastro ve ölçme işleri kapsam dışıdır.

Kanıt ve tam karar raporu yalnız veri kökünde durur:
`HEAT/istanbul/CP01/gate1/cp01-20261207T063837Z-62b450/correction/`
(`OD2_KAPSAM_KARAR_RAPORU.md`, `od2/*.json`, `od2/scripts/`).

## Öneri

| Konu | İçerik |
| --- | --- |
| Önerilen statü | `ACCEPTED_FIT_FOR_PURPOSE` |
| İşlem | Ters TM30 (lon0 30, k 1, FE 500000, GRS80) → TUREF (EPSG:5252) yorumu → EPSG:5261 `TUREF to WGS 84 (1)` (0/0/0, beyan doğruluğu 1 m) → UTM 35N |
| CRS etiketi | Kaynak CRS yeniden etiketlenmez (Define Projection yok). Eksen sırası doğu-kuzey (OAMS_TRADITIONAL_GIS_ORDER). |
| CP00 ballpark ile fark | 0,000 m (4.244 sınır köşesi). Sonuç değişmez; yalnız kanıt statüsü değişir. |
| Kaynak CRS | ESRI WKT `ITRF_96_UTM_Zone_35N`. Parametreleri EPSG:5254 ile özdeş (adı UTM olsa da TM30). Epok ve gerçekleştirim yok. EPSG v13.102 TUREF için epok vermiyor. |
| Datum üst sınırı (≤ 3 m) | EPSG beyanı 1 m; çerçeve 0,02 m; levha hareketi en çok 0,81 m (ITRF2020 Avrasya modeli, 2,7 cm/yıl, 1997→2026); WGS 84 küme doğruluğu 2 m |
| Bağımsız sınama | İdari kıyı çizgisi ile 12 pilot sahnenin Landsat su biti karşılaştırması. En iyi uyum sıfır kaymanın bir adımı içinde (7,5 m adım); kaba kayma yok. Jeodezik doğruluk kanıtı değildir. |
| Uygun kullanımlar | Kent ölçeği harita, ilçe ve mahalle istatistiği. Mahallede sınırlayıcı etken ≈100 m termal destektir, OD-2 değil. Piksel bindirmede datum payı ≤ 3 m, 30 m hücrenin çok altında. |
| Kapsam dışı | Kadastro, metre altı iş, düşey datum |
| Statüyü yükseltecek kanıt | İBB/DATA'dan TM30 verisinin çerçeve gerçekleştirimi ve epoku üzerine yazılı beyan; isteğe bağlı olarak en az 5 çift sistemli kontrol noktası |

## Kapsam sonucu (aynı turdan)

Hiç görülmeyen 1.580,6 km² ızgara alanının yalnız **1,62 km²**'si idari İstanbul içinde:
- Silivri batı ucu;
- Tuzla güney ucu ve adacıkları;
- Adalar'da bir adacık.

WRS-2 180/032'de 81 eşleşen sahnenin hepsi aynı geçişte (+23,9 s), T1 ve aynı kafeste. Tamamının edinilmesi önerilmiyor; karar sahibindir.
