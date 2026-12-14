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

## Durum sözlüğü ve tahmin büyüklükleri (R1 incelemesi)

- `K03_ELIGIBLE_DESCRIPTIVE`: piksel desteği K03 sayısını karşılayan dönem değeri — betimsel, destek sınırlı; aksi
  belirtilmedikçe birden çok işleme rejimi içerir. **Yayın yetkisi değildir** (`NOT_AUTHORIZED`).
- `WITHHELD_CROSS_REGIME`: türdeşlik kanıtlanmadığı veya rejim üst verisi bilinmediği için verilmeyen anomali/eğilim.
  Yalnız `unknown` içeren piksel de alıkonur; geçerli rejim kanıtı olmayan veya tanımsız rejim biti taşıyan piksel de
  alıkonur (rejim bit kümesi daraltılmadan önce kaynak genişliğinde doğrulanır; tamsayı dışı girdi reddedilir).
  Gerçek girdi pilotu (`pilot()`) çağıranın türdeşlik geçersiz kılmasını reddeder; yetkili ve sürüme bağlı
  bir türdeşlik kanıt kaydı yoktur.
- CP01-G1 hücreleri maskeden değil, kabul edilmiş CP01 girdisinin SHA bağlı kapı kayıtlarından okunur; kabul edilmiş
  maske = yerel geçersizlik ∪ listelenen hücreler olmalıdır (aksi → ret).
- OD-C9 ve OD-C10 iki ayrı durumla kaydedilir: **sahibin koşullu yanıtı** vardır (`conditional_method_response`;
  kaynak: sahip yanıtı, CP03 OD-C9/C10, 2026-12-14, özel kayıtta; PR #43 yorumu 7714270909 ile teyit; bağımsız nihai
  incelemeye tabi); **nihai yetki yoktur** (`final_authorization: null`),
  durum `CONDITIONAL_PENDING_FINAL_REVIEW`. Engelledikleri yayın (`blocks`) korunur. CP02-METHOD-01 D7/D9 yalnız
  ilgili emsaldir, CP03 için yetki sayılmaz.
- Ay referansı (OD-C9, **sahip incelemesi bekliyor**): referans yıllarındaki geçerli M(y',m) medyanı; destek kapısı
  dönemin yıllık K03 tam yaz sayısı. Ana yöntem metni ay/alan desteğini pilotta değerlendirilecek bırakır; ay düzeyine
  özgü eşik uydurulmadı. Katkı veren yıl sayısı raporlanır.
- Temporal P90 (OD-C10, **sahip incelemesi bekliyor**): geçerli açık gün gözlemlerinin dağılımı (tarih ağırlıklı, yıl
  dengeli değil); katkı veren yıl sayısı ve baskın yıl payı raporlanır.
- Pencere okuyucu, kabul edilmiş raster okuyucusunun geçerlilik kuralını (maske bandı, bant NoData, NaN) uygular; her
  karo kabul edilmiş okuyucunun karo özetiyle (geçerlilik deseni + geçerli değer baytları) karşılaştırılır, uyuşmazlık
  → ret.

## Açık

- Üretim yürütücüsü (raster çıktıları, manifest, kayıt girdisi), `checkpoint_implementations.json` CP03 bildirimi
  (PKG-02 birleştirildikten sonra) ve SCE harita politikası (OD-C5/OD-C6) sonraki iş paketidir.
- Birim istatistikleri için hücre–birim örtüşme ağırlıkları henüz üretilmiyor.
