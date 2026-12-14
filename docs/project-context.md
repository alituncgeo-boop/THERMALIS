# THERMALIS — ortak proje bağlamı

> Yaşayan belge. Mimari sınır, paylaşılan API, veri sözleşmesi veya bilimsel erişim mekanizması değiştiren her değişiklik
> bu belgeyi (veya ilgili ayrıntı belgesini) **aynı PR içinde** günceller. Rutin yeni veri yayını belge değişikliği
> gerektirmez: katalogda kendiliğinden görünür.

## 1. Ürün ve mimari (kilitli)

**From Climate Data to Climate Intelligence.** Şehirden bağımsız kentsel iklim zekâsı çerçevesi; ilk pilot İstanbul.

| Bileşen | Görev | Repodaki durum |
| --- | --- | --- |
| **DATA** | Tek mantıksal bilimsel veri kataloğu, değişmez sürümler, veri pasaportları, erişim | **Uygulandı** (`src/thermalis/data`, `cloud`, `objectstore`) |
| **ANALYSIS LAB** | HEAT, DROUGHT, FLOOD, COAST, FIRE, EXTREMES | HEAT CP00–CP02 uygulandı ve sahip tarafından **sınırlılıklarla kabul edildi** (`src/thermalis/analysis/heat`, CLI `thermalis analysis heat …`); üçü de RESTRICTED türetilmiş sürüm 1.0.0 olarak yayımlandı; CP03–CP23 çalıştırılmadı. Arayüz: LAB → HEAT çalışma alanı (checkpoint durumu, kabul ve yayın durumu, STALE gerekçeleri, CP01 üretim işleri, harita önizlemeleri). Ortak bilimsel pafta motoru SCE (`src/thermalis/analysis/cartography`, CLI `thermalis analysis carto`; stil SCIENTIFIC_ATLAS_V1 1.0.0 sahip onaylı, ACCEPTED_WITH_LIMITATIONS 2026-12-04; tüm HEAT checkpoint'leri haritayı yalnız SCE ile üretir) — bkz. [analysis-lab/cartography/README.md](analysis-lab/cartography/README.md) |
| **RISK ENGINE** | Mahalle/ilçe profilleri, indeksler | Uygulanmadı |
| **3D CITY ENGINE** | Bağımsız kent geometrisi + risk bağlama | Uygulanmadı |
| **INTELLIGENCE** | Salt okunur, kanıta dayalı doğal dil sorgusu | Uygulanmadı |

Ara katmanlar: Metric Catalog (`contracts/` — henüz oluşturulmadı), Spatial Harmonization (ayrı toplu proje olarak
**yapılmayacak**; bkz. HEAT kararları), Read API (`/api/data/v1/*`, uygulandı).

Kurallar: [../AGENTS.md](../AGENTS.md) — her görevde tek bileşen, uydurma yok, veri repoya girmez, TR+EN zorunlu,
Windows uyumu, yalnız `127.0.0.1`, atomik yazım.

## 2. Çalışma ortamı

- **Repo:** GitHub `THERMALIS`, varsayılan dal `main` (korumalı: `test (windows-latest)` + `test (ubuntu-latest)` zorunlu,
  güncel dal şartı, PR zorunlu, force push yok). Birleştirme squash ile.
- **Araçlar:** pixi (Python 3.12, Node 22, GDAL ≥ 3.9, FastAPI, boto3, keyring). `pixi.toml` görevleri: `start`, `test`,
  `test-ui`, `dev-api`, `dev-ui`, `data …`, `storage …`.
- **Program:** `pixi run start` → arayüzü derler, FastAPI'yi `127.0.0.1:8765`'te başlatır (TrustedHost: `127.0.0.1,localhost`).
  OpenAPI: `/api/docs`, `/api/openapi.json`.
- **Arayüz:** React + TypeScript + i18next (`frontend/`); metinler `frontend/src/i18n/locales/{tr,en}.json`.
- **Veri kökü:** makineye özgü ayar (varsayılan kullanıcı klasöründe `THERMALIS_DATA`; Ayarlar ekranı / `GET /api/settings`).
  Kod yol sabitlemez. Katalog dizini, bulut yansıları, önbellek ve defter yansısı veri kökü/yapılandırma klasöründe türetilir.
- **Gizli bilgiler:** R2 anahtarları OS kimlik deposunda (Windows Credential Manager / keyring); bileşen belirteci kullanıcı
  yapılandırma klasöründe. Repoda, belgede, günlükte gizli bilgi **olmaz**.
- **CI:** `.github/workflows/ci.yml` — Windows + Ubuntu: `pixi run test`, `pixi run test-ui`, `pixi run build-ui`.

## 3. Paralel çalışma alanları

Aynı repo, aynı R2 altyapısı, **tek katalog**. Ayrı repo, ayrı veri havuzu veya rakip katalog oluşturulmaz.

| Oturum | Sorumluluk | Dokunmaz |
| --- | --- | --- |
| **THERMALIS DATA** | Kaynak veri entegrasyonu, yeni koleksiyon/sürümler, metadata ve anlamsal sözlükler, bütünlük/QA, katalog, analiz ilişkilendirmeleri (etiketler), bilimsel veri erişim altyapısı, kaynak verinin bulut yayını | Bilimsel yöntemler, analiz hesapları |
| **THERMALIS ANALYSIS LAB** | Bilimsel yöntemler, aşama geliştirme, yönteme özgü veri gereklilikleri, hesap ve doğrulama, analiz yürütme, TR/EN bilimsel çıktılar, operatör onaylı türetilmiş ürün yayını | Kaynak yükleri, değişmez sürümler, erişim sınıfları, QA kayıtları, DATA katalog şeması (değişiklik gerekiyorsa DATA ile koordine edilir) |

Not: HD02, HD04 ve HD21'in yayın/sürüm işleri operatör kararıyla **Codex** tarafından yürütülür.

**Dal ve PR kuralı:** her oturum kendi kapsamlı dalında çalışır (`data/…`, `analysis-lab/heat-…`, `docs/…`); bir PR tek
bileşen. Ortak dosyalara (`app.py`, `api.ts`, `i18n/locales/*.json`, `styles.css`, `pixi.toml`, `AGENTS.md`, bu belgeler)
dokunan değişiklikler küçük tutulur; çakışmada `main` üzerine yeniden temellendirilir, karşı oturumun işi geri alınmaz.

**Paylaşılan sözleşme değişikliği:** `/api/data/v1/*` yanıt şekli, şema sabitleri (`thermalis.data.*`), defter akışları,
erişim kuralları değişecekse:
1. Geriye uyumlu tercih edilir (alan ekle, kaldırma/yeniden adlandırma yok); kırıcı değişiklikte şema sürümü artar (`/2`).
2. Aynı PR'da [analysis-lab-integration.md](analysis-lab-integration.md) ve ilgili ayrıntı belgesi güncellenir; testler
   sözleşme şeklini doğrular.
3. PR açıklamasının `OPEN ISSUES` / `NEXT` bölümünde karşı oturumu etkileyen nokta yazılır.

## 4. Her geliştirme oturumunun başında

1. `git fetch` + `git log --oneline -5 origin/main` + `git status` — güncel durumu gör; eski anlık görüntülere güvenme.
2. Bu belgeyi, [data-architecture.md](data-architecture.md) ve ilgili sözleşmeyi oku.
3. Program çalışıyorsa koleksiyonları **canlı katalogdan** keşfet (`/api/data/v1/catalog/collections`,
   `/api/data/v1/analyses/{id}/collections`); çalışmıyorsa kod + `docs/` üzerinden doğrula, sayı uydurma.
4. İddia edilen davranışı koddan/testten doğrula (dosya yolu ve fonksiyon adı hâlâ var mı?).

## 5. Belgeleme kuralları

- Belgeler Türkçe yazılır; kimlikler, kod, API ve şema adları özgün hâliyle kalır. Arayüz metni değildir (i18n kuralı
  yalnız arayüz içindir).
- **Uygulanmış** ile **planlanmış** açıkça ayrılır ("Uygulanmadı", "planlanan").
- Büyük envanterler kopyalanmaz; yetkili kayıt/API gösterilir. Tarihli özetler tarih ve commit ile işaretlenir.
- Konu başına tek belge: yeni belge açmadan önce [README.md](README.md) dizinine bak; yeni belge dizine eklenir.
- CLAUDE.md büyütülmez; yalnız `AGENTS.md`'yi içe aktarır.
