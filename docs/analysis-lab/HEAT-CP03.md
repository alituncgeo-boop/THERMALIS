# HEAT CP03 — Thermal Time Series (CP03-METHOD-01)

> Durum: **kontrollü uygulama + salt okuma pilot.** Bağımsız inceleme `METHOD_CONDITIONAL_PASS` yalnız kontrollü
> uygulama ve pilot içindir. Tam bilimsel üretim, sahip kabulü, R2 yayını ve CP04 ayrı sahip kapıları ister.
> Gerçek raster pilot sonuçları ve parametre ayrıntıları özel rapordadır; bu belge yalnız sözleşmeyi tanımlar.

## Kaynaklar

- Ana yöntem metni: CP03 algoritması, K03 aday ölçütleri, T03.1–T03.6.
- Kalıcı kopya: `src/thermalis/analysis/heat/resources/cp03_protocol.json` (K03 değerleri salt okunur kopya; OD-C1…C8
  koşullu kararları).

## Modüller

| Modül | Sorumluluk |
| --- | --- |
| `st_regime.py` | ST işleme rejimi: `algorithm_surface_temperature` + `mtl_data_source_reanalysis`, açık takma ad tablosu, tam eşleşme; aksi `unknown` |
| `cp03_temporal.py` | gözlem tekilliği (yinelenen kimlik → ret; aynı tarih = tek gözlem), Q0/Q1/Q2 yığınları, aylık/yıllık/dönem (CP02 `spectral_composite` ile aynı fonksiyonlar), sabit ve hareketli referans, anomali, temporal P90, eğilim kapısı, yıllar arası yayılım |
| `cp03_trend.py` | mevsimsel Theil–Sen, mevsimsel Mann–Kendall (bağ düzeltmesi; Hirsch–Slack bağımlılık düzeltmesi ayrı raporlanır), Benjamini–Hochberg q |
| `cp03_unit.py` | örtüşme alanı ağırlıklı birim istatistikleri, kapsama kapısı, mekânsal P90 (temporal P90'dan ayrı) |
| `cp03.py` | kabul edilmiş CP01/CP00 girdilerinin doğrulanması (G-IN-1…4) ve dosya yazmayan pilot tanısı |

## Kurallar

- Girdi yalnız kayıttaki güncel kabul edilmiş CP01 yürütmesidir (manifest SHA = kayıt; üye SHA = manifest); CP01-G1
  hücreleri kabul edilmiş raster okuyucusunun `exclude_cells` kapısıyla dışlanır; alan CP00 `admin_union_domain`
  (OD-2 yetkili işlem).
- Tam yaz = Haziran, Temmuz, Ağustos aylık medyanlarının üçü de geçerli; kısmi sezon yalnız destek kanıtıdır.
- Dönem değeri tam sezon değerlerinin medyanıdır (her yıl bir kez). K03 sayısının altında değer NoData + neden kodu;
  eşik otomatik düşürülmez (statik test).
- Sabit referans 2022–2026 protokolden gelir, değişmez (T03.6); hareketli referans kendi yıllarını taşıyan ayrı üründür.
- Anomali aynı takvim ayının referansını kullanır (T03.4). Türdeşliği kanıtlanmamış rejimleri karıştıran anomali ve
  eğilim değerleri alıkonur (OD-C3); varsayılan türdeşlik kanıtı yoktur.
- Eğilim kapısı (OD-C2 tutucu): ≥10 tam yaz yılı, iki uç 3 yıllık pencerede ≥1 tam yaz yılı ve rejim türdeşliği.
- CP03-D (temsil tanısı) CP06 kabul edilene kadar NOT_RUN / BLOCKED_BY_DEPENDENCY.
- Geri alım belirsizliği yayılmaz (`NOT_PROPAGATED`) ve örnekleme değişkenliğiyle (yıllar arası IQR) birleştirilmez.
- Landsat TIRS ısıl verisi 100 m'de alınır, 30 m ızgarada dağıtılır; 30 m hücreler bağımsız ısıl ölçüm değildir.

## Açık

- Üretim yürütücüsü (raster çıktıları, manifest, kayıt girdisi), `checkpoint_implementations.json` CP03 bildirimi
  (PKG-02 birleştirildikten sonra) ve SCE harita politikası (OD-C5/OD-C6) sonraki iş paketidir.
- Birim istatistikleri için hücre–birim örtüşme ağırlıkları henüz üretilmiyor.
