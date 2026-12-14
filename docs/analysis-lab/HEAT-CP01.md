# HEAT CP01 — Landsat yüzey sıcaklığı (LST): gözlem düzeyi ürün ve kalite duyarlılık deneyi

> Sahibi: ANALYSIS LAB. Durum: **sahip tarafından sınırlılıklarla kabul edildi (2026-12-09)** — güncel kayıt
> `CP01:cp01-20261208T131212Z-b94a6d` (`accepted_with_limitations`, 79 sahne), kapı CP01-G1 ve sınırlılıklar §11'de.
> Yayın: ayrı sahip yetkisiyle RESTRICTED türetilmiş sürüm 1.0.0 olarak yayımlandı (2026-12-12). Kayıttaki
> `publication_status` alanı kayıt anında dondurulmuş tarihsel değerdir (`NOT_PUBLISHED`); güncel yayın durumu okuma anında
> türetilir ([EXECUTION.md](EXECUTION.md) §9). Yayın figürleri ayrı sahip yetkisi gerektirir.
> Otorite: *THERMALIS_HEAT_MASTER_SCIENTIFIC_METHODOLOGY* CP01 + Ek A (K01) + Ek B. §1–§9 tarihsel karar sırasını korur.

## 1. Kapsam

- Kaynak: Landsat 8/9 Collection 2 Level-2 Science Product (L2SP), Tier 1, ST_B10 (yüzey sıcaklığı).
  Şehir yapılandırması belirler (İstanbul: WRS-2 180/031, Haziran–Ağustos 2013–2026). Kod şehirden bağımsızdır
  (`resources/cities/<şehir>.json` → `cp01` bloğu; test f32 sabit şehir dizgisi olmadığını denetler).
- DATA okuması yalnız Read API ile: koleksiyon öğeleri, üye başına `POST /api/data/v1/materialize
  {id, version, item, asset}` ve ardından **yerel SHA-256 yeniden doğrulaması** (uyuşmazlık → sahne değil çalıştırma durur).
- Uzamsal destek: CP00'da kayıtlı 30 m grid; yalnız **tam sayı ofsetli pencere** çıkarımı (yeniden örnekleme yok).
  Penceresi tam sayı hizalı olmayan sahne `grid_misaligned` nedeniyle dışlanır. 30 m dağıtım aralığıdır; TIRS nominal
  termal desteği ≈100 m'dir — bina/sokak ölçeği iddiası yoktur.

## 2. Yöntem

| Adım | Kural (kaynak: `landsat_l2.py`, `cp01.py`) |
| --- | --- |
| Dönüşüm | `LST_K = DN × 0.00341802 + 149.0`; `°C = K − 273.15`; DN 0 → NoData (T01.1: DN 45000 → 29.6609 °C) |
| QA nedenleri | Çok nedenli `UInt32` bit maskesi (`thermalis.analysis.heat.cp01.quality-reasons/1`, `landsat_l2.REASONS`, bit 0–22; 23–31 ayrılmış). Q0'ı geçersiz kılan: iz dışı (QA_PIXEL bit 0), ST dolgu (DN 0), ST < 293, ST-RANGE-01 tartışmalı DN 61441–65535, genişletilmiş bulut, sirrus, bulut, bulut gölgesi, kar/buz (QA_PIXEL bit 1–5), arazi gölgelemesi (QA_RADSAT bit 11). Q1/Q2'yi geçersiz kılan: ST_QA/ST_CDIST eksik ve eşik nedenleri. Bilgi amaçlı: su biti (tek başına bulut değildir, T01.2), optik doygunluk, kullanılmayan RADSAT biti, güven alanı tutarsızlığı, EMIS/EMSD eksik |
| Q0 | Yukarıdaki Q0 nedenlerinden hiçbiri olmayan iz içi hücre |
| Q1 | Q0 ∧ ST_QA DN ≤ 500 ∧ ST_CDIST DN ≥ 50 (ölçeklemeden önce tamsayı karşılaştırma; 5 K / 0,5 km — T01.3) |
| Q2 | Q0 ∧ ST_QA DN ≤ 200 ∧ ST_CDIST DN ≥ 100 |
| İç içelik | Q2 ⊆ Q1 ⊆ Q0 yapı gereği; LST sahne başına bir kez hesaplanır; ortak destekte bit düzeyinde değişmezlik doğrulanır |
| Maskeleme | Maskelenmiş değer yeniden örnekleme ile geçerli olamaz (yeniden örnekleme yok; T01.4) |
| Tekilleştirme | Kimlik: uydu + WRS yol/sıra + tarih + sahne merkez zamanı. Aynı gözlemin işlem revizyonları ikisi birden `unresolved_processing_revision` ile dışlanır (sessiz seçim yok); aynı arşiv SHA'sı `duplicate_archive_of:` (T01.5) |
| Fiziksel makullük | Sıcaklık eşiğiyle kesme **yok** |

