# Kurulum ve işletim

[English](setup.md) · **Türkçe** · [ContextLink](../README.tr.md)

## Gereksinimler

Proje [uv](https://docs.astral.sh/uv/) ile yönetilir. Önerilen sürüm Python 3.14’tür. Python 3.12 ve 3.13 düz JSONL dosyalarını destekler. Sıkıştırılmış `.jsonl.zst` aktarımı Python 3.14 veya üzerini gerektirir. SQLite derlemesinde FTS5 etkin olmalıdır. Aşağıdaki komutlar depo kökünde, Bash veya Zsh ile çalıştırılır.

```sh
uv sync --frozen
uv run --frozen contextlink --help
uv run --frozen pytest tests/test_mcp.py::test_two_way_handoff
```

Son komut, geçici bir veritabanını kullanan iki bağımsız MCP sürecinde devir ve sürüm çakışmasını sınar. Model ağırlığı, asistan hesabı veya istemci ayarı gerektirmez.

## Yerel yapılandırma

| Seçenek | Ortam değişkeni | Varsayılan veya kapsam |
|---|---|---|
| `--home` | `CONTEXTLINK_HOME` | `~/.contextlink` altında çalışma alanları |
| `--space` | — | `model`, `spaces` ve `--version` gibi genel seçenekler dışında zorunlu alan adı |
| `--encoder` | `CONTEXTLINK_ENCODER` | `bge-m3` veya daha düşük bellek ihtiyacı için `e5-small` |
| `--model-dir` | `CONTEXTLINK_MODEL_DIR` | `~/.cache/contextlink/` altında modele ve sürüme özel dizin |
| `--client` | — | MCP yazma işlemlerinde kaynak etiketi. Bağlantı ve aktarım komutlarında `codex` veya `claude` |

Aynı projeye bağlanan istemcilerde `--home`, `--space` ve `--encoder` eşleşmelidir. Alan adı 1–63 karakter uzunluğunda olmalı, küçük Latin harfi veya rakamla başlamalıdır. Devamında tire ve alt çizgi de kullanılabilir. Her alan `<space>.sqlite3` dosyasında tutulur. Canlı veritabanını yerel diskte saklayın. Ağ sürücüsü veya bulut eşitleme dizini kullanmayın.

## Sürüm yükseltme ve kayıtları inceleme

Önce eski sunucuları durdurun ve mevcut sürümle yedek alın. 0.3.0 alanı yazma yetkisiyle ilk açtığında şemayı tek işlemde 1’den 2’ye geçirir. Geçişi başlatıp doğrulamak için `uv run --frozen contextlink --space demo verify` çalıştırın. Tam metin indeksinin ve eklerin blok özetlerinin oluşturulması zaman alabilir. İstemcileri aynı sürümle yeniden başlatın. `--read-only` eski şemayı yükseltmeden reddeder. Geri dönüş için yükseltme öncesi yedeği eski sürümle yeni bir alana yükleyin.

Örnekteki numaraları kendi alanınızdaki kayıt numaralarıyla değiştirin. Geçmiş için `next_after`, uzun metin için `next_offset` değerini izleyin.

```sh
uv run --frozen contextlink spaces
uv run --frozen contextlink --space demo topics
uv run --frozen contextlink --space demo history --topic main --limit 10
uv run --frozen contextlink --space demo read-event 42 --offset 0
uv run --frozen contextlink --space demo resume --topic report --reference 42
```

Devirde kullanacağınız kaynakları MCP `resume` çağrısına `references` olarak ekleyin. Özete güvenmeden önce `pending_corrections` listesindeki her kaydı okuyun. Güncel metni, kaynakları, `reviewed_corrections` listesini ve `expected_head` değerini `save_handoff` ile gönderin. Yeni özette kullandığınız kaynakların bağlantılarını koruyun. Başlığın sürümü aynı kalsa bile başka bir başlıktaki düzeltme inceleme gerektirebilir.

## Arama modelini hazırlama

```sh
uv run --frozen contextlink model status
uv run --frozen contextlink model fetch
```

`model fetch` sabitlenmiş model sürümünü Hugging Face üzerinden indirir. Tokenizer ve ONNX dosyalarının boyutu ve SHA-256 özeti kontrol edilir. Mevcut bir dosya doğrulanamazsa komut dosyanın üzerine yazmaz. `model status` çıktısındaki yolu inceleyin ve gerekirse boş bir `--model-dir` seçin.

Arama kendiliğinden indirme başlatmaz. Model yoksa varsayılan hibrit arama `fallback_reason` alanıyla birlikte kelime sonuçlarını döndürür. Yalnızca anlam araması istenmişse komut hata verir.

Her MCP süreci modeli ihtiyaç duyduğunda yükler. Beş dakika işlem yapılmazsa modeli ve matrisi bellekten çıkarmak için `config` veya `serve` komutuna `--model-idle-seconds 300` ekleyin. Sonraki arama modeli yeniden yükler. Varsayılan `0` değeri modeli bellekte tutar.

## İstemci ayarlarını oluşturma

`PROJECT` hedef projenin kökünü göstermelidir. Aşağıdaki örnek mevcut dizini hedef alır. `config` yalnızca ayar parçalarını üretir. İstemcideki mevcut yapılandırmaları değiştirmez.

```sh
PROJECT="$PWD"
STAGE="$(mktemp -d)"
uv run --frozen contextlink --space demo config --client codex --project "$PROJECT" --out "$STAGE/codex"
uv run --frozen contextlink --space demo config --client claude --project "$PROJECT" --out "$STAGE/claude"
cat "$STAGE/codex/.codex/config.toml"
cat "$STAGE/claude/.mcp.json"
```

| İstemci | Birleştirilecek bölüm | Bağlantı kontrolü |
|---|---|---|
| [Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) | `.codex/config.toml` içinde `[mcp_servers.contextlink]` | `codex mcp get contextlink` |
| [Claude Code](https://code.claude.com/docs/en/mcp) | `.mcp.json` içinde `mcpServers.contextlink` | `claude mcp get contextlink` |

Sadece ilgili bölümü hedef projenin ayarlarıyla birleştirin. Komutlar Python çalıştırıcısının ve veri dizininin mutlak yolunu içerir. Sanal ortam taşınırsa yapılandırmayı yeniden üretin. İstemciye ait güven ve izin denetimlerini tamamladıktan sonra yeni bir oturumda `resume` çağrısını doğrulayın.

Yalnızca inceleme yapan istemciler için sunucu komutuna `--read-only` eklenebilir. Bu seçenek `remember` ve `save_handoff` araçlarını kaldırır. Ayrı çalışan kayıt hook’larının davranışını değiştirmez.

## Yalnızca açık istekle not ve özet kaydetme

Varsayılan sunucu talimatı, asistanın önemli bir ilerleme sonrasında devir özeti bırakmasını ister. Kaydın zamanını kendiniz belirlemek için iki istemcinin ayarlarını da `--manual-save` ile üretin.

```sh
uv run --frozen contextlink --space demo config --client codex --project . --manual-save
uv run --frozen contextlink --space demo config --client claude --project . --manual-save
```

`--out` verilmediğinde bu komutlar ayarları JSON olarak ekrana yazdırır. Bağlantıyı önceden kurduysanız not kaydedecek her istemcide ContextLink sunucusunun `args` dizisinin sonuna `"--manual-save"` ekleyin. Bu seçeneği doğrudan `serve` komutuna da verebilirsiniz. Sunucu `--manual-save` ile `--read-only` seçeneklerini birlikte kabul etmez.

Her iki istemcide yeni bir oturum açın ve aynı alanı kullandıklarını `resume` ile doğrulayın. Boş bir alanda `head=0` ve `handoff=null` normaldir.

| İstek | Beklenen işlem |
|---|---|
| “Şunu ContextLink’e not et. Rapor için onay bekliyoruz.” | `remember` belirtilen notu ekler. |
| “Burada duralım. ContextLink’e devret.” | Asistan `resume` ile sürümü kontrol eder, hedefi, ilerlemeyi, açık soruları ve sonraki adımı `save_handoff` ile kaydeder. |
| “ContextLink’ten devral. Son kararı ve açık soruyu özetle.” | İkinci istemci `resume` ile özeti alır ve gerektiğinde `read_event` ile kaynakları açar. |
| “ContextLink’te rapor onayını ara.” | `search` ilgili kayıtları bulur. Bulunan not kendi başına onay sayılmaz. |

`--manual-save` kayıt koşulunu MCP talimatlarında ve iki yazma aracının açıklamasında belirtir. Araçlar çağrılabilir kalır. Her yazmada insan onayı gerekiyorsa istemcide bu iki araç için izin denetimi yapılandırın. `config` bu seçenekle `--capture` kullanımını reddeder. Önceden kurulmuş kayıt hook’ları ayrıca kaldırılmalıdır.

## İsteğe bağlı konuşma kaydı

MCP bağlantısı tek başına konuşma dökümlerini arşivlemez. Otomatik kayıt etkinleştirildiğinde oturumun daha önce yazılmış satırları da içe alınabilir. Kapsamı önce hassas veri içermeyen bir projede doğrulayın.

Aşağıdaki komutlarda istemci ayarlarını oluştururken tanımladığınız `PROJECT` ve `STAGE` değişkenlerini kullanın.

```sh
uv run --frozen contextlink --space demo config --client codex --project "$PROJECT" --capture --out "$STAGE/codex-capture"
uv run --frozen contextlink --space demo config --client claude --project "$PROJECT" --capture --out "$STAGE/claude-capture"
```

1. [Codex hook ayarları](https://learn.chatgpt.com/docs/hooks) için `.codex/hooks.json`, [Claude Code hook ayarları](https://code.claude.com/docs/en/hooks) için `.claude/settings.local.json` dosyasını inceleyin. Mevcut hook listelerine ContextLink komutlarını bir kez ekleyin.
2. Üretilen şablon `SessionStart`, `UserPromptSubmit`, `Stop`, `Interrupt` ve `SessionEnd` olaylarını işler. Kayıt için istemcinin ilgili olayı ve yerel dökümü sağlaması gerekir.
3. `SessionStart` ve `UserPromptSubmit` olaylarında istemciye alan adı, son kayıt numarası ve uyarı sayısı iletilir. Örnek bir mesaj sonrasında `resume` ve `read_event` ile içeriğin ve kaynağın eşleştiğini doğrulayın.
4. Otomatik kaydı kapatmak için yalnızca ContextLink hook girişlerini kaldırın. Mevcut arşiv ve yedekler korunur.

Döküm kökleri Codex için `$CODEX_HOME/sessions`, Claude Code için `$CLAUDE_CONFIG_DIR/projects` dizinleridir. Varsayılan kökler `~/.codex` ve `~/.claude` olarak belirlenir. Döküm bulunamazsa istem veya son yanıt doğrulanmamış bir `prompt_snapshot` ya da `stop_snapshot` kaydı olarak görünebilir.

Yeni bir oturumu belirli bir başlığa yönlendirmek için `config --capture` seçeneklerine `--topic review` ekleyin. Varsayılan başlık `main`’dir. Oturum boyunca aynı başlık ve araç politikası kullanılır.

### Kayıt hatalarını giderme

Canlı aktarım yarım satırın tamamlanmasını bekler. Tamamlanmış bozuk satır veya proje dışındaki bir Claude Code kaydı için `gap` bırakıp sonraki satıra geçer. `resume.capture.missing_parts` değerini kontrol edin ve ilgili satırı yerelde inceleyin. Oturum veya istemci uyuşmazlığı ve dosyanın değişmesi aktarımı durdurur. Sorunu giderip tekrar deneyin. Biten bir oturum yeniden aktarılamıyorsa uyarıyı inceledikten sonra kapatın.

```sh
uv run --frozen contextlink --space demo capture-errors
uv run --frozen contextlink --space demo capture-errors --acknowledge --client codex --session session-1
```

Kapatılan uyarı yerel geçmişte görünür. Bu işlem eksik veriyi geri getirmez ve kayda geçmiş boşlukları gizlemez.

### Hassas verilerin korunması

`--include-tools` araç girdilerini ve çıktılarını da saklar. Bunlar kimlik bilgileri veya müşteri verileri içerebilir. Kullanıcı mesajları ve ekler otomatik olarak anonimleştirilmez. Aynı oturumun kayıt kapsamını aktarım ortasında değiştirmeyin.

Hassas bir kaydı yanlışlıkla arşivlediyseniz ayrı bir alan oluşturun. Örnek numaraların yerine ilgili kayıtları yazın.

```sh
uv run --frozen contextlink --space demo redact --event 42 --event 51 --to demo-clean
uv run --frozen contextlink --space demo-clean verify
```

`redact` kayıt numaralarını, başlıkları, zamanları ve aktarım konumlarını korur. Seçili kayıtları, aynı kaynak satırının diğer parçalarını, ortak ekleri ve bağlantılı bağımlı kayıtları işaretleyerek içeriklerini kaldırır. Arama kısaltmalarını ve vektör önbelleğini kopyalamaz. `redacted_ids` listesini ve ayrıca kopyalanmış metinleri inceleyin. Bağlantısız kopyalar, özgün dökümler, kaynak alan ve eski yedekler veriyi içermeye devam edebilir. Açığa çıkan erişim bilgilerini yenileyin. İnceleme sonrası iki istemciyi de yeni alana yönlendirin.

## İçe aktarma ve denetim

Aşağıdaki işlemler örnek dosya yollarıyla gösterilmiştir. `import` yalnızca açıkça seçilen dosyayı okur. Tekrar denemelerde aynı istemci, oturum kimliği ve araç politikasını kullanın.

```sh
uv run --frozen contextlink --space demo import --client codex --session session-1 /path/to/rollout.jsonl
uv run --frozen contextlink --space demo import --client claude --session session-2 /path/to/session.jsonl
uv run --frozen contextlink --space demo audit --client codex --session session-1 /path/to/rollout.jsonl
uv run --frozen contextlink --space demo audit --client claude --session session-2 /path/to/session.jsonl
uv run --frozen contextlink --space demo attach --key attachment-1 /path/to/report.pdf
```

`audit` kaynak dosyayı kayıtlı aktarım ayarlarıyla yeniden okur. Desteklenen içeriği, sıralamayı, ekleri ve üst veriyi karşılaştırır. İlk uyuşmazlıkta satır numarasını bildirir. Kaynak dosya kısalmış veya yeniden yazılmışsa eski kaydı koruyarak farklı bir oturum kimliği kullanın.

100.000 karakteri aşan metinler `text_offset` ve `original_length` bilgileriyle karakter sınırlarında bölünür. Elle içe aktarmada geçersiz JSON veya 48 MiB’ı aşan bir satır işlemi geri alır. Canlı aktarım aynı satırı eksik işaretler ve `audit` için satırın özetini saklar.

Ek başına üst sınır 32 MiB’tır. `view_image` en fazla 4 MiB büyüklüğünde PNG, JPEG, GIF ve WebP içeriklerini gösterir. `read_attachment` ve CLI’daki `read-attachment SHA256 --offset 0 --limit 262144` bayt konumlarıyla sayfalama yapar. Her çağrı okuduğu 64 KiB’lık blokları doğrular. Her parçanın Base64 içeriğini ayrı çözerek baytları sırasıyla birleştirin. Harici bağlantılar otomatik açılmaz. Özgün dosya sonradan sağlanırsa `attach` ile arşivlenebilir ve ilgili `gap` kaydına bir düzeltme bağlanabilir.

## İndeks yönetimi

Aşağıdaki komutlar daha önce oluşturulmuş bir `demo` alanı gerektirir.

```sh
uv run --frozen contextlink --space demo index --status
uv run --frozen contextlink --space demo index
uv run --frozen contextlink --space demo search "Raporlama servisine erişim" --limit 3 --explain
uv run --frozen contextlink --space demo search "PR-814" --mode lexical
```

Büyük aktarımlardan sonra `index` çalıştırın. Tamamlanan gruplar atlanır. `pending_events` henüz indekslenmemiş kayıt sayısıdır. `rebuild_required` kayıtlı model veya parçalama sürümünün seçilen yapılandırmayla uyuşmadığını bildirir.

Bir alan tek modelin vektörlerini saklar. Daha hafif modele geçiş için aşağıdaki komutları çalıştırın. İki istemci için `config` üretirken de `--encoder e5-small` verin. Özel model dizini kullanılıyorsa her modele ayrı dizin atayın.

```sh
uv run --frozen contextlink --encoder e5-small model fetch
uv run --frozen contextlink --encoder e5-small --space demo index --rebuild
uv run --frozen contextlink --encoder e5-small --space demo index --status
```

`index --rebuild` yalnızca türetilmiş vektörleri yeniler. Konuşmalar, ekler ve kayıt kimlikleri korunur. [Mimari belgesi](mimari.md) sıralama ve arka plan işlemlerini, [test raporu](olcumler.md) model seçiminin etkisini açıklar.

### Alana özel kısaltmalar

```sh
uv run --frozen contextlink --space demo alias set SLO "service level objective"
uv run --frozen contextlink --space demo alias list
uv run --frozen contextlink --space demo search "SLO" --explain
uv run --frozen contextlink --space demo alias remove SLO
```

Hibrit ve anlamsal aramada kısaltma tam sözcük olarak eşleşir ve bir kez açılır. Kısaltmanın kendisini aramak için `--mode lexical` kullanın. Hibrit arama kelime aramasına dönerse `lexical_strategy` hangi kuralın kullanıldığını gösterir. Kısmi eşleşmeleri özgün metinle karşılaştırın.

## Yedekleme ve geri yükleme

```sh
SNAPSHOT_DIR="$(mktemp -d)"
uv run --frozen contextlink --space demo verify
uv run --frozen contextlink --space demo backup "$SNAPSHOT_DIR/demo.sqlite3"
uv run --frozen contextlink --space demo-restored restore "$SNAPSHOT_DIR/demo.sqlite3"
uv run --frozen contextlink --space demo-restored verify
```

Bu örnek yedeği geçici bir dizine yazar. `restore` geri yüklenen `demo-restored` alanını yapılandırılmış veri dizininde oluşturur ve yeni bir alan adı gerektirir. Kalıcı yedekler için ayrı ve erişimi kısıtlanmış bir depolama konumu seçin. `backup`, [SQLite Online Backup API](https://www.sqlite.org/backup.html) ile tutarlı bir kopya oluşturur ve asıl kayıtları denetler. Açık veritabanının yalnızca ana dosyasını kopyalamak WAL dosyasındaki değişiklikleri dışarıda bırakabilir.

`verify` SQLite tutarlılığını, kayıt sırasını, içerik özetlerini, FTS metnini, ekleri ve mevcut vektör bloklarını doğrular. Eksiksiz arşiv gerekiyorsa `verify --strict` kullanın. Bilinen boşluklar, atlanan araç kayıtları, kaldırılan içerikler ve açık aktarım hataları bu denetimi başarısız kılar. Varsayılan araç politikası araç verilerini bilinçli olarak dışarıda bırakır.

`restore` salt okunur ortamdaki bağımsız bir yedeği kabul eder. SQLite yan dosyaları olan kaynakları reddeder. Disk hard link desteklemiyorsa kopyalama sırasında hedef dosya yalnızca mevcut değilse oluşturulur. Kopyalama yarıda kaldıysa kullanmadan önce hedefi doğrulayın. İstemcinin hiç sağlamadığı içeriği bu denetimle doğrulamak mümkün değildir.
