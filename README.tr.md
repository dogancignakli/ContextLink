# ContextLink

[English](README.md) · **Türkçe**

ContextLink, Codex ve Claude Code gibi MCP istemcileri arasında iş devrini sağlayan yerel bir Python sunucusudur. Bir asistanın bıraktığı özeti, dayandığı mesajları, ekleri ve sonradan gelen düzeltmeleri aynı çalışma alanında tutar.

Örneğin bir raporun yayın tarihi değiştiğinde yeni tarih önceki karara bağlanabilir. Çalışmayı devralan asistan iki kaydı da okuyabilir. Bu sırada başka bir istemci yeni bilgi eklerse eski sürüme dayanan özet reddedilir.

[Kurulum ve işletim](docs/kurulum.md) · [Mimari ve kararlar](docs/mimari.md) · [Test ve performans raporu](docs/olcumler.md) · [Değişiklikler](CHANGELOG.md) · [MIT lisansı](LICENSE)

## Hızlı başlangıç

[uv](https://docs.astral.sh/uv/), Python 3.14 ve FTS5 destekli SQLite ile depo kökünde çalıştırın.

```sh
uv sync --frozen
uv run --frozen pytest tests/test_mcp.py::test_two_way_handoff
```

Bu test geçici bir veritabanında iki bağımsız MCP süreci başlatır. Bir istemcinin kaydını diğerinden okur, eski sürümle yazma girişiminin reddedildiğini doğrular ve güncellenen özeti ilk istemciye geri taşır. Asistan hesabı veya model indirme gerektirmez.

## İstemcileri bağlama

Aşağıdaki komutlar mevcut proje için yapılandırma örneklerini ekrana yazar. [Kurulum kılavuzu](docs/kurulum.md) bu ayarların mevcut dosyalarla birleştirilmesini ve bağlantının doğrulanmasını açıklar.

```sh
uv run --frozen contextlink --space demo config --client codex --project .
uv run --frozen contextlink --space demo config --client claude --project .
```

Ayarları dosyaya yazmak için her komutta `--out` seçeneğiyle ayrı bir dizin belirtin. Dizinleri komut oluşturur. `[mcp_servers.contextlink]` bölümünü `.codex/config.toml` dosyasına, `mcpServers.contextlink` kaydını `.mcp.json` dosyasına ekleyin. İki istemcide de `--home`, `--space` ve `--encoder` değerleri aynı olmalıdır.

1. **Devralma.** `resume` son özeti, yeni kayıtları ve bilinen eksikleri getirir.
2. **Kaynağı inceleme.** `search` ve `history` ilgili kayıtları bulur. `read_event` özgün metni ve düzeltme bağlantılarını açar.
3. **Düzeltmeleri denetleme.** Kullanacağınız `references` listesiyle `resume` çağırın. Başka başlıklardan gelenler dahil `pending_corrections` içindeki tüm kayıtları okuyun.
4. **Devretme.** Not için `remember` kullanın. Özeti `save_handoff` ile kaydederken `expected_head`, kaynak kimlikleri ve `reviewed_corrections` listesini iletin.

İstemcilerin yalnızca açık isteğinizle yazması için iki yapılandırma komutuna da `--manual-save` ekleyin. MCP bağlantısı otomatik konuşma kaydını etkinleştirmez. Tam döküm için desteklenen bir dosyayı içe aktarın veya ilgili projede kayıt hook’larını ayrıca yapılandırın.

## Arama tasarımı

SQLite FTS5, `PR-814` gibi tam eşleşmeler için kullanılır. Yerel embedding modeli, farklı ifadelerle veya dillerde yazılmış benzer içerikleri bulur. Hibrit arama olağan sorgularda iki sıralamayı birleştirir. Yapılandırılmış kodlarda en iyi adayları seçmeden önce kodla eşleşen tüm kayıtları değerlendirir. Kısaltmalar için [alana özel açılım](docs/kurulum.md) tanımlayabilirsiniz. Model yoksa tam sözcük, sözcük başlangıcı veya kısmi eşleşme kullanır. Nedenini `fallback_reason` alanında bildirir.

```sh
uv run --frozen contextlink model fetch
uv run --frozen python benchmarks/quality.py --details
```

İlk komut varsayılan BGE-M3 modelini indirip doğrular. İkinci komut geçici verilerle üç arama yöntemini karşılaştırır.

| 0.3.0 sürümünde hibrit arama | BGE-M3 | E5-small |
|---|---:|---:|
| Karma arşivde hedef kaydın ilk sırada bulunması | 14/16 | 9/16 |
| Diller arası sorgularda hedefin ilk sırada bulunması | 9/10 | 2/10 |
| PR numarasına göre doğru ilk sonuç | 100/100 | 100/100 |
| 1.000 kayıtta hibrit MCP araması, medyan | 14,57 ms | 4,87 ms |

Sentetik deneylerde BGE-M3 karma arşivde ve diller arası sorgularda doğru kaydı daha sık ilk sıraya getirdi. E5-small daha hızlı sonuç döndürdü. Gecikme ölçümü model yüklendikten sonra her model için 200 sorguyu kapsar. Asistanın yanıt üretme süresi ölçüme dahil değildir. [Ölçüm verileri](benchmarks/results/v0.3.0.json) ilk çağrının maliyetini, hatalı eşleşmeleri ve deney ortamını gösterir.

## Sürüm yükseltme ve veri koruma

Mevcut alanları önce eski sürümle yedekleyin. Yazma yetkisiyle ilk açılışta şema yükseltilir. `uv run --frozen contextlink --space demo verify` çalıştırın ve iki istemciyi de güncel sürümle yeniden başlatın. Ayrıntılar [kurulum kılavuzunda](docs/kurulum.md) yer alır.

`redact --event ID --to YENI_ALAN` seçilen içeriği ayrı bir kopyadan çıkarır. Kaynak alan ve yedekler korunur. İstemcileri geçirmeden önce yeni kopyayı inceleyin.

Çalışma alanları varsayılan olarak `~/.contextlink` altında ayrı SQLite dosyalarında tutulur. Veritabanı ve yedekler uygulama düzeyinde şifrelenmez. İstemci, okuduğu içeriği model sağlayıcısına iletebilir. Kaynak uygulamanın sunmadığı veriler geri getirilemez. Geçmişte kaydedilmiş bir talimat tek başına işlem yetkisi vermez.

## Geliştirme

```sh
uv run --frozen pytest -ra
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen ty check src
uv build --wheel
```

Modeli indirdikten sonra entegrasyon testleri için `CONTEXTLINK_TEST_MODEL=1 uv run --frozen pytest` çalıştırın. [Katkı kılavuzu](AGENTS.md) modül sınırlarını, test düzenini ve değişiklik gönderme sürecini açıklar.
