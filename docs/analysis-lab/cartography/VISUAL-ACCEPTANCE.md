# SCE CE06 — görsel ve teknik kabul raporu (sahip incelemesi için)

Durum: **Kapandı — sahip kabulü ACCEPTED_WITH_LIMITATIONS (2026-12-04), kayıt: [APPROVAL.md](APPROVAL.md).** Aşağıdaki
tablo inceleme anındaki kanıttır (tarihsel); kabulden sonra mutlak LST vakaları sahip kararıyla `inferno` kullanır.
Sahip görsel kabulü, GitHub birleştirmesi ve R2 yayını üç ayrı yetkidir; R2 yayını verilmedi.

## 1. İncelenecek çıktılar (yerel; repoya girmez)

Sentetik kabul seti CLI ile üretilir: `pixi run python -m thermalis analysis carto fixtures` →
`<veri kökü>/analysis_lab/cartography/synthetic_fixtures/<map_id>/pres_<…>/`. Her bundle TR ve EN paftayı, resim altı
yazılarını ve `manifest.json`'u içerir; `analysis carto validate <bundle>` bağımsız doğrulamayı tekrarlar.
Repoda yalnız 240 px aday altın küçük resimleri vardır (`tests/goldens/cartography/`).

| # | map_id | Düzen | Yöntem / palet | Kapsadığı | QA |
| --- | --- | --- | --- | --- | --- |
| 1 | synthetic-coastal-lst | wide_atlas | sabit eşikler, açık uçlu / batlow | 6 dışa aktarım profili, kalite maskesi, NoData (bulut), yer adları | PASS_WITH_WARNINGS (küçültme) |
| 2 | synthetic-elongate-lst-wide | wide_atlas | sabit eşikler / batlow | özel TM, güney yarıküre, uzun dar delikli alan | PASS_WITH_WARNINGS (küçültme) |
| 3 | synthetic-coastal-lst_continuous | a3_landscape | sürekli + uç üçgenleri / batlow | renk çubuğu, `extend_end_colors` | PASS_WITH_WARNINGS (küçültme) |
| 4 | synthetic-coastal-lst_quantile | journal_figure | çeyreklik (yalnız sunum) / lajolla_r | yuvarlanmış veri bağımlı sınırlar, kompakt bilgi kutusu | PASS |
| 5 | synthetic-coastal-anomaly | a4_landscape | ıraksak sınıflar, merkez 0 / roma_r | ıraksak merkez kırılımda | PASS |
| 6 | synthetic-coastal-landcover | a4_landscape | kategorik / set2 | nominal sınıflar | PASS |
| 7 | synthetic-elongate-rank | a4_landscape | sıralı kategorik / devon_r | ordinal | PASS |
| 8 | synthetic-coastal-flag | a4_landscape | ikili / binary_presence | var/yok | PASS |
| 9 | synthetic-coastal-direction | a4_landscape | döngüsel sürekli / romaO | yön (0–360°) | PASS |
| 10 | synthetic-elongate-stderr | a4_landscape | belirsizlik sınıfları / grayC_r | `distinct_out_of_range` | PASS |
| 11 | synthetic-elongate-dem | wide_atlas | sürekli / batlow + kabartma | hillshade yalnız bağlam | PASS_WITH_WARNINGS (küçültme) |
| 12 | synthetic-coastal-density | a4_landscape | sabit eşikler / bilbao_r | vektör koroplet (ilçeler) | PASS |

Tüm vakalarda: ölçek çubuğu bağıl hatası < 10⁻⁵, gerçek kuzey doğrulama farkı < 0,001°, tüm dışa aktarımlar biçim
doğrulamasından geçer, ikinci render bayt düzeyinde aynıdır.

## 2. Gerçek veri pilotları (yerel, RESTRICTED — yalnız durum özeti)

Pafta görüntüleri, geometriler ve değerler kısıtlıdır ve yalnız veri kökündedir. Burada yalnız sonuç durumu verilir.

| Pilot | İçerik | Çıktı sınıfı | Sonuç |
| --- | --- | --- | --- |
| P1 | HEAT CP00 analiz alanı bölümlemesi (kategorik, 4 sınıf) + ilçe sınırları | production | Render edildi; QA FAIL yalnız `locator_context_missing` (L1); doğrulama PASS |
| P2 | HD08 DSM kaynak gösterimi (sürekli, batlow) | production | Render edildi; QA FAIL yalnız `locator_context_missing`; lisans DATA'da kayıtlı değil (P3) |
| P2b | P2'nin yerel ön izlemesi | local_preview | Tüm CRS işlemleri özdeşlik olduğundan "doğrulanmamış çakıştırma" işareti **yok**; yayına uygun değil |

Pilotlarda gerçek kuzey ~1,3° (TM30 yakınsaması), doğrulama farkı ~10⁻⁵°; ölçek çubuğu hatası ~3×10⁻⁷.

## 3. Sahibin dikkatine (görsel kararlar)

1. **Konum haritası** gerçek veride boştur ve engelleyicidir (ADR-CE-002). Kaynak kararı gerekir.
2. **Küçültme uyarısı:** wide_atlas/A3 paftalar 297 mm'ye küçültülürse en küçük metin ~5,3–5,6 pt olur. Kabul edilebilir
   mi, yoksa ölçek/konum etiketi puntosu mu artırılmalı?
3. **Çok küçük sınıflar:** P1'de deniz ve belirsiz sınıfları veride vardır (çizilir) ama atlas ölçeğinde neredeyse
   görünmez; lejant bildirilen tüm sınıfları gösterir. En küçük görünür alan kuralı istenir mi?
4. **Tipografi:** STIXGeneral, referanstaki modern serif'ten daha klasik. Başka bir aile edinilsin mi (L2)?
5. **Renk belirteçleri:** deniz `#C4DAEC`, iç su `#9DBDD9`, alan dışı `#EDECE6`, alan bölümlemesi kara `#C9C79F`
   (QA ayrımı için değiştirildi; bkz. DESIGN-RATIONALE §2–3).
6. **Dergi şekli:** bilgi kutusu kompakt, kuzey oku küçük; dergi gereksinimine uygun mu?

## 4. Sahip kontrol listesi

- [ ] Hiyerarşi: başlık → harita → lejant → bilgi kutusu okuma sırası doğal
- [ ] Renkler: veri renkleri bağlam/maske renklerinden açıkça ayrışıyor; NoData ≠ su ≠ alan dışı
- [ ] Lejant: sınıf sınırları ve birimler doğru, sağdan kapalı semantik anlaşılır
- [ ] TR ve EN paftalar ayrı ve doğal; ondalık ayırıcılar doğru
- [ ] Kuzey oku, ölçek çubuğu, graticule okunur ve veriyi örtmüyor
- [ ] Sentetik/ön izleme işaretleri görünür; üretim paftasında marka/tarih yok
- [ ] Dört düzen profili kabul edilebilir
- [ ] Açık kararlar (§3) yanıtlandı

Kabul sonrası: stil/palet/düzen durumları `approved` yapılır, altın örnekler onaylı olarak yeniden üretilir — bunlar
ayrı bir PR'dır ve sahip onayı olmadan yapılmaz.
