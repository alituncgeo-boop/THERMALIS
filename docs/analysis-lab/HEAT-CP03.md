# HEAT CP03 — Thermal Time Series (CP03-METHOD-01)

> Durum: **kontrollü uygulama + salt okuma pilot + üretim yürütücüsü (CP03-PROD-AUTH-01).** Betimsel A1–A8 üretimi
> yürütücünün bağımsız teknik kabulüne bağlıdır. Sahip kabulü, kayıt girdisi, R2 yayını ve CP04 ayrı sahip kapıları
> ister. Gerçek raster sonuçları ve parametre ayrıntıları özel rapordadır; bu belge yalnız sözleşmeyi tanımlar.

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

## Üretim yürütücüsü (CP03-PROD-AUTH-01)

Sahip kararı CP03-PROD-AUTH-01 (2026-12-15): üretim yürütücüsünün geliştirilmesi onaylı (D2); A1–A8 üretimi yürütücünün
bağımsız teknik kabulüne ve tüm önkoşullara bağlı (D3). Kayıt girdisi, R2 yayını ve erişim değişikliği **onaylı değil** (D8).
Ürün eşlemesi ve engelli işler `resources/cp03_production.json` içindedir.

| Modül | Sorumluluk |
| --- | --- |
| `cp03_production.py` | `CP03ProductionRun`: girdiler `resolve_inputs` ile; hesap `run_pilot(..., tile_sink=...)` ile pilotla AYNI yol (toplu sayımlar ve rasterler tek geçişte aynı dizilerden); COG yazımı, örtüşme ağırlıkları, sonuç kayıtları, doğrulama, manifest |
| `presentation/heat_cp03.py` | SCE dönem LST paftaları + Q0 tam yaz sayısı paftaları (TR/EN) |

- Ürünler: A1–A5 Q0 dönem medyanları (sabit referans ≥4/5, sabit referans duyarlılığı 5/5, son hareketli referans
  penceresi, uzun dönem ≥8/14, PROTECT ≥6/10 — sayılar yalnız protokol K03'ünden), A6 aylık M(y,m) + tam yaz M(y)
  (kısmi yaz yalnız `summer_status` durumudur, değer taşımaz), A7 eşlik katmanları (her dönem ürününün
  `_support.tif` dosyası: neden kodu, tam/kısmi yaz sayısı, gözlem sayısı, düşük destekli ay, rejim başına gözlem,
  rejim sayısı, katkı veren yıl bit maskesi), A8 Q1 duyarlılığı (sabit referans, uzun dönem, PROTECT; ayrı kimlik).
- Engelli (üretilmez): anomali değerleri ve haritaları (OD-C9 koşullu, D5), eğilim, Q2 dönem ürünleri, CP03-D, birim
  istatistikleri (CP03.unit kapısı `INSUFFICIENT_EVIDENCE`), CP04. Temporal P90 yalnız `diagnostics/` altında **özel
  tanıdır** (D6): sonuç kaydı yoktur, manifestte `PRIVATE_DIAGNOSTIC_NOT_FOR_PUBLICATION` sınıfıyla işaretlenir.
- Hücre–birim örtüşme ağırlıkları (`unit_weights/<katman>.parquet`; mahalle ve ilçe): OD-2 yetkili işlemiyle ızgara
  CRS'ine taşınan birim poligonu ile her hücrenin kesin düzlemsel kesişim alanı (m²). İç hücreler (merkezi, yarım
  köşegen + 0,5 m içeri çekilmiş poligonda) tam hücre alanını taşır; sınır hücreleri kesin kesişimle hesaplanır.
  Doğrulama: birim başına alan kapanışı ≤ 1e-6, her ağırlık ≤ hücre alanı, her alan hücresi ağırlıklı. Birim
  istatistiği üretilmez.
- Rasterler kayıpsız DEFLATE COG, genel görünüm yok (değer/sayım yeniden örneklenmez); float32 NoData NaN, sayımlar
  uint16 NoData 65535. Geçici dosya + `os.replace`; manifest her dosyanın SHA-256'sını taşır.
