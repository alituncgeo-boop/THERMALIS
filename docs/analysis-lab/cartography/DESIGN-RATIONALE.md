# SCE tasarım gerekçesi — `SCIENTIFIC_ATLAS_V1` (candidate)

Bu belge stil, palet, düzen ve QA eşiklerinin **neden** böyle olduğunu ve her eşiğin kökenini kaydeder. Kökeni
`thermalis_v1` olan eşikler THERMALIS'in V1 için önerdiği mühendislik toleranslarıdır; uluslararası zorunlu standart
**değildir**. Hepsi CE06 sahip kabulüne kadar `candidate`'tir.

## 1. Tasarım referansı nasıl kullanıldı

Sahibin verdiği referans görselden **yalnız** düzen hiyerarşisi, tipografi karakteri ve öğe repertuvarı alındı:
lacivert dış çerçeve, serif başlık ve alt çizgi, sağ panelde lejant + bilgi kutusu, konum haritası, kuzey oku + ölçek
çubuğu, kenar graticule etiketleri. Referanstaki değerler, sınıflar, renkler (veri renkleri), geometri, EPSG kodu ve
yer adları **kullanılmadı**; görsel izlenmedi (tracing yok).

## 2. Stil belirteçleri

| Belirteç | Değer | Gerekçe |
| --- | --- | --- |
| `page_background` | `#F8F7F3` | sıcak kâğıt tonu; saf beyaz (`out_of_range_high`) ile karışmaz |
| `primary_ink` / `frame` | `#142B43` / `#172D45` | referanstaki lacivert hiyerarşi; siyahtan yumuşak, gri tonda en koyu |
| `context_outside` = `outside_domain` | `#EDECE6` | çalışma alanı dışı "sessiz" zemin; veri renklerinden ≥ 8 ΔE00 (QA) |
| `sea` / `inland_water` | `#C4DAEC` / `#9DBDD9` | ilk aday (`#D5E1EA`/`#C6D7E4`) `grayC_r`/`bilbao_r` açık uçlarına ~6 ΔE00 ve birbirine 3,2 ΔE00 idi → değiştirildi; eşik **gevşetilmedi** |
| `nodata` / `quality_excluded` | `#B4B4B4` / `#7C7C7C` | nötr gri: "değer yok" kromatik veri rengiyle karışmaz; iki ton ayrıdır |
| `unknown_surface` | `#D9CDB8` | bilinmeyen yüzey ≠ NoData ≠ su |
| `out_of_range_low/high` | `#1B1B1B` / `#FFFFFF` | `distinct_out_of_range` ile sınıf dışı değerler ayrı ve lejantta |
| `district_line` | beyaz, 0,16 mm, α 0,9 | renkli tematik yüzeyde en düşük görsel gürültüyle sınır |
| `study_area_line` | lacivert 0,42 mm | analiz alanı sınırı hiyerarşide ilçe sınırının üstünde |
| `context_no_coverage` + `coverage_hatch` | `#F7F6F2` + `#C6C3B9` 0,08 mm, 45°, 1,9 mm aralık | kaynak kapsamı dışı: kâğıda yakın, veriden ve "çalışma alanı dışı"ndan desenle ayrılır; düz kapsam kenarı kıyı gibi okunmaz. Kompozisyon düzeltmesinde açıklık ve aralık artırıldı: anlam (lejant örneği) korunur, görsel baskınlık azalır |
| yazı tipi | STIX Two Text (CE06-B) | referanstaki modern akademik serif karakteri; Türkçe tam, kalın/italik yüzler; sabit, SHA'lı |
| deniz adı aralığı | harfler arası U+2009 (thin space), sözcükler arası U+2003 (em space) | atlas deniz adı düzeni; matplotlib harf aralığı denetimi yok; yalnız görüntü, kayıt düz adı tutar |
| başlık yerleşimi | tek tip desensiz zemin + 2 mm pay, yoksa çerçeve dışı bant; zemin renginde 0,5 mm kesme halesi | başlık tarama, zemin geçişi, veri ve etiketlerle kesişmez; opak kutu veri örtmez (ADR-CE-008) |
| renk çubuğu | 9 satır yüksekliği, örnek genişliğinin 1,3 katı (yer yoksa 6,5 satır) | sürekli ölçek lejantta birincil öğe olarak okunur |
| etiket halesi | `label_halo` 0,65 mm, sayfa rengi | tematik yüzey üstünde yer adı kontrastı |
| ölçek etiketi boşluğu | ≥ max(1,2 mm, 1 em) | küçük puntoda (dergi 6 pt) "0 5 10" sıkışması önlenir; uzunluk ve jeodezik doğruluk değişmez, yalnız ara bölümler azalır |
| sağ panel | konum haritası üstte, bilgi bloğu altta, lejant boş alanın ortasında | kullanılmayan dikey alan lejantın altında toplanmaz (dengeli) |

