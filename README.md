# OBLITERATED CLI

Bir terminalde **Claude Code** ile **Codex**'i ekip arkadaşı gibi çalıştıran, yanlarına da kendi yerel modelini koyabildiğin çok ajanlı geliştirme ortamı.

Claude planlar ve işi böler. Codex uygular. Sonra birbirlerinin kodunu inceler, hataları birbirine bildirir ve düzeltirler. Bunların hepsi sen izlerken olur: her ajan yanıtını canlı yazar, ajanlar arası her mesaj panoda görünür.

![DUO akışı](docs/duo.svg)

## Modlar

| Mod | Ne yapar |
| --- | --- |
| **Duo** (varsayılan) | Claude planlar ve görevleri böler → Codex (ve gerekirse Claude) uygular → çapraz inceleme → düzeltme turları → onay. İş ayrı bir Git çalışma kopyasında yürür; `/uygula` diyene kadar projene dokunulmaz. |
| **Paralel** | İki ajan aynı anda inceler, sonra birbirinin raporunu değerlendirir. Dosya değiştirmez. |
| **Claude / Codex** | Tek ajan. `@claude ...` veya `@codex ...` ile de gönderilir. |
| **Yerel** | Ollama veya LM Studio'daki kendi modelin (ör. abliterated GGUF modelleri). |
| `/otonom` | Duo + en az 3 düzeltme turu + onaylanınca otomatik aktarım. |

## Ucuz çalışma

