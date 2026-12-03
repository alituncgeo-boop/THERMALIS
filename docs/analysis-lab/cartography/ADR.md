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
(maske farkında). Durumlar (NoData, su, alan dışı, kalite dışı) değerlerden ayrı taşınır. Çıktı DPI'ı analitik
çözünürlüğü artırmaz; sınıflı RGBA yeniden enterpole edilmez. Veri bağımlı sınırlar yalnız sunumdur, kayıtlıdır ve
karşılaştırma gruplarında yasaktır.
