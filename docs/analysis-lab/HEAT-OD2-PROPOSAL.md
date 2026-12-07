# HEAT OD-2 — Çözüm önerisi v1 (sahip onayı bekliyor)

Durum: **PROPOSED_FOR_OWNER_APPROVAL**. Kabul edilmiş CP00 kapanışı ve
`src/thermalis/analysis/heat/resources/owner_decisions/istanbul.json` bu öneriyle **değişmez**.
Onay gelirse karar dosyasında yeni bir OD-2 sürümü olarak kaydedilir.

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
