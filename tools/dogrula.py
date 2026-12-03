"""Örnek çıktıları grammar'a karşı kontrol eder ve grammar'dan rastgele örnek üretir.

Çalıştırma (Python 3.10+, ek paket gerekmez):
    python3 tools/dogrula.py

ornekler/ kök dizinde olmalı (repoda yok, ayrıca kopyalanır).
"""
import json
import random
import sys
from pathlib import Path

from gbnf_testkit import matches, parse_gbnf, sample

ROOT = Path(__file__).resolve().parent.parent
grammar = parse_gbnf((ROOT / "grammars" / "demo-home.gbnf").read_text(encoding="utf-8"))


def compact(obj) -> str:
    # The model emits compact JSON: fixed key order, no spaces.
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def check(path: Path, expected: bool) -> int:
    wrong = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        case = json.loads(line)
        text = compact(case["cikti"])
        ok = matches(grammar, text) == expected
        wrong += not ok
        label = case.get("istek") or case.get("neden")
        verdict = "kabul" if expected else "red"
        print(f"  [{'OK' if ok else 'HATA'}] {verdict:5} {label}\n         {text}")
    return wrong


print("Geçerli örnekler (grammar KABUL etmeli):")
errors = check(ROOT / "ornekler" / "gecerli.jsonl", True)
print("\nGeçersiz örnekler (grammar REDDETMELİ):")
errors += check(ROOT / "ornekler" / "gecersiz.jsonl", False)

print("\nGrammar'dan rastgele 5 çıktı (seed 7):")
rng = random.Random(7)
for _ in range(5):
    text = sample(grammar, rng)
    json.loads(text)  # every sample is valid JSON
    print("  " + text)

print(f"\nSonuç: {'hepsi doğru' if errors == 0 else f'{errors} hata'}")
sys.exit(1 if errors else 0)
