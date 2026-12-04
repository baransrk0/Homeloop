"""The follow-up turn after the check asked something (demo/dialog.py). No model needed."""
from __future__ import annotations

import pytest

from test_check import CHECKER
from dialog import Pending, answer, start

LIGHTS = tuple(CHECKER.plan("Işığı kapat").candidates)


def device_pending() -> Pending:
    plan = CHECKER.plan("Işığı kapat")
    return start(plan, "Işığı kapat", {"kind": "clarify", "options": list(LIGHTS)})


def test_clarify_starts_a_device_question() -> None:
    pending = device_pending()
    assert (pending.slot, pending.options) == ("device", LIGHTS)


def test_unknown_action_starts_an_action_question() -> None:
    pending = start(CHECKER.plan("ışığı fişekle"), "ışığı fişekle", None)
    assert (pending.slot, pending.word) == ("action", "fişekle")


def test_a_plain_command_starts_nothing() -> None:
    plan = CHECKER.plan("Banyo ışığını kapat")
    assert start(plan, "Banyo ışığını kapat", {"kind": "command", "actions": []}) is None


@pytest.mark.parametrize("reply,chosen", [("banyo", "light.bathroom"), ("Banyodaki", "light.bathroom"),
                                          ("7", LIGHTS[6])])
def test_a_reply_that_names_one_device_narrows_to_it(reply: str, chosen: str) -> None:
    turn = answer(CHECKER, device_pending(), reply)
    assert turn.pending is None
    assert (turn.plan.decision, turn.plan.candidates, turn.query) == ("narrowed", [chosen], "Işığı kapat")


def test_a_reply_that_names_a_room_with_two_lights_asks_again_between_them() -> None:
    turn = answer(CHECKER, device_pending(), "salon")
    assert turn.plan is None
    assert turn.pending.options == ("light.living_room", "light.living_room_strip")


def test_a_reply_with_the_action_rewrites_the_request() -> None:
    pending = start(CHECKER.plan("ışığı fişekle"), "ışığı fişekle", None)
    turn = answer(CHECKER, pending, "kapat")
    assert turn.query == "ışığı kapat"
    assert turn.plan.decision == "clarify"


@pytest.mark.parametrize("reply", ["iptal", "Vazgeç", "cancel"])
def test_cancel_drops_the_question(reply: str) -> None:
    turn = answer(CHECKER, device_pending(), reply)
    assert (turn.plan, turn.pending, turn.cancelled) == (None, None, True)


def test_an_unrelated_reply_asks_again_then_becomes_a_new_request() -> None:
    first = answer(CHECKER, device_pending(), "bilmiyorum")
    assert first.plan is None and first.pending.tries == 1
    second = answer(CHECKER, first.pending, "Televizyonu aç")
    assert second.pending is None
    assert (second.query, second.plan.decision) == ("Televizyonu aç", "narrowed")


def test_an_unrelated_action_reply_asks_again() -> None:
    pending = start(CHECKER.plan("ışığı fişekle"), "ışığı fişekle", None)
    turn = answer(CHECKER, pending, "bilmiyorum")
    assert turn.plan is None and turn.pending.slot == "action"


def test_a_reply_that_names_a_device_is_a_new_request_not_the_missing_action() -> None:
    pending = start(CHECKER.plan("Salon ışığını zıpla"), "Salon ışığını zıpla", None)
    turn = answer(CHECKER, pending, "Televizyonu aç")
    assert turn.pending is None
    assert (turn.query, turn.plan.candidates) == ("Televizyonu aç", ["media_player.living_room_tv"])


def test_an_action_without_a_target_asks_what_and_takes_a_room_or_device() -> None:
    pending = start(CHECKER.plan("Her şeyi kapat"), "Her şeyi kapat", None)
    assert (pending.slot, pending.word) == ("target", "kapat")
    turn = answer(CHECKER, pending, "banyo ışığı")
    assert (turn.query, turn.plan.candidates) == ("banyo ışığı kapat", ["light.bathroom"])


def test_the_kept_device_comes_back_after_the_answer() -> None:
    plan = CHECKER.plan("Işığı aç ve klimayı kapat")
    pending = start(plan, "Işığı aç ve klimayı kapat", {"kind": "clarify", "options": plan.candidates})
    turn = answer(CHECKER, pending, "banyo")
    assert sorted(turn.plan.candidates) == ["climate.living_room", "light.bathroom"]


@pytest.mark.parametrize("reply,added", [("30", "yüzde 30"), ("yüzde 20", "yüzde 20")])
def test_a_value_reply_completes_a_relative_request(reply: str, added: str) -> None:
    pending = start(CHECKER.plan("Salon ışığını kıs"), "Salon ışığını kıs", None)
    assert pending.slot == "value"
    turn = answer(CHECKER, pending, reply)
    assert turn.query == f"Salon ışığını kıs {added}"
    assert turn.plan.decision == "narrowed"
