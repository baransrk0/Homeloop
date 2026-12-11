"""Packed home state and the resolver (demo/state.py). No model needed.

Run: .venv/bin/python -m pytest tests/
"""
from __future__ import annotations

import hashlib
import itertools
import json
import random
import struct
import sys
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "demo")]

import state  # noqa: E402
from gbnf_testkit import parse_gbnf, sample  # noqa: E402
from grammar_gen import DOMAIN_STATES, domain_of  # noqa: E402
from state import Field, Layout, action_mask, apply_byte_diff, byte_diff, changed, resolve  # noqa: E402

HOME = yaml.safe_load((ROOT / "homes" / "demo-home-extended.yaml").read_text(encoding="utf-8"))
SNAPSHOT = yaml.safe_load((ROOT / "homes" / "demo-home-extended.state.yaml").read_text(encoding="utf-8"))
LAYOUT = Layout.from_registry(HOME)


def act(op: str, entity: str, **params) -> dict:
    a = {"op": op, "entity": entity}
    if params:
        a["params"] = params
    return a


def vec(snapshot: dict | None = None) -> int:
    return LAYOUT.from_snapshot(snapshot)


# ---------------------------------------------------------------- the PDF's own worked examples
# The guide's bit primitives (get_field / set_field on one slot byte, set_flag on a uint32 board),
# written as Fields: each example value in the guide must come out byte for byte.
def pack(*fields: tuple[Field, object]) -> int:
    out = 0
    for f, value in fields:
        out |= f.encode(value)
    return out


def test_pdf_slot_examples():
    assert pack((Field(0, 4, 0, 10), 7), (Field(4, 3, 0, 7), 3)) == 0x37            # lamp 70 %, colour 3
    assert pack((Field(0, 5, 0, 31), 12), (Field(5, 3, 0, 7), 1)) == 0x2C           # TV volume 12, HDMI1
    assert pack((Field(0, 2, names=("normal", "fast", "holiday")), "normal"),
                (Field(2, 3, 1, 7), 4)) == 0x0C                                       # fridge normal, 4 °C
    assert pack((Field(0, 2, 0, 3), 1), (Field(2, 2, 0, 3), 0), (Field(4, 4, 0, 15), 4)) == 0x41  # dishwasher
    assert pack((Field(0, 2, 0, 3), 1), (Field(2, 6, 0, 63), int((22 - 10) * 2))) == 0x61     # thermostat
    assert int((20.5 + 10) * 2) == 0x3D
    assert pack((Field(0, 4, 0, 10), 6), (Field(4, 3, 0, 6), 2)) == 0x26            # blind 60 %, 30°


def test_pdf_thirty_byte_vector():
    """The guide's 14-device home, built the way state.py builds a vector (one int, little-endian)."""
    on, opn, motion, alarm, locked = (8 * off for off in (1, 5, 9, 13, 17))
    v = 1                                                  # byte 0: schema version
    v |= 1 << (on + 0) | 1 << (on + 3)                     # salon lambası, TV
    v |= 1 << (motion + 12) | 1 << (locked + 9)            # salon hareket, giriş kilidi
    for offset, byte in ((21, 0x37), (24, 0x2C), (25, 0x0C), (26, 0x41), (27, 0x61), (28, 0x3D), (29, 0x26)):
        v |= byte << (8 * offset)
    data = v.to_bytes(30, "little")
    assert struct.unpack_from("<I", data, 1)[0] == 0x09        # ON: salon lambası + TV
    assert struct.unpack_from("<I", data, 9)[0] == 0x1000      # MOTION: bit 12
    assert struct.unpack_from("<I", data, 17)[0] == 0x200      # LOCKED: bit 9
    # The guide prints 29 bytes here (one 00 of the LOCKED board is missing); its own table says 30.
    assert data.hex(" ") == ("01 09 00 00 00 00 00 00 00 00 10 00 00 00 00 00 00 00 02 00 00 "
                             "37 00 00 2c 0c 41 61 3d 26")


def test_pdf_bulk_ops_on_a_board():
    v = vec(SNAPSHOT)
    lights = LAYOUT.board_mask([e["id"] for e in HOME["entities"] if e["id"].startswith("light.")])
    on = LAYOUT.board(v, "ON")
    assert bin(on & lights).count("1") == 3                    # popcount: three lights on
    after = on & ~lights                                       # "tüm ışıkları kapat": one AND
    assert after == 1 << LAYOUT.index["media_player.living_room_tv"]   # only the TV is left on


