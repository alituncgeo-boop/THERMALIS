# MapSpec — `thermalis.cartography.map-spec/1`

MapSpec, bir paftanın **tek** tanımıdır: neyi (bilimsel kimlik ve anlam), nereden (yetkili başvurular), nasıl
(semboloji, düzen, dil, dışa aktarım) ve hangi yönetişimle (çıktı sınıfı, erişim, lisans) göstereceğini bildirir.
Motor bildirilmeyen hiçbir şeyi çıkarsamaz; girdilerden türetilebilen her şeyi (CRS, ızgara, erişim sınıfı, kabul
statüsü, sınırlılıklar) türetir ve bildirilenle **karşılaştırır** — uyuşmazlık hatadır, sessizce düzeltilmez.

Örnek MapSpec'ler: `thermalis.analysis.cartography.examples.synthetic_spec()` (yalnız sentetik). Gerçek veri
MapSpec'leri veri kökünde tutulur ve repoya girmez.

## Doğrulama ilkeleri

- Tüm bulgular tek seferde raporlanır (`SpecValidationError.issues`: `code`, `field`, `detail`). İlk hatada durulmaz.
- Bilinmeyen alan reddedilir (`unknown_top_level_field`, `unknown_field`, `unknown_layer_field`, `unknown_ref_field`).
- Herhangi bir değerde yerel yol, UNC yolu veya URL (`http(s)://`, `s3://`, …) reddedilir (`forbidden_path_or_url_value`);
  `path`, `file`, `url`, `uri`, `href`, `src`, `location` gibi anahtarlar reddedilir (`forbidden_reference_key`).
- `spec_sha256` türetilmiş alandır; doğrulama her seferinde yeniden hesaplar.
- Yasak paletler (jet, rainbow, turbo, hsv, nipy_spectral, …) `prohibited_palette`; QA'dan geçemeyen kayıtlı paletler
  `palette_rejected_by_qa` ile reddedilir. Palet sürümü kayıtla aynı olmalıdır.

## Başvuru türleri

| `kind` | Alanlar | Kaynak | Not |
| --- | --- | --- | --- |
| `heat_result` | `result_id`, `item` (+ isteğe bağlı `layer`) | `<analysis_lab>/…/<run>/manifest.json` | dosya SHA-256 doğrulanır; kabul kapısı ve sınırlılıklar kalıtılır; `layer` yalnız sonuç kaydında bildirilmiş katman listesinden bant seçer (bant açıklaması eşleşmeli; aksi `result_layer_missing` / `result_layer_mismatch`) |
| `data_source` | `dataset_id`, `version`, `sublayer?` | DATA Read API (`127.0.0.1`) | sürüm sabitlenmelidir; erişim reddi `data_access_denied` |
| `fixture` | `fixture_id` (`synthetic.<alan>.<ad>`) | `cartography/fixtures.py` | yalnız `output_class = synthetic_fixture` |
| `context_resource` | `resource_id`, `clip_lonlat` | Coğrafi Bağlam Kaydı (`context_registry.json`, doğrulanmış yerel kopya; ağ yok) | yalnız `context_fallback: true` başvuru katmanında; kaynağın kayıttaki `main_map_fallback_role` alanı katman rolüne eşit olmalı (aksi `context_resource_not_authorized_for_role`) |

### Yedek bağlam (`context_fallback`)

Birincil bağlam kaynaklarının (DATA deniz/iç su/bağlam karası) bildirdiği kapsam çerçeveyi örtmüyorsa, isteğe bağlı
yedek katman yalnız **çerçeve − birincil kapsam − çalışma alanı** boşluğuna, kendi geometrisiyle çizilir:

- deniz rengi boşluğa yayılmaz, kıyı uydurulmaz; birincil geometri değiştirilmez veya örtülmez;
- yedek kara harita zemini ("alan dışı") renginde, sınırsız çizilir (karayı suyun yokluğundan çıkarmaz);
- birincil kapsam kenarı ile birincil geometrinin kesim kenarı arasındaki şerit 0,5 mm dikiş kapatma bandıyla
  birincil dolguların **altına** çizilerek kapatılır (`seam_closure_mm`);
