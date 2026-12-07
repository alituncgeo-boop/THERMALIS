# ANALYSIS LAB — HEAT CP00: Scientific Foundation

> Sahibi: ANALYSIS LAB oturumu. Yöntem: *THERMALIS_HEAT_MASTER_SCIENTIFIC_METHODOLOGY* (30.11.2026), CP00, ortak kurallar
> A–C, Ek B, Ek C. **Kapatıldı (2026-12-03): sahip tarafından KOŞULLU KABUL** (`OWNER_ACCEPTED_WITH_CONDITIONS`) —
> HEAT bilimsel temeli olarak, açık sınırlamalarla (§6). CP01–CP23 bilimsel hesapları **uygulanmadı** ve bu kabul onların
> hiçbirini onaylamaz. Kalıcı bulut yayını **yapılmadı**.

## 1. Amaç ve kapsam

CP00, 23 checkpoint'in dayanacağı doğrulanmış temeli kurar: girdi sabitleme ve envanter uzlaştırması, CRS kaydı ve
koordinat işlemi kanıtı, idari geometri QA'sı ve kararlı kimlikler, idari alan / fiziksel yüzey sınıfları, grid kaydı,
CP00–CP23 hazırlık matrisi, bildirimsel bağımlılık modeli ve sonuç kimliği sözleşmesi. Ayrı uygulama, veritabanı, sunucu
veya iş akışı motoru yoktur.

## 2. Çalıştırma

```powershell
pixi run start                                  # DATA API (127.0.0.1:8765)
pixi run analysis heat cp00 run                 # gerçek DATA girdileriyle CP00 (yerel çıktı)
pixi run analysis heat cp00 status
```

- Girdiler YALNIZ `/api/data/v1` üzerinden ([../analysis-lab-integration.md](../analysis-lab-integration.md)); API adresi
  ayrıştırılarak yalnız `http` + tam yerel döngü adresi kabul edilir. Kısıtlı veri için yerel bileşen belirteci.
- Çıktı: `<veri kökü>/analysis_lab/HEAT/<şehir>/CP00/runs/<run_id>/` (repoya veri girmez; RESTRICTED türetilmiş geometri
  ve özellik kimlikleri yerel kalır). `.partial-<run_id>` içinde yürütülür; başarısızlık kabul edilmiş sonuç bırakmaz,
  `runs_index.json`'a hata ve ayrıntısıyla yazılır. Önceki yürütmeler değiştirilmez.

## 3. Çıktı sözleşmesi

| Dosya | İçerik |
| --- | --- |
| `project_config.json` | Analiz kimliği, şehir, yöntem, zaman referansları, politikalar (FIXED / PROPOSED / PILOT), çalışma CRS önerisi |
| `spatial_reference.gpkg` | İdari analitik birimler, birleşim, örtüşmeler, ebeveyn dışı alanlar, fiziksel yüzey kategorileri |
| `grid_registry.json` | Grid tanımları, kafes kanıtı, iç içelik, çapraz-CRS etkilenen sonuç aileleri, destek politikası |
| `input_registry.json` | Sabitlenmiş DATA kimlikleri, kaynak sınıfları/durumları, **envanter uzlaştırması** (yapılandırılmış / gerekçeli hariç / UNMAPPED) |
| `data_readiness.csv` | Sonuç ailesi × girdi: yayın/okunabilirlik/metadata, yöntem geliştirme, zorunlu girdi, üst sonuç, bağımsız doğrulama, çapraz-CRS, çıktı, **kabul tavanı** (`acceptance_ceiling`, `owner_approval_allowed`, `acceptance_constraints`) |
| `acceptance.json` | Kontroller (tür: implementation / data_reconciliation), Q1–Q4, sahip kararı kaydı özeti (`owner_decisions`, kayıt SHA-256), kabul kapıları (`acceptance_gates`), hesap parmak izleri |
| `evidence/*.json` | CRS kaydı ve işlem çalışmaları, idari QA + ADM-04 incelemesi + tolerans gerekçesi, alan/su ilişkisi, bağımlılık grafiği, sonuç kayıtları, **DATA devri** |
| `manifest.json` | Her dosyanın boyutu ve tam SHA-256'sı; `publication_id = null` |

