# ANALYSIS LAB — kalıcı bilimsel yürütme mimarisi

> Sahibi: ANALYSIS LAB oturumu. Durum (2026-12-07): uygulandı; CP01 kalıcı üretim yürütmesi **sahip yetkisini
> bekliyor** (henüz yapılmadı). Yayın (R2) yetkisi yok.

Bu belge checkpoint'lerin nasıl çalıştırıldığını, sonuçların nasıl kabul edildiğini, ne zaman bayatladığını ve
geçici/türetilmiş dosyaların nasıl emekliye ayrıldığını tanımlar. Ayrı bir işçi uygulaması veya servis yoktur:
iş deseni DATA'nınkiyle aynıdır (aynı süreçte `threading.Thread` + diske kalıcı iş kaydı).

## 1. Bileşenler

| Modül | Görev |
| --- | --- |
| `analysis/checkpoints.py` + `heat/resources/checkpoint_implementations.json` | 24 checkpoint'in yöntem kaydı + yalnız **uygulanmış** olanların bildirimi (CP00, CP01; CP02 yalnız okuma tarafı — PKG-02): çalıştırıcı, hesap/normalizasyon/paylaşılan modüller, şehir yapılandırma bölümleri, ürünler, ürün başına sahip kararları ve üst ürünler, yürütme kipleri. Önkoşullar yöntem grafiğinin zorunlu kenarlarından türetilir (elle yazılmaz). |
| `analysis/accepted.py` | Kabul edilmiş sonuç kaydı (§3). |
| `analysis/stale.py` + `heat/basis.py` | Ürün düzeyinde bayatlık (§4). |
| `heat/lifecycle.py` | Initial / Update / Full / Resume, kilit, önkoşul, aday kaydı (§5). |
| `analysis/jobs.py` | İş yöneticisi (§6). |
| `presentation/heat_cp01_production.py` | CP01 sunum kaydı: normalizasyon + 162 kompozisyon (§7). |
| `analysis/retention.py` | Emeklilik (tombstone) kaydı (§8). |
| `analysis/api.py` | `/api/analysis/v1/...` (§9). |
| `analysis/fsutil.py` | Atomik JSON, süreç canlılığı (Windows dahil), süreçler/iş parçacıkları arası özel kilit. |

## 2. Dizin yapısı (veri kökü; repoya girmez)

```
<veri kökü>/analysis_lab/HEAT/<şehir>/
├─ registry/accepted_results.json          kabul kaydı (sürümlü, atomik; yazım sırasında .accepted_results.lock)
├─ jobs/job-<UTC>-<hex>.json                iş kayıtları
├─ _retention/                              retention_register.json, receipts/, scripts/
├─ CP00/runs/<cp00-run>/ …                  CP00 yürütmeleri; CP00/closure/ sahip kapanış kaydı (değiştirilmez)
└─ CP01/
   ├─ runs/
   │  ├─ runs_index.json
   │  ├─ .lifecycle.lock                    yalnız yürütme sürerken
   │  ├─ .partial-<run_id>/                 kesilmiş/başarısız yürütme (state/progress.json, state/failure.json; sürdürülebilir)
   │  └─ <run_id>/                          tamamlanmış yürütme (değişmez, manifestli)
   │     ├─ manifest.json, run_summary.json, method_config.json, source_inventory.parquet
   │     ├─ lst_scene/<ürün>.tif            Q0 LST (Float32, °C)
   │     ├─ qa_scene/<ürün>_qa.tif          UInt32 gerekçe bit maskesi
   │     ├─ qa_scene/<ürün>_q1_exclusion.tif, _q2_exclusion.tif   iç QA maskeleri (atlas yok, CP01-D1)
   │     ├─ coverage/scenes/<ürün>_acquisition_support.gpkg
   │     ├─ coverage/{observation_opportunity_count, valid_observation_count, valid_observation_fraction}.tif
   │     ├─ evidence/ (results.json, checks.json, scene_metrics.json, observation_support.json, …)
   │     ├─ tables/, uncertainty/
   └─ presentations/<run_id>/pres-<16 hex>/ sunum kaydı (değişmez, manifestli)
      ├─ manifest.json, presentation_record.json, presentation_index.json
      ├─ normalization/display_normalization.json, domain_q0_hist_per_scene.npz
      ├─ mapspecs/<map_id>.json
      └─ maps/previews/<map_id>/pres_<id>/{tr-TR,en}_{screen_preview,publication_300_png}.png + altyazılar + manifest
```

