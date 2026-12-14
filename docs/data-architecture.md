# THERMALIS DATA — mimari ve güncel işletim durumu

> Yaşayan belge; ayrıntılar konu belgelerindedir ([README.md](README.md)). Bu sayfa "ne uygulanmış, nerede, nasıl
> doğrulanır" haritasıdır. Sayısal anlık görüntü: **2026-11-30, `main` @ 00520ab** (analiz etiketleri, PR #19); durum bölümleri (§4 notu, §8a, §10, §11)
> 2026-12-14'te `main` @ 8b5ec75 ile güncellendi.
> Güncel değerler için canlı API'yi kullanın.

## 1. Sorumluluk

DATA kaynak bilimsel veriyi değiştirmeden kaydeder, değişmez sürümler olarak yayımlar, kataloglar, belgeler (metadata,
anlamsal sözlük, QA, zaman, sınırlamalar) ve analiz bileşenlerine **salt okunur** erişim verir. Bilimsel yorum, uygunluk
kararı veya türetilmiş ürün üretmez.

## 2. Depolama mimarisi (Cloudflare R2)

| Kova | Rol | Durum |
| --- | --- | --- |
| `thermalis-data-dev` | Yetkili bilimsel depo: değişmez sürümler + defter + katalog işaretçileri | Özel; 10 commit'li sürüm, ~217.16 GB (SI), 5.774 nesne (katalog-türetilmiş) |
| `thermalis-intake-dev` | İkinci bilgisayardan gelen paketlerin kabul alanı | Özel; boş |

Anahtar düzeni (bkz. [cloud-storage.md](cloud-storage.md) §2):

```
releases/<SEG>/<SEG>/<sürüm>/payload/...                 kaynak dosyalar, bayt bayt (yalnız-oluştur)
releases/<SEG>/<SEG>/<sürüm>/records/{version,quality,integrity}.json (+ koleksiyon kayıtları)
releases/<SEG>/<SEG>/<sürüm>/_COMMIT.json                YETKİLİ kayıt: her nesnenin anahtarı, boyutu, SHA-256'sı; en son yazılır
state/datasets/<SEG>/<SEG>/releases.json                 türetilmiş sürüm işaretçisi (yetkili değil)
state/ledger/<akış>/<kimlik>.json                        bulut defteri (yalnız-oluştur, içerikten türetilen kimlik)
```

- `_COMMIT.json` olmayan önek sürüm değildir. Commit'li sürüm **asla** değiştirilmez veya yeniden yüklenmez.
- Depo arayüzünde silme/yeniden adlandırma yoktur; yazımlar `If-None-Match: *` veya `If-Match`. İçerik bütünlüğü SHA-256.
- Ayarlardaki genel `storage_backend` hâlâ `local`'dir; sürümlerin yetkili kaynağı **sürüm başına** defterdeki
  `authority` kararıyla `r2`'dir (bkz. [data-hardening.md](data-hardening.md) §4). Bugün yerel kayıtlı sürüm yoktur (0).

### Bulut defteri akışları (`src/thermalis/cloud/ledger.py: STREAMS`)

`metadata_revisions`, `authorizations`, `semantic_verifications`, `reverifications`, `authority`, `analysis_tags`, `derived_status`, `retention_holds` (§8a).

### Yerel katalog yeniden kurulumu

`storage cloud-scan` (veya program içindeki periyodik eşitleme, 300 sn) → `cloud/catalog_sync.py: sync_catalog`:
commit'li sürümlerin yalnız **kayıt** dosyalarını SHA-256 doğrulamasıyla yansıtır (`<veri kökü>/data/_cloud/...`),
defteri eşitler (`ledger.safe_sync`), `catalog_index.rebuild_index` ile SQLite dizinini kurar. Yük indirilmez.
Boş bir veri kökü yalnız bununla kataloğu, metadata düzeltmelerini, yetkileri, yetkili kaynak kararlarını, doğrulama
geçmişini ve analiz etiketlerini aynen kurar (test: `tests/test_analysis_tags.py`, `tests/test_data_hardening.py`).

