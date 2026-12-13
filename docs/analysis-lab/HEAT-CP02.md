# HEAT CP02 — Spectral Environment (Landsat dalı)

> Durum: **Landsat dalı sahip tarafından sınırlılıklarla kabul edildi** (CP02-FINALIZATION-01, 2026-12-13); tamamlama
> araçları (aylık/yıllık ürünler, SCE spektral indeks paftaları, kabul kaydı, kapalı-başarısız karşılaştırma kapısı) §8.
> Yürütme sonuç kayıtlarındaki statü değişmez (`EXPERIMENTAL`); kabul, kabul kaydı girdisindedir. Yayın ayrı kapıdır.
> Sentinel-2 dalı (`CP02.s2_spectral`) **BLOKE**: DATA'da MTD meta verili S2 L2A koleksiyonu yok.
> Yöntem kararı: sahip onayı CP02-METHOD-01 (ön uçuş incelemesi GitHub issue #28 üzerinden tamamlandı).

## 1. Kapsam

- Sahne düzeyinde NDVI, NDMI ve MNDWI (Landsat 8–9 C2 L2SP SR_B3–SR_B6). NDBI = −NDMI yalnız talep anında türetilir;
  ayrı NDBI arşivi, EVI/SAVI/NBR ve bant medyanından indeks üretilmez.
- Ortak girdi QA desteği (tüm-bant ortak destek) ile indekse özgü nihai geçerlilik **ayrı** bit gruplarıdır
  (`thermalis.analysis.heat.cp02.spectral-reasons/1`).
- Zamansal toplama sırası: sahne indeksi → aylık medyan → tam sezon (Haziran/Temmuz/Ağustos üçü şart) ay medyanlarının
  medyanı → dönemde tam sezonların eşit yıl temsilli medyanı. Kısmi sezon tam sezon ürününe girmez.
- Trend, nedensel değişim, boşluk doldurma ve spektral × termal ortak analiz **yapılmaz**.

## 2. Parametreler nerede?

Projeye özgü yöntem parametreleri (kanonik aerosol politikası, fiziksel yorumlanabilirlik aralığı, dönemler, destek
eşikleri, işleme rejimi tanımları, sahne dışlamaları) **kodda değildir**. Sahip onaylı özel yöntem kaydında ve donmuş
doğrulama tasarımında (veri kökü altında) durur. Genel yapılandırma (`resources/cp02/<şehir>.json`) yalnız kaynak
sabitlemelerini ve bu iki kaydın SHA-256 bağlarını taşır; bayt düzeyinde herhangi bir değişiklik çalıştırmayı durdurur.

Kodda yalnız şehirden bağımsız ürün sözleşmesi vardır: USGS C2 L2 SR ölçeklemesi (katsayılar her sahnede bölüm-nitelikli
MTL `LEVEL2_SURFACE_REFLECTANCE_PARAMETERS` ve DATA varlık kaydıyla doğrulanır; aynı adlı `LEVEL1_RADIOMETRIC_RESCALING`
anahtarları asla kullanılmaz), QA_PIXEL / QA_RADSAT / SR_QA_AEROSOL bit tanımları ve indeks formülleri.

## 3. Girdiler

| Rol | Kaynak | Not |
| --- | --- | --- |
| `landsat_l2sp_sr` | HD02 L2SP arşivleri (HD02-HD03-01) | DATA `/api/data/v1` doğrulanmış üye malzemeleştirme |
| `CP00.grids` | kabul edilmiş CP00 yürütmesi | tam sayı ofsetli pencere; yeniden örnekleme yok |
| `CP00.domain` | `admin_union_domain` (OD-2 yetkili işlemi) | alan istatistikleri; alan kısıtlı indeksler |

## 4. Çıktılar (`<veri kökü>/analysis_lab/HEAT/<şehir>/CP02/runs/<run_id>/`)

- `spectral_scene/<product>_<INDEX>.tif` — float32, NaN + iç maske, kanonik destek ∩ indekse özgü geçerlilik.
- `qa_scene/<product>_spectral_qa.tif` — UInt32 neden bit maskesi (tüm nedenler aynı anda; öncelik yok).
- `spectral_period/<dönem>_<INDEX>.tif` ve `spectral_period/support/<dönem>_<INDEX>_support.tif` — destek katmanları:
  `n_obs`, `n_complete_seasons`, `n_low_support_months`, `n_partial_seasons`, rejim A/B/C/unknown gözlem sayıları.
  Destek ölçütünü karşılamayan hücre NoData; ölçüt asla gevşetilmez. Alan kapsaması aday eşiğin altındaysa ürün
  `PARTIAL_CONDITIONAL` etiketlenir (ad değişmez).
- Her dönem ürünü makinece okunur `downstream_restrictions` taşır (sonuç kaydı, `evidence/period_products.json`,
  `run_summary.json`): destek sınırlı ürün alan geneli kestirim değildir; rejimler arası karşılaştırma yalnız ilgili tüm
  rejim çiftleri V4 PASS ise izinli, aksi halde yasak (kapalı başarısızlık); fiziksel değişim/eğilim çıkarımı yasak.
  Kabul denetimi `CP02-RESTRICT` bunu doğrular.
- Zamansal çıktı sözleşmesi (`run_summary.json` → `temporal_output_contract`): yalnız sahne indeksleri ve tam sezon dönem
  ürünleri üretilir; aylık medyan ve tek yıl sezon değeri ara adımdır, kalıcı ürün değildir; kısmi sezon ürünleri bu
  döngüde üretilmez (yöntem kaydı D7_D9), yalnız `n_partial_seasons` olarak sayılır. `delivery_status`: SCE haritaları
  üretilmedi, kabul ve türetilmiş entegrasyon bekliyor; nihai teslim iddiası yok.
- V3/V4 yansıtım tanıları ortak QA'ya ek olarak yöntem kaydının fiziksel yorumlanabilirlik aralığını uygular (hedef
  seçimi dahil); aralık dışı değer kırpılmaz, dışlanır ve sayısı raporlanır.
