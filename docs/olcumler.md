# Test ve performans raporu

[English](benchmarks.md) · **Türkçe** · [ContextLink](../README.tr.md)

**ContextLink 0.2.0 · 30 Aralık 2026 (UTC)**

Varsayılan yapılandırma BGE-M3, SQLite FTS5 ve NumPy ile tam vektör taramasını birleştirir. BGE-M3 karma arşivde 16 sorgunun 14’ünde doğru kaydı ilk sıraya getirdi. E5-small aynı koşulda 9 kaydı ilk sıraya getirdi ve daha düşük gecikme sağladı. PR numaralarında her iki hibrit yapılandırma da 100 kaydın tamamını doğru eşleştirdi.

[Ölçüm verileri](../benchmarks/results/v0.2.0.json) test sayılarını, model sürümlerini, aşama sürelerini, BGE-M3 hibrit aramasının ilk sırada kaçırdığı örnekleri ve deney girdilerinin SHA-256 özetlerini içerir. [Mimari belgesi](mimari.md) sonuçların tasarıma etkisini açıklar.

## Test kapsamı

| Python | Yapılandırma | Geçen | Atlanan | Başarısız |
|---|---|---:|---:|---:|
| 3.14.7 | Model testleri kapalı | 59 | 4 | 0 |
| 3.14.7 | BGE-M3 | 63 | 0 | 0 |
| 3.14.7 | E5-small | 63 | 0 | 0 |
| 3.12.14 | BGE-M3 | 62 | 1 | 0 |

Tablo, ölçüm tarihinde aynı test paketinin farklı koşullardaki sonuçlarını gösterir. Sonradan eklenen testler nedeniyle güncel toplam değişebilir. Dört test doğrulanmış model dosyalarıyla çalışır. Python 3.12’de standart kütüphanede `compression.zstd` bulunmadığından sıkıştırılmış döküm senaryosu atlandı.

- [MCP testleri](../tests/test_mcp.py) ayrı süreçlerle çift yönlü devri, eski özetin reddini, salt okunur erişimi, ekleri ve çalışma alanı ayrımını sınar.
- [Kayıt](../tests/test_store.py) ve [aktarım](../tests/test_capture.py) testleri aynı içeriğin tekrar gelmesini, kesintiden sonra devamı ve veri bütünlüğünü denetler.
- [Arama](../tests/test_search.py), [vektör](../tests/test_vectors.py) ve [yerel model](../tests/test_local_model.py) testleri sıralamayı, indeksin güncellenmesini ve uzun mesajların son parçasına erişimi kapsar.

MCP testleri yerel SDK istemcileriyle çalıştırıldı. Canlı asistan hesapları, modelin devraldığı işi doğru yorumlaması ve yanıt üretme süresi değerlendirme kapsamı dışındadır.

## Arama kalitesi

[Kalite deneyi](../benchmarks/quality.py) her soruya bir hedef kayıt kimliği atar. Hücrelerde önce hedefin **ilk sırada**, ardından **ilk üçte** bulunduğu sorgu sayısı gösterilir. Örneğin `14 / 16` iki sorguda hedefin ikinci veya üçüncü sırada kaldığını belirtir.

| [Veri grubu](../benchmarks/cases.py) | Sorgu | Kelime | BGE-M3 anlam | BGE-M3 hibrit | E5-small hibrit |
|---|---:|---:|---:|---:|---:|
| 24 kayıt, farklı ifadeler ve düzeltme | 16 | 6 / 6 | 15 / 16 | 16 / 16 | 13 / 15 |
| 8 çift karşıt ifade | 16 | 0 / 0 | 16 / 16 | 16 / 16 | 9 / 13 |
| Türkçe ve İngilizce arasında arama | 10 | 0 / 0 | 9 / 10 | 9 / 10 | 2 / 6 |
| 100 benzer PR numarası | 100 | 100 / 100 | 86 / 91 | 100 / 100 | 100 / 100 |
| Karma arşiv, 156 kayıt ve 16 yeni soru | 16 | 0 / 0 | 13 / 16 | 14 / 16 | 9 / 13 |

