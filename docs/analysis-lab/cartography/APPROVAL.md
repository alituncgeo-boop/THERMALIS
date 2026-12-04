# SCE sahip kabulü — SCIENTIFIC_ATLAS_V1 (2026-12-04)

Karar: **ACCEPTED_WITH_LIMITATIONS** (sahip görsel ve teknik kabulü). İncelenen küme: PR #23 head `ef7a120` üzerinden
üretilen düzeltilmiş CE06-B inceleme paftaları (yerel veri kökü, `analysis_lab/cartography/ce06b_ef7a120/review/`;
kısıtlı paftalar repoya girmez). Bu kabul **sunum** kabulüdür: bilimsel sınıflama eşiklerini, normalizasyon
aralıklarını veya CP01 bilimsel parametrelerini onaylamaz. Tekil haritalar yine `PENDING_OWNER_VISUAL_REVIEW`,
yayın `NOT_ELIGIBLE` / `NOT_AUTHORIZED` kalır (test: `test_style_approval_does_not_approve_maps_or_publication`).

## Onaylanan sürümler

| Öğe | Kimlik | Kilit |
| --- | --- | --- |
| SCE motoru | `ENGINE_VERSION 0.1.0` | sunum kimliğinde motor kod parmak izi |
| Stil profili | `SCIENTIFIC_ATLAS_V1` **1.0.0**, `status: approved` | `resources/styles/scientific_atlas_v1.json`, SHA-256 `25d0a3f3bfc758811944e0e372953f08995e19b6ff617b56bf8575228d3e37a1` (CRLF→LF) |
| Onaylı golden kümesi | `tests/goldens/cartography/APPROVED.json` | dosya başına SHA-256 |

Sürüm kilidi: `tests/test_cartography_style_lock.py` stil dosyasının ve 24 golden dosyasının SHA-256'sını denetler.
Stil veya golden değişikliği yeni bir stil sürümü ve yeni bir sahip kararı gerektirir; golden'ları yeniden üretmek onay
taşımaz.

## Sahip kararları

| Konu | Karar |
| --- | --- |
| Mutlak LST (`land_surface_temperature`) | Varsayılan palet **inferno** (matplotlib 3.11, CC0) |
| DSM (`surface_elevation_dsm`) | **batlow** (Scientific colour maps 8.0) korunur |
| Sıcaklık anomalisi (`lst_anomaly`) | Doğrulanmış ıraksak **roma_r** korunur |
| Diğer ürünler | Değişkene özgü bilimsel palet seçimi korunur (stilde varsayılan yok) |
| Yazı tipi | **STIX Two Text** v2.13b171 (OFL-1.1, SHA-256 `fonts.json`); ≤ ≥ ≈ ≠ için bildirilmiş **STIXGeneral** sembol yedeği |
| Başlık yerleşimi | Uyarlamalı yerleşim + bağımsız başlık bandı yedeği (ADR-CE-008); TR/EN düzen tutarlılığı |
| Ülke adı | Her iki dilde **Türkiye** |
| Konum haritası | OD-2 çözülene kadar yalnız işaretçi |
| Natural Earth | Yalnız kartografik bağlam (maske, analiz alanı, kıyı çizgisi değildir) |
| Tek renk (monochrome) | Mevcut politika; engelleyici QA koşullarıyla (başarısız profiller engelli kalır) |
| Kaynak kapsamı | Açık kapsam sınırlılıkları korunur ("No context data (outside source coverage)") |

