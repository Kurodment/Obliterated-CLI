# Mimari (2.0)

```
 kullanıcı ─▶ ui/app.py ──submit──▶ controller.py ──▶ collab.py (Duo, parallel)
     ▲            ▲                       │                 │
     │            │ (kuyruk, 50 ms)       ▼                 ▼
     │          Bus ◀──── olaylar ──── team.py ──▶ providers/{claude,codex,local}.py
     │            │                                         │
     └─ ekran ◀───┘──▶ store.py (SQLite: mesaj, pano, ayar, kullanım)   procs.py (akış, durdurma)
```

## Katmanlar

- **bus.py**: Thread-safe olay yolu. Ajanlar ve orkestratörler yayın yapar, arayüz ve kayıt dinler. Olay türleri: `message`, `stream.start|delta|tool|end`, `board` (ajandan ajana), `agent` (panel durumu), `phase`, `notify`, `ui`. v1'deki `core.say = self.report` monkeypatch'inin yerini bu aldı.
- **providers/**: Her sağlayıcı aynı arayüzü uygular: `run(Request, Stream, Jobs) -> Reply`.
  - `claude.py`: `claude -p --output-format stream-json --include-partial-messages`. Metni token token gönderir, araç kullanımlarını tek satır olarak gösterir. Önbellek token'larını da sayar.
  - `codex.py`: `codex exec --json`. Komutları, dosya değişikliklerini ve mesajları olay olay akıtır. `/web` için üst düzey `--search` bayrağını kullanır (v1'de web araması hiç açılmıyordu).
  - `local.py`: Ollama (NDJSON) ve LM Studio (SSE) akışı. Ollama kapalıysa başlatır, `num_ctx` ayarlanabilir, geçmiş bağlam bütçesine göre kırpılır.
- **procs.py**: Alt süreçleri satır satır akıtır. Ajan bazında süreç ağacını öldürür (`taskkill /T`). Sonuç çağrı başına tutulur, paralel çağrılarda karışmaz.
- **team.py**: Bir ajan turunu çalıştırır: persona + rol + model ayarı + tasarruf bayrağı + akış + ölçüm.
- **collab.py**
  - `Duo`: worktree → plan (Claude, salt okunur, JSON) → görev bölme → uygulama → çapraz inceleme (JSON karar) → düzeltme turları → çalışma dalında commit + `.diff` → `/uygula` ile `git merge --squash`.
    - Görev sahiplerinin dosyaları ayrıksa Claude ve Codex aynı anda çalışır.
    - Her devir panoya yazılır.
    - Düşük önem dereceli bulgular onayı engellemez.
  - `parallel`: İki tur karşılıklı inceleme.
- **router.py**: İsteğe bağlı yerel sınıflandırıcı ve bağlam özetleyici. Hata olursa normal akışa döner.
- **controller.py**: Arayüzden bağımsız komut yönlendirme, kuyruk, durdurma ve ayarlar. Testler arayüz olmadan doğrudan bunu kullanır.
- **ui/**: Yalnızca olayları çizer. Akış güncellemeleri 50 ms'de bir toplu uygulanır. Proje seçme penceresi ayrı bir thread'de açılır (v1'de arayüzü donduruyordu).

## v1'den düzeltilenler

| v1 sorunu | 2.0 |
| --- | --- |
| Kaynak Git'te değildi, üç farklı kopyası vardı | Tek depo; `legacy/` altında v1 korunuyor |
| Streaming yoktu (`communicate()` bekliyordu) | Üç sağlayıcı da canlı akıyor |
| Ajanlar arası mesajlaşma yoktu | `board` olayları + SQLite `board` tablosu + yan panel |
| Dinamik görev dağıtımı yoktu | Planlayıcı görevleri sahip ve dosya bazında böler; dosyalar ayrıksa iş paralel yürür |
| `/otonom` yalnızca yamayı uyguluyordu | DUO + düzeltme turları + otomatik aktarım |
| `/web` araması açılmıyordu | `codex --search exec` |
| Ortak modun token kullanımı ölçülmüyordu, önbellek token'ları sayılmıyordu | DUO'daki her çağrı ölçülüyor, Claude maliyeti dahil |
| Proje seçici arayüzü donduruyordu | Ayrı thread'de açılıyor |
| Yerel model: 4096 bağlam, 6 mesaj, Ollama otomatik başlamıyordu | Ayarlanabilir bağlam (varsayılan 8192), bütçeye göre kırpma, Ollama otomatik başlatma, akış |
| `manager.get()` `None` döndüğünde çöküyordu | Açık hata mesajı |
| `--check` Türkçe karakterde çöküyordu (cp1252) | stdout UTF-8 |
| Hiç test yoktu | Sağlayıcı ayrıştırıcıları, DUO akışı, denetleyici ve arayüz testleri (pytest + Textual pilot) |

## Codex incelemelerinden sonra

2.0 temeli, Codex'e (Clodex köprüsü üzerinden) üç tur inceletildi. Clodex o zamandan beri projeden çıkarıldı: çok yavaştı (tur başına ~20 dk), Codex kotasını hızla tüketti ve denetim reddedince Codex'i doğrudan proje klasöründe düzeltme yapmak üzere kendiliğinden başlattı. DUO, bu işi daha ucuza ve her adımı ekranda göstererek yapıyor. İncelemelerde bulunup düzeltilenler:

- **Kontrolsüz aktarım:** `/uygula` artık kirli veya hazırlanmış değişiklik içeren bir projeyi reddediyor. `git merge --squash` çıkış kodunu kontrol ediyor. Hata olursa çalışmayı "uygulandı" diye işaretlemiyor ve worktree'yi silmiyor.
- **İnceleme bütünlüğü:**
  - Diff, kaydedilen başlangıç commit'ine göre alınıyor. Böylece ajanın kendi commit'leri de incelemeye giriyor.
  - Onay, incelenen tam ağaç hash'ine bağlı. Dal sonradan değişirse aktarım reddediliyor.
  - Büyük diff'ler kesilmiyor, parçalar halinde inceleniyor.
- **Karar doğrulaması:** Yalnızca JSON `true` ve engelleyici olmayan bulgular onay sayılıyor. `"false"` metni, `critical` veya bilinmeyen önem dereceleri onayı engelliyor. Bozuk biçim çalışmayı çökertmiyor.
- **İzolasyon:** Yönlendiricinin DUO'dan saptırdığı istekler salt okunur çalışıyor. Claude'un yazma modunda genel kod çalıştırma izni yok (Windows'ta sandbox yok). `/clodex` salt okunur modu dinliyor. Otonom aktarım öncesinde durdurma ve izin tekrar kontrol ediliyor.
- **Hata görünürlüğü:**
  - Codex'te `turn.failed`, `turn.completed` eksikliği veya sıfırdan farklı çıkış kodu, önceden metin gelmiş olsa bile hata sayılıyor.
  - Claude'da sıfırdan farklı çıkış kodu hata sayılıyor.
  - Yarıda kalan DUO çalışması `failed` / `stopped` olarak kaydediliyor; worktree'nin yeri bildiriliyor.
- **İptal ve bellek:** Yerel model HTTP'si yardımcı thread'de okunuyor; `/durdur` 0,2 saniyede etkili oluyor. Süreç çıktısının bellekte tutulan kısmı sınırlı.
- **Derleme:** `build.ps1` her adımın çıkış kodunu kontrol ediyor ve eski bir exe'yi test etmiyor.
- **Claude izolasyonu:** `--tools` ile kullanılabilir araçlar daraltılıyor (yazma modunda kabuk yok). MCP sunucuları ve hook'lar her zaman kapalı (`--strict-mcp-config`, `--disallowedTools mcp__*`, `disableAllHooks`). Windows 8.3 kısa yolları uzun yola çevriliyor, çünkü Claude'un izin kontrolü kısa yolları reddediyor.
- **Test devri:**
  - Claude bir dosyayı değiştirdiyse, incelemeden önce Codex planlanan testleri son hal üzerinde çalıştırıyor ve sonucu JSON olarak raporluyor.
  - Başarısız test onayı engelliyor. Çalıştırılamayan test (Codex'in Windows sandbox'ı çoğu zaman yorumlayıcı başlatamıyor) yalnızca uyarı veriyor ve otomatik aktarımı engelliyor.
- **Aktarım:**
  - İncelenen commit kimliği birleştiriliyor (`--no-overwrite-ignore`).
  - İzlenmeyen veya yoksayılan yerel dosyaların üzerine yazılmıyor. Windows'ta harf duyarsız karşılaştırma yapılıyor.
  - Otomatik aktarım başarısız olsa bile çalışma onaylı kalıyor.
- **Yerel model iptali:** Okuma `http.client` ile yapılıyor. `/durdur` soket tanıtıcısını kapatıyor; bu hem yanıt başlıklarını hem gövdeyi beklerken çalışıyor ve okuyucu thread'i de sonlanıyor.