Ön kayıt: `resources/cp01_protocol.json` (`CP01-K01-QUALITY-SENSITIVITY` v1, `PRE_REGISTERED`) herhangi bir sıcaklık
dağılımı sonucu hesaplanmadan önce commit'lendi (c1d0730). Kaynak referansları (USGS L8/L9 C2 L2 Science Product
Guide, Tablo 6-1 vb.) ve DATA karar kayıtları: `resources/cp01_references.json`. Protokol değişikliği yeni
`protocol_version` üretir.

İstatistik kuralları: Hyndman–Fan tip 7 nicelikler (tam dizi, yaklaşık değil), nüfus std (ddof 0), float64 birikim;
boş destek → tüm istatistikler `null` (0 değil). Alan = hücre sayısı × 900 m² kayıtlı CRS'te izdüşümsel alan (jeodezik değil).
Komşu 30 m hücreler bağımsız örnek değildir: piksel sayısına dayalı anlamlılık testi veya güven aralığı yok.

## 3. Çalıştırma

```
pixi run python -m thermalis analysis heat cp01 run --city istanbul [--api http://127.0.0.1:8765] [--resume RUN_ID] [--min-free-gib 30]
```

(`cwd = src`; `pixi run` zorunludur — etkinleştirilmemiş ortam Python'u Windows'ta MKL/OpenMP DLL çözümlemesinde çöker.)

Aşamalar: S0 kurulum (CP00 grid'i en son tamamlanmış CP00 çalıştırmasından, manifest SHA'ları ve `grid_id` yeniden
hesaplanarak) → S1 envanter + uzlaştırma → S2 tüm uygun sahnelerin akışla değerlendirilmesi (raster tutulmaz; birikimler
`state/` altında, `--resume` ile doğrulanarak sürdürülür) → S3 toplama → S4 deterministik tabakalı pilot (12–18 sahne;
seçim girdileri yalnız meta veri + Q0 destek oranı, **sıcaklık istatistiği seçim girdisi değildir**; tohum protokolde) →
S5 kayıtlar → kesinleştirme. Hata durumunda kısmi klasörde `state/failure.json` ve `runs_index.json` içinde `failed` +
`resumable`.
Boş disk `--min-free-gib` altına düşerse çalıştırma durur.

## 4. Çıktı sözleşmesi

Yerleşim: `<veri kökü>/analysis_lab/HEAT/<şehir>/CP01/runs/<run_id>/` (değişmez; `manifest.json` her dosyanın SHA-256'sı,
`state/` hariç).

