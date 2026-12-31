# HEAT — Bilimsel veri erişim standardı (CP04–CP23)

> Kalıcı sahip talimatı (HEAT CP04–CP23 veri erişimi, hesaplama ve kaynak yönetimi, 2026-12-21). CP05–CP23 için
> yeniden istenmez. Önceki sahip kararları geçerlidir. Bu standart bilimsel yöntemi değiştirmez; erişim optimizasyonu
> kapsamı, bandı, dönemi veya filtreyi daraltma gerekçesi değildir.

## 1. Mimari

Özgün kaynak koleksiyonların kalıcı katmanı Cloudflare R2'dir. Yol: R2 → THERMALIS DATA (doğrulanmış erişim) →
ihtiyaca göre erişim → sınırlı yerel önbellek → hesaplama → QA → SCE → yetkili türetilmiş koleksiyonlar → R2.

- Büyük koleksiyonun tamamı önceden yerel diske indirilmez. Tam koleksiyon indirimi yalnız ölçülmüş teknik gerekçe ve
  ayrı sahip onayıyla değerlendirilir.
- Yeni ücretli compute, Worker, Container, kova veya paralel veri platformu kurulmaz; mevcut altyapı kullanılır
  (`cloud/access.py`, `objectstore/cache.py`, `/api/data/v1/materialize`, `/vsis3/`, `/vsisubfile/`, `/vsizip/`).
- Önbellek sınırı (varsayılan 20 GiB) veri seti boyutu değil, eşzamanlı çalışma kümesi sınırıdır; gereksiz artırılmaz.

## 2. Erişim önceliği (her görev)

| Sıra | Yol | Koşul |
| --- | --- | --- |
| A | Doğrulanmış yerel kaynak | Kimlik, sürüm ve bütünlük doğrulanmış; kopya yapılmaz |
| B | Doğrulanmış önbellek | SHA-256 + boyut ile yeniden kullanım |
| C | Uzaktan blok/pencere okuma | COG vb. uygun biçim, yetki ve bütünlük sözleşmesi uygunsa (`/vsis3/`) |
| D | Üye bazında erişim | Arşivden yalnız gerekli üye (`materialize` item/asset) |
| E | Küçük çalışma grupları | Getir → doğrula → işle → kalıcı kaydet → geçici önbelleği bırak |
| F | Tek dosyanın tamamı | Yalnız o dosya; koleksiyonun tamamı değil |

## 3. Bütünlük

- Kaynak kimliği, sürüm, nesne kimliği, manifest/üye SHA-256, boyut, CRS, ızgara, bant/değişken, NoData,
  ölçek/ofset ve QA anlamı gerektiği ölçüde doğrulanır.
- Tam dosya SHA-256 doğrulaması yalnız dosyanın tamamı gerçekten özetlendiğinde kaydedilir. Kısmi `Range` okumasından
  tam dosya özeti iddia edilmez. ETag tek başına bütünlük kanıtı değildir. Kısmi okuma için güvenilir doğrulama yoksa
  dosya sınırlı önbelleğe alınıp tam doğrulanır.
- Eksik veya okunamayan veri sıfır, NoData ya da geçerli gözlem sayılmaz.

## 4. Önbellek

`ObjectCache`: içerik kimliğiyle yeniden kullanım, girişte SHA-256, yarım dosya geçerli sayılmaz, eşzamanlı getirmede
tek kopya, disk boşluğu denetimi, yalnız yeniden üretilebilir önbellek içeriği tahliye edilir. Hesaplama süresince
koruma `materialize` isteğindeki `lease_seconds` ile alınan süreli kiradır (bkz.
[analysis-lab-integration.md](../analysis-lab-integration.md) §3); kira olmadan dönen yol tahliye edilebilir.
Özgün yerel kaynaklar, kabul edilmiş çıktılar, manifestler ve QA kayıtları asla silinmez.

## 5. Checkpoint veri erişim planı

Her checkpoint başlamadan önce gerçek katalog ve manifestlerden makine okunur plan üretilir
(`thermalis.analysis.heat.data-access-plan/1`): checkpoint/alt görev, kaynaklar ve sabit sürümler, sensör/platform/faz,
zaman aralığı, bant/değişken, mekânsal kapsam, gerekli dosya/üyeler, yerelde ve önbellekte bulunanlar, uzaktan
okunacaklar, tahmini/ölçülen transfer, geçici disk ve RAM, lisans/erişim kısıtları, R2 işlem ve maliyet tahmini,
yeniden başlatma birimleri, çıktı sözleşmesi. Planda ana yöntemde olmayan kapsam, bant, dönem veya filtre bulunmaz.
Planlar özel rapor alanında durur (yerel yol ve depolama kimliği içerdikleri için repoya girmez).

## 6. Büyük veride hesaplama

