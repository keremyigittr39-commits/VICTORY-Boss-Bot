# VİCTORY Boss Katılım Takip Botu

Bu bot, belirlediğin Discord **ses kanalına** giren üyelerin boss katılımını otomatik takip eder.

## Nasıl sayıyor?

- Boss odasına ilk üye girdiğinde yeni bir **boss oturumu** açılır.
- Üye odaya girince giriş zamanı kaydedilir.
- Çıkınca içeride kaldığı süre kaydedilir.
- Aynı boss oturumunda çıkıp tekrar girerse süreleri birleştirilir.
- Bir üyenin o oturumdaki toplam süresi belirlediğin minimum sürenin üzerindeyse **1 katılım** sayılır.
- Oda tamamen boşaldıktan sonra belirlediğin `oturum_bosluk` süresi geçince oturum kapanır.
- Böylece aynı boss sırasında reconnect yapan biri 2-3 katılım yazdıramaz.
- Bot her gün ayarladığın saatte otomatik rapor gönderir.

## Komutlar

- `/bosskur` — Takip edilecek ses kanalını, rapor kanalını ve kuralları ayarlar.
- `/bossbugun` — Bugünkü katılım.
- `/boss15gun` — Son 15 gün.
- `/boss30gun` — Son 30 gün.
- `/bosssiralama gun:15` — İstediğin gün aralığı.
- `/bossuye @üye gun:15` — Tek üyenin katılımı.
- `/bossson` — Son boss oturumunu gösterir.
- `/bossdurum` — Anlık ayarlar ve odadaki üyeler.

## Windows kurulumu

1. Python 3.11 veya 3.12 kurulu olsun.
2. `KURULUM.bat` dosyasını çift tıkla.
3. Açılan `.env` dosyasına:
   - `DISCORD_TOKEN=...`
   - `GUILD_ID=...`
   bilgilerini yaz.
4. `BASLAT.bat` ile botu çalıştır.
5. Discord'da bir yönetici:
   `/bosskur`
   komutunu kullanıp Boss ses kanalını seçsin.

## Discord Developer Portal ayarları

Bot uygulamasını oluşturduktan sonra:

1. Bot tokenini al ve `.env` içine yaz.
2. **Server Members Intent** seçeneğini aç.
3. Botu sunucuya davet ederken `bot` ve `applications.commands` scope'larını kullan.
4. Botun en az şu izinleri olsun:
   - View Channels
   - Send Messages
   - Embed Links

Botun insanların sesini dinlemesine gerek yoktur. Sadece **ses kanalına giriş/çıkış durumunu** takip eder.

## Örnek 15 günlük sonuç

🥇 KeremYiğitTR — 27 katılım • 8 sa 42 dk  
🥈 PlayerTwo — 22 katılım • 6 sa 18 dk  
🥉 PlayerThree — 14 katılım • 4 sa 03 dk

## Veriler nerede?

Tüm kayıtlar `victory_boss.db` SQLite dosyasında tutulur. Bot yeniden başlasa da eski istatistikler silinmez.

> Not: Bot kapalıyken gerçekleşen Discord giriş/çıkış eventlerini geçmişe dönük öğrenemez. Kesintisiz takip için botun açık kalması gerekir.
