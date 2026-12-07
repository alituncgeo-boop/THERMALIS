# SCE mimari karar kayıtları (ADR-CE)

Durum alanı: `accepted (candidate)` = CE00–CE05 kapsamında uygulandı, CE06 sahip kabulünü bekliyor.

---

## ADR-CE-001 — Konum ve sınırlar: ANALYSIS LAB altında ortak, salt okur bir motor

**Bağlam.** Her analiz (HEAT, DROUGHT, FLOOD, …) bilimsel pafta üretecek. Analiz başına ayrı çizim kodu, tutarsız
semboloji ve denetlenemeyen bilimsel iddialar doğurur.

**Karar.** SCE `src/thermalis/analysis/cartography` altında, analizden bağımsız bir pakettir. Girdileri yalnız üç yetkili
başvuru türüyle alır (`heat_result`, `data_source`, `fixture`); DATA okuyucularını/API'sini atlamaz, ikinci bir veri
havuzu kurmaz, kaynak kayıtlarını veya yayınları değiştirmez. CLI kaydı `thermalis/cli.py` içindedir; HEAT paketi SCE'yi
içe aktarmaz.

**Sonuçlar.** HEAT kod parmak izi ve CP00 hesap kimlikleri değişmez (test). Yeni analizler yalnız sonuç manifesti ve
MapSpec sağlar. SCE bilimsel algoritma içermez (LST, eşik, indeks üretmez).

---

## ADR-CE-002 — Yazı tipleri ve konum haritası (locator) verisi

**Bağlam.** Akademik atlas karakteri için tasarım referansı serif bir aile öneriyor. Yazı tipi bir bağımlılıktır:
sessiz sistem yazı tipi geri düşüşü, makineler arasında farklı paftalar ve lisans belirsizliği üretir. Konum haritası
ülke geometrisi gerektirir.

**Karar (yazı tipi).** Yalnız sabitlenmiş `matplotlib-base 3.11` paketindeki **STIXGeneral** (SIL OFL 1.1) kullanılır;
dosyalar SHA-256 ile doğrulanır, sistem yazı tipi ve sessiz geri düşüş yoktur, eksik glif engelleyici bulgudur.
Source Serif 4, Source Sans 3, STIX Two Text ve statik Noto Serif değerlendirildi; sabitlenmiş conda-forge paketi
olarak mevcut değiller (font-ttf-noto yalnız değişken yazı tipi taşır). Bunları edinmek **sahip onayı** gerektirir.

**Karar (locator).** Motor ülke geometrisi uydurmaz ve indirmez. MapSpec `locator_country` rolünde yetkili bir katman
vermezse pafta `locator_context_missing` engelleyicisiyle üretilir (QA FAIL). Natural Earth (kamu malı) gibi bir kaynak
ancak sahip onayı ve DATA kabulü (ikinci veri havuzu değil) ile eklenebilir.

**Sonuçlar.** İstanbul pilotları şu an locator engelleyicisi taşır; bu bilinçli ve dürüsttür (bkz. LIMITATIONS).

**Güncelleme (CE06-A) — Coğrafi Bağlam Kaydı.** Ülke konum haritası artık sürümlü bir **Coğrafi Bağlam Kaydı**
(`resources/context_registry.json`, `context.py`) üzerinden Natural Earth (kamu malı) kullanır. Her kaynak için URL,
sürüm, nominal ölçek, CRS, arşiv SHA-256, lisans, atıf, kapsam, sınır politikası, amaçlanan kullanım ve bilimsel
kısıt kaydedilir. Ağ erişimi yalnız açık `thermalis analysis carto context prepare` komutundadır (https, varsayılan
TLS, SHA ve `VERSION` denetimi, atomik açma, makbuz); render yalnız doğrulanmış yerel kopyayı okur (çevrimdışı), kopya
yoksa engelleyici üretir, indirmez. Kopya veri kökündedir (`<veri kökü>/analysis_lab/cartography/context/`); DATA
koleksiyonu değildir, R2'ye gitmez, analiz girdisi, maske veya HD01/HD10 yerine geçmez. MapSpec
`presentation.locator = {"country_code": "<ADM0_A3>", "place": "<Natural Earth yer adı>"}` ile istenir.
Konum haritası yalnız WGS 84 bağlam geometrisinden LAEA ile çizilir. **Kısıtlı (ör. ITRF96) geometriler hiçbir zaman
dönüştürülmez:** ana pafta çerçevesinin dış hattı yalnız görüntü datumu WGS 84 olduğunda çizilir; aksi hâlde yalnız
doğrulanmış yer işareti çizilir ve tutarlılık, işaretin enlem/boylamının çerçevenin kendi coğrafi tabanındaki
sınırlarıyla (dönüşümsüz, 0,1° tolerans) karşılaştırılmasıyla denetlenir (OD-2 açık kalır).

