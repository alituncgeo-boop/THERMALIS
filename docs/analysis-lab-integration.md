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
4. Kısıtlı (`RESTRICTED`/`UNKNOWN`) veri için istekler `X-Thermalis-Component-Token` başlığını taşır. Belirteç yerel
   kullanıcı yapılandırma klasöründen okunur; koda, günlüğe, çıktıya yazılmaz.

Ayrıntı ve hata kodları: [data-architecture.md](data-architecture.md) §6–7, [raster-collections.md](raster-collections.md),
[source-bundles.md](source-bundles.md).

## 4. İz sürülebilirlik (ANALYSIS LAB gerekliliği — uygulanmadı)

Her analiz çalıştırması ve türetilmiş ürün en az şunları kaydetmelidir (HEAT kararları bunu zorunlu kılar):

- Her girdi için `dataset_id`, paket sürümü, `dataset_version`, `content_id`; raster üyeleri için `item_id`, üye adı ve
  SHA-256 (DATA yanıtlarında hazır).
- Yöntem sürümü, parametreler, kod commit'i, çalıştırma zamanı ve operatör onayı.

Çalıştırma kaydı şeması, türetilmiş ürün yayın protokolü ve bunların R2 yerleşimi **henüz tasarlanmadı**; ANALYSIS LAB
tasarladığında bu belgeye eklenir. Türetilmiş ürünler kaynak sürüm öneklerine (`releases/…`) yazılmaz.

## 5. DATA'nın garanti ettiği / etmediği

| Garanti eder | Etmez |
| --- | --- |
| Commit'li sürümün baytları değişmez; okunan her nesne SHA-256 ile doğrulanır | Bir verinin belirli bir analize bilimsel uygunluğu |
| Kalite sınıfı, hazırlık beyanı ve sınırlamalar kaynaktan, yükseltilmeden | Ortak ızgara/CRS'e uyumlaştırılmış veri |
| Bilinmeyen değer `UNKNOWN`/`null` kalır | Eksik değerin sıfır sayılabileceği |
| Etiketler ve kayıtlar boş kökten R2 ile yeniden kurulur | Önbellek kopyasının kalıcılığı |