- iki kaynağın da kapsamadığı artık boşluk "bağlam verisi yok" taramasıyla kalır;
- manifest `context_coverage.fallback`: katman kayıtları, kapsanan alan, dikiş QA'sı (kapsam kenarında deniz
  sınıflaması uyuşmazlığı, 0,25 mm tolerans; kaydedilir, düzeltilmez) ve kaynağın sınırlılık metni.

`presentation.context_fallback_mode: underlay` seçilirse yedek katman yalnız boşluğa değil, **çerçeve − çalışma alanı**
bölgesine tek, sürekli bir zemin olarak çizilir; birincil bağlam üstte kalır. Böylece birincil kapsamın düz kenarı
kıyıda basamak üretmez. Yedeğin birincil kara üstünde su gösterdiği alan (`fallback_water_over_primary_land`: alan,
parça sayısı, yaklaşık en büyük şerit genişliği) manifestte kaydedilir, düzeltilmez. Yedek hiçbir zaman maske değildir.

Varsayılan (yedek bildirilmemiş) davranış ve kilitli stil değişmez.

## Çıktı sınıfları ve bindirme politikası

| `output_class` | Girdiler | Dizin | Pafta işareti |
| --- | --- | --- | --- |
| `production` | `heat_result` / `data_source` | `production/` | yok (işaret varsa QA FAIL) |
| `synthetic_fixture` | yalnız `fixture` | `synthetic_fixtures/` | "SENTETİK TEST VERİSİ" |
| `local_preview` | `heat_result` / `data_source` | `previews/` | "YEREL ÖN İZLEME" (+ "doğrulanmamış çakıştırma" yalnız doğrulanmamış işlem varsa) |

`overlay_policy = local_provisional_preview` yalnız `local_preview` ile geçerlidir: bilinen doğruluğu olmayan (ballpark)
koordinat işlemi kullanılabilir, kayıt `authorized: false` olarak tutulur, sınırlılık eklenir ve pafta asla yayına
uygun olmaz. Diğer tüm sınıflarda doğrulanmamış koordinat işlemi `unverified_coordinate_operation` ile engellenir.

**Sahip kararıyla yetkilendirilmiş koordinat işlemi.** MapSpec dışında, çağıran `ResolveContext.authorized_operations`
ile bir kayıt verebilir: `operation_id`, `source_crs_id`, `target_crs_id` (`crs:` kimlikleri), `proj_pipeline`
(`+proj=pipeline`, ballpark içeremez), `decision_ref`, `decision_status`, `authorized_applications` (boş olamaz),
`accuracy_statement`. PROJ doğrulanmış işlem bulamadığında SCE yalnız **tam** (kaynak, hedef) kimlik eşleşmesinde bu
boru hattını uygular; kayıt `authorization: owner_decision`, `accuracy_m: null` ile tutulur ve paftaya
"… authorized by {decision_ref} ({decision_status}) for {applications} only; not a proven positional accuracy"
sınırlılığı eklenir. Eşleşme yoksa engel aynen kalır; birden çok eşleşme `ambiguous_authorized_operation`, eksik/geçersiz
kayıt `invalid_authorized_operation*` hatasıdır. Yetki SCE'de üretilmez; HEAT için kaynak OD-2 v2 sahip kararıdır.

## Maske semantiği

Durum kodları değerden bağımsızdır: `valid`, `nodata`, `quality_excluded`, `outside_domain`, `water`,
`unknown_surface`, `out_of_range_low`, `out_of_range_high`. NaN/±Inf hiçbir zaman değer olarak boyanmaz (NoData).
`not_applicable ≠ missing ≠ 0`. Geçerli su değerleri varsayılan olarak NoData yapılmaz (`water_policy`).

## Sınıflar

