# SCE lisansları ve atıflar

SCE hiçbir palet tablosunu veya yazı tipini repoya kopyalamaz; hepsi sabitlenmiş paketlerden okunur ve SHA-256 ile
doğrulanır. Tek istisna STIX Two Text'tir (sahip kararı CE06-B): sabitlenmiş paket bulunmadığından upstream
etiketindeki statik TTF'ler lisansıyla birlikte paket kaynağı olarak repoya eklenmiştir (OFL yeniden dağıtıma izin
verir; yazı tipi tek başına satılmaz, ad değiştirilmez). Haritalardaki veri lisansları ve atıflar **girdilerden kalıtılır** (DATA tanımlayıcısı / analiz manifesti)
ve paftada + manifestte gösterilir; motor erişim sınıfını veya lisansı değiştirmez.

## Paletler

| Palet | Kaynak paket | Lisans | Atıf |
| --- | --- | --- | --- |
| batlow, lajolla_r, bilbao_r, vik*, roma_r, romaO, grayC_r, devon_r | `cmcrameri==1.10` (Scientific colour maps 8.0) | MIT | Crameri, F. (2018). Scientific colour maps. Zenodo. doi:10.5281/zenodo.1243862 |
| inferno | `matplotlib-base 3.11` | CC0-1.0 | van der Walt, S. & Smith, N. (2015). matplotlib colormaps |
| set2, dark2 | `matplotlib-base 3.11` (ColorBrewer 2.0) | Apache-2.0 | Brewer, C. A. ColorBrewer 2.0, colorbrewer2.org |
| binary_presence, domain_surface | THERMALIS tasarım belirteci (ColorBrewer BrBG tonu dahil) | THERMALIS projesi | — |

\* `vik` kayıtlıdır ancak THERMALIS QA'sı tarafından reddedilmiştir (`rejected_by_thermalis_qa`); kullanılamaz.

## Yazı tipleri

| Yazı tipi | Kaynak | Lisans |
| --- | --- | --- |
| **STIX Two Text** (regular, bold, italic, bold italic) — varsayılan stil | `resources/fonts/stix_two_text/` (paket içi); upstream `github.com/stipub/stixfonts` `v2.13b171`, commit `744a22a4dd626cd14d75728aef34fc8ad7c85db0`, `fonts/static_ttf`; SHA-256 + git blob SHA-1 `resources/fonts.json`'da | SIL Open Font License 1.1 (`OFL.txt` dosyalarla birlikte); © The STIX Fonts Project Authors |
| STIXGeneral (regular, bold, italic, bold italic) — yalnız STIX Two Text'te olmayan matematik işaretleri için bildirilmiş yedek | `matplotlib-base 3.11` `mpl-data/fonts/ttf` | SIL Open Font License 1.1 (`LICENSE_STIX`) |
| DejaVu Serif / Sans (kayıtlı, varsayılan stilde kullanılmaz) | aynı | Bitstream Vera / DejaVu lisansı (`LICENSE_DEJAVU`) |

PDF'lere TrueType (Type 42) alt küme olarak gömülür (OFL buna izin verir; `fsType = 0`). Taşınabilir SVG glifleri yola
çevirir. Düzenlenebilir SVG yazı tipini gömmez; `STIX Two Text` kurulu değilse farklı görünür (bkz. LIMITATIONS).

## Yazılım

| Bileşen | Sürüm (pixi) | Lisans |
| --- | --- | --- |
| matplotlib-base | 3.11.* | Matplotlib License (PSF tabanlı) |
| cmcrameri | 1.10 | MIT |
| GDAL/OGR, PROJ, GeographicLib | ortam | MIT / MIT / MIT |
| Pillow (LittleCMS sRGB profili) | ortam | MIT-CMU (HPND) / MIT |
| NumPy | ortam | BSD-3-Clause |

## Kullanılmayan / onay bekleyen

- **Konum haritası ülke geometrisi — Natural Earth** (kamu malı, <https://www.naturalearthdata.com/about/terms-of-use/>):
  CE06-A ile `resources/context_registry.json` içinde kayıtlıdır (sürüm + SHA-256). Arşivler repoya **eklenmez**;
  `context prepare` ile veri köküne indirilir. Paftada atıf: "Natural Earth". Kaynağın nihai onayı sahip kararıdır
  (ADR-CE-002).
- **Source Serif 4 / Source Sans 3 / Noto Serif** (OFL): kullanılmıyor (STIX Two Text CE06-B'de benimsendi).
- Tasarım referans görseli: yalnız düzen/tipografi karakteri için kullanıldı; görselden içerik, veri, renk tablosu veya
  geometri alınmadı ve görsel repoya eklenmedi.
