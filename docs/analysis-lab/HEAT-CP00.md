# ANALYSIS LAB — HEAT CP00: Scientific Foundation

> Sahibi: ANALYSIS LAB oturumu. Yöntem: *THERMALIS_HEAT_MASTER_SCIENTIFIC_METHODOLOGY* (30.11.2026), CP00 bölümü,
> ortak kurallar A–C, Ek B (bağımlılık), Ek C (çıktı sözleşmesi). **Uygulandı; bilimsel sahip onayı BEKLİYOR.**
> CP01–CP23 bilimsel hesapları **uygulanmadı**. Kalıcı bulut yayını **yapılmadı**.

## 1. Amaç ve kapsam

CP00, sonraki 23 checkpoint'in güvenle dayanacağı doğrulanmış temeli kurar: girdi sabitleme, CRS kaydı ve dönüşüm
kanıtı, idari geometri QA'sı ve kararlı mekânsal kimlikler, analiz alanı ve kara/deniz/iç su bölümlemesi, grid kaydı,
CP00–CP23 hazırlık matrisi, bildirimsel bağımlılık modeli ve sonuç kimliği/yeniden üretilebilirlik sözleşmesi.
Ayrı uygulama, veri havuzu, veritabanı, sunucu veya iş akışı motoru yoktur.

## 2. Çalıştırma

```powershell
pixi run start                                  # DATA API (127.0.0.1:8765) çalışıyor olmalı
pixi run analysis heat cp00 run                 # gerçek DATA girdileriyle CP00 (yerel çıktı)
pixi run analysis heat cp00 status              # son yürütme ve kabul özeti
```

- Girdiler YALNIZ `/api/data/v1` üzerinden bulunur/okunur ([../analysis-lab-integration.md](../analysis-lab-integration.md)).
  Kısıtlı veri için yerel bileşen belirteci kullanılır; belirteç çıktıya/günlüğe yazılmaz.
- Çıktı kökü: `<veri kökü>/analysis_lab/HEAT/<şehir>/CP00/runs/<run_id>/` (repoya veri girmez; RESTRICTED türetilmiş
  geometri yerel kalır). Yürütme `.partial-<run_id>` içinde yapılır, yalnız başarıyla bitince yerine konur;
  başarısız yürütme kabul edilmiş sonuç bırakmaz ve `runs_index.json`'a `failed` olarak yazılır.
- Tekrarlanan yürütme yeni, değişmez bir klasör üretir; aynı hesap kimliği `same_computation_as` ile işaretlenir.

## 3. Çıktı sözleşmesi

| Dosya | İçerik |
| --- | --- |
| `project_config.json` | Analiz kimliği, şehir, yöntem referansı, zaman referansları, politikalar (FIXED / PROPOSED / PILOT ayrımı), çalışma CRS önerisi |
| `spatial_reference.gpkg` | İdari analitik birimler (kararlı kimlik, kaynak kimliği, sınır sürümü), alan birleşimi, örtüşmeler, ebeveyn dışı alanlar, `domain_*` kategorileri |
| `grid_registry.json` | Grid tanımları (kimlik = mekânsal tanımın özeti), kafes kanıtı, iç içelik, destek/yeniden örnekleme politikası |
| `input_registry.json` | Sabitlenmiş DATA kimlikleri (`dataset_version`, `content_id`, paket parmak izi), metadata durumu (confirmed/missing/inferred/conflicting), kaynak sınıflandırması |
| `data_readiness.csv` | Checkpoint → sonuç ailesi → girdi satırları: gereklilik türü, girdi durumu, hazırlık, geliştirme/çıktı durumu, engel, eylem |
| `acceptance.json` | Çalıştırılmış kontroller (beklenen/gerçek/PASS-FAIL-SKIPPED/kanıt/tür), Q1–Q4, sahip kararları, hesap parmak izleri |
| `evidence/*.json` | CRS kaydı ve işlemleri, idari QA ve uzlaştırma, alan bölümlemesi, bağımlılık grafiği, sonuç kayıtları |
| `manifest.json` | Her dosyanın boyutu ve SHA-256'sı (çıktı içerik kimliği); `publication_id = null` |

