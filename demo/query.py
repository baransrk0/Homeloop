"""Answers to state questions ({"kind":"query",...}) from the packed state, as short Turkish lines.

The model only picks what is asked about: one device, or "all" of the request check's devices (with
"only", just those in one state). The answer comes from the state vector, so the model cannot make it
up. Numeric sensor readings are not in the vector, so they cannot be asked about yet.
"""
from __future__ import annotations

from state import Layout

WORDS = {"on": "açık", "off": "kapalı", "open": "açık", "closed": "kapalı", "locked": "kilitli",
         "unlocked": "kilidi açık", "playing": "çalıyor", "paused": "duraklatılmış", "idle": "kapalı",
         "streaming": "yayında", "recording": "kayıtta", "heat": "ısıtmada", "cool": "soğutmada",
         "auto": "otomatik modda", "dry": "nem almada", "fan_only": "fan modunda"}
# binary_sensor on/off says more by its board: motion, alarm (gas, flame, leak, rain, panic button).
SENSOR_WORDS = {"MOTION": {"on": "hareket var", "off": "hareket yok"},
                "ALARM": {"on": "alarm veriyor", "off": "normal"}}


def status(layout: Layout, vector: int, eid: str) -> str:
    """A device's state in words: "açık, %70", "ısıtmada, 21 °C", "hareket var"."""
    words = layout.describe(vector, [eid])[0].split(" ")[1:]
    own = SENSOR_WORDS.get(layout.boards.get(eid, ""), {}) if eid.startswith("binary_sensor.") else {}
    parts = []
    for w in words:
        name, _, value = w.partition("=")
        if not value:
            parts.append(own.get(w) or WORDS.get(w, w))
        elif name in ("brightness_pct", "position"):
            parts.append(f"%{value}")
        elif name == "temperature":
            parts.append(f"{value} °C")
        elif name in ("preset_mode", "option"):
            parts.append(f"{value} modu")
    return ", ".join(parts)


def targets(layout: Layout, vector: int, output: dict, group: list[str] | None) -> list[str]:
    """The devices a query asks about. Raises ValueError for "all" without the check's devices."""
    eid = output.get("entity")
    if eid != "all":
        if eid not in layout.fields:
            raise ValueError(f"{eid} is not in this home")
        return [eid]
    if group is None:
        raise ValueError("a question about all devices needs the request check's devices")
    only = output.get("only")
    found = []
    for e in group:
        if not layout.fields.get(e):
            continue
        if only is not None:
            words = layout.bit_words(e)
            if "state" not in layout.fields[e] or only not in words:
                continue
            if layout.get(vector, e) != (1 if only == words[0] else 0):
                continue
        found.append(e)
    return found


def answer(layout: Layout, names: dict[str, str], vector: int, output: dict,
           group: list[str] | None = None) -> list[str]:
    """The reply to a query, one line per device, or one line listing the devices in the asked state."""
    try:
        found = targets(layout, vector, output, group)
    except ValueError as e:
        return [f"Bunu cevaplayamam ({e})."]
    only = output.get("only")
    if output.get("entity") == "all" and only is not None:
        word = WORDS.get(only, only)
        if not found:
            return [f"{word[0].upper() + word[1:]} olan yok."]
        return [f"{word[0].upper() + word[1:]} olanlar ({len(found)}): " + ", ".join(names.get(e, e) for e in found) + "."]
    return [f"{names.get(e, e)}: {status(layout, vector, e)}." for e in found] or ["Sorulan cihaz yok."]