**Güncelleme (CE06-B) — STIX Two Text, kapsam, Türkiye, sınır temsili.**

- *Yazı tipi.* Sahip kararıyla **STIX Two Text** (SIL OFL 1.1) benimsendi. Dosyalar upstream `stipub/stixfonts`
  `v2.13b171` (commit `744a22a4dd626cd14d75728aef34fc8ad7c85db0`, `fonts/static_ttf`) sürümünden alınıp
  `resources/fonts/stix_two_text/` altında paketlenir (`OFL.txt` ile); `resources/fonts.json` her yüz için SHA-256 ve
  git blob SHA-1 kaydeder, yükleyici her çalıştırmada SHA-256'yı doğrular. `fsType = 0` (gömülebilir), TrueType
  (glyf) dış hatları: PDF Type 42 alt kümesi, taşınabilir SVG glif yolları. Türkçe glifler tamdır; STIX Two Text'te
  bulunmayan matematik işaretleri (≤ ≥ ≈ ≠) için tek, **bildirilmiş** yedek STIXGeneral'dır (matplotlib-base, SHA'lı);
  çözümleme aile listesiyle yapılır ve her yüzün tam olarak sabitlenmiş dosyaya çözüldüğü denetlenir
  (`font_resolution_mismatch`), yedeğe düşen glifler pafta kaydına yazılır. Sistem yazı tipi kullanılmaz.
- *Kaynak kapsamı.* HD10 deniz/su poligonlarının düz kenarları DATA tanımlayıcısındaki `spatial_extent` kapsam
  dikdörtgenidir (kıyı değil). Kapsam yalnız katmanın kendi CRS'inde bildirildiyse ve tüm nesneleri kapsıyorsa kabul
  edilir; kapsam dışı görünür alan "Bağlam verisi yok (kaynak kapsamı dışı)" (açık nötr + 45° ince tarama) olarak
  çizilir ve lejantta açıklanır. Kıyı, deniz, yükseklik veya batimetri uydurulmaz; Natural Earth kara/su maskesi olarak
  kullanılmaz; datum dönüşümü uygulanmaz (OD-2); çalışma alanı kırpılmaz. Kapsam kaydı (kaynak, CRS, işlem, kabul)
  pafta kaydındadır (`context_coverage`).
- *Ülke adı.* Konum haritasında TR ve EN paftalarda **"Türkiye"** (sahip kararı; `name_overrides`, kaynak ve gerekçe
  kayıtlı). Yalnız işaretli konum haritası OD-2 çözülene kadar korunur.
- *Sınır temsili.* Ülke dolgusu nötrdür; komşu veya tartışmalı sınır çizgisi çizilmez; Natural Earth *de facto*
  görünümü yalnız bağlamdır (`boundary_representation` kaydı).

---

## ADR-CE-003 — Çizim arka ucu: matplotlib nesne API'si + Agg, GDAL/OGR

**Karar.** `Figure` + `FigureCanvasAgg` (pyplot küresel durumu yok); geometri ve raster işlemleri GDAL/OGR (repo
standardı). Sayfa düzeni fiziksel milimetrede kurulur; tüm metin kutuları ölçülür ve QA'ya kaydedilir. Başlık, kuzey
oku, ölçek çubuğu, etiketler ve çerçeveler harita eksenlerinin **üstündeki** sayfa katmanında çizilir
(`annotation_layer_above_map`).

**Sonuçlar.** PDF/SVG vektör kalır; tematik raster görüntü nesnesi olarak gömülür; tüm sayfa asla rasterlaştırılmaz
(doğrulanır).