# ---------------------------------------------------------------- layout from the registry
def test_layout_is_pinned():
    """A change here means stored vectors no longer read the same: bump SCHEMA_VERSION on purpose."""
    every_bit = repr(sorted((eid, name, f) for eid, own in LAYOUT.fields.items() for name, f in own.items()))
    assert LAYOUT.size == 85
    assert LAYOUT.board_bytes == 12                            # 73 devices -> 3 uint32 words per board
    assert hashlib.sha256(every_bit.encode()).hexdigest()[:12] == "76ab8654c2a8"


def test_every_device_has_one_index_and_board_bits_follow_it():
    for eid, own in LAYOUT.fields.items():
        if "state" in own:
            bit = own["state"].bit - 8 * LAYOUT.board_offset[LAYOUT.boards[eid]]
            assert bit == LAYOUT.index[eid]


def test_state_words_are_the_grammars():
    """describe() and snapshots use the words the prompt teaches (grammar_gen.DOMAIN_STATES)."""
    for eid in LAYOUT.boards:
        dom = domain_of(eid)
        assert set(LAYOUT.bit_words(eid)) <= set(DOMAIN_STATES[dom]) or dom in ("camera", "media_player")
    assert {"idle", *state.CAMERA_MODES} == set(DOMAIN_STATES["camera"])
    assert {"off", "idle", *state.PLAYBACK} == set(DOMAIN_STATES["media_player"])


def test_no_two_fields_share_a_bit():
    seen = 0
    for own in LAYOUT.fields.values():
        for f in own.values():
            assert seen & f.mask == 0
            seen |= f.mask
    assert seen >> (8 * LAYOUT.size) == 0                      # all inside the vector
    assert seen & 0xFF == 0                                    # byte 0 is the version only


def test_unknown_binary_sensor_kind_fails_at_startup():
    home = {"entities": [{"id": "binary_sensor.x", "kind": "vibration", "room": "all"}]}
    with pytest.raises(ValueError, match="SENSOR_BOARD"):
        Layout.from_registry(home)


def test_more_than_32_devices_widens_the_board():
    home = {"entities": [{"id": f"switch.s{i}"} for i in range(33)]}
    lay = Layout.from_registry(home)
    assert lay.board_bytes == 8
    v = lay.from_snapshot({"switch.s32": "on"})
    assert lay.board(v, "ON") == 1 << 32


# ---------------------------------------------------------------- grammar ranges = bit ranges
def test_every_command_the_grammar_allows_fits_the_state():
    """Random grammar outputs: each command action maps to fields without error."""
    grammar = parse_gbnf((ROOT / "grammars" / "demo-home-extended.gbnf").read_text(encoding="utf-8"))
    rng = random.Random(7)
    seen = set()
    for _ in range(2000):
        out = json.loads(sample(grammar, rng=rng))
        for a in out.get("actions", []) if out["kind"] == "command" else []:
            action_mask(LAYOUT, a)
            seen.add(a["op"])
    assert len(seen) > 15


def every_value_action():
    """Every entity x value service of the home, at both ends of its range: (action, field, value)."""
    for e in HOME["entities"]:
        eid, own = e["id"], LAYOUT.fields[e["id"]]
        dom = domain_of(eid)
        if "brightness_pct" in own:
            for b in (1, 100):
                yield act("light.turn_on", eid, brightness_pct=b), "brightness_pct", b
        if "red" in own:
            yield act("light.turn_on", eid, rgb_color=[1, 2, 3]), "red", 1
            yield act("light.turn_on", eid, rgb_color=[1, 2, 3]), "green", 2
            yield act("light.turn_on", eid, rgb_color=[1, 2, 3]), "blue", 3
        if "temperature" in own:
            for t in (e["temperature"]["min"], e["temperature"]["max"]):
                yield act("climate.set_temperature", eid, temperature=t), "temperature", t
        for name, service, key in (("hvac_mode", "climate.set_hvac_mode", "hvac_mode"),
                                   ("preset_mode", "fan.set_preset_mode", "preset_mode"),
                                   ("option", "select.select_option", "option")):
            if name in own and dom == service.split(".")[0]:
                for value in own[name].names:
                    yield act(service, eid, **{key: value}), name, value
        if "position" in own:
            for pos in (0, 37, 100):
                yield act("cover.set_cover_position", eid, position=pos), "position", pos


