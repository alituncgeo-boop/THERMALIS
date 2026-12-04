# HEAT CP00 → THERMALIS DATA devri (son hâli, 2026-12-03)

> ANALYSIS LAB tarafından doğrulanmış bulgular ve gereksinimler; sahip kararı OD-8 ile önceliklendirme **onaylandı**.
> **DATA kayıtları, kaynak yükleri, erişim sınıfları ve bulut yapılandırması değiştirilmedi; bu işler bu ANALYSIS LAB
> branch'inde uygulanmaz.** Bu belge açık repoya uygundur: kısıtlı özellik kimlikleri ve geometriler yalnız yerel, yetkili
> CP00 kanıtındadır (`<veri kökü>/analysis_lab/HEAT/istanbul/CP00/runs/<run_id>/evidence/data_handoff.json`, RESTRICTED;
> kapanış yürütmesi `cp00-20261203T061724Z-827521`).

## Özet (öncelik sırası; engellenen aile sayısı CP00 hazırlık matrisinden)

| # | Konu | Tür | Gerekli eylem (DATA / sahip) | Etkilenen checkpoint'ler |
| --- | --- | --- | --- | --- |
| 1 | Tarihsel arazi örtüsü | eksik kaynak | GLC_FCS30D 2013–2022 ve/veya Esri/IO 2017–2025 edinimi ve yayımı (sahip kararı; otomatik edinim yok) | CP07, CP09 (tamamı), CP11-A → CP11-B, CP13, CP14-C, CP15-B, CP17, CP18-A/D — 20 aile |
| 2 | MODIS, Sentinel-3, ERA5 okuyucuları | okuyucu (veri MEVCUT) | Yapılandırılmış bilimsel okuyucu (GeoTIFF dizini, ZIP/NetCDF, NetCDF-4) | CP04, CP05, CP09/CP10 kaba dallar, CP20, CP21, CP23 bölgesel UTCI dalı — 9 + 9 aile |
| 3 | SES alan anlamları | anlam doğrulaması | HD12 SES/eğitim/kiracılık alanlarının tanım ve birim belgesi | CP13 sosyal bileşen ve bağlı aileler |
| 4 | Bağımsız meteorolojik doğrulama | eksik kaynak | Metadata'sı doğrulanmış bağımsız 2 m istasyon gözlemleri (yükseklik, koruma, yerleşim/yer değişikliği geçmişi, ERA5 asimilasyonundan bağımsızlık) | CP22, CP23 doğrulaması; CP15-A ve CP19-C doğrulama engelleri ayrıca |
| 5 | Diğer eksik bilimsel girdiler | eksik kaynak | Yol ağı, sert zemin, Sentinel-2 2026 + MTD, bağımsız ince ölçekli termal referans, yerel radyant ortam (Tmrt), sağlık/aktivite/işletme verisi, havza sınırları, PROTECT tüketici şeması | CP08 yol, CP12-B, CP02-S2, CP21, CP23 yerel model, CP18/CP19 bağlı aileler |
| 6 | Bağımsız kara/su sınıflaması | eksik kaynak | Yayımlanmış su/kara maskesi (ör. Copernicus DEM WBM'nin DATA bileşeni olarak) | Geçici kara sınıfını tüketen tüm aileler (OD-4; CP08, CP09, CP10, CP14 maskeleri) |
| 7 | ITRF96 çerçeve ve koordinat epoku | jeodezik kanıt | İBB CBS/MAKS'tan gerçekleştirim + koordinat epoku belgesi veya her iki sistemde koordinatı bilinen bağımsız kontrol noktaları (+ gerekirse hız modeli) | OD-2: çapraz-CRS işlem yapan 30 aile ve onlardan türeyen toplam 46 aile (kabul tavanı `INSUFFICIENT_EVIDENCE`) |
| 8 | Metadata düzeltmeleri D1–D5 | DATA kaydı | Aşağıdaki tablo | ilgili koleksiyonların tüketicileri |

## 1. Doğrulanmış metadata tutarsızlıkları

| # | Koleksiyon | Bulgu | Gerekli eylem | Kanıt |
| --- | --- | --- | --- | --- |
| D1 | HD21_AIR_QUALITY | 57 bileşenin tamamı `observation_period 2017-05-31 – 2026-08-31, continuous` beyan ediyor; gerçek satırlar yalnız **2017, 2018, 2024, 2025, 2026** yıllarında (2019–2023 yok); **14 bileşen veri satırı içermiyor**. | Zaman özetini gerçek kapsama göre düzelt (süreksiz); boş bileşenleri işaretle veya gerekçelendir | Tüm bileşenlerin `datetime` sütunu sayıldı (salt okunur) |
| D2 | HD12_POPULATION_DEMOGRAPHICS | Koleksiyon zaman özeti `2021–2025, single_date`; bileşenler farklı: IPA 2021 (SOURCE_DECLARED), ilçe GDB 2025 (INFERRED_CORROBORATED), mahalle GDB yılı UNKNOWN. Tek referans tarih yok. | Bileşen başına referans yılı; koleksiyon özetini karma olarak beyan et | Bileşen tanımlayıcıları |
| D3 | HD08_COPERNICUS_DSM | `ISTANBUL_TERRAIN_30M` tanımlayıcısında CRS yok; GeoTIFF başlığı ITRF96 TM30 (yönetim CRS'i ile anlamsal olarak özdeş). `…_UTM35N` adlı ara ürünün adı CRS'i göstermez. | Tanımlayıcıya CRS ekle; ara ürün adını/açıklamasını düzelt | CP00 CRS-12 |
| D4 | HD10_GREEN_INFRASTRUCTURE / WATER_BODIES | Yinelenen göl poligonları: Küçükçekmece (örtüşme 16,33 km²), Kamil Abduş (0,89 km²). Brüt poligon toplamı 134,75 km², tekil birleşim 117,54 km² (fark 17,21 km² = ikili örtüşme toplamı). | Yinelenen kayıtları ayıkla veya gerekçelendir | CP00 DOM-02, `inland_water_relationship` |
| D5 | HD01_ADMIN_BOUNDARIES | DATA QA kaydında olmayan 34 ebeveyn dışı mahalle bulgusu (1,0–100,3 m², toplam 426 m²): 21 şehir sınırı ötesi, 8 komşu ilçeye taşan, 4 XY toleransı altı, 2 karma; yay doğrusallaştırmasına duyarsız (gerçek kaynak sınır tutarsızlığı). Kayıttaki bulgular birebir yeniden üretildi. | QA kaydını genişlet; kaynak sağlayıcıyla sınır uzlaştırması (ANALYSIS LAB alan atamaz, sınır değiştirmez — OD-7) | CP00 ADM-04/ADM-08 (kimlikler kısıtlı kanıtta) |

## 2. Okuyucu gereksinimleri (veri MEVCUT; eksik veri değildir)

| Kaynak | Biçim | Etki |
| --- | --- | --- |
| HD04 MODIS MOD11A2/MYD11A2 | GeoTIFF dizini (FILE_ARCHIVE) | CP04 ve tüm kaba-sensör dalları (9 aile) |
| HD04 Sentinel-3 SLSTR (modern + 2016–17) | ZIP / NetCDF (FILE_ARCHIVE) | CP05, CP09/10 kaba dallar, CP20/21 |
| HD06_ERA5_HEAT | NetCDF-4 (FILE_ARCHIVE) | CP23 bölgesel UTCI dalı; değişken düzeyi iddialar ANALYSIS LAB'da bağımsız yeniden doğrulanamadı (ortamda netCDF/HDF5 sürücüsü yok) |
| HD06_ERA5_RADIATION | ZIP içinde NetCDF (FILE_ARCHIVE) | CP23 yerel model için bölgesel zorlayıcı (isteğe bağlı); saatlik birikimli J m⁻² (anlık W m⁻² değil) |

## 3. Bilinen sınırlamalar (DATA eylemi gerektirmeyen, korunacak)

- HD05 IEM ASOS: 4 havalimanı METAR istasyonu; 1 °C çözünürlük, `M` eksik kodu, deniz seviyesi basıncı tamamen eksik;
  sensör yüksekliği/koruma/yer değişikliği geçmişi yok. **Girdi verisidir, bağımsız doğrulama değildir.**
- ERA5-HEAT / radyasyon: yeniden analiz; kent ölçeği değil; ERA5T durumu kodlanmamış.

## 4. Jeodezik kanıt talebi (OD-2)

ITRF96 TM30 verisinin gerçekleştirim ve **koordinat epoku** belgesi (İBB CBS/MAKS) veya her iki sistemde koordinatı bilinen
bağımsız kontrol noktaları (+ gerekirse hız modeli). Bu olmadan yerel vektör ↔ Landsat (EPSG:32635) dönüşümü yalnız
ballpark'tır; ilgili aileler kabul kapısında `INSUFFICIENT_EVIDENCE` tavanında kalır ve sahip onayı alamaz.

## 5. Doğrulanmış kıyı çizgisi (SCE sahip kabulü, 2026-12-04)

Kartografik motor (SCE) kabulü sırasında kayıt altına alındı; DATA eylemi gerektirir, ANALYSIS LAB uygulamaz.

| Gereksinim | Ayrıntı |
| --- | --- |
| Eksik | Doğrulanmış kara/deniz kıyı çizgisi. HD10 deniz poligonları DATA tanımlayıcısının `spatial_extent` kapsamında düz kenarla kesilir (Karadeniz ~184 km ve ~42 km, Marmara ~161 km); kapsam dışı alan paftada "No context data (outside source coverage)" olarak gösterilir. |
| Kaynak koşulları | Lisansı belgelenmiş (yeniden dağıtım ve türev koşulları dahil), sağlayıcısı ve üretim tarihi bilinen, ölçeği/konumsal doğruluğu beyan edilmiş kıyı/deniz kaynağı. |
| Jeodezik koşullar | Yönetim CRS'iyle (ITRF96 TM30) **aynı datumda** veya OD-2 kanıtıyla (gerçekleştirim + koordinat epoku, gerekirse hız modeli) bilinen doğruluklu, ballpark olmayan dönüşümle bağlanabilir; dikey referans (ortometrik / elipsoidal) beyan edilmiş. |
| Kullanılmayacaklar | Natural Earth yalnız kartografik bağlamdır; maske, kıyı çizgisi veya kara/su sınıflaması olarak kullanılmaz. Kıyı tamamlanmaz, uydurulmaz. |
| Etki | Kıyı bağlamı tam paftalar; #6 bağımsız kara/su sınıflamasıyla birlikte değerlendirilebilir. |