| Yol | İçerik |
| --- | --- |
| `lst_scene/<product_id>.tif` | Pilot sahne LST (°C, Float32, NaN + iç maske, döşemeli DEFLATE, overview yok) |
| `qa_scene/<product_id>_qa.tif` | Çok nedenli UInt32 QA maskesi |
| `maps/data/<product_id>_qa_display.tif` | 7 sınıflı QA sunum rasteri (`thermalis.analysis.heat.cp01.qa-display/1`, NoData 255) |
| `coverage/*.tif` | Pilot alt kümesi gözlem fırsatı / Q0 geçerli sayısı / geçerli oran |
| `coverage/scenes/<product_id>_acquisition_support.gpkg` | Sahnenin gözlem fırsatı hücrelerinin tam hücre-kenarı poligonu (ızgara CRS'i, genelleştirme yok; alan = hücre sayısı × hücre alanı denetlenir). Haritada veri-kapsamı katmanı; idari sınır veya kıyı çizgisi değildir |
| `coverage/observation_support.gpkg` | Pilot alt kümesinde ≥ 1 gözlem fırsatı olan hücrelerin poligonu (aynı kurallar) |
| `source_inventory.parquet` | Tüm aday sahneler, uygunluk ve dışlama nedeni |
| `tables/scene_quality.{parquet,csv}` | Sahne × profil destek ve dağılım metrikleri |
| `tables/temporal_inventory.parquet` | Yıl × ay × uydu |
| `uncertainty/source_refs.parquet` | Belirsizlik ve yardımcı bantların kaynak başvuruları (ST_QA = ürün belirsizlik tahmini, bağımsız doğrulama hatası değil) |
| `evidence/` | `results.json`, `scene_metrics.json`, `checks.json`, `protocol.json`, `references.json`, `source_inventory.json`, `pilot_selection.json`, `sensitivity.json`, `gap_diagnostics.json`, `observation_support.json`, `grid_window.gpkg` |
| `run_summary.json` | Kimlikler, kapı, erişim, süreler, tepe bellek, çıktı boyutları |

Sonuç kayıtları: `thermalis.analysis.heat.result/1`, düğüm `CP01.scene_lst`; kapı `acceptance.gates(...,
cross_crs_unresolved=True)` — İstanbul tavanı `PASS_WITH_LIMITATIONS`. Türetilmiş erişim CP00 grid sonucundan
**RESTRICTED** kalıtılır: pafta, raster, tablo ve günlük repoya girmez.

Uygulama kabul kontrolleri (`evidence/checks.json`): INV-01 envanter beklentisi (sahne sınırı varsa SKIPPED), INV-02
tekilleştirme değişmezi, NUM-01/02/03 sayısal, GRID-01/02 grid, SUP-01 destek değişmezleri, GATE-01, ACC-01 erişim,
DSP-01 ST-RANGE-01 tartışmalı DN sayısı. Sonuç değerleri `PASS | FAIL | SKIPPED | REVIEW_REQUIRED`; `REVIEW_REQUIRED`
uygulama hatası değildir ama geçti de sayılmaz — yöntem kabulünden önce sahip kararı gerekir ve `run_summary.json`
`review_required` listesinde öne çıkarılır (DSP-01: sıfırdan büyük sayı).

Destek kaybı: protokolün birincil metriği her iki kaybı da **Q0 desteğinin oranı** olarak verir
(`support_loss_fraction_of_q0`); önceki profil paydalı oran (`support_loss_from_previous_fraction`) ek bilgidir.

Bütünlük ve sürdürme: MTL dahil her üyede SHA uyuşmazlığı çalıştırmayı durdurur (yalnız DATA'nın 404 döndürdüğü veya
ayrıştırılamayan MTL sahneyi `mtl_unavailable` ile dışlar). `--resume` kimliği `cp01-YYYYMMDDTHHMMSSZ-xxxxxx` biçiminde
doğrulanır. Birikimler ve dahil sahne listesi tek atomik `state/accumulators.npz` içindedir; sürdürmede toplamlar sahne
kayıtlarıyla uzlaşmazsa tüm sahneler yeniden hesaplanır. Pilot aşaması önceki denemenin pilot çıktılarını siler;
tamamlanan çalıştırmadan `state/` kaldırılır (manifest dışı içerik kalmaz). Sonlandırma tekrarlanırsa önceki
`manifest.json`/`run_summary.json` taranmaz; özet manifestte bir kez yer alır.

CP00 temeli: en son tamamlanan CP00 çalıştırmasının grid sonucu `PASS` veya `PASS_WITH_LIMITATIONS` değilse (ör.
`FAILED_QA`) ya da sahip reddettiyse CP01 `cp00_grid_result_not_usable` ile durur; önceki çalıştırmaya geri düşülmez.

Kalıcı kaynak boşluğu maskesi **üretilmez**: nedensel atıf (ASTER GED kapsamı) DATA üzerinden erişilebilir kanıt
gerektirir; adaylar `evidence/gap_diagnostics.json` içinde çözülmemiş kaynak boşluğu olarak raporlanır.

## 5. Haritalar

Haritalar yalnız SCE ile üretilir; MapSpec'leri `src/thermalis/analysis/presentation/heat_cp01.py` kurar (HEAT kod
parmak izinin dışında; politika `CP01-PILOT-PRESENTATION` v6, **PROPOSED_NOT_LOCKED**; v2 konum haritasını ekledi,
v3 Kapı 1 düzeltmesi, v4 son İstanbul kartografisi, v5 arka plan düzeltmesi, v6 hedefli kapanıştır — aşağıya bkz.). Yalnız tamamlanmış çalıştırma okunur; her dosya manifest SHA'sı
ve çalıştırma kökü içinde olma koşuluyla doğrulanır. Harita başlıkları TR/EN olarak bu modülde tanımlıdır (SCE çeviri
anahtarı değil; açık konu):