## 4. Uygulanan politikalar

### CRS (CP00-C)
- Kimlik ada göre değil PROJ `CRITERION=EQUIVALENT` ile; kanıtlanmadan EPSG kodu atanmaz. Özgün WKT saklanır; WKT2 ve
  PROJJSON türetilir.
- Dönüştürücü varsayılan olarak ballpark işlemi REDDEDER; izin açıkça verilir ve kaydedilir.
- Gidiş-dönüş yalnız sayısal tutarlılıktır; projeksiyon matematiği PROJ'dan bağımsız GRS80 meridyen yayı (Simpson) ile
  sınanır; datum doğruluğu ancak bağımsız kontrol noktasıyla doğrulanabilir (yok → SKIPPED).
- Öneri (PROPOSED): vektör alan/uzunluk hesapları kaynakların yerel CRS'inde; raster çalışma gridi birincil termal
  kaynağın kafesinde; tek depolama CRS'i yok.

### Geometri (CP00-C/D)
- Kaynak geometri değişmez (özellik düzeyi özetle sınanır); kaynak her okumadan hemen önce yeniden malzemeleştirilir. Kimliksiz ilçe ve reddedilen onarım yürütmeyi kontrollü durdurur (hesaba girmez). Onarım yalnız çalışma kopyasında `MakeValid`; göreli alan
  değişimi eşiği aşan veya alanı tanımsız onarım REDDEDİLİR. Kayıt silinmez; tampon/snap yok.
- FileGDB gerçek yayları (CurvePolygon/MultiSurface) GEOS öncesi AÇIKÇA doğrusallaştırılır (adım PROPOSED 0,25°);
  hata `|A(s)−A(s/2)|` ile tahmin edilip alan bütçesine eklenir; kaynak `Shape_Area` ile bağımsız karşılaştırılır.
  (Bulgu: eğri geometri sessizce düşürülürse birleşim ~555 km² eksik çıkıyordu; ADM-06 değişmezi bunu yakalar.)
- Overlay alanı yalnız alansal kısımdan ölçülür: OGR `GetArea()` kapalı LINESTRING için çevrelenen alanı döndürür
  (yalnız sınırda değen poligonlar sahte örtüşme verir).
- Sayım kuralı: kaynak CRS'te düzlemsel kesişim alanı > 1 m². Şehir toplamı union ile; birim toplamları kimliği korur;
  belirsiz örtüşme alanı keyfî atanmaz.
- Kararlı kimlik: `<şehir>:<birim türü>:<kimlik alanı>:<değer>`; kimliği NULL özel alanlar
  `<şehir>:special_area:<kalıcı kimlik alanı>:<değer>`. Sınır sürümü ayrı: `<dataset_id>@<dataset_version>#<content_id[:16]>`.

### Alan ve kara/su (CP00-D)
- `alan = land_provisional + sea + inland_water + unresolved`; deniz/iç su çakışması `unresolved`. Tümleyen
  **doğrulanmış kara değildir** (`verified_land_area = null`).
- Alan korunum toleransı sonuç görülmeden girdilerden: `ΣP·δ + 1e-9·A + doğrusallaştırma hatası`.
- Karışık hücre desteği: `cell_fractions` (kara/deniz/iç su/çözümsüz/alan dışı payları); kara payı termal karışımı
  gidermez. Şehir ölçekli kesir rasterları tüketen checkpoint'lerde üretilir.

### Grid (CP00-D)
- Kimlik = `crs_ref + geotransform + boyutlar + piksel yorumu` özeti (`crs_ref` anlamsal: yalnız etiketi farklı eşdeğer CRS aynı kimlik); aynı ad farklı affine → ret (T00.4). Birincil grid gözlenen kaynak kafesinin kendisi olmalıdır (GRD-05).
- Kapsam, alan sınırının kafese DIŞA yaslanmasıyla (tampon yok); boş raster üretilmez.
- Dağıtım aralığı ≠ fiziksel destek (Landsat 30 m / TIRS ~100 m); yeniden örneklenmiş hücre bağımsız gözlem değildir;
  etkin örnek sayısı tüketen checkpoint'te tanımlanır. 120 m ve 300 m iç içe değildir; gerçek örtüşme alanı kullanılır.
