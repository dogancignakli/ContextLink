# Mimari ve teknik kararlar

[English](architecture.md) · **Türkçe** · [ContextLink](../README.tr.md)

ContextLink, aynı makinede çalışan MCP istemcilerinin bir projeyi devralırken başvurabileceği ortak bir kayıt tutar. Her devir özeti ilgili mesajlara, eklere ve düzeltmelere bağlanabilir. İstemciler aynı olguları farklı biçimlerde yorumlayabildiği için sistem hem kaynağı hem de yorumu saklar.

## Veri akışı

```mermaid
flowchart LR
    C[Codex] <-->|stdio| S1[ContextLink süreci A]
    A[Claude Code] <-->|stdio| S2[ContextLink süreci B]
    S1 <--> DB[(SQLite · tek çalışma alanı)]
    S2 <--> DB
    H[İsteğe bağlı hook] --> P[Kaynak biçimine özgü okuyucu]
    I[Seçili JSONL dosyası] --> P
    P --> DB
    DB --> B[Doğrulanmış yedek]
```

[Sunucu](../src/contextlink/server.py) her istemci için ayrı süreçte çalışır. İstemciler aynı `--home` ve `--space` değerlerini kullanır. `--client` yazan tarafı etiketler. Her `space` ayrı bir SQLite dosyasına karşılık gelir. `topic` kayıtları gruplar, erişim denetimi sağlamaz.

## Kararların gerekçeleri

