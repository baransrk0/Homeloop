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
| Tek cihaz kelimesi, oda yok, iki cihaza uyuyor ("Panjuru kapat") | Sadece `clarify` (bu iki cihaz arasında) |
| Diğer durumlar | Sadece isteğe uyan cihazlar yazılabilir; sensörler (otomasyon tetikleyicileri), `clarify` ve `reject` kalır. İstek bir süre söylemiyorsa ("5 dakika", "yarım saat") trigger'larda `"for"` yazılamaz |

`--no-check` kontrolü kapatır (tam grammar ile karşılaştırma için).

### Ev durumu (state)

Evin anlık durumu, bit-packing rehberindeki gibi tek bir byte vektöründe tutulur (`demo/state.py`, ayrıntılar `docs/state-bitpacking.md`): byte 0 şema sürümü, sonra ON / OPEN / MOTION / ALARM / LOCKED bitboard'ları (cihaz başına bir bit), sonra parlaklık, sıcaklık, konum gibi değerlerin slot'ları. Genişletilmiş ev 85 byte tutar (aynı durum JSON olarak 1.842 byte). Düzen de grammar gibi cihaz kaydından üretilir.

```bash
./start.sh --state homes/demo-home-extended.state.yaml     # komutları duruma karşı kontrol et
./start.sh --state homes/demo-home-extended.state.yaml --show-state   # byte düzeni, hex, okunur metin
```

`--state` ile model çıktısından sonra bir çözücü çalışır: zaten istenen durumdaki cihazın komutu atlanır, aynı alana farklı değer yazan iki komut varsa hiçbiri uygulanmaz, geri kalan yazılır ve yeni durum okunur. Model durumu görmez (takım kararı, 2026-12-16): çıktısı kod tarafında durumla karşılaştırılır, karar orada verilir. `--state-in-prompt` isteğin ilgili cihazlarının durumunu prompt'a ekler, sadece karşılaştırma için. `--batch`'te `state` alanı olan bir vaka o durumda çalışır.