## 4. Politikalar

### CRS kimliği (CP00-C) — `thermalis.analysis.heat.crs-semantic/2`
- Üç ayrı kimlik: **ham tanım** (`crsdef:` özgün metin), **anlamsal** (`crs:` kayıpsız kanonik biçim), **eşdeğerlik
  kanıtı** (PROJ `EQUIVALENT`, eksen sırası hariç eşdeğerlik, yetkili kimlik tespiti + güven).
- Anlamsal biçim tam PROJJSON'dan yalnız görüntü etiketlerini atar (CRS/dönüşüm/koordinat sistemi/eksen adları, kimlikler,
  kullanım). Datum/çerçeve adı (yazım biçimi normalize), datum ensemble ve üyeleri, dinamik çerçeve ve referans epoku,
  koordinat epoku, eksen sırası, birim çarpanları (12 anlamlı basamak), düşey/bileşik ve bound CRS korunur. İzdüşümlü
  CRS'in **temel** coğrafi CRS eksen sırası (WKT1 ↔ WKT2 yazım farkı) anlamsızdır ve sıralanır.
- Kayıplı WKT1 normalizasyonu KULLANILMAZ. Eski WKT1 tanımı (ör. Landsat GeoTIFF) EPSG ensemble ile PROJ'a göre eşdeğer
  ama anlamsal kimliği ayrıdır; kimlik tespiti (EPSG:32635, güven 100) kanıt olarak kaydedilir.
- Yetkili kodlar (`EPSG:…`) **PROJ veritabanından** (`projinfo`) çözülür. Bulgu: GDAL GTiff `GetProjection()` sonrası aynı
  süreçte GDAL, WGS 84 tabanlı kodları ensemble yerine tek datumla çözüyor; kimlik süreç geçmişine bağlı kalmamalı.
- Testler: ad değişimi, eşdeğer serileştirme (ESRI/WKT2:2015/2019), ITRF96 ≠ TUREF, parametre, çerçeve (ITRF2014 ≠ 2020),
  ensemble ≠ gerçekleştirim, koordinat epoku, dinamik/statik, eksen sırası, bileşik, bound, bilinmeyen datum, maddi birim
  çarpanı, GeoTIFF durum regresyonu.

### Koordinat işlemi (CP00-C)
- Dönüştürücü ballpark işlemi varsayılan olarak REDDEDER. Yerel TM30 (ITRF96) → EPSG:32635 için PROJ'da yalnız ballpark
  vardır. Kaynak datum kayıtlı ITRF96 (EPSG:7907, dinamik) kabul edilirse ITRF96 → ITRF2014 → WGS 84 (G2139) zamana bağlı
  zinciri (0,02 m) vardır ancak **kaynak koordinat epoku belgelenmemiştir**; Landsat CRS'i gerçekleştirimi belirtilmemiş
  WGS 84 ensemble'ıdır. Çerçeve bileşeni tüm denenen epoklarda ≈0,020 m; noktaların tektonik hareketi modellenmez.
  Landsat sahne geometrik RMSE 4,1–8,0 m (medyan 6,2 m; USGS metadata).
- **Sonuç: doğruluk BİLİNMİYOR (CRS-11, CRS-13 SKIPPED).** Ballpark yalnız açıkça geçici amaçlar (grid kapsamı yaslama,
  istasyon konum bağlamı) için kullanılır; `cross_crs=true` sonuç aileleri jeodezik kanıt veya sahip kabulü olmadan kabul
  edilmez. Gereken kanıt: kaynak gerçekleştirim + koordinat epoku belgesi veya bağımsız kontrol noktaları (+ hız modeli).

