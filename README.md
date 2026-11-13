# HomeLoop: GBNF grammar örneği

Küçük dil modelinin (SLM) akıllı ev komutu üretirken **sadece geçerli JSON** yazabilmesi için kullandığımız grammar'ın bir örneği. Grammar elle yazılmadı; evin cihaz kaydından (`demo-home.yaml`) otomatik üretildi.

## Dosyalar

| Dosya | Ne |
|---|---|
| `demo-home.yaml` | Örnek ev: 2 ışık, ön kapı kilidi, yatak odası termostatı (5–35 °C, sadece `off`/`heat`), fırın prizi |
| `demo-home.gbnf` | Bu eve özel üretilmiş GBNF grammar (llama.cpp formatı) |
| `ornekler/gecerli.jsonl` | Grammar'ın kabul ettiği 13 örnek çıktı, Türkçe istekleriyle |
| `ornekler/gecersiz.jsonl` | Grammar'ın reddettiği 9 örnek, nedenleriyle |
| `dogrula.py` | Örnekleri grammar'a karşı kontrol eder ve grammar'dan rastgele çıktı üretir |
| `gbnf_testkit.py` | Testlerde kullandığımız küçük GBNF parser/matcher (ek paket gerektirmez) |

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
python3 dogrula.py          # 22 örneği kontrol eder, 5 rastgele çıktı üretir
```

Gerçek bir modelle (llama.cpp ve herhangi bir `.gguf` model gerekir):

```bash
llama-completion -m <model.gguf> --grammar-file demo-home.gbnf -p "Turn on the kitchen light."
```

Grammar'ı yeniden üretmek (proje reposunda):

```bash
uv run python -m homeloop.grammar examples/demo-home.yaml > demo-home.gbnf
```

## Kaynak

- llama.cpp grammar dokümanı: https://github.com/ggml-org/llama.cpp/blob/master/grammars/README.md
