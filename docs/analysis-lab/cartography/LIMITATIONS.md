# SCE sınırlılıkları ve açık sahip kararları

Bu liste somut, bilinen durumlardır (tahmin değil). Her biri ya bir sahip kararı bekler ya da V1 kapsamı dışında
bilinçli olarak bırakılmıştır.

## Sahip kararı bekleyenler

| # | Konu | Durum | Etki | Gerekli karar |
| --- | --- | --- | --- | --- |
| L1 | Konum haritası (locator) ülke geometrisi | Natural Earth (kamu malı) sürümlü, yalnız bağlam (sahip kararı CE06-B); TR ve EN'de "Türkiye" (sahip kararı); sınır çizgisi çizilmez | ITRF96 paftada çerçeve dış hattı çizilmez (yalnız işaret) | OD-2 (datum) |
| L2 | Yazı tipi ailesi | STIX Two Text **onaylı** (sahip kabulü 2026-12-04; upstream etiket + SHA'lı, paket içi) | ≤ ≥ ≈ ≠ STIX Two Text'te yok → bildirilmiş STIXGeneral yedeğinden çizilir (kayıtlı; onaylı) | — |
| L3 | Stil profili ve diğer kayıtlar | `SCIENTIFIC_ATLAS_V1` 1.0.0 **approved** (ACCEPTED_WITH_LIMITATIONS, [APPROVAL.md](APPROVAL.md)); palet, düzen, dışa aktarım ve QA kural kayıtları kendi `candidate` statülerini korur (onay, stilde seçilen varsayılanlar ve kabul edilen paftalar kapsamındadır) | Stil onayı tekil haritayı onaylamaz: her harita `owner_visual_approval_pending` ve `NOT_ELIGIBLE` kalır | Yeni stil sürümü = yeni sahip kararı |
| L4 | Görsel regresyon altın örnekleri | **Onaylı**, sentetik (`tests/goldens/cartography/APPROVED.json`, SHA-256 kilitli) | Gerçek gözlem değildir; yalnız motorun onaylı görünümünü sabitler | — |

## Bilinçli V1 sınırları

| # | Sınır | Ayrıntı |
| --- | --- | --- |
| L5 | Tek tematik katman | Bir paftada tam olarak bir tematik katman; çok panelli/zaman serisi paftalar yok |
| L6 | Döndürülmüş/eğik raster yok | Döndürme terimli geotransform `unsupported_raster_orientation` ile reddedilir |
| L7 | Kutup bölgeleri | \|enlem\| > 84° desteklenmez (TM/UTM geçerliliği; ayrı profil gerekir) |
| L8 | Küçültülmüş baskı okunurluğu | Atlas destek metni hedefi 8 pt, küçültülmüş çıktı mutlak tabanı 6 pt (sahip kararı CE06-B; ölçülen etkin punto). `wide_atlas` 400 → 297 mm küçültmede 8 pt × 0,7425 = **5,94 pt** → **WARN** (bu profil o küçültme için tasarlanmadı; A4 için `a4_landscape` kullanılır, en küçük 7 pt). `a3_landscape` 420 → 297 mm: 8 pt → 5,66 pt (WARN). `journal_figure` 180 mm'de en küçük 6,0 pt (PASS) |
| L9 | Düzenlenebilir SVG | Gerçek `<text>` + `font-family: STIX Two Text`; yazı tipi kurulu olmayan sistemde farklı görünür (taşınabilir SVG glifleri yola çevirir) |
| L10 | PDF renk yönetimi | DeviceRGB, çıktı amacı (output intent) yok → PDF/X değildir; matbaa için ayrıca dönüşüm gerekir |
| L11 | sRGB profili | LittleCMS'in yerleşik sRGB profili (tarih alanı sabitlenmiş); ICC.org'un sRGB IEC61966-2.1 dosyası değil |
| L12 | Metin çakışması | Yazı tipi sınır kutularıyla ölçülür (glif dış hatları değil) → muhafazakâr |
| L13 | CVD denetimi | Machado et al. (2009) benzetimi; kullanıcı testi değildir. Kategorik CVD bulguları uyarıdır |
| L14 | Kabartma (hillshade) | Yalnız bağlam: çalışma alanına kırpılır, tematik katmanın altında kalır; tematik değerleri modüle etmez |
| L15 | `vik` paleti | THERMALIS ıraksak simetri sınamasını geçemedi → `rejected_by_thermalis_qa`; ıraksak aday `roma_r` |
| L16 | Dergi şekli | `journal_figure` bilgi kutusu kompakttır (başlıksız tek paragraf); kuzey oku küçültülmüştür |
| L17 | Platformlar arası piksel farkı | Altın örnekler Windows'ta üretildi; Linux FreeType farkları tolerans içindedir (0,6 mm kutu, 2,0 ortalama fark) |
| L18 | Yer adları | Yalnız bağlam katmanından gelir. TR paftada kaynak adı; EN paftada yalnız doğrulanmış eksonim (yerleşik `geo.*` veya Natural Earth deniz adları sözlüğü). Eşleşme yoksa ad yerleştirilmez (ör. HD10'daki BOĞAZ, HALİÇ) |
| L19 | Bağlam iç su rengi ve `vik` | `#C4F2FA` diğer tüm paletlerden ΔE00 ≥ 10,2; ancak açık mavi her bağlam rengi `vik` paletine ΔE00 < 8 yakındır | Eşik düşürülmedi: `vik` (zaten `rejected_by_thermalis_qa`) ile iç su bağlamı aynı paftada olursa pafta başına özel renk QA'sı engeller |
| L20 | Kategori kaybı (mod yeniden örnekleme) | Çıktı ızgarasına yeniden örneklemede tek hücrelik/dar sınıflar veya NoData/kalite durumları kaybolabilir; motor kategori korunduğunu **iddia etmez** | `qa.lost_categories` kaynak ızgara sayımlarıyla karşılaştırır ve kaybı **WARN** olarak raporlar |
| L21 | HD10 deniz alanları | Poligonların düz kenarları DATA tanımlayıcısının `spatial_extent` kapsamıdır (Karadeniz kesimi ~184 km ve ~42 km, Marmara ~161 km). CE06-B: kapsam dışı görünür alan "Bağlam verisi yok (kaynak kapsamı dışı)" (nötr + 45° tarama) | Doğru kıyı tamamlaması için doğrulanmış, aynı datumda, lisanslı bir kıyı/deniz kaynağı gerekir (OD-2 sonrası DATA kararı); Natural Earth maske olarak kullanılmaz |
| L22 | Gri tonlu baskı (renkli profil) | P1'de kara ve deniz sınıflarının L* değerleri yakındır; renkli atlas gri tonlu baskı için tasarlanmamıştır | Gri tonlu yayın `presentation.color_mode = monochrome` ile açıkça seçilir (L23) |
| L23 | Monokrom sunum (`color_mode = monochrome`) | Tüm renkler aynı L*'li nötr gri. Sınıflı ıraksak: merkez altı sınıflar −45° tarama ile yedek kodlanır (işaret yalnız açıklıktan okunamaz). Su bağlamı yatay çizgi deseniyle ayrılır. **Engelleyici:** sürekli ıraksak harita; kategoriler arası en küçük ΔL* < 15 olan kategorik harita (ör. sentetik arazi örtüsü 2,2 → "profil uygun değil"); NoData gibi raster durumları gri rampayla çakışırsa (ör. sürekli LST: ΔE00 0,0) | Raster durumları için desen kodlaması V1'de yok; nokta tematiğinde yedek işaret yok (QA FAIL) |
| L24 | Kritik sınıflar | MapSpec `symbology.critical` yalnız kaynak ızgara sayımı kaydedilen yolda (sınıflı/kategorik raster) doğrulanabilir; doğrulanamazsa engelleyici | Alan büyütülmez; onaylı alternatif temsil (ayrıntı paftası vb.) sahip kararıdır |
| L25 | Uyarlanır başlık yerleşimi | Başlık yalnız tek tip, desensiz zeminde (2 mm payla) veya çerçeve dışı bantta; bu nedenle başlık her zaman ortalı değildir (ör. sentetik arazi örtüsünde sola kayık) ve bazı paftalarda harita çerçevesi bant kadar kısalır. İnce graticule çizgileri başlık kutusunun altından geçebilir (harf içinde kesme halesiyle kesilir); çizgiler engel sayılmaz. Monokromda su desenli olduğundan başlık çerçeve dışına, araç bloğu lejant alanına taşınır | Yerleşim belirlenimci ve kayıtlıdır (`title_placement`, `tools_placement`, `background_grid`); kesişim denetimleri engelleyicidir |

## Gerçek veri pilotlarına özgü (yerel, kısıtlı; repoda değil)

| # | Bulgu | Not |
| --- | --- | --- |
| P1 | İstanbul CP00 görüntü CRS'i yetkili kod taşımaz | Bilgi kutusu "yetkili kod doğrulanmamış" yazar (CP00 semantik CRS kimliği; motor kod uydurmaz) |
| P2 | HD08 DSM bilimsel sonuç değil, kaynak gösterimidir | `product_type = source_reference`; kabul statüsü `NOT_APPLICABLE` |
| P3 | HD08 DATA tanımlayıcısında lisans, atıf ve başlık alanı yok | Manifest lisansı `unknown: not recorded in DATA descriptor` olarak kaydeder; motor lisans uydurmaz. DATA'ya devredilecek metadata eksiği |
| P4 | Pilotların tümü `RESTRICTED` | Çıktılar veri kökünde kalır; GitHub'a, R2'ye veya ekran görüntüsü olarak paylaşılmaz |