- Yeniden örnekleme: kategorik → en yakın/alan oranı; sürekli → geçerli alan ağırlıklı; nüfus → kütle korunumlu;
  NoData ≠ 0; maske geçerliliği korunur; belirsizlik düz skaler gibi ortalanmaz.

### Sayısal sözleşme
Alan ağırlıklı ortalama (payda kaydedilir; 0 payda → tanımsız), ilk-ulaşma ağırlıklı quantile, Hyndman–Fan tip 7,
toleranslar (double `max(1e-8, 1e-6|b|)`, Float32 sıcaklık `1e-4 °C`, nüfus `max(1e-6, 1e-9·P)`): `numerics.py`.

### Hazırlık ve bağımlılık (CP00-E)
- `resources/methodology.json`: 24 checkpoint, 66 sonuç ailesi, 202 kenar; gereklilik türleri `mandatory`,
  `optional`, `conditional`, `validation` ve alternatif gruplar. Ek B satırları testlerle doğrulanır.
- Kaynak sınıfları: `CONFIRMED_PUBLISHED`, `PRESENT_UNSUPPORTED_READER`, `PRESENT_SEMANTICS_UNVERIFIED`,
  `PRESENT_INACCESSIBLE`, `MISSING_FROM_AUTHORITATIVE_INVENTORY`. Satır hazırlığı: `REQUIRES_QA` (erişilebilir ≠ uygun),
  `REQUIRES_DERIVATION`, `REQUIRES_VALIDATION`, `BLOCKED_MISSING_DATA`, `BLOCKED_READER_UNSUPPORTED`,
  `BLOCKED_UPSTREAM`, `MISSING_NON_BLOCKING`.
- Geliştirme hazırlığı ile çıktı durumu ayrıdır; CP01–CP23 çıktıları `NOT_RUN` / `BLOCKED_*`'tır, hiçbiri PASS değildir.

### Sonuç kimliği (CP00-F)
Sözleşme `thermalis.analysis.heat.result/1` (`contracts.py`); ayrıntı:
[../analysis-lab-integration.md](../analysis-lab-integration.md) §4.

### Şehir bağımsızlığı
Şehre özgü her değer `resources/cities/<şehir>.json`'dadır; paylaşılan kodda şehir sabiti yoktur (test ile denetlenir).
Sentetik ikinci şehir (`tests/test_heat_cp00_run.py`: farklı kimlik alanları, birim sayıları, ETRS89-LAEA kaynak CRS,
UTM 33N grid, 20/60/100 m) aynı kodla uçtan uca çalışır.

## 5. İstanbul gerçek veri sonuçları (tarihli özet: 2026-12-02, sürümler `1.0.0-rc1`)

Yetkili değerler son yürütmenin `acceptance.json` ve `evidence/` dosyalarındadır.

- **CRS:** HD01/10/12/14/26 vektörleri ve HD08 `ISTANBUL_TERRAIN_30M` (yalnız GeoTIFF başlığında; DATA tanımlayıcısında
  CRS yok) aynı özel CRS'tedir: GRS80, Transverse Mercator, CM 30°, k0 1, FE 500000, FN 0. Etiket "ITRF_96_UTM_Zone_35N"
  olmasına rağmen EPSG:32635 değildir; EPSG:5254 (TUREF/TM30) ile izdüşüm aynı, datum farklı → eşdeğer değil. Landsat
  81/81 sahne EPSG:32635. Özel CRS → EPSG:32635 için PROJ'da **yalnız ballpark** işlem var (doğruluk bilinmiyor); bağımsız
  kontrol noktası yok. Bozulma (alan örneği): TM30 doğrusal ≤ 357 ppm, alansal ≤ 715 ppm; EPSG:32635 ≤ 367 / 735 ppm.
