# HEAT CP00 → THERMALIS DATA devri (2026-12-02)

> ANALYSIS LAB tarafından doğrulanmış bulgular ve gereksinimler. **DATA kayıtları, kaynak yükleri, erişim sınıfları ve bulut
> yapılandırması değiştirilmedi.** Kısıtlı özellik kimlikleri yalnız yerel CP00 kanıtındadır
> (`<veri kökü>/analysis_lab/HEAT/istanbul/CP00/runs/<run_id>/evidence/data_handoff.json`, RESTRICTED).

## 1. Doğrulanmış metadata tutarsızlıkları

| # | Koleksiyon | Bulgu | Kanıt |
| --- | --- | --- | --- |
| D1 | HD21_AIR_QUALITY | 57 bileşenin tamamı `observation_period 2017-05-31 – 2026-08-31, continuous` beyan ediyor; gerçek satırlar yalnız **2017, 2018, 2024, 2025, 2026** yıllarında (2019–2023 yok); **14 bileşen veri satırı içermiyor**. | Tüm bileşenlerin `datetime` sütunu sayıldı (salt okunur) |
| D2 | HD12_POPULATION_DEMOGRAPHICS | Koleksiyon düzeyi zaman özeti `2021–2025, single_date`; bileşenler farklı: IPA 2021 (SOURCE_DECLARED), ilçe GDB 2025 (INFERRED_CORROBORATED), mahalle GDB yılı UNKNOWN. Tek bir referans tarih değil. | Bileşen tanımlayıcıları |
| D3 | HD08_COPERNICUS_DSM | `ISTANBUL_TERRAIN_30M` tanımlayıcısında CRS yok; GeoTIFF başlığı ITRF96 TM30 (yönetim CRS'i ile anlamsal olarak özdeş). `…_UTM35N` adlı ara ürünün adı CRS'i göstermez. | CP00 CRS-12 |
| D4 | HD10_GREEN_INFRASTRUCTURE / WATER_BODIES | Yinelenen göl poligonları: Küçükçekmece (örtüşme 16,33 km²), Kamil Abduş (0,89 km²). Poligon toplamı 134,7 km², birleşim 117,5 km². | CP00 `inland_water_relationship.overlapping_water_polygons` |
| D5 | HD01_ADMIN_BOUNDARIES | DATA QA kaydında olmayan 34 ebeveyn dışı mahalle bulgusu (1,0–100,3 m², toplam 426 m²): 21 şehir sınırı ötesi, 8 komşu ilçeye taşan, 4 XY toleransı altı, 2 karma; yay doğrusallaştırmasına duyarsız (gerçek kaynak sınır tutarsızlığı). Kayıttaki bulgular birebir yeniden üretildi. | CP00 ADM-04/ADM-08 (kimlikler kısıtlı kanıtta) |

## 2. Okuyucu gereksinimleri (veri MEVCUT; eksik veri değildir)

| Kaynak | Biçim | Etki |
| --- | --- | --- |
| HD04 MODIS MOD11A2/MYD11A2 | GeoTIFF dizini (FILE_ARCHIVE) | CP04 ve tüm kaba-sensör dalları (9 aile) |
| HD04 Sentinel-3 SLSTR (modern + 2016–17) | ZIP / NetCDF (FILE_ARCHIVE) | CP05, CP09/10 kaba dallar, CP20/21 |
| HD06_ERA5_HEAT | NetCDF-4 (FILE_ARCHIVE) | CP23 bölgesel UTCI dalı; değişken düzeyi iddialar ANALYSIS LAB'da bağımsız yeniden doğrulanamadı (ortamda netCDF/HDF5 sürücüsü yok) |
| HD06_ERA5_RADIATION | ZIP içinde NetCDF (FILE_ARCHIVE) | CP23 yerel model için bölgesel zorlayıcı (isteğe bağlı) |

## 3. Eksik kaynaklar (öncelik: engellenen sonuç ailesi sayısı)

1. **Tarihsel arazi örtüsü** (GLC_FCS30D 2013–2022 ve/veya Esri/IO 2017–2025) — 20 aile: CP07, **CP09 tamamı**, CP11-A
   (birincil 2021 yerleşim maskesi) → CP11-B, CP13, CP14-C, CP15-B, CP17, CP18-A/D.
2. HD04 yapılandırılmış okuyucusu (yukarıda) — 9 + 9 aile.
3. SES/eğitim/kiracılık alan anlamları (HD12) — CP13-sosyal ve bağlı aileler (doğrulama).
4. Bağımsız, metadata'sı doğrulanmış 2 m istasyon gözlemleri (yükseklik, koruma, yerleşim, ERA5 asimilasyonundan
   bağımsızlık) — CP22/CP23 doğrulaması. HD05 (4 havalimanı METAR istasyonu) girdi verisidir, bağımsız doğrulama değildir.
5. Yol ağı (CP08-yol, CP12-B), sert zemin (CP08), Sentinel-2 2026 + MTD (CP02-S2), bağımsız ince termal referans (CP21),
   yerel radyant ortam / Tmrt (CP23), sağlık/aktivite/işletme verisi, havza sınırları, PROTECT tüketici şeması.
6. **Su/kara maskesi** (ör. Copernicus DEM WBM'nin DATA bileşeni olarak yayımlanması) — geçici kara sınıfının doğrulanması.

## 4. Jeodezik kanıt talebi

ITRF96 TM30 verisinin gerçekleştirim ve **koordinat epoku** belgesi (İBB CBS/MAKS) veya her iki sistemde koordinatı bilinen
bağımsız kontrol noktaları (+ gerekirse hız modeli). Bu olmadan yerel vektör ↔ Landsat (EPSG:32635) dönüşümü yalnız
ballpark'tır ve 30 çapraz-CRS sonuç ailesi bilimsel kabul alamaz.
