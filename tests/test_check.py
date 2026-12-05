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
    # one device word, more than two devices of one domain, no room: still a question, never a guess
    ("Işığı kapat", "clarify", None),
    ("Lambayı söndür", "clarify", None),
    # no action word the home knows: ask what it means, never let the model guess
    ("Işığı öldür", "ask_action", None),
    ("ışığı fişekle", "ask_action", None),
    ("Salon ışığını zıpla", "ask_action", None),
    # the action decides which devices a word can mean: "aç" fits the lock and the opener, "kilitle" the lock
    ("Kapıyı aç", "clarify", ["lock.front_door", "cover.front_door_opener"]),
    ("Kapıyı kilitle", "narrowed", None),
    # "açık" is a state, not "aç": the door is the trigger here, not something to open
    ("Ön kapı 2 dakika açık kalırsa alarmı çaldır", "narrowed", None),
    # a relative change with no value needs the current state, which the model never sees: ask how much
    ("Işıkları kıs", "ask_value", None),
    ("Yatak odası ışığını biraz azalt", "ask_value", None),
    ("Salon ışığını yüzde 30'a kıs", "narrowed", ["light.living_room", "light.living_room_strip"]),
    # a colour can only go to a colour light: the grammar would otherwise force brightness instead
    ("Işıkları maviye çevir", "narrowed", ["light.living_room_strip"]),
    ("Işığı kırmızı yap", "narrowed", ["light.living_room_strip"]),
    ("Mutfak ışığını kırmızı yap", "reject", []),
    # a room and an action but no device: ask which device of that room
    ("Yatak odasını kapat", "clarify", ["light.bedroom", "climate.bedroom", "fan.bedroom", "cover.bedroom_blind"]),
    # a value is an action of its own: "set it to 50%"
    ("Salon ışığı yüzde 50", "narrowed", ["light.living_room", "light.living_room_strip"]),
    # an action but nothing to act on: ask what, do not call it out of scope
    ("Her şeyi kapat", "ask_target", []),
    ("Evi kapat", "ask_target", []),
    # a question about state: no query kind yet, so nothing may be switched ("açık" is not "aç")
    ("Işıklar açık mı", "reject", []),
    ("Kapı kilitli mi?", "reject", []),
    # a polite request is not a question
    ("Salon ışığını açar mısın", "narrowed", ["light.living_room", "light.living_room_strip"]),
    # not in the home / cannot be switched / wrong room
    ("Salondaki buzdolabını kapat", "reject", []),
    ("Close the refrigerator", "reject", []),
    ("Turn off the oven in the living room", "reject", []),
    ("Balkon kapısını kapat", "reject", []),
    ("Mutfaktaki kahve makinesini aç", "reject", []),
    ("su ısıtıcısını aç", "reject", []),
    ("Garaj kapısını aç", "reject", []),
    # a value outside every candidate's range is rejected, not cut to fit
    ("Salon ışığını yüzde 150 yap", "reject", []),
    ("Mutfak ışığını %120 yap", "reject", []),
    ("Kombiyi 35 dereceye çıkar", "reject", []),
    ("Panjuru yüzde 150 aç", "reject", []),
    ("Salon kliması 18 derece olsun", "narrowed", ["climate.living_room"]),
    ("Salon panjurunu yüzde 50 aç", "narrowed", ["cover.living_room_blind"]),
    # with a sensor in the request a number can be a threshold, not a setting
    ("Salon sıcaklığı 35 dereceyi geçerse klimayı aç", "narrowed", ["climate.living_room"]),
    ("Bahçe toprak nemi yüzde 30'un altına düşerse sulama pompasını aç", "narrowed", ["switch.garden_pump"]),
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
    if decision.startswith("ask_"):
        assert plan.grammar == ""  # no model call: the user is asked
    else:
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


HOLD = '{"kind":"automation","triggers":[{"type":"state","entity":"binary_sensor.hallway_motion","to":"off",' \
       '"for":"00:05:00"}],"actions":[{"op":"light.turn_off","entity":"light.hallway"}]}'


@pytest.mark.parametrize("query,allows_for", [
    ("Koridorda 5 dakika hareket olmazsa koridor ışığını kapat", True),
    ("Koridorda yarım saat hareket olmazsa koridor ışığını kapat", True),
    ("Koridorda hareket olmazsa koridor ışığını kapat", False),
    ("Saat 9'da koridor ışığını kapat", False),  # a clock time is not a duration
])
def test_for_only_when_the_request_names_a_duration(query: str, allows_for: bool) -> None:
    plan = CHECKER.plan(query)
    assert matches(parse_gbnf(plan.grammar), HOLD) is allows_for, plan.reason


@pytest.mark.parametrize("query,word", [("ışığı fişekle", "fişekle"), ("Salon ışığını zıpla", "zıpla"),
                                        ("Salon ışığı", "")])
def test_ask_action_names_the_word_it_could_not_read(query: str, word: str) -> None:
    plan = CHECKER.plan(query)
    assert (plan.decision, plan.ask) == ("ask_action", word)


def test_narrow_to_allows_only_the_chosen_device() -> None:
    plan = CHECKER.narrow_to("Işığı kapat", ["light.bathroom"])
    grammar = parse_gbnf(plan.grammar)
    assert plan.candidates == ["light.bathroom"]
    assert matches(grammar, '{"kind":"command","actions":[{"op":"light.turn_off","entity":"light.bathroom"}]}')
    assert not matches(grammar, '{"kind":"command","actions":[{"op":"light.turn_off","entity":"light.kitchen"}]}')


def test_an_ambiguous_device_next_to_a_clear_one_is_asked_and_the_clear_one_kept() -> None:
    plan = CHECKER.plan("Işığı aç ve klimayı kapat")
    assert plan.decision == "clarify"
    assert len(plan.candidates) == 12 and plan.keep == ["climate.living_room"]


def test_action_groups_are_named_by_text() -> None:
    """A bare `on:` key is True in YAML: the check then showed "kapat→False" (2026-12-05)."""
    assert CHECKER.plan("Salon ışığını kapat").reason.count("kapat→off") == 1
    with pytest.raises(ValueError, match="not text"):
        Checker(HOME, dict(LEXICON, actions={True: {"words": ["aç"]}}))