- LST: `inferno`, pilot sahnelerin tamamına **tek ortak aralık** = havuzlanmış tip-7 P02/P98 (P02 aşağı, P98 yukarı tam
  °C'ye), uçlar uç renklerle; kırpılan kuyruklar sahne başına raporlanır. Harita yüzünde tarih yok. Yüzdelik 0,001 °C
  histogramından iki komşu sıra istatistiğinin kutu kenarları ara değerlenerek kesin alt/üst sınır olarak alınır.
  Tek sahnelik pilotta karşılaştırma grubu bildirilmez (SCE ≥ 2 pafta ister).
- QA sınıfları: `set2` (kategorik). Destek haritaları: `batlow`.
- v1–v3: bağlam katmanları ana haritada çizilmez (OD-2 o tarihte çözülmemişti). v4: aşağıya bkz.
- Konum haritası: politikada şehir başına (`istanbul`: `TUR` / `Istanbul`), SCE coğrafi bağlam kaydından (Natural Earth,
  çevrimdışı hazırlanmış yerel kopya, yalnız kartografik). Kayıtlı konum haritası olmayan şehirde `locator` boştur ve
  SCE `locator_context_missing` engelleyicisini dürüstçe raporlar.
- Çıktı: `<veri kökü>/analysis_lab/cartography/previews/...` (SCE paketleri) + sunum dizini `presentation_index.json`.

**Politika v3 (Kapı 1 düzeltmesi; `build_lst_review_specs` / `render_lst_review`).** Sahip v2 görsellerini kabul etmedi.
LST paftasında çalışma alanı katmanı artık kayıtlı ızgara dikdörtgeni değil, sahnenin bildirilmiş `acquisition_support`
poligonudur ve MapSpec `presentation.study_area_semantics = data_coverage` beyan eder (SCE: lejantta "Veri kapsamı
sınırı / Data coverage boundary", dış dolgu "Veri kapsamı dışı / Outside data coverage"; varsayılan `study_area`
davranışı ve onaylı stil değişmez). Kapsam dışı saydamdır (nötr bağlam zemini), kapsam içindeki eksik gözlem SCE "veri
yok" sembolüyle kalır. Düzen `wide_atlas`; kısa başlık ("Yüzey Sıcaklığı — tek Landsat sahnesi") ve gösterilen alanın
gerçek kapsamını söyleyen alt başlık (sahne kapsamı ∩ CP00 ızgarası; il sınırı değil, OD-2). Ortak aralık çağırandan
gelir (Kapı 1 incelemesinin arşiv tabanlı belgelenmiş yöntemi; değerler değişmez). Rutin Q0/Q1/Q2 kalite sınıfı ve
pilot destek atlasları v3 ile sona erer; QA bit maskeleri ve destek ürünleri iç varlık olarak kalır, otomatik
haritalanmaz.

Kapı 1 tanısal geçişi: `python -m thermalis.analysis.review.heat_cp01_correction --run <run_id> --out <klasör>
[--wrs2-zip <USGS WRS2_descending_0.zip>]` — kanonik çalıştırmanın girdilerini aynı okuma ve yöntemle yeniden okur
(sahne metrikleri ve boşluk adayları kanonikle birebir eşleşmezse durur), kapsam bölümlemesi (kaynak raster dışı /
edinim dolgusu / fırsat / ST dolgusu / kalite maskesi), QA_PIXEL su biti tabanlı kara/su ve kıyı tanısı, bulut kenarı
(ST_CDIST/ST_QA kutuları), zamansal destek, 0,1 °C histogramlar, DSP-01 hücre bağlamı ve resmî WRS-2 poligon
karşılaştırmasını yazar. Bilimsel ürün veya sonuç kaydı üretmez; çıktı veri kökünde kalır.

**Politika v4 (son İstanbul kartografisi; `build_final_lst_specs` / `render_final_lst`).** OD-2 v2 sonrası:

- Tematik katman kanonik **Q0** LST'dir (profil maskesi yok). Q1 iç duyarlılık, Q2 yalnız tarihsel kalır.
- Çalışma alanı CP00 `admin_union_domain`'dir (`study_area_semantics = administrative_boundary`). Bu **sunum
  kırpmasıdır**, fiziksel kara maskesi değildir: alan içindeki Q0-geçerli su bayraklı hücreler değerleriyle kalır.
  Resmî ilçe birleşimi büyük gölleri (Terkos, Büyükçekmece, Küçükçekmece, Ömerli…) dışlar; bunlar alan dışı bağlam
  olarak görünür. Kaynak raster ve LST değerleri değişmez; kırpma yalnız görüntüdedir.
- İlçe sınırları ikincil bağlam (etiketsiz). Deniz ve iç su DATA HD10 `SEA_AREAS` / `WATER_BODIES` katmanlarıdır,
  yalnız bildirilmiş kapsamlarında gösterilir. Kapsam dışı "Bağlam verisi yok" olarak taranır.
- Vektörler Landsat CRS'ine yalnız OD-2 v2 yetkili işlemiyle taşınır (`od2_authorized_operation` →
  `ResolveContext.authorized_operations`). Pafta kaydı `authorization: owner_decision` ve sınırlılık metnini taşır.
