# HEAT CP01–CP04 ve CP06 atlas görünümü

Her checkpoint sayfası, o checkpoint'in bütün paftalarını küçük önizleme olarak listeler; tıklanan pafta tam çözünürlükte açılır.

| Uç nokta | İçerik |
|---|---|
| `GET /api/analysis/v1/heat/istanbul/atlas/{CP01..CP04, CP06}` | pafta listesi (başlık TR/EN, kapsama, QA durumu, kabul durumu) ve `qa.json` |
| `GET …/{map_id}/thumb?locale=tr` veya `en` | 520 px önizleme (ilk istekte üretilir) |
| `GET …/{map_id}/sheet?locale=tr` veya `en` | tam çözünürlüklü pafta |

- Bütün istekler yerel doğrulama kanalı ister; yanıtlarda yerel yol bulunmaz.
- Kaynak klasör: `<analysis_root>/_reports/<ATLAS_DIR>/`. Gösterilen revizyon `heat_atlas_view.ATLAS_DIR` ile seçilir; önceki
  revizyonlar yerinde kalır. Paftaların içindeki makbuzlar inceleme anındaki durumu taşır ve değiştirilmez.
- Kabul ve yayın durumu kabul kaydındaki `CP01-CP04` girdisinden ve onun türetilmiş sürümünden
  (`THERMALIS_DERIVED/HEAT_CP01_04/ISTANBUL`) okunur; sürüm yoksa veya artık yetkili değilse sayfa "beklemede" der. Yayımlanmış
  sürüm varken tam pafta yalnız SHA-256 değeri sürümdeki nesneyle aynıysa verilir.
- Bu sürüm, sahne düzeyindeki CP01, CP02 ve CP03 1.0.0 sürümlerinin yerini almaz; onlar kendi kabul girdileriyle geçerli kalır.
- `SCIENTIFIC_ATLAS_V1_SIGNED`: `SCIENTIFIC_ATLAS_V1` ile aynı yerleşim; yalnız il dışı ve iç su tonları koyudur, çünkü
  işaretli indeks paletinin sıfıra yakın rengi V1 tonlarından yeterince ayrılmıyordu. Durumu `proposed`.
- Kapsaması %95 altındaki paftalar listede işaretlenir.

## Kaynak ve kalite katmanları (revizyon 4)

Paftalarda kullanılan kaynak, sonuç rasterından ayrı katmanlarda tutulur. Mevcut geçerli pikseller dolguyla değişmez.

| Katman | Kodlar |
|---|---|
| `cp01/source_YYYY.tif` | 0 veri yok · 1 Landsat 8/9 bileşiği · 2 2018'de 180/032 ile değişen Landsat 8 · 3 boş hücrede Landsat 8/9 dolgusu · 4 boş hücrede Landsat 7 dolgusu |
| `cp02/quality_{INDEX}_YYYY.tif` | 255 veri yok · 1 P1 · 2 P0 · 3 yeni Landsat 8/9 P1 · 4 yeni Landsat 8/9 P0 · 5 Landsat 7 ETM+ |

- Dolgu gözlemleri yalnız sıkı kalite koşulunu geçenlerdir (ST_QA ≤5 K, buluta ≥0,5 km). ETM+ optikte `SR_ATMOS_OPACITY` ≤0,3 aranır.
- CP03 “Tam Yaz” ürünleri Landsat 7 veya dolgu içermez; “Gözlenen Yaz” ürünleri betimseldir ve onların yerine geçmez. Sürümde iki
  aile ayrı klasör (`scientific/cp03/complete_summer`, `scientific/cp03/descriptive_observed_summer`) ve ayrı kapı taşır; arayüzde
  ayrı başlık ve etiketle gösterilir. Kapsaması düşük iki Tam Yaz ürünü (2013–2026, 2015–2024) analiz girdisi olarak reddedilir.
- CP01 ve CP02 dolgu kuralları 2026-12-30'da sahip tarafından kabul edildi; Landsat 8/9-yalnız rasterlar `cp02/l8only_*` olarak yanında durur.

## CP06 çalışma paketi (meteorolojik sıcak olaylar)

- Klasör `<analysis_root>/_reports/20261231_CP06/sheets/` (`heat_atlas_view.CP06_DIR`). CP01–CP04 sürümünden ayrıdır; onun kabulünü veya
  sürümünü kullanmaz.
- Durum, özel R2 paketinden okunur (`THERMALIS_DERIVED/HEAT_CP06/ISTANBUL`, `0.1.0-rc1`). Paket `pending_owner_acceptance` durumundadır:
  defterde `historical`dır, analiz girdisi olarak reddedilir ve arayüzde “sahip bilimsel kabulü bekleniyor” etiketiyle gösterilir.
  Kabul kaydına (`accepted_results.json`) girdi yazılmaz.
- Paket yansısı varsa tam pafta yalnız SHA-256 değeri paketteki nesneyle aynıysa verilir; yansı bozuksa liste hata verir, “yayımlanmadı”
  denmez.
- Gruplar: dönem ortalamaları ve eşikler (CHELSA), yıllık paftalar (CHELSA 1995–2024), ERA5-Land, grafikler. Saatlik ERA5 noktalarından
  harita üretilmez; yalnız grafik ve tablodur.