def test_every_value_service_reads_back_what_it_wrote():
    cases = list(every_value_action())
    assert len(cases) > 40
    for start in (vec(), vec(SNAPSHOT)):
        for action, name, value in cases:
            r = resolve(LAYOUT, start, [action])
            assert not r.refused, (action, r.errors)
            assert LAYOUT.get(r.new, action["entity"], name) == value, action


# ---------------------------------------------------------------- snapshot
def test_snapshot_roundtrip_and_text():
    v = vec(SNAPSHOT)
    data = LAYOUT.to_bytes(v)
    assert len(data) == LAYOUT.size and data[0] == state.SCHEMA_VERSION
    assert LAYOUT.decode(data) == v
    text = LAYOUT.describe(v)
    assert "light.living_room on brightness_pct=70" in text
    assert "light.living_room_strip on brightness_pct=40 rgb_color=[255,120,0]" in text
    assert "climate.combi_boiler heat temperature=21" in text
    assert "climate.bedroom off" in text                       # target hidden while off
    assert "light.kitchen off" in text                         # brightness hidden while off
    assert "media_player.living_room_tv playing" in text
    assert "cover.bedroom_blind open position=60" in text
    assert "lock.front_door locked" in text
    assert "select.home_mode option=night" in text
    assert not any(line.startswith("sensor.") for line in text)  # telemetry stays out


def test_describe_only_the_given_devices():
    assert LAYOUT.describe(vec(SNAPSHOT), ["light.kitchen", "lock.front_door"]) == [
        "light.kitchen off", "lock.front_door locked"]


@pytest.mark.parametrize("snapshot, message", [
    ({"light.garage": "on"}, "not in this home"),
    ({"light.kitchen": "open"}, "expected on or off"),
    ({"light.kitchen": {"state": "on", "brightness_pct": 150}}, "outside 0-100"),
    ({"climate.bedroom": {"hvac_mode": "cool"}}, "not one of"),
    ({"switch.oven": {"state": "on", "brightness_pct": 5}}, "unknown field"),
    ({"sensor.living_room_temperature": 21}, "has no state"),
    ({"camera.garden": "on"}, "not one of"),
    (["light.kitchen"], "mapping"),
])
def test_bad_snapshot_is_refused(snapshot, message):
    with pytest.raises(ValueError, match=message):
        LAYOUT.from_snapshot(snapshot)


def test_bare_yaml_on_off_mean_on_off():
    v = LAYOUT.from_snapshot(yaml.safe_load("light.kitchen: on\nclimate.bedroom: {hvac_mode: off}\n"))
    assert LAYOUT.get(v, "light.kitchen") == 1
    assert LAYOUT.get(v, "climate.bedroom", "hvac_mode") == "off"


def test_wrong_version_or_size_is_refused():
    data = bytearray(LAYOUT.to_bytes(vec()))
    with pytest.raises(ValueError, match="bytes"):
        LAYOUT.decode(bytes(data[:-1]))
    data[0] = 2
    with pytest.raises(ValueError, match="schema"):
        LAYOUT.decode(bytes(data))


# ---------------------------------------------------------------- resolver
def test_already_as_asked_is_a_noop():
    v = vec(SNAPSHOT)
    r = resolve(LAYOUT, v, [act("light.turn_on", "light.living_room"),
                            act("lock.lock", "lock.front_door"),
                            act("light.turn_off", "light.kitchen")])
    assert len(r.noops) == 3 and not r.applied and r.new == v


def test_write_formula_and_readback():
    v = vec(SNAPSHOT)
    r = resolve(LAYOUT, v, [act("light.turn_on", "light.bedroom", brightness_pct=30),
                            act("climate.set_temperature", "climate.combi_boiler", temperature=23)])
    assert not r.noops and len(r.applied) == 2
    assert LAYOUT.get(r.new, "light.bedroom") == 1
    assert LAYOUT.get(r.new, "light.bedroom", "brightness_pct") == 30
    assert LAYOUT.get(r.new, "climate.combi_boiler", "temperature") == 23
    assert LAYOUT.get(r.new, "climate.combi_boiler", "hvac_mode") == "heat"   # untouched
    assert changed(LAYOUT, v, r.new) == [("light.bedroom", "state"), ("light.bedroom", "brightness_pct"),
                                         ("climate.combi_boiler", "temperature")]


