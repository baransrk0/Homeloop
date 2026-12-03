"""Golden table for the request check (demo/check.py). No model needed.

Run: .venv/bin/python -m pytest tests/
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "demo")]

from check import Checker, fold  # noqa: E402
from gbnf_testkit import matches, parse_gbnf  # noqa: E402
from prompt import compact  # noqa: E402

HOME = yaml.safe_load((ROOT / "homes" / "demo-home-extended.yaml").read_text(encoding="utf-8"))
LEXICON = yaml.safe_load((ROOT / "homes" / "lexicon.yaml").read_text(encoding="utf-8"))
CHECKER = Checker(HOME, LEXICON)

# (request, decision, allowed action entities or None to skip that check)
GOLDEN = [
    # device + room
    ("Mutfak ışığını aç", "narrowed", ["light.kitchen", "light.kitchen_warning"]),
    ("Yatak odası ışığını yüzde 30'a düşür", "narrowed", ["light.bedroom"]),
    ("Salondaki şeridi mavi yap", "narrowed", ["light.living_room_strip"]),
    ("turn on the bathroom fan", "narrowed", ["fan.bathroom"]),
    # device only, no Turkish letters, softened stems
    ("muzigi durdur", "narrowed", ["media_player.music_system"]),
    ("Vantilatörü yüksek hıza al", "narrowed", ["fan.bedroom"]),
    ("ana elektriği kes", "narrowed", ["switch.main_power"]),
    # "aç" must not be read as a device
    ("Televizyonu aç", "narrowed", ["media_player.living_room_tv"]),
    # two clauses: the room belongs to the first device only
    ("Salon ışığını kapat ve fırını kapat", "narrowed",
     ["light.living_room", "light.living_room_strip", "switch.oven"]),
    ("yatak odası ışığını kapat ve kombiyi 20 derece yap", "narrowed", ["light.bedroom", "climate.combi_boiler"]),
    # automation: the sensor word does not narrow the actions away
    ("buzdolabı kapısı açık kalınca alarmı çaldır", "narrowed", None),
    ("mutfakta gaz kaçağı olursa vanayı kapat", "narrowed", ["valve.kitchen_gas"]),
    # action word without a device
    ("salonu biraz ısıt", "narrowed", ["climate.living_room", "climate.combi_boiler"]),
    ("bahçeyi sula", "narrowed", ["switch.garden_pump"]),
    # plural: no forced clarify
    ("Kameraları kapat", "narrowed", ["camera.entrance", "camera.garden"]),
    # one device word, two devices, no room
    ("Panjuru kapat", "clarify", ["cover.living_room_blind", "cover.bedroom_blind"]),
    ("Prizi kapat", "clarify", ["switch.living_room_plug", "switch.kids_room_plug"]),
    # not in the home / cannot be switched / wrong room
    ("Salondaki buzdolabını kapat", "reject", []),
    ("Close the refrigerator", "reject", []),
    ("Turn off the oven in the living room", "reject", []),
    ("Balkon kapısını kapat", "reject", []),
    ("Mutfaktaki kahve makinesini aç", "reject", []),
    ("su ısıtıcısını aç", "reject", []),
    ("Garaj kapısını aç", "reject", []),
    # nothing from the home
    ("Yarın hava nasıl olacak?", "out_of_scope", []),
    ("Merhaba", "out_of_scope", []),
]


@pytest.mark.parametrize("query,decision,candidates", GOLDEN)
def test_decision(query: str, decision: str, candidates: list[str] | None) -> None:
    plan = CHECKER.plan(query)
    assert plan.decision == decision, plan.reason
    if candidates is not None:
        assert sorted(plan.candidates) == sorted(candidates), plan.reason
    parse_gbnf(plan.grammar)  # every narrowed grammar is valid GBNF


@pytest.mark.parametrize("case", [json.loads(line) for line in
                                  (ROOT / "demo" / "cases.jsonl").read_text(encoding="utf-8").splitlines()])
def test_expected_answer_still_allowed(case: dict) -> None:
    """The check must never rule out a test case's right answer."""
    plan = CHECKER.plan(case["query"])
    assert matches(parse_gbnf(plan.grammar), compact(case["expected"])), plan.reason


def test_fold() -> None:
    assert fold("IŞIĞI") == fold("ışığı") == "isigi"
    assert fold("İstanbul'da") == "istanbulda"


def test_registry_kinds_and_rooms_are_in_the_lexicon() -> None:
    Checker(HOME, LEXICON)  # raises ValueError listing every mismatch
