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