Kabartma (hillshade) yalnız bağlamdır: çalışma alanına kırpılır, opak tematik katmanın **altında** kalır, tematik
renklerle çarpılmaz (renk değerini bozmaz).

## 3. Paletler

| Anlam | Aday | Neden |
| --- | --- | --- |
| sıralı (LST, yükselti) | `batlow`, `lajolla_r`, `bilbao_r`, `inferno` | algısal olarak düzgün, L* tekdüze, CVD dostu (Crameri et al. 2020) |
| ıraksak (anomali, fark) | `roma_r` | merkez = en açık ton; `vik` THERMALIS L* simetri sınamasını geçemedi → `rejected_by_thermalis_qa` |
| döngüsel (yön) | `romaO` | uç noktalar sürekli (ΔE00 ≤ 3) |
| belirsizlik | `grayC_r` | renk tonsuz; veri haritasıyla karıştırılmaz |
| sıralı kategorik | `devon_r` | sıra bilgisi açıklıktan okunur |
| nominal | `set2`, `dark2` (ColorBrewer) | çiftler arası ≥ 10 ΔE00 |
| ikili | `binary_presence` (`#DFC27D` / `#1F4E79`) | ilk "yok" rengi `#E7E2D3` alan dışına 4,5 ΔE00 idi → BrBG tan'a geçildi |
| alan bölümlemesi | `domain_surface` (`#C9C79F`, `#9DB8CC`, `#5E8FB5`, `#B04A3F`) | ilk kara rengi `#D8D2BF` `context_outside`'a 7,99 ΔE00 (eşik 8) idi → değiştirildi |

Jet/rainbow/turbo/hsv/nipy_spectral ve benzerleri yasaktır: algısal olarak düzgün değiller, sahte sınırlar üretirler ve
CVD'de bilgi kaybederler (Borland & Taylor 2007; Crameri, Shephard & Heron 2020). Paletler kopyalanmaz; sabitlenmiş
paketten okunur ve tablo SHA-256'sı doğrulanır.

## 4. QA eşikleri

| Eşik | Değer | Köken / gerekçe |
| --- | --- | --- |
| Ölçek çubuğu bağıl hatası | ≤ 0,5 % | thermalis_v1; jeodezik uzunluk (GeographicLib) ile ölçülür |
| Gerçek kuzey açı hatası | ≤ 0,5° | thermalis_v1; çizilen açı, ters izdüşümle hesaplanan elipsoit azimutuyla karşılaştırılır |
| Sıralı L* tersinmesi | ≤ 0,5 L* | thermalis_v1 |
| Sıralı L* aralığı | ≥ 40 L* | thermalis_v1 |
| Iraksak merkez toleransı | ≤ 5 % tablo | thermalis_v1 |
| Iraksak L* asimetrisi | ≤ 6 L* | thermalis_v1 |
| Kategorik en küçük ΔE00 | ≥ 10 | thermalis_v1; ~1–2 ΔE00 fark edilebilir eşik (Sharma 2003) → birkaç JND |
| Kategorik CVD ΔE00 | ≥ 3 (uyarı) | thermalis_v1; Machado et al. (2009) benzetimi |
| Döngüsel uç ΔE00 | ≤ 3 | thermalis_v1 |
| Özel renk ayrımı | ≥ 8 ΔE00 | thermalis_v1; yalnız paftada gösterilen ve lejantta açıklanan özel renkler |
| Metin çakışma toleransı | 0,1 mm | thermalis_v1; yazı tipi kutuları ascender/descender boşluğu içerir |
| Düzen regresyonu | 0,6 mm | thermalis_v1; FreeType ipucu farkları |
| PNG ortalama mutlak fark | ≤ 2,0 (8 bit) | thermalis_v1; 240 px küçültülmüş önizleme |