### Geometri (CP00-C/D)
- Kaynak değişmez; kaynak her okuma/özet öncesi yeniden malzemeleştirilir. Kimliksiz ilçe ve reddedilen onarım yürütmeyi
  kontrollü durdurur.
- Onarım eşiği özellik başına `max(1e-6, P·δ/A)` (δ koordinat çözünürlüğü). Gerekçe: İstanbul'da P·δ/A 1,9e-8…2,6e-6
  (medyan 4,4e-7); sabit 1e-6 küçük özelliklerde meşru onarımı reddedebilirdi. Onarım gerekmedi.
- Yay doğrusallaştırma adımı **0,0625°** (ölçüt: en büyük kiriş sapması ≤ kaynak XY toleransı 0,001 m; ADM-09). Kanıt:
  en büyük yay yarıçapı 2 666 m → sapma 6,3 mm (0,25°), 1,6 mm (0,125°), 0,40 mm (0,0625°); toplam |A−Shape_Area|
  3,87 / 0,96 / 0,25 m².
- Overlay alanı yalnız alansal kısımdan; sayım kuralı > 1 m²; şehir toplamı union; belirsiz örtüşme atanmaz.
- Kimlik: `<şehir>:<birim türü>:<kimlik alanı>:<değer>`; özel alan `<şehir>:special_area:<kalıcı kimlik>:<değer>`.

### Alan ve fiziksel yüzey (CP00-D)
- Dört ayrı kavram: **idari alan** (ilçe birleşimi, raporlama paydası; geometri değişmez), **fiziksel yüzey sınıfı**
  (`land_provisional | sea_mapped | inland_water_mapped | unresolved | outside_domain_unclassified`; alan dışı su da kara
  da DEĞİLDİR), **yönteme özgü analiz alanı** (tüketen checkpoint), **sensör gözlem desteği** (CP01+).
- Payda sözleşmesi: idari alan, geçici kara alanı, geçerli gözlem alanı (yönteme özgü), bilinmeyen kapsam — ayrı.
- Göller idari sınırlara eklenmez; bağımsız su/kara maskesi DATA'da yoktur (istek kaydedildi).

### Grid (CP00-D)
- Kimlik = `crs_ref + geotransform + boyutlar + piksel yorumu`; aynı ad farklı affine → ret (T00.4); birincil grid gözlenen
  kafesin kendisi (GRD-05). Kapsam ballpark ile türetildiği için **PROVISIONAL**; kafes yereldir.
- 30 m dağıtım ≠ ~100 m TIRS desteği; 120/300 m iç içe değil (gerçek örtüşme); 300/120 m uygunluğu tüketen checkpoint
  kalibrasyonunda belirlenir.

### Hazırlık ve bağımlılık (CP00-E)
- `resources/methodology.json`: 24 checkpoint, 67 sonuç ailesi, 35 kaynak rolü; `mandatory | optional | conditional |
  validation`; alternatif gruplar (koşullu üye, koşulu doğrulanmadıkça grubu karşılamaz).
- Kaynak durumları: `available | unreadable | inaccessible | semantics_unverified | missing` — **okuyucu eksikliği eksik veri
  değildir** (çıktı `NOT_RUN` + `UNSUPPORTED_READER`; eksik veri `BLOCKED_MISSING_DATA`).
- Ayrı boyutlar: kaynak yayımlandı/okunabilir/metadata doğrulandı, yöntem geliştirme (`CAN_START` |
  `SYNTHETIC_FIXTURES_ONLY`), zorunlu girdi, üst sonuç, bağımsız doğrulama, çapraz-CRS işlemi, bilimsel çıktı kabulü.
- CP11-A birincil 2021 yerleşim maskesi ister; doğrulanmamış bina alternatifi gerçek çıktıyı açmaz. CP22: istasyon
  gözlemleri girdi olur, bağımsız doğrulama engeli korunur. CP23: bölgesel ERA5-HEAT UTCI ayrı dal; yerel fiziksel model
  ayrı.