- Konum haritası yalnız yer işaretlidir (`frame_outline: none`). Ham-veri kapsamı ve edinim izi çizilmez.
- Başlıklar "İstanbul Yüzey Sıcaklığı Dağılımı" / "Istanbul Land Surface Temperature Distribution"dur. Profil, kimlik
  ve tarih başlıkta yer almaz; dosya adında (`…-lst-q0-<tarih>-<uydu>-v4`), altyazıda ve manifestte bulunur.
- Sabit arşiv aralığı çağırandan gelir. Önerilen değer, 81 sahnenin idari alan içi Q0 dağılımından çıkarılır.
  Değer ve kuyruk kanıtı veri kökündeki değerlendirme raporundadır; sahip kararına kadar PROPOSED kalır.
- Çıktılar `local_preview` sınıfındadır (RESTRICTED girdiler, yayın yok).

**Politika v5 (son kartografik arka plan düzeltmesi).** v4 ile aynı bilimsel içerik; yalnız sunum:

- HD10 `SEA_AREAS` bildirilmiş kapsamı (sınırlayıcı kutu) çerçevenin kuzeyini örtmez; v4'te bu şerit "Bağlam verisi
  yok" taramasıydı. v5'te SCE yedek bağlamı (`context_fallback`, MAP-SPEC) yalnız bu boşluğa Natural Earth
  `ocean_50m` (deniz) ve `admin0_countries_50m` (kara, harita zemini renginde, sınırsız) çizer; pencere politikada
  şehir başına (`clip_lonlat`). Birincil HD10 geometrisi değişmez; deniz rengi yayılmaz; LST değerleri ve maskeler
  değişmez. Dikiş QA'sı ve Natural Earth sınırlılık metni manifestte ve altyazıdadır.
- Deniz adları HD10 `ADI` alanından (`annotation_policy: names_from_context`): TR kaynak adı, EN yalnız doğrulanmış
  karşılık (KARADENİZ → BLACK SEA, MARMARA DENİZİ → SEA OF MARMARA). Sığmayan veya karşılığı olmayan adlar
  (BOĞAZ, HALİÇ) atlanır ve kaydedilir.
- Kısa lejant (`legend_variant: concise`): "Deniz / Sea", "İç su / Inland water"; ilçe sınırı örneği tematik renk
  değil nötr koyu zemin üstünde.
