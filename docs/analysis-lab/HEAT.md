# ANALYSIS LAB — HEAT: operatör kararları

> Sahibi: ANALYSIS LAB oturumu. Yöntem operatör tarafından verildikçe bu belge aşama aşama genişler.
> Durum (2026-11-30): **yöntem verilmedi; bilimsel kod yok.** Yalnız DATA tarafında HEAT analiz etiketi ve 10 koleksiyonluk
> girdi envanteri vardır (`GET /api/data/v1/analyses/HEAT/collections`).

## Onaylanmış kararlar

1. HEAT, operatörün vereceği **tamamen yeni** bir bilimsel yöntemle geliştirilir.
2. Önceki analiz motorları ve yöntemleri yeniden **kullanılmaz**.
3. Geliştirme **aşama aşama** ilerler.
4. Tamamlanan her bilimsel aşama **gerçek veriyle** çalıştırılır.
5. Türkçe ve İngilizce çıktılar **aynı bilimsel hesaptan** üretilir (iki ayrı hesap yok).
6. Bilimsel sonuçlar R2'de HEAT altında kalıcı yayımlanmadan önce operatörün **açık onayını** gerektirir.
7. Kesin girdi sürümleri, içerik kimlikleri, yöntem sürümü, parametreler ve soy (provenance) **iz sürülebilir** olmalıdır
   (bkz. [../analysis-lab-integration.md](../analysis-lab-integration.md) §4).
8. Ayrı bir toplu mekânsal uyumlaştırma projesi **yapılmaz**; gerekli dönüşümler yöntemin kendi aşamasında, kaynak
   değiştirilmeden yapılır.
9. Kaynak bilimsel yükler ve değişmez sürümler **değişmez**.
10. HEAT etiketleri yalnız mevcut girdi envanterini gösterir; otomatik bilimsel uygunluk veya aşamaya özgü gereklilik
    anlamına gelmez.
11. Yöntem verilmeden bilimsel algoritma **uygulanmaz**.

## Aşamalar

Henüz tanımlanmadı. Her aşama için eklenecek: amaç, girdi koleksiyonları ve bileşenler (kimlik + sürüm), yönteme özgü
veri gereklilikleri, parametreler, doğrulama ölçütleri, çıktılar (TR/EN), gerçek veri çalıştırma kaydı, operatör onayı.