## 3. Kimlikler ve keşif

- Koleksiyon: `THERMALIS_DATA/<AİLE>/<YER>` (ör. `THERMALIS_DATA/HD02_LANDSAT_LST/ISTANBUL_180031`).
- Bileşen/katman: `<koleksiyon>/<KATMAN>`; sürüm kimliği `<katman>@<dataset_version>`.
- Sürüm: paket sürümü (bugün hepsi `1.0.0-rc1`); her bileşen ayrıca `content_id` (içerik özeti) taşır.
- Keşif: `GET /api/data/v1/catalog/collections` (tümü), `/catalog/collection?id=` (pasaport),
  `/api/data/v1/datasets`, `/versions?id=`, `/descriptor?id=&version=`.

## 4. Güncel koleksiyonlar (anlık görüntü, 2026-11-30)

Hepsi İstanbul, sürüm `1.0.0-rc1`, R2'de commit'li, bütünlük PASS, erişim doğrulanmış (`VERIFIED_RETRIEVABLE`),
kalite `QA_CONDITIONAL`, HEAT ile ilişkili. **Yetkili liste canlı katalogdur.** 2026-12-14 itibarıyla bulutta 13 commit'li
kaynak sürüm ve 3 türetilmiş sürüm (§8a) vardır; aşağıdaki tablo 2026-11-30 anlık görüntüsüdür ve güncel listeyi
yerine geçmez — koleksiyonlar canlı API'den keşfedilir.

| Aile | Tür / biçim | Bileşen | Erişim sınıfı | Paket hazırlık beyanı | Öne çıkan sınırlamalar |
| --- | --- | --- | --- | --- | --- |
| HD01_ADMIN_BOUNDARIES | vektör / FileGDB | 5 (2+3 yardımcı) | RESTRICTED | NOT_DECLARED | doğrulanmamış alan anlamları; 4 kayıt sorunu |
| HD02_LANDSAT_LST (`ISTANBUL_180031`) | raster koleksiyonu / TAR içinde GeoTIFF (81 sahne) | 1 | PUBLIC | NOT_DECLARED | seçili edinimler (Haz–Ağu), sürekli değil |
| HD04_ADVANCED_CLIMATE_PRODUCTS | dosya koleksiyonu / manifestli dizin | 1 | UNKNOWN | NOT_READY | zaman metadata'sı yok; yalnız dosya arşivi (yapılandırılmış okuyucu yok) |
| HD06_ERA5_METEOROLOGY | zaman serisi / CSV | 2 | PUBLIC | NOT_READY | alan anlamları doğrulanmamış |
| HD08_COPERNICUS_DSM | raster / GeoTIFF | 3 | RESTRICTED | NOT_READY | düşey doğruluk doğrulanmadı; zaman belirsiz |
| HD10_GREEN_INFRASTRUCTURE | vektör / FileGDB | 7 | RESTRICTED | NOT_READY | tanımsız kodlar; zaman bilinmiyor |
| HD12_POPULATION_DEMOGRAPHICS | tablo + vektör / CSV, FileGDB | 3 | RESTRICTED | NOT_READY | eksik = NULL (0 değil) |
| HD14_SOCIAL_VULNERABILITY_FACILITIES | vektör / FileGDB | 4 | RESTRICTED | NOT_READY | hassas konumlar |
| HD21_AIR_QUALITY | tablo / CSV (57 istasyon tablosu) | 57 | UNKNOWN | NOT_READY | 627 alan anlamı bilinmiyor |
| HD26_URBAN_MORPHOLOGY | vektör / FileGDB | 2 | RESTRICTED | NOT_READY | modellenmiş yükseklikler; tanımsız kodlar |

