# ANALYSIS LAB — HEAT: operatör kararları

> Sahibi: ANALYSIS LAB oturumu. Yöntem operatör tarafından verildikçe bu belge aşama aşama genişler.
> Durum (2026-12-02): yöntem verildi — *THERMALIS_HEAT_MASTER_SCIENTIFIC_METHODOLOGY* (30.11.2026, CP00–CP23).
> **CP00 kapatıldı — sahip koşullu kabulü (2026-12-03)** ([HEAT-CP00.md](HEAT-CP00.md) §6); kabul kaydında güncel CP00
> girdisi. CP01 üretim kararları verildi (2026-12-07); kalıcı üretim yürütmesi sahip yetkisini bekliyor
> ([HEAT-CP01.md](HEAT-CP01.md) §9, [EXECUTION.md](EXECUTION.md)); CP02 Landsat dalı uygulandı ([HEAT-CP02.md](HEAT-CP02.md)); CP03–CP23 bilimsel kodu yok.

## Onaylanmış kararlar

1. HEAT, operatörün vereceği **tamamen yeni** bir bilimsel yöntemle geliştirilir.
2. Önceki analiz motorları ve yöntemleri yeniden **kullanılmaz**.
3. Geliştirme **aşama aşama** ilerler.
4. Tamamlanan her bilimsel aşama **gerçek veriyle** çalıştırılır.
5. Türkçe ve İngilizce çıktılar **aynı bilimsel hesaptan** üretilir (iki ayrı hesap yok).
6. Bilimsel sonuçlar R2'de HEAT altında kalıcı yayımlanmadan önce operatörün **açık onayını** gerektirir.
7. Kesin girdi sürümleri, içerik kimlikleri, yöntem sürümü, parametreler ve soy (provenance) **iz sürülebilir** olmalıdır
   (bkz. [../analysis-lab-integration.md](../analysis-lab-integration.md) §4).
8. Ayrı bir toplu mekânsal uyumlaştırma projesi **yapılmaz**; gerekli dönüşümler yöntemin kendi aşamasında, kaynak
   değiştirilmeden yapılır.
9. Kaynak bilimsel yükler ve değişmez sürümler **değişmez**.
10. HEAT etiketleri yalnız mevcut girdi envanterini gösterir; otomatik bilimsel uygunluk veya aşamaya özgü gereklilik
    anlamına gelmez.
11. Yöntem verilmeden bilimsel algoritma **uygulanmaz**.
12. Tüm checkpoint haritaları ortak **Scientific Cartographic Engine** ile üretilir (stil `SCIENTIFIC_ATLAS_V1` 1.0.0,
    sahip kabulü 2026-12-04); checkpoint'e özgü ayrı render kodu yazılmaz. Arayüz ve gereksinimler:
    [cartography/README.md](cartography/README.md) "HEAT checkpoint'leri (CP01 ve sonrası) için zorunlu kullanım".

## Aşamalar

Yöntem 24 checkpoint tanımlar (CP00–CP19 ana hat; CP20–CP23 ileri araştırma; CP16 bağımsız; CP15 koşullu). Yürütme
sırası numaraya değil bağımlılığa göredir (`src/thermalis/analysis/heat/resources/methodology.json`).

| Checkpoint | Durum | Belge |
| --- | --- | --- |
| CP00 Scientific Foundation | Kapatıldı: TECHNICAL_PASS; **sahip koşullu kabulü** (OD-1…OD-9; OD-2 kapanışta çözülmemiş, Q3 `INSUFFICIENT_EVIDENCE`); 2026-12-07: OD-2 v2 `ACCEPTED_FIT_FOR_PURPOSE` (yalnız kent ölçeği termal haritalama; aile yükseltmesi yok); yayın yok | [HEAT-CP00.md](HEAT-CP00.md), [DATA devri](HEAT-CP00-DATA-HANDOFF.md) |
| CP01 Landsat LST | Uygulandı; Kapı 1 sahip kararları CP01-D1…D4 kayıtlı (Q0 kanonik, tek ürün dışlaması, korunan sınırlılıklar, 15–55 °C gösterim); üretim kipi hazır, **kalıcı üretim yürütmesi sahip yetkisini bekliyor**; kabul edilmiş CP01 sonucu yok; yayın yok | [HEAT-CP01.md](HEAT-CP01.md), [EXECUTION.md](EXECUTION.md) |
| CP02 Spectral Environment | Landsat dalı uygulandı (sahip yöntem onayı CP02-METHOD-01; parametreler özel kayıtta); aday üretim + önceden kayıtlı tutarlılık tanıları; sahip kabulü yok; yayın yok; Sentinel-2 dalı BLOKE | [HEAT-CP02.md](HEAT-CP02.md) |
| CP03 Thermal Time Series | CP03-METHOD-01 (bağımsız inceleme METHOD_CONDITIONAL_PASS; yalnız kontrollü uygulama + pilot): çekirdek modüller ve salt okuma pilot; üretim, kabul, yayın yok; CP03-D CP06'yı bekliyor | [HEAT-CP03.md](HEAT-CP03.md) |
| CP04–CP23 | Uygulanmadı (NOT_RUN); hazırlık ve kabul tavanları CP00 `data_readiness.csv`; kabul kapıları `result_record` tarafından zorlanır | — |

Her yeni checkpoint için eklenecek: amaç, girdi bileşenleri (kimlik + sürüm), yönteme özgü veri gereklilikleri,
parametreler, doğrulama ölçütleri, çıktılar (TR/EN; haritalar SCE MapSpec'leriyle), gerçek veri çalıştırma kaydı,
operatör onayı.