Aralıklar sağdan kapalıdır: `(a, b]`; alt ucu açık olmayan ilk sınıf `[e0, e1]`. Uçları kapalı sınıflamada aralık
dışı değerler için `under_over_policy` zorunludur (`extend_end_colors`, `distinct_out_of_range`, `error`).
Veri bağımlı sınırlar (eşit aralık, çeyreklik, doğal kırılma, standart sapma) yalnız sunumdur, tam raster örneğinden
(NoData/maske hariç; > 1000×1000 ise deterministik seyreltme) türetilir, okunaklı basamağa yuvarlanır ve ham sınırlar
ile yuvarlama basamağı manifestte kaydedilir.

## Alan tablosu

Bu tablo `spec.field_table()` çıktısıdır; `tests/test_cartography_docs.py` her alanın burada bulunduğunu denetler.
| Grup | Alan | Tür | Zorunlu | Kural |
| --- | --- | --- | --- | --- |
| (root) | `map_spec_version` | string | evet | must equal 'thermalis.cartography.map-spec/1' |
| identity | `map_id` | slug | evet | lowercase slug, 3-96 chars |
| identity | `scientific_result_id` | result_id\|null | hayır | required when product_type=scientific_result; must match a heat_result ref |
| identity | `analysis_id` | string\|null | hayır | required when product_type=scientific_result |
| identity | `analysis_stage` | string\|null | hayır | checkpoint id (e.g. CP00) for scientific results |
| identity | `product_id` | slug | evet | stable product identifier |
| identity | `product_type` | enum | evet | scientific_result\|source_reference\|synthetic_fixture |
| identity | `variable_id` | slug | evet | variable identifier |
| identity | `study_area_id` | slug | evet | study area identifier (no city logic in the engine) |
| identity | `comparison_group_id` | slug\|null | hayır | when set, comparison policies must be shared_group |
| semantics | `quantity_kind` | translation key | evet | quantity.<kind> must exist in every locale |
| semantics | `quantity_semantics` | enum | evet | ratio_sequential\|interval_sequential\|signed_difference\|nominal\|ordinal\|binary\|cyclic\|uncertainty |
| semantics | `unit` | enum | evet | degC\|K\|m\|km\|deg\|percent\|persons_per_km2\|1 |
| semantics | `measurement_support` | string | evet | e.g. 30 m pixel, polygon, point |
| semantics | `spatial_resolution` | number\|'not_applicable'\|'unknown' | evet | metres |
| semantics | `temporal_support` | string\|'not_applicable'\|'unknown' | evet | e.g. instantaneous scene |
| semantics | `acquisition_time` | string\|'not_applicable'\|'unknown' | evet | ISO 8601 or explicit state |
| semantics | `analysis_period` | string\|'not_applicable'\|'unknown' | evet | ISO 8601 interval or explicit state |
| semantics | `aggregation_method` | string\|'not_applicable' | evet | aggregation semantics |
| semantics | `scientific_acceptance_status` | string | evet | must equal the status derived from inputs (never upgraded) |
| semantics | `uncertainty_policy` | enum | evet | not_represented_documented\|separate_map\|represented_in_map\|not_applicable |
| semantics | `validity_limitations` | list[string] | evet | must include every limitation inherited from inputs |
| spatial | `input_dataset_refs` | list[ref] | evet | data_source/fixture/context_resource refs used by layers; context_resource = {'resource_id': geographic context registry id, 'clip_lonlat': [minlon, minlat, maxlon, maxlat]}, allowed only on a reference layer declared 'context_fallback': true (roles sea\|context_land), drawn only outside the declared coverage of the other context layers |
| spatial | `upstream_result_refs` | list[ref] | evet | heat_result refs used by layers |
| spatial | `study_area_geometry_ref` | layer_id | evet | id of the study_area reference layer |
| spatial | `geographic_context_refs` | list[layer_id] | evet | ids of context layers (may be empty) |
| spatial | `source_crs` | 'from_inputs'\|crs id | evet | declared source CRS; checked against inputs |
| spatial | `display_crs` | object | evet | {'native_of': layer_id} or {'definition': 'AUTH:CODE'} |
| spatial | `coordinate_operation_refs` | list | evet | recorded by the engine; declared entries must match |
| spatial | `grid_ref` | string\|'not_applicable' | evet | analytical grid identity for rasters |
| spatial | `map_extent` | object | evet | {'mode':'study_area','margin_fraction':0..0.5} or {'mode':'explicit','bounds':[4]} |
| spatial | `geometry_type` | enum | evet | raster\|polygon\|point\|mixed; must match the thematic layer kind (raster_*→raster, polygon_*→polygon, point→point) |
| spatial | `thematic_layers` | list[layer] | evet | exactly one thematic layer in V1 |
| spatial | `reference_layers` | list[layer] | evet | roles: study_area\|admin_district\|admin_neighborhood\|context_boundary\|context_land\|sea\|inland_water\|hillshade\|locator_country\|place_names |
| spatial | `overlay_policy` | enum | evet | verified_only\|local_provisional_preview; preview only with output_class=local_preview |
| masks | `valid_data_mask` | layer_id\|'not_applicable' | evet | same grid as thematic raster |
| masks | `nodata_mask` | 'from_raster_nodata'\|'not_applicable' | evet | NoData semantics |
| masks | `quality_exclusion_mask` | layer_id\|'not_applicable' | evet | same grid as thematic raster |
| masks | `physical_surface_mask` | object\|'not_applicable' | evet | {'layer_id','status':'provisional\|verified'}; provisional can never be shown as verified |
| masks | `outside_domain_policy` | enum | evet | show_as_outside_domain\|not_applicable |
| masks | `unknown_surface_policy` | enum | evet | show_as_unknown\|not_applicable |
| masks | `water_policy` | enum | evet | values_shown\|masked_as_water\|not_applicable; valid water values are never NoData by default |
| symbology | `classification_method` | enum | evet | fixed_thresholds\|user_breaks\|equal_interval\|quantile\|natural_breaks\|standard_deviation\|continuous\|diverging\|logarithmic\|categorical |
| symbology | `class_breaks` | list[number]\|null | hayır | strictly increasing; required for fixed_thresholds/user_breaks |
| symbology | `open_ended` | object | hayır | {'low':bool,'high':bool} for classified maps |
| symbology | `n_classes` | int\|null | hayır | data-dependent methods only (2..12) |
| symbology | `presentation_only` | bool | hayır | must be true for data-dependent methods |
| symbology | `normalization` | object\|null | hayır | {'vmin','vmax'} for continuous/diverging/logarithmic |
| symbology | `palette_id` | palette id | evet | registered, QA-passing, semantically compatible palette |
| symbology | `palette_version` | string | evet | must equal the registry version (stale pins rejected) |
| symbology | `center_value` | number\|null | hayır | required for diverging |
| symbology | `valid_range` | [min,max]\|null | hayır | physical plausibility range; values outside are a blocking QA finding |
| symbology | `under_over_policy` | enum | evet | not_applicable\|extend_end_colors\|distinct_out_of_range\|error |
| symbology | `nonpositive_policy` | enum\|null | hayır | logarithmic only: mask_as_nodata\|error |
| symbology | `categories` | list\|null | hayır | categorical: [{'code','label_key','color_index'}] |
| symbology | `comparison_color_policy` | enum | evet | not_applicable\|shared_group |
| symbology | `comparison_extent_policy` | enum | evet | not_applicable\|shared_group |
| symbology | `critical` | object\|null | hayır | {'classes': [kategori kodları (kategorik) veya sınıf indeksleri (sınıflı)], 'states': [nodata\|quality_excluded\|unknown_surface\|water\|out_of_range_low\|out_of_range_high]} — görüntü çözünürlüğünde görünür kalması gereken sınıf/kalite durumları; kaynakta bulunup görüntüde kaybolmaları **engelleyici** QA bulgusudur (alan büyütülmez, değer değiştirilmez; onaylı alternatif temsil gerekir) |
| presentation | `title_tr` | string | evet | 1-160 chars; never auto title-cased |
| presentation | `title_en` | string | evet | 1-160 chars; title case applied by the author, documented |
| presentation | `subtitle_tr` | string\|null | hayır | optional |
| presentation | `subtitle_en` | string\|null | hayır | optional |
| presentation | `locale` | enum | evet | tr-TR\|en\|both (both = two independent sheets) |
| presentation | `style_profile` | style id | evet | registered style profile |
| presentation | `layout_profile` | layout id | evet | wide_atlas\|a3_landscape\|a4_landscape\|journal_figure |
| presentation | `export_profiles` | list[export id] | evet | registered export profiles |
| presentation | `annotation_policy` | enum | evet | none\|names_from_context |
| presentation | `temporal_display_policy` | enum | evet | undated_caption_required\|undated_not_time_dependent |
| presentation | `district_labels` | bool | hayır | label district polygons (collision-aware) |
| presentation | `color_mode` | enum | hayır | colour\|monochrome (varsayılan colour). monochrome: açıkça seçilen gri tonlu sunum; tüm renkler aynı CIE L*'li nötr gri. Simetrik ıraksak işaret yalnız açıklıktan okunamaz: sınıflı ıraksak haritada merkez altı sınıflar −45° tarama ile yedek kodlanır; sürekli ıraksak harita ve kategoriler arası en küçük ΔL* < 15 olan kategorik harita QA'da **engelleyici** (profil uygun değil) |
| presentation | `locator` | object\|null | hayır | {'country_code': ISO3 (Natural Earth ADM0_A3), 'place': Natural Earth place name, isteğe bağlı 'frame_outline': auto\|none (auto = ana çerçeve dış hattı yalnız görüntü datumu bağlam datumuna eşitse; none = yalnız yer işareti)} — country locator from the Geographic Context Registry (cartographic context only, WGS 84; restricted geometries are never transformed) |
| presentation | `study_area_semantics` | enum | hayır | study_area\|data_coverage\|administrative_boundary (varsayılan study_area). administrative_boundary: study_area katmanı sunum kırpması için kullanılan idari birim sınırıdır (fiziksel kara maskesi değil); lejantta "İdari sınır" / "Administrative boundary" ve "İdari alan dışı" / "Outside administrative area". data_coverage: study_area katmanı tematik sonucun bildirilmiş veri kapsamıdır (idari veya analiz alanı sınırı değil); yalnız lejantta dış hat ("Veri kapsamı sınırı" / "Data coverage boundary") ve dış dolgu ("Veri kapsamı dışı" / "Outside data coverage") sözcükleri değişir; stil, renk ve çizim değişmez |
| presentation | `legend_variant` | enum | hayır | standard\|concise (default standard); concise = short context terms (sea, inland water without the 'outside study area' qualifier) and internal-boundary line samples on a neutral contrast backing instead of a representative thematic colour; style colours, widths and symbols unchanged |
| presentation | `context_fallback_mode` | enum | hayır | gap_only\|underlay (default gap_only); gap_only = fallback context drawn only where the primary context sources declare no coverage; underlay = fallback context is one continuous background under the whole frame outside the study area and the primary context is drawn on top (no straight coverage-edge cut; fallback water over primary land is recorded in QA) |
| presentation | `legend_range_endpoints` | bool | hayır | default false; true = the continuous colour bar also labels the actual normalization endpoints (vmin, vmax); regular interior ticks closer than 0.3 tick steps to an endpoint are dropped; values and colours unchanged |
| governance | `output_class` | enum | evet | production\|synthetic_fixture\|local_preview |
| governance | `source_restrictions` | 'inherit' | evet | restrictions are always inherited from inputs |
| governance | `derived_access_class` | 'inherit'\|PUBLIC\|RESTRICTED\|UNKNOWN | evet | explicit value must equal the inherited class |
| governance | `licenses` | list[string] | evet | declared licences; inherited licences are added |
| governance | `required_attribution` | list[{tr,en}] | evet | source lines shown on the sheet |
| governance | `software_provenance` | 'engine_recorded' | evet | always recorded by the engine |
| governance | `input_fingerprints` | 'engine_recorded' | evet | always recorded by the engine |
| governance | `approval_refs` | list | evet | owner approval references; the engine never creates approval |