## 5. Düzen profilleri

| Profil | Sayfa (mm) | Panel | En küçük punto | Not |
| --- | --- | --- | --- | --- |
| `wide_atlas` | 400 × 205 | 20 % | 8,0 | atlas; destek metni hedefi 8 pt (CE06-B); 297 mm küçültme sınaması kaydedilir (5,94 pt → WARN) |
| `a3_landscape` | 420 × 297 | 20 % | 8,0 | atlas baskı |
| `a4_landscape` | 297 × 210 | 23 % | 7,0 | küçük biçim atlas/rapor (`atlas_small_format`) |
| `journal_figure` | 180 × 112 | 33 % | 6,0 | çift sütun dergi şekli (tasarım genişliği 180 mm; mutlak taban 6 pt); kompakt bilgi kutusu, küçük kuzey oku |

Etkin punto = nominal punto × (baskı genişliği / sayfa genişliği); her paftada öğe başına ölçülür
(`record.typography`). Taban 6 pt ve atlas hedefi 8 pt sahip kararıdır (CE06-B), uluslararası zorunlu standart değildir.

**Monokrom.** `color_mode = monochrome` açıkça seçilen ayrı bir sunumdur; renkli atlası değiştirmez. Renkler aynı L*'li
nötr griye çevrilir (açıklık sırası korunur). Simetrik ıraksak işaret iki kol aynı L* aralığını paylaştığı için yalnız
açıklıktan okunamaz: sınıflı ıraksak haritada merkez altı sınıflar −45° tarama taşır (aynı sınıflar), sürekli ıraksak
harita monokromda engelleyicidir. Kategorik haritada en küçük ΔL* < 15 ise profil "uygun değil" olarak raporlanır.

Veri kapsamı çerçeve oranına **genişletilir**, asla esnetilmez. Başlık, çerçevenin üst %40'ında, başlık bloğunun tamamı
ve 2 mm pay tek bir desensiz arka plan sınıfında kalacak biçimde aranır (ADR-CE-008); yoksa çerçeve dışındaki ayrılmış
banda taşınır ve aynı haritanın tüm dil paftaları bandı kullanır. Kuzey oku + ölçek çubuğu bloğu aynı tek tip zemin
kuralıyla önce dört köşe ve kenar konumlarında, sonra alt/üst %35 bölgede aranır; bulunamazsa lejant panelinden yer
ayrılır, o da olmazsa veri örtmeyen kenar konumu uyarıyla kullanılır, hiçbiri yoksa engelleyici. Lejant tek
sütun → iki sütun (etiketler sığarsa) → sıkıştırılmış satır (≥ 115 % punto) → `legend_overflow` engelleyicisi.

## 6. Dil

TR ve EN bağımsız paftalardır; eksik çeviri anahtarı engelleyicidir (sessiz geri düşüş yok). TR'de ondalık ayırıcı
virgül, EN'de noktadır (QA). Türkçe büyük harf dönüşümü `thermalis.text` kurallarıyla yapılır; başlıklar otomatik
büyük harfe çevrilmez. Yer adları veriden gelir ve çevrilmez (yalnız yerleşik eksonimler `geo.*`).

## Kaynaklar

- Borland, D. & Taylor, R. M. (2007). Rainbow color map (still) considered harmful. *IEEE CG&A* 27(2).
- Crameri, F. (2018). Scientific colour maps. Zenodo. doi:10.5281/zenodo.1243862.
- Crameri, F., Shephard, G. E. & Heron, P. J. (2020). The misuse of colour in science communication. *Nat. Commun.* 11, 5444.
- Machado, G. M., Oliveira, M. M. & Fernandes, L. A. F. (2009). A physiologically-based model for simulation of color
  vision deficiency. *IEEE TVCG* 15(6).
- Sharma, G., Wu, W. & Dalal, E. N. (2005). The CIEDE2000 color-difference formula. *Color Res. Appl.* 30(1).
- Karney, C. F. F. (2013). Algorithms for geodesics. *J. Geodesy* 87 (GeographicLib, OGR `GeodesicLength`).
- Vincenty, T. (1975). Direct and inverse solutions of geodesics on the ellipsoid. *Survey Review* 23 (bağımsız test başvurusu).