### Sonuç kimliği (CP00-F)
`thermalis.analysis.heat.result/1`; türetilmiş erişim = girdilerin en kısıtlayıcısı (`derived_access`); ayrıntı
[../analysis-lab-integration.md](../analysis-lab-integration.md) §4.

### Kabul kapıları — sahip kararlarının ZORLANMASI (`thermalis.analysis.heat.acceptance-gate/1`)
- Sahip kararı kaydı: `resources/owner_decisions/<şehir>.json` (şehir kapsamlı; kayıt yoksa karar yok). Kapılar bağımlılık
  grafiğinden türetilir (`acceptance.py`), belgeden değil.
- `contracts.result_record` CP01–CP23 için kapıyı **zorunlu** tutar; tavanı aşan statü (`status_exceeds_acceptance_ceiling`),
  kapısız kayıt (`acceptance_gate_required`) ve engelli ailenin sahip onayı (`owner_approval_blocked_by_gate`) **reddedilir**;
  kararın sınırlamaları kayda otomatik eklenir. Kontrol GATE-01 bunu her yürütmede gerçek kapılar üzerinde sınar.

| Kural | Karar | Kapsam (geçişli tüketiciler) | Tavan | Sahip onayı |
| --- | --- | --- | --- | --- |
| `cross_crs` | OD-2 çözülmemiş | kendisi çapraz-CRS olan CP01+ aileleri ve onlardan türeyen her aile | `INSUFFICIENT_EVIDENCE` | engelli |
| `grid_consumers` | OD-3 sınırlı | CP00.grids'ten türeyen her aile (geçici kapsam) | `PASS_WITH_LIMITATIONS` | mümkün |
| `land_classification_consumers` | OD-4 sınırlı | CP00.domain'den türeyen her aile (geçici kara ≠ doğrulanmış kara) | `PASS_WITH_LIMITATIONS` | mümkün |
| `admin_unit_consumers` | OD-7 sınırlı | CP00.admin_units'ten türeyen her aile (ADM-04 bulguları) | `PASS_WITH_LIMITATIONS` | mümkün |

Jeodezik kanıt sağlanıp OD-2 sahip kararıyla güncellenmedikçe çapraz-CRS tavanı kalkmaz. Q3 `INSUFFICIENT_EVIDENCE` kalır.