Toplam: 85 bileşen (82 yayımlanmış + 3 yardımcı), 5.485 kayıtlı dosya, 81 sahne / 2.187 sahne varlığı. Anlamsal durum:
1.094 alanın 10'u doğrulanmış, 27 kaynak beyanı, 44 çıkarım, 1.013 bilinmiyor. HD04 ve HD21 erişim sınıfı `UNKNOWN`
olarak kalır (operatör kararı; uydurulmaz). Yeniden üretmek için:

```powershell
(Invoke-RestMethod http://127.0.0.1:8765/api/data/v1/analyses/HEAT/collections).collections | Select-Object collection_id, current_version, data_types, formats
```

## 5. Durum boyutları (birbirinin yerine geçmez)

`publication`, `integrity`, `quality` (paket QA sınıfı, yükseltilmez), `semantics`, `access` (sınıf + fiziksel erişim),
`readiness` (paketin kendi `RELEASE_STATUS.json` beyanı; yoksa `NOT_DECLARED`), `accessibility` (bulut erişimi doğrulandı
mı), `format_support` (`STRUCTURED` / `FILE_ARCHIVE`). Analize özgü bilimsel uygunluk **DATA'da yoktur**; yöntem karar verir.
Tanımlar: [data-catalog.md](data-catalog.md), kod: `src/thermalis/data/collections.py`.

## 6. Erişim mekanizmaları (uygulandı)

| Mekanizma | Uç / kod | Davranış |
| --- | --- | --- |
| Erişim koşulları | `GET /api/data/v1/access?id=&version=` → `data/contract.py: access` | Okuyucu (`READERS`: `filegdb_vector`→OpenFileGDB, `geotiff`→GTiff, `csv_table`→csv), `relative_path`, `storage` bloğu, `conditions`, `temporal`, `data_availability`, `materialize` bağlantısı |
| Doğrulanmış malzemeleştirme | `POST /api/data/v1/materialize {id, version}` → `cloud/access.py: materialize_asset` | Yalnız istenen varlık (FileGDB klasörü, GeoTIFF, CSV, ZIP içi üye) sınırlı önbelleğe iner; her nesne commit SHA-256'sı ile doğrulanır; yerel salt okunur yol döner |
| Raster koleksiyonu üyesi | `GET /api/data/v1/collection` (sahne filtreleri: `start`, `end`, `platform`, `max_cloud`), `/collection/item`, `POST /materialize {id, version, item, asset}` → `materialize_member` | TAR içindeki tek üye (ör. `ST_B10`) `Range` istekleriyle indirilir, üye SHA-256 doğrulanır; değer dönüşümü yok (kaynak DN) |
| Uzak aralıklı okuma | `asset_location` → `/vsis3/<kova>/<anahtar>` + `/vsisubfile/` (`gdal_path`), `remote_raster_session` | GDAL ile indirmeden okuma; kimlik yalnız bellekte, kovaya özel |
| Ham dizin üyesi | `materialize_asset(..., directory_member=)` | Manifestli dizin (HD04) içinden tek dosya |
| Önbellek | `objectstore/cache.py: ObjectCache` | SHA-256 adresli, LRU, kiralama korumalı; varsayılan sınır 20 GiB (bir veri seti sınırı değil, çalışma kümesi sınırı). Hatalar: `cache_capacity_exceeded` (507), `insufficient_disk_space` (507) |

Metadata uçları: `/descriptor`, `/semantics`, `/field`, `/domain`, `/qa`, `/lineage`, `/diff`, `/catalog/variables`.
Yanıtlar kimlik bilgisi veya imzalı URL içermez.

## 7. Kimlik doğrulama ve yetki sınırları

- Sunucu yalnız `127.0.0.1`; `TrustedHostMiddleware` (`127.0.0.1,localhost`).
- **Bileşen belirteci:** `X-Thermalis-Component-Token` başlığı; değer kullanıcı yapılandırma klasöründeki
  `component_token` dosyasıdır (`settings.component_token()`), tarayıcı sayfaları okuyamaz. Yerel analiz bileşenleri bunu
  kullanır.
- **UI oturumu:** başlangıç kodu ile alınan `httponly` çerez (`/api/session/claim`).
- Fiziksel erişim: `PUBLIC` → herkese (yerel); `RESTRICTED`/`UNKNOWN` → yalnız bileşen belirteci
  (`physical_access: local_component_token_required`, `/materialize` 403 `physical_access_not_authorized`).
  Yeniden dağıtım: RESTRICTED `not_permitted`.
- Yazma yapan uçlar (anlamsal doğrulama, analiz etiketleri) `verification_channel` ister: bileşen belirteci veya UI oturumu.
- Operatör yetkileri (`storage grant`) erişim sınıfını değiştirmez; kovalar özel kalır.

## 8. Analiz etiketi defteri (uygulandı)

`src/thermalis/data/analysis_tags.py` — `analysis_tags` akışında değişmez olaylar:
`thermalis.analysis-definition/1` (`define`/`update`, kimlik `adef-<özet>`) ve `thermalis.analysis-association/1`
(`assign`/`remove`, kimlik `assoc-<özet>`); her olay `previous`, `by`, `at` (mikrosaniye), `reason` taşır; durum = anahtar
başına zincir başı; içerik özeti tutmayan girdi uygulanmaz. Fonksiyonlar: `state`, `define`, `change`, `known_collections`,
`collections_by_analysis`, `history`, `push`. Tanımlı analiz: **HEAT** ("Kentsel Isı Analizi" / "Urban Heat Analysis",
üst modül `ANALYSIS_LAB`) — 10/10 koleksiyon. Sözleşme: [analysis-lab-integration.md](analysis-lab-integration.md).

## 8a. Türetilmiş bilimsel veri sürümleri (uygulandı; canlı yayın: HEAT CP00–CP02)

`src/thermalis/cloud/derived.py` + `objectstore/publication.py`. Kabul edilmiş analiz çıktıları için kalıcı, değişmez
sürüm sözleşmesi; tüm analizler, checkpoint'ler ve şehirler için ortak.

| Konu | Sözleşme |
| --- | --- |
| Kimlik ve kök | koleksiyon `THERMALIS_DERIVED/<ANALİZ_CHECKPOINT>/<YER>` (ör. `THERMALIS_DERIVED/HEAT_CP01/ISTANBUL`), semver sürüm; kök kimlikten türetilir: `derived/<SEG>/<SEG>/<sürüm>/`. Kaynak sürümler (`releases/`, işaret v1) **değişmedi**. |
| Kimlikler | koleksiyon (`dataset_id`), bilimsel sonuç (`derived.json → identities`), sunum (`identities.presentation_ids`), sürüm (`release_id` = `_COMMIT.json` kanonik SHA-256). |
| İşaret v2 | `thermalis.release-commit/2`: `objects` (fiziksel), `references` (başka commit'li sürümün aynı SHA-256+boyutlu fiziksel nesnesi; hedef erişim sınıfı başvurandan kısıtlı olamaz; hedef baştan sona okunarak doğrulanır), `retention.referenced_prefixes`. Eski okuyucular yalnız `objects`'i görür. |
| Zorunlu kayıtlar | `version`, `quality`, `integrity`, `derived` (`thermalis.derived-release/1`, `kind: scientific_derived`, kabul: durum + kayıt girdisi + `decision_ref`), `lineage`, `gates` (`thermalis.derived-gates/1`); RESTRICTED için `THERMALIS_AUTHORIZATION.json` kapsayan etkin operatör yetkisinden (`cloud_storage`) türetilir. |
| Bileşen sınıfları | `payload/scientific/…`, `payload/archive_figures/…`, `payload/records/…`; yetkili yayın figürleri ayrı tür (burada reddedilir). |
| Geçişler | commit → defter (`retention_holds`, `derived_status`) → `catalog/derived/…` girdisi → yansı (`data/_cloud/derived/…`). Defter girdileri commit'li kayıtlardan deterministik türetilir; aynı `operation_id` ile yeniden yayın veya `reconcile()` eksik adımı tamamlar. Durum kaydı olmayan sürüm `unverified`. |
| Durum | `derived_status` (yalnız ekleme): `authorized_current` yalnız commit'li kabulden; `superseded` (yeni kabul edilmiş sürüm), `stale`/`revoked` (`mark_status`, karar kimliğiyle), `historical`. Öncelik: revoked > stale > historical > superseded > authorized_current; `superseded` yalnız daha önce commit'li kabulle `authorized_current` olmuş sürüm için geçerlidir (kabul edilmemiş eski sürüm `historical` kalır). **Yetkili görünüm (`Authority`):** her okuma ve yayın kararı, paylaşılan defterde **listelenen** `derived_status` ve `authorizations` girdilerinden verilir (kayıtlı SHA-256, şema ve içerik kimliği doğrulanır; bozuk/eksik yerel kopya onarılır); yalnız yerelde duran izin verici satır (kabul veya yetki) yetkili değildir; yerel bekleyen **kısıtlayıcı** kararlar (durum, yetki geri alma) uygulanır. Defter listelenemez/okunamaz veya biçimsiz girdi varsa `derived_status_unverifiable` / `derived_authorization_unverifiable` ile reddedilir. RESTRICTED yayın (`cloud_storage`), kendi kısıtlı üyesi ve kısıtlı başvuru hedefi (`scientific_analysis_internal`) yetkileri aynı görünümle denetlenir. Yetki kaydı içerik kimliğinin yanında yapısal olarak da doğrulanır (`grants.is_well_formed`: işlem/hedef/veri seti listeleri, kanıt türü, özet biçimi); biçimsiz kayıt yetki vermez. Türetilmiş sürümlerin doğrulanmış paket bildirim özeti olmadığından `manifest_sha256`'ya bağlı yetki kapsamı türetilmiş kararlarda kapsamaz (kapalı-başarısız); bağsız dataset/version kapsamı geçerlidir. Kaynak okuyucuların yetki davranışı değişmedi. `revoked` sürümün kendi üyeleri de (arşiv dahil) verilmez. |
| Saklama | Depo arayüzünde silme yolu yoktur; başvurulan önekler işarette ve `retention_holds` defterinde kayıtlıdır; `referencing_releases()` / `holds_on()` herhangi bir süre sonu/silme kuralından önce zorunlu denetimdir. R2 yaşam döngüsü kuralları `releases/` ve `derived/` öneklerini kapsamamalıdır; **bu, her canlı türetilmiş yayından önce zorunlu doğrulama kapısıdır** (yetkili depolama oturumuyla; doğrulanmadan canlı yayın yapılmaz). |
| Okuyucular | `materialize()` (ham üye) ve `read_raster()` (kapılı maskeli dizi), yerel `LocalBackend` ve R2 için aynı yol; kapalı-başarısız: yansı/işaret/kayıt SHA'sı, `authorized_current` (analiz girdisi), `scientific_analysis_internal` yetkisi (RESTRICTED), başvuru hedefinin commit'li kalması, kapıların okunup uygulanabilmesi. `exclude_cells` kapılı üye ham olarak analiz girdisi verilmez; `not_authorized_input` hiç verilmez; `archive` amacı açık `authorized_input: false` / `gates_unapplied` ile. Başvuru hedefin yetkisini ve kapılarını aşamaz: kısıtlı hedef **hedef sürüm** için `scientific_analysis_internal` yetkisi ister (yayında ve arşiv dahil her okumada); türetilmiş hedefte kapılı nesneye başvuru reddedilir; türetilmiş hedefin **tüketim anındaki** durumu uygulanır (analiz girdisi: hedef `authorized_current` veya `superseded`; `stale`/`historical`/`unverified` ret; `revoked` arşiv dahil her amaçta ret; arşiv sonucu `reference_target_status` bildirir; bayat/iptal hedefe yeni başvuru yayımlanamaz); başvuru yalnız fiziksel nesneye çözülür (zincir yok); kaynak erişimcileri (`access.py`) yalnız `data/datasets/` dizinini çözer, türetilmiş yansıya ulaşmaz. Desteklenmeyen biçimdeki kapılı üye analiz girdisi olarak verilmez; `exclude_cells` yalnız tek bantlı raster ve bant 1 için uygulanır, çok bantlı kapılı raster reddedilir. `comparison_restricted` (açık üye listesi + SHA bağlı `thermalis.derived-restrictions/1` kaydı; ayrıştırıcı joker, eksik/fazla üye veya izinli eğilim kaydını reddeder): tekil okuma serbest, sonuçta `comparison_restricted` listelenir; iki üyenin birlikte kullanımı yalnız `authorize_comparison()` ile — eğilim/fiziksel değişim/nedensel atıf her zaman ret, rejimler arası karşılaştırma yalnız tüm rejim çiftleri V4 `PASS` ise, kapsam dışı üye `derived_comparison_not_covered`. Bu türü tanımayan eski okuyucu kapı dosyasını reddeder (kapalı-başarısız). |
| API | `GET /api/data/v1/derived`, `GET /api/data/v1/derived/release?id=&version=` (yalnız okuma; yol/anahtar/önek yok). Doğrulanamayan yansı listede gizlenmez: `{problem, release_ref}` — `release_ref` yalnız gösterim kimliğidir (`<dataset_id>@<version>`, doğrulanmamış işaretten; okunamazsa `null`). |
| Arayüz (P3) | DATA → Veri kataloğu: **Kaynak Veri / Türetilmiş Veri** bölümlü denetimi (`?view=catalog&kind=derived`; anahtarlar `data.catalog.tabs.*`, `data.derived.*`). Türetilmiş liste yalnız yukarıdaki iki okuma ucunu kullanır: koleksiyon, checkpoint, sürüm (SemVer + kabul sırası `a<N>`), durum rozeti, erişim sınıfı, kapı sayısı, kabul tarihi; doğrulanamayan yansılar gizlenmez, sorun koduyla listelenir. Sürüm ayrıntısı **Genel / Köken / Kapılar / Kabul** sekmeleri ve bileşen sınıfı (bilimsel ürün / arşiv figürü) gösterir. Ayrıntı kaynak `DatasetMetadata` sayfasına değil türetilmiş sekmenin ayrıntı panosuna konur (o sayfa kaynak sürüm modeline bağlıdır). Arayüzde yayın, durum değişikliği veya silme yoktur; bilinmeyen durum `unverified` gösterilir. |

ANALYSIS paket planlayıcı ve `accepted_product` çözücüsü P2'de uygulanmıştır ([analysis-lab-integration.md](analysis-lab-integration.md)).
Canlı yayın: HEAT CP00 ve CP01 (2026-12-12) ile CP02 (2026-12-13) RESTRICTED türetilmiş sürüm 1.0.0 olarak, her biri
ayrı sahip yetkisiyle yayımlandı (durum `authorized_current`). Kabul kaydındaki yayın kayıtları ile bu defter ANALYSIS
tarafında okuma anında birleştirilir ([analysis-lab/EXECUTION.md](analysis-lab/EXECUTION.md) §9); kimlikler, yetki ve
depolama ayrıntıları özel kayıtlardadır.

## 9. Kod haritası

| Yol | İçerik |
| --- | --- |
| `src/thermalis/app.py` | FastAPI uygulaması, tüm `/api` uçları, yetki yardımcıları (`authorized`, `ui_session`, `verification_channel`) |
| `src/thermalis/cli.py` | `thermalis data …` ve `thermalis storage …` komutları |
| `src/thermalis/settings.py` | Ayarlar, veri kökü, yapılandırma klasörü, bileşen belirteci |
| `src/thermalis/data/catalog_index.py` | SQLite katalog dizini (`rebuild_index`, `effective_record`, `storage_location`, `query_*`) |
| `src/thermalis/data/collections.py` | Koleksiyon öncelikli katalog (`build_catalog`, `overview`, `collection_detail`, `variables`, `analyses`, `for_analysis`, `with_analyses`) |
| `src/thermalis/data/contract.py` | `thermalis.data.contract/1`: `descriptor`, `semantic_dictionary`, `quality`, `lineage`, `access`, `collection`, `diff` |
| `src/thermalis/data/{temporal,semantics,revisions}.py` | Zaman girdileri, anlamsal doğrulama zinciri, metadata düzeltmeleri |
| `src/thermalis/data/formats/` | `raster.py`, `tabular.py`, `tar_index.py`, `zip_index.py`, `landsat.py`, `preflight.py` |
| `src/thermalis/data/presentation/catalog_presentation.json` | TR/EN sunum başlıkları, temalar, sınırlamalar |
| `src/thermalis/cloud/` | `catalog_sync`, `ledger`, `derived` (türetilmiş sürümler), `access`, `authority`, `grants`, `authorization`, `direct` (doğrudan yayın), `intake`, `migrate` |
| `src/thermalis/objectstore/` | `ObjectStore` arayüzü, `s3.py` (R2), `local.py`, `publication.py`, `cache.py`, `credentials.py` |
| `frontend/src/pages/` | `DataWorkspace.tsx`, `CollectionDetail.tsx`, `AnalysisTags.tsx`, `catalogModel.ts`, `modules.tsx` |
| `tests/` | `test_catalog_collections`, `test_analysis_tags`, `test_data_hardening`, `test_raster_collections`, `test_source_bundles`, `test_objectstore_*`, … (`s3fake.py` sahte R2) |

## 10. Bilinen sınırlamalar (açık)

- Alan anlamlarının çoğu `UNKNOWN` (1.013/1.094); anlam uydurulmaz, doğrulama zinciri ile eklenir.
- HD04 ve HD21 erişim sınıfı `UNKNOWN`; HD04 için yapılandırılmış okuyucu yok (dosya arşivi).
- Paket hazırlık beyanları `NOT_READY`/`NOT_DECLARED`; THERMALIS bunları yükseltmez.
- HD08 düşey doğruluğu bağımsız doğrulanmadı; birçok vektör koleksiyonunda zaman kapsamı bilinmiyor.
- Ortak mekânsal uyumlaştırma (ortak ızgara/CRS) **yok** ve ayrı proje olarak yapılmayacak.
- Uygulanmadı: Metric Catalog (`contracts/`), RISK ENGINE, 3D CITY ENGINE, INTELLIGENCE.
  Analiz yürütme ve kabul kaydı HEAT CP00–CP02 ile uygulandı ([analysis-lab-integration.md](analysis-lab-integration.md) §4); CP03–CP23 çalıştırılmadı.
- DATA genel bakış toplamları (doğrulanmış yayın sayısı, bayt/nesne) yalnız kaynak sürümleri kapsar; türetilmiş sürümler
  Veri kataloğunun Türetilmiş Veri bölümündedir.

## 11. Test ve CI taban çizgisi (8b5ec75, 2026-12-14)

`pixi run test`: 979 geçti, 3 atlandı (Windows; atlananlar ortamsal: iki sembolik bağlantı yetkisi, bir PROJ ızgarası
kurulu olduğu için eksik-ızgara bayrağı). `pixi run test-ui`: 33 geçti (çeviri anahtarı eşitliği dahil). CI (`ci.yml`)
Windows + Ubuntu'da test, arayüz testi ve derleme; `main` üzerinde ikisi de başarılı. Canlı R2 testleri (`r2-smoke`,
`r2-intake-e2e`, `r2-migration-rehearsal`) yalnız elle ve sentetik veriyle çalışır.
