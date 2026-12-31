# THERMALIS belgeleri — dizin ve doğruluk kaynakları

Bu klasör yaşayan proje belgeleridir. Ayrı Claude/Codex oturumları (DATA, ANALYSIS LAB, …) aynı repoda çalışır ve
birbirlerinin konuşma geçmişine değil, **bu belgelere + canlı kataloğa** dayanır.

## Önce okunacaklar (her oturumun başında)

| Belge | İçerik |
| --- | --- |
| [../AGENTS.md](../AGENTS.md) | Kodlama kuralları (tek kural kaynağı; `CLAUDE.md` bunu içe aktarır) |
| [project-context.md](project-context.md) | Ortak bağlam: mimari, modül sınırları, çalışma ortamı, paralel oturum sınırları, belge güncelleme kuralları |
| [data-architecture.md](data-architecture.md) | THERMALIS DATA'nın uygulanmış durumu: R2, kayıtlar, katalog kurulumu, erişim, yetki, kod haritası, sınırlamalar |
| [analysis-lab-integration.md](analysis-lab-integration.md) | DATA → ANALYSIS LAB sözleşmesi: keşif, erişim, iz sürülebilirlik, DATA'nın garanti ettiği ve etmediği |
| [analysis-lab/HEAT.md](analysis-lab/HEAT.md) | HEAT için operatör kararları ve checkpoint durumu |
| [analysis-lab/HEAT-DATA-ACCESS.md](analysis-lab/HEAT-DATA-ACCESS.md) | HEAT CP04–CP23 kalıcı veri erişim standardı: erişim sırası, bütünlük, önbellek kirası, erişim planı, R2 maliyeti, devam |
| [analysis-lab/HEAT-CP00.md](analysis-lab/HEAT-CP00.md) | HEAT CP00 Scientific Foundation: çalıştırma, çıktı sözleşmesi, politikalar, İstanbul sonuçları |
| [analysis-lab/HEAT-CP00-DATA-HANDOFF.md](analysis-lab/HEAT-CP00-DATA-HANDOFF.md) | CP00'dan DATA'ya devir: metadata tutarsızlıkları, okuyucu ve eksik kaynak gereksinimleri |
| [analysis-lab/HEAT-CP02.md](analysis-lab/HEAT-CP02.md) | HEAT CP02 Spectral Environment (Landsat): kapsam, özel yöntem kaydı bağlama, çıktılar, donmuş doğrulama düzeyleri (S2 bloke) |
| [analysis-lab/HEAT-CP01.md](analysis-lab/HEAT-CP01.md) | HEAT CP01 Landsat LST: yöntem, ön kayıtlı Q0/Q1/Q2 deneyi, çalıştırma, çıktı sözleşmesi, Kapı 1 |
| [analysis-lab/EXECUTION.md](analysis-lab/EXECUTION.md) | Kalıcı yürütme mimarisi: checkpoint kaydı, kabul kaydı, ürün düzeyinde STALE, Initial/Update/Full/Resume, işler, sunum kaydı, tombstone, `/api/analysis/v1` |
| [analysis-lab/HEAT-OD2-PROPOSAL.md](analysis-lab/HEAT-OD2-PROPOSAL.md) | OD-2 çözüm önerisi v1 (sahip onayı bekliyor): EPSG:5261 yolu, belirsizlik bütçesi, İstanbul kapsamı |
| [analysis-lab/HEAT-ATLAS.md](analysis-lab/HEAT-ATLAS.md) | HEAT CP01–CP04 atlas görünümü: uç noktalar, revizyon seçimi, işaretli indeks stili |
| [analysis-lab/HEAT-CP04.md](analysis-lab/HEAT-CP04.md) | HEAT CP04 MODIS çok ölçekli LST: inceleme durumu ve sınırlar |
| [analysis-lab/cartography/README.md](analysis-lab/cartography/README.md) | Scientific Cartographic Engine (SCE): ortak bilimsel pafta motoru, MapSpec, QA, kabul durumu |

## 3D CITY ENGINE

[city3d-engine.md](city3d-engine.md) — bağımsız, doğrulanmış model alıcısı ve yerel görüntüleme.

## Ayrıntılı DATA belgeleri (konu başına tek kaynak)

| Belge | Konu |
| --- | --- |
| [data-catalog.md](data-catalog.md) | Koleksiyon öncelikli katalog, sunum metadata'sı, durum kavramları, katalog ve analiz etiketi API'leri |
| [data-hardening.md](data-hardening.md) | Bulut defteri, operatör yetkileri, metadata düzeltmeleri, yetkili kaynak, zaman modeli, domainler, düşey referans |
| [cloud-storage.md](cloud-storage.md) | Nesne deposu katmanı, yayın protokolü (`_COMMIT.json`), önbellek, kimlik bilgisi kurulumu |
| [cloud-intake.md](cloud-intake.md) | Bulut kabulü (ikinci bilgisayardan yükleme), merkezi katalog eşitlemesi |
| [release-migration.md](release-migration.md) | Yerel sürümlerin buluta taşınması |
| [raster-collections.md](raster-collections.md) | TAR/COG/GeoTIFF koleksiyonları, doğrudan yayın, aralıklı (`/vsis3/`) erişim |
| [source-bundles.md](source-bundles.md) | ZIP aktarım paketleri ve arşiv içi erişim |
| [source-directory.md](source-directory.md) | Manifestli kaynak dizinleri (ör. HD04) |
| [assessments/](assessments/) | Veri ailesine özgü değerlendirmeler |

## Doğruluk kaynakları (belgeler bunları kopyalamaz)

| Bilgi | Yetkili kaynak |
| --- | --- |
| Hangi koleksiyonlar / sürümler var, durumları | `GET /api/data/v1/catalog/collections` (kaynağı: R2'deki `_COMMIT.json` + kayıtlar + defter) |
| Bir analizin girdi envanteri | `GET /api/data/v1/analyses/{id}/collections` |
| Katman tanımı, alanlar, QA, soy, erişim | `/api/data/v1/descriptor`, `/semantics`, `/qa`, `/lineage`, `/access` |
| API şeması | `http://127.0.0.1:8765/api/openapi.json` (çalışan program) |
| Makine-okur sözleşme adları | kodda: `contract.CONTRACT`, `collections.py` şema sabitleri |
| Sunum başlıkları (TR/EN) | `src/thermalis/data/presentation/catalog_presentation.json` |
| Arayüz metinleri | `frontend/src/i18n/locales/{tr,en}.json` |

Belgelerdeki sayısal anlık görüntüler (koleksiyon tablosu, test sayıları) **tarihli özetlerdir**; çelişki olursa canlı
API ve kod kazanır.
