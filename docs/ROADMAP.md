# Yol haritası

## Bitti (2.0-dev)

- **P0:** Git deposu, paket yapısı, testler, build scripti, v1 hatalarının düzeltilmesi
- **P1:** Streaming, canlı ajan paneli, siyah / koyu kırmızı / beyaz tema
- **P2 (temel):** DUO orkestratörü, ajan panosu, dinamik görev bölme, dosyaları ayrık görevlerde paralel uygulama
- **P3 (temel):** Açılıp kapanabilen yerel yönlendirici ve özetleyici, tasarruf modu, maliyet ölçümü

## Sıradakiler

1. **Codex Windows sandbox'ında test çalıştırma.** İlk canlı denemede Codex `workspace-write` sandbox'ı içinde Python'u çalıştıramadı; testi inceleme sırasında Claude çalıştırdı. Testleri DUO'nun kendisi worktree'de çalıştırıp sonucu iki ajana vermeli.
2. **Kullanıcı müdahalesi.** Çalışan bir DUO'ya mesaj enjekte etmek (ör. "@codex şu dosyaya dokunma"). Bu mesaj panoya düşmeli ve bir sonraki ajan turuna eklenmeli.
3. **Oturum sürekliliği.** Claude `--resume` ve Codex `exec resume` ile ajanların kendi oturumlarını korumak. Böylece düzeltme turlarında bağlam baştan gönderilmez, maliyet düşer.
4. **Paralel worktree.** İki ajanı ayrı worktree'lerde çalıştırıp çakışmaları birleştirme adımında çözmek.
5. **Hafıza (Hermes Agent'tan esinlenme).** Proje bazında `MEMORY.md` ve `USER.md`; ajanların öğrendiklerini kaydettiği, oturumlar arasında yüklenen kalıcı hafıza. Tekrarlayan işler için "skills" klasörü.
6. **Model / sağlayıcı ekranı.** Modelleri seçme, test etme ve kota/maliyet limiti belirleme.
7. **Checkpoint / geri alma.** Her DUO turunda worktree commit'i; `/geri al N`.
8. **İzin sistemi.** Ajan başına araç ve komut izinleri.
9. **Dil desteği.** Türkçe / İngilizce arayüz.
10. **Otomatik güncelleme.** GitHub Releases üzerinden.
