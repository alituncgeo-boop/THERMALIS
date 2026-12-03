# SCE sınırlılıkları ve açık sahip kararları

Bu liste somut, bilinen durumlardır (tahmin değil). Her biri ya bir sahip kararı bekler ya da V1 kapsamı dışında
bilinçli olarak bırakılmıştır.

## Sahip kararı bekleyenler

| # | Konu | Durum | Etki | Gerekli karar |
| --- | --- | --- | --- | --- |
| L1 | Konum haritası (locator) ülke geometrisi | Yetkili kaynak yok; motor geometri uydurmaz/indirmez | Gerçek veri paftaları `locator_context_missing` engelleyicisiyle **QA FAIL** | Ülke/bölge sınırı kaynağı (ör. Natural Earth, kamu malı) + DATA kabulü |
| L2 | Yazı tipi ailesi | Yalnız STIXGeneral (matplotlib-base içinde, SHA'lı) | Tipografi referanstaki modern serif'e yakın ama aynı değil | Source Serif 4 / STIX Two Text vb. edinimi (OFL, sabitlenmiş kaynak) |
| L3 | Stil, paletler, düzenler, QA eşikleri | `candidate` | Tüm paftalar `style_profile_not_owner_approved` gerekçesiyle yayına uygun değil | CE06 görsel ve teknik kabul |
| L4 | Görsel regresyon altın örnekleri | `candidate`, sentetik | Regresyon çapası; onaylı görünüm değil | CE06 sonrası onaylı altın örneğe yükseltme |

## Bilinçli V1 sınırları

| # | Sınır | Ayrıntı |
| --- | --- | --- |
| L5 | Tek tematik katman | Bir paftada tam olarak bir tematik katman; çok panelli/zaman serisi paftalar yok |
| L6 | Döndürülmüş/eğik raster yok | Döndürme terimli geotransform `unsupported_raster_orientation` ile reddedilir |
| L7 | Kutup bölgeleri | \|enlem\| > 84° desteklenmez (TM/UTM geçerliliği; ayrı profil gerekir) |
| L8 | Küçültülmüş baskı okunurluğu | `wide_atlas` ve `a3_landscape` 297 mm genişliğe küçültüldüğünde en küçük etkin punto A4 tabanının (6 pt) altına düşer → **WARN** (engelleyici değil). En küçük metinler ölçek çubuğu ve konum haritası etiketleridir (7,5 pt → 297 mm'de ~5,3–5,6 pt) |
| L9 | Düzenlenebilir SVG | Gerçek `<text>` + `font-family: STIXGeneral`; yazı tipi kurulu olmayan sistemde farklı görünür (taşınabilir SVG glifleri yola çevirir) |
| L10 | PDF renk yönetimi | DeviceRGB, çıktı amacı (output intent) yok → PDF/X değildir; matbaa için ayrıca dönüşüm gerekir |
| L11 | sRGB profili | LittleCMS'in yerleşik sRGB profili (tarih alanı sabitlenmiş); ICC.org'un sRGB IEC61966-2.1 dosyası değil |
| L12 | Metin çakışması | Yazı tipi sınır kutularıyla ölçülür (glif dış hatları değil) → muhafazakâr |
| L13 | CVD denetimi | Machado et al. (2009) benzetimi; kullanıcı testi değildir. Kategorik CVD bulguları uyarıdır |
| L14 | Kabartma (hillshade) | Yalnız bağlam: çalışma alanına kırpılır, tematik katmanın altında kalır; tematik değerleri modüle etmez |
| L15 | `vik` paleti | THERMALIS ıraksak simetri sınamasını geçemedi → `rejected_by_thermalis_qa`; ıraksak aday `roma_r` |
| L16 | Dergi şekli | `journal_figure` bilgi kutusu kompakttır (başlıksız tek paragraf); kuzey oku küçültülmüştür |
| L17 | Platformlar arası piksel farkı | Altın örnekler Windows'ta üretildi; Linux FreeType farkları tolerans içindedir (0,6 mm kutu, 2,0 ortalama fark) |
| L18 | Yer adları | Yalnız bağlam katmanından gelir; yerleşik eksonimler (`geo.*`, ör. Karadeniz/Black Sea) dışında çevrilmez |

## Gerçek veri pilotlarına özgü (yerel, kısıtlı; repoda değil)

| # | Bulgu | Not |
| --- | --- | --- |
| P1 | İstanbul CP00 görüntü CRS'i yetkili kod taşımaz | Bilgi kutusu "yetkili kod doğrulanmamış" yazar (CP00 semantik CRS kimliği; motor kod uydurmaz) |
| P2 | HD08 DSM bilimsel sonuç değil, kaynak gösterimidir | `product_type = source_reference`; kabul statüsü `NOT_APPLICABLE` |
| P3 | HD08 DATA tanımlayıcısında lisans, atıf ve başlık alanı yok | Manifest lisansı `unknown: not recorded in DATA descriptor` olarak kaydeder; motor lisans uydurmaz. DATA'ya devredilecek metadata eksiği |
| P4 | Pilotların tümü `RESTRICTED` | Çıktılar veri kökünde kalır; GitHub'a, R2'ye veya ekran görüntüsü olarak paylaşılmaz |
