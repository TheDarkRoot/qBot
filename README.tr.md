<p align="center"><a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Banner.png" width="250"></a></p>
<h2 align="center"><b>qBot v2.47.0</b></h2>
<p align="center">
  <a href="https://github.com/TheDarkRoot/qBot/actions/workflows/tests.yml"><img src="https://github.com/TheDarkRoot/qBot/actions/workflows/tests.yml/badge.svg" alt="tests"></a>
  <a href="https://github.com/TheDarkRoot/qBot/releases/latest"><img src="https://img.shields.io/github/v/release/TheDarkRoot/qBot?label=release" alt="release"></a>
  <img src="https://img.shields.io/badge/python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue" alt="python">
  <img src="https://img.shields.io/badge/dependencies-0-brightgreen" alt="zero dependencies">
  <a href="LICENSE"><img src="https://img.shields.io/github/license/TheDarkRoot/qBot" alt="license"></a>
</p>
<h4 align="center">qBittorrent WebUI API v2 &amp; Entware için sıfır bağımlılıklı Telegram botu — yönlendiriciler, NAS ve Linux sunucuları için tasarlandı.</h4>
<p align="center">
  <a href="https://t.me/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Telegram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://instagram.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Instagram.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://twitter.com/TDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Twitter.png" width="30"></a>&nbsp;&nbsp;&nbsp;
  <a href="https://github.com/TheDarkRoot"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Github.png" width="30"></a>
</p>
<hr>
<p align="center"><a href="#aciklama">Açıklama</a> &bull; <a href="#ozellikler">Özellikler</a> &bull; <a href="#komutlar">Komutlar</a> &bull; <a href="#gereksinimler">Gereksinimler</a> &bull; <a href="#kurulum">Kurulum</a> &bull; <a href="#ilk-adimlar">İlk Adımlar</a> &bull; <a href="#guncelleme">Güncelleme</a> &bull; <a href="#istege-bagli-ozellikler">İsteğe Bağlı Özellikler</a> &bull; <a href="#sorun-giderme">Sorun Giderme</a> &bull; <a href="#guvenlik">Güvenlik</a> &bull; <a href="#kaldirma">Kaldırma</a> &bull; <a href="#gelistirme">Geliştirme</a> &bull; <a href="#ekran-goruntuleri">Ekran Görüntüleri</a></p>
<p align="center"><a href="README.md">English</a> &bull; <b>🌐 Türkçe</b></p>
<hr>

<a id="aciklama"></a>
# Açıklama