- Kaynak satırı HD01 kurumunu açıkça yazar (CP00 sonuç kaydının DATA girdilerinin tanımlayıcısından).

**Politika v6 (son hedefli kapanış).** v5 ile aynı bilimsel içerik; yalnız sunum:

- v5 boşluk-doldurma kipinde HD10 kapsam kenarı ile Natural Earth 1:50m kıyısı arasında KB Trakya'da basamak kaldı.
  v6'da yedek kaynaklar Natural Earth 1:10m `ocean_10m` (deniz) ve `land_10m` (kara, zemin renginde, sınırsız)
  olur ve `context_fallback_mode: underlay` ile çerçevenin çalışma alanı dışındaki tamamına tek sürekli zemin olarak
  çizilir; HD10 deniz/iç su üstte kalır. Kıyı uydurulmaz, yedek maske değildir; 1:50m katmanlar yalnız konum
  haritasında kalır. Kayıt sürümü, lisansı, kaynağı ve SHA-256'sı `context_registry.json`'dadır.
- Renk çubuğu gerçek normalizasyon uçlarını da etiketler (`legend_range_endpoints`).
- Sabit aralık çağırandan gelir; seçimin kanıtı (sahne başına kuyruk ölçütü, 2013-06-28 incelemesi) veri kökündeki
  kapanış raporundadır.

ST_QA belirsizlik haritası yoktur: SCE yalnız sonuç kaydında bildirilen öğeleri okur ve yönerge kaynak bantların kopya
rasterini yasaklar; belirsizlik dağılımlarla ve QA haritasındaki Q1/Q2 sınıflarıyla temsil edilir.

## 6. Testler

`tests/test_heat_cp01.py` (48) — yöntem testleri T01.1–T01.5, bağımsız piksel referansıyla çapraz denetim, sentetik
ikinci şehirle uçtan uca çalıştırma, determinizm, bütünlük hatası (bant ve MTL), doğrulamalı sürdürme, tutarsız birikimde
yeniden hesaplama (çift sayım yok), çalıştırma kimliği doğrulaması, DSP-01 `REVIEW_REQUIRED`, boş destekte `null`,
disk rezervi, CP00 bütünlüğü ve kullanılamaz CP00 grid reddi, tekrarlanan sonlandırmada tutarlı manifest, şehirden
bağımsızlık, kapsam poligonunun hücre kapsamıyla birebirliği. `tests/test_presentation_heat_cp01.py` (12) — MapSpec
doğrulaması, v4 idari alan paftaları ve yalnız kabul edilmiş OD-2 kararından yetkili işlem, v3 veri-kapsamı paftaları (ızgara dikdörtgeni yok, lejant sözcükleri, pilot dışı sahne reddi), politikadan konum haritası, ortak LST
aralığı ve tip-7 sınırları, tek sahnede grup yok, genel sonuç bağdaştırıcısı (bildirilmeyen öğe reddi), SCE ile çizim +
doğrulama, kısmi çalıştırma ve kök dışı yol reddi, HEAT kimliğinden bağımsızlık.

## 7. Sınırlamalar

Protokoldeki sınırlamalar aynen geçerlidir: arşiv DATA'nın tekilleştirilmiş sürümüdür; grid kapsamı PROVISIONAL (OD-2);
pencere deniz ve iç suları içerir (CP00 geçici kara maskesi kullanılmaz); bağımsız LST doğrulama verisi yoktur; ST-RANGE-01
sahip kararını bekler. Profil farkları tutulan hücre seçim etkisidir, fiziksel sıcaklık düzeltmesi değildir. Sahne
dağılımları iklim eğilimi değildir.

## 8. Kapı 1 (sahip kararları)

Ajan kanıt ve öneri üretir; şunları **yapmaz**: profil kilitleme, sunum aralığı kilitleme, üretim arşivini başlatma,
sonuç onayı, CP00 sınırlamalarını aşma, birleştirme, R2 yayını, CP02. Kapı 1 raporu repoya girmez (RESTRICTED türetilmiş
içerik); veri kökünde tutulur.

## 9. Üretim kararları ve üretim kipi (2026-12-07)