- Üretim kipi temiz git çalışma ağacı ister (kirli → `production_requires_clean_git_tree`); commit özet ve manifestte.
- Doğrulama (`evidence/checks.json`): P01 girdi kapıları, P02 karo özetleri, P03 V01–V10 (üretim toplayıcısında),
  P04 kayıtlı pilotla birebir toplu sayım karşılaştırması (`--reference-pilot`), R01 ızgara/CRS/NoData, R02 COG, R03
  raster geri okuma = toplu sayımlar ve alan dışı tam NoData, P05 eşikler = protokol, P06 engelli ürün yok, P07 git,
  P08 ağırlıklar, P09 yayın/kayıt yok.
- V10 (sahip kararı 2026-12-16, zorunlu): yayımlanan her dönem değerinin rejim bilgisi geçerli (en az bir tanımlı
  rejim, `unknown` gözlem yok, histogram = yayımlanan), dönemin kaynak sahneleriyle tutarlı (kaynakta olmayan rejim veya
  kaynaktan fazla rejim yok) ve kısıtlar korunmuş (türdeşlik kanıtı boş → rejimler arası anomali/eğilim alıkonur).
  Çok rejimlilik ZORUNLU DEĞİLDİR: K03'ü tek rejimle karşılayan betimsel değer geçerlidir; bileşim yalnız tanısaldır.
  `verify` eksik/boş envanteri reddeder; sonuç kimliği kabul edilmiş CP00/CP01 girdilerine, alan maskesine ve
  CP01-G1 hücrelerine bağlıdır.
- Komutlar: `pixi run analysis heat cp03 run --reference-pilot <json>`, `pixi run analysis heat cp03 present --run
  <RUN_ID>`, `pixi run analysis heat cp03 verify --run <RUN_ID>`.

### Harita gösterimi (D4)

Tüm CP03 dönem LST paftaları sabit **15–55 °C** gösterim aralığını paylaşır (inferno, SCE stil 1.0.0). Bilimsel raster
değerleri kırpılmaz veya değiştirilmez; aralık dışındaki hücreler uç renklerle çizilir (`extend_end_colors`, lejant
üçgenleri) ve sayıları `evidence/value_ranges.json` ile sunum kaydında raporlanır. Politika:
`presentation/resources/heat_cp03_presentation.json`.

### Bildirim ve PR #35 bağımlılığı

`checkpoint_implementations.json` CP03 bildirimi, `main`'deki mevcut şemaya (yayın `NOT_AUTHORIZED`) PR #35'ten
bağımsız olarak eklenir; #35 birleştirilirse CP02 girdisiyle oluşacak metin çakışması yalnız iki bildirimin yan yana
konmasıyla çözülür. Bu PR #35'i birleştirmez ve onun için yetki sayılmaz.

## Açık

- A1–A8'in gerçek veriyle üretimi, yürütücünün bağımsız teknik kabulünden sonra yapılır; sonuçlar ve QA kanıtı özel
  teslim paketindedir. Kayıt girdisi ve yayın ayrı sahip kararı ister.
- A6 aylık/yıllık ürünler için harita serisi bu politika sürümünde çizilmez (veri olarak teslim edilir).

## Özel arşiv kapsamı

HEAT İstanbul için kabul edilen çalışmanın kaynak manifesti tanısal dosyalar dahil bütünüyle doğrulanır.
Koleksiyon seçimi D03 kapsamındaki 20 raster, iki geometrik ağırlık tablosu ve sekiz raporla sınırlıdır.
Kaynak manifesti izlenebilirlik için korunur. Özel P90 rasteri ve tanısal dağılımı içeren aggregate_counts.json
koleksiyon üyesi değildir. Geometrik ağırlıklar sıcaklık istatistiği sağlamaz.
Kabul kaydının sunum, çalışma, sınırlama ve tam üye listesi bağları zorunludur. Tüm rasterler karşılaştırma
kapısı altındadır. Kayıt, aktarım, yayın ve erişim ayrı denetlenir. Plan oluşturmak aktarım yapmaz.