## 3. Kabul edilmiş sonuç kaydı

`registry/accepted_results.json` (şema `thermalis.analysis.accepted-results/1`).

- **Durumlar:** `historical`, `candidate`, `technically_validated`, `owner_accepted`, `accepted_with_limitations`,
  `rejected`, `superseded`, `stale`.
- **Kimlik alanları** (yürütme, manifest SHA-256, yöntem/uygulama kimliği, girdiler, sınırlılıklar, bağımlılık
  temeli, köken) oluşturulduktan sonra değişmez; `identity_sha256` her yüklemede doğrulanır
  (`registry_integrity_failure`).
- Değişiklikler kilit altında ve `registry_version` +1; isteğe bağlı `expected_version` ile eşzamanlılık denetimi
  (`registry_version_conflict`).
- Aynı yürütme iki kez kaydedilmez; manifest değişmişse `run_manifest_changed_since_registration`.
- Sahip kabulü yalnız `technically_validated` girdiye verilir; kabul edilen girdi checkpoint'in **güncel** kaydı olur,
  öncekisi `superseded`. Sınırlılıklarla kabul en az bir sınırlılık ister. **Bir yürütme güncel kabulü asla
  kendiliğinden değiştirmez.** `publication_status` ayrı alandır; bu kayıt yayın yapmaz.
- CP00 kapanış kaydı **değiştirilmeden** bağlanır (`registry import-cp00`): kapanış dosyası yalnız yolu + SHA-256 ile
  anılır; durum ve tarih kayıttan, sınırlılıklar yürütmenin kendi sonuç kayıtlarından alınır.

İstanbul kaydı (2026-12-07, sürüm 3):
`CP00:cp00-20261203T061724Z-827521` → `accepted_with_limitations` (kapanış `cp00-closure-2026-12-03.json`,
SHA-256 `3f0fa3a5…`, kod `a1f580f`); `CP01:cp01-20261207T063837Z-62b450` → `historical` (Kapı 1 pilot/inceleme
yürütmesi; üretim adayı değil).

## 4. Ürün düzeyinde bayatlık (STALE)