Kapı 1 incelemesinden sonra sahip CP01 üretim yapılandırmasını karara bağladı
(`heat/resources/owner_decisions/istanbul_cp01.json`; sonuç kabulü **değildir**):

| Karar | İçerik |
| --- | --- |
| CP01-D1 | Q0 kanonik profil; Q1/Q2 yalnız iç QA maskeleri (`qa_scene` bit maskesi + `*_q1/_q2_exclusion.tif`); Q1/Q2 atlası yok; Q0'ın daha doğru olduğu iddia edilmez. |
| CP01-D2 | Yalnız `LC08_L2SP_180031_20130628_20200912_02_T1` dışlanır; bağlama ürün kimliği **ve** ST_B10/QA_PIXEL SHA-256; farklı içerik yürütmeyi durdurur; aynı gözlemin yeniden işlenmiş ürünü `PENDING_OWNER_EVALUATION`; genel tarih/sıcaklık kuralı yok. |
| CP01-D3 | Korunan sınırlılıklar: ST-RANGE-01 (13 hücre işaretli kalır), kalıcı boşluk adayları çözümsüz (doldurma yok), tek WRS-2 180/031 izi, OD-2 v2 kapsamı, kaynak belirsizlikleri. |
| CP01-D4 | Tüm İstanbul LST paftaları için tek gösterim aralığı **15–55 °C** (yalnız gösterim; değerler değişmez). Kural: her sahnenin idari alan içi Q0-geçerli hücrelerinde alt/üst kuyruk ≤ %5 olan en dar ortak tam-derece aralığı (0,1 °C kutular, −40 °C başlangıç). Kural sonucu farklı çıkarsa üretim aralığı değiştirmez, öneri üretir. |

Üretim kipi, yaşam döngüsü, kabul kaydı, STALE ve sunum kaydı: [EXECUTION.md](EXECUTION.md). Sunum politikası v7:
onaylı v6 LST kompozisyonu değişmeden + arşiv geçerli gözlem oranı paftası (`final_ratio`, batlow 0–1, payda =
üretim sahnelerinin doğrulanmış edinim izlerindeki gözlem fırsatları; dışlanan sahne pay ve paydada yoktur).
Normalizasyon kuralı test edilmiş üretim kodudur (`heat/normalization.py`); 80 sahnelik kanıt histogramında
15–55 °C'yi yeniden üretir (V21).

Durum: üretim kodu ve kapıları hazır; **kalıcı 80 sahnelik üretim yürütmesi sahip yetkisini bekliyor**.

## 10. Karar kaydı v2 (2026-12-08)

Hedefli sıfır altı / 2023-06-16 incelemesinden sonra (kanıt veri kökünde, `_reports/20261208_cp01_production/
investigation_subzero/`); `record_version: 2`, `revisions[]` v1'i (`700e5d4`) korur:

| Karar | İçerik |
| --- | --- |
| CP01-D2 | + `LC09_L2SP_180031_20230616_20230618_02_T1` dışlanır (algılanmamış alçak bulut; mekânsal kapsamı güvenilir biçimde sınırlanamaz). 2013-06-28 dışlaması sürer. Envanter: 81 kaynak / 79 uygun / 2 dışlanan. |
| CP01-D5 | 2015-08-05 (1 435 hücre) ve 2018-06-10 (13 hücre) korunur; **kanıtla gösterilmiş** kirli hücreler tam ızgarada geçersiz. Hücreler ürün başına bir kez sayılmış, veri kökündeki dosyada (`HEAT/istanbul/CP01/decisions/CP01-D5/`) SHA-256 ile bağlı; ürün kimliği + üye SHA'sı eşleşmezse yürütme durur. Evrensel sıcaklık eşiği **yok**. |
| CP01-D6 | v7 kartografik tasarım ve belgelenmiş engelleyici olmayan uyarılar kabul (yalnız tasarım; bilimsel kabul veya yayın yetkisi değildir). |

