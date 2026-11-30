# THERMALIS DATA — koleksiyon öncelikli bilimsel katalog

## Bilgi mimarisi

Şehir → bilimsel tema → **koleksiyon** (bir sürüm paketi) → **bileşen** (katman, tablo, raster, sahne koleksiyonu,
kaynak dosya koleksiyonu) → varlık (dosya, sahne, bant). Kanonik kimlikler (`THERMALIS_DATA/<AİLE>/<YER>[/<KATMAN>]`)
değişmez; arayüz yalnız insan-okur sunum ekler.

Çalışma alanı görünümleri (`/data?view=`): `overview`, `catalog`, `metadata`, `quality`, `storage`. Koleksiyon veri
pasaportu: `/data/collection?id=<koleksiyon kimliği>`; katman ayrıntısı: `/data/dataset?id=<katman kimliği>`.

## Sunum metadata'sı (kod değişikliği gerektirmez)

`src/thermalis/data/presentation/catalog_presentation.json` (depoda, gözden geçirilebilir) ve isteğe bağlı olarak
`<veri kökü>/data/catalog_presentation.json` (makineye özgü genişletme; aynı anahtarlar üzerine yazılır):

```json
{
  "cities": {"ISTANBUL": {"tr": "İstanbul", "en": "Istanbul"}},
  "themes": [{"id": "climate", "order": 20, "categories": [], "title": {"tr": "…", "en": "…"}, "summary": {"tr": "…", "en": "…"}}],
  "collections": {
    "<AİLE>": {
      "theme": "climate",
      "title": {"tr": "…", "en": "…"},
      "summary": {"tr": "…", "en": "…"}, "summary_source": "paket kaydı / README",
      "components": {"<KATMAN_ADI>": {"tr": "…", "en": "…"}},
      "component_patterns": [{"pattern": "^OPENAQ_(\\d+)_…$", "title": {"tr": "{name}", "en": "{name}"},
                              "fallback": {"tr": "OpenAQ konumu {1}", "en": "OpenAQ location {1}"},
                              "lookup": {"document": "package/STATION_INVENTORY.csv", "key": "location_id", "value": "station_name", "group": 1}}],
      "variables": {"ST_B10": {"tr": "Yeryüzü Yüzey Sıcaklığı", "en": "Land Surface Temperature"}},
      "limitations": [{"code": "…", "text": {"tr": "…", "en": "…"}, "source": "package/…"}]
    }
  }
}
```

Kurallar:
- Özetler paketin kendi kayıtlarına dayanır ve `summary_source` ile belirtilir; tanımlanmamış alan veya kod için anlam yazılmaz.
- Listede olmayan aile kendi kaydından başlık alır (profil başlığı → kayıt başlığı → kimlik); tema `categories` eşlemesinden
  veya `unclassified`.
- `lookup` yalnız sürümle yansıtılmış paket belgelerinden okur (ör. istasyon adı); belge yoksa `fallback` kullanılır.

## Durum kavramları (birbirinin yerine geçmez)

| Kavram | Kaynak |
| --- | --- |
| Bulut yayını | doğrulanmış `_COMMIT.json` (R2) veya yerel kayıt |
| Bütünlük | yeniden doğrulama geçmişi; yoksa commit'in `full_sha256_read_back` kanıtı |
| Bilimsel kalite | paketin QA sınıfı (değiştirilmez) |
| Anlamsal doğrulama | alan anlamlarının durum dağılımı (doğrulanmış / kaynak beyanı / çıkarım / bilinmiyor) |
| Erişim | erişim sınıfı; fiziksel veri erişimi için yetkili yerel bileşen gerekip gerekmediği |
| Analiz hazırlığı | paketin `RELEASE_STATUS.json` beyanı; yoksa `NOT_DECLARED` — THERMALIS yükseltmez |

Sınırlamalar kayıtlardan kod + parametre olarak türetilir (ör. seçili edinimler, düşey doğruluk doğrulanmadı, eksik = NULL,
tanımsız kodlar, bilinmeyen erişim sınıfı) ve arayüzde iki dilde gösterilir.

## API (salt okunur, yalnız metadata)

`GET /api/data/v1/catalog/overview` · `/catalog/collections` · `/catalog/collection?id=` · `/catalog/variables?q=&id=&limit=`.
Yanıtlar fiziksel yol, nesne anahtarı, bulut öneki veya kayıt değeri içermez; fiziksel erişim mevcut erişim sözleşmesi
(`/api/data/v1/access`, `/materialize`) ve yetki kuralları üzerinden kalır.