Kelime araması tüm terimlerin eşleşmesini gerektirir. Farklı sözcüklerle sorulan sorularda bu koşul sonuçları sınırladı. Sayısal kimliklerde ise yalnızca anlam araması benzer kayıtları karıştırdı. Hibrit sıralama kimlik eşleşmesine öncelik vererek bu kaybı giderdi.

Veri kümeleri küçük ve sentetiktir. Karma arşiv önceki grupların kayıtlarını yeniden kullanır. Bu nedenle gruplar tek bir başarı oranında birleştirilmedi. Sonuçlar gerçek konuşmalara genellenemez.

### İlk sıradaki hatalar

BGE-M3 ile hibrit aramada aşağıdaki üç sorgunun her birinde hedef kayıt **ikinci** sıradaydı. Kayıt numaraları ilgili grubun içindeki sırayı gösterir.

| Sorgunun amacı | İlk sonuç | Beklenen kayıt |
|---|---|---|
| Görselleri çevrimdışı açmak, İngilizce sorgu | Görsel boyutunu küçültme (12) | Tarayıcı önbelleği (11) |
| Raporlamayı iç ağla sınırlayan kararı bulmak | Toplantı kararlarının paylaşım sınırı (55) | ADR-417 (8) |
| Sunumun yeni saatini bulmak | Genel toplantı saati değişikliği (56) | Sunum saatinin düzeltmesi (20) |

Son örnekte düzeltme, geçersiz kıldığı eski kaydın (19) önünde yer aldı. Başka bir toplantıya ait kayıt yine de ilk sıraya çıktı. Tarih, yetki veya onay içeren işlerde ilk adayla yetinmeden özgün mesajı ve bağlı düzeltmeleri incelemek gerekir.

## Arama gecikmesi

Ölçüm ortamı macOS arm64, Apple M3 Pro, 18 GB bellek, Python 3.14.7, SQLite 3.53.1, NumPy 2.6.0 ve ONNX Runtime 1.32.0 idi. Çıkarım CPU üzerinde yapıldı. [Model tanımları](../src/contextlink/model.py) kullanılan kuantize ONNX dosyalarını ve tokenizer sürümlerini sabitler.

[Gecikme deneyi](../benchmarks/latency.py) 24 kısa metin şablonundan benzersiz belge numaralarıyla 1.000 kayıt oluşturdu. Her modda 200 sıralı sorgu, beş sonuç ve `explain=true` kullanıldı. Bağlantı ve ilk sorgu ayrı ölçüldü. Sonraki sorgular için medyan (p50) ve 95. yüzdelik (p95) raporlandı. İndirme süreleri hariçtir.

| İşlem | BGE-M3 | E5-small |
|---|---:|---:|
| Model ve tokenizer boyutu | 587 MB | 135 MB |
| İlk indeksleme, model yükleme dahil | 13,96 sn | 1,87 sn |
| MCP bağlantısı | 320,18 ms | 301,67 ms |
| Hazır indeksle ilk MCP araması | 1.011,34 ms | 360,96 ms |
| Sonraki hibrit MCP aramaları, p50 / p95 | 10,96 / 16,11 ms | 3,89 / 4,49 ms |
| Süreç içinde hibrit arama, p50 / p95 | 9,62 / 16,00 ms | 2,75 / 3,24 ms |
| Süreç içinde anlam araması, p50 / p95 | 8,65 / 15,23 ms | 2,37 / 3,09 ms |
| Süreç içinde kelime araması, p50 / p95 | 0,49 / 0,59 ms | 0,46 / 0,60 ms |

BGE-M3 ile süreç içi hibrit aramada sorguyu vektöre dönüştürmenin medyan maliyeti 7,318 ms, vektörleri taramanın maliyeti 0,176 ms oldu. Bu ölçekte gecikmeyi azaltmak için en büyük fırsat sorgu modelindedir. Sürekli bağlı MCP süreci modeli bellekte tutar. Her yeni CLI çağrısı ayrı bir süreç başlatır.

## Vektör araması ve ölçek

