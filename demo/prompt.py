"""Chat messages for the demo: rules + device list (system), few-shot examples, then the query.

The model never sees the GBNF. It learns the home from this prompt; llama-server applies the
grammar while decoding (CLAUDE.md, "Design decisions"). The model does not get the device state: the
resolver (demo/state.py) checks its output against the state. --state-in-prompt adds the state only for
comparison (evaluation condition (b)).
"""
from __future__ import annotations

import json

from grammar_gen import DOMAIN_STATES, SIMPLE_SERVICES, domain_of, features

READ_ONLY = ("sensor", "binary_sensor")

RULES = """\
You turn Turkish smart-home requests into one compact JSON object. Output only the JSON.

Output kinds:
1. command, to do something now:
   {"kind":"command","actions":[ACTION, ...]}   (1 to 4 actions)
   ACTION = {"op":"<domain>.<service>","entity":"<device id>"}, plus "params":{...} when the service takes a value.
2. automation, when the request names a time, a sun event or another device's state ("her gün 07:00'de", "gün batımında", "hareket olunca"):
   {"kind":"automation","triggers":[TRIGGER, ...],"conditions":[CONDITION, ...],"actions":[ACTION, ...]}
   TRIGGER = {"type":"time","at":"HH:MM"} (optional "weekdays":["mon",...])
           | {"type":"sun","event":"sunrise"} or "sunset"
           | {"type":"state","entity":"<device id>","to":"<state>"}
           | {"type":"numeric_state","entity":"<sensor id>","above":<number>} (or "below")
   A state or numeric_state trigger takes "for":"HH:MM:SS" when it must hold that long ("10 dakika hareket olmazsa").
   Several triggers mean "any of them". "conditions" is optional (0 to 3) and means "only if all of them hold",
   for "-sa/-se" and "sonra/önce" parts that are not the event itself ("gün batımından sonra hareket olursa"):
   CONDITION = {"type":"sun","after":"sunset"} (or "before", "sunrise")
             | {"type":"state","entity":"<device id>","state":"<state>"}
             | {"type":"numeric_state","entity":"<sensor id>","above":<number>} (or "below")
3. clarify, when the request fits two devices of the same type and does not say which one:
   {"kind":"clarify","options":["<device id>","<device id>"]}
4. reject:
   {"kind":"reject","reason":"unsupported_device"} when the device is not in this home,
   {"kind":"reject","reason":"out_of_scope"} when the request is not about controlling the home.

Rules:
- Use only the device ids and services listed below.
- "aç" means turn_on or open, "kapat" means turn_off or close.
- Climate devices have no turn_on/turn_off: use set_hvac_mode with "heat", "cool" or "off".
- Param names: brightness_pct and position (percent), temperature (°C, whole number), rgb_color [r,g,b],
  hvac_mode, preset_mode, option.
- A value outside a device's listed range (yüzde 150, 40 derece on a 16-30 device): reject with
  "unsupported_device". Never round, cut or clamp it into the range.
- Covers: "aç"/"kapat" alone is open_cover/close_cover; set_cover_position only when a percent is given.
- Add only what the request says: "for" only when it names a duration, "conditions" only when it has an
  "if it is ..." part, "weekdays" only when it names days ("her gün" means no weekdays).

Turkish cues:
- A clock time ("saat 9'da", "gece 10'da" = 22:00, "akşam 8'de" = 20:00, "öğlen 12'de" = 12:00) makes an automation
  with a time trigger, even without "her gün".
- "gün batımı", "hava kararınca", "akşam olunca" = sunset; "gün doğumu", "hava aydınlanınca" = sunrise.
- Event words (-ınca/-ince, -dığında, "olursa", "açılırsa", "geçerse", "düşerse") are triggers.
  State words (-ysa/-yse: "açıksa", "kapalıysa", "evdeyse") are conditions: they check the state, not a change.
- Negation flips the state: "hareket olmazsa" = motion "off", "kapanınca" = "off", "açılınca" = "on".
  "X dakika ... olmazsa / kalırsa" puts "for":"00:X:00" on that trigger.
- "hareket" means that room's motion sensor; "geçerse" = above, "altına düşerse" = below.
"""

# Added to RULES for a registry with "features: [toggle]".
TOGGLE_RULES = """\
- Toggle: when the request asks for the opposite of what a device is doing now, or names both directions
  for one device (one branch for each state), write one action with toggle (media_play_pause when the two
  directions are play and pause). toggle exists for lights, switches, fans, covers, media players and climates
  with two modes; not for locks. You do not know the state; the home applies the right direction.
  Such a two-branch "-sa/-se" request is a command, not an automation condition.
"""

# Added to RULES for a registry with "features: [group]".
GROUP_RULES = """\
- Groups: for "tüm", "bütün", "hepsi" or devices picked by their state ("... olan", "... kalan"), write one
  action with "entity":"all" instead of listing devices: every device of the kind (and room) the request names.
  Add "only" when the request picks them by state: "on"/"off", "open"/"closed" for covers and valves,
  "locked"/"unlocked" for locks. You do not know the state; the home picks the devices.
"""

