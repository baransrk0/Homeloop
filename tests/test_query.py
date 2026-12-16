"""State questions ({"kind":"query",...}): grammar, request check, answers. No model needed.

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

from check import Checker, names_query  # noqa: E402
from gbnf_testkit import matches, parse_gbnf  # noqa: E402
from grammar_gen import generate  # noqa: E402
from prompt import compact, display_name  # noqa: E402
from query import WORDS, answer  # noqa: E402
from score import score  # noqa: E402
from state import Layout  # noqa: E402

HOME = yaml.safe_load((ROOT / "homes" / "demo-home-extended.yaml").read_text(encoding="utf-8"))
LEXICON = yaml.safe_load((ROOT / "homes" / "lexicon.yaml").read_text(encoding="utf-8"))
CHECKER = Checker(HOME, LEXICON)
LAYOUT = Layout.from_registry(HOME)
NAMES = {e["id"]: display_name(e) for e in HOME["entities"]}
START = LAYOUT.from_snapshot(yaml.safe_load((ROOT / "homes" / "demo-home-extended.state.yaml").read_text(encoding="utf-8")))
CASES = [json.loads(line) for line in (ROOT / "demo" / "query_cases.jsonl").read_text(encoding="utf-8").splitlines()
         if line.strip()]
LIGHTS = [e["id"] for e in HOME["entities"] if e["id"].startswith("light.")]


@pytest.mark.parametrize("output, group, lines", [
    ({"kind": "query", "entity": "lock.front_door"}, None, ["Ön kapı kilidi: kilitli."]),
    ({"kind": "query", "entity": "light.living_room"}, None, ["Salon ışığı: açık, %70."]),
    ({"kind": "query", "entity": "climate.combi_boiler"}, None, ["Kombi (kalorifer): ısıtmada, 21 °C."]),
    ({"kind": "query", "entity": "binary_sensor.living_room_motion"}, None, ["Salon hareket sensörü: hareket var."]),
    ({"kind": "query", "entity": "binary_sensor.kitchen_gas"}, None, ["Mutfak gaz kaçağı sensörü: normal."]),
    ({"kind": "query", "entity": "all", "only": "on"}, LIGHTS,
     ["Açık olanlar (3): Salon ışığı, Salon RGB şerit LED, Koridor ışığı."]),
    ({"kind": "query", "entity": "all", "only": "on"}, ["switch.living_room_plug", "switch.kids_room_plug"],
     ["Açık olan yok."]),
    ({"kind": "query", "entity": "all"}, ["lock.front_door", "light.hallway"],
     ["Ön kapı kilidi: kilitli.", "Koridor ışığı: açık, %100."]),
])
def test_answers_come_from_the_state(output, group, lines):
    assert answer(LAYOUT, NAMES, START, output, group) == lines


def test_all_without_the_checks_devices_cannot_be_answered():
    [line] = answer(LAYOUT, NAMES, START, {"kind": "query", "entity": "all"}, None)
    assert line.startswith("Bunu cevaplayamam")


@pytest.mark.parametrize("query, asks", [
    ("Ön kapı kilitli mi?", True), ("Kombi çalışıyor mu", True), ("Kaç ışık açık", True),
    ("Hangi pencereler açık?", True), ("Mutfak ışığını kapatır mısın?", False),
    ("Mutfakta gaz kaçağı olursa vanayı kapat", False), ("Salon ışığını aç", False),
])
def test_a_question_is_told_from_a_command(query, asks):
    assert names_query(query) is asks
    assert ('"kind\\":\\"query' in CHECKER.plan(query).grammar) is asks


@pytest.mark.parametrize("case", CASES, ids=[c["query"] for c in CASES])
def test_the_check_allows_every_query_case(case):
    plan = CHECKER.plan(case["query"])
    assert matches(parse_gbnf(plan.grammar), compact(case["expected"])), plan.reason


def test_a_question_about_a_sensor_only_has_no_command():
    plan = CHECKER.plan("Mutfakta gaz kaçağı var mı?")
    assert plan.candidates == ["binary_sensor.kitchen_gas"]
    assert plan.grammar.startswith("# ") and "\nroot ::= query | reject\n" in plan.grammar


def test_query_is_in_the_grammar_only_with_the_feature():
    assert "\nquery ::=" in generate(HOME)
    assert "query" not in generate(dict(HOME, features=["toggle", "group"]))


def test_score_counts_the_asked_device():
    expected = {"kind": "query", "entity": "lock.front_door"}
    assert score(expected, expected).exact
    s = score(expected, {"kind": "query", "entity": "cover.front_door_opener"})
    assert s.kind and not s.entity and not s.exact


def test_every_state_word_has_turkish():
    from grammar_gen import DOMAIN_STATES
    from state import CAMERA_MODES, PLAYBACK
    words = {w for ws in DOMAIN_STATES.values() for w in ws} | set(CAMERA_MODES) | set(PLAYBACK)
    words |= {str(m) for e in HOME["entities"] for m in e.get("hvac_modes", [])}
    assert words <= set(WORDS)


def test_a_request_offered_no_feature_gets_the_plain_prompt():
    """Feature rules and examples come only with the features the check offers: a plain request sees the
    prompt of a home without features, word for word."""
    from prompt import build_messages
    plain_home = {k: v for k, v in HOME.items() if k != "features"}
    plan = CHECKER.plan("Yatak odası ışığını yüzde 30'a düşür")
    assert plan.features == []
    assert build_messages(HOME, "x", offered=plan.features) == build_messages(plain_home, "x")
    asked = build_messages(HOME, "x", offered=CHECKER.plan("Ön kapı kilitli mi?").features)
    assert "kind\":\"query" in asked[0]["content"] and "toggle" not in asked[0]["content"]