- **qBittorrent** (WebUI API v2) ile **Entware** için hafif, sıfır bağımlılıklı bir Telegram kontrol botu; **Keenetic (Entware)**, **OpenWrt** ve **Raspberry Pi** gibi belleği kısıtlı cihazlarda ve standart **Linux / Windows** sistemlerde 7/24 çalışmak için tasarlandı.
- Yalnızca **Python 3 standart kütüphanesiyle** yazıldı (hiç `pip` paketi yok): düşük RAM kullanımı, iş parçacığı güvenli arka plan görevleri, atomik kalıcılık, tek komutla özerk kurulum, canlı pano ve bot içi `/settings` — yani `config.json`'ı hiç elle düzenlemeniz gerekmez. **17 dilde** tamamen yerelleştirilmiştir (**dil başına 1.327 sohbet ve 1.602 Mini App metni**, dilin desteklediği yerlerde gerçek çoğul biçimleriyle).
- Torrent'in ötesinde: **Windows PC'lerinizi uyandırabilir, kapatabilir, uyutabilir ve yeniden başlatabilir** (zamanlamayla da), yönlendiricide **PIN korumalı bir kabuk** açabilir, Telegram'dan veya (KeenDNS üzerinden) parola korumalı bir web sayfasından **dosyalara göz atıp yönetebilir**, diskinizi koruyup doluluğunu önceden tahmin edebilir, disklerinizin **S.M.A.R.T.** sağlığını okuyabilir, internet bağlantınızı izleyebilir, istediğinizde ya da zamanlanmış **hız testi** çalıştırabilir, **biten dosyaları size gönderebilir**, kayıtlı aramalarınızın **yeni sürümlerini takip edebilir**, kendi **Prowlarr / Jackett**'inizde arama yapabilir, **Jellyfin / Emby / Plex**'e yeniden tarama yaptırabilir, önemli uyarıları **ntfy / Gotify**'a kopyalayabilir ve size **haftalık şifreli yedekler** gönderebilir. Ayrıca harici bir **heartbeat (nabız) monitörüne** rapor verir, elektrik kesintileri ve çökmelerden sağ çıkar ve kendini GitHub'dan güvenle, otomatik geri alma ile günceller.
- **v2.46 ile gelen yenilik: [Mini App](#mini-app).** Botun bütün yetenekleri Telegram'ın içinde bir uygulama olarak: canlı ana menü, torrentler, fotoğraf galerili dosyalar, disk sağlığı, terminal ve bütün ayarlar. Kendi cihazınızda çalışır ve siz açana kadar kapalıdır.
- **v2.47 ile gelen yenilik: [Telegram'dan kurulum](#kurulum).** `/kurulum` yazın; bot qBittorrent'i kurar, parolasını belirler, başlatır ve bağlanır.
- Bu yazılımın geliştiricisi: **[@TheDarkRoot](https://github.com/TheDarkRoot)**
- Resmî sosyal medya hesapları: [@Telegram](https://t.me/TheDarkRoot) &bull; [@Instagram](https://instagram.com/TheDarkRoot) &bull; [@Twitter](https://twitter.com/TDarkRoot) &bull; [@Github](https://github.com/TheDarkRoot)

> ***Uyarı: Bu proje yalnızca kişisel otomasyon ve uzak sunucu yönetimi amacıyla oluşturulmuştur. Projenin yazarı, hatalı yapılandırmadan kaynaklanan kötüye kullanım veya veri kaybından sorumlu değildir.***

<a id="ozellikler"></a>
# Özellikler

- [x] **Entware (Keenetic / MIPS / ARM)**, **OpenWrt**, **Linux (systemd)** ve **Windows** üzerinde çalışır; **qBittorrent v4.x ve v5.x** ile uyumludur (WebAPI sürümü otomatik algılanır).
- [x] Yerel yazımlarıyla **17 yerleşik dil**, kurulum sırasında algılanır ve `/lang` ile anında değiştirilebilir. **Herkes kendi dilini seçer**; mesajlar, bildirimler, sayılar, birimler ve Telegram `/` menüsü buna göre gelir:
  `🇹🇷 Türkçe` &bull; `🇬🇧 English` &bull; `🇩🇪 Deutsch` &bull; `🇫🇷 Français` &bull; `🇮🇹 Italiano` &bull; `🇪🇸 Español` &bull; `🇵🇹 Português` &bull; `🇮🇩 Bahasa Indonesia` &bull; `🇷🇺 Русский` &bull; `🇺🇦 Українська` &bull; `🇮🇷 فارسی` &bull; `🇸🇦 العربية` &bull; `🇨🇳 简体中文` &bull; `🇯🇵 日本語` &bull; `🇰🇷 한국어` &bull; `🇵🇱 Polski` &bull; `🇻🇳 Tiếng Việt`
- [x] **Üç rol:** yöneticiler (her şey), **operatörler** (tam torrent kontrolü; ayar ya da sistem erişimi yok) ve salt-okunur kullanıcılar. Kullanıcılar torrent'leri doğrudan ekler ya da **yöneticilerden onay ister**, **günlük torrent veya gigabayt sayısıyla** sınırlanabilir (herkes için ya da **kişi başına**), **kendi kategorisi ve klasörü** verilebilir ve **yalnızca kendi torrent'lerini görmekle** sınırlanabilir. Bot aracılığıyla torrent ekleyen kişiye torrent bittiğinde haber verilir (`/me`'den kapatılabilir) ve yeni kullanıcılar botu **Telegram uygulama dilinde** görür.
- [x] Yönlendiricinin saati UTC'de çalışsa bile, botun gösterdiği her zamanlama ve saat için **sizin saat diliminiz**.

<a id="mini-app"></a>
### 📱 Mini App (siz açana kadar kapalı)

| Özellik | Ne yapar |
|---|---|
| **Ana menü** | Grafikli canlı hızlar (canlı ya da 24 saat), torrentler, diskler, bellek ve sıcaklık, bilgisayarlar ve terminal. **Dikkat kartı** yalnızca ilgilenmeniz gereken bir şey olduğunda çıkar: hatalı torrent, dolan disk, bekleyen istek, güncelleme. Herkes kendi kartlarını sıralar ve gizler. |
| **Torrentler** | Filtreli, aramalı ve toplu işlemli liste; her torrentin dosyaları, izleyicileri, eşleri ve sınırları; dosya seçerek ekleme; arama motorları, RSS ve kategoriler. |
| **Dosyalar** | Kopyalama, taşıma, yeniden adlandırma, yükleme, çöp kutusu ve paylaşım bağlantıları. Küçük resimli **fotoğraf galerisi**, **tam ekran gösterici** (kaydırma, iki parmakla yakınlaştırma, çift dokunma), HEIC fotoğraflar, video ve müzik; diski neyin doldurduğunu istediğiniz sırayla gösteren **klasör boyutları**. |
| **Sistem** | S.M.A.R.T. ve testler, hız testi, trafik, servisler, paketler, günlükler ve güncellemeler; bellek ve sıcaklığın **24 saatlik grafiği**. |
| **Bilgisayar ve terminal** | Bilgisayarlarınızı açma, uyutma, yeniden başlatma ve kapatma, zamanlamayla da; hazır komutlarıyla PIN korumalı kabuk. |
| **Parmak izi** | Kritik işlemleri PIN yerine parmak izinizle ya da yüzünüzle onaylayın. PIN yedek olarak kalır, PIN değişince bütün parmak izleri kapanır. |
| **Bildirimden sayfaya** | Bildirimlerdeki **Uygulamada aç** düğmesi, bildirimin anlattığı torrenti ya da sayfayı açar. |
| **Her şeyi bulun** | Sayfa, ayar ve torrentler için tek arama kutusu. Tam ekran ve telefonun ana ekranına kısayol isteğe bağlıdır (Telegram 8.0+). |
| **Aynı kurallar** | Sohbetteki roller, PIN, limitler ve denetim günlüğü burada da geçerlidir. Operatörler ve salt-okunur kullanıcılar yalnızca kullanabileceklerini görür. 17 dilin tümü, açık ve koyu görünüm. |

Nasıl açılır: [İsteğe Bağlı Özellikler](#istege-bagli-ozellikler) → **Mini App**.

### 📥 Torrent'ler

| Özellik | Ne yapar |
|---|---|
| **Canlı pano** (`/menu`) | qBittorrent bağlantısı, **24 saatlik hız grafiği** ile hızlar, torrent sayıları, disk alanı, bilgisayar ve terminal durumu, qBot/Entware güncellemeleri. Altında: Bilgisayarım, Sistem, Terminal, Torrentler, Dosya Yöneticisi, kendi sabitlediğiniz en fazla altı kısayol ve ⚙️ Ayarlar. |
| **Torrent merkezi** | Seçtiğiniz sıralamada her torrent; filtreler (tümü / indiriliyor / seed / bitti / duraklatıldı / hata / 👤 **benimkiler**), toplu işlemler, arama, kategoriler ve RSS. |
| **Ekleme sihirbazı** | Magnet bağlantıları ve `.torrent` dosyaları: kategori, sıralı indirme, duraklatılmış başlat, dosya ve klasör seçici, "yalnızca video" / "örnek ve NFO'yu atla" filtreleri, boş alan kontrolü, kopya uyarısı. |
| **Derin yönetim** | Torrent başına seed-hedefi otomatik duraklatma, taşıma, yeniden adlandırma, kategori ve etiketler, kuyruk önceliği, açık tracker enjeksiyonu, belirlediğiniz aralıkla **otomatik yeniden duyuru**, tek dokunuşla IP yasaklamalı canlı peer'lar, 📋 tek dokunuşla magnet kopyalama, 📦 `.torrent` dışa aktarma. |
| **📤 Dosya gönder** | 50 MB'tan küçük biten dosyalar (altyazı, e-kitap, küçük videolar) diskten akıtılarak doğrudan sohbetinize gönderilir. |
| **👁 İzleme listesi** | Her 1–24 saatte kontrol edilen on adede kadar kayıtlı arama. Yeni sonuçlar bir ➕ **Ekle** butonuyla gelir; isteğe bağlı minimum seeder sayısı sahteleri eler. |
| **Arama** (`/search`) | qBittorrent eklentileri + APIBay + Torrents-CSV + YTS + Nyaa + Knaben paralel olarak, artı kendi **🔌 Prowlarr / Jackett**'iniz (özel tracker'lar da, seçtiğiniz **kategorilerle** sınırlı), info hash'e göre tekilleştirilmiş ve seeder'a göre sıralanmış. |
| **📨 İstekler** (`/requests`) | Salt-okunur kullanıcılar torrent ekleyemediğinde, bağlantıları ve dosyaları **Onayla / Reddet** butonlarıyla yöneticilere gider. Bir yönetici karar verince her yöneticinin kopyasında sonuç görünür; `/requests` bekleyenleri listeler. Kişiye "onaylandı" ancak torrent gerçekten eklendiğinde bildirilir, istek `/me`'den geri çekilebilir ve bir hafta içinde kimse yanıtlamazsa kişiye haber verilir. |
| **👤 Ayarlarım** (`/me`) | Herkes kendi rolünü, dilini, bugünkü eklemelerini limitlerine karşı, bir yöneticinin kendisine atadığı kategoriyi ve bekleyen isteklerini görür; biten bildirimlerini açıp kapatabilir. |
| **Kategori kuralları** | Bir torrent tamamlandığında bir klasöre taşı. Seed hedefine ulaştığında bot onu (dosyalarıyla ya da dosyasız) silmeyi önerebilir. Siz dokunmadan hiçbir şey silinmez. |
| **Hız** | Genel limitler, kaplumbağa modu ve **haftanın gününe göre modlar** içeren bir gündüz/gece zamanlayıcı (örneğin hafta sonu tüm gün gece limitlerinde). Değişiklikler anında uygulanır. |

### 🛡️ Koruma ve otomasyon (siz açana kadar hepsi kapalı)

| Özellik | Ne yapar |
|---|---|
| **Disk Koruması** + **tahmin** | Aynı diskteki boş alan bir eşiğin altına düşünce indirmeleri duraklatır ve yalnızca kendi duraklattıklarını sürdürür, ayrıca **biten torrent'leri silmeyi önerir** (önce yeterince seed edenleri; siz dokunmadan ve PIN olmadan hiçbir şey silinmez). Tahmin, dolma hızını öğrenir ve disk dolmadan saatler önce sizi uyarır. |
| **Otomatik Kurtarma** | Yönlendirici yeniden başladıktan sonra "Eksik dosyalar" / "Hata" durumunda kalan torrent'ler sürdürülür ve yalnızca dosyaları yerindeyse yeniden denetlenir. |
| **Watchdog ve OOM Koruyucu** | qBittorrent yanıt vermeyi kestiğinde ya da çok fazla RAM / swap kullandığında sizi uyarır. Bir yeniden başlat butonu sunulur ve yanıt alınmadan 5, 10 veya 30 dakika sonra **otomatik yeniden başlatma** açılabilir (saatte en fazla bir kez ve yalnızca bir yeniden başlatma komutu ayarlıysa; Ayarlar → Güvenlik & Erişim → Güvenlik & Bağlantı). |
| **Akıllı kurallar** | Seed oranı ve takılı torrent kuralları: bildir ya da duraklat. |
| **Heartbeat (Nabız)** | Her şey sağlıklıyken healthchecks.io / Uptime Kuma'ya ping atar; böylece bir elektrik kesintisi ya da donmuş bir yönlendirici sizi dışarıdan uyarır. |
| **🎬 Medya sunucusu** | Torrent'ler bittiğinde Jellyfin, Emby veya Plex'ten kütüphanelerini yeniden taraması istenir (birbirine yakın biten torrent'ler için tek seferde). |
| **🧰 Yönlendirici profili** | qBittorrent bağlantı, kuyruk ve önbellek limitleri yönlendiricinin RAM'ine göre boyutlandırılır (düşük / orta / yüksek), tek dokunuşta uygulanır ve geri alınabilir. |
| **Haftalık şifreli yedek** | Her hafta tam, parola şifreli bir yedek sohbetinize düşer. Yönlendiricide yalnızca türetilmiş bir anahtar tutulur, parolanın kendisi asla. |
| **Raporlar** | Günlük/haftalık özet, sessiz saatler (kritik uyarılar yine çalar), günlük "yeni qBot sürümü" uyarısı, zamanlanmış `opkg` kontrolü, aylık S.M.A.R.T. testi, WAN IP izleyici. |
| **Ağ** | 32-bit taşma ve PPPoE-sıfırlama yönetimli WAN trafik sayacı (`/traffic`) ve %80 ile %100'de **paket limiti** uyarısı (takvim ayı ya da paketinizin **sıfırlama günü**, isteğe bağlı **%100'de kaplumbağa modu**), ve geçmişli bir internet kesinti izleyici (`/outages`). |
| **📣 İkinci kanal** | Önemli uyarılar (watchdog, RAM, disk, sağlık, trafik limiti) **ntfy** veya **Gotify**'a da gönderilir; böylece Telegram ulaşamadığında size ulaşır. |

### 🖥️ Sistem ve cihazlar

| Özellik | Ne yapar |
|---|---|
| **💻 Bilgisayarım** (`/pc`, `/wake`) | En fazla altı Windows PC: Wake-on-LAN, artı dört sabit komut kullanan anahtar tabanlı SSH ile kapatma / uyutma / yeniden başlatma. **Gelişmiş zamanlayıcı** içerir — uyandırma / kapatma / uyutma **tek seferlik** (bir tarihte), **haftalık** (seçtiğiniz günler), **aylık** (ayın bir günü) ya da her gün / hafta içi / hafta sonu hazır seçenekleri, her biri belirli sayıda veya sınırsız çalışabilir (zamanlama silme PIN ister) — ve "açıldı / kapandı" bildirimleri. |
| **⌨️ Terminal** | Sohbette PIN korumalı bir Entware kabuğu. Boşta kalınca kapanır, her komutun süresini sınırlar, tehlikeli komutlardan önce sorar, etkileşimli programları engeller ve her komutu denetim günlüğüne yazar. |
| **🩺 Diskler ve S.M.A.R.T.** | Her diskin sağlığı, sıcaklığı, çalışma saati ve hata sayaçları; sonunda rapor gönderen kısa / uzun / taşıma testleri, uyutma, **kayıtlar** ve **otomatik test** (günlük, haftalık veya aylık). Her diskte yalnızca gerçekten desteklediği işlemler görünür; S.M.A.R.T. desteklemeyenler (çoğu USB bellek) başta ve işaretli listelenir. |
| **⚡ Hız testi** | **Cloudflare, Speedtest.net, CacheFly ve OVH** ile indirme, yükleme ve gecikme (biri ya da sırayla hepsi); gezinme, yayın, oyun ve görüntülü görüşme puanları, indirilebilen kayıtlar ve otomatik test. |
| **Sistem ve Entware** | `/sysinfo` (RAM, swap, zRAM, depolama, S.M.A.R.T., sıcaklıklar), `/services`, eski → yeni sürüm raporlu `/opkg`, günlükler ve artık (orphan) dosya temizliği. |
| **📁 Dosya Yöneticisi** (Ana Menü → 📁) | Dosya sistemine sohbetten göz atın: klasörleri açın, dosyaları Telegram'a indirin (**50 MB ve üzeri dosyalar** yerine indirme bağlantısı verilir), bir dosyayı ya da klasörün tamamını (`.zip` olarak) **parolasız, süreli indirme bağlantısıyla** paylaşın (🔗, LAN/WAN), **özelliklerini** görün (boyut, tarihler, klasör içeriği, görsel çözünürlüğü, HEIC dahil tüm **EXIF**), yeniden adlandırın, kopyalayın, taşıyın, dosya ve klasör oluşturun ve geri yükleyebileceğiniz bir **çöp kutusuna** silin. Yalnızca yöneticiler. KeenDNS üzerinden erişilebilen isteğe bağlı bir **web arayüzü** bunu yükleme özelliğiyle birlikte yansıtır (bkz. İsteğe Bağlı Özellikler). Yollar yapılandırılan köklerle sınırlıdır ve symlink kaçışları engellenir; salt-okunur mod yalnızca göz atma + indirme bırakır. |
| **Yedekler** | Torrent listesi dışa aktarımı, Güvenli Tam Yedek (gizli bilgi yok) ve Şifreli Tam Yedek (scrypt, HMAC-SHA512). Geri yüklemek için `.json` dosyasını yükleyin. |

### 🔏 Güvenlik ve güvenilirlik

| Özellik | Ne yapar |
|---|---|
| **Telegram'dan kurulum** (`/kurulum`) | Sohbette ve Mini App'te adım adım liste. Entware'de bot **qBittorrent'i** kurar, ilk açılışından önce güçlü bir parola belirler, başlatır ve bağlanır. İndirme klasörü, Bilgisayarım için SSH paketleri ve koruma paketi birer dokunuştur. Parolası olan bir qBittorrent'e dokunulmaz. |
| **İmzalı güncellemeler** (`/update`) | Sürüm etiketleri Ed25519 ile imzalanır ve **kurulu** sürümün güvendiği anahtara karşı doğrulanır. Güncelleme bir ön kontrol testi çalıştırır ve yeni sürüm başarısız olursa otomatik geri alır; sürüm düşürme engellidir. Panel bir sonraki sürümdeki **yenilikleri** gösterir ve bir **beta kanalı** test sürümlerini sunar. Eksik Entware paketleri güncelleme sırasında ya da açılış bildiriminden tek dokunuşla kurulur. |
| **PIN ve denetim günlüğü** | 6–12 haneli bir PIN kritik işlemleri korur. Beş yanlış giriş kullanıcıyı 15 dakika kilitler, her seferinde ikiye katlanır (yeniden başlatmalar arasında korunur) ve diğer yöneticilere haber verilir. PIN'den sonra işlemin sonucu (ya da hatası) komut isteminin yerini alır, böylece istem ekranda kalmaz. Denetim günlüğü (`/audit`) her kritik işlemi kaydeder. Varsayılan olarak yalnızca özel sohbetler. |
| **Elektrik kesintisi, çökme ve donmalardan sağ çıkar** | Entware'de bir süpervizör qBot'u çökme sonrası yeniden başlatır ve qBot yanıt vermeyi keserse kendini yeniden başlatır; bir sonraki açılış nedenini **tek mesajda** söyler (son günlük satırlarıyla) ya da yönlendiricinin yeniden başladığını (çekirdeğin boot id'siyle, böylece yanlış saat yanıltamaz). `config.json` ve `state.json` atomik olarak yazılır ve bir elektrik kesintisi onları bozarsa otomatik kullanılan bir `.bak` kopyası tutar. qBittorrent parolayı reddederse ya da kapalıysa, qBot yine de başlar; böylece Telegram'dan düzeltebilirsiniz. Çevrimdışıyken basılan butonlar ve gönderilen komutlar tekrar oynatılmaz. Yeniden başlatmadan sonra, daha önce bildirilen torrent'ler qBittorrent onları hâlâ yüklerken bile **asla yeniden bildirilmez**; yönlendiricinin saati henüz ayarlı değilse zamanlamalar ve günlük görevler bunu bekler. Elektrik kesintisiyle yarıda kalan bir güncelleme sonraki açılışta geri alınır ve durma saniyeler sürer (Telegram beklemesi kısa kesilir). |
| **Duyarlı** | Sohbetler paralel işlenir (her sohbette sırayla), böylece yavaş bir işlem diğerlerini engellemez. Butonlar anında yanıt verir ve bildirici qBittorrent'in artımlı `sync/maindata`'sını okur. |
| **Kalite kapısı** | Python 3.11 / 3.12 / 3.13 / 3.14 üzerinde 901 otomatik test. Bir tarayıcı her komutu 17 dilde gönderir, 4.000'den fazla butona basar ve her istemi yanıtlar, her mesajı Telegram'ın kurallarına karşı denetler. Bir kez çıplak botta, bir kez tüm arka plan servisleri ve isteğe bağlı özellikler açıkken ve bir kez operatör olarak çalışır. CI ayrıca bir kapsam kapısı, shellcheck, karmaşıklık tavanlı ruff ve mypy'yi, SHA ile sabitlenmiş eylemlerle zorunlu kılar. |

<a id="komutlar"></a>
# Komutlar

Çoğu özelliğe `/menu` butonlarından erişilir; aşağıdaki komutlar kısayollardır. Takma adlar köşeli parantez içinde gösterilir.

```
/start        — Bot bilgisi, rolünüz ve Telegram ID'niz
/me           — Ayarlarım: dil, bugünkü limitler, istekler, biten bildirimleri
/menu         — Canlı pano ve ana menü
/status       — /menu ile aynı
/help         — Komut referansı
/list         — Filtreli, sıralamalı ve toplu işlemli sayfalı torrent listesi  [/all]
/downloading  — Etkin indirmeler                                              [/dl]
/seeding      — Seed edilen torrent'ler                                       [/up]
/completed    — Tamamlanan torrent'ler                                        [/done]
/paused       — Duraklatılmış / durdurulmuş torrent'ler                       [/stopped]
/errored      — Hatalı torrent'ler                                            [/errors]
/find <kelime>— Torrent'lerinizi ada, kategoriye veya etikete göre arayın
/search <q>   — Çok motorlu torrent araması (6 motor + Prowlarr / Jackett)
/add <bağlantı>— Magnet bağlantısı veya .torrent URL ekle (ya da yapıştırın / gönderin)
/categories   — qBittorrent kategorilerini oluştur, düzenle veya sil          [/cats]
/speed        — Genel hız limitleri ve kaplumbağa modu, örn. /speed dl 2.5
/turtle       — Alternatif hız limitlerini (kaplumbağa modu) aç/kapat
/schedule     — Gündüz / gece hız profilleri
/rules        — Akıllı seed oranı ve takılı torrent kuralları
/pauseall     — Tüm torrent'leri duraklat
/resumeall    — Tüm torrent'leri sürdür
/rss          — RSS akışları ve otomatik indirme kuralları (canlı eşleşme önizlemesiyle)
/sysinfo      — Sistem, ağ, RAM/Swap, diskler ve S.M.A.R.T.
/traffic      — WAN trafiği: bugün / dün / 7 gün / ay                        [/trafik]
/outages      — İnternet kesinti geçmişi                                     [/kesinti]
/services     — Entware servis yöneticisi (/opt/etc/init.d/S*)              [/servisler]
/opkg         — Entware paketlerini kontrol et ve yükselt
/pc           — Bilgisayarım: uyandır, kapat, uyut, zamanlamalar            [/computer]
/wake [ad]    — Bir bilgisayarı Wake-on-LAN ile uyandır
/oom          — RAM ve Swap OOM Koruyucu
/autotasks    — Günlük qBot güncelleme uyarısı, zamanlanmış opkg kontrolü, aylık S.M.A.R.T. testi, WAN IP izleme
/digest       — Günlük / haftalık özet rapor                                 [/ozet]
/quiet        — Sessiz saatler (rutin bildirimleri sustur)
/backup       — Torrent dışa aktarımı, Güvenli, Şifreli veya Haftalık yedekler [/import]
/export       — Etkin torrent'lerin hızlı JSON dışa aktarımı
/logs         — qBot ve qBittorrent günlükleri
/cleanup      — Artık dosyaları ve .!qB kalıntılarını bul ve güvenle kaldır
/profiles     — Çok sunuculu qBittorrent profilleri                          [/servers]
/pins         — Ana menüye en fazla 6 kısayol sabitle
/settings     — Bot içi yapılandırma merkezi                                 [/ayarlar]
/setup        — qBittorrent kurulumu ve bağlantısı, adım adım               [/kurulum]
/requests     — Onay bekleyen torrent istekleri                             [/istekler]
/lang         — Kendi dilinizi seçin (17 dil)                               [/language]
/audit        — Kritik işlemlerin denetim günlüğü                           [/denetim]
/update       — GitHub'ı kontrol et, güvenle güncelle ya da geri al
```
Salt-okunur kullanıcılar görüntüleme komutlarını ve `/me`'yi alır. **Operatörler** ek olarak `/search`, `/speed`, `/turtle`, `/pauseall`, `/resumeall` ve her torrent kontrol butonunu alır. Her kişinin Telegram `/` menüsü yalnızca kullanabileceklerini gösterir. ⌨️ **Terminal** ana menüden açılır; bir oturum içinde kapatmak için `/exit` gönderin.

<a id="gereksinimler"></a>
# Gereksinimler

- **Python 3.11+** (3.11, 3.12, 3.13 ve 3.14'te test edildi). Entware'de kurulum `python3-light`'ı ve [`deploy/entware-packages.txt`](deploy/entware-packages.txt) içinde listelenen standart kütüphane paketlerini kurar; güncelleyici yeni sürümlerin ihtiyaç duyduğu paketleri ekler.
- **WebUI'si açık qBittorrent** (v4.x veya v5.x). Entware'de bot onu sizin için kurabilir (`/kurulum`).
- [@BotFather](https://t.me/BotFather)'dan bir Telegram **bot token'ı**.
- Tek dokunuşla `/update` için `git` (Entware/OpenWrt'de otomatik kurulur): güncellemeler yalnızca imzaları doğrulanabildiğinde kurulur ve bu git gerektirir; Bilgisayarım güç kontrolü için `openssh-client`; S.M.A.R.T. verisi için `smartmontools`.

<a id="kurulum"></a>
# Kurulum

> ***Entware (Keenetic) / OpenWrt / Linux — tek komut. Tek ihtiyacınız olan bot token'ınız:***
```sh
(command -v curl >/dev/null 2>&1 || (opkg update && opkg install curl ca-bundle)) && SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | sh
```
Kurulum ardından:
1. kurulum dilini sorar (English / Türkçe — ya da `QBOT_LANG=en|tr` ayarlayın), Python'u, sertifikaları ve `git`'i kurar (böylece bot kendini `/update` ile güvenle güncelleyebilir) ve en son sürümü çeker;
2. **bot token'ını** sorar (gizli giriş) ve bir `t.me/<botunuz>?start=…` bağlantısı gösterir — ona dokunup **Başlat**'a basın: yönetici ID'niz **ve diliniz** otomatik algılanır;
3. qBittorrent'i kendi bulur (`qBittorrent.conf`: WebUI portu, kullanıcı adı, indirme klasörü, init betiği) ve WebUI parolasını yalnızca kaydedilmiş / varsayılan olan işe yaramazsa sorar. qBittorrent kurulu değilse hiçbir şey sormaz, o işi bota bırakır;
4. **tek** bir soru sorar: önerilen koruma paketi açılsın mı. İçinde Watchdog, Otomatik Kurtarma, Disk Koruması, bir RAM uyarısı ve günlük bir "yeni qBot sürümü" uyarısı vardır. İndirmeler ayrı bir diskteyse, o diski beklemek için qBittorrent init betiğini de yamalar (yedek `*.qbot.bak` olarak tutulur);
5. servisi başlatır; bot sizi Telegram'da bir "qBot hazır" özetiyle karşılar.

**qBittorrent henüz yok mu?** Bu mesajın altındaki **Kurulum** düğmesine dokunun ya da `/kurulum` yazın. Entware bulunan cihazlarda bot boş alanı ve belleği gösterir, indirme klasörünü seçtirir ve qBittorrent'i kurar. İlk açılıştan önce güçlü bir parola (ya da sizin yazdığınızı) belirler, çünkü qBittorrent servis olarak çalışınca kendi geçici parolasını hiçbir yerde göstermez. Parolayı not alın, beş dakika sonra mesajdan silinir. Aynı sayfa Mini App'te Ayarlar → **Kurulum** altındadır.

> ***Tamamen gözetimsiz (hiç soru yok):***
```sh
SSL_CERT_FILE=/opt/etc/ssl/certs/ca-certificates.crt curl -fsSL https://raw.githubusercontent.com/TheDarkRoot/qBot/main/install.sh | QBOT_TOKEN="123456789:AA..." QBOT_QBT_PASS="webui_parolasi" QBOT_PROTECT=e sh
```
İsteğe bağlı: `QBOT_ADMIN_ID=<Telegram ID'niz>` `/start` adımını atlar. Kurulumu mevcut bir kurulumda yeniden çalıştırmak `config.json` / `state.json`'ı korur, eski bir arşiv kurulumunu `git`'e dönüştürür, en son sürüme günceller ve botu yeniden başlatır.

> ***Git ile elle kurulum (Linux / Windows / Termux):***
```sh
git clone https://github.com/TheDarkRoot/qBot.git
cd qBot && python3 setup.py
python3 main.py
```
systemd sistemlerde hazır bir unit dosyası dahildir: `deploy/qbot.service`'i `/etc/systemd/system/`'e kopyalayın, `/opt/qbot`'a kurmadıysanız yolları ayarlayın, sonra `sudo systemctl enable --now qbot` çalıştırın. Unit sağlamlaştırılmıştır (`NoNewPrivileges`, özel `/tmp`, `UMask=0077`, …); yorum satırlı bir blok qBot'u salt-okunur bir sistemle kendi kullanıcısı altında nasıl çalıştıracağınızı gösterir.

> ***Entware servis kontrolü (Keenetic yönlendiriciler):***
```sh
/opt/etc/init.d/S99qbot start
/opt/etc/init.d/S99qbot stop
/opt/etc/init.d/S99qbot restart
/opt/etc/init.d/S99qbot status
```
Servis günlüğü `/tmp/qbot.log`'a yazılır (512 KB altında tutulur). `S99qbot` botu denetler: çökme sonrası yeniden başlatılır (10 sn, 20 sn, … sonra) ve yalnızca arka arkaya altı hızlı başarısızlıktan sonra denemeyi bırakır. Temiz bir durdurma asla yeniden başlatılmaz.

<a id="ilk-adimlar"></a>
# İlk Adımlar

1. Botunuza `/menu` gönderin ve panoyu kontrol edin: qBittorrent **🟢 Bağlı** göstermeli.
2. **Saat diliminizi ayarlayın:** Ayarlar → Yedekleme & Arayüz → Saat Dilimi. Birçok yönlendirici UTC'de çalışır; saat UTC'deyken ve dilim ayarlı değilken pano size hatırlatır.
3. **Bir PIN ayarlayın** (6–12 hane): Ayarlar → Güvenlik & Erişim → Güvenlik & Bağlantı → **PIN Koruması**. Kritik işlemleri (güncellemeler, yedekler, servisler, silmeler, kimlik bilgileri, operatör değişiklikleri, Bilgisayarım güç işlemleri) ve Terminal'i korur.
4. **Ayarlar → Otomasyonlar**'ı gözden geçirin ve ihtiyacınız olanı açın; her yenilik varsayılan KAPALI'dır. Önerilen: **Heartbeat** ve **Haftalık Şifreli Yedek** (Ayarlar → Yedekleme & Arayüz → Yedek & Yükle).
5. Aile veya arkadaşlara erişim verin: Ayarlar → Güvenlik & Erişim → Kullanıcılar. Telegram ID'lerini ekleyin, sonra torrent kontrol etmeleri gerekiyorsa ⬆️ ile **operatör** yapın.
6. İsteğe bağlı olarak en fazla altı favori panelinizi ana menüye sabitleyin: Ayarlar → Yedekleme & Arayüz → Menü Kısayolları (ya da `/pins`).

<a id="guncelleme"></a>
# Güncelleme ve Geri Alma

- **Telegram'dan:** `/update` (ya da Sistem → Güncelleme) sürümünüzü en son GitHub sürümüyle karşılaştırır ve tek dokunuşla günceller. Yeni sürüm önce test amaçlı içe aktarılır; başlatılamazsa qBot **otomatik geri alır** ve nedenini söyler. Elle bir **Önceki Sürüme Dön** butonu da vardır ve sürüm düşürme engellidir. Aynı anda yalnızca bir güncelleme çalışır: ikinci bir dokunuşa (ya da ikinci bir yöneticiye) birinin zaten çalıştığı bildirilir ve rapor yine yeniden başlatmadan sonra gelir. Dosyalar değiştirilirken yönlendirici elektrik kaybederse, bir sonraki açılış önceki sürüme döner ve size söyler.
- **İmzalı sürümler:** sürüm etiketleri geliştiricinin SSH anahtarıyla imzalanır ve GitHub'da *Verified* olarak gösterilir. Sürüm değiştirmeden önce güncelleyici imzayı **zaten kurulu** sürümdeki `deploy/allowed_signers`'a karşı kontrol eder. Kurcalanmış, imzasız ya da yabancı imzalı bir sürüm, GitHub hesabı ele geçirilmiş olsa bile reddedilir. Güncelleme paneli doğrulamanın etkin olup olmadığını ve hangi anahtara güvenildiğini gösterir. Anahtar parmak izi ve kurtarma anahtarı prosedürü için bkz. [SECURITY.md](SECURITY.md).
- **Yönlendirici kabuğundan:** kurulum komutunu tekrar çalıştırın; ayarlarınız korunur.
- Pano qBot ve Entware'in güncel olup olmadığını gösterir; hemen kontrol etmek için **🔄 Yenile**'ye basın.
- **Yeni sürüm uyarısı:** Ayarlar → Otomasyonlar → Otomatik Görevler (`/autotasks`) → **qBot Sürümü** GitHub'ı günde bir kontrol eder ve yeni sürüm başına bir bildirim gönderir.
- **Yenilikler:** bir güncelleme hazır olduğunda, Güncelleme paneli sizinkinden bu yana her sürümün öne çıkanlarını (yeni sürümün `CHANGELOG.md`'sinden) tüm değişikliklere bir bağlantıyla listeler.
- **Yeni paketler:** bir sürüm başka bir Entware paketine ihtiyaç duyarsa güncelleyici geçmeden önce onu kurar (paketleri kendiniz yönetmek için `QBOT_SKIP_OPKG=1` ayarlayın). Açılışta hâlâ eksik bir paket varsa qBot adını söyler ve bir **📦 Şimdi Kur** butonu sunar (PIN korumalı).
- **Beta kanalı:** Güncelleme panelinde **Kanal: Beta** test sürümlerini de sunar (`vX.Y.Z-beta.N`, her sürüm gibi imzalı). İstediğiniz zaman **Kararlı** kanala geri dönün; o zaman bir sonraki kararlı sürüm daha yeni olana kadar beta'da kalırsınız.
- Her sürümde ne değişti: [CHANGELOG.md](CHANGELOG.md).

<a id="istege-bagli-ozellikler"></a>
# İsteğe Bağlı Özellikler

<details>
<summary><b>📱 Mini App — Telegram'ın içinde uygulama olarak qBot</b></summary>

Telegram, Mini App'leri yalnızca **HTTPS** ile açar; bu yüzden cihazınızın `https://` ile başlayan bir adresi olmalıdır. Keenetic'te bunu KeenDNS ücretsiz verir.

1. **Adres:** KeenDNS'te bir adı (örn. `qbot.adiniz.keenetic.pro`) **Bu Keenetic cihazı**, protokol **HTTP**, port **7268**'e yönlendirin. Ziyaretçiler yine HTTPS kullanır. Diğer sistemlerde `127.0.0.1:7268`'e yönlendiren, sertifikalı bir ters vekil (reverse proxy) kullanın.
2. **Bot:** Ayarlar → Güvenlik & Erişim → Güvenlik & Bağlantı → **🔗 İndirme bağlantıları**. Güçlü bir web parolası ve dış adresi (`https://qbot.adiniz.keenetic.pro`) ayarlayın, sunucuyu açın, sonra **Mini App**'e dokunun.
3. Sohbetten çıkıp yeniden girin: mesaj kutusunun yanındaki **qBot** düğmesi uygulamayı açar.

**Giriş** için parola gerekmez: kim olduğunuzu Telegram imzalar, qBot bu imzayı kendi bot token'ıyla denetler ve rolünüzü uygular. Yalnızca adresi bilmek içeri girmeye yetmez.

**Parmak izi:** uygulamada Ayarlar → Güvenlik. PIN'i bir kez sorar. **Görünüm:** ana menü kartlarının sırası, tam ekran ve ana ekran kısayolu. Kısayol uygulama yerine sohbeti açarsa aynı adresi (sonuna `/app` ekleyerek) [@BotFather](https://t.me/BotFather)'da botun ana uygulaması (Main App) olarak tanımlayın.

Sayfa başka sunuculardan hiçbir şey yüklemez ve ek paket istemez. HEIC fotoğrafları telefonunuz açar; tarayıcısı açamıyorsa fotoğraf yine indirilebilir.
</details>

<details>
<summary><b>💻 Bilgisayarım — Wake-on-LAN, uzaktan kapatma / uyutma / yeniden başlatma ve zamanlamalar (Windows 11)</b></summary>

1. `/kurulum` → **Bilgisayarım** SSH istemcisini kurar (ya da yönlendiricide: `opkg update && opkg install openssh-client openssh-keygen`)
2. PC açık ve **kabloyla** bağlıyken: Bilgisayarım → Kurulum → **Cihazlardan Seç** ve PC'nizi seçin (MAC ve IP doldurulur). PC için yönlendiricide sabit bir IP ayırmanız önerilir.
3. **SSH Anahtarı ve Betik**: botun gönderdiği `qbot_windows_setup.ps1` dosyasını indirip **Terminal (Yönetici)**'de bir kez çalıştırın. Betik:
   - OpenSSH Server'ı kurar;
   - yerel ağla sınırlı bir güvenlik duvarı kuralı ekler;
   - botun anahtarını qBot'un dört güç komutuyla ve yönlendiricinin adresiyle **kısıtlar** (`restrict,from=…,command=…`), böylece kopyalanmış bir anahtar bile başka hiçbir şey yapamaz;
   - Fast Startup'ı kapatır ve Wake-on-Magic-Packet'i açar.

   Yeşille yazdırdığı kullanıcı adını **SSH Kullanıcı** altına girin, sonra **Bağlantı Testi** çalıştırın.
4. BIOS/UEFI'de *Power On By PCI-E* / *Resume By PCI-E* / *Wake on LAN*'ı açın ve **ErP / EuP / Deep Sleep'i kapatın**. Aygıt Yöneticisi'nde ağ adaptörünü açıp *Wake on Magic Packet* ve *Shutdown Wake-On-LAN*'ı etkinleştirin. Realtek kartlarda *Energy-Efficient / Green Ethernet*'i kapatmak da yardımcı olur.
5. **Kapat**'ı test edin, ışıkların sönmesini bekleyin, sonra **Aç**'a basın.
6. **Daha fazla bilgisayar:** ➕ *Bilgisayar Ekle* (toplam altıya kadar; hepsi aynı anahtarı kullanır, bu yüzden her birinde betiği çalıştırın). Üsttteki butonlarla aralarında geçiş yapın.
7. **Zamanlamalar:** 🗓 *Zamanlamalar* → *… için Ekle*. Uyandırma / kapatma / uyutma seçin, sonra her gün / hafta içi / hafta sonu, sonra bir saat. Her zamanlama günde en fazla bir kez çalışır ve kısa bir rapor alırsınız.

Bir PC'ye yalnızca dört sabit komut gönderilebilir (kapatma, yeniden başlatma, uyutma, `whoami`); Telegram'dan gelen metin asla kabuğa geçirilmez. PC'de `C:\ProgramData\qBot\qbot-power.ps1` başka her şeyi reddeder.
</details>

<details>
<summary><b>⌨️ Terminal — Telegram'dan Entware kabuğu</b></summary>

1. Önce bir PIN ayarlayın (Ayarlar → Güvenlik & Erişim → Güvenlik & Bağlantı → PIN Koruması).
2. Ana menü → **Terminal** → **Etkinleştir** → **Terminali Aç** → PIN'inizi girin.
3. Komutları normal mesaj olarak gönderin (`df -h`, `opkg list-upgradable`, `cd /opt`, …). `/menu` gibi bot komutları çalışmaya devam eder; çıkmak için `/exit` gönderin veya **Kapat**'a dokunun.

Oturum 5 boşta dakikadan sonra kapanır (5/10/15 seçilebilir), her komut 60 sn ile sınırlıdır (30–300 sn seçilebilir), tehlikeli komutlar ekstra onay ister ve etkileşimli programlar engellenir.
</details>

<details>
<summary><b>📁 Dosya Yöneticisi — Telegram'dan ve web'den dosyalara göz atma, indirme ve yönetme</b></summary>

**Telegram'da** (her zaman açık, yalnızca yönetici): **Ana Menü → 📁 Dosya Yöneticisi**. Klasörleri açın, bir dosyayı sohbetinize indirin (50 MB'tan küçükse; büyükler için indirme bağlantısı verilir), yeniden adlandırın, kopyalayın ya da taşıyın (bir öğeyi işaretleyin, hedef klasörü açın, **Buraya yapıştır**), dosya ve klasör oluşturun. **Sil**, öğeyi aynı diskin çöp kutusuna taşır; 🗑 ile geri yükleyebilir ya da çöpü boşaltabilirsiniz. **Özellikler** boyutu, tarihleri ve görsellerde çözünürlüğü ile **EXIF** butonunu gösterir. Varsayılan olarak tüm dosya sistemine erişebilir (`filemanager.roots = ["/"]`); indirme klasörlerinizi oraya yazarak daraltın ya da yalnızca göz atma + indirme için `filemanager.allow_write = false` yapın.

**Web'de, KeenDNS üzerinden** (varsayılan kapalı): aynı işlemlere artı **yüklemeye** sahip parola korumalı bir sayfa.

1. **Ayarlar → Güvenlik & Erişim → Güvenlik & Bağlantı → 🔗 İndirme bağlantıları**: güçlü bir parola, ardından dış adresi (örn. `https://qbot.adiniz.keenetic.pro`) ve/veya yerel adresi (örn. `http://192.168.1.1:7268`) ayarlayıp sunucuyu açın; hemen başlar. Sunucu `127.0.0.1:7268`'i dinler; yalnızca özel bir yerel adres girildiğinde o tek LAN adresini de dinler (düz HTTP, sadece ev ağı).
2. KeenDNS'te alan adınızı **Bu Keenetic cihazı**, protokol **HTTP**, port **7268**'e yönlendirin — buradaki protokol, uygulamanın kendisinin konuştuğu protokoldür. Ziyaretçiler yine HTTPS kullanır; TLS yönlendiricide sonlanır.
3. Alan adını açın, parolayla giriş yapın.

**İndirme bağlantıları:** sunucu çalışıyor ve bir adres ayarlıysa, dosya yöneticisindeki 🔗 **Bağlantı paylaş** internet ve/veya ev ağı için bir bağlantı verir. Parola istemez ve 60 dakika sonra geçersiz olur (`web.link_ttl_min`); klasörler `.zip` olarak iner. Bağlantıya sahip olan herkes, süresi dolana kadar kullanabilir.

Parolasız asla başlamaz. Erişim yalnızca girişten sonra verilen bir oturum çerezi gerektirir (HttpOnly, SameSite=Strict); her değişiklik yalnızca giriş yapılmış sayfaya gömülü bir CSRF jetonu taşır; başarısız girişler hız-sınırlı ve ardından kilitlenir (`web.max_login_attempts`); oturumlar `web.session_ttl_min` dakika sonra sona erer. Her iki arayüz de yolları köklerle sınırlayan, symlink kaçışlarını engelleyen, üzerine yazmayı ve bir kökü silmeyi reddeden tek bir çekirdeği paylaşır. Web sayfasını salt-okunur (göz atma + indirme) yapmak için `web.allow_write = false` ayarlayın; Telegram tam kalır.
</details>

<details>
<summary><b>⚡ Hız testi — kaynaklar, kayıtlar ve otomatik test</b></summary>

Sistem → **Hız testi** → *Testi başlat*, sonra bir kaynak ya da **Tümü (sırayla)** seçin. Sonuç; indirme, yükleme ve gecikmeyi, gezinme, yayın, oyun ve görüntülü görüşme puanlarıyla gösterir. CacheFly ve OVH yükleme testi sunmadığından onlarda yükleme "—" görünür ve görüntülü görüşme puanlanmaz.

- **Kayıtlar:** son 20 sonuç saklanır (sayıyı siz seçersiniz); her biri indirilebilir.
- **Otomatik test:** belirlediğiniz saatte günlük, haftalık (pazartesi) ya da aylık (ayın 1'i), seçtiğiniz kaynaklarla. Her test internet kotanızdan harcar.
</details>

<details>
<summary><b>🩺 Diskler ve S.M.A.R.T. — sağlık, testler ve kayıtlar</b></summary>

`opkg install smartmontools` gerekir. Sistem → Sistem & Disk → 🩺 sekmesi önce S.M.A.R.T. desteklemeyen, sonra destekleyen diskleri listeler. Değerleri ve desteklediği işlemler için bir diske dokunun: *Kısa Test*, *Uzun Test*, *Taşıma* ve *Uyut*. Test bitince rapor gelir.

**Kayıtlar** geçmiş raporları saklar; **Otomatik test** günlük, haftalık ya da aylık kısa veya uzun test çalıştırır. Uyuyan bir disk yalnızca sayfayı göstermek için uyandırılmaz.
</details>

<details>
<summary><b>💓 Heartbeat — yönlendiricinin kendisi düştüğünde haber alın</b></summary>

1. [healthchecks.io](https://healthchecks.io)'da bir kontrol (ücretsiz) ya da Uptime Kuma'da bir *Push* monitörü oluşturun; periyot 5 dakika, grace süresi yaklaşık 10 dakika.
2. Ayarlar → Otomasyonlar → **Nabız (Heartbeat)** → *İzleyici Adresini Belirle* ve ping URL'sini yapıştırın (mesajınız silinir; sonrasında yalnızca host adı gösterilir). *Deneme Sinyali Gönder*'e dokunun.

Bot yalnızca Telegram'ı normal yoklarken **ve** qBittorrent yanıt verirken ping atar. Elektrik kesintileri, donmuş bir yönlendirici ya da ölü bir qBittorrent tüm pingleri durdurur ve monitörünüz sizi e-posta, uygulama ya da Telegram ile uyarır.
</details>

<details>
<summary><b>🗓 Haftalık şifreli yedek</b></summary>

Ayarlar → Yedekleme & Arayüz → Yedek & Yükle → **Haftalık Şifreli Yedek** → *Yedek Parolası Belirle*. Gün ve saati seçin. Her hafta her yöneticinin sohbetine bir `qbot_weekly_backup_….json` dosyası gelir.

Yedek her şeyi içerir: ayarlar, durum, bot token'ı ve parolalar. **scrypt** (128 MiB'a kadar, boş RAM'e göre boyutlandırılır) ve HMAC-SHA512 ile şifrelenir (bkz. [SECURITY.md](SECURITY.md)). Yönlendirici yalnızca parolanızdan türetilmiş bir anahtar tutar. Geri yüklemek için dosyayı bota gönderin ve parolayı girin. **Parolayı unutursanız bu dosyalar açılamaz.**
</details>

<details>
<summary><b>🏷 Kategori kuralları</b></summary>

Ayarlar → Otomasyonlar → **Kategori Kuralları** → *Kural Ekle* ve bir qBittorrent kategorisi seçin. Her kural iki şey yapabilir:

- **Tamamlanınca taşı:** indirmesi biter bitmez torrent, ayarladığınız klasöre taşınır (qBittorrent'in gördüğü gibi). Tamamlanma mesajı nereye gittiğini söyler.
- **Seed hedefinden sonra silme önerisi:** torrent seed hedefine ulaştığında (Torrentler → İndirme & Hız → Genel Ayarlar → Seed Hedefi), **Sil** ve **Kalsın** butonlarıyla bir mesaj alırsınız. Silme, ayarlıysa PIN gerektirir.
</details>

<details>
<summary><b>👁 İzleme listesi — yeni sürümlerden haberdar olun</b></summary>

Ayarlar → Otomasyonlar → **İzleme Listesi** → *Arama Ekle*. Bir arama terimi gönderin, isteğe bağlı olarak `|` sonrası minimum seeder sayısıyla (örneğin `ubuntu 24.04 | 20`). İlk kontrol yalnızca var olanı not eder; ardından her yeni sonuç, normal ekleme diyaloğunu açan bir ➕ butonuyla yöneticilere gönderilir. Aralık 1, 3, 6, 12 veya 24 saattir ve `/search` ile aynı motorlar kullanılır.
</details>

<details>
<summary><b>🔌 Prowlarr / Jackett — kendi indeksleyicilerinizde arama</b></summary>

`/search` → Arama Motorları → **🔌 Prowlarr / Jackett** (yöneticiler). Sunucu türünü seçin, yönlendiricinin eriştiği şekilde adresini (örneğin Prowlarr için `http://192.168.1.20:9696` ya da Jackett için `http://192.168.1.20:9117`) ve API anahtarını gönderin (Prowlarr: Settings → General → API Key; Jackett: panonun üstünde). Anahtar mesajı silinir, bir daha gösterilmez ve günlüklerde maskelenir. İkisi de ayarlanınca motor açılır; *Deneme Araması* kontrol eder. **🗂 Kategoriler** aramayı filmler, diziler, müzik, kitaplar, PC yazılımı, konsollar ya da diğerleriyle sınırlar (hiçbiri seçilmezse tümü); yalnızca torrent indeksleyicilerine sorulur. Sonuçlar izleme listesini de besler. Magnet bağlantısı olmayan sonuçlar, anahtarı içerdiği için asla gösterilmeyen indeksleyicinin indirme bağlantısı aracılığıyla eklenir. Jackett anahtarı yalnızca adreste kabul eder, bu yüzden her günlük satırında maskelenir.
</details>

<details>
<summary><b>📶 İnternet paketinizin trafik limiti</b></summary>

`/traffic` → **📏 Aylık Sınır**: internet paketinizin limitini GB olarak gönderin (indirme + yükleme, tüm WAN trafiği), `0` kapatır. Trafik ölçümü açık olmalıdır. Panel limitin ne kadarının kullanıldığını gösterir ve yöneticilere her periyotta bir kez %80'de ve bir kez %100'de haber verilir.

- **📅 Ayın … günü sıfırlanır:** paketiniz örneğin 15'inde yeniden başlıyorsa `15` gönderin (1–28; 1 = takvim ayı). Periyot panelde gösterilir.
- **🐢 %100'de Kaplumbağa Modu:** limite ulaşıldığında qBittorrent'in alternatif hız limitleri açılır ve sonraki periyot başlayınca tekrar kapanır (yalnızca qBot açtıysa).
</details>

<details>
<summary><b>📅 Haftanın gününe göre hız profili</b></summary>

Torrentler → İndirme & Hız → Zamanlayıcı → **📅 Günler**. Her hafta günü 🔁 *Gece aralığı* (normal gündüz/gece geçişi), ☀️ *Tüm gün gündüz* ve 🌙 *Tüm gün gece* arasında döner. Gece yarısını geçen bir gece aralığı takvim gününü izler: gece yarısından sonra ertesi günün ayarı geçerlidir.
</details>

<details>
<summary><b>🧹 Disk Koruması temizlik önerileri</b></summary>

Disk Koruması indirmeleri duraklattığında, aynı diskte silinmesi yeterli alan açacak biten torrent'leri de önerir (oran ≥ 1 ya da önce üç gün seed, en eskisi önce, en fazla sekiz tane). Mesaj onları boyut ve oranla listeler; **Bu … Torrenti Dosyalarıyla Sil** PIN gerektirir ve denetim günlüğüne yazılır, **Kalsın** öneriyi kapatır. Bir öneri 24 saat geçerlidir ve her 12 saatte en fazla bir tane gönderilir. Disk Koruması panelinde **🧹 Temizlik Önerisi** ile kapatın.
</details>

<details>
<summary><b>📣 İkinci bildirim kanalı — ntfy veya Gotify</b></summary>

Ayarlar → Bildirimler → **📣 İkinci Kanal**. **ntfy** seçip topic adresinizi gönderin (örneğin `https://ntfy.sh/uzun-gizli-bir-topic`; herkese açık sunucuda topic'i bilen herkes okuyabilir, bu yüzden uzun ve tahmin edilemez yapın ya da bir erişim jetonu kullanın), ya da **Gotify** seçip sunucu adresinizi ve bir uygulama jetonunu gönderin. Adres ya da jeton içeren mesajlar hemen silinir ve ikisi de günlüklerde maskelenir; sonrasında yalnızca host adı gösterilir. Varsayılan olarak yalnızca önemli uyarılar (watchdog, RAM, sağlık, disk, %100'de trafik limiti) kopyalanır; isterseniz *Tüm uyarılar*'a geçin. *Test* bir test mesajı gönderir.
</details>

<details>
<summary><b>🎬 Medya sunucusu — Jellyfin, Emby veya Plex yeniden tarama</b></summary>

Ayarlar → Otomasyonlar → **Medya Sunucusu**: sunucu türünü seçin, yönlendiricinin eriştiği şekilde adresini (örneğin `http://192.168.1.20:8096`) ve jetonu ayarlayın (Jellyfin/Emby: Dashboard → API Keys; Plex: `X-Plex-Token`'ınız). Jeton mesajı silinir, bir daha gösterilmez ve günlüklerde maskelenir. *Şimdi Tara* onu test eder.
</details>

<details>
<summary><b>🧰 Yönlendirici profili — küçük yönlendiriciler için qBittorrent limitleri</b></summary>

Torrentler → İndirme & Hız → **Modem Profili** yönlendiricinin RAM'ini, önerilen bir profili (⭐) ve tam olarak hangi qBittorrent ayarlarının değişeceğini gösterir. *Uygula* yalnızca farklı olan değerleri gönderir; *Son Değişikliği Geri Al* öncekileri geri yükler.
</details>

<details>
<summary><b>👥 Roller — yöneticiler, operatörler ve salt-okunur kullanıcılar</b></summary>

| | Yönetici | Operatör | Salt-okunur kullanıcı |
|---|:-:|:-:|:-:|
| Pano, torrent listeleri, detaylar, dosyalar, tracker'lar, magnet / .torrent dışa aktarma | ✅ | ✅ | ✅ |
| Torrent ekleme (bağlantılar, dosyalar, ekleme sihirbazı) | ✅ | ✅ | ✅ ¹ |
| Biten dosyaları sohbete gönderme | ✅ | ✅ | — |
| Duraklat / sürdür / sil, öncelikler, limitler, yönetim, toplu ve genel işlemler, arama, hız | ✅ | ✅ | — |
| Ayarlar, otomasyonlar, sistem sayfaları, terminal, bilgisayarlar, yedekler, güncellemeler, kullanıcılar | ✅ | — | — |

Yöneticiler `config.json`'da listelenir (`telegram.admin_ids`). Operatörler ve kullanıcılar Ayarlar → Güvenlik & Erişim → Kullanıcılar'dan yönetilir.

¹ Aynı panelde *Kullanıcılar torrent ekleyebilir* kapatılmadıysa: bağlantıları ve dosyaları o zaman istek olarak yöneticilere gider (*Kullanıcılar torrent isteyebilir*, varsayılan açık; `/requests` onları listeler). Bir **günlük limit** (3, 5, 10 veya 20 torrent ve 5–100 GB) bir kullanıcının ekleyebileceğini sınırlayabilir; her bağlantı sayılır ve limit, ekleme diyaloğu onaylandığında tekrar kontrol edilir. *Kullanıcılar yalnızca kendi torrentlerini görür* başkalarınınkini gizler, pano sayıları dahil. *Ekleyene bitince haber ver* (varsayılan açık) bot aracılığıyla ekleyeni bilgilendirir; her kişi `/me`'den kapatabilir. 👤 **Benimkiler** filtresi bot aracılığıyla eklediklerinizi gösterir.

**Kişi başına** (Kullanıcılar panelinde bir kişinin yanındaki ⚙️): bir **kategori** — ekledikleri her şey o qBittorrent kategorisine ve klasörüne gider ve ekleme diyaloğunda değiştiremezler — ve küresel olanların yerini alan torrent ve GB cinsinden kendi günlük limitleri.
</details>

<a id="sorun-giderme"></a>
# Sorun Giderme

<details>
<summary><b>Bot yanıt vermiyor</b></summary>

- Servisi kontrol edin: `/opt/etc/init.d/S99qbot status` ve günlüğü: `tail -n 50 /tmp/qbot.log`.
- `Conflict (409): Another qbot instance is already running`, aynı bot token'ını iki kopyanın (başka bir yönlendirici, bir PC ya da eski bir süreç) yokladığı anlamına gelir. Diğerini durdurun ya da token'ı @BotFather ile sıfırlayın (`/revoke`) ve `config.json`'da güncelleyin.
- Yalnızca `admin_ids`, `operator_ids` veya `user_ids` içindeki ID'ler yanıtlanır. Diğer herkes reddedilir ve `logs/audit.log`'a kaydedilir.
</details>

<details>
<summary><b>"Yönlendiricide bazı Python paketleri eksik"</b></summary>

Entware, Python'un standart kütüphanesinin parçalarını ayrı paketler olarak sunar. qBot bunları açılışta kontrol eder ve yöneticilere hangilerinin eksik olduğunu söyler; yalnızca onlara ihtiyaç duyan özellikler çalışmayı durdurur (örneğin Nyaa arama motoru `python3-xml`'ye ihtiyaç duyar). Bunları `opkg install <adlar>` ile kurun ya da kurulumu yeniden çalıştırın. Güncellemeler yeni paketleri otomatik kurar.
</details>

<details>
<summary><b>/update git gerektirdiğini söylüyor</b></summary>

Güncellemeler yalnızca imzaları kontrol edildikten sonra kurulur ve bu bir git checkout gerektirir. `opkg update && opkg install git git-http` çalıştırın, sonra kurulum komutunu bir kez daha; klasörü git'e dönüştürür ve ayarlarınızı korur.
</details>

<details>
<summary><b>qBittorrent: "Forbidden" / 403 ya da "connection refused"</b></summary>

- Yanlış paroladan hemen sonra **403 Forbidden** genellikle qBittorrent'in çok fazla başarısız giriş sonrası **botun IP'sini yasakladığı** anlamına gelir. qBot yasağı uzatmaz: reddedilen bir paroladan sonra bir saat, bir yasaktan sonra beş dakika giriş yapmayı bırakır ve açılışta yöneticilere bir **Tekrar Dene** butonuyla söyler. qBittorrent'i yeniden başlatın (ya da yasağın bitmesini bekleyin), parolayı Ayarlar → Güvenlik & Erişim → Güvenlik & Bağlantı → Parola Değiştir'den düzeltin (canlı girişle kontrol edilir) ve qBittorrent'in WebUI seçeneklerinde *Ban client after consecutive failures* değerini yükseltmeyi düşünün.
- qBittorrent'in WebUI seçeneklerindeki *Bypass authentication for clients on localhost*, qBot'un parolasız bağlanmasını sağlar. **WebUI internete açıksa (örneğin KeenDNS ile) bunu kullanmayın:** vekil sunucu da yönlendiricide çalıştığı için ziyaretçiler de parolasız girebilir.
- *Connection refused*, WebUI'nin kapalı olduğu ya da başka bir portta olduğu anlamına gelir: `qBittorrent.conf`'ta `WebUI\Port`'u ve aynı ayar sayfasındaki URL'yi kontrol edin.
</details>

<details>
<summary><b>"qBot beklenmedik şekilde durdu ve yeniden başlatıldı"</b></summary>

- Süpervizör botu çökme sonrası yeniden başlattı. Mesaj son günlük satırlarını içerir; tam traceback qBot klasöründeki `logs/crash.log`'ta ve servis günlüğü `/tmp/qbot.log`'tadır.
- "qBot yanıt vermeyi kesti ve kendini yeniden başlattı": botun bir parçası birkaç dakika hareket etmemişti, bu yüzden yeniden başladı (süpervizör onu tekrar başlatır). Her parçanın ne yaptığı `logs/crash.log`'tadır; lütfen bir issue'ya ekleyin.
- "Hata kaydedilmedi" genellikle bellek tükendiğinde sistemin qBot'u durdurduğu anlamına gelir: OOM Koruyucu'yu kontrol edin ve daha düşük bir **Modem Profili** düşünün.
- Arka arkaya altı hızlı başarısızlıktan sonra süpervizör vazgeçer (`S99qbot status` bunu söyler); nedeni giderin, sonra `/opt/etc/init.d/S99qbot restart`.
</details>

<details>
<summary><b>Saatler ve zamanlamalar birkaç saat kaymış</b></summary>

Yönlendiricinin saati muhtemelen UTC'de çalışıyor. Diliminizi Ayarlar → Yedekleme & Arayüz → **Saat Dilimi**'nden ayarlayın (ya da `config.json`'da `bot.timezone`, örn. `Europe/Istanbul` ya da `+03:00`). Sessiz saatler, özetler, yedekler, hız ve bilgisayar zamanlamaları buna uyar. Windows'ta qBot, Windows saat dilimini kullanır.
</details>

<details>
<summary><b>Elektrik kesintisinden sonra "Yönlendiricinin saati henüz ayarlı değil"</b></summary>

Pil destekli saati olmayan yönlendiriciler eski bir saatle başlar ve doğru olanı biraz sonra bir zaman sunucusundan alır. Saat makul bir tarih gösterene kadar qBot'un zamanlamaları, günlük görevleri (yedek, özet, opkg kontrolü) ve trafik sayacı bekler; koruma (Disk Koruması, RAM, watchdog) çalışmaya devam eder. Hiçbir zaman sunucusuna ulaşılamazsa, yönlendirici başladıktan 15 dakika sonra yine de başlarlar. Yönlendiricinin internet erişimi ve çalışan bir NTP ayarı olduğundan emin olun.
</details>

<details>
<summary><b>Wake-on-LAN PC'yi uyandırmıyor</b></summary>

- PC **kabloyla** bağlı olmalı ve MAC adresi kablolu adaptörünkü olmalı (açıkken *Cihazlardan Seç* kullanın).
- BIOS/UEFI: *Wake on LAN / Power On By PCI-E*'yi açın ve **ErP / EuP / Deep Sleep'i kapatın**. Windows'ta Fast Startup'ı kapatın (kurulum betiği bunu yapar) ve adaptörde *Wake on Magic Packet*'i açın.
- PC başka bir switch ya da VLAN arkasındaysa, **broadcast** adresini `config.json`'da ayarlayın (`computer.broadcast`).
</details>

<details>
<summary><b>/update bir sürümü reddediyor: "unsigned" ya da "unknown key"</b></summary>

- **unsigned / not signed by a trusted key** — sürüm etiketi, **kurulu** `deploy/allowed_signers`'ınızdaki bir anahtarla imzalanmamış. Beklemediğiniz bir sürüm için bunu geçersiz kılmayın.
- Geliştirici bir anahtar rotasyonu duyurduysa ve sürüm atladıysanız, adım adım güncelleyin ya da en son sürümü çeken ve ayarlarınızı koruyan kurulumu yeniden çalıştırın.
- Yalnızca acil durum, cihazda: `touch /opt/share/qbot/.allow_unsigned_update` bir sonraki güncelleme için imza hatasını bir uyarıya çevirir. Sonrasında dosyayı kaldırın.
</details>

<details>
<summary><b>Şifreli bir yedek "daha fazla boş bellek gerekiyor" diyor</b></summary>

Yedek, yönlendiricinin şu an sahip olduğundan daha fazla boş RAM'i olan bir cihazda yapıldı (daha güçlü scrypt ayarı). qBittorrent'i bir an duraklatın ve parolayı tekrar gönderin; bu yanlış bir deneme sayılmaz. Bir PC'de çalışan bir qBot'ta da geri yükleyebilirsiniz.
</details>

<a id="guvenlik"></a>
# Güvenlik

- `config.json` (bot token'ı, qBittorrent parolası, PIN hash'i, yedek anahtarı, heartbeat URL'si, medya sunucusu jetonu, Prowlarr / Jackett API anahtarı) ve `state.json` `chmod 600` ile oluşturulur (geçici dosyaları da) ve **asla** commit edilmez; gizli tutun.
- Erişim `admin_ids` (tam erişim), `operator_ids` (torrent kontrolü) ve `user_ids` (salt-okunur) içindeki Telegram ID'leriyle sınırlıdır. Diğer herkes reddedilir ve kaydedilir. Grup sohbetleri, `telegram.allow_groups` etkinleştirilmedikçe yok sayılır.
- Parolalar, PIN'ler, yedek parolaları, heartbeat URL'si, medya sunucusu jetonu ya da indeksleyici API anahtarı içeren mesajlar okunur okunmaz silinir, 3 dakikalık yanıt sınırından sonra gelseler bile (istem o zaman yanıtın kullanılmadığını söyler). Jetonlar ve parolalar günlüklerde ve `logs/crash.log`'ta (mod 600) maskelenir.
- PIN'ler 6–12 hanelidir. Beş yanlış giriş kullanıcıyı 15 dakika kilitler, her kilitlenmede 24 saate kadar ikiye katlanır; kilitlenme yeniden başlatmalar arasında korunur ve diğer yöneticilere haber verilir.
- qBot'un PC'leriniz için kullandığı SSH anahtarı, PC'de dört güç komutuyla ve yönlendiricinin adresiyle kısıtlanır.
- Watchdog / OOM yeniden başlatma komutları beyaz listededir; özel komutlar yalnızca cihazda `config.json` düzenlenerek mümkündür.
- Mini App varsayılan olarak kapalıdır. Her giriş, Telegram'ın bot token'ınızla ürettiği imzaya karşı denetlenir ve bu imza bir saat geçerlidir; oturumlar yalnızca bellekte tutulur, kritik işlemler PIN (ya da ona bağlı parmak izi) ister ve sıkı bir içerik politikası sayfaya yabancı kod girmesini engeller.
- İsteğe bağlı web Dosya Yöneticisi, `web.enabled` **ve** bir `web.password` ayarlayana kadar kapalıdır; parolasız asla başlamaz. `127.0.0.1`'e bağlanır (KeenDNS herkese açık alan adını ona yönlendirir); yalnızca özel bir yerel adres ayarlarsanız o tek LAN adresini de dinler, HttpOnly + SameSite=Strict oturum çerezleri, her değişiklikte bir CSRF jetonu ve kilitlenmeli adres başına giriş hız sınırı kullanır. Uzun, benzersiz bir parola kullanın ve sayfayı `https://` adresinden açın.
- Güvenli Tam Yedekler gizli bilgi içermez. Şifreli yedekler v2 biçimini kullanır:
  - **scrypt** (N=2¹⁷, r=8, p=1 — 128 MiB — OWASP parametre kümeleri boyunca boş RAM'e göre küçültülür) ya da PBKDF2-HMAC-SHA512 (600.000 yineleme);
  - rastgele 32 baytlık bir salt ve nonce, bir HMAC-SHA512 sayaç-modu akışı ve her başlık alanı üzerinde encrypt-then-MAC.

  Eski v1 yedekleri yine açılır.
- Güncellemeler, sürüm etiketinin Ed25519 imza kontrolüyle (saf Python, RFC 8032) kurulu sürümün güvendiği anahtarlara karşı doğrulanır. Botun bu kontrol olmadan güncelleme yolu yoktur; yalnızca cihazda kendiniz oluşturduğunuz bir dosya acil durumda bunu geçersiz kılabilir. Sürüm düşürme koruması ve otomatik geri alma bunun üzerine gelir.
- CI eylemleri commit SHA ile sabitlenir ve Dependabot ile güncel tutulur.
- Bir güvenlik açığı nasıl bildirilir, sürüm anahtarı parmak izi ve kurtarma anahtarı prosedürü: [SECURITY.md](SECURITY.md).

<a id="kaldirma"></a>
# Kaldırma

```sh
/opt/etc/init.d/S99qbot stop; rm -f /opt/etc/init.d/S99qbot; for f in /opt/etc/init.d/*.qbot.bak; do [ -f "$f" ] && mv "$f" "${f%.qbot.bak}"; done; rm -rf /opt/share/qbot
```
Bu, botu durdurur, servisi kaldırır, kurulumun yamaladığı qBittorrent init betiğini geri yükler ve bot klasörünü (`config.json` dahil) siler. qBittorrent ve indirmeleriniz etkilenmez.

<a id="gelistirme"></a>
# Geliştirme

```sh
python3 -m unittest discover -s tests -t . -v
```
GitHub Actions testleri her push, pull request ve etiket için Python 3.11 / 3.12 / 3.13 / 3.14 üzerinde çalıştırır. Aynı çalışma bir kapsam raporu üretir ve **ruff** (hata, güvenlik ve karmaşıklık kuralları) ile **mypy** (tip denetimi) çalıştırır. Bir sürüm yalnızca hepsi geçtiğinde yayımlanır. [CONTRIBUTING.md](CONTRIBUTING.md) proje düzenini, tasarım kurallarını ve kontrolleri yerelde nasıl çalıştıracağınızı anlatır.

```
main.py            giriş noktası        setup.py      özerk kurulum sihirbazı     install.sh   tek komutla kurulum
handlers/          yönlendirici (router.py), yönlendirme tablosu (routing.py), komut kaydı (commands.py),
                   çekirdek ekranlar (router_parts/) ve özellik paneli başına bir modül (features/)
core/              yapılandırma ve ayar deposu, güvenlik, yedek şifreleme, otomasyonlar, bildirici, dağıtıcı, heartbeat, i18n …
monitor/           sistem bilgisi, diskler ve S.M.A.R.T., hız testi, ağ, Entware işlemleri, yedekler, sağlık izleyici
api/, telegram/    qBittorrent WebUI API v2 ve Telegram Bot API için stdlib HTTP istemcileri
webapp/            Mini App sayfası (betikler, stil, simgeler, 17 dil); API'si handlers/miniapp/ içinde
locales/           17 dil dosyası        deploy/   S99qbot, systemd unit, güvenli güncelleyici      tests/   otomatik testler
```

<a id="lisans"></a>
# Lisans

[MIT Lisansı](LICENSE) altında yayımlandı © 2026 TheDarkRoot.

<a id="ekran-goruntuleri"></a>
# Ekran Görüntüleri

### 📱 Mini App

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2004.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2004.png" alt="Mini App: ana menü, torrentler ve torrent ayrıntıları" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2005.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2005.png" alt="Mini App: diskler, fotoğraf galerisi, gösterici ve klasör boyutları" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2006.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2006.png" alt="Mini App: sistem, disk sağlığı, hız testi ve trafik" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2007.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2007.png" alt="Mini App: bilgisayar, terminal, güvenlik ve ayarlar" width="100%"></a></p>

### 💬 Sohbet

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2001.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2001.png" alt="qBot: torrentleriniz, modeminiz ve bilgisayarınız tek bir Telegram sohbetinde" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2002.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2002.png" alt="qBot özellikleri: torrentler ve koruma" width="100%"></a></p>

<p align="center"><a href="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2003.png"><img src="https://raw.githubusercontent.com/TheDarkRoot/FileStore/master/Images/TheDarkRoot/Screenshots/qBot%20Tr%2003.png" alt="qBot özellikleri: sistem, dosyalar ve güvenlik" width="100%"></a></p>