Diğer modlar (seçenekler `demo/cli.py`'ye aynen geçer):

```bash
./start.sh --batch demo/cases.jsonl              # 35 test isteği: tür / işlem / cihaz / tam JSON doğruluğu
./start.sh --batch demo/cases.jsonl --no-check   # istek kontrolü kapalı
./start.sh --batch demo/cases.jsonl --zero-shot  # prompt'ta örnek olmadan
./start.sh --batch demo/cases.jsonl --no-grammar # grammar kapalı, karşılaştırma için
./start.sh --show-prompt                         # modele giden prompt'u göster
./start.sh --help                                # tüm seçenekler
```

Başka bir GGUF denemek için: `HOMELOOP_MODEL=/yol/model.gguf ./start.sh`. Test isteklerini `demo/cases.jsonl`'a ekleyebilirsin (satır başına `{"query": ..., "expected": {...}}`); bizim yazmadığımız istekler en değerli olanlar.

### Durumlu değerlendirme

`demo/state_cases.jsonl`'daki her istek iki farklı ev durumuyla gelir ("Salon ışığını tersine çevir": ışık açıkken kapat, kapalıyken aç). Her vaka kendi durumunda çalışır ve bir ölçüt daha alır: `state`, yani modelin cevabı evi beklenen komutla aynı duruma getiriyor mu (ikisi de çözücüden geçer).

```bash
./start.sh --batch demo/state_cases.jsonl                    # (a) model durumu görmez
./start.sh --batch demo/state_cases.jsonl --state-in-prompt  # (b) ilgili cihazların durumu prompt'ta
```

İlk ölçüm (2026-12-11, Qwen3-4B, kontrol açık): `state` (a) 11/24, (b) 13/24.

### Toggle

Durumu görmeyen model "açıksa kapat, kapalıysa aç" isteğine doğru `turn_on` / `turn_off` yazamaz: ya iki dalı birden yazar (çözücü çelişki diye reddeder), ya hep aynı yönü seçer, ya da isteği otomasyona çevirir. Ev kaydında `features: [toggle]` açıkken grammar'a `toggle` (ışık, priz/röle, fan, panjur, medya oynatıcı, iki modlu klima) ve `media_play_pause` eklenir: model sadece "tersine çevir" der, yönü çözücü bitten okur. Kilitte toggle yok. İstek kontrolü toggle'ı sadece istek yönü duruma bırakıyorsa sunar ("tersine", "değiştir", iki "-sa/-se" dalı); yoksa düz "aç" bile çalışan bir pompayı kapatabilirdi.

Qwen3-1.7B, kontrol açık, `--ctx 4096` (2026-12-16):

| | Toggle yok | Toggle |
|---|---|---|
| `state_cases.jsonl`: doğru son durum | 7/24 | 15/24 |
| `state_cases.jsonl`: iki durumda da doğru | 1/12 | 6/12 |
| `cases.jsonl`: tam | 34/35 | 33/35 |

Toggle'a uygun 7 istekten iki durumda da doğru olan 0'dan 5'e çıktı (kalan: müzikte `media_play_pause` yerine `media_player.toggle`, panjurda konum). Kontrolün işaret kelimeleri ve prompt bu istekler göz önündeyken yazıldı; adil bir sayı için başkalarının yazdığı yeni toggle istekleri gerekiyor.

### Grup ve durum filtresi

"Açık olan ışıkları kapat" isteğinde durumu görmeyen model hangi ışıkların açık olduğunu bilemez; tüm ışıkları saymaya çalışır ama bir komutta en fazla 4 eylem olabilir (evde 12 ışık var). Ev kaydında `features: [group]` açıkken model tek bir grup eylemi yazar: `{"op":"light.turn_off","entity":"all","only":"on"}`. Çözücü bunu istek kontrolünün bulduğu cihazlar (istekteki cihaz türü ve oda) ile, `only` varsa o durumdaki cihazlarla açar; 4 eylem sınırı yok. Grup cihaz türüne bağlı olduğu için "prizleri kapat" fırını ya da ana şalteri kapsamaz. İstek kontrolü grubu sadece "tüm/bütün/hepsi" ya da "... olan / ... kalan" varsa sunar; kontrol kapalıyken (`--no-check`) grup reddedilir.

`state_cases.jsonl`'a 4 filtre isteği daha eklendi (16 istek, 32 vaka). Qwen3-1.7B, kontrol açık, toggle açık, `--ctx 4096` (2026-12-16):

| | Grup yok | Grup |
|---|---|---|
| `state_cases.jsonl`: doğru son durum | 16/32 | 24/32 |
| `state_cases.jsonl`: iki durumda da doğru | 6/16 | 11/16 |
| `cases.jsonl`: tam | 33/35 | 33/35 |

Filtre tipindeki 7 istekten iki durumda da doğru olan 1'den 6'ya çıktı. Kalan: "Açık olan ışıkları yüzde 50 yap"ta model `"only":"on"` yazmıyor, kapalı ışıkları da açıyor. Sınır: "açık ışıkları" gibi "olan/kalan" geçmeyen bir ifadede grup sunulmaz. Yeni istekleri biz yazdık; aynı uyarı geçerli.

### Durum soruları

"Ön kapı kilitli mi?", "Hangi ışıklar açık?", "Mutfakta gaz kaçağı var mı?" gibi sorularda model sadece neyin sorulduğunu yazar (`features: [query]`): `{"kind":"query","entity":"lock.front_door"}`, ya da istekteki cihazların hepsi için `{"kind":"query","entity":"all","only":"on"}`. Cevabı kod durumdan okur (`demo/query.py`), model uyduramaz: "Ön kapı kilidi: kilitli.", "Açık olanlar (3): Salon ışığı, …". Açık/kapalı sensörler (hareket, kapı, gaz) de sorulabilir; sıcaklık gibi sayısal okumalar durum vektöründe olmadığı için henüz sorulamaz. İstek kontrolü soruyu "mı/mi/mu/mü", "kaç", "hangi" ile tanır; "kapatır mısın?" komut olarak kalır. Etkileşimli modda cevap `--state` ile basılır.

```bash
./start.sh --batch demo/query_cases.jsonl        # 10 soru + 1 kibar komut
```

Toggle, grup ve soru kuralları ile örnekleri prompt'a sadece istek kontrolü o özelliği o istek için sunduysa eklenir (system prompt'un sonuna, sabit kısım önbellekte kalır). Hepsi her istekte dururken küçük model düz isteklerde de kayıyordu ("yüzde 30'a düşür"de önce kapatıp sonra açtı); şimdi işaret kelimesi olmayan bir istek özelliksiz evin prompt'unu birebir görür.

Qwen3-1.7B, `--ctx 4096` (2026-12-16), toggle + grup + soru açık:

| | Özellikler yok | Hepsi |
|---|---|---|
| `cases.jsonl`: tam | 34/35 | 34/35 |
| `state_cases.jsonl`: doğru son durum | — (16 istekte ölçülmedi) | 26/32 |
| `state_cases.jsonl`: iki durumda da doğru | — | 12/16 |
| `query_cases.jsonl`: tam | — | 11/11 |

Soruları biz yazdık.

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
| `homes/lexicon.yaml` | Kontrolün cihaz/oda/eylem kelimeleri (Türkçe + İngilizce) |
| `demo/cases.jsonl` | Batch modu için 35 test isteği ve beklenen çıktıları |
| `demo/state_cases.jsonl` | Durumlu test: 12 istek, her biri farklı komut gerektiren iki ev durumuyla (24 vaka) |
| `tests/test_check.py` | İstek kontrolünün testleri |
| `demo/state.py` | Ev durumu: bit-packed vektör, çözücü (no-op / çakışma), okunur metin, XOR fark |
| `homes/demo-home-extended.state.yaml` | `--state` için örnek durum |
| `docs/state-bitpacking.md` | Bit-packing rehberinin bu evdeki uygulaması ve açık soruların cevapları |
| `tests/test_state.py` | Durum ve çözücü testleri (rehberin örnek byte'ları dahil) |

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