def test_same_value_different_brightness_is_not_a_noop():
    v = vec(SNAPSHOT)                                          # living room at 70 %
    assert resolve(LAYOUT, v, [act("light.turn_on", "light.living_room", brightness_pct=70)]).noops
    assert resolve(LAYOUT, v, [act("light.turn_on", "light.living_room", brightness_pct=40)]).applied


def test_conflict_applies_nothing_in_any_order():
    v = vec(SNAPSHOT)
    actions = [act("switch.turn_on", "switch.oven"), act("light.turn_on", "light.kitchen"),
               act("light.turn_off", "light.kitchen")]
    for order in itertools.permutations(actions):
        r = resolve(LAYOUT, v, list(order))
        assert r.refused and len(r.conflicts) == 1 and r.new == v and not r.applied


def test_same_light_two_brightness_values_is_a_conflict():
    r = resolve(LAYOUT, vec(), [act("light.turn_on", "light.kitchen", brightness_pct=30),
                                act("light.turn_on", "light.kitchen", brightness_pct=70)])
    assert r.conflicts and r.new == vec()


def test_order_does_not_change_the_result():
    actions = [act("light.turn_on", "light.living_room"), act("switch.turn_on", "switch.oven"),
               act("climate.set_temperature", "climate.combi_boiler", temperature=21),
               act("cover.set_cover_position", "cover.bedroom_blind", position=10)]
    results = set()
    for order in itertools.permutations(actions):
        r = resolve(LAYOUT, vec(SNAPSHOT), list(order))
        results.add((r.new, tuple(sorted(a["entity"] for a in r.noops))))
    assert len(results) == 1


def test_same_target_twice_is_not_a_conflict():
    r = resolve(LAYOUT, vec(), [act("switch.turn_on", "switch.oven")] * 2)
    assert not r.conflicts and LAYOUT.get(r.new, "switch.oven") == 1
    assert len(r.applied) == 2 and not r.noops                 # a no-op is judged against the old state


def test_cover_open_close_and_position():
    v = vec(SNAPSHOT)                                          # bedroom blind open at 60 %
    r = resolve(LAYOUT, v, [act("cover.open_cover", "cover.bedroom_blind")])
    assert r.applied and LAYOUT.get(r.new, "cover.bedroom_blind", "position") == 100
    r = resolve(LAYOUT, vec(), [act("cover.close_cover", "cover.living_room_blind")])
    assert r.noops                                             # unlisted blind is closed at 0
    r = resolve(LAYOUT, v, [act("cover.open_cover", "cover.bedroom_blind"),
                            act("cover.set_cover_position", "cover.bedroom_blind", position=30)])
    assert r.conflicts
    r = resolve(LAYOUT, v, [act("cover.set_cover_position", "cover.bedroom_blind", position=0)])
    assert LAYOUT.describe(r.new, ["cover.bedroom_blind"]) == ["cover.bedroom_blind closed"]
    r = resolve(LAYOUT, vec(), [act("cover.set_cover_position", "cover.bedroom_blind", position=1)])
    assert LAYOUT.describe(r.new, ["cover.bedroom_blind"]) == ["cover.bedroom_blind open position=1"]


def test_media_player_states():
    v = vec(SNAPSHOT)                                          # TV playing
    tv = "media_player.living_room_tv"
    assert resolve(LAYOUT, v, [act("media_player.turn_on", tv)]).noops
    assert resolve(LAYOUT, v, [act("media_player.media_play", tv)]).noops
    r = resolve(LAYOUT, v, [act("media_player.media_pause", tv)])
    assert LAYOUT.describe(r.new, [tv]) == [f"{tv} paused"]
    r = resolve(LAYOUT, v, [act("media_player.turn_off", tv)])
    assert LAYOUT.describe(r.new, [tv]) == [f"{tv} off"]
    r = resolve(LAYOUT, r.new, [act("media_player.turn_on", tv)])
    assert LAYOUT.describe(r.new, [tv]) == [f"{tv} on"]          # off forgot "playing"
    r = resolve(LAYOUT, vec(), [act("media_player.media_play", tv)])
    assert LAYOUT.describe(r.new, [tv]) == [f"{tv} playing"]     # play turns an off TV on


