"""Feedback: what the resolver did with a command, as short Turkish lines for the user.

The resolver (demo/state.py) already knows when a device is already as asked, when two actions
conflict and what each applied action changed; this module only says it. Pure logic: the state words
come from Layout.describe(), so they stay the grammar's words underneath.
"""
from __future__ import annotations

from state import Layout, Resolution, changed

WORDS = {"on": "açık", "off": "kapalı", "open": "açık", "closed": "kapalı", "locked": "kilitli",
         "unlocked": "kilidi açık", "playing": "çalıyor", "paused": "duraklatılmış", "idle": "kapalı",
         "streaming": "yayında", "recording": "kayıtta", "heat": "ısıtmada", "cool": "soğutmada",
         "auto": "otomatik modda", "dry": "nem almada", "fan_only": "fan modunda"}
VERBS = {"turn_on": "aç", "turn_off": "kapat", "lock": "kilitle", "unlock": "kilidi aç", "open_cover": "aç",
         "close_cover": "kapat", "open_valve": "aç", "close_valve": "kapat", "media_play": "çal",
         "media_pause": "duraklat", "toggle": "tersine çevir", "media_play_pause": "çal/duraklat"}


def status(layout: Layout, vector: int, eid: str) -> str:
    """A device's state in words: "açık, %70", "ısıtmada, 21 °C", "kapalı"."""
    words = layout.describe(vector, [eid])[0].split(" ")[1:]
    parts = []
    for w in words:
        name, _, value = w.partition("=")
        if not value:
            parts.append(WORDS.get(w, w))
        elif name in ("brightness_pct", "position"):
            parts.append(f"%{value}")
        elif name == "temperature":
            parts.append(f"{value} °C")
        elif name in ("preset_mode", "option"):
            parts.append(f"{value} modu")
    return ", ".join(parts)


def verb(op: str) -> str:
    service = op.split(".", 1)[-1]
    return VERBS.get(service, "ayarla")


def feedback(layout: Layout, names: dict[str, str], res: Resolution) -> list[str]:
    """One line per thing the user should know. A refused command changes nothing, so it says only why."""
    def name(eid: object) -> str:
        return names.get(str(eid), str(eid))

    if res.errors:
        return [f"Bunu yapamadım, hiçbir şey değişmedi ({'; '.join(res.errors)})."]
    if res.conflicts:
        return [f"{name(a['entity'])} için çelişen iki istek var ({verb(a['op'])} / {verb(b['op'])}); "
                f"hiçbir şey yapmadım. Hangisini istiyorsun?" for a, b in res.conflicts]
    lines = [f"{name(a['entity'])} zaten {status(layout, res.old, a['entity'])}." for a in res.noops]
    for eid in dict.fromkeys(eid for eid, _ in changed(layout, res.old, res.new)):
        lines.append(f"{name(eid)}: {status(layout, res.old, eid)} → {status(layout, res.new, eid)}.")
    return lines or ["Değişiklik yok."]
