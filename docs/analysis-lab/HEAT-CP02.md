# HEAT CP02 — Spectral Environment (Landsat dalı)

> Durum: **uygulandı (aday üretim + önceden kayıtlı tutarlılık tanıları)**; bilimsel statü `EXPERIMENTAL`, sahip kabulü
> yok, yayın yok. Sentinel-2 dalı (`CP02.s2_spectral`) **BLOKE**: DATA'da MTD meta verili S2 L2A koleksiyonu yok.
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
- Checkpoint kayıt defterine (UI işleri) bağlama, SCE haritaları ve kabul kaydı sonraki adımlardır.