def test_preset_turns_the_fan_on():
    r = resolve(LAYOUT, vec(), [act("fan.set_preset_mode", "fan.bedroom", preset_mode="high")])
    assert LAYOUT.describe(r.new, ["fan.bedroom"]) == ["fan.bedroom on preset_mode=high"]


def test_light_on_without_a_value_reads_full_brightness():
    r = resolve(LAYOUT, vec(), [act("light.turn_on", "light.kitchen")])
    assert LAYOUT.describe(r.new, ["light.kitchen"]) == ["light.kitchen on brightness_pct=100"]
    assert r.new == vec({"light.kitchen": "on"})               # same as a snapshot "on"


def test_camera_uses_the_grammars_words():
    v = vec({"camera.garden": "recording"})
    assert LAYOUT.describe(v, ["camera.garden", "camera.entrance"]) == [
        "camera.entrance idle", "camera.garden recording"]
    r = resolve(LAYOUT, v, [act("camera.turn_off", "camera.garden")])
    assert LAYOUT.describe(r.new, ["camera.garden"]) == ["camera.garden idle"]


@pytest.mark.parametrize("action, message", [
    (act("climate.set_temperature", "climate.living_room", temperature=40), "outside 16-30"),
    (act("light.turn_on", "light.kitchen_warning", brightness_pct=50), "no brightness_pct"),
    (act("fan.set_preset_mode", "fan.bathroom", preset_mode="high"), "no preset_mode"),
    (act("light.turn_on", "switch.oven"), "is not a service of"),
    (act("switch.turn_on", "switch.garage"), "not in this home"),
    # services the domain does not have (security review: lock.turn_off unlocked the door)
    (act("lock.turn_off", "lock.front_door"), "is not a service of"),
    (act("switch.lock", "switch.oven"), "is not a service of"),
    (act("binary_sensor.turn_on", "binary_sensor.kitchen_gas"), "is not a service of"),
    (act("binary_sensor.open_cover", "binary_sensor.refrigerator_door"), "is not a service of"),
    (act("climate.turn_on", "climate.bedroom"), "is not a service of"),
    (act("climate.set_temperature", "climate.combi_boiler", temperature=22, hvac_mode="heat"), "unexpected params"),
    (act("light.turn_on", "light.living_room_strip", rgb_color=[1, 2]), "is not [r,g,b]"),
    # shapes only --no-grammar can produce
    ({"op": "light.turn_on"}, "string entity"),
    ({"entity": "light.kitchen"}, "string op"),
    ({"op": 5, "entity": "light.kitchen"}, "string op"),
    ({"op": "light.turn_on", "entity": ["light.kitchen"]}, "string entity"),
    ({"op": "light.turn_on", "entity": "light.kitchen", "params": [1]}, "params object"),
    ("light.kitchen", "is not an object"),
    (None, "is not an object"),
])
def test_actions_the_state_cannot_hold_are_refused(action, message):
    r = resolve(LAYOUT, vec(), [action, act("switch.turn_on", "switch.oven")])
    assert r.refused and r.new == vec() and not r.applied and message in r.errors[0]


def test_actions_not_a_list_are_refused():
    assert resolve(LAYOUT, vec(), None).refused


# ---------------------------------------------------------------- change transport (open question 3)
def test_byte_diff_rebuilds_the_new_vector():
    old = LAYOUT.to_bytes(vec(SNAPSHOT))
    r = resolve(LAYOUT, vec(SNAPSHOT), [act("light.turn_on", "light.bedroom", brightness_pct=30)])
    new = LAYOUT.to_bytes(r.new)
    diff = byte_diff(old, new)
    assert [off for off, _ in diff] == [3, 71]                 # ON board: device 17 is in byte 1 + 2; bedroom slot
    assert apply_byte_diff(old, diff) == new
    for bad in ([(0, 2)], [(-1, 0)], [(LAYOUT.size, 0)], [(3, 256)]):
        with pytest.raises(ValueError):
            apply_byte_diff(old, bad)