- **İdari geometri:** 39 ilçe; 979 kayıt, 973 benzersiz KIMLIKNO, 6 özel alan (GLOBALID ile); geçersiz/boş geometri,
  yinelenen kimlik/geometri yok; 27 eğri özellik doğrusallaştırıldı, 1018/1018 alan `Shape_Area` ile tolerans içinde.
  Birleşim 5 345,34 km² (ilçe toplamı − ikili örtüşmeler; değişmez farkı −0,0002 m²).
- **QA kaydı uzlaştırması:** kayıttaki 27 mahalle, 4 ilçe örtüşmesi ve Kuruçeşme ebeveyn dışı alanı (6 110,93 m²) birebir
  yeniden üretildi. Ek 3 mahalle + 1 ilçe çifti ortalama genişliği < 0,001 m (kaynak XY toleransı) şeritlerdir.
  **Açıklanamayan bulgu:** 30 mahallede 1–100 m² ebeveyn dışı alan (DATA QA kaydında yok) → sahip/DATA incelemesi.
- **Alan:** idari alan 5 345,34 km²; eşlenmiş deniz alanın içinde 1,82 km² (denizin %0,013'ü), iç su 1,60 km²,
  çözümsüz 403 m², `land_provisional` 5 341,93 km²; korunum farkı −0,13 m² (tolerans 219,7 m²). Eşlenmiş iç suyun
  %98,6'sı (büyük göller/barajlar) idari poligonların DIŞINDADIR → alan tanımı sahip kararıdır.
- **Grid:** Landsat kafesi tektir (ofset 15 m). Önerilen: 30 m `grid:e2d77d43bda2c90ebc98` (5565×2877),
  300 m `grid:9a627a9c26e48f992956` (557×289), koşullu 120 m `grid:8814f77d2318522c989d` (1392×720); hepsi EPSG:32635.
- **Hazırlık:** geliştirmeye açık: CP01, CP02-Landsat, CP03, CP06, CP08 (yol hariç), CP10 (Landsat), CP11, CP12 (yol
  hariç), CP13-demo, CP14, CP16, CP17, CP18, CP19-A/B. Engelli: CP04/CP05 ve kaba-sensör dalları (HD04 okuyucusu yok),
  CP07 ve **CP09** (tarihsel arazi örtüsü yok), CP02-S2, CP08/12 yol, CP20–CP23. Doğrulama engeli: CP13-sosyal, CP15,
  CP19-dışa aktarım.

## 6. Açık sahip kararları

`acceptance.json → pending_owner_decisions` (çalışma CRS'i, datum dönüşümü, grid orijini, kara/su ve alan tanımı,
onarım/doğrusallaştırma parametreleri, idari örtüşmeler, eksik kaynak öncelikleri, HD04 okuyucusu, sonuç sözleşmesi).
Sahip onayı verilene kadar CP00 `PENDING_OWNER_REVIEW`'dir; kalıcı yayın yapılmaz.

## 7. Kod ve testler

`src/thermalis/analysis/heat/`: `contracts.py`, `numerics.py`, `crs.py`, `grids.py`, `geometry.py`, `dependencies.py`,
`data_client.py`, `cp00.py`, `cli.py`, `resources/`. Testler: `tests/test_heat_cp00_*.py` (sentetik, elle hesaplanmış
beklenen değerler; gerçek veri kullanılmaz). Gerçek veri kabulü `acceptance.json`'dadır.

Dış referanslar (2026-12-02'de kullanılan yazılım/belge): PROJ 9.9.0 koordinat işlemleri (yöntem R03), GDAL 3.13.3
(R02), GEOS 3.15.0; yöntem R01–R03. Önceki 98 kabul kapısının tanımları bu repoda yoktur; bire bir eşleme
yapılmamıştır (izlenebilirlik sınırlaması).
