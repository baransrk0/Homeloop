# HomeLoop: GBNF grammar örneği

Küçük dil modelinin (SLM) akıllı ev komutu üretirken **sadece geçerli JSON** yazabilmesi için kullandığımız grammar'ın bir örneği. Grammar elle yazılmadı; evin cihaz kaydından (`homes/demo-home.yaml`) otomatik üretildi.

## Hızlı başlangıç: demoyu çalıştır

Demo, yazdığın Türkçe isteği yerel bir küçük modele (varsayılan: Qwen3-1.7B) gönderir; modelin çıktısı genişletilmiş evin grammar'ı (`grammars/demo-home-extended.gbnf`) ile kısıtlanır. Amaç, modelin komutları (çıktı türü, işlem, cihaz) ayırt edip edemediğini görmek.

macOS veya Linux'ta (Windows'ta WSL ile):

```bash
git clone https://github.com/baransrk0/Homeloop.git
cd Homeloop
./start.sh
```

`start.sh` ilk çalıştırmada:

1. Python 3.10+ ve llama.cpp'nin `llama-server`'ını kontrol eder (yoksa `brew install llama.cpp` ile kurmayı önerir),
2. `.venv` oluşturup PyYAML'ı kurar,
3. modeli (Qwen3-1.7B, 1,3 GB) Hugging Face'ten `models/` klasörüne indirir ve SHA-256 ile doğrular.

Sonraki çalıştırmalar doğrudan demoyu açar. Makinede ~1,5 GB boş RAM yeterli; GPU gerekmez.

```
homeloop> yatak odası ışığını kapat ve kombiyi 20 derece yap
  check: yatak odası→bedroom · ışığını→light · kombiyi→combi_boiler ⇒ only light.bedroom, climate.combi_boiler
{"kind":"command","actions":[{"op":"light.turn_off","entity":"light.bedroom"},{"op":"climate.set_temperature","entity":"climate.combi_boiler","params":{"temperature":20}}]}
  command: light.turn_off → light.bedroom (Yatak odası ışığı); climate.set_temperature → climate.combi_boiler (Kombi (kalorifer)) {"temperature":20}
  0.62 s · 42 tokens
homeloop> salondaki buzdolabını kapat
  check: no refrigerator ("buzdolabını") in the living_room ("salondaki") in this home ⇒ reject (unsupported_device)
{"kind":"reject","reason":"unsupported_device"}
```

### İstek kontrolü

Grammar tek başına sadece biçimi garanti eder: evdeki her cihaz her istek için yazılabilir, yani "salondaki buzdolabını kapat" isteği geçerli ama yanlış bir `switch.oven` komutuna dönüşebilir. Bu yüzden her istek modele gitmeden önce bir kontrolden geçer (`demo/check.py`). Kontrol, istekteki cihaz, oda ve eylem kelimelerini bulur (`homes/lexicon.yaml`, Türkçe ve İngilizce, Türkçe karakter olmadan da çalışır) ve grammar'ı o isteğe göre daraltır:

| İstek | Kontrolün kararı |
|---|---|
| Evde olmayan cihaz/oda ("kahve makinesi", "garaj"), sadece sensör olan cihaz ("buzdolabı"), odada olmayan cihaz ("salondaki fırın") | Sadece `reject` (`unsupported_device`) yazılabilir |
| Evle ilgili hiçbir kelime yok ("Yarın hava nasıl olacak?") | Sadece `reject` (`out_of_scope`) |
| Yüzde veya derece değeri hiçbir aday cihazın aralığına girmiyor ("Salon ışığını yüzde 150 yap", "Kombiyi 35 dereceye çıkar"). Grammar bu değeri sessizce 15'e, 30'a keserdi | Sadece `reject` (`unsupported_device`). İstekte sensör varsa sayı bir eşik olabilir, kontrol edilmez |
| Durum sorusu ("Kapı kilitli mi", "Işıklar açık mı?") | Sadece `reject` (`out_of_scope`): henüz soru türü yok. Önceden "açık" kelimesi "aç" sanılıp ışık açılabiliyordu |
| Eylem var ama cihaz ya da oda yok ("Her şeyi kapat", "Evi kapat") | Model çağrılmaz, sorulur: neyi? |
| Cihaz ya da oda var ama ne tanınan bir eylem kelimesi ne bir değer var ("Işığı fişekle", "Salon ışığını zıpla"; liste `homes/lexicon.yaml` → `actions`) | Model çağrılmaz, sorulur: "fişekle" ne demek? Model aksi halde bazen reddediyor, bazen ışığı yüzde 100 açıyordu |
| Göreli değişiklik, değer yok ("Işıkları kıs", "biraz azalt") | Model çağrılmaz, "ne kadar?" diye sorulur. Model state görmediği için değeri hesaplayamaz; MASSIVE'de "ışıkları kıs" ışıkları kapatıyordu |
| Renk ("Işıkları maviye çevir") | Sadece renkli ışıklar aday kalır; odada yoksa `reject`. Aksi halde grammar renk yazdırmadığı için model beyaz ışığa yüzde 100 parlaklık yazıyordu |
| Oda ve eylem var, cihaz yok ("Yatak odasını kapat") | Odadaki, eylemi yapabilen cihazlar arasında `clarify`. Model aksi halde odadan bir cihaz tahmin ediyordu (panjuru kapattı) |
| Tekil cihaz kelimesi, oda yok, eylemi yapabilen iki ya da daha fazla cihaz var ("Işığı kapat": 12 ışık, "Kapıyı aç": kilit ya da kapı açıcı; "Kapıyı kilitle" sadece kilide uyar, sorulmaz) | Sadece `clarify` (bu cihazlar arasında). İstekteki diğer cihazlar cevaptan sonra geri gelir ("Işığı aç ve klimayı kapat"). Model aksi halde ışığı tahmin ediyor, kapının kilidini sormadan açıyordu |
| Diğer durumlar | Sadece isteğe uyan cihazlar yazılabilir; sensörler (otomasyon tetikleyicileri), `clarify` ve `reject` kalır. İstek bir süre söylemiyorsa ("5 dakika", "yarım saat") trigger'larda `"for"` yazılamaz |

Soru sorulduğunda sistem cevabı bekler (`demo/dialog.py`). Cevap modele gitmez, seçeneklerle eşleştirilir: oda adı ya da numara ("salon", "2") cihazı seçer, eylem kelimesi ("kapat") bilinmeyen kelimenin yerine geçer, "iptal" soruyu kapatır. Cihaz ya da oda adı geçen bir cevap ("Televizyonu aç") yeni bir istek sayılır; iki kez eşleşmeyen cevap da yeni istek olur. Bekleyen soru sadece oturumda tutulur, LLM'e gönderilmez.

```
homeloop> ışığı fişekle
  "fişekle" ne demek? Örneğin: aç, kapat, ayarla, yap. (iptal: vazgeç)
homeloop> kapat
  Hangisi? 1) Salon ışığı  2) Salon RGB şerit LED  3) Mutfak ışığı  ...  12) Bahçe aydınlatması
homeloop> salon
  Hangisi? 1) Salon ışığı  2) Salon RGB şerit LED
homeloop> 1
{"kind":"command","actions":[{"op":"light.turn_off","entity":"light.living_room"}]}
```

`--no-check` kontrolü kapatır (tam grammar ile karşılaştırma için).