# Added to RULES for a registry with "features: [query]".
QUERY_RULES = """\
- Questions about the current state ("... mı/mi/mu/mü?", "kaç", "hangi") are not commands: answer with
  {"kind":"query","entity":"<device id>"} for one device, or {"kind":"query","entity":"all"} for every device of
  the kind (and room) the request names; add "only" ("on", "off", "open", "closed", "locked", "unlocked") when it
  asks which of them are in that state. On/off sensors (motion, doors, gas, leak) can be asked about too.
  You do not know the state; the home answers. A polite command ("kapatır mısın?") is still a command.
"""

# Teach the output shapes. Keep these off the devices and phrasings in demo/cases.jsonl,
# or the batch score measures copying instead of discrimination.
EXAMPLES: list[tuple[str, dict]] = [
    ("Banyo ışığını yüzde 40 yap",
     {"kind": "command", "actions": [
         {"op": "light.turn_on", "entity": "light.bathroom", "params": {"brightness_pct": 40}}]}),
    ("Kombiyi 22 dereceye ayarla",
     {"kind": "command", "actions": [
         {"op": "climate.set_temperature", "entity": "climate.combi_boiler", "params": {"temperature": 22}}]}),
    ("Bulaşık makinesini kapat ve balkon ışığını aç",
     {"kind": "command", "actions": [
         {"op": "switch.turn_off", "entity": "switch.dishwasher"},
         {"op": "light.turn_on", "entity": "light.balcony"}]}),
    ("Tuvalet kapısı 15 dakika açık kalırsa tuvalet ışığını kapat",
     {"kind": "automation",
      "triggers": [{"type": "state", "entity": "binary_sensor.toilet_door", "to": "on", "for": "00:15:00"}],
      "actions": [{"op": "light.turn_off", "entity": "light.toilet"}]}),
    ("Gün batımından sonra balkon kapısı açılırsa balkon ışığını aç",
     {"kind": "automation",
      "triggers": [{"type": "state", "entity": "binary_sensor.balcony_door", "to": "on"}],
      "conditions": [{"type": "sun", "after": "sunset"}],
      "actions": [{"op": "light.turn_on", "entity": "light.balcony"}]}),
    ("Hafta içi her sabah 06:30'da kombiyi aç",
     {"kind": "automation",
      "triggers": [{"type": "time", "at": "06:30", "weekdays": ["mon", "tue", "wed", "thu", "fri"]}],
      "actions": [{"op": "climate.set_hvac_mode", "entity": "climate.combi_boiler",
                   "params": {"hvac_mode": "heat"}}]}),
    ("Girişte hareket olunca giriş kapısı lambasını aç",
     {"kind": "automation",
      "triggers": [{"type": "state", "entity": "binary_sensor.entrance_motion", "to": "on"}],
      "actions": [{"op": "light.turn_on", "entity": "light.entrance_door"}]}),
    ("Çocuk odası ışığını yüzde 120 yap",
     {"kind": "reject", "reason": "unsupported_device"}),
    ("Kamerayı kapat",
     {"kind": "clarify", "options": ["camera.entrance", "camera.garden"]}),
    ("Garaj kapısını aç",
     {"kind": "reject", "reason": "unsupported_device"}),
    ("Bana bir fıkra anlat",
     {"kind": "reject", "reason": "out_of_scope"}),
]


# For a registry with "features: [toggle]"; same rule as EXAMPLES about demo/cases.jsonl and
# demo/state_cases.jsonl.
TOGGLE_EXAMPLES: list[tuple[str, dict]] = [
    ("Balkon ışığı yanıyorsa söndür, yanmıyorsa yak",
     {"kind": "command", "actions": [{"op": "light.toggle", "entity": "light.balcony"}]}),
]


GROUP_EXAMPLES: list[tuple[str, dict]] = [
    ("Açık olan pencereleri kapat",
     {"kind": "command", "actions": [{"op": "cover.close_cover", "entity": "all", "only": "open"}]}),
]


QUERY_EXAMPLES: list[tuple[str, dict]] = [
    ("Balkon kapısı açık mı?", {"kind": "query", "entity": "binary_sensor.balcony_door"}),
    ("Hangi fanlar çalışıyor?", {"kind": "query", "entity": "all", "only": "on"}),
]


FEATURE_RULES = {"toggle": TOGGLE_RULES, "group": GROUP_RULES, "query": QUERY_RULES}
FEATURE_EXAMPLES = {"toggle": TOGGLE_EXAMPLES, "group": GROUP_EXAMPLES, "query": QUERY_EXAMPLES}