- **Güvenlik:** Claude Code'un Windows'ta sandbox'ı yok. Bu yüzden Claude yazma modunda dosya düzenleyebilir ama genel komut çalıştıramaz; testleri Codex kendi sandbox'ında çalıştırır. Onay incelenen tam ağaca bağlıdır; `/uygula` kirli bir projeye veya incelemeden sonra değişmiş bir dala aktarım yapmaz.
- **Tasarruf modu** (varsayılan açık): Claude çağrıları senin MCP sunucularını, genel ayarlarını ve skill'lerini yüklemez. Ölçüm: basit bir çağrı **0,49 $ → 0,03 $**. `/tasarruf kapa` ile tam yapılandırmaya dönersin.
- `/ayar codex efor low|medium|high`: Codex çağrılarının akıl yürütme eforu. Düşük efor kotayı çok daha az harcar.
- Testleri yalnızca Claude bir dosyaya dokunduğunda Codex ayrıca çalıştırır (Claude'un kabuğu yok). Codex kendi yazdığı kodun testini zaten kendi turunda çalıştırır.
- Planlayıcı en fazla 5 görev üretir ve uygulamayı mümkün olduğunca Codex'e verir. Ayrı bir "inceleme görevi" oluşturmaz, çünkü inceleme kendi adımında yapılır.
- **Yerel yönlendirici** (isteğe bağlı, `/yönlendir aç`): Ücretsiz yerel modelin isteği sınıflandırır (duo / claude / codex / yerel) ve uzun bağlamı özetler. Filtresiz yanıt gerektiren işleri yerel modele gönderir; bunu `/yönlendir yerel kapa` ile kapatabilirsin. Yerel model kapalıysa sessizce normal akışa döner.
- `/panel` oturum ve proje bazında token sayılarını ve Claude maliyetini gösterir.
- **Yerel testler** (`/testler aç`): DUO planındaki test komutlarını Codex yerine Obliterated çalışma kopyasında kendisi çalıştırır. Model çağrısı yapılmaz. Yalnızca `pytest`, `python -m pytest`, `npm test`, `cargo test`, `go test`, `dotnet test` gibi izinli komutlar çalışır. Boru, zincirleme, yönlendirme ve klasör dışına çıkan yollar reddedilir; her komutun 5 dakika sınırı vardır. Testler gerçekten geçince `/otonom` otomatik aktarım yapabilir.
- **Bütçe** (`/bütçe 0.50`): Claude'un bildirdiği maliyet bir görevde bu tutara ulaşınca sonraki çağrı yapılmaz. Codex maliyet bildirmediği için bu tutara sayılmaz. `/bütçe kapa` sınırı kaldırır.

- **Codex tasarruf modu** (`/tasarruf` ile birlikte, varsayılan açık): Codex çağrıları senin `~/.codex/config.toml` dosyandaki eklentileri ve MCP sunucularını yüklemez, uygulama özelliklerini (tarayıcı, bilgisayar kullanımı) kapatır. Modelin, efor ayarın ve sandbox modun korunur. Ölçüm: Codex'in her iç turu ~%20 daha az bağlam taşır.
- **Sayaç**: `/panel` ve yan panel, girişi "yeni" ve "önbellek" diye ayrı gösterir. Codex bir görevde kendi içinde 5–10 tur atar ve her turda bağlamı yeniden gönderir. Bu tekrarların %90'ı önbellekten gelir ve çok ucuzdur, bu yüzden toplam girişe bakıp korkma.

## MCP sunucuları (ör. Roblox Studio)

Ajanlar varsayılan olarak hiçbir MCP sunucusu yüklemez. `/mcp` Claude ve Codex ayarlarında tanımlı sunucuları listeler. `/mcp Roblox_Studio codex` yalnızca o sunucuyu yalnızca Codex'e açar; `claude` veya `ikisi` de seçilebilir, `kapa` kapatır.

- Araç tanımları her çağrıya eklenir. Roblox Studio Claude'a ~45k, Codex'e ~7k token ekler (Codex'te çoğu önbellekten gelir). En ucuzu Codex'e açmak.
- MCP araçları çalışma kopyasının dışında çalışır: örneğin Studio'yu doğrudan değiştirir ve `/uygula` beklemez. `/izin oku` iken MCP kapalıdır.

## Çalışırken müdahale

DUO veya paralel mod çalışırken `@codex şu dosyaya dokunma`, `@claude testleri de yaz` ya da ikisine birden `@ekip ...` yazabilirsin. Not panoya düşer ve o ajanın bir sonraki adımının başına eklenir. Görev bitene kadar iletilemeyen notlar sana bildirilir. Diğer mesajlar sıraya alınır.

## Kaydetme ve temizlik

- `/uygula` değişiklikleri projeye aktarır ama commit'lemez. Sonraki DUO son commit'ten başladığı için `/kaydet [mesaj]` ile commit'le. `/kaydet` izlenmeyen yeni dosyaları kendiliğinden eklemez; aktarılan dosyalar zaten hazırlanmış olur.
- `/kaydet otomatik aç`: Her başarılı aktarımdan sonra otomatik commit yapar.
- `/temizlik`: Eski DUO çalışma kopyalarını ve `obliterated/duo-*` dallarını siler. Henüz aktarılmamış son çalışma korunur.

## Dil

Ajanlar kendi aralarında İngilizce konuşur: plan, görev, rapor, inceleme ve yerel yönlendiriciye giden istekler. Modeller İngilizcede daha net ve daha ucuz çalışır. Sana giden her yanıt Türkçedir: tek ajan cevapları, yerel sohbet, DUO sonucu ve paralel incelemenin özeti. Panoda ajanların İngilizce yazışmasını canlı görürsün.

## Obliterated üslubu

`/persona aç|kapa`. Ajanlar doğrudan, kısa ve süssüz konuşur; birbirine dürüst geri bildirim verir. Bu yalnızca bir üslup katmanıdır: bulut modelleri sağlayıcılarının kurallarıyla çalışmaya devam eder. Filtresiz içerik isteyen işler için yerel model vardır.

## Kurulum

Gerekenler: Windows, Python 3.12, Git, [Claude Code](https://docs.claude.com/en/docs/claude-code) ve/veya [Codex CLI](https://github.com/openai/codex). İsteğe bağlı: Ollama, LM Studio. Codex PATH'te değilse yolunu `OBLITERATED_CODEX` ortam değişkeniyle ver.

```powershell
git clone https://github.com/Kurodment/Obliterated-CLI
cd Obliterated-CLI
py -3.12 -m venv .venv
.\.venv\Scripts\pip install -e ".[dev]"
.\.venv\Scripts\obliterated --check
.\.venv\Scripts\obliterated            # son projeyi veya demo projesini açar
.\.venv\Scripts\obliterated C:\yol\proje
```

Tek dosyalık exe: `scripts\build.ps1` (testleri çalıştırır, sonra `dist\Obliterated.exe` üretir). Kurmak için: `scripts\install.ps1`.

## Kısayollar

`Tab` mod · `F1` komutlar · `F2` proje · `F3` demo · `F4` panel · `F5` pano aç/kapa · `Ctrl+X` durdur · `↑` geçmiş · `Ctrl+Q` çık

Önemli komutlar: `/fark`, `/uygula`, `/kaydet`, `/temizlik`, `/bütçe`, `/testler`, `/pano`, `/durdur codex`, `/kuyruk`, `/tur 2`, `/rol codex test mühendisi`, `/ayar claude opus`, `/ayar yerel ctx 16384`, `/model`, `/izin oku`, `/not`, `/web`, `/terminal`, `/tasarruf`, `/persona`, `/yönlendir`. Tam liste için `/yardım`.

## Geliştirme

```powershell
.\.venv\Scripts\python -m pytest -q
```

Mimari: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) · Yol haritası: [docs/ROADMAP.md](docs/ROADMAP.md)

`legacy/` klasöründe, Codex ile yazılan 1.0 prototipi olduğu gibi saklanıyor.
