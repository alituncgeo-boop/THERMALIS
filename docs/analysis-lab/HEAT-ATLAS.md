# HEAT CP01–CP04 atlas görünümü

Her checkpoint sayfası, o checkpoint'in bütün paftalarını küçük önizleme olarak listeler; tıklanan pafta tam çözünürlükte açılır.

| Uç nokta | İçerik |
|---|---|
| `GET /api/analysis/v1/heat/istanbul/atlas/{CP01..CP04}` | pafta listesi (başlık TR/EN, kapsama, QA durumu, kabul durumu) ve `qa.json` |
| `GET …/{map_id}/thumb?locale=tr` veya `en` | 520 px önizleme (ilk istekte üretilir) |
| `GET …/{map_id}/sheet?locale=tr` veya `en` | tam çözünürlüklü pafta |

- Bütün istekler yerel doğrulama kanalı ister; yanıtlarda yerel yol bulunmaz.
- Kaynak klasör: `<analysis_root>/_reports/<ATLAS_DIR>/`. Gösterilen revizyon `heat_atlas_view.ATLAS_DIR` ile seçilir; önceki
  revizyonlar yerinde kalır. Görünüm bilimsel kabul bildirmez, makbuzdaki durumu aktarır.
- `SCIENTIFIC_ATLAS_V1_SIGNED`: `SCIENTIFIC_ATLAS_V1` ile aynı yerleşim; yalnız il dışı ve iç su tonları koyudur, çünkü
  işaretli indeks paletinin sıfıra yakın rengi V1 tonlarından yeterince ayrılmıyordu. Durumu `proposed`.
- Kapsaması %95 altındaki paftalar listede işaretlenir.
