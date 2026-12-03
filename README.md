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
homeloop> Hafta sonu sabah 9da salon panjurunu aç
{"kind":"automation","triggers":[{"type":"time","at":"09:00","weekdays":["sat","sun"]}],"actions":[{"op":"cover.open_cover","entity":"cover.living_room_blind"}]}
  automation: when at 09:00 on sat,sun → cover.open_cover → cover.living_room_blind (Salon panjuru)
  1.55 s · 47 tokens · grammar ✓
```

Diğer modlar (seçenekler `demo/cli.py`'ye aynen geçer):

```bash
./start.sh --batch demo/cases.jsonl              # 31 test isteği: tür / işlem / cihaz / tam JSON doğruluğu
./start.sh --batch demo/cases.jsonl --zero-shot  # prompt'ta örnek olmadan
./start.sh --batch demo/cases.jsonl --no-grammar # grammar kapalı, karşılaştırma için
./start.sh --show-prompt                         # modele giden prompt'u göster
./start.sh --help                                # tüm seçenekler
```

Başka bir GGUF denemek için: `HOMELOOP_MODEL=/yol/model.gguf ./start.sh`. Test isteklerini `demo/cases.jsonl`'a ekleyebilirsin (satır başına `{"query": ..., "expected": {...}}`).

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
| `demo/cases.jsonl` | Batch modu için 31 Türkçe test isteği ve beklenen çıktıları |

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