Varsayılanlar stilde `palette_defaults` alanındadır; üretici `registry.default_palette(quantity_kind)` ile alır.
MapSpec paleti yine açıkça adlandırır (anlam uyumu ve palet QA'sı değişmeden uygulanır).

## Yetkili sunum değişikliği: mutlak LST → inferno

Sahip kararıyla sentetik kabul setinin dört mutlak LST vakası (`synthetic-coastal-lst`, `synthetic-elongate-lst-wide`,
`synthetic-coastal-lst_continuous`, `synthetic-coastal-lst_quantile`) batlow / lajolla_r yerine inferno kullanır. Yalnız
bu dört küçük resim değişti; 12 vakanın düzen kutuları (`*.layout.json`) değişmedi. Doğrulama: dört pafta yeniden
üretildi ve incelendi; QA statüleri öncekiyle aynı (PASS / PASS_WITH_WARNINGS yalnız küçültme uyarısı); No data, kalite
dışı ve su sınıfları inferno uçlarından ayrışıyor; başlık veri üzerinde değil. Önceki aday golden'lar
`history/ce06b_ef7a120/` altında değiştirilmeden korunur.

## Onaylı golden kimlikleri (sentetik; gerçek gözlem değildir)

| map_id | Palet | Düzen | `layout.json` SHA-256 | `en.png` SHA-256 |
| --- | --- | --- | --- | --- |
| synthetic-coastal-lst | inferno | wide_atlas | `874c5dbbdbf5242f9f01af9f0330170bc2d79b11ddbbacd6d5fe3c21264d13ee` | `268a0890280fb39aa4e0141d46ef45774012e72ebda67d77577d4266b70ad37a` |
| synthetic-elongate-lst-wide | inferno | wide_atlas | `db3284ec612409ee6d8aff5c7d45eb04b2d5c8203c9d6054bef27a316ac93838` | `a02fffedf130c66e94628ca09f585b385f26662c6fdbf25b0c686ca67b200907` |
| synthetic-coastal-lst_continuous | inferno | a3_landscape | `6103e29a76e981b8435e73ccdb8b64c8b9f8bad702bb3f66035e97b11df0dd81` | `60f77735e1de1692b7f71099676e5440786b6a7ce8864752f71641b6f0041357` |
| synthetic-coastal-lst_quantile | inferno | journal_figure | `a2dd002cb973877e62ceb9e4fa3070847e7eb75b8266c4fe896c952f65459736` | `6bcca4481fbe12fdb41944576adaaf7b665be72d1e6a397573ced173f2a93ba9` |
| synthetic-coastal-anomaly | roma_r | a4_landscape | `2dd94f82ff08147958c68ab794b50f5da5b51269f5ecde2ac78761b800325144` | `78db1934aa95e0a3d7e42b070b7b86f31d19bdb3edfedb391d09125a8a490f92` |
| synthetic-coastal-landcover | set2 | a4_landscape | `6e3933ea2a5f6e8b66d22653e3a5a6fbadbe430d7105511ce2f600e51e4547c0` | `d43649f3d0f40686defbc85d568de312c9e194952baa16c00aeed46f9cf06655` |
| synthetic-elongate-rank | devon_r | a4_landscape | `fd986b5ab34e604476cbd56481c0a85253e4d3a00b5f75d643fd3edfe93a5bb7` | `65f36cdab572c4d2796a20227c71ccfb24bf6d6792e7ba1fbee29a8e5feb9cc3` |
| synthetic-coastal-flag | binary_presence | a4_landscape | `55dee46e81bec75be85d1bc249a3b2f52792fc01d41a4b8e38a90937de0afab3` | `a0082729436a662adcd2e3b2883b716e2407c445a3b99fd1a6bfa52cf4a031c5` |
| synthetic-coastal-direction | romaO | a4_landscape | `a86938e0d59aadb37d83e2ee82b7f11ef08b43f58dfa934e10d48c80af86ec05` | `afbcd825e8504ea30ada21f2f10f868a7511eea81ab0aaa243bc19f382289aee` |
| synthetic-elongate-stderr | grayC_r | a4_landscape | `bf901e07762f1d6e3528183216e3130f2c5efeb8ff3d40f8ff47e5b1c63c6d88` | `da5d90088237fb74f76f4ef85cbcd079a5f5adc0789599bcce68593714901929` |
| synthetic-elongate-dem | batlow | wide_atlas | `1fd095e2712e713dc80ba4bc7b70bbe806ff64dea935542fe1cc215214265cae` | `d4950ad80603ef733bf55a91a474b8dd1090fad1b3d57e799546729b71bfe6dd` |
| synthetic-coastal-density | bilbao_r | a4_landscape | `0095298f8fca08a4bfcc01671bbe48b0b8b3751537dd473223bf45a928a35b71` | `107c268641494bf8bfcddd42aa3aefd30918d52954929645e6ce81ef499e000d` |

Kural: SHA-256 dosya baytları üzerinden; `.json` dosyalarında CRLF → LF normalize edilir.

## Kalan sınırlılıklar (kabulle birlikte geçerli)

- **Kıyı çizgisi:** doğrulanmış, aynı datumlu, lisanslı kıyı çizgisi yok; HD10 bildirilen kapsamı dışında pafta
  "No context data (outside source coverage)" gösterir. Kıyı tamamlanmaz, uydurulmaz. DATA devri:
  [HEAT-CP00-DATA-HANDOFF.md §5](../HEAT-CP00-DATA-HANDOFF.md).
- **OD-2 (ITRF96 epoku):** çözülmedi; konum haritası İstanbul TM30/ITRF96 paftalarında yalnız işaretçi.
- **Küçültülmüş baskı:** wide_atlas / a3_landscape 297 mm'ye küçültülünce en küçük etkin boyut 5,94 / 5,66 pt
  (< 6 pt alt sınır) → bu küçültülmüş yayın profilleri için **uygun değildir** (WARN); A4 için a4_landscape (7 pt).
- **Tek renk:** sürekli ıraksak haritalar, min ΔL* < 15 kategorik haritalar ve gri rampayla çakışan raster NoData
  QA'da **engelli** kalır; V1'de raster durum desen kodlaması yok.
- **Başlık:** her zaman ortalı değildir (tek düzgün zemin + 2 mm açıklık kuralı); bazı paftalar dış bandı kullanır;
  ince grid çizgileri başlığın arkasından geçebilir (yalnız glif içi knock-out hale).
- **Sembol yedeği:** ≤ ≥ ≈ ≠ STIXGeneral'dan gelir (manifestte kayıtlı).
- Tüm CP00 bilimsel kararları ve kabul kapıları değişmeden geçerlidir. Ayrıntı: [LIMITATIONS.md](LIMITATIONS.md).