**OD-2 v2 (2026-12-07, `ACCEPTED_FIT_FOR_PURPOSE`).** Kural yalnız statü tam `ACCEPTED` olduğunda kalkar. Amaca uygun
kabulde kural yürürlükte kalır; yalnız kararın `released_families` listesindeki aileler (ve yalnız onlardan türeyenler)
`PASS_WITH_LIMITATIONS` tavanına iner, kararın sınırlamaları zorunlu metin olarak taşınır. Listede bilinmeyen aile
`released_family_unknown` hatasıdır. v2'de liste **boştur**: hiçbir aile otomatik yükseltilmez; her aile ayrı sahip
kararıyla açılır. v2 kaydı yalnız OD-2 Landsat-CRS işlemini (`HEAT-OD2-v2-TM30-EPSG5261-UTM35N`) kent ölçeği termal
haritalama için yetkilendirir (SCE: [MAP-SPEC.md](cartography/MAP-SPEC.md) "Sahip kararıyla yetkilendirilmiş koordinat
işlemi"). Aşağıdaki 2026-12-03 tablosu tarihsel kapanış kaydıdır ve değişmez.

### Şehir bağımsızlığı
Şehre özgü her değer `resources/cities/<şehir>.json`'dadır (test denetler). Sentetik ikinci şehir uçtan uca çalışır;
envanter 10 → 13 geçişi CP00 hesap kimliklerini değiştirmez (test).

## 5. İstanbul sonuçları

Kapanış yürütmeleri (2026-12-03, commit `a1f580f`, temiz ağaç): `cp00-20261203T061624Z-c61d24` ve
`cp00-20261203T061724Z-827521` (`same_computation_as` ilki). 40 kontrol: 37 PASS, 1 FAIL (ADM-04, veri uzlaştırması),
2 SKIPPED (CRS-11, CRS-13); `TECHNICAL_PASS`. Sahip kararlarının değerlendirdiği yürütmeler (`…131851Z-5bc6f9`,
`…131947Z-7942d4`, commit `0b58cb2`) ve tüm önceki yürütmeler değiştirilmeden korunur (manifestleri doğrulandı); kapanış
düzeltmeleri yalnız yeni yürütmelerdedir. Yetkili değerler yürütmenin `acceptance.json` ve `evidence/` dosyalarındadır.

- **Envanter:** 13 koleksiyon, 88 bileşen (85 yayımlanmış); 83 yapılandırılmış ve sabitlenmiş, 5 gerekçeyle hariç (HD08
  iki ara ürün; HD01 üç yayımlanmamış yardımcı katman), 0 UNMAPPED. Önceki "82 yayımlanmış / 80 sabitlenmiş" farkı HD08'in
  iki yayımlanmış ara ürünüdür.
- **CRS:** TM30 kaynakları (HD01/10/12/14/26 + HD08 başlığı) tek anlamsal kimlik `crs:72eab304ed867d5bfaf2`; Landsat
  kaynak WKT'si `crs:0172ab0a5d02af18811a` (EPSG:32635 güven 100; ensemble `crs:17c5e8e6de7e05c2f4c1` ile PROJ-eşdeğer).
- **İdari geometri:** 39 ilçe; 979 kayıt, 973 benzersiz kimlik, 6 özel alan; geçersiz/yinelenen yok; birleşim
  5 345,34 km² (değişmez farkı ≈0).
- **ADM-04:** kayıttaki tüm bulgular yeniden üretildi. 35 ebeveyn dışı bulgu: 21 şehir sınırı ötesi (Kuruçeşme 6 110,93 m²
  dahil), 8 komşu ilçeye taşan, 4 XY toleransı altı, 2 karma; daha ince yay adımlarında değişim %0 → **doğrusallaştırma
  artefaktı değil, kaynak sınır tutarsızlığı**. Kayıtta olmayan 34 bulgu, toplam 426 m² (1,0–100,3 m²) → DATA devri.
- **Su (DOM-02 ile uzlaştırıldı, km²):** önceki raporun 100,4 / 32,7 / 1,6 değerleri **brüt** (poligon başına toplam)
  kategorilerdi ve toplamları 134,7'dir; 117,5 ise **tekil birleşim** alanıdır. İkisi aynı paydayı bölmez:

  | | Toplam | Alan içi | Birleşim delikleri | Dış sınır ötesi |
  | --- | ---: | ---: | ---: | ---: |
  | Brüt kaynak alanı (Σ poligon) | 134,748 | 1,605 | 100,419 | 32,725 |
  | Yinelenen poligon alanı (brüt − tekil) | 17,213 | 0,006 | 0,886 | 16,320 |
  | **Tekil birleşim** (kategoriler bunu bölüntüler) | **117,536** | **1,599** | **99,532** | **16,404** |

  Yineleme = Küçükçekmece (16,33; çoğu sınır ötesinde) + Kamil Abduş (0,89; delikte) = ikili örtüşme toplamı 17,213
  (fark < 1e-5 m²). Tekil kategorilerin artığı 0,0007 m²; tekil alan içi su = bölüntünün iç su + çözümsüz alanı.
  Delik alanının tamamı (104,392) su değildir: 4,859 km² delik eşlenmiş su içermez. Sınır ötesi 16,40 km² Küçükçekmece
  Gölü'dür (resmî sınır kıyıyı izler); delikler Terkos, Büyükçekmece, Ömerli, Darlık, Sazlıdere vb. (idari dışlama). Bu
  bir işleme hatası değil, gerçek idari dışlama + kaynak tekrarıdır; paydalarda yalnız tekil değerler kullanılır.
- **Alan:** 5 345,34 km²; geçici kara 5 341,93 km², deniz 1,82 km², iç su 1,60 km², çözümsüz 403 m²; korunum farkı
  −0,13 m² (tolerans 219,3 m²).
- **Grid (EPSG:32635, kafes ofseti 15 m; kapsam PROVISIONAL):** 30 m `grid:2bde840ee8c5287593f3` (5565×2877), 300 m
  `grid:0f4b99742cc2f5a7ee83` (557×289), koşullu 120 m `grid:1f6d01ddd4f940b6ea53` (1392×720).
- **Hazırlık — 67 ailenin tam dökümü** (önceki raporda 28 + 3 + 32 = 63 sayılmış, 4 CP00 temel sonucu ayrıca verilmişti):

  | Grup | Aile | Kabul tavanı |
  | --- | ---: | --- |
  | CP00 temel sonuçları (crs_registry, grids, admin_units, domain) | 4 | sahip koşullu kabulü, `PASS_WITH_LIMITATIONS` |
  | Gerçek veriyle geliştirmeye açık (`CAN_START`, `NOT_RUN`) | 28 | 3 `PASS` (CP06.events, CP16.A/B) · 6 `PASS_WITH_LIMITATIONS` (CP01.scene_lst, CP02.landsat_spectral, CP03.A–D; OD-3) · 19 `INSUFFICIENT_EVIDENCE` (OD-2) |
  | Doğrulama engelli (`BLOCKED_VALIDATION`: CP15.A, CP19.C, CP22) | 3 | `INSUFFICIENT_EVIDENCE` |
  | Yalnız sentetik — eksik veri (`BLOCKED_MISSING_DATA`) | 22 | 19 `INSUFFICIENT_EVIDENCE` · 2 `PASS_WITH_LIMITATIONS` · 1 `PASS` |
  | Yalnız sentetik — okuyucu yok (`NOT_RUN` + `UNSUPPORTED_READER`) | 10 | 5 `INSUFFICIENT_EVIDENCE` · 2 `PASS_WITH_LIMITATIONS` · 3 `PASS` |
  | **Toplam** | **67** | 46 `INSUFFICIENT_EVIDENCE` (sahip onayı engelli) · 14 `PASS_WITH_LIMITATIONS` · 7 `PASS` |

  30 aile **doğrudan** çapraz-CRS işlem yapar (`cross_crs_operation = UNRESOLVED_BALLPARK_ONLY`); OD-2 kapısı bunlardan
  türeyenlerle birlikte 46 aileye uygulanır. Öncelikli kaynak açığı: tarihsel arazi örtüsü (20 aileyi engeller), ardından
  HD04 okuyucusu (MODIS/S3, 9'ar aile).
- **Yeni kaynaklar:** HD05 (4 havalimanı istasyonu; gözlem, bağımsız doğrulama değil), HD06 ERA5-HEAT ve ERA5 radyasyon
  (yeniden analiz; NetCDF okuyucusu yok → `unreadable`); sınırlamalar `resources/cities/istanbul.json`'da.

## 6. Sahip kararları ve kabul kapsamı (2026-12-03)

Makine-okur kayıt: `src/thermalis/analysis/heat/resources/owner_decisions/istanbul.json` (temel: konsolide rapor, yürütmeler
`…131851Z-5bc6f9` / `…131947Z-7942d4`, commit `0b58cb2`). Bu kararlar hiçbir CP01–CP23 sonucunu onaylamaz.

| Karar | Statü | Kapsam ve sınırlama |
| --- | --- | --- |
| OD-1 Çalışma CRS'i | ACCEPTED | Vektör işlemleri yerel ITRF96 TM30, Landsat raster işleme yerel EPSG:32635; toplu yeniden izdüşüm yok |
| OD-2 Datum dönüşümü | **UNRESOLVED** | Ballpark bilimsel olarak doğrulanmış dönüşüm DEĞİL; doğruluk BİLİNMİYOR; etkilenen ailelerin kabulü jeodezik kanıta kadar engelli (kapı) |
| OD-3 Grid | ACCEPTED_WITH_LIMITATIONS | Landsat kafes çapası ve grid mimarisi kabul; dönüşümle türetilen kapsamlar geçici; 120/300 m uygunluğu ileride doğrulanır |
| OD-4 Kara/su | ACCEPTED_WITH_LIMITATIONS | Geçici kara sınıfı ve açık bilinmeyen alanlar korunur; geçici kara doğrulanmış kara değildir |
| OD-5 İdari alan | ACCEPTED | Resmî ilçe birleşimi raporlama alanı; idari alan / fiziksel yüzey / yönteme özgü alan / sensör desteği ayrı |
| OD-6 Tolerans | ACCEPTED | Özellik başına `max(1e-6, P·δ/A)` onarım eşiği ve 0,0625° yay adımı; kaynak geometriler korunur |
| OD-7 ADM-04 | ACCEPTED_WITH_LIMITATIONS | Kaynak kalite bulgusu olarak kalır; tartışmalı alan atanmaz, sınır değişmez; uzlaştırma FAIL'i görünür kalır |
| OD-8 DATA gereksinimleri | ACCEPTED | Öncelik listesi onaylı; ilk büyük edinim önceliği tarihsel arazi örtüsü; okuyucu ve bağımsız doğrulama ilgili checkpoint'ten önce |
| OD-9 Sözleşmeler | ACCEPTED | Sonuç ve hazırlık sözleşmeleri (anlamsal CRS v2, sürüm sabitleme, sonuca özgü geçersizleştirme, erişim yayılımı) |

Kabul boyutları (ayrı tutulur): teknik uygulama **kabul**; bilimsel temel **sınırlamalarla kabul**; jeodezik kanıt
**çözülmemiş**; fiziksel kara sınıfı **geçici**; gelecek checkpoint bilimsel kabulü **verilmedi**; kalıcı bulut yayını
**yetkili değil / yapılmadı**. Q1 `PASS_WITH_LIMITATIONS`, Q2 sentetik test paketi + kontroller, **Q3
`INSUFFICIENT_EVIDENCE` (yükseltilmedi)**, Q4 `PASS_WITH_LIMITATIONS`. Koşullar: hedefli uzlaştırmalar (yukarıda) ve PR #21
birleştirme koşulları.

**CP01 hazırlığı:** yerel Landsat işleme (sahne LST, QA maskeleme, yerel 30 m kafes; CP01/CP02-Landsat/CP03.A–D) gerçek
veriyle yöntem geliştirmeye açıktır, tavanı `PASS_WITH_LIMITATIONS` (geçici grid kapsamı). Vektör ↔ Landsat bindirmeleri
(birim özetleri, kıyı/kara maskeleme, bina/yeşil alan ilişkileri) `INSUFFICIENT_EVIDENCE` tavanında kalır; geçici kara
maskesini kullanan ürünler doğrulanmış kara iddia edemez.

## 7. Kod ve testler

`src/thermalis/analysis/heat/` ve `tests/test_heat_cp00_*.py` (sentetik, elle hesaplanmış beklenen değerler). DATA devri:
[HEAT-CP00-DATA-HANDOFF.md](HEAT-CP00-DATA-HANDOFF.md). Dış referanslar (2026-12-02): PROJ 9.9.0 (proj.org/faq,
glossary), GDAL 3.13.3 (coordinate_epoch, OGRSpatialReference), GEOS 3.15.0; yöntem R01–R03. Önceki 98 kabul kapısı ve
38 satırlık hazırlık denetimi bu repoda yoktur; bire bir eşleme yapılmadı.