---

## ADR-CE-004 — Üç kimlik katmanı ve bayt düzeyinde belirlenimcilik

**Karar.** Bilimsel (`sci:`), sunum (`pres:`) ve artefakt (`art:`) kimlikleri ayrıdır (bkz. README). Sunum kimliği motor
kodunun parmak izini içerir: kod değişince kimlik değişir. Belirlenimcilik önlemleri: PDF/SVG zaman damgası ve
üretici alanı yazılmaz, SVG kimlik tuzu sabittir, gömülü sRGB ICC profilinin tarih alanı sabitlenir ve profil
kimliği (MD5, ICC.1) yeniden hesaplanır, rastgelelik yoktur, sentetik fikstürler analitik fonksiyonlardır.

**Sonuçlar.** Aynı MapSpec + aynı girdiler + aynı ortam → bayt düzeyinde aynı PNG/PDF/SVG/TIFF ve manifest (test).
Platformlar arası (Windows/Linux) FreeType farkları için görsel regresyon toleranslıdır.

---

## ADR-CE-005 — Koordinat işlemleri: yalnız doğrulanmış

**Karar.** Her katman için kaynak → görüntü CRS işlemi kaydedilir: `identity` (PROJ eşdeğer), `conversion_only` (aynı
coğrafi CRS/datum; izdüşüm dönüşümü kesindir) veya `transformation` (yalnız doğruluğu bilinen, ballpark olmayan, ızgara
dosyası eksik olmayan PROJ işlemi). Aksi halde `unverified_coordinate_operation` ile engellenir. Tek istisna:
`local_preview` + `local_provisional_preview` — işlem `authorized: false` kaydedilir, sınırlılık eklenir, pafta işaretlenir
ve asla yayına uygun olmaz. Ölçek çubuğu ve gerçek kuzey, görüntü CRS'inin **kendi** coğrafi tabanında (datum dönüşümü
olmadan) hesaplanır.

---

## ADR-CE-006 — Statü modeli: motor onay vermez

**Karar.** Yedi statü bağımsızdır. Motor `owner_visual_approval_status = PENDING_OWNER_VISUAL_REVIEW`,
`publication_eligibility_status = NOT_ELIGIBLE` (gerekçeli), `publication_authorization_status = NOT_AUTHORIZED` yazar;
bilimsel kabul statüsünü girdiden türetir ve MapSpec bildirimiyle karşılaştırır (yükseltme yok). Bağımsız doğrulayıcı
(`validate_map_artifacts`) kendine onay verilmiş bir manifesti reddeder.

---

## ADR-CE-007 — Sınıflandırma ve ekran yeniden örneklemesi