Pencere, karo, parça, artımlı ve sınırlı paralel işleme kullanılabilir; sonuç tanımı değişmez. Medyan, persentil,
zamansal bileşke, eğilim, referans dönemi, örtüşme ağırlığı, korelasyon, belirsizlik ve örnekleme parçalı yapıldığında
tam veriyle eşdeğerliği gösterilir (ör. CP03: karo bazlı hesap pilotla birebir karşılaştırılır). Parça medyanlarının
ortalaması medyan veya persentil yerine kullanılmaz; onaysız yaklaşık hesaba geçilmez.

## 7. R2 maliyet kontrolü

- Bütün R2 okumaları koşulsuz ücretsiz sayılmaz; `Range` istekleri de işlem sayılır. Standard ve Infrequent Access
  depolama sınıfları karıştırılmaz.
- Plan Class A/B işlem tahmini, geri okuma ve yeniden denemeleri içerir. Anahtar ve özetler yerel `_COMMIT.json`
  yansısından alınır; gereksiz LIST/HEAD/GET yapılmaz.
- Hesap düzeyinde ücretsiz hak doğrulanamıyorsa yalnız maliyet doğurabilecek adım `WAITING_FOR_COST_VERIFICATION`
  olur; yöntem, kod, sentetik test, inceleme ve diğer ücretsiz işler sürer. Ek ücretli kullanım açılmaz; depolama
  sınıfı, abonelik ve erişim yetkisi kendiliğinden değiştirilmez.

## 8. Kesintiye dayanıklı yürütme

Her alt görev kalıcı kayıt tutar: görev ve checkpoint kimliği, kaynak sürüm/kimlikleri, bilimsel parametre kimliği,
tamamlanan grup ve üyeler, son doğrulanmış çıktı, son başarılı adım, bekleyen iş, hata/engel nedeni, güvenli devam
noktası. Yarım görev baştan başlatılmaz; geçerli ara sonuçlar yeniden kullanılır, kaynak veya parametre kimliği
değişirse yalnız etkilenen birim yeniden çalışır. Geçici hatalarda sınırlı backoff/retry; sonsuz yeniden deneme yok.
Durumlar: `READY`, `RUNNING`, `WAITING_FOR_DATA`, `WAITING_FOR_QUOTA`, `WAITING_FOR_OWNER`,
`WAITING_FOR_COST_VERIFICATION`, `BLOCKED_BY_DEPENDENCY`, `TECHNICAL_REVIEW`, `RETRY_SCHEDULED`, `COMPLETED`, `FAILED`.

## 9. Sahip müdahalesi

Yalnız: yeni bilimsel yöntem kararı, onaylanmamış bilimsel parametre, bilimsel kabul, yetki kapsamı değişikliği,
mevcut izni aşan maliyet, yayın veya erişim kararı. Mevcut sahip onayları sonraki checkpoint'lerin yeni bilimsel
kararlarının yerine geçmez. Bağımlılık grafiği `resources/methodology.json`'dur; checkpoint'ler yalnız numara sırası
nedeniyle birbirine bağlanmaz.

## 10. Türetilmiş çıktılar

Kabul edilen ürünler [analysis-lab-integration.md](../analysis-lab-integration.md) türetilmiş koleksiyon sözleşmesine
uyar (raster, vektör, tablo, QA/belirsizlik, SCE haritaları, TR/EN metadata, köken, kimlikler, manifest ve özetler,
kabul ve sınırlama kayıtları). Yayın yalnız yayın yetkisi verilmiş ürünler için, mevcut özel alana ve mevcut
sürümleme/erişim/kayıt sözleşmeleriyle yapılır; checkpoint başına yeni kova açılmaz. Geçici ara dosyalar, önbellek ve
özel tanılar buluta eklenmez.

## 11. Uygulama durumu

| Madde | Durum |
| --- | --- |
| Hesaplama kirası (§4) | `materialize` `lease_seconds` + `/materialize/lease` (DATA PR) |
| CP04 erişim planı (§5) | Üretildi (özel rapor). HD04 `1.0.0-rc1`: koleksiyon 5.239 dosya / 153,6 GB; CP04 girdisi yalnız MOD11A2.061 + MYD11A2.061 AppEEARS paketi: 2.864 GeoTIFF / 18,9 MB (%0,012), 358 platform-bileşke × 8 bant, 2013-05-25 – 2026-08-29; tamamı `_COMMIT` ile SHA eşleşmeli. Kalan ~153,5 GB Sentinel-3'tür (CP05). Erişim: 2.864 dosyanın tamamı özel rapor alanında yerel olarak bulundu ve manifestle tam SHA-256 + boyut olarak eşleşti → A (yerel, kopya yok); R2 okuması gerekmez (`NO_REMOTE_READ_NEEDED`). Yerel kopya çalışma anında yeniden doğrulanamazsa yedek yol F'dir (tam nesne + SHA-256; Class A 0, Class B ≤ 2.864 GET, maliyet doğrulanana dek bekler). Çalışma birimi platform → bileşke → 8 bant |
| CP04 yöntemi | K04 sahip yöntem kararı bekliyor; plan bant/dönem daraltmaz |
