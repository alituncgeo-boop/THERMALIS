# HEAT CP04 — MODIS Gündüz / Gece: bilimsel kapanış dosyası

**Durum: `REVIEW_PENDING` · `science_accepted = false`.** Sahibin (Ali) bilimsel kabulü yoktur. Kabul defterine,
DATA kataloğuna ve üretim yayınına girmez; CP05 veya sonraki bir analiz için kabul edilmiş girdi değildir.

## Kapsam

Bölgesel yüzey sıcaklığı bağlamı. Mahalle/bina derecelendirmesi, günlük sıcaklık farkı, eğilim veya risk **üretilmez**.

## Paket

Analiz kökünde `_reports/CP04_D05_COMMON_20261222/`:

- `modis-v1.0.0-review/`: 24 GeoTIFF (2 platform × 3 faz × 4 profil), `manifest.json`, `coverage.json`,
  `composite-references.json`, `modis_quality.parquet`, `unit_weights.parquet`, `unit_modis.parquet`
  (6.108 satır; 3.671 satır destek yetersizliğinden null).
- `CP04_SCE_REVIEW_1.zip`: paftalar (TR/EN) ve idari kapsam panelleri.
- `CP04-review-evidence.json`: 35 dosyanın SHA-256 kaydı.

## Yöntem (K04, geçici)

| Konu | Kural |
|---|---|
| Girdi | HD04: MOD11A2.061 (Terra), MYD11A2.061 (Aqua); platformlar ayrı |
| Dönem | 2013–2026; haziran–ağustos içine tam giren 11 adet 8 günlük bileşim |
| Izgara | Özgün sinüzoidal, ≈ 926,63 m; yeniden örnekleme ve boşluk doldurma yok; kaynak datum adı vermiyor |
| Kalite | Ana: zorunlu QA 00; 01 ayrı duyarlılık; alan, geçerli maske ve veri kalitesi < 2 koşulu |
| Ölçek | DN × 0,02 − 273,15 (°C); DN 0 dolgu |
| Destek | yaz: ≥ 6/11 pencere; dönem: ≥ 10/14 yaz (sezgisel) |
| Toplulaştırma | yaz içi medyan → yazların medyanı; yazlar arası IQR |
| Gündüz − gece | aynı platform, hücre, pencere eşlenik farkı; sonra toplulaştırma (K) |

Birleşik kalite ve hata ≤ 2 K profilleri yalnız tanısaldır. Yöntem, `claude-method.json` kaydındaki delege
metodoloji incelemesine ve sahibin 2026-12-22 tarihli `OWNER-CP04-23.txt` talimatına dayanır.

## Doğrulama (2026-12-29)

Kayıtlar: `_reports/20261229_CP04_CLOSURE/`.

- **DN geçerli aralığı** (0 = dolgu, geçerli 7500–65535): paketteki 716 LST girdisinin tamamı (616 tam yaz, 100 sınır)
  SHA-256 ile doğrulandı ve okundu. Sıfır olmayan 4.562.009 pikselde en küçük 13486, en büyük 16027;
  7500 altı **0**. Düzeltme gerekmedi; çıktılar yeniden üretilmedi.
- **Paket bütünlüğü:** 35/35 SHA-256 eşleşti.

## Sınırlamalar

1. Sahibin bilimsel kabulü yok.
2. 6/11 ve 10/14 eşikleri belirsizliğe karşı doğrulanmadı.
3. Destek bulut, kalite bayrağı ve yüzey türüne göre seçicidir; desteksiz alan null kalır.
4. Terra ve Aqua örnekleme ve geçiş saati bakımından farklıdır.
5. Medyanların medyanı yaz içi ve yıllar arası değişkenliği gizler.
6. Mahalle/bina, günlük, eğilim, hava sıcaklığı veya risk çıkarımı yapılamaz.
7. İdari kesişimler yalnız kaba bağlamdır; temsil veya yalnız-kara iddiası yoktur.
8. Kaynak kalite durumu `QA_CONDITIONAL`.

## Açık bilimsel karar (sahip)

K04 eşiklerinin ve ana kalite profilinin (QA 00, 6/11, 10/14) **bu kısıtlarla, bölgesel bağlam ürünü olarak
kabul edilip edilmeyeceği**. Kabul edilirse: kabul defteri kaydı, sürümlü özel R2 arşivi (manifest + SHA-256 +
geri okuma) ve DATA ilişkisi ayrı, küçük bir iş paketidir.

## Arayüz

HEAT → CP04: `GET /api/analysis/v1/heat/istanbul/cp04-review` (yerel doğrulama kanalı zorunlu). Liste hiçbir raster
veya görsel okumaz; `…/sheet/{id}` ve `…/file/{id}` yalnız seçilen tek üyeyi SHA doğrulamasıyla verir.

CP01–CP03 yayın arşivi görünümü: `…/heat/istanbul/release/{CP}` (liste: `payload/` + `records/`), `…/figure/{id}`,
`…/figure/{id}/spec`, `…/item/{id}` (seçilen öğe önizlemesi), `…/item/{id}/file` (isteğe bağlı yerel indirme).