Diğer modlar (seçenekler `demo/cli.py`'ye aynen geçer):

```bash
./start.sh --batch demo/cases.jsonl              # 35 test isteği: tür / işlem / cihaz / tam JSON doğruluğu
./start.sh --dialogs demo/dialog_cases.jsonl     # 36 çok turlu konuşma: soru, cevap, iptal, son komut
./start.sh --batch demo/cases.jsonl --no-check   # istek kontrolü kapalı
./start.sh --batch demo/cases.jsonl --zero-shot  # prompt'ta örnek olmadan
./start.sh --batch demo/cases.jsonl --no-grammar # grammar kapalı, karşılaştırma için
./start.sh --show-prompt                         # modele giden prompt'u göster
./start.sh --help                                # tüm seçenekler
```

Başka bir GGUF denemek için: `HOMELOOP_MODEL=/yol/model.gguf ./start.sh`. Test isteklerini `demo/cases.jsonl`'a ekleyebilirsin (satır başına `{"query": ..., "expected": {...}}`); bizim yazmadığımız istekler en değerli olanlar.

### Sonuçları incele ve elle dene (TUI)

`demo/tui.py` eval raporlarını terminalde açar (Textual, `pip install -r requirements-dev.txt`). Üç rapor türünü okur: `--batch --out`, `--dialogs --out` ve `tools/massive_eval.py` çıktısı.

```bash
python3 demo/tui.py                                    # sadece Dene sekmesi
python3 demo/tui.py yeni.json                          # raporu gez
python3 demo/tui.py yeni.json --compare eski.json      # durumu değişen satırlar (ör. wrong → act_ok)
```

- **Results:** `/` ile filtrele; kelimelerin hepsi geçmeli, `-kelime` hariç tutar (`wrong lightdim`, `missed -coffee`). Seçili satırın yanında kaydın tamamı ve isteğin bugünkü koddaki check kararı görünür.
- **Compare:** iki raporda durumu değişen satırlar, iki kayıt yan yana.
- **Try:** istek yaz; check kararı hemen görünür, model gerekiyorsa cevabı ve takip sorusu gelir. `t` seçili satırın isteğini burada çalıştırır.
- `s` seçili satırı (ya da son denemeyi) `edges.jsonl`'a ekler (`--edges` ile başka dosya). Satırda `expected` yoktur: doğru cevap kararlaştırılınca elle yazılıp `demo/cases.jsonl`'a taşınır.

llama-server ilk model isteğinde başlar ve TUI kapanınca durur; sadece rapor gezerken model hiç yüklenmez. `--model`, `--server` gibi seçenekler `demo/cli.py` ile aynıdır.

### Model karşılaştırması

35 test isteği, aynı prompt, grammar açık, Q4_K_M (2026-12-04). "Tam" = JSON'un tamamı doğru.

| Model | Boyut | Kontrol açık: tür / cihaz / tam | Kontrol kapalı: tam |
|---|---|---|---|
| **Qwen3-1.7B** (varsayılan) | 1,3 GB | 35/35 · 29/29 · **33/35** | 24/35 |
| Qwen2.5-1.5B-Instruct | 1,0 GB | 35/35 · 29/29 · 31/35 | 21/35 |
| Qwen3.5-2B | 1,3 GB | 34/35 · 26/29 · 30/35 | 28/35 |

İlk 31 istekte kontrolsüz denenen diğerleri: Llama-3.2-1B 10/31, Gemma-3-1B 3/31, LFM2-1.2B 3/31, Qwen2.5-0.5B 3/31, Kumru-2B 2/31 (Türkçe için eğitilmiş, ama İngilizce talimatlı JSON görevinde neredeyse her isteği reddediyor). Kontrol, bu test istekleri göz önündeyken yazıldı; gerçek başarıyı görmek için yeni istekler gerekiyor.

Testler (model gerekmez): `.venv/bin/python -m pip install -r requirements-dev.txt && .venv/bin/python -m pytest tests/`

## Dosyalar

| Dosya | Ne |
|---|---|
| `homes/demo-home.yaml` | Örnek ev: 2 ışık, ön kapı kilidi, yatak odası termostatı (5–35 °C, sadece `off`/`heat`), fırın prizi |
| `homes/demo-home-extended.yaml` | Genişletilmiş ev: 73 cihaz, 10 oda + tüm ev |
| `grammars/demo-home.gbnf` | Bu eve özel üretilmiş GBNF grammar (llama.cpp formatı) |
| `grammars/demo-home-extended.gbnf` | Genişletilmiş ev için `tools/grammar_gen.py` ile üretilen grammar |
| `ornekler/gecerli.jsonl` | Grammar'ın kabul ettiği 13 örnek çıktı, Türkçe istekleriyle (repoda yok, kök dizine kopyalanır) |
| `ornekler/gecersiz.jsonl` | Grammar'ın reddettiği 9 örnek, nedenleriyle (repoda yok, kök dizine kopyalanır) |
| `tools/grammar_gen.py` | Grammar üretici v2 (cihaz kaydı YAML → GBNF) |
| `tools/dogrula.py` | Örnekleri grammar'a karşı kontrol eder ve grammar'dan rastgele çıktı üretir |
| `tools/gbnf_testkit.py` | Testlerde kullandığımız küçük GBNF parser/matcher (ek paket gerektirmez) |
| `docs/homeloop-grammar-ornegi.pdf` | Grammar örneğinin yazılı anlatımı |
| `start.sh` | Demoyu kurar ve başlatır (Python/llama.cpp kontrolü, `.venv`, model indirme) |
| `demo/cli.py` | Demo CLI: etkileşimli mod ve `--batch` ölçüm modu |
| `demo/prompt.py` | Modele giden prompt: kurallar, cihaz listesi, örnekler |
| `demo/check.py` | İstek kontrolü: grammar'ı her istek için daraltır |
| `demo/dialog.py` | Sorulan sorunun cevabını eşleştirir (hangi cihaz, bilinmeyen kelime ne demek, neyi) |
| `demo/dialog_eval.py`, `demo/dialog_cases.jsonl` | Çok turlu eval: her turda beklenen soru ya da çıktı |
| `homes/lexicon.yaml` | Kontrolün cihaz/oda/eylem kelimeleri (Türkçe + İngilizce) |
| `demo/cases.jsonl` | Batch modu için 35 test isteği ve beklenen çıktıları |
| `demo/tui.py`, `demo/reports.py` | Rapor gezme, karşılaştırma ve elle deneme arayüzü (Textual) |
| `tools/massive_eval.py` | MASSIVE tr-TR iot üzerinde davranış eval'i (veri repoda değil, nasıl indirileceği dosyada) |
| `tests/test_check.py`, `tests/test_dialog.py` | İstek kontrolünün ve takip sorusunun testleri |
| `tests/test_reports.py`, `tests/test_tui.py` | Rapor okuma ve TUI testleri (TUI'ye sahte model verilir) |

## Nasıl çalışır

**GBNF** (GGML BNF), llama.cpp'nin context-free grammar formatı. Model metni token token üretirken llama.cpp her adımda grammar'a uymayan token'ların olasılığını sıfırlar (**constrained decoding**). Böylece model, cihaz listesinde olmayan bir şeyi ya da yanlış yapıdaki bir JSON'u fiziksel olarak yazamaz.

Grammar'ın kökü dört çıktı türü:

```
root ::= command | automation | clarify | reject
```

Her domain sadece kendi servislerini ve evdeki kendi cihazlarını görür:

```
lock-unlock ::= "{\"op\":\"lock.unlock\",\"entity\":" lock-entity "}"
lock-entity ::= "\"lock.front_door\""
climate-bedroom-temperature ::= "5" | "6" | ... | "35"
climate-bedroom-hvac-mode ::= "\"off\"" | "\"heat\""
hour ::= [0-1] [0-9] | "2" [0-3]
```

## Grammar neyi garanti eder, neyi etmez

| Durum | Sonuç |
|---|---|
| Evde olmayan cihaz (`light.garage`) | Yazılamaz |
| Başka domain'in komutu (ışığa `lock.unlock`) | Yazılamaz |
| Cihaz aralığı dışında değer (45 °C) | Yazılamaz |
| Desteklenmeyen mod (`cool`) | Yazılamaz |
| Geçersiz saat (25:00) | Yazılamaz |
| Riskli ama aralık içindeki değer (5 °C) | **Yazılabilir**: risk kapısı karar verir |
| Anlam hatası (aynı seçeneği iki kez sunmak) | **Yazılabilir**: semantik kontrol yakalar |

`dogrula.py`'nin rastgele ürettiği ilk çıktı tam olarak sonuncuya örnek: `{"kind":"clarify","options":["light.kitchen","light.kitchen"]}`. Biçim olarak geçerli, anlam olarak değil. Grammar biçimi garanti eder, anlamı ve riski pipeline'ın sonraki katmanları kontrol eder.

## Çalıştırma

```bash
python3 tools/dogrula.py    # 22 örneği kontrol eder, 5 rastgele çıktı üretir
```

Gerçek bir modelle (llama.cpp ve herhangi bir `.gguf` model gerekir):

```bash
llama-completion -m <model.gguf> --grammar-file grammars/demo-home.gbnf -p "Turn on the kitchen light."
```

Grammar'ı yeniden üretmek (bu repoda, PyYAML gerekir):

```bash
python3 tools/grammar_gen.py homes/demo-home-extended.yaml > grammars/demo-home-extended.gbnf
```

`grammars/demo-home.gbnf` orijinal proje reposunda üretildi (`uv run python -m homeloop.grammar examples/demo-home.yaml`).

## Kaynak

- llama.cpp grammar dokümanı: https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md