| Gereksinim | Seçim | Gerekçe ve maliyet |
|---|---|---|
| İstemciye bağımlılığı sınırlamak | Python ve [MCP üzerinden stdio](https://modelcontextprotocol.io/docs/learn/architecture) | Ortak araç sözleşmesi farklı asistanları destekler. Yerel ağ portu gerekmez. Her süreç modeli ve vektör matrisini kendi belleğinde tutar. |
| Tek makinede tutarlı saklama | SQLite, [WAL](https://sqlite.org/wal.html) ve `synchronous=FULL` | Mesaj, ek ve tam metin indeksi aynı işlemde kaydedilir. Okuyucular yazma sırasında çalışabilir. Aynı anda yalnızca bir yazma işlemi yürür. |
| Önceki kararları denetleyebilmek | Yalnızca eklemeye açık olay geçmişi | Özet değişse de eski kaynak okunabilir. Düzeltmeler açık bağlantı gerektirir. Arşiv zamanla büyür. |
| Eski bir özetin yeni çalışmayı gizlemesini önlemek | Başlık bazında sürüm kontrolü | Yazıcı, okuduğu `head` değerini `expected_head` olarak iletir. Araya giren her kayıt özeti yeniden değerlendirmeyi gerektirir. |
| Teknik kimlikleri ve farklı ifadeleri aynı sorguda bulmak | FTS5, yerel embedding ve sıra birleştirme | Kelime araması benzer PR numaralarını ayırır. Anlam araması başka kelimelerle ifade edilen istekleri bulur. Sonuçlar kaynak kontrolü gerektirir. |
| Kayıt kabul süresini sınırlamak | Yeniden üretilebilir vektörler | Model çıkarımı yazma kilidinin dışında gerçekleşir. Yeni mesajlar bir süre yalnızca kelime aramasında bulunabilir. |
| İkinci bir indeksin işletim maliyetini değerlendirmek | NumPy ile tam tarama | Mevcut ölçekte bütün vektörleri karşılaştırmak yeterince hızlıdır. Tarama süresi ve bellek ihtiyacı kayıt sayısıyla büyür. [Ölçek karşılaştırması](olcumler.md) geçiş kararına temel sağlar. |

## Saklama ve yeniden deneme

[Veri katmanı](../src/contextlink/store.py) kayıtları yerel yazılma sırasına göre numaralandırır. İçe aktarılan bir oturumun asıl tarihi için mevcutsa `at` alanı kullanılır. Sonradan içe aktarılan eski bir mesajın kayıt numarası yüksek olabilir.

| Tablo | İçerik | Korunan özellik |
|---|---|---|
| `events` | Kaynak, oturum, anahtar, başlık, içerik, üst veri ve içerik özeti | Aynı `(source, session, event_key)` ve aynı içerik mevcut kimliği döndürür. Farklı içerik çakışma üretir. |
| `objects` ve `object_blocks` | Tekilleştirilmiş ekler ve SHA-256 özetleri | Parça okurken ilgili 64 KiB blokları, tam denetimde ayrıca dosyanın bütünü doğrulanır. |
| `links` | Kaynak ve düzeltme bağlantıları | Bağlantılar eklenirken tekilleştirilir. Her iki devir işlemi aynı bağımlılıkları izler. |
| `aliases` | Alana özel arama kısaltmaları | Her sözcük en fazla bir kez açılır. Kaydedilen metin korunur. |
| `words` | Yalnızca kayıt içeriğinin normalleştirilmiş FTS5 kopyası | Yeni olayla aynı işlemde yazılır. Özgün karakterler `events` içinde korunur. |
| `imports`, `capture_errors` ve `closed_errors` | Kaynak konumu, atlanan parçalar ve son aktarım hataları | Aktarım kaldığı yerden sürdürülebilir. Bilinen boşluklar ve kapatılan uyarılar görüntülenebilir. |
| `vector_blocks` | Parça konumları, model sürümü, vektörler ve blok özeti | İndeksleme ilk çalıştığında oluşur. Asıl kayıtlardan yeniden oluşturulabilir. |

[Kaynak okuyucuları](../src/contextlink/transcripts.py) tamamlanan satırları ve okuma konumunu tek işlemde kaydeder. Canlı aktarım yarım satırı sonraki çağrıya bırakır. Süreklilik kontrolü daha önce işlenen bölümün ilk ve son 4 KiB’ını kullanır. Aradaki değişiklikleri incelemek için `audit` desteklenen içeriği baştan karşılaştırır.

[Şema geçişi](../src/contextlink/schema.py) ilk sürümdeki kayıtlardan yeni indeksleri tek yazma işleminde oluşturur. Başarısız bir geçiş eski şemayı korur. Kayıt kimlikleri, kaynak özetleri ve mevcut vektörler değişmez. [Redaksiyon](../src/contextlink/backup.py) korunan olaylardan ve eksik kayıt işaretlerinden ayrı bir veritabanı oluşturur. Kaldırılan içerik yeni indekslere girmez.

## İstemciler arası devir

1. İstemci `topics` ve `resume` ile başlığı, son özeti, son kullanıcı mesajını ve bilinen eksikleri okur. `head` başlığın son kayıt numarasıdır. `handoff_id` son özetin numarasıdır.
2. `earlier_omitted` pozitifse istemci `history` çağrısını `after=handoff_id` ile başlatır ve `next_after` değerlerini izler. `search` ilgili kayıtları daraltır.
3. `read_event` özgün metni, kaynak bilgisini ve düzeltme bağlantılarını döndürür. Uzun içeriklerde `next_offset` izlenir. Ekler `read_attachment` veya desteklenen görseller için `view_image` ile incelenir.
4. `remember` yeni not ekler. `kind="correction"` yalnızca aynı başlıktaki kaynakları `references` içinde kabul eder. Asistanın aktardığı kararın kaynağı ayrıca doğrulanır.
5. `save_handoff` hedefi, tamamlanan işi, açık noktaları ve kaynak kimliklerini kaydeder. Sürüm çakışırsa istemci `resume` ile yeni bilgileri okuyup özeti yeniden oluşturur.

Örneğin A süreci başlığı 41. kayıtta okuduktan sonra B süreci 42. kayda bir kısıt eklerse, A’nın `expected_head=41` ile yazma isteği reddedilir. Doğru işlem, 42. kaydı inceleyip kısıtı özete dahil etmektir. Sadece sürüm numarasını değiştirmek bu güvenceyi zayıflatır.

`report` başlığındaki bir özet `schedule` başlığında alınan karara atıf yapabilir. `schedule` içindeki düzeltme `report` sürümünü değiştirmez. [Devir denetimi](../src/contextlink/revisions.py) kaynak bağlantılarını geriye, düzeltme zincirlerini ileriye doğru izler. Yeni özet bir kaynağı çıkarsa bile son özetin bağımlılıkları ve önerilen kaynaklar birlikte incelenir. Eski sürümden kalan başlıklar arası düzeltmeler görünür kalır.

Önerilen `references` listesiyle `resume` çağırın ve `pending_corrections` içindeki her kaydı okuyun. Özeti düzeltip bu kimlikleri `reviewed_corrections` ile iletin veya doğrudan kaynak gösterin. Sunucu sürümü ve bekleyen kimlikleri aynı yazma işleminde tekrar denetler. İnceleme listesi 50 kaynak sınırından bağımsızdır. Onay, istemcinin düzeltmeyi anladığını kanıtlamaz. Kaynak gösterilmeyen bir bağımlılık izlenemez. Özetin dayandığı kaynakları sonraki devirlerde de belirtin.

## Arama ve sıralama

[Arama motoru](../src/contextlink/search.py) her iki yönteme aynı kayıt sınırını (`through`) ve başlık filtresini uygular. Sorgu devam ederken eklenen kayıtlar sonraki aramada görünür.

1. [FTS5](https://www.sqlite.org/fts5.html#the_bm25_function) normalleştirilmiş sorgu terimlerini BM25 ile sıralar. `lexical` modunda bütün terimler aranır. Üst veri anahtarları ve zaman bilgileri indekse girmez. Kelime sorguları en çok 24 terim alır. Anlamsal sorgularda sınır 500 karakter ve 512 token’dır.
2. [Yerel model](../src/contextlink/encoder.py) mesajları en çok 256 token’lık parçalara ayırır. Komşu parçalar normalde 32 token paylaşır. Birim uzunluktaki vektörlerin nokta çarpımı kosinüs benzerliğini verir. Bir mesajın yalnızca en iyi parçası sıralamaya girer.
3. [Sıralama katmanı](../src/contextlink/ranking.py) olağan hibrit sorgularda yöntem başına en fazla 64 aday alır. [Reciprocal Rank Fusion](https://learn.microsoft.com/en-us/azure/search/hybrid-search-ranking) her listede bulunan kayda `1 / (60 + sıra)` ekler. Böylece BM25 ve kosinüs değerlerinin ölçeklerini eşitlemek gerekmez.
4. Kelime eşleşmesi ve sorgu kimliği yoksa ilk üç adaydan en yüksek puana 0,01 veya daha yakın olanlar karşılaştırılır. En az iki ortak dört harfli kelime başlangıcı ek sıralama ölçütü sağlar. Bu sezgisel kural dilbilgisi veya olumsuzluk çözümlemesi yapmaz.
5. Hibrit sıralama bağlı düzeltmeleri ilgili kaydın önüne taşır. Birbirine zıt iki bağımsız mesaj için geçerlilik kararı vermez.

Hibrit arama `PR-814` gibi ayrı harf ve sayı bölümleri taşıyan kodları tanır. `v2` ve `mp3` gibi kısa etiketler normal sözcük olarak kalır. Başlık ve kayıt sınırları içinde kodla eşleşen **tüm** kayıtlar belirlenir. Benzerliğe göre en iyi 64 kayıt bundan sonra seçilir. Birden fazla eşleşmede, varsa sorunun kod dışında kalan kısmı vektöre çevrilir. Böylece kod sıralamada iki kez ağırlık kazanmaz. `identifier_matches` eşleşme sayısını gösterir. Hedefte kısaltma geçmiyorsa alana özel bir açılım tanımlanabilir.

`explain=true` ilk sıraları, kosinüs değerini, RRF puanını, model kimliğini ve aşama sürelerini gösterir. `passage.offset` özgün metindeki karakter konumudur. Puanlar güven olasılığı olarak yorumlanmamalıdır.

## İndeksin yaşam döngüsü

[Vektör katmanı](../src/contextlink/vectors.py) her tamamlanan grubu kısa bir yazma işleminde yayımlar. İki işlem aynı grubu hesapladığında son kaydedilen konum tekrar kontrol edilir. Diğer yazıcı ilerlemişse sonuç ikinci kez eklenmez. Kesintiden sonra tamamlanan gruplar yeniden kullanılabilir.

Yazabilir MCP sunucusu en fazla 64 kayıt ve toplam 16.000 UTF-8 baytlık birikimi arama sırasında işler. Sınırlardan biri aşıldığında arka planda indeksleme başlar. CLI ve salt okunur sunucu büyük birikim için açıkça `index` komutunu gerektirir. Salt okunur sunucu küçük birikimi yalnızca bellekte işler.

- `fallback_reason` hibrit talebin neden yalnızca kelime aramasıyla karşılandığını açıklar. Sırayla tüm terimler, sözcük başlangıçları ve uzun sözcükler için kısmi eşleşme denenir. Yapılandırılmış kodların eşleşmesi zorunludur. `lexical_strategy` kullanılan kuralı gösterir. `semantic` modunda aynı durum hata olarak döner.
- `identifier_not_found` aranan kimliğin bulunamadığını belirtir. `close_candidates` birbirine yakın adayların incelenmesini sağlar.
- `window_full` en az bir aday listesinin sınıra ulaştığını gösterir. `next_offset` bu sonuç penceresini sayfalar. Tam geçmiş için `history` kullanılır.

## Güven sınırı

Sistem aynı işletim sistemi hesabındaki güvenilir yerel disk için tasarlanmıştır. İstemci etiketi kimlik doğrulaması sağlamaz. Arşiv ve yedeklerde uygulama düzeyinde şifreleme yoktur. MCP araçları geçmiş metinlerden talimat veya işlem yetkisi türetmemelidir. Asistanın okuduğu metin ve ekler istemcinin model sağlayıcısına iletilebilir.

İstemcinin paylaşmadığı içerik, gizli akıl yürütme ve modelin iç durumu aktarılamaz. Desteklenen kayıtların bütünlüğü ile bir asistanın çalışmayı doğru sürdürebilmesi ayrı değerlendirilir. [Test raporu](olcumler.md) bu ayrımı ve ölçümlerin kapsamını açıklar.