- `coverage/*_count.tif`, `tables/spectral_quality.{parquet,csv}`, `source_inventory.parquet`,
  `validation/` (V3, V4, V6), `evidence/`, `manifest.json`, `run_summary.json`.

## 5. Doğrulama düzeyleri (donmuş tasarım)

| Düzey | İçerik | Anlamı |
| --- | --- | --- |
| V1 | otomatik testler (`tests/test_heat_cp02.py`) + çalışma zamanı kabul denetimleri | uygulama doğruluğu |
| V2 | tam arşiv kapsama/destek atlası | destek kanıtı |
| V3 | yakın tarihli L8/L9 çiftleri, değişmez hedeflerde | yalnız sensörler arası tutarlılık |
| V4 | işleme rejimleri A/B/C arası ay eşlemeli tutarlılık; hedefler yalnız taban rejimden seçilir ve önceden dondurulur; mekânsal blok bootstrap | yalnız tutarlılık; geçmesi nedensel değişim kanıtı değildir, kalmazsa rejimler arası dönem karşılaştırması ve trend engellenir |
| V5 | bağımsız fiziksel referans | **açık yuva**: fiziksel doğruluk iddiası yok |
| V6 | aerosol politikası duyarlılığı (dondurulmuş örneklem) | yalnız duyarlılık |

## 6. Çalıştırma

```
pixi run analysis heat cp02 run --city istanbul            # aday üretim (sahip kaydına bağlı)
pixi run analysis heat cp02 run --city istanbul --scene-limit 3   # duman testi (üretim değildir)
```

## 7. Sınırlılıklar

- Bağımsız fiziksel doğrulama referansı yok; çıktılar haritalanmış kestirimlerdir.
- İşleme/yardımcı veri rejimleri edinim dönemiyle tamamen karışıktır.
- Kara/su ve analiz alanı CP00'da geçicidir.
- Checkpoint kayıt defterine (UI işleri) bağlama ayrı bir adımdır.

## 8. Tamamlama (sahip kararı CP02-FINALIZATION-01)

Kabul edilen yürütme değişmez; tamamlama ürünleri ona SHA ile bağlı ayrı, yalnız-oluştur klasörlerdedir.

**Aylık ve yıllık ürünler** (`heat/cp02_temporal.py`,
`<veri kökü>/analysis_lab/HEAT/<şehir>/CP02/extensions/<run_id>/temporal-<kimlik>/`):

- Kaynak yalnız kabul edilen yürütmenin manifestle doğrulanmış sahne rasterleridir; kaynak arşiv yeniden okunmaz.
  Toplama `spectral_composite` içindeki AYNI fonksiyonlarla yapılır ve her karoda kabul edilmiş dönem ürünleri bit
  düzeyinde yeniden üretilir; tek hücre farkı → ret (`accepted_period_products_not_reproduced`).
- `monthly/<yıl>_<ay>_<INDEX>.tif` (piksel başına ay medyanı) + `monthly/support/..._support.tif`
  (`n_obs`, `low_support` = tek geçerli gözlem, rejim A/B/C/unknown sayıları).