Temel (basis) yürütmenin kendi kanıtından türetilir; güncel durum koddan, kararlardan ve DATA'dan. Ürün başına
bileşenler: uygulama kimliği (yalnız o checkpoint'in hesap modülleri + ilgili şehir yapılandırma bölümleri),
**yalnız o ürünü etkileyen** sahip kararlarının özetleri, kaynak sürüm/içerik kimliği, sahne bileşen SHA'ları,
parametreler, ızgara sözleşmesi, sunum kimliği ve üst ürünler.

Gerekçe kodları: `method_implementation_changed`, `owner_decision_changed`, `source_version_changed`,
`source_content_changed`, `scene_added`, `scene_removed`, `member_content_changed`, `parameters_changed`,
`spatial_grid_contract_changed`, `presentation_config_changed`, `upstream_changed`, `upstream_stale` (geçişli).
Erişilemeyen kaynak **bayat sayılmaz**, `unverifiable` olarak raporlanır.

Bayatlık kabulü değiştirmez; yalnız raporlanır (`flag_stale` kalıcı not düşebilir). İstanbul durumu (çevrimdışı):
yalnız `CP00.crs_registry` bayat (`owner_decision_changed`: OD-2 v2). `CP00.grids`, `CP00.domain`,
`CP00.admin_units` güncel → CP01 üretimini engellemez. CP01 kodundaki değişiklikler CP00 kimliğine girmez
(yanlış CP00 bayatlığı yok).

## 5. Yürütme yaşam döngüsü

| Kip | Ne yapar | Reddedildiği durum |
| --- | --- | --- |
| `initial` | Üretim adayı/kabulü yokken tüm uygun sahneler | önceki üretim girdisi **veya** kaydı yarım kalmış tamamlanmış üretim yürütmesi varsa `initial_already_done` (ikinci tam arşiv üretilmez) |
| `update` | Yalnız bayatlık varsa çalışır; değişmemiş sahneler **doğrulanmış yeniden kullanımla** alınır (önceki manifestle eşleşen çıktı SHA-256'ları + QA bit maskesinden yeniden türetilen sayımlar); uyuşmazlıkta sahne yeniden hesaplanır | üretim yoksa `nothing_to_update`; bayatlık yoksa `up_to_date` (yürütme yok) |
| `full` | Yeniden kullanım olmadan baştan | — |
| `resume` | `resume_stage = scientific`: `.partial-<run_id>` doğrulanmış durumundan sürer (sahne durumu yalnız hesap parmak izi — girdi, yöntem, **kod ve ortam** kimliği — eşleşirse yeniden kullanılır; aksi hâlde tüm sahneler yeniden hesaplanır). `resume_stage = presentation`: bilimi tamamlanmış (manifestli) ama kabul kaydında girdisi olmayan **üretim** yürütmesi için yalnız sunum kaydı + aday kaydı yapılır; bilimsel çıktılara dokunulmaz. Kimlik verilmezse tek sürdürülebilir yürütme seçilir (arayüz böyle çalışır) | geçersiz kimlik; sürdürülebilir yürütme yok (`resume_partial_missing`); birden çok (`resume_run_ambiguous`) |

Her kipte önce çalışma ortamı denetlenir: üretimin tüm aşamalarının modülleri (`RUNTIME_MODULES`: numpy, GDAL,
pyarrow, matplotlib) yoksa plan `runtime_dependency_missing` döner (eksiklik uzun akış aşamasından sonra değil, iş
başlamadan görülür). CP01 yalnız kayıttaki **güncel CP00 kabulüne** bağlanır (`cp00_not_accepted`); CP01'in kullandığı
CP00 ürünlerinden biri bayatsa `prerequisite_stale`. Şehir+checkpoint başına tek yazıcı (`locked`); ölü sahibin kilidi
devralınır ve kaydedilir. Sıra: yürütme → sunum kaydı → kayda `candidate` → teknik doğrulama
(`TECHNICAL_PASS`, üretim kipi, tüm paftalar doğrulandı, normalizasyon `APPROVED_RANGE_CONFIRMED`). İptal
işbirliklidir (aşama/sahne arasında); kısmi klasör korunur. Pilot/tarihsel yürütmeler hiçbir zaman sürdürülmez.

CLI:

```
python -m thermalis analysis heat cp01 plan --execution initial          # salt okuma
python -m thermalis analysis heat cp01 produce --execution initial --confirm-production
python -m thermalis analysis heat stale [--offline]
python -m thermalis analysis heat registry show | import-cp00 … | historical …
```

`produce` bayraksız yalnız planı yazdırır; kalıcı üretim sahip yetkisi gerektirir.

## 6. İşler

`jobs/<job_id>.json`: `queued → running → completed | failed | cancelled | up_to_date`; uygulama yeniden başladığında
bu süreçte çalışmayan `queued/running` iş `interrupted` olur (kısmi yürütme korunur, `resume` ile sürer). Şehir başına
tek etkin iş (`job_already_running`). İlerleme yürütmenin `state/progress.json`'undan iş kaydına yansıtılır.

## 7. CP01 üretim kipi ve sunum kaydı

Üretim kipi (`mode="production"`): pilot seçimi yok, sahne sınırı yasak; CP01-D2 tam kimlikli dışlama (ürün kimliği +
üye SHA-256; farklı içerik → `exclusion_identity_conflict`; aynı gözlemin yeniden işlenmiş ürünü →
`pending_owner_evaluation`), çıktılar akış sırasında yazılır (tek okuma geçişi), arşiv çapında destek ürünü
(`scope = all_production_scenes`, payda dökümü), ek denetimler `EXC-01`, `OUT-01`, `SUP-02`; `DSP-01` CP01-D3
kabul edilmiş sınırlılığıyla geçer.

Sunum yürütmeden **ayrıdır** (kartografi değişikliği yürütmeyi bayatlatmaz; yeni sunum kaydı üretir). Sunum kimliği:
yürütme manifesti, sunum politikası + SCE kaynakları, normalizasyon uygulaması, CP01-D4, OD-2 ve CP00 kaynak
özetlerinden. İçerik: normalizasyon (CP01-D4 kuralının test edilmiş kodu; onaylı aralık kendiliğinden değişmez — fark
→ `REQUIRES_OWNER_APPROVAL` + öneri), 80 sahne × TR/EN LST paftası + arşiv geçerli gözlem oranı × TR/EN = **162 ana
kompozisyon** (politika v7, onaylı v6 kompozisyonu; oran: batlow 0–1). Hepsi `local_preview`; yayın yok.

### 7.1 Üç ayrı kimlik (2026-12-08)

| Kimlik | Neyi bağlar | Neyle değişir |
| --- | --- | --- |
| **Bilimsel hesap** (sahne düğümü `CP01.scene_lst`) | `ResultSpec`: girdi üye SHA-256'ları, yöntem, parametreler, ızgara, ortam ve **bağımlılık kapsamlı kod kimliği** | `cp01.analyse_scene` + `CP01Run.read_scene` + `CP01Run._write_scene_outputs` AST kapanışı (aynı modülde başvurulan üst düzey adlar ve `self.` yöntemleri, geçişli) ve bu kapanışın başvurduğu yerel modüllerin tamamı (`landsat_l2.py`, `contracts.py`). Sahneye özgü sahip kararı (CP01-D5) yalnız etkilenen sahnenin `parameters` alanına girer. Karar dosyaları, yaşam döngüsü, sunum ve kayıt kodu bu kimliğe **girmez**. |
| **Kartografik çizim** | MapSpec SHA-256 (bilimsel sonuç kimliği, aralık, sınırlılıklar dahil) + SCE kodu + çizim ortamı | MapSpec, `src/thermalis/analysis/cartography` veya çizim ortamı (yazı tipi, arka uç sürümleri) |
| **Koleksiyon kökeni** | Sunum dizini/manifesti, normalizasyon kaydı, karşılaştırma grubu üyeliği | Sahne kümesi, kararlar, yürütme manifesti |

`scene_spec` (kimliği kuran yöntem) ve `_member_path` (SHA-256 doğrulamalı girdi erişimi; girdiler kimlikte üye
SHA'sıyla sabit) kimlik sınırıdır. Uygulama: `heat/computation_identity.py`.

**Uyumluluk köprüsü.** Önceki yürütmeler sahne anahtarında paketin tamamının parmak izini kullandı.
`establish_bridge(run_dir)` kayıtlı **temiz** commit'teki kapsamlı birimleri bugünkülerle git üzerinden bayt bayt
karşılaştırır; eşitse `heat/resources/computation_identities.json`'a kapsamlı SHA → kayıtlı kod kimliği eşlemesi yazar.
Böylece aynı hesap aynı anahtarı ve `result_id`'yi korur ve mevcut doğrulanmış yeniden kullanım (§5 `update`) değişmeden
çalışır. Kapsamlı birimlerden biri değişirse eşleme uygulanmaz → yeni kimlik → yeniden hesap. Tek kayıt:
`cp01-20261208T062931Z-2210aa` @ `700e5d4` (20 birim).

**Çizim eserlerinin başvuruyla yeniden kullanımı** (`presentation/heat_cp01_production.py`). Önceki doğrulanmış
paket yeni koleksiyona **kopyalanmadan, yeniden etiketlenmeden** yalnız şu kanıtlarla girer: (1) MapSpec SHA-256 eşit;
(2) paketteki çizim commit'i temiz ve SCE o commit'ten beri (çalışma ağacı dahil) değişmemiş; (3) aynı yapımda bir aday
pafta yeniden çizilir ve paket manifesti — grup üyeliği, sunum/eser kimlikleri, çizim commit'i ve girdiyi barındıran
yürütme kimliği (`ident.run_id`; yalnız girdi `result_id` + `computation_fingerprint` + `artifact_sha256` ile
sabitlenmişse) ile bunlardan türeyen bilimsel kimlik özeti dışında, eser SHA-256'ları dahil — önceki paketle eşittir
(`asset_reuse.equivalence`); (4) önceki koleksiyon manifestle doğrulanır. İlk güncelleme yürütmesi
(`cp01-20261208T131212Z-b94a6d`) barındıran yürütme kimliğini hâlâ karşılaştırdığından eşdeğerliği `not_proven` buldu
ve 80 paftanın tamamını yeniden çizdi (eser baytları öncekilerle aynı); düzeltme sonraki güncellemelerde geçerlidir.
Dizin girdisi `reference` taşır: kaynak koleksiyon, paket yolu, paket manifest SHA-256'sı, **özgün çizim commit'i**,
özgün sunum kimliği. Yeni manifestin `referenced_files` listesi bu dosyaları SHA-256 ile bağlar; `verify()` ve API
önizlemesi (`asset()`) başvuruyu SHA ile çözer. Eşdeğerlik kanıtlanamazsa tüm adaylar yeniden çizilir.

## 8. Emeklilik (tombstone) kaydı

`_retention/retention_register.json`: yalnız eklenir, kilitli, atomik; aynı yol + aynı SHA idempotent, farklı SHA
`conflicting_tombstone`. SCE paket doğrulaması eksik bir çıktıyı, kayıtlı tombstone'u eşleşiyorsa `RETIRED` sayar
(FAIL değil). 2026-12-07 temizliği: makbuz `ret-20261207T134825Z-914107` (Tier A 8 klasör/333 dosya; Tier B 520
manifestli PNG; ölçülen fiziksel geri kazanım 903 192 576 bayt; Tier C bilimsel yürütmeler dokunulmadı).

## 9. API

Okuma: `GET /api/analysis/v1/heat/checkpoints`, `/heat/{şehir}/overview`, `/registry`, `/stale?offline=`,
`/plan?execution=`, `/runs/{CP}`, `/runs/{CP}/{run_id}`, `/runs/CP01/{run_id}/presentation`,
`/presentations/{run_id}/{pres_id}/preview/{map_id}?locale=tr|en` (yalnız sunum manifestinde kayıtlı ve SHA'sı
eşleşen PNG), `/jobs`, `/jobs/{job_id}`.
Durum değiştiren (yerel doğrulama kanalı zorunlu: bileşen anahtarı veya UI oturumu): `POST /jobs`
(`confirm_production: true` zorunlu), `POST /jobs/{id}/cancel`, `POST /registry/{entry_id}/decision`.
Tüm kimlikler biçimce doğrulanır; yol bileşeni olarak kullanılmadan önce reddedilir. Yayın uç noktası yoktur.

**Yayın durumu (okuma anında türetilir; PKG-01).** `overview` her checkpoint için `publication` nesnesi döndürür
(`thermalis.analysis.publication_state`): kaynak, GÜNCEL kabul girdisinin `publications[]` kayıtları ile DATA
türetilmiş sürüm defteridir (`/api/data/v1/derived` ile aynı içerik; kabuk `register(..., derived_releases=)` ile
bağlar, ANALYSIS DATA iç modülünü almaz). Durumlar: `published_current` | `published_superseded` |
`published_stale` | `revoked` | `not_published` | `unverified` | `no_accepted_result`. Bilimsel kabulden yayın
çıkarılmaz; kayıt ile defter çelişirse ya da defter okunamazsa `unverified` + `mismatches` (kodlar:
`data_authority_unavailable`, `release_unverifiable`, `record_without_release`, `release_bound_to_other_entry`,
`record_release_identity_mismatch`, `release_without_registry_record`, `release_problem_unscoped`,
`release_status_<durum>`). Doğrulanamayan bir DATA yansısı yayın olmadığına kanıt sayılmaz: checkpoint'in kanonik
kimliğine (`THERMALIS_DERIVED/<ANALİZ>_<CP>/<ŞEHİR>`) veya kayıtlı veri kümesine ait olan ya da hiçbir veri kümesine
güvenle bağlanamayan her sorun `unverified` yapar. Üst düzey
`publication` artık `{model: "derived_per_checkpoint", data_authority: "available"|"unavailable"}` nesnesidir
(önceki sabit `"NOT_AUTHORIZED"` metni kaldırıldı). Depolama sağlayıcısı/kova bilgisi API'de yer almaz.
Girdi görünümünde kayıt anında dondurulmuş `publication_status` alanı `publication_status_at_registration` adıyla
verilir (OD-H1; kayıt dosyası değişmez), `publications[]` hedef bilgisi olmadan eklenir; `/registry` tam
görünümünde ham `limitations` alanı `registration_notes` adını alır — sahip sınırlılıkları `owner_decision.limitations`
içindedir ve overview `owner_limitations` ile karar kaydının SHA-256 doğrulamasıyla (`verified` | `sha_mismatch` |
`record_missing` | `unresolvable_ref` | `no_decision`) gösterilir.

**Veri güdümlü checkpoint yetenekleri (PKG-02).** `overview` her checkpoint için `capabilities`
(`runs`, `presentation`, `jobs`, `stale_evaluation`) döndürür; bunlar `checkpoint_implementations.json` bildiriminden
türetilir (sırasıyla `result_discovery`, `presentation.policy`, iş API'sinin kabul ettiği checkpoint + yürütme kipi,
bildirilmiş `products`). Arayüz checkpoint adına göre dallanmaz. `/runs/{CP}` bildirimdeki `result_discovery.runs_root`
kökünü okur (bildirimi olmayan → 404). Yeni okumalar:
`GET /heat/{şehir}/checkpoints/{CP}/presentation` — GÜNCEL kabul girdisinin `origin.presentation_id` kaydı
(dosya zamanına göre seçim yok; durum `present` | `none` | `missing` | `no_accepted_result` | `not_supported`; harita
başına `qa_status`, `scientific_acceptance_status`, `publication_eligibility_status` — kartografik QA FAIL gizlenmez) ve
`GET /heat/{şehir}/presentations/{CP}/{run_id}/{pres_id}/preview/{map_id}?locale=` (aynı manifest/SHA-256 kuralı).
CP01'e özgü eski yollar geriye uyumluluk için korunur. CP02 okuma tarafında bildirilir: `execution_modes` boştur
(LAB'dan çalıştırılamaz; iş API'si yalnız `JOB_CHECKPOINTS = ("CP01",)`), `products` yoktur — `cp02_run` temeli için
ürün düzeyinde bayatlık değerlendiricisi bulunmadığından bayatlık **değerlendirilemez** gösterilir (bayat da güncel de
sayılmaz). Bildirim CP00/CP01 uygulama kimliğini değiştirmez (test). STALE rozeti yalnız güncel kabul girdisinin
değerlendirmesini gösterir (aday/eski girdilerin gerekçeleri karışmaz).

## 10. Depolama tahmini (CP01 İstanbul, 80 sahne)

Ölçüm tabanı: kanonik pilot yürütmesi `62b450` (sahne başına LST+QA+iç maskeler+destek ≈ 23,4 MB medyan, en çok
24,5 MB) ve Kapı 1 pafta paketleri (Tier B'de 520 PNG = 595,5 MB → pafta başına ≈ 4,6 MB, 4 PNG).

| Kalem | Tahmin |
| --- | --- |
| Bilimsel yürütme (80 × ~24,5 MB + destek/kanıt/tablolar ~10 MB) | ≈ 1,97 GB |
| Sunum kaydı (81 pafta × ~4,6 MB + normalizasyon ~1 MB) | ≈ 0,37 GB |
| **Beklenen toplam (bir üretim yürütmesi + sunumu)** | **≈ 2,35 GB (≈ 2,2 GiB)** |
| Kötü durum: kesilmiş kısmi + tam yeniden yürütme + önceki yürütme korunur, yeniden kullanım kopyayla | ≈ 7,1 GB (3 × 2,35 GB) |

DATA önbelleği bu tahmine dahil değildir. 2026-12-07 boş alan: 124,8 GiB.

**Gerçekleşen (2026-12-08, `cp01-20261208T062931Z-2210aa` + `pres-aa8e162fb3b83216`):** bilimsel yürütme 423 dosya
1 598 MB; sunum kaydı 654 dosya 586 MB (pafta başına ≈ 7,2 MB: 4 PNG + paket manifesti); toplam ≈ 2,18 GB. Sunum
tahmini düşük kalmıştı (0,37 → 0,59 GB), bilimsel kısım tahminin altında. Sonrasında boş alan: 122,6 GiB.

## 11. Doğrulama

`tests/test_analysis_execution_matrix.py` (V01–V25): üretim önkoşulu, pilot denetimlerinin reddi, uçtan uca üretim,
tam kimlikli dışlama, kimlik çatışması, yeniden işlenmiş ürün, doğrulanmış yeniden kullanım ve kurcalanmış kaynağın
reddi, iptal + sürdürme, kilit, yaşam döngüsü kipleri, kabul kaydı (idempotans, geçişler, bütünlük, sürüm çatışması,
kapanış içe aktarımı), STALE (karar kapsamı, sahne/üye, geçişlilik, doğrulanamazlık), normalizasyon (onaylı aralık
değişmez; yerel kanıt varsa 80 sahnede 15–55 °C yeniden üretilir), tombstone, işler, API yetkisi/kimlik doğrulaması,
checkpoint kaydı. `tests/test_presentation_heat_cp01.py::test_p13`: oran paftası yalnız üretim desteğinden.
Arayüz: `frontend/src/pages/heatModel.test.ts`.

**Gerçek üretim (2026-12-08).** Kalıcı aday `CP01:cp01-20261208T062931Z-2210aa` arayüzden (UI → API → iş yöneticisi →
CP01 → kayıt → sunum) üretildi; kayıtta `technically_validated`, kabul edilmedi, yayımlanmadı. Bağımsız tam doğrulama
(örneklemesiz) veri kökünde `HEAT/istanbul/_reports/20261208_cp01_production/validation/`: 81/80/1 sahne hesabı,
manifest 422 + 653 dosya SHA-256, 80 sahnede ızgara/CRS/maske/Q1–Q2 dışlama/kaynak üye SHA/USGS çözümü (en büyük fark
3,8·10⁻⁶ °C), sayım ve oran paydası, 12 pilot sahnesinde bit eşitliği, 162 kompozisyon (normalizasyon, TR/EN eşdeğerliği,
dışa aktarım doğrulaması). Aynı girdiyle `update` planı `up_to_date` ve üretim yürütmesini yeniden kullanır.
Üretim sırasında bulunup kalıcı kodda düzeltilen tümleştirme hataları: çalışma zamanı modülü ön denetimi, arayüzden
sürdürmede yürütme kimliği, D4 karar araması, tamamlanmış-kaydedilmemiş yürütmenin sunum aşamasından sürdürülmesi,
çökme sonrası kısmi sunum temizliği, Windows yol uzunluğu (kısa hazırlık dizini), kesilmiş iş açıklaması.

## 12. Sınırlılıklar

- Bilimsel kabul ve görsel onay sahip kararıdır. İstanbul CP01 güncel kabulü: `cp01-20261208T131212Z-b94a6d`, `accepted_with_limitations` (2026-12-09; [HEAT-CP01.md](HEAT-CP01.md) §11).
- İptal işbirliklidir: tek bir sahnenin okunması veya tek bir paftanın çizimi sürerken kesilmez.
- İş kaydı süreç içidir: uygulama kapanırsa iş `interrupted` olur ve `resume` ile elle sürdürülür.
- Normalizasyon gerçek kanıt karşılaştırması (V21) yalnız yerel veri kökü olan makinede çalışır; CI'da atlanır.
