# THERMALIS Scientific Cartographic Engine (SCE) — entegrasyon rehberi

Durum: **CE00–CE05 uygulandı; CE06 sahip görsel ve teknik kabulü BEKLİYOR.** Stil, düzen, palet ve QA kuralları
`candidate` durumundadır. Motor hiçbir haritayı onaylamaz, yayınlamaz veya yüklemez.

İlke: *bilimsel analiz sonucu hesaplar; bilimsel kartografya sonucu iletir.* SCE, ANALYSIS LAB'in ortak, şehirden ve
analizden bağımsız pafta üretim katmanıdır (`src/thermalis/analysis/cartography`). Bilimsel değerleri, yöntemleri,
eşikleri, kabul statülerini veya kaynak verileri değiştirmez; yalnız MapSpec'te bildirilen, yetkili girdileri gösterir.

## Belgeler

| Belge | İçerik |
| --- | --- |
| [MAP-SPEC.md](MAP-SPEC.md) | MapSpec sözleşmesi (alan tablosu koddan üretilir, test eşleşmeyi denetler) |
| [ADR.md](ADR.md) | Mimari kararlar (ADR-CE-001 … 007) |
| [DESIGN-RATIONALE.md](DESIGN-RATIONALE.md) | Stil, palet, düzen ve QA eşiklerinin gerekçesi ve kökeni |
| [RTM.md](RTM.md) | Gereksinim izlenebilirlik matrisi (gereksinim → kod → test) |
| [LICENSES.md](LICENSES.md) | Palet, yazı tipi ve yazılım lisansları |
| [LIMITATIONS.md](LIMITATIONS.md) | Bilinen sınırlılıklar ve açık sahip kararları |
| [VISUAL-ACCEPTANCE.md](VISUAL-ACCEPTANCE.md) | CE06 görsel kabul raporu ve sahip kontrol listesi |

## Genel arayüz

```python
from thermalis.analysis.cartography import validate_map_spec, resolve_map_inputs, render_map, validate_map_artifacts

spec = validate_map_spec(spec_dict)            # SpecValidationError: tüm bulgular .issues içinde
res = resolve_map_inputs(spec, ctx)            # yetkili girdiler, CRS işlemleri, statü/erişim/sınırlılık kalıtımı
out = render_map(spec_dict, ctx, out_root)     # atomik bundle; dönüş: bundle göreli yolu, kimlikler, statüler, QA
rep = validate_map_artifacts(out_root / out["bundle"])  # bağımsız doğrulama (SHA, biçim, kimlik, statü)
```

`ctx = ResolveContext(data_source=HttpDataSource("http://127.0.0.1:8765"), analysis_root=<veri kökü>/analysis_lab)`.
Girdiler yalnız üç başvuru türüyle gelir: `heat_result` (ANALYSIS LAB çalıştırma manifesti, SHA doğrulamalı),
`data_source` (DATA Read API, sürümü sabitlenmiş) ve `fixture` (yalnız sentetik). Dosya yolu, URL veya imzalı URL
MapSpec'te **kabul edilmez**.

## CLI

```
pixi run python -m thermalis analysis carto render --spec <mapspec.json> [--out <kök>] [--api http://127.0.0.1:8765]
pixi run python -m thermalis analysis carto fixtures [--out <kök>]     # sentetik kabul seti (12 vaka)
pixi run python -m thermalis analysis carto validate <bundle dizini>
pixi run python -m thermalis analysis carto context prepare [--root <kök>]   # Natural Earth bağlamını indir + SHA doğrula
pixi run python -m thermalis analysis carto context verify  [--root <kök>]   # yerel bağlam kopyasını çevrimdışı doğrula
```