def examples(registry: dict, offered: list[str] | None = None) -> list[tuple[str, dict]]:
    """The few-shot examples: the base ones, then those of the features offered (default: all of the home's)."""
    feats = features(registry) if offered is None else offered
    return EXAMPLES + [ex for f in FEATURE_EXAMPLES if f in feats for ex in FEATURE_EXAMPLES[f]]


def compact(obj: object) -> str:
    """The form the grammar emits: no spaces, keys in the given order."""
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def display_name(entity: dict) -> str:
    return entity.get("name_tr") or entity["name"]


def capabilities(entity: dict) -> str:
    """What the grammar lets the model do with this entity, in words. Toggle services are left out: TOGGLE_RULES
    names them once, and the request check offers them only when the request leaves the direction open
    (on every device line they made Qwen3-1.7B drift on plain requests, 2026-12-16)."""
    dom = domain_of(entity["id"])
    if dom == "light":
        modes = entity.get("color_modes") or []
        if modes == ["onoff"]:
            return "turn_on, turn_off"
        if "rgb" in modes:
            return "turn_on (brightness_pct 1-100, rgb_color [r,g,b]), turn_off"
        return "turn_on (brightness_pct 1-100), turn_off"
    if dom == "climate":
        parts = []
        if "temperature" in entity:
            t = entity["temperature"]
            parts.append(f"set_temperature (temperature {t['min']}-{t['max']})")
        if entity.get("hvac_modes"):
            parts.append("set_hvac_mode (hvac_mode " + "/".join(map(str, entity["hvac_modes"])) + ")")
        return ", ".join(parts)
    if dom == "select":
        return "select_option (option " + "/".join(map(str, entity.get("options", []))) + ")"
    if dom == "sensor":
        return f"value in {entity['unit']}" if entity.get("unit") else "value"
    if dom == "binary_sensor":
        return "state on/off"
    parts = list(SIMPLE_SERVICES.get(dom, []))
    if dom == "fan" and entity.get("preset_modes"):
        parts.append("set_preset_mode (preset_mode " + "/".join(map(str, entity["preset_modes"])) + ")")
    if dom == "cover" and "position" in entity:
        p = entity["position"]
        parts.append(f"set_cover_position (position {p['min']}-{p['max']})")
    return ", ".join(parts)


def system_prompt(registry: dict, offered: list[str] | None = None) -> str:
    """offered: the features the request check offers for this request (default: all of the home's). Their
    rules go at the end, so a request offered none gets the plain prompt, and the cached prefix is the same
    for every request (Qwen3-1.7B drifted on plain requests when every rule was always there, 2026-12-16)."""
    feats = features(registry) if offered is None else offered

    def line(e: dict) -> str:
        return f'- {e["id"]} "{display_name(e)}": {capabilities(e)}'

    entities = registry["entities"]
    devices = [line(e) for e in entities if domain_of(e["id"]) not in READ_ONLY]
    sensors = [line(e) for e in entities if domain_of(e["id"]) in READ_ONLY]
    extra = "".join(FEATURE_RULES[f] for f in FEATURE_RULES if f in feats)
    return (RULES + state_values(entities)
            + "\nDevices you can control (id \"Turkish name\": services):\n" + "\n".join(devices)
            + "\n\nSensors (read-only, only for automation triggers and conditions):\n" + "\n".join(sensors) + "\n"
            + ("\nMore rules:\n" + extra if extra else ""))


def state_values(entities: list[dict]) -> str:
    """The "to" / "state" values the grammar allows per domain, in the generator's order."""
    present = {domain_of(e["id"]) for e in entities}
    rows = []
    for dom, base in DOMAIN_STATES.items():
        if dom not in present:
            continue
        values = list(base)
        if dom == "climate":  # the generator appends each climate entity's own hvac modes
            values += [str(m) for e in entities if domain_of(e["id"]) == dom
                       for m in e.get("hvac_modes", []) if str(m) not in values]
            values = list(dict.fromkeys(values))
        rows.append(f"  {dom}: {', '.join(values)}")
    if "select" in present:
        rows.append("  select: that entity's options")
    return "\nState values for \"to\" and \"state\":\n" + "\n".join(rows) + "\n"


def build_messages(registry: dict, query: str, few_shot: bool = True,
                   state: list[str] | None = None, offered: list[str] | None = None) -> list[dict]:
    """state: decoded device lines (demo/state.py describe()), only with --state-in-prompt.
    offered: the features the request check offers (default: all of the home's).

    They go after the fixed system prompt and the examples, so the cached prefix stays the same.
    """
    messages = [{"role": "system", "content": system_prompt(registry, offered)}]
    if few_shot:
        for example_query, output in examples(registry, offered):
            messages.append({"role": "user", "content": example_query})
            messages.append({"role": "assistant", "content": compact(output)})
    if state:
        query = "Current state:\n" + "\n".join(state) + "\n\nRequest: " + query
    messages.append({"role": "user", "content": query})
    return messages
