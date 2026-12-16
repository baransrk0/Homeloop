"""Turkish feedback lines for the resolver's result (demo/feedback.py). No model needed.

Run: .venv/bin/python -m pytest tests/
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "demo")]

from feedback import feedback  # noqa: E402
from prompt import display_name  # noqa: E402
from state import Layout, resolve  # noqa: E402

HOME = yaml.safe_load((ROOT / "homes" / "demo-home-extended.yaml").read_text(encoding="utf-8"))
LAYOUT = Layout.from_registry(HOME)
NAMES = {e["id"]: display_name(e) for e in HOME["entities"]}
START = LAYOUT.from_snapshot(yaml.safe_load((ROOT / "homes" / "demo-home-extended.state.yaml").read_text(encoding="utf-8")))


def say(*actions: dict) -> list[str]:
    return feedback(LAYOUT, NAMES, resolve(LAYOUT, START, list(actions)))


@pytest.mark.parametrize("actions, lines", [
    ([{"op": "light.turn_off", "entity": "light.living_room"}], ["Salon ışığı: açık, %70 → kapalı."]),
    ([{"op": "lock.lock", "entity": "lock.front_door"}], ["Ön kapı kilidi zaten kilitli."]),
    ([{"op": "light.toggle", "entity": "light.bedroom"}], ["Yatak odası ışığı: kapalı → açık, %100."]),
    ([{"op": "media_player.media_play_pause", "entity": "media_player.living_room_tv"}],
     ["Salon televizyonu: çalıyor → duraklatılmış."]),
    ([{"op": "climate.set_temperature", "entity": "climate.combi_boiler", "params": {"temperature": 23}}],
     ["Kombi (kalorifer): ısıtmada, 21 °C → ısıtmada, 23 °C."]),
    ([{"op": "select.select_option", "entity": "select.home_mode", "params": {"option": "security"}}],
     ["Ev modu: night modu → security modu."]),
    ([{"op": "light.turn_on", "entity": "light.hallway"}, {"op": "switch.turn_on", "entity": "switch.garden_pump"}],
     ["Koridor ışığı zaten açık, %100.", "Bahçe sulama pompası: kapalı → açık."]),
])
def test_applied_and_already_done(actions, lines):
    assert say(*actions) == lines


def test_a_conflict_says_nothing_was_done_and_asks():
    lines = say({"op": "light.turn_on", "entity": "light.hallway"}, {"op": "light.turn_off", "entity": "light.hallway"})
    assert lines == ["Koridor ışığı için çelişen iki istek var (aç / kapat); hiçbir şey yapmadım. Hangisini istiyorsun?"]


def test_a_refused_action_says_nothing_changed():
    [line] = say({"op": "climate.toggle", "entity": "climate.living_room"})
    assert line.startswith("Bunu yapamadım, hiçbir şey değişmedi")


def test_every_state_word_has_turkish():
    """Every word describe() can print for a device state has a Turkish word in feedback.WORDS."""
    from feedback import WORDS
    from grammar_gen import DOMAIN_STATES
    from state import CAMERA_MODES, PLAYBACK
    words = {w for ws in DOMAIN_STATES.values() for w in ws} | set(CAMERA_MODES) | set(PLAYBACK)
    words |= {str(m) for e in HOME["entities"] for m in e.get("hvac_modes", [])}
    assert words <= set(WORDS)
