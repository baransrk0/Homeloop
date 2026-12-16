"""Request check: narrows the grammar to what the request can mean, before the model decodes.

The full grammar allows every device of the home for every request, so "salondaki buzdolabını
kapat" can still come out as switch.oven: valid, but wrong. This check finds the device, room and
action words in the request (homes/lexicon.yaml) and builds a grammar for this request only:

- a device or room that is not in the home, a device that cannot be switched (a sensor), or a
  device that is not in the named room                       -> only reject (unsupported_device)
- nothing from the home at all                               -> only reject (out_of_scope)
- a percent or degree value outside every candidate's range   -> only reject (unsupported_device)
- one device word that fits exactly two devices, no room      -> only clarify between them
- otherwise                                                  -> only the devices that fit; sensors
  stay (automation triggers), clarify and reject stay; a trigger may hold "for" a time only when
  the request names a duration ("5 dakika"), toggle (registry feature) only when it leaves the
  direction to the state, and a group ("entity":"all", registry feature) only for "tüm/bütün X" or
  "açık olan / kapalı kalan X"; the group is this plan's candidates. A question ("kilitli mi?", "kaç",
  "hangi"; query, registry feature) also takes on/off sensors (motion, doors, gas) as candidates

Pure logic, no I/O beyond reading the lexicon. The model still writes the output; when only one
output is left, the grammar forces it. The decision rules here are policy: change them here, not
in the grammar generator.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from grammar_gen import domain_of, generate, lit

READ_ONLY = ("sensor", "binary_sensor")
WHOLE_HOUSE = "all"
_FOLD = str.maketrans({"ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c", "â": "a", "î": "i", "û": "u"})
_QUANTIFIERS = ("tum", "butun", "hepsi", "all", "every", "both", "ikisi")
# A value the grammar would otherwise cut to fit: "yüzde 150" became brightness_pct 15 (2026-12-04).
_PERCENT_BEFORE, _PERCENT_AFTER, _DEGREE_AFTER = ("yuzde",), ("percent",), ("derece", "degree")
# A duration is a number followed by a unit. "saat" counts only after a number: "saat 9'da" is a clock time.
_DURATION_UNITS = ("dakika", "saniye", "minute", "second", "hour")
# A toggle leaves the direction to the state: a reversing word, or both directions as two "-sa/-se" branches
# ("açıksa kapat, kapalıysa aç"). Without one, toggle is not offered: Qwen3-1.7B wrote switch.toggle for
# "Sulama pompasını aç" when it was (2026-12-16), which turns an already running pump off.
_TOGGLE_WORDS = ("tersi", "degistir", "toggle")
_CONDITIONAL = re.compile(r"\w{2,}(?:sa|se)")
# A group reaches every candidate: only when the request says so ("tüm", "bütün", "hepsi") or picks
# devices by their state ("açık olan", "kapalı kalan"). A plain "ışıkları kapat" keeps listing devices.
_GROUP_WORDS = ("olan", "kalan")
# A question about the state: the "mı/mi/mu/mü" particle, "kaç", "hangi". Not "kapatır mısın": a polite
# command keeps the command grammar only.
# "kaç" only as a whole word: "kaçağı" (leak) starts the same.
_QUESTION_WORDS = ("mi", "mu", "midir", "mudur", "kac")
_QUESTION_STARTS = ("hangi",)
_COUNT_WORDS = ("bir", "iki", "uc", "dort", "bes", "alti", "yedi", "sekiz", "dokuz", "on", "yarim", "birkac")


def tr_lower(text: str) -> str:
    return text.replace("I", "ı").replace("İ", "i").lower()


def fold(text: str) -> str:
    """Lower-case the Turkish way, then drop Turkish letters and apostrophes: "Işığı" -> "isigi"."""
    text = tr_lower(text).translate(_FOLD)
    return re.sub(r"['’`]", "", text)


def tokenize(text: str) -> list[str]:
    return re.findall(r"\w+(?:['’]\w+)*", text)


@dataclass(frozen=True)
class Word:
    stems: tuple[str, ...]   # folded; each matches the start of one request word
    exact: bool              # trailing $ in the lexicon: whole words only
    category: str            # room | kind | verb | unknown_device | unknown_room
    target: str              # room id, kind or verb name ("" for unknown_*)


@dataclass
class Mention:
    word: Word
    text: str                # the request's own words
    start: int               # token index
    plural: bool

    @property
    def category(self) -> str:
        return self.word.category


@dataclass
class Plan:
    grammar: str                       # GBNF for this request
    decision: str                      # narrowed | reject | clarify | out_of_scope
    reason: str                        # one line for the user
    candidates: list[str] = field(default_factory=list)   # action entities the grammar allows
    mentions: list[Mention] = field(default_factory=list)
    features: list[str] = field(default_factory=list)     # registry features this grammar offers (toggle, ...)


class Checker:
    def __init__(self, registry: dict, lexicon: dict) -> None:
        self.registry = registry
        self.entities: list[dict] = registry["entities"]
        self.parents: dict[str, str | None] = {k: (v or {}).get("is") for k, v in lexicon["kinds"].items()}
        self.verb_kinds: dict[str, list[str]] = {k: v["kinds"] for k, v in lexicon.get("verbs", {}).items()}
        self._validate(lexicon)
        self.words = self._words(lexicon)

    # ------------------------------------------------------------ setup
    def _validate(self, lexicon: dict) -> None:
        problems = []
        rooms = set(lexicon["rooms"]) | {WHOLE_HOUSE}
        for kind, parent in self.parents.items():
            if parent is not None and parent not in self.parents:
                problems.append(f"lexicon kind {kind}: unknown parent {parent!r}")
        for verb, kinds in self.verb_kinds.items():
            problems += [f"lexicon verb {verb}: unknown kind {k!r}" for k in kinds if k not in self.parents]
        for e in self.entities:
            if e.get("kind") not in self.parents:
                problems.append(f"{e['id']}: kind {e.get('kind')!r} is not in the lexicon")
            if e.get("room") not in rooms:
                problems.append(f"{e['id']}: room {e.get('room')!r} is not in the lexicon")
        if problems:
            raise ValueError("\n  ".join(["registry and lexicon do not match:"] + problems))

    @staticmethod
    def _words(lexicon: dict) -> list[Word]:
        def make(raw: str, category: str, target: str) -> Word:
            exact = raw.endswith("$")
            return Word(tuple(fold(raw.rstrip("$")).split()), exact, category, target)

        words = [make(w, "room", room) for room, ws in lexicon["rooms"].items() for w in ws]
        words += [make(w, "kind", kind) for kind, spec in lexicon["kinds"].items()
                  for w in (spec or {}).get("words", [])]
        words += [make(w, "verb", verb) for verb, spec in lexicon.get("verbs", {}).items() for w in spec["words"]]
        words += [make(w, "unknown_device", "") for w in lexicon.get("unknown_devices", [])]
        words += [make(w, "unknown_room", "") for w in lexicon.get("unknown_rooms", [])]
        return words

    # ------------------------------------------------------------ finding words
    def find(self, query: str) -> list[Mention]:
        raw = tokenize(query)
        tokens = [fold(t) for t in raw]
        quantified = any(t.startswith(_QUANTIFIERS) for t in tokens)
        mentions, i = [], 0
        while i < len(tokens):
            best, best_score = None, (0, 0)
            for w in self.words:
                n = len(w.stems)
                if i + n > len(tokens):
                    continue
                window = tokens[i:i + n]
                ok = window == list(w.stems) if w.exact else all(t.startswith(s) for t, s in zip(window, w.stems))
                score = (n, sum(map(len, w.stems)))
                if ok and score > best_score:
                    best, best_score = w, score
            if best is None:
                i += 1
                continue
            n = len(best.stems)
            rest = tokens[i + n - 1][len(best.stems[-1]):]
            plural = quantified or rest.startswith(("lar", "ler")) or rest in ("s", "es")
            mentions.append(Mention(best, tr_lower(" ".join(raw[i:i + n])), i, plural))
            i += n
        return mentions

    @staticmethod
    def room_of(m: Mention, mentions: list[Mention]) -> Mention | None:
        """The room a device word belongs to: the nearest room word before it ("salondaki buzdolabı"),
        else after it ("the oven in the living room"), never across another device word."""
        k = mentions.index(m)
        for direction in (range(k - 1, -1, -1), range(k + 1, len(mentions))):
            for j in direction:
                other = mentions[j]
                if other.category in ("room", "unknown_room"):
                    return other
                if other.category in ("kind", "verb", "unknown_device"):
                    break
        return None

    # ------------------------------------------------------------ deciding
    def is_kind(self, kind: str, wanted: str) -> bool:
        while kind is not None:
            if kind == wanted:
                return True
            kind = self.parents.get(kind)
        return False

    def _in_room(self, entity: dict, room: Mention | None) -> bool:
        return room is None or entity["room"] in (room.word.target, WHOLE_HOUSE)

    def plan(self, query: str) -> Plan:
        mentions = self.find(query)
        unknown = [m for m in mentions if m.category in ("unknown_device", "unknown_room")]
        if unknown:
            return self._reject("unsupported_device", f'"{unknown[0].text}" is not in this home', mentions)
        devices = [m for m in mentions if m.category == "kind"]
        verbs = [m for m in mentions if m.category == "verb"]
        rooms = [m for m in mentions if m.category == "room"]
        if not (devices or verbs or rooms):
            return self._reject("out_of_scope", "no device, room or action of this home in the request",
                                mentions, decision="out_of_scope")

        asking = "query" in (self.registry.get("features") or []) and names_query(query)
        allowed: list[dict] = []
        if devices:
            for d in devices:
                room = self.room_of(d, mentions)
                fits = [e for e in self.entities if self.is_kind(e["kind"], d.word.target) and self._in_room(e, room)]
                if not fits:
                    where = f" in the {room.word.target} (\"{room.text}\")" if room else ""
                    return self._reject("unsupported_device",
                                        f"no {d.word.target} (\"{d.text}\"){where} in this home", mentions)
                allowed += [e for e in fits if domain_of(e["id"]) not in READ_ONLY
                            or (asking and domain_of(e["id"]) == "binary_sensor")]
            if not allowed:
                names = ", ".join(f"{d.word.target} (\"{d.text}\")" for d in devices)
                return self._reject("unsupported_device", f"{names}: only a sensor here, nothing to switch", mentions)
        elif verbs:
            for v in verbs:
                room = self.room_of(v, mentions)
                allowed += [e for e in self.entities if domain_of(e["id"]) not in READ_ONLY and self._in_room(e, room)
                            and any(self.is_kind(e["kind"], k) for k in self.verb_kinds[v.word.target])]
            if not allowed:
                return self._reject("unsupported_device", f"nothing in this home for {verbs[0].text}", mentions)
        else:  # rooms only: that room's own devices, not the whole-house ones
            ids = {r.word.target for r in rooms}
            allowed = [e for e in self.entities if domain_of(e["id"]) not in READ_ONLY and e["room"] in ids]
            if not allowed:
                return self._reject("unsupported_device", f"nothing to control in {rooms[0].text}", mentions)

        seen: set[str] = set()
        allowed = [e for e in allowed if not (e["id"] in seen or seen.add(e["id"]))]
        ids = [e["id"] for e in allowed]
        if not any(self._is_sensor_word(m) for m in mentions):  # with a sensor, a number may be a threshold
            bad = out_of_range(query, allowed)
            if bad:
                return self._reject("unsupported_device", f"{bad} is outside the range of {', '.join(ids)}", mentions)
        single = devices[0] if len(devices) == 1 else None
        # "kaç priz", "hangi kamera": Turkish counts with a singular noun; that asks about all of them.
        many = asking and any(t == "kac" or t.startswith("hangi") for t in (fold(t) for t in tokenize(query)))
        if (single and not single.plural and not many and self.room_of(single, mentions) is None
                and len(ids) == 2 and domain_of(ids[0]) == domain_of(ids[1])):
            output = '{"kind":"clarify","options":["' + '","'.join(ids) + '"]}'
            return Plan(f"root ::= {lit(output)}\n", "clarify",
                        f'"{single.text}" fits 2 devices and no room is given', ids, mentions)

        narrowed = dict(self.registry, entities=allowed + [e for e in self.entities
                                                           if domain_of(e["id"]) in READ_ONLY and e not in allowed])
        shown = ", ".join(ids[:4]) + (f", … ({len(ids)} in all)" if len(ids) > 4 else "")
        found = " · ".join(f"{m.text}→{m.word.target}" for m in mentions)
        hold = names_duration(query)
        feats = self.registry.get("features") or []
        gates = {"toggle": names_toggle, "group": names_group, "query": names_query}
        offered = [f for f in feats if gates.get(f, lambda q: True)(query)]
        narrowed["features"] = offered
        return Plan(generate(narrowed, durations=hold), "narrowed",
                    f"{found} ⇒ only {shown}" + ("" if hold else " (no duration)")
                    + "".join(f" ({f})" for f in offered), ids, mentions, offered)

    def _is_sensor_word(self, m: Mention) -> bool:
        return m.category == "kind" and any(
            domain_of(e["id"]) in READ_ONLY and self.is_kind(e["kind"], m.word.target) for e in self.entities)

    @staticmethod
    def _reject(reason: str, why: str, mentions: list[Mention], decision: str = "reject") -> Plan:
        output = '{"kind":"reject","reason":"' + reason + '"}'
        return Plan(f"root ::= {lit(output)}\n", decision, f"{why} ⇒ reject ({reason})", [], mentions)


# ---------------------------------------------------------------- numbers in the request
def _leading_int(token: str) -> int | None:
    digits = ""
    for ch in token:
        if not ch.isdigit():
            break
        digits += ch
    return int(digits) if digits else None


def _value_range(entity: dict, unit: str) -> tuple[int, int] | None:
    """The range a percent or degree value has on this entity; None if it takes no such value."""
    dom = domain_of(entity["id"])
    if unit == "%":
        if dom == "light" and entity.get("color_modes") != ["onoff"]:
            return (1, 100)
        if dom == "cover" and "position" in entity:
            return (entity["position"]["min"], entity["position"]["max"])
    if unit == "°" and dom == "climate" and "temperature" in entity:
        return (entity["temperature"]["min"], entity["temperature"]["max"])
    return None


def out_of_range(query: str, allowed: list[dict]) -> str | None:
    """'150%' when a percent or degree value in the request fits none of the candidates that take one."""
    tokens = [fold(t) for t in tokenize(query)]
    for i, tok in enumerate(tokens):
        value = _leading_int(tok)
        if value is None:
            continue
        before = tokens[i - 1] if i else ""
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        if before in _PERCENT_BEFORE or after.startswith(_PERCENT_AFTER) or f"%{value}" in query or f"{value}%" in query:
            unit = "%"
        elif after.startswith(_DEGREE_AFTER):
            unit = "°"
        else:
            continue
        ranges = [r for r in (_value_range(e, unit) for e in allowed) if r]
        if ranges and not any(lo <= value <= hi for lo, hi in ranges):
            return f"{value}{unit}"
    return None


def names_duration(query: str) -> bool:
    """True for "5 dakika", "yarım saat", "2 hours"; false for a clock time like "saat 9'da"."""
    tokens = [fold(t) for t in tokenize(query)]
    for i, tok in enumerate(tokens):
        if tok.startswith(_DURATION_UNITS):
            return True
        before = tokens[i - 1] if i else ""
        if tok.startswith("saat") and (_leading_int(before) is not None or before in _COUNT_WORDS):
            return True
    return False


def names_toggle(query: str) -> bool:
    """True for "tersine çevir", "durumunu değiştir", "açıksa kapat, kapalıysa aç"; false for "aç", "kapat"."""
    tokens = [fold(t) for t in tokenize(query)]
    if any(t.startswith(_TOGGLE_WORDS) for t in tokens):
        return True
    return sum(bool(_CONDITIONAL.fullmatch(t)) for t in tokens) >= 2


def names_group(query: str) -> bool:
    """True for "tüm ışıkları", "açık olan prizleri", "kapalı kalan panjurları"; false for "ışıkları kapat"."""
    tokens = [fold(t) for t in tokenize(query)]
    return any(t.startswith(_QUANTIFIERS + _GROUP_WORDS) for t in tokens)


def names_query(query: str) -> bool:
    """True for "kapı kilitli mi", "kaç ışık açık", "hangi pencereler açık"; false for "kapatır mısın"."""
    tokens = [fold(t) for t in tokenize(query)]
    return any(t in _QUESTION_WORDS or t.startswith(_QUESTION_STARTS) for t in tokens)