D5 uygulaması (`heat/pixel_quality.py`) `analyse_scene`'e dokunmaz: sahne özgün bantlarla ve karar hücrelerinde
ST_B10 = kaynak dolgu ile iki kez çözümlenir; fark yalnız karar hücrelerinde ve yalnız `ST_FILL` olmalıdır (aksi hâlde
`pixel_invalidation_invariant_failed`). Sonra o hücrelerde `ST_FILL` yerine **QA bit 23 `OWNER_INVALIDATED`** yazılır;
özgün nedenler korunur, LST NaN olur, hücre Q0/Q1/Q2'nin hiçbirinde geçerli değildir ve toplayıcılara, destek
ürününe, normalizasyona, haritalara ve tablolara giremez. Ek çıktı: `qa_scene/<pid>_owner_invalidated.tif` (1 =
geçersiz). Sahne metriği `owner_invalidation` özgün LST min/maks/medyanını ve önce/sonra Q0 sayımını kaydeder. Özgün
gözlemler kaynak üyelerde ve önceki yürütmede değişmeden kalır. Bit 23, `landsat_l2` QA şemasındaki kaynak
nedenlerinden hiçbiriyle çakışmaz (modül yüklenirken denetlenir).

## 11. Sahip kabulü (2026-12-09)

Güncel kabul: `CP01:cp01-20261208T131212Z-b94a6d` → `accepted_with_limitations` (kabul kaydı sürüm 9; önceki teknik
aday `cp01-20261208T062931Z-2210aa` değişmeden `technically_validated`, pilot `historical`). Değişmez kabul kaydı veri
kökünde: `HEAT/istanbul/CP01/closure/cp01-acceptance-2026-12-09.json` (salt okunur; kayıttaki `decision_ref` SHA-256 ile
bağlar). Yayın durumu `NOT_PUBLISHED`.

| Konu | Karar |
| --- | --- |
| Görüntü aralığı | 15–55 °C, İstanbul CP01 için **sabit onaylı karşılaştırma aralığı** olarak korunur. 79 sahnede aynı kural 20–55 °C verir; 15–55 artık en dar histogram aralığı değildir (yalnız görüntü; GeoTIFF değerleri değişmez). CP01-D4 bu kabulle değiştirilmedi (sunum kimliğine bağlı); sonraki karar kaydı revizyonu sabit aralığı kodlamalıdır, aksi hâlde sonraki güncellemeler `REQUIRES_OWNER_APPROVAL` ile teknik doğrulamadan geçemez. |
| Teknik doğrulama | Tek başarısız denetim `normalization_confirmed` idi ve bu sahip kararını bekliyordu; kayıt olayı kararı (`normalization_basis`) kanıt olarak taşır. |
| Kapı CP01-G1 | İdari alan **dışındaki** 713 Q0-geçerli, 0 °C altı gözlem (5 sahne: 2014-06-15 1, 2014-07-17 34, 2018-08-13 16, 2024-06-02 344, 2024-08-05 318) şüphelidir ve hiçbir aşağı akış kullanımına yetkili değildir. Tüketiciler CP01 gözlemlerini idari alanla sınırlar veya listelenen hücreleri dışlar (hücre listesi `closure/cp01-outside-domain-suspect-cells-2026-12-09.csv`, SHA-256 kabul kaydında). İdari alan içinde 0 °C altı Q0 gözlemi: 0. |
| Harita yeniden kullanımı | Başvuruyla eşdeğerlik çevrimdışı gerçek manifestlerde gösterildi (`3fd3924`), sonraki bir üretim güncellemesinde henüz **uygulanmadı**; bu adayın 80 paftası yeni çizimdir. |
| Figür sınıfları | Mevcut paftalar **bilimsel gözlem arşivi** figürleridir (başlıkta “experimental; pending owner review”, “restricted (no redistribution)”); değişmez, yeniden etiketlenmez. **Yetkili, filigransız yayın figürleri** üretilmedi; figürleri, erişim/yeniden dağıtım dayanağını ve kabul statüsüyle ayrı çizimi adlandıran ayrı sahip yetkisi gerekir. |
| Sınırlılıklar | Tüm kayıtlı bilimsel ve kartografik sınırlılıklar sürer (OD-2/OD-3, bağımsız doğrulama yok, tek iz, ST-RANGE-01, kaynak boşlukları, D5 komşu hücreleri, D6 uyarıları, kısıtlı erişim). |