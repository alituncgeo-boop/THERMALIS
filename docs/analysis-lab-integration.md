# DATA → ANALYSIS LAB entegrasyon sözleşmesi

> Paylaşılan sözleşme. Burada tarif edilen uçlardan veya şemalardan birini değiştiren PR bu belgeyi aynı PR'da günceller
> (bkz. [project-context.md](project-context.md) §3). Durum: **uygulandı** olarak işaretlenmeyen her şey planlanmıştır.

## 1. İlkeler

1. ANALYSIS LAB veriyi **yalnız DATA üzerinden** bulur ve okur: katalog API'si + erişim sözleşmesi. Veri kökündeki
   dosya düzenine, R2 anahtarlarına veya SQLite dizinine doğrudan bağlanmaz.
2. Kaynak yükleri ve commit'li sürümler salt okunurdur; ANALYSIS LAB bunları değiştirmez, yeniden yüklemez, taşımaz.
3. Koleksiyonun bir analize etiketli olması **uygunluk onayı değildir**; yalnız mevcut girdi envanteridir. Aşama
   gereklilikleri ve uygunluk kararı yöntemdedir.
4. Erişim sınıfı ve yetki DATA'nındır; ANALYSIS LAB yükseltmez veya aşmaz.
5. Kimliklerde ve makine çıktılarında UTF-8 ve nokta ondalık; `missing ≠ not_applicable ≠ 0`.

## 2. Keşif (uygulandı)

| Uç | Şema / içerik |
| --- | --- |
| `GET /api/data/v1/analyses` | Tanımlar (`id`, TR/EN `title`, `description`, `parent_module`, denetim alanları), `collections`, `collection_count`, `tagged_count`, `untagged` |
| `GET /api/data/v1/analyses/{id}/collections` | **`thermalis.data.analysis-inventory/1`** — ana keşif sözleşmesi (aşağıda) |
| `GET /api/data/v1/analyses/{id}/history` | Denetim izi |
| `GET /api/data/v1/catalog/collections`, `/catalog/collection?id=` | `thermalis.data.collections/1`; her koleksiyonda `analyses` listesi |

`analysis-inventory/1` koleksiyon başına: `collection_id`, `title`, `theme`, `data_types`, `formats`, `current_version`,
`versions`, `package_id`, `association` (kim/ne zaman/gerekçe), `status` (`publication`, `integrity`, `quality`, `access`,
`readiness`, `accessibility`, `format_support`), `temporal`, `components[]` (`dataset_id`, `name`, `kind`, `published`,
`dataset_version`, `content_id`, `links.descriptor`, `links.access`), `links` ve "ilişki yalnız envanterdir" notu.
Kod: `src/thermalis/data/collections.py: for_analysis`; test: `tests/test_analysis_tags.py`.

İlişki koleksiyon kimliğine bağlıdır, sürüme değil: yeni bir sürüm yayımlandığında envanterde `current_version` değişir.
Bu yüzden analiz çalıştırması kullandığı sürümü **kendisi sabitler** (§4).

Etiket değiştirme (`POST /api/data/v1/analyses`, `/analyses/{id}/associations`, CLI `thermalis data analysis …`) DATA
sorumluluğundadır; ANALYSIS LAB yeni bir girdi ihtiyacını DATA'ya bildirir.

## 3. Okuma (uygulandı)

1. Bileşen tanımı: `GET /api/data/v1/descriptor?id=<dataset_id>&version=<sürüm>` (alanlar, CRS, çözünürlük, zaman,
   QA, sınırlamalar, `metadata_revisions`); alan anlamları `/semantics`, `/field`, `/domain`.
2. Erişim koşulu: `GET /api/data/v1/access?id=&version=` — `reader`, `format`, `content_id`, `conditions.physical_access`,
   `storage`, `materialize`.
3. Fiziksel okuma:
   - `POST /api/data/v1/materialize {"id", "version"}` → doğrulanmış yerel salt okunur yol (FileGDB, GeoTIFF, CSV, ZIP üyesi).
   - Raster koleksiyonları: `GET /api/data/v1/collection?id=&start=&end=&platform=&max_cloud=` ile sahne seçimi,
     `/collection/item` ile varlıklar, `POST /materialize {"id","version","item","asset"}` ile tek üye; ya da
     `/collection/item` yanıtındaki `assets[].location.gdal_path` ile `/vsisubfile/` + `/vsis3/` aralıklı okuma
     (bu yol bu makinedeki R2 kimliğini gerektirir: `cloud/access.py: remote_raster_session`).
   - Önbellek kopyası tahliye edilebilir: her kullanım öncesi yeniden `materialize` isteyin; yolu kalıcı saklamayın.
   - Hesaplama kirası: `materialize` isteğine `"lease_seconds"` (0 < s ≤ 86400) eklenirse bulut kopyası bu süre boyunca
     tahliyeye karşı korunur; yanıt `compute_lease {lease_id, expires_at, objects}` taşır. Kira, malzemeleştirme kirası
     bırakılmadan önce alınır (arada korumasız an yoktur). `POST /api/data/v1/materialize/lease {"lease_id",
     "lease_seconds"}` uzatır, `{"lease_id"}` bırakır (yalnız bileşen anahtarıyla; süresi dolmuş kira canlandırılmaz →
     409 `lease_not_active`, yeniden `materialize` isteyin). Süresi dolan kira kendiliğinden düşer; yerel sürümde kira
     gerekmez (`not_applicable_local_release`). İstemci: `HttpDataSource.leased_member(...)` blok bitince bırakır.
     `lease_seconds` verilmezse davranış değişmez.
4. Kısıtlı (`RESTRICTED`/`UNKNOWN`) veri için istekler `X-Thermalis-Component-Token` başlığını taşır. Belirteç yerel
   kullanıcı yapılandırma klasöründen okunur; koda, günlüğe, çıktıya yazılmaz.

Ayrıntı ve hata kodları: [data-architecture.md](data-architecture.md) §6–7, [raster-collections.md](raster-collections.md),
[source-bundles.md](source-bundles.md).

## 4. İz sürülebilirlik ve sonuç sözleşmesi (ANALYSIS LAB — yerel kısım uygulandı)

Her analiz çalıştırması ve türetilmiş ürün en az şunları kaydeder (HEAT kararları bunu zorunlu kılar):

- Her girdi için `dataset_id`, paket sürümü, `dataset_version`, `content_id`; raster üyeleri için `item_id`, üye adı ve
  SHA-256 (DATA yanıtlarında hazır).
- Yöntem sürümü, parametreler, kod commit'i, çalıştırma zamanı ve operatör onayı.

**Uygulandı (yerel, HEAT CP00 ile):** `thermalis.analysis.heat.result/1` (`src/thermalis/analysis/heat/contracts.py`).

| Kimlik | Tanım |
| --- | --- |
| hesap kimliği (`computation_fingerprint`, `result_id`) | Kanonik JSON (UTF-8, NFC, sıralı anahtar, NaN/±Inf red, `-0.0→0.0`) üzerinden SHA-256: sabitlenmiş girdiler (`InputPin`), üst sonuç kimlikleri, yöntem ve parametreler, grid/CRS/sınır referansları, zaman tanımı, kod parmak izi (`thermalis/analysis/heat` paketindeki `.py/.json` içerikleri) ve ortam parmak izi (Python, GDAL, PROJ, GEOS, numpy, OS ailesi). Zaman damgası, yol, sunum dili ve çalıştırma kimliği GİRMEZ (girmeye çalışırsa reddedilir). |
| çalıştırma kimliği (`run_id`) | Tek yürütme; zaman damgası içerir. |
| çıktı içerik kimliği | `manifest.json`: her dosyanın SHA-256'sı. |
| yayın kimliği | `publication_id`; kalıcı yayın yapılana kadar `null`. |

Sabitleme: ANALYSIS LAB her bileşeni envanterdeki **kendi `dataset_version`'ı** ile (paket `current_version`'ı ile değil;
değişmeyen bileşen yeni pakette eski mantıksal sürümünü korur) **açık sürüm isteyerek** çözer; tanımlayıcı başka sürüm
döndürürse `pinned_version_mismatch` ile durur (sessiz ikame yok); `content_id` yoksa girdi reddedilir. Sonucu üreten
her kaynak (CRS kaydı ve grid tanımı dahil) sonucun `inputs` alanında sabitlenir. CRS referansı (`crs_ref`)
`thermalis.analysis.heat.crs-semantic/2` kayıpsız anlamsal biçimin özetidir: yalnız görüntü etiketleri atılır; datum
ensemble, dinamik çerçeve, epoklar, eksen, düşey/bileşik ve bound semantiği korunur; ham tanım kimliği ve PROJ eşdeğerlik /
yetkili kimlik tespiti ayrı kaydedilir; yetkili kodlar PROJ veritabanından çözülür (GDAL süreç durumundan bağımsız).
Bilimsel statü (`STATUSES`), sahip onayı ve yayın durumu ayrı alanlardır; statü kontrol sonuçlarından türetilir
(uygulama kontrolü başarısızsa `FAILED_QA`). Türetilmiş erişim (`derived_access`) girdilerin en kısıtlayıcı sınıfıdır;
RESTRICTED/UNKNOWN girdi varsa yeniden dağıtım `not_permitted`. Tam git commit'i ve kirli çalışma ağacı bayrağı iz
kaydıdır, hesap kimliğine girmez. Yeni/ilgisiz koleksiyonlar mevcut sonuç kimliklerini değiştirmez (envanter
uzlaştırması ayrı kaydedilir); etkilenen sonuçlar yalnız fiilî etkin bağımlılıklar üzerinden `STALE` olur, tarihsel
yürütmeler değiştirilmez. Yerel yerleşim: `<veri kökü>/analysis_lab/HEAT/<şehir>/CP00/runs/`. Veri API'si adresi
ayrıştırılarak doğrulanır: yalnız `http` ve tam olarak `127.0.0.1` / `localhost` / `::1`.

Hazırlık sözleşmesi (`data_readiness.csv`): kaynak durumu `available | unreadable | inaccessible | semantics_unverified |
missing` — **desteklenmeyen okuyucu eksik veri değildir**; yöntem geliştirme, zorunlu girdi, üst sonuç, bağımsız doğrulama,
çapraz-CRS işlemi, bilimsel çıktı kabulü ve kabul tavanı (`acceptance_ceiling`, `owner_approval_allowed`,
`acceptance_constraints`) ayrı sütunlardır.

Kabul kapıları (`thermalis.analysis.heat.acceptance-gate/1`, `acceptance.py`): şehir kapsamlı sahip kararı kaydından
(`resources/owner_decisions/<şehir>.json`) ve bağımlılık grafiğinden türetilir. `result_record` CP01–CP23 için kapıyı zorunlu
tutar; tavanı aşan statüyü ve engelli ailenin sahip onayını reddeder, kararın sınırlamalarını kayda ekler. Onay durumları:
`PENDING_OWNER_REVIEW | OWNER_ACCEPTED_WITH_CONDITIONS | OWNER_APPROVED | OWNER_REJECTED`.

**Türetilmiş ürün sözleşmesi (DATA, P1 altyapısı):** [data-architecture.md](data-architecture.md) §8a — `THERMALIS_DERIVED` koleksiyonları, `derived/` kökü, v2 işaret ve başvurular, durum/saklama defteri, kapalı-başarısız kapılı okuyucular. Canlı yayın ayrı sahip yetkisi ister.
Türetilmiş ürünler kaynak sürüm öneklerine (`releases/…`) yazılmaz.

**ANALYSIS paketleme ve tüketim (P2, `src/thermalis/analysis/derived_package.py`):**
- *Paket planı* (`plan`, salt okuma): yalnız sahip kabulü almış **güncel** kayıt girdisinden. Yürütme manifesti kayıt
  girdisindeki SHA ile, her dosya manifestle (SHA + boyut), kabul kaydı `decision_ref` SHA'sıyla, kapı hücre listesi ve
  hücre karar dosyaları (CP01-D5) kendi SHA'larıyla doğrulanır; uymayan her şey `release_not_eligible` vb. ile reddedilir.
  Kimlik `THERMALIS_DERIVED/<ANALİZ>_<CP>/<ŞEHİR>`; sürüm `<N>.0.0` (DATA semver sözleşmesi), `N` = checkpoint'te kabul
  almış girdiler arasındaki değişmez kabul olayı sırası (kayıt sırası değil; sonraki kabul/yerini alma ile değişmez;
  kayıtta `acceptance.ordinal = a<N>`). Bileşenler: `scientific/` (yürütme + manifest),
  `archive_figures/<pres_id>/` (kabul kaydında SHA'sı bağlı sunum paketi; başvurulu varlık içeren paket reddedilir),
  `records/` (kabul kaydı baytları, kapılar, karar kayıtları, kayıt girdisinin değişmez kimlik alanları, soy).
  `write_plan` yalnız-oluşturdur (aynı içerik idempotent, farklı içerik `package_plan_conflict`). Bu modül yayın yapmaz.
- *Kapılar:* kabul kaydının `downstream_gate`'i (CP01-G1, 713 hücre) → `exclude_cells`, kapsam `scientific/lst_scene/*.tif`;
  `CP00.crs_registry` (sahip kararıyla bayat arşiv) ve çağıranın verdiği bayat ürünler → `not_authorized_input`; dosya
  eşlemesi bilinmeyen bayat ürün paketi uygun dışı yapar. Kabul kaydının `comparison_gate`'i (CP02-C1) →
  `comparison_restricted`: açık üye listesi (joker yok) + SHA bağlı `records/gates/<id>.json`
  (`thermalis.derived-restrictions/1`: üye → `regimes_present`, `trend_permitted=false`,
  `physical_change_inference_permitted=false`; sürüm V4 durumları). `COMPARISON_GATED` checkpoint'lerinde (CP02) kapı
  zorunludur; kapı üyesi pakette yoksa paket uygun değildir.
- *Uzantılar:* `EXTENSIONS` checkpoint'lerinde (CP02 aylık/yıllık ürünleri) kabul kaydı ve girdi kökeni aynı uzantı
  kimliğini taşımalı; uzantı manifesti kabul kaydındaki SHA'ya ve kabul edilen yürütmenin manifest SHA'sına bağlıdır.
  Pakette `scientific/temporal/...` altında; kimlik `identities.extension_ids`.
- *Karşılaştırma kararı* (`authorize_comparison`, tek karar noktası; kural DATA `comparison_decision` ile aynı): tekil
  okuma serbesttir (`comparison_restricted` sonuçta bildirilir); iki üyenin birlikte kullanımı yalnız bu fonksiyonla.
  Eğilim / fiziksel değişim / nedensel atıf her zaman reddedilir; rejimler arası karşılaştırma yalnız birleşik rejim
  kümesindeki tüm çiftler V4 PASS ise; kapsam dışı üye (`derived_comparison_not_covered`), bilinmeyen rejim,
  değerlendirilmemiş çift veya kurcalanmış kısıt → ret (`derived_comparison_not_authorized` vb.). Yerel yürütme yoksa
  bağlı türetilmiş sürümde `cloud.derived.authorize_comparison` uygulanır.
- *Tek çözücü* `accepted_product` / `accepted_raster`: yerel kabul edilmiş yürütme (manifest SHA = kayıt, üye SHA = manifest)
  varsa yerel, yoksa DATA türetilmiş sürümü (`authorized_current`, SHA doğrulamalı). İki yolda aynı kapılar: bayat ürün
  analiz girdisi olamaz; G1 kapılı LST yalnız `accepted_raster` ile hücreler maskelenerek verilir. Yerel üye bozuksa sessizce
  başka kaynağa geçilmez (`local_product_integrity_failure`). Yerelde güncel kabul varsa: yürütme klasörü yoksa türetilmiş
  sürüm yalnız bu kabule (`entry_id` + yürütme manifest SHA) bağlıysa kullanılır (`derived_release_acceptance_mismatch`);
  klasör var ama manifest yok/farklıysa geri dönüş yok (`local_manifest_integrity_failure`). Çağıranın `stale_products`
  kısıtları, bilinen güncel kabul girdisinin kalıcı `stale_flags[].reasons[].product` bayrakları ve bu girdi için yazılmış
  plan(lar)ın `not_authorized_input` kapıları planlamada ve her iki yolda (yerel yürütme yokken bağlı türetilmiş yol dahil)
  uygulanır; bütünlüğü bozuk plan → `package_plan_integrity_failure`, ürüne/dosyaya eşlenemeyen bayrak → ret
  (`stale_flag_unmapped` / `release_not_eligible`). `archive` amacı kapıları uygulamadan listeler (türetilmiş yolda
  sürüm kapılarına ek olarak uyan yerel kısıtlar `gates_unapplied` ve `local_restrictions_unapplied` içinde).
- *Yayın girdileri* (`release_inputs`): `plan` aynı girdi için kaydedilmiş planların kısıtlarını yeni planda korur
  (aynı kimlik farklı içerik → `package_plan_restriction_conflict`). `release_inputs` önce plan bütünlüğünü
  (`package_plan_integrity_failure`), planın hâlâ güncel kabul girdisine ait olduğunu (`package_plan_not_current`) ve
  girdinin bilinen kısıtlarını (kalıcı bayraklar + kaydedilmiş plan kapıları) birebir içerdiğini
  (`package_plan_restrictions_missing`) doğrular; bozuk kayıtlı plan da reddedilir.
- *Kabul kaydı:* `publications[]` yalnız-ekleme (`record_publication`), kimlik özetine girmez; `publication_status` değişmez.
- *CP01-D7:* İstanbul CP01 sabit karşılaştırma aralığı 15–55 °C ayrı karar olarak kodlandı; CP01-D4 dokunulmadan tarihsel
  kural kanıtı olarak kalır (sunum kimliği değişmez). Teknik doğrulamada `normalization_confirmed` =
  `APPROVED_RANGE_CONFIRMED` **veya** (`REQUIRES_OWNER_APPROVAL` ∧ D7 `ACCEPTED` ∧ onaylı aralık = D7 aralığı).

### DATA'ya iletilen CP00 bulguları (DATA sorumluluğu; ANALYSIS LAB değiştirmez)
Tam liste ve öncelik (sahip kararı OD-8 ile onaylı): [analysis-lab/HEAT-CP00-DATA-HANDOFF.md](analysis-lab/HEAT-CP00-DATA-HANDOFF.md) (HD21 zaman
sürekliliği ve boş tablolar, HD12 karışık referans tarihi, HD08 tanımlayıcı CRS'i, HD10 yinelenen göller, HD01 kayıt dışı
ebeveyn dışı alanlar, HD04/ERA5 okuyucu gereksinimleri, eksik kaynak öncelikleri, jeodezik kanıt talebi, doğrulanmış
kıyı çizgisi gereksinimi).

### Haritalar: ortak kartografik motor (SCE)
ANALYSIS LAB haritaları yalnız `src/thermalis/analysis/cartography` ile üretilir (stil `SCIENTIFIC_ATLAS_V1` 1.0.0,
sahip kabulü 2026-12-04). Motor DATA'yı yalnız Read API ile okur, sonuçları çalıştırma manifestinden SHA doğrulamalı
alır ve çıktıyı veri kökünde tutar; R2'ye yüklemez. Arayüz ve checkpoint gereksinimleri:
[analysis-lab/cartography/README.md](analysis-lab/cartography/README.md). CP01 ve sonrası için SCE genel sonuç
bağdaştırıcısı yalnız sonuç kaydının `outputs` alanında **bildirilen** öğeleri okur (manifest SHA doğrulamalı); checkpoint
MapSpec'lerini kuran kod `src/thermalis/analysis/presentation/` altındadır (HEAT kod parmak izinin dışında, böylece sunum
değişikliği bilimsel sonuç kimliğini değiştirmez).

### Raster üyesi okuma (HEAT CP01)
`data_client.materialize_member(id, version, item, asset)` → `POST /api/data/v1/materialize`; dönen yerel kopya
kayıttaki SHA-256 ile **yeniden** doğrulanır, uyuşmazlık çalıştırmayı durdurur. Tablolar Parquet (`pyarrow`, zstd) +
deterministik CSV olarak yazılır.

### Yürütme, kabul ve STALE (ANALYSIS LAB; DATA değişmez)

ANALYSIS LAB sonuçlarını yalnız kendi veri kökü alanında (`analysis_lab/`) yönetir: kabul kaydı, ürün düzeyinde
bayatlık, yürütme kipleri ve işler [analysis-lab/EXECUTION.md](analysis-lab/EXECUTION.md)'de. Bayatlık için DATA'dan
yalnız okunur (tanımlayıcıdaki sürüm/içerik kimliği, koleksiyon öğelerinin üye SHA-256'ları); DATA erişilemezse
sonuç `unverifiable` olur, bayat sayılmaz. Yeni okuma/iş yüzeyi `/api/analysis/v1/...` DATA uç noktalarını
değiştirmez; üretim yürütmesi DATA'ya aynı yerel API ve bileşen anahtarıyla bağlanır.

## 5. DATA'nın garanti ettiği / etmediği

| Garanti eder | Etmez |
| --- | --- |
| Commit'li sürümün baytları değişmez; okunan her nesne SHA-256 ile doğrulanır | Bir verinin belirli bir analize bilimsel uygunluğu |
| Kalite sınıfı, hazırlık beyanı ve sınırlamalar kaynaktan, yükseltilmeden | Ortak ızgara/CRS'e uyumlaştırılmış veri |
| Bilinmeyen değer `UNKNOWN`/`null` kalır | Eksik değerin sıfır sayılabileceği |
| Etiketler ve kayıtlar boş kökten R2 ile yeniden kurulur | Önbellek kopyasının kalıcılığı |

### HEAT CP03 · sınırlı kabulün yerel görünümü

İstanbul HEAT ekranı, yerel arayüz oturumu veya bileşen yetkisi ile
`GET /api/analysis/v1/heat/istanbul/cp03/results` üzerinden kabul durumunu, koleksiyon sürümünü,
ürün ve destek özetlerini, raster adlarını, V01–V10 kontrollerini ve harita listesini okur.
`GET /api/analysis/v1/heat/istanbul/cp03/maps/{map_id}` yalnızca bu sürüme bağlı TR/EN PNG önizlemesini verir.
DATA türetilmiş sürüm okuyucusu üzerinden güncel durum, izin ve içerik özeti doğrulanır.
Okuyucu erişilemezse sonuç sunulmaz. Oturum tek başına bilimsel erişim izni sağlamaz.
CP03-C1 geçerlidir. Bu görünüm yeniden dağıtım, üretim veya bilimsel onay vermez.
