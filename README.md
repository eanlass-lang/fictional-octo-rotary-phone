# Günlük Kupon Sistemi

Her sabah 09:17'de günün maçlarını analiz eder ve Telegram'a iki mesaj gönderir:

- **⚽ Maç kuponları:** ⭐ Odak tekliler (Süper Lig + Bundesliga) · 🔴 Value tekliler · 🎯 Value ikili ·
  🟢 Banko / 🟡 Orta kombine (eğlencelik). Her seçimde "en az" oran: altındaysa oynama.
- **🚩 Korner kuponu:** %65 üstü en güvenli 3 korner seçimi + maç maç beklenen kornerler.

Gün içinde (yarım saatte bir, `kupon.intraday`):

- **📋 Maç önü:** kupon maçlarında ilk 11 açıklandı mı, düzenli oynayıp bugün ilk 11'de olmayanlar
  (ESPN), son haber başlıkları (Google News).
- **📊 Sonuçlar:** maç bitince skor ve korner ESPN'den alınır, kuponların tutup tutmadığı paylaşılır.
- **Oran düşüşü (CLV):** ertesi sabah kapanış oranları kaydedilir; özet satırında "oran düşen seçim %"
  görünür. %50'nin üstü robotun piyasadan önce doğru tarafı bulduğunu gösterir.

Strateji backtest'e dayanır (geleceği görmeyen kasa, `src/kupon/backtest`): kombineler zararda,
tekli oynamak ve en iyi oranı almak daha iyi; Süper Lig + Bundesliga iki dönemde de ~+%8 tekli ROI.
Asya handikabı test edildi, katkı vermediği için kuponlarda kapalı (`config.yaml`).

## Nasıl çalışır

1. **Sonuç kontrolü:** Dünkü kuponların sonuçları çekilir, tutma oranı ve ROI güncellenir (`data/history.json`).
2. **Fikstür:** Takip edilen liglerdeki günün maçları alınır (`config.yaml` → `leagues`).
3. **Oranlar, sakat ve cezalılar:** Bunlar API-Football'dan gelir. Oran olarak bahis şirketlerinin medyanı alınır ve marjı arındırılır.
4. **Model:** Son iki sezonun sonuçlarıyla Dixon-Coles modeli kurulur (şut verisi varsa hedef: yarı gol, yarı isabetli şuttan türetilen psödo-xG). Eksik oyuncular takımın hücum gücünü düşürür.
5. **Nihai olasılık:** logit ölçeğinde kalibre birleştirme: `s·logit(piyasa) + k·(logit(model) − logit(piyasa))`, pazar grubunda normalize (katsayılar `config.yaml` → `blend_coefs`). Değer = olasılık × oran − 1.
6. **Yorumlar:** Aday maçlar için Google News haberleri ve isteğe bağlı YouTube altyazıları toplanır. Claude bunları özetler ve yorumcuların hangi tercihi desteklediğini ya da hangisine karşı çıktığını çıkarır. Yorumcuların açıkça karşı çıktığı seçim kupona girmez.
7. **Kupon:** Her maç en fazla bir kuponda yer alır. Kriterler `config.yaml` → `coupons` altında.

## Kurulum (GitHub Actions)

Repo ayarlarında **Settings → Secrets and variables → Actions** altına şu sırları ekle:

| Secret | Nereden |
|---|---|
| `API_FOOTBALL_KEY` | https://dashboard.api-football.com (ücretsiz kayıt, 100 istek/gün) |
| `ANTHROPIC_API_KEY` | https://console.anthropic.com |
| `TELEGRAM_BOT_TOKEN` | Telegram'da @BotFather → `/newbot` |
| `TELEGRAM_CHAT_ID` | Bota bir mesaj at, sonra `https://api.telegram.org/bot<TOKEN>/getUpdates` adresindeki `chat.id` değeri |

Workflow her gün 09:17'de (Türkiye saati) çalışır. **Actions → Günlük kupon → Run workflow** ile elle de çalıştırabilirsin.

## Yerelde çalıştırma

```bash
pip install -r requirements.txt
export API_FOOTBALL_KEY=...  ANTHROPIC_API_KEY=...
PYTHONPATH=src python -m kupon.main --no-send            # bugün
PYTHONPATH=src python -m kupon.main --date 2026-12-06    # belirli bir gün
python -m pytest -q
```

## Notlar

- **İstek bütçesi:** Ücretsiz plan günde 100 istek veriyor. Sistem önbellek kullanır ve günde 95 isteği aşmaz. Lig sayısı artınca bütçe yetmezse Pro plana (~19$/ay) geçip `daily_request_budget` değerini yükselt.
- **Oranlar:** Kupondaki oranlar uluslararası piyasa oranlarıdır. İddaa oranları genelde daha düşük olur, ayrıca MBS kuralını da kontrol et.
- **YouTube:** Kanal eklemek için `config.yaml` → `commentary.youtube_channels` listesine kanal ID'sini yaz. YouTube bulut sunucularından altyazı isteğini engelleyebilir; o durumda sistem sadece haberlerle devam eder.
- **Garanti yok:** Hiçbir model kazancı garanti etmez. 1-2 ay boyunca `history.json`'daki ROI'yi izle ve eşikleri buna göre ayarla.
