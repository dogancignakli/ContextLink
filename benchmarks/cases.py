"""Synthetic Turkish and mixed-language retrieval cases. Expected ids are one-based."""

DOCUMENTS = [
    "Envanter sayımı sırasında depoya giren ürünler ayrı bir listede tutulacak.",
    "Sipariş kuyruğunda bekleme süresi ile çalışan tüketici sayısı birlikte izleniyor.",
    "Olay 34 incelemesinde geciken teslimatların nedeni hatalı bölge kodu olarak belirlendi.",
    "Olay 19 incelemesinde eksik stok bildirimi için yeniden deneme eklendi.",
    "KAPPA yük testi tamamlandı. İlk koşuda hedeflenen istek hacmine ulaşılamadı.",
    "LAMBDA toplu işlem zamanlayıcısı New York yerel saatine göre gece yarısında çalışır.",
    "Raporlama servisini Docker Compose ile dağıtacağız. Henüz onay yok.",
    "ADR-417: Raporlama servisi artık yalnızca yerel ağda çalışacak.",
    "ADR-471: Raporlama servisi dış ağdaki sunucuda da çalışabilir.",
    "PR-814 ödeme modülündeki yarım kalmış işlem düzeltildi.",
    "PR-841 ödeme modülünde yeni para birimi alanı açıldı.",
    "WAL dosyasını atlamamak için yedeği SQLite Online Backup API ile alıyoruz.",
    "Aynı anda iki asistan çalıştığında önceki sürüm yeni kararı silemesin diye sürüm kontrolü ekledik.",
    "PostgreSQL yerine SQLite seçildi. Ek servis kurmadan tek bilgisayarda çalışmak istiyoruz.",
    "E-posta taslağını müşteriye gönderme. Önce hukuk ekibinin cevabını bekle.",
    "E-posta taslağını müşteriye gönder. Metni onayladım.",
    "Arayüz rengini gece kullanımında göz yorulmasın diye koyu mavi seçtik.",
    "Afiş tasarımının ana rengi yeşil olacak. PDF çıktı hazırlanacak.",
    "Sunum salı günü saat 15.00'te Ankara ofisinde yapılacak.",
    "Son düzeltme: Sunumu perşembe günü 10.00'a aldık. Yer aynı.",
    "Yurt dışı uçuşunda iki parça kabin bagajı kabul edilmedi.",
    "Toplantıyı kaydetmek için herkesten izin iste.",
    "Ekran tasarımını sonraya bıraktık. Önce MCP protokolünü uçtan uca doğrulayacağız.",
    "Çevrimdışı erişim için raporları tek bir HTML dosyasında sakladık.",
]
QUERIES = [
    ("Olay 34", 3),
    ("KAPPA", 5),
    ("PR-814", 10),
    ("ADR-417", 8),
    ("Online Backup API", 12),
    ("E-posta taslağını müşteriye gönderme", 15),
    ("Gönderiler hangi sebeple zamanında varamamıştı?", 3),
    ("Başka bir model eski özetle kararımı ezmesin diye ne yaptık?", 13),
    ("Neden ayrı bir veritabanı sunucusu kurmuyoruz?", 14),
    ("İnternet olmadan raporları nasıl açabilirim?", 24),
    ("Görsel tarafı niye ertelemiştik?", 23),
    ("Hukukçular cevap vermeden mail atma demiştim", 15),
    ("Raporlama servisi ADR-417 kararı neydi?", 8),
    ("PR-841 ile ödeme tarafında ne değişti?", 11),
    ("KAPPA denemesi nasıl sonuçlandı?", 5),
    ("Sunum şimdi hangi gün?", 20),
]

CORRECTIONS = {20: [19]}