# ---------------------------------------------------------------- prompt and CLI wiring
def test_state_goes_only_into_the_last_message():
    from prompt import build_messages

    plain = build_messages(HOME, "ışığı aç")
    with_state = build_messages(HOME, "ışığı aç", state=["light.kitchen off"])
    assert with_state[:-1] == plain[:-1]                       # cached prefix unchanged
    assert with_state[-1]["content"] == "Current state:\nlight.kitchen off\n\nRequest: ışığı aç"
    assert build_messages(HOME, "ışığı aç", state=[]) == plain


def test_cli_state_line():
    import cli

    setup = cli.Setup(HOME, "", None, {}, None, LAYOUT, vec(SNAPSHOT))
    res = resolve(LAYOUT, setup.state, [act("light.turn_on", "light.living_room"),
                                        act("light.turn_on", "light.bedroom", brightness_pct=30)])
    assert cli.state_line(setup, res) == ("already as asked: light.living_room · "
                                          "now light.bedroom on brightness_pct=30")
    res = resolve(LAYOUT, setup.state, [act("lock.lock", "lock.front_door"), act("lock.unlock", "lock.front_door")])
    assert cli.state_line(setup, res).startswith("refused, nothing applied: conflicting actions")


def test_cli_state_flags():
    import cli

    with pytest.raises(SystemExit):
        cli.parse_args(["--batch", "demo/cases.jsonl", "--state", "x.yaml"])
    with pytest.raises(SystemExit):
        cli.parse_args(["--state-in-prompt"])


class FakeClient:
    """Records the messages and returns a fixed reply (no llama-server)."""

    def __init__(self, reply: str) -> None:
        self.reply, self.messages = reply, None

    def chat(self, messages, grammar, **_):
        import llama_server

        self.messages = messages
        return llama_server.Completion(self.reply, "stop", 0.0, 1, 0, 1)


def cli_setup(state_in_prompt: bool):
    import cli
    from check import Checker

    lexicon = yaml.safe_load((ROOT / "homes" / "lexicon.yaml").read_text(encoding="utf-8"))
    grammar_text = (ROOT / "grammars" / "demo-home-extended.gbnf").read_text(encoding="utf-8")
    setup = cli.Setup(HOME, grammar_text, parse_gbnf(grammar_text), {}, Checker(HOME, lexicon),
                      LAYOUT, vec(SNAPSHOT))
    args = cli.parse_args(["--state", "x.yaml"] + (["--state-in-prompt"] if state_in_prompt else []))
    return cli, setup, args


def test_ask_sends_only_the_checked_devices_state():
    cli, setup, args = cli_setup(state_in_prompt=True)
    client = FakeClient('{"kind":"command","actions":[{"op":"light.turn_off","entity":"light.kitchen"}]}')
    cli.ask(client, setup, "mutfak ışığını kapat", args, setup.state)
    last = client.messages[-1]["content"]
    assert last.startswith("Current state:\n") and "light.kitchen off" in last
    assert "lock.front_door" not in last                       # not the whole home
    cli.ask(client, setup, "bana bir fıkra anlat", args, setup.state)
    assert client.messages[-1]["content"] == "bana bir fıkra anlat"   # grammar fixes the reply: no state


def test_ask_without_state_in_prompt_sends_no_state():
    cli, setup, args = cli_setup(state_in_prompt=False)
    client = FakeClient('{"kind":"reject","reason":"out_of_scope"}')
    cli.ask(client, setup, "mutfak ışığını kapat", args, setup.state)
    assert client.messages[-1]["content"] == "mutfak ışığını kapat"


def test_apply_command_carries_state_to_the_next_turn():
    cli, setup, _ = cli_setup(state_in_prompt=False)
    reply = {"kind": "command", "actions": [act("light.turn_on", "light.bedroom", brightness_pct=30)]}
    state1, line1 = cli.apply_command(setup, setup.state, reply)
    state2, line2 = cli.apply_command(setup, state1, reply)
    assert line1 == "now light.bedroom on brightness_pct=30"
    assert line2 == "already as asked: light.bedroom" and state2 == state1
    _, line = cli.apply_command(setup, setup.state, {"kind": "command", "actions": [{"op": "light.turn_on"}]})
    assert line.startswith("refused, nothing applied")