**Karar.** Sınıflar sağdan kapalıdır. Sınıflı/kategorik rasterlar **kaynak çözünürlükte** sınıflanır, sonra k×k çoğunluk
ile ekrana indirgenir; sürekli rasterlarda k×k bloğun yalnız geçerli hücrelerinin ortalaması alınıp sonra sınıflanır
(maske farkında). Durumlar (NoData, su, alan dışı, kalite dışı) değerlerden ayrı taşınır; durum çoğunluğuna yalnız
kaynak penceresi içindeki hücreler katılır (son kısmi bloğun dolgusu oy vermez; aksi hâlde raster kapsam kenarı sahte
bir NoData çizgisi olarak görünür — HEAT CP01 v5'te bulunup düzeltildi). Çıktı DPI'ı analitik
çözünürlüğü artırmaz; sınıflı RGBA yeniden enterpole edilmez. Veri bağımlı sınırlar yalnız sunumdur, kayıtlıdır ve
karşılaştırma gruplarında yasaktır.

---

## ADR-CE-008 — Uyarlanır başlık ve araç yerleşimi (CE06-B kompozisyon düzeltmesi)

**Bağlam.** Sabit aday konumlar yalnız çalışma alanıyla örtüşmeyi denetliyordu; başlık kapsam dışı taramanın, tarama ↔
deniz geçişinin veya monokrom su deseninin üstüne düşebiliyordu (sahip incelemesi: P1, DSM, dergi, monokrom).

**Karar.** Harita çerçevesinin görsel arka plan sınıfları 0,25 mm ızgarada, çizimde kullanılan geometrilerden üretilir
(`placement.BackgroundGrid`): bağlam dışı, deniz, bağlam karası, iç su, kapsam dışı tarama, tematik veri/çalışma alanı.
Yasak sınıflar en son ve `ALL_TOUCHED` ile yakılır (korumacı). Başlık + alt çizgi + alt başlık/işaret satırlarının
TAM kutusu fiziksel boşluk payıyla (`title_clearance`, 2 mm) genişletilir ve yalnız **tek bir izinli, desensiz**
sınıfın içinde kalan konumlar aday olur (toplam alan tablolarıyla tam tarama; çerçevenin üst %40'ı; maliyet = üstten
uzaklık + 0,35 × yatay merkez sapması). Monokromda su desenlidir, izinli değildir. Uygun iç konum yoksa harita çerçevesi
aşağı alınır ve başlık çerçeve DIŞINDAKİ ayrılmış banda (üst graticule etiketlerinin üstüne) yazılır; panel tam
yüksekliğini korur. Bir dil bandı gerektirirse tüm diller bandı kullanır (TR/EN tutarlılığı). Kuzey oku/ölçek bloğu
aynı kuralla (1,5 mm pay) yerleşir; sıra: kenar adayları → alt/üst %35 bölgede arama → lejantta ayrılmış alan → son
çare veri örtmeyen kenar konumu (uyarı bulgusu). Opak başlık kutusu yoktur; harfler yalnız kendi zemin renginde ince
bir kesme halesi taşır. Çalışma alanı kırpılmaz, veri gizlenmez, bağlam uydurulmaz.

**Doğrulama.** QA, yerleşim aramasından bağımsız olarak kayıtlı başlık+pay kutusunu vektör kesişimiyle (çalışma alanı,
tematik geometri, kapsam dışı alan) ve paftanın son metin/öğe kutularıyla denetler; tümü engelleyicidir
(`title_not_over_data`, `title_clear_of_no_coverage_hatch`, `title_on_uniform_background`, `title_clear_of_text`,
`title_clear_of_elements`). Araç bloğu için aynı denetimler uyarı düzeyindedir.

**Sonuçlar.** Başlık konumu veri ve bağlama göre paftadan paftaya değişebilir (belirlenimci). Sentetik aday goldenler
yeniden üretildi; ilk CE06-B adayları `history/ce06b/` altında korunur.

---

## ADR-CE-009 — Stil sürüm kilidi ve sahip seçimli palet varsayılanları

**Bağlam.** Sahip 2026-12-04'te CE06-B inceleme setini ACCEPTED_WITH_LIMITATIONS olarak kabul etti; mutlak LST için
inferno'yu varsayılan seçti, DSM için batlow'u ve anomali için roma_r'yi korudu.

**Karar.** `SCIENTIFIC_ATLAS_V1` 1.0.0 `status: approved`; onay alanları (karar, tarih, kapsam, sınırlılıklar) stil
dosyasındadır. Varsayılan paletler `palette_defaults` (nicelik türüne göre) alanındadır ve `registry.default_palette`
ile okunur; MapSpec paleti yine açıkça adlandırır, anlam ve palet QA'sı değişmez. Stil dosyasının ve onaylı goldenlerin
SHA-256'sı `tests/goldens/cartography/APPROVED.json` içinde kilitlidir (`test_cartography_style_lock.py`). Stil onayı
yalnız `style_profile_not_owner_approved` gerekçesini kaldırır; tekil harita `PENDING_OWNER_VISUAL_REVIEW`, yayın
`NOT_ELIGIBLE` / `NOT_AUTHORIZED` kalır (ADR-CE-006 değişmez).

**Sonuçlar.** Stil değişikliği yeni sürüm ve yeni sahip kararı gerektirir. Dört mutlak LST goldeni inferno ile yeniden
üretildi (yetkili sunum değişikliği; düzen kutuları değişmedi); önceki adaylar `history/ce06b_ef7a120/` altında.
Kayıt: [APPROVAL.md](APPROVAL.md).