Coğrafi bağlam (CE06-A): ülke konum haritası ve EN deniz adları, `resources/context_registry.json` içinde sürüm ve
SHA-256 ile kayıtlı Natural Earth katmanlarından gelir. Ağ erişimi yalnız `context prepare` komutundadır; render
çevrimdışıdır ve bağlam yoksa engelleyici üretir. Bağlam yalnız kartografik bağlamdır (maske, analiz alanı veya
HD01/HD10 yerine geçmez; DATA koleksiyonu değildir; R2'ye gitmez). Ayrıntı: ADR-CE-002.

(`src` dizininden çalıştırılır.) Varsayılan çıktı kökü `<veri kökü>/analysis_lab/cartography`'dir; **repoya yazılmaz**.
Çıkış kodu: 0 = QA PASS/WARN, 1 = QA FAIL (bundle yine yazılır, engeller manifestte), 2 = MapSpec geçersiz veya girdi
engellendi (hiçbir dosya yazılmaz).

CLI kaydı `thermalis/cli.py` içindedir, `heat/cli.py` içinde değildir: HEAT kod parmak izi ve CP00 hesap kimlikleri
değişmez (test: `test_heat_package_does_not_depend_on_cartography`).

## Bundle düzeni

```
<kök>/<production | synthetic_fixtures | previews>/<map_id>/pres_<24 hex>/
    tr-TR_<profil>.<uzantı>   en_<profil>.<uzantı>      # TR ve EN ayrı paftalar (sessiz geri düşüş yok)
    tr-TR_caption.txt         en_caption.txt            # resim altı yazısı (sınırlılıklar dahil)
    manifest.json                                        # kimlikler, statüler, girdiler, QA, dışa aktarım doğrulaması
```

`manifest.engine.source_control` motor kodunun Git commit'ini ve izlenen dosyaların durumunu (`clean`/`dirty`/`unknown`)
kaydeder; yalnız kayıttır, sunum kimliğine girmez (kimlik zaten motor kodunun içerik parmak izini taşır) ve zaman
damgası, yol veya uzak adres içermez.

Yazım atomiktir: geçici `.stg-*` dizini → `os.replace`. Hata durumunda kısmi bundle kalmaz. Windows'ta 250 karakteri
aşan yol `output_path_too_long` ile reddedilir.

## Kimlik katmanları

| Katman | Kimlik | Neye bağlı |
| --- | --- | --- |
| Bilimsel | `sci:<24 hex>` | tematik girdi kimliği, ızgara, tüm girdi içerik SHA'ları, ürün türü — stil/dil/biçimden bağımsız |
| Sunum | `pres:<24 hex>` | bilimsel kimlik + MapSpec SHA + renk eşleme + palet/stil/düzen/çeviri/yazı tipi kayıtları + motor kod parmak izi + diller |
| Artefakt | `art:<24 hex>` | sunum kimliği + dil + dışa aktarım profili + biçim + DPI + sayfa + arka uç sürümleri |

## Yedi bağımsız statü

`scientific_input_status`, `scientific_acceptance_status`, `rendering_status`, `cartographic_qa_status`,
`owner_visual_approval_status` (motor her zaman `PENDING_OWNER_VISUAL_REVIEW` yazar),
`publication_eligibility_status` (motor her zaman `NOT_ELIGIBLE` + gerekçeler yazar),
`publication_authorization_status` (her zaman `NOT_AUTHORIZED`). Sahip görsel onayı, GitHub birleştirmesi ve R2 yayını
ayrı yetkilerdir; motor hiçbirini üretmez.

## Yeni bir analizin SCE kullanması

1. Analiz sonucunu kendi çalıştırma manifestine (SHA'lı) yazar; SCE yalnız manifestte listelenen dosyaları okur.
2. Analiz, bilimsel sınıf sınırlarını ve eşikleri **kendisi** belirler ve MapSpec'e `fixed_thresholds` olarak koyar.
   Veri bağımlı yöntemler (çeyreklik, doğal kırılma …) yalnız `presentation_only: true` ile, sunum amaçlıdır.
3. `semantics.scientific_acceptance_status` ve `validity_limitations` girdilerden türetilenle birebir aynı olmalıdır;
   SCE statü yükseltmez, sınırlılık düşürmez.
4. Yeni bir nicelik türü veya birim gerekiyorsa `resources/translations.json` içine TR+EN anahtarı eklenir (test eşliği
   denetler) ve uygun anlamdaki bir palet seçilir (anlam uyumsuzluğu reddedilir).
5. Karşılaştırmalı paftalar `comparison_group_id` ile aynı sınıfları, paleti, maskeleri, kapsamı, CRS'i ve düzeni
   paylaşır (`validate_comparison_group`). Grup üyesi bir pafta yalnız grubun tüm MapSpec'leriyle üretilir:
   `render_map(spec, ctx, out_root, comparison_group=[...])`, `render_comparison_group(specs, ctx, out_root)` veya
   CLI `render --spec a.json --group-spec a.json --group-spec b.json`. Grup imzası `presentation_basis` ve
   manifestin `comparison_group` alanına yazılır; grup doğrulaması olmadan üretim reddedilir.
6. Farklı datum: çözümlemede seçilen (bilinen doğruluklu, ballpark olmayan) PROJ işleminin açık boru hattı kaydedilir
   (`coordinate_operations[].selected.proj_pipeline`) ve vektör dönüşümü ile raster `gdal.Warp` **o boru hattıyla**
   yapılır (ballpark kapalı). Boru hattına bağlanamayan işlem yetkisiz sayılır.
7. Farklı CRS'teki sınıflı/kategorik raster: sınıflama kaynak kafeste yapılır (raster maskeleri kaynakta), sınıf
   kodları çoğunluk (mode) ile taşınır. Sürekli raster `average` ile taşınır; maskeler tematik çıktı kafesine birebir
   en yakın komşu ile taşınır.
8. Bilimsel kimlik girdiyi, seçilen alanı (bant / alt katman / `value_field`) ve değişken anlamını (değişken kimliği,
   nicelik, birim, destek) içerir; sunum ayarlarını içermez.