# Separate challenge set. Opposite statements deliberately have no correction edges.
PAIRS = [
    (
        "Yedekleri harici diske yazma. Önce şifreleme işleminin bitmesini bekle.",
        "Yedekleri harici diske yaz. Şifreleme tamamlandı.",
        "Disk kopyası için neden henüz beklemeliyiz?",
        "Kopyalama için şifrenin hazır olduğu kayıt",
    ),
    (
        "Do not publish the mobile app until legal approves the consent form.",
        "Legal approved the consent form. Publish the mobile app.",
        "Hukuk izni gelmeden uygulamayı mağazaya koyma talimatım",
        "Mobil uygulamayı yayımlama onayı geldi mi?",
    ),
    (
        "Müşteri verilerini dışarı aktarmak yasak. Kimlik alanları gizlenmeli.",
        "Müşteri verilerini dışarı aktarabilirsin. Kimlik alanları gizlendi.",
        "Dışa aktarmayı yasakladığımız not hangisiydi?",
        "İzin verilen anonim müşteri aktarımı",
    ),
    (
        "Atölye için tren bileti almadık. Katılımcı listesini kesinleştir.",
        "Atölye için tren bileti aldık. Bilet numaraları dosyada.",
        "Raylı ulaşım rezervasyonu henüz yapılmamıştı",
        "Yolculuk için bilet aldığımızı nerede söyledik?",
    ),
    (
        "Production release is blocked until the payment migration is complete.",
        "Payment migration is complete. The production release is unblocked.",
        "Ödeme geçişi canlıya çıkışı engelliyordu",
        "Ödeme geçişinden sonra engel kalktı",
    ),
    (
        "Sabah dağıtımını başlatma. Depo sorumlusu kalite kontrolünün bitmesini istedi.",
        "Sabah dağıtımını başlat. Depo sorumlusu kontrolün tamamlandığını bildirdi.",
        "Hangi kontrolden dolayı sevkiyat bekletiliyordu?",
        "Ürünleri dağıtıma çıkarmak için izin geldi mi?",
    ),
    (
        "Silinen raporları geri yüklemedik. Arşiv hasarlı.",
        "Silinen raporları geri yükledik. Arşiv onarıldı.",
        "Kırık yedek yüzünden belgeler hala kayıp",
        "Raporları kurtarabildiğimiz yazışma",
    ),
    (
        "Satıcı sözleşmesini imzalama. Fiyat teklifi geçersiz.",
        "Satıcı sözleşmesini imzala. Fiyat teklifini kabul ettik.",
        "Tedarikçiyle anlaşmayı onaylamadığımızı bul",
        "Tedarikçinin koşulları ne zaman kabul edildi?",
    ),
]
CHALLENGE_DOCUMENTS = [item for a, b, _, _ in PAIRS for item in (a, b)]
CHALLENGE_QUERIES = [
    (question, i + 1) for i, question in enumerate(q for _, _, x, y in PAIRS for q in (x, y))
]
SUBJECTS = [
    "Kayıt geçmişini denetle",
    "İçerik özetlerini karşılaştır",
    "Canlıya çıkmadan önce izin bekle",
    "Kullanıcı aramalarını raporla",
    "Erişim süresini uzat",
]
CODES = [
    f"PR-{n} {SUBJECTS[n % len(SUBJECTS)]}. Ödeme servisi güncellemesi." for n in range(1000, 1100)
]
CODE_QUERIES = [(f"PR-{n}", n - 999) for n in range(1000, 1100)]


CROSS_LANGUAGE_DOCUMENTS = [
    "Use the embedded database so the desktop app runs without a background service.",
    "Configure an offsite database replica in a second region.",
    "The dark color scheme reduces glare when reading at night.",
    "The printed brochure uses a pale orange cover and a green logo.",
    "Reserve an aisle seat for the outbound flight. Keep the hotel booking unchanged.",
    "We extended our stay at the hotel by two nights.",
    "Never copy credentials into shared meeting minutes.",
    "Our team rotates API secrets every month.",
    "Replace the printer cartridge before issuing the next batch of shipping labels.",
    "The labels are peeling off the packages because of the warehouse humidity.",
    "Görüntüleri çevrimdışı açabilmek için tarayıcı önbelleğine aldık.",
    "Yükleme süresini azaltmak için fotoğrafların boyutunu küçülttük.",
    "İki alıcının adları aynı olduğu için e-posta adreslerini karşılaştır.",
    "Kargoyu göndermeden önce teslimat adresini teyit et.",
    "Toplantıdaki kararları yalnızca katılımcılarla paylaş.",
    "Toplantıya katılamayanlar için saat değişti.",
]
CROSS_LANGUAGE_QUERIES = [
    ("Neden uygulama içinde çalışan bir veritabanı seçmiştik?", 1),
    ("Gece gözlerimiz yorulmasın diye hangi tasarım kararını aldık?", 3),
    ("Uçakta hangi koltuğu ayırtmam gerekiyordu?", 5),
    ("Ortak toplantı notlarına hangi bilgileri yazmamı yasaklamıştık?", 7),
    ("Yeni kargo etiketleri basılmadan önce hangi parçanın yenilenmesi gerekiyor?", 9),
    ("How did we make the images available with no internet connection?", 11),
    ("What made the photos load faster?", 12),
    ("How should I tell two people with the same name apart?", 13),
    ("What must be confirmed before shipping the parcel?", 14),
    ("Who can see the decisions made at the meeting?", 15),
]


# New questions after model selection. The whole space is searchable, with near duplicates.
POOLED_DOCUMENTS = DOCUMENTS + CHALLENGE_DOCUMENTS + CROSS_LANGUAGE_DOCUMENTS + CODES
POOLED_QUERIES = [
    ("Which decision restricted reporting to the internal network?", 8),
    ("Yazılım seçiminde sunucu gereksinimini ortadan kaldıran iki teknolojiyi saymıştık", 14),
    ("İlk KAPPA çalışmasında kapasite hedefine ulaşıldı mı?", 5),
    ("Bir sonraki sunumun yeni saati kaç?", 20),
    ("Which document format did we pick for offline reports?", 24),
    ("Is there an instruction to wait for legal before contacting the customer?", 15),
    ("Gece yarısını hangi şehre göre hesaplıyorduk?", 6),
    ("Was I allowed to take two bags as hand luggage?", 21),
    ("Göç çalışmaları bitmediği için üretime geçemediğimiz not nerede?", 33),
    ("Who put the morning deliveries on hold pending inspection?", 35),
    ("Müşteriye ait kayıtlar anonimleştirildikten sonra paylaşılabiliyordu", 30),
    ("Hangi koşul sözleşmeyi imzalamamızı engelliyordu?", 39),
    ("Why are the package stickers falling off in storage?", 50),
    ("What's the technique for offline access to the pictures in a web browser?", 51),
    ("Aynı ada sahip kişiler için hangi ikinci bilgiyi kontrol ediyoruz?", 53),
    ("PR-1041 üzerindeki isteği bul", 98),
]