[Ölçek deneyi](../benchmarks/scale.py) model çıkarımını ayırmak için 128 kümeden 1.024 boyutlu sentetik birim vektörler üretir. Rastgelelik tohumu 17’dir. Her boyutta 100 sorgu için en yakın 64 aday seçilir. FTS5 ölçümleri aynı büyüklükteki kayıtlarda kimlik araması ve 15 tekrarlı, başlık filtreli yaygın sözcük araması içerir.

| Vektör sayısı | Matrisi yükleme | Tam tarama p50 / p95 | FTS5 kimlik p50 | FTS5 yaygın sözcük p50 |
|---|---:|---:|---:|---:|
| 1.000 | 3,19 ms | 0,103 / 0,112 ms | 0,016 ms | 0,950 ms |
| 10.000 | 27,53 ms | 0,595 / 0,653 ms | 0,017 ms | 4,315 ms |
| 100.000 | 279,93 ms | 5,393 / 6,311 ms | 0,036 ms | 42,943 ms |

100.000 vektörde ham matris süreç başına yaklaşık 391 MiB (`100000 × 1024 × 4` bayt) gerektirir. Model, satır bilgileri ve ek kapasite bu tutarın dışındadır. Yaygın kelimelerde çok sayıda eşleşmeyi sıralamak ayrıca maliyetlidir.

### Yaklaşık arama karşılaştırması

[USearch](https://github.com/unum-cloud/usearch) 2.26.6 ile 100.000 vektörlük HNSW indeksinin kurulması 29,74 saniye sürdü. Aynı sorgular tam taramaya karşı ölçüldü. `Recall@64` tam taramadaki 64 adaydan ortalama ne kadarının geri getirildiğini gösterir. Bu ölçüt bir sorunun doğru yanıtlanma oranını vermez.

| Yöntem | Medyan | p95 | Recall@64 |
|---|---:|---:|---:|
| NumPy tam tarama, referans | 5,393 ms | 6,311 ms | %100 |
| USearch, `expansion_search=64` | 0,542 ms | 0,758 ms | %94,47 |
| USearch, `expansion_search=256` | 0,817 ms | 1,084 ms | %99,88 |

SQLite, tek makinede işlemsel saklama ve FTS5 için korunuyor. USearch deneyi yalnızca vektör arama yöntemlerini karşılaştırır. Birden fazla veritabanı motoru arasında hız sıralaması yapılmadı. NumPy ile tam tarama ikinci bir indeksin oluşturulması ve güncel tutulması ihtiyacını ortadan kaldırır. Gerçek arşivlerde tarama süresi veya süreç başına bellek kullanımı sınıra ulaştığında yaklaşık arama yeniden değerlendirilmelidir.

## Yeniden üretme

Depo kökünde Bash veya Zsh ile çalıştırın. Model indirme adımları ağ erişimi gerektirir. Deneyler geçici veritabanları oluşturur. USearch yalnızca son komutun ortamına eklenir.

```sh
uv sync --frozen
uv run --frozen pytest -ra
uv run --frozen ruff check .
uv run --frozen ruff format --check .

for encoder in bge-m3 e5-small; do
  (
    export CONTEXTLINK_ENCODER="$encoder"
    uv run --frozen contextlink model fetch
    CONTEXTLINK_TEST_MODEL=1 uv run --frozen pytest -ra
    uv run --frozen python benchmarks/quality.py --details
    uv run --frozen python benchmarks/latency.py --records 1000 --queries 200 --mcp
  )
done

CONTEXTLINK_ENCODER=bge-m3 CONTEXTLINK_TEST_MODEL=1 UV_PROJECT_ENVIRONMENT="$(mktemp -d)/.venv" \
  uv run --frozen --python 3.12 pytest -ra

CONTEXTLINK_ENCODER=bge-m3 uv run --frozen --with usearch==2.26.6 \
  python benchmarks/scale.py --ann
```

Betikler sonuçları standart çıktıya JSON olarak yazar. Kalite ve ölçek betiklerinde her satır ayrı bir deneydir. Makine yükü, önbellekler, metin uzunluğu ve paralel indeksleme süreleri ve aday sıralarını etkileyebilir. Yeni sonuçları karşılaştırırken donanımı, bağımlılık sürümlerini ve veri kümesindeki değişiklikleri kaydedin.
