# ANALYSIS LAB — HEAT: operatör kararları

> Sahibi: ANALYSIS LAB oturumu. Yöntem operatör tarafından verildikçe bu belge aşama aşama genişler.
> Yöntem: *THERMALIS_HEAT_MASTER_SCIENTIFIC_METHODOLOGY* (30.11.2026, CP00–CP23).
> **Aşağıdaki durum tablosu bir anlık görüntüdür (2026-12-14)**; kaynağı kabul edilmiş sonuç kaydı (v15) ve DATA
> türetilmiş yayın defteridir. Canlı durum için belge değil kayıt ve API esas alınır
> (`/api/analysis/v1/heat/{city}/registry`, `/api/data/v1/catalog/collections`).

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
| CP00 Scientific Foundation | Kayıt: `accepted_with_limitations` (güncel girdi `cp00-20261203T061724Z-827521`; sahip koşullu kabulü, OD-1…OD-9; OD-2 v2 `ACCEPTED_FIT_FOR_PURPOSE`, yalnız kent ölçeği termal haritalama); türetilmiş yayın `THERMALIS_DERIVED/HEAT_CP00/ISTANBUL` 1.0.0 RESTRICTED (2026-12-12) | [HEAT-CP00.md](HEAT-CP00.md), [DATA devri](HEAT-CP00-DATA-HANDOFF.md) |
| CP01 Landsat LST | Kayıt: `accepted_with_limitations` (güncel girdi `cp01-20261208T131212Z-b94a6d`; sahip kararları CP01-D1…D5, CP01-G1 aşağı akış kapısı); türetilmiş yayın `THERMALIS_DERIVED/HEAT_CP01/ISTANBUL` 1.0.0 RESTRICTED (2026-12-12) | [HEAT-CP01.md](HEAT-CP01.md), [EXECUTION.md](EXECUTION.md) |
| CP02 Spectral Environment | Kayıt: `accepted_with_limitations` (güncel girdi `cp02-20261213T082319Z-966c42`; Landsat dalı; eğilim ve fiziksel değişim çıkarımı yasak, rejimler arası karşılaştırma kapısı); türetilmiş yayın `THERMALIS_DERIVED/HEAT_CP02/ISTANBUL` 1.0.0 RESTRICTED (2026-12-13); Sentinel-2 dalı BLOKE | [HEAT-CP02.md](HEAT-CP02.md) |
| CP03 Thermal Time Series | CP03-METHOD-01 çekirdek + salt okuma pilot; CP03-PROD-AUTH-01 üretim yürütücüsü (betimsel A1–A8, eşlik katmanları, hücre–birim örtüşme ağırlıkları, SCE 15–55 °C paftaları); A1–A8 üretimi yürütücünün bağımsız teknik kabulüne bağlı; kabul, kayıt, yayın yok; anomali/eğilim/temporal P90 ürünü/Q2/birim istatistiği engelli; CP03-D CP06'yı bekliyor | [HEAT-CP03.md](HEAT-CP03.md) |
| CP04–CP23 | Uygulanmadı (NOT_RUN); hazırlık ve kabul tavanları CP00 `data_readiness.csv`; kabul kapıları `result_record` tarafından zorlanır | — |

Her yeni checkpoint için eklenecek: amaç, girdi bileşenleri (kimlik + sürüm), yönteme özgü veri gereklilikleri,
parametreler, doğrulama ölçütleri, çıktılar (TR/EN; haritalar SCE MapSpec'leriyle), gerçek veri çalıştırma kaydı,
operatör onayı.