- `annual/<yıl>_<INDEX>.tif` (tam sezon medyanı; üç ay şart, aksi NoData) + `annual/support/..._support.tif`
  (`complete_season`, `partial_season` — yalnız destek kanıtı, kısmi sezon değeri üretilmez — `n_obs`,
  `n_low_support_months`, rejim sayıları). Düşük destek tanımı kabul edilmiş dönem ürünüyle aynıdır; yeni eşik yok.
- `temporal_products.json`: köken (yürütme, manifest SHA, yöntem/tasarım SHA'ları, kod commit'i, uygulama özeti), her
  ürünün `downstream_restrictions` kaydı (tekil ay/yıl ürünü alan geneli kestirim değildir; eğilim ve fiziksel değişim
  yasak; rejimler arası karşılaştırma yalnız tüm rejim çiftleri V4 PASS ise).

**Sunum** (`presentation/heat_cp02.py`, politika `resources/heat_cp02_presentation.json`): dönem × indeks değer paftaları
ve dönem × indeks destek paftaları (`n_obs`, `n_complete_seasons`; SCE `heat_result` başvurusunda kayıtta bildirilmiş
adlı `layer` seçimi). Her indeks için sabit kuramsal aralık [-1, 1], merkez 0, dönemler arası ortak karşılaştırma grubu;
palet üç indeks için ColorBrewer `brbg` (kahverengi = çıplak/kuru/toprak, açık nötr = 0, mavi-yeşil = bitkili/nemli/su;
sahip tanımları NDVI kahverengi-nötr-yeşil, NDMI kuru-nötr-nemli, MNDWI toprak-nötr-mavi) — açık nötr merkezli ve SCE
palet QA'sını geçen tek denetlenmiş ıraksak tablo (cmcrameri broc/vik/bam `diverging_lightness_symmetry` denetiminden
kalır, roma merkezi yeşildir); indeksler lejant başlığıyla ayrılır;
sayımlar `batlow` ile sabit kuramsal üst sınıra kadar. Onaylı CP01 atlas kompozisyonu; başlıkta tarih/logo yok; statü
metni kaynak kayıttan türetilir (SCE yükseltmez). Stil 1.0.0 değişmez.

**Kabul kaydı ve karşılaştırma kapısı** (`heat/cp02_acceptance.py`): sahip kararı bir JSON dosyasından verilir (kodda
üretilmez). Yürütme manifest kimliği sahibin bağımsız olarak incelediği değer olarak verilir
(`--run-manifest-sha256`; diskten hesaplanıp güvenilmez): diskteki manifest bu kimlikle eşleşmeli, zorunlu üyeler
(`run_summary.json`, `evidence/results.json`, `evidence/scene_metrics.json`, `validation/V4_regime_consistency.json`)
doğrulanmalı ve sunum kaydı (sunum manifestinin üyesi olarak) aynı kaynak manifest kimliğine ve sunum kimliğine
bağlı olmalıdır; aksi halde kayıt geçişinden önce ret. Modül yürütmeyi, uzantıyı ve sunumu SHA ile doğrular; kabul edilmiş kayıtlardan
`thermalis.derived-restrictions/1` kısıt dosyasını (sahne, dönem, aylık, yıllık indeks rasterleri → rejimler, V4
durumları) türetir; `closure/cp02-acceptance-<tarih>.json` kaydını yalnız-oluştur yazar ve kabul kaydı girdisini
aday → teknik doğrulama → `accepted_with_limitations` olarak işler (köken: sunum ve uzantı kimlikleri).

**Tüketici** (kapalı-başarısız): türetilmiş pakette DATA kapısı `comparison_restricted` (CP02-C1). Tekil okuma serbesttir;
iki üyenin birlikte kullanımı yalnız `derived_package.authorize_comparison` (yerel) / `cloud.derived.authorize_comparison`
(yayımlanmış sürüm) ile karar verilir: eğilim/fiziksel değişim/nedensel atıf her zaman reddedilir; rejimler arası
karşılaştırma yalnız tüm çiftler V4 PASS ise; kapsam dışı üye, bilinmeyen rejim veya kurcalanmış kısıt → ret.

```
pixi run analysis heat cp02 temporal --city istanbul --run <run_id> --run-manifest-sha256 <sha>
pixi run analysis heat cp02 present --city istanbul --run <run_id>          # DATA API çalışır olmalı
pixi run analysis heat cp02 record-acceptance --city istanbul --run <run_id> --extension <temporal-…> \
    --presentation <pres-…> --decision-file <özel karar dosyası>
```
