"""Request check: narrows the grammar to what the request can mean, before the model decodes.

The full grammar allows every device of the home for every request, so "salondaki buzdolabını
kapat" can still come out as switch.oven: valid, but wrong. This check finds the device, room and
action words in the request (homes/lexicon.yaml) and builds a grammar for this request only:

- a device or room that is not in the home, a device that cannot be switched (a sensor), or a
  device that is not in the named room                       -> only reject (unsupported_device)
- nothing from the home at all                               -> only reject (out_of_scope)
- a percent or degree value outside every candidate's range   -> only reject (unsupported_device)
- a question about state ("kapı kilitli mi")                 -> only reject (out_of_scope): no query kind yet
- an action word but no device or room ("her şeyi kapat")     -> ask_target: no model call, ask what
- a device or room but no action word or value ("ışığı fişekle") -> ask_action: no model call,
  the caller asks the user what the word means (demo/dialog.py)
- a colour                                                    -> lights narrow to colour lights; none in
  the room -> only reject (unsupported_device)
- a relative change with no value ("ışıkları kıs")            -> ask_value: no model call, ask how much
- a room and an action but no device ("yatak odasını kapat")  -> only clarify between that room's devices
  that can do the action
- a singular device word with no room that two or more devices can act on (given the action word:
  "kapıyı aç" = unlock or open, "kapıyı kilitle" = lock only) -> only clarify between them; the
  other devices of the request are kept for the next turn (Plan.keep)
- otherwise                                                  -> only the devices that fit; sensors
  stay (automation triggers), clarify and reject stay; a trigger may hold "for" a time only when
  the request names a duration ("5 dakika")

Pure logic, no I/O beyond reading the lexicon. The model still writes the output; when only one
output is left, the grammar forces it. The decision rules here are policy: change them here, not
in the grammar generator.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from grammar_gen import SIMPLE_SERVICES, domain_of, generate, lit

READ_ONLY = ("sensor", "binary_sensor")
WHOLE_HOUSE = "all"
_FOLD = str.maketrans({"ı": "i", "ğ": "g", "ü": "u", "ş": "s", "ö": "o", "ç": "c", "â": "a", "î": "i", "û": "u"})
_QUANTIFIERS = ("tum", "butun", "hepsi", "all", "every", "both", "ikisi")
# A value the grammar would otherwise cut to fit: "yüzde 150" became brightness_pct 15 (2026-12-04).
_PERCENT_BEFORE, _PERCENT_AFTER, _DEGREE_AFTER = ("yuzde",), ("percent",), ("derece", "degree")
# A duration is a number followed by a unit. "saat" counts only after a number: "saat 9'da" is a clock time.
_DURATION_UNITS = ("dakika", "saniye", "minute", "second", "hour")
_COUNT_WORDS = ("bir", "iki", "uc", "dort", "bes", "alti", "yedi", "sekiz", "dokuz", "on", "yarim", "birkac")
# The question particle as its own word ("kapı kilitli mi"). "mısın" is left out: "açar mısın" is a request.
# There is no query kind yet, and "açık" starts like "aç", so a question could switch a light on (2026-12-04).
_QUESTION_PARTICLES = ("mi", "mu")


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
    category: str            # room | kind | verb | action | color | state | unknown_device | unknown_room
    target: str              # room id, kind, verb name or action group ("" for state and unknown_*)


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
    decision: str                      # narrowed | reject | clarify | out_of_scope | ask_action | ask_target
                                       # | ask_value
    reason: str                        # one line for the user
    candidates: list[str] = field(default_factory=list)   # action entities the grammar allows
    mentions: list[Mention] = field(default_factory=list)
    ask: str = ""                      # ask_action: the word it could not read; ask_target/ask_value: the action
    keep: list[str] = field(default_factory=list)   # clarify: the request's other devices, for the next turn


class Checker:
    def __init__(self, registry: dict, lexicon: dict) -> None:
        self.registry = registry
        self.entities: list[dict] = registry["entities"]
        self.parents: dict[str, str | None] = {k: (v or {}).get("is") for k, v in lexicon["kinds"].items()}
        self.verb_kinds: dict[str, list[str]] = {k: v["kinds"] for k, v in lexicon.get("verbs", {}).items()}
        # action group -> the services it can mean; None = any (lexicon "actions")
        self.action_services: dict[str, set[str] | None] = {
            k: (set(v["services"]) if v.get("services") else None) for k, v in lexicon.get("actions", {}).items()}
        self._validate(lexicon)
        self.words = self._words(lexicon)

    # ------------------------------------------------------------ setup
    def _validate(self, lexicon: dict) -> None:
        problems = []
        rooms = set(lexicon["rooms"]) | {WHOLE_HOUSE}
        # YAML 1.1 reads bare on/off/yes/no as booleans; a group name must stay text
        problems += [f"lexicon action group {k!r} is not text: quote it" for k in self.action_services
                     if not isinstance(k, str)]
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
        words += [make(w, "action", group) for group, spec in lexicon.get("actions", {}).items()
                  for w in spec["words"]]
        words += [make(w, "state", "") for w in lexicon.get("states", [])]
        words += [make(w, "color", "") for w in lexicon.get("colors", [])]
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
        actions = [m for m in mentions if m.category == "action"]
        colored = any(m.category == "color" for m in mentions)
        if any(fold(t) in _QUESTION_PARTICLES for t in tokenize(query)):
            return self._reject("out_of_scope", "a question about the home's state: no query kind yet",
                                mentions, decision="reject")
        if not (devices or verbs or rooms):
            if actions:
                return Plan("", "ask_target", f'"{actions[-1].text}" but no device or room ⇒ ask the user',
                            [], mentions, ask=actions[-1].text)
            return self._reject("out_of_scope", "no device, room or action of this home in the request",
                                mentions, decision="out_of_scope")

        allowed: list[dict] = []
        unplaced: list[tuple[Mention, list[dict]]] = []   # singular device words with no room, and their fits
        if devices:
            for d in devices:
                room = self.room_of(d, mentions)
                fits = [e for e in self.entities if self.is_kind(e["kind"], d.word.target) and self._in_room(e, room)]
                if not fits:
                    where = f" in the {room.word.target} (\"{room.text}\")" if room else ""
                    return self._reject("unsupported_device",
                                        f"no {d.word.target} (\"{d.text}\"){where} in this home", mentions)
                allowed += [e for e in fits if domain_of(e["id"]) not in READ_ONLY]
                if room is None and not d.plural:
                    unplaced.append((d, fits))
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
        if colored and any(domain_of(e["id"]) == "light" for e in allowed):
            allowed = [e for e in allowed if domain_of(e["id"]) != "light" or _colour_light(e)]
            if not allowed:
                return self._reject("unsupported_device", "no colour light among the candidates", mentions)
        ids = [e["id"] for e in allowed]
        if not any(self._is_sensor_word(m) for m in mentions):  # with a sensor, a number may be a threshold
            bad = out_of_range(query, allowed)
            if bad:
                return self._reject("unsupported_device", f"{bad} is outside the range of {', '.join(ids)}", mentions)
        if not (actions or verbs or values(query) or colored):
            word = unread_word(query, mentions)
            return Plan("", "ask_action", f'no action word I know{f" (\"{word}\")" if word else ""} ⇒ ask the user',
                        ids, mentions, ask=word)
        relative = [a for a in actions if a.word.target == "relative"]
        if relative and not values(query):
            return Plan("", "ask_value", f'"{relative[-1].text}" with no value ⇒ ask how much', ids, mentions,
                        ask=relative[-1].text)
        wanted = self._services(actions)
        if not devices and not verbs:  # a room and an action, no device: which of the room's devices?
            options = [e["id"] for e in allowed if wanted is None or wanted & services_of(e)]
            if len(options) >= 2:
                output = '{"kind":"clarify","options":["' + '","'.join(options) + '"]}'
                return Plan(f"root ::= {lit(output)}\n", "clarify",
                            f"no device named; {len(options)} devices in the room can do it", options, mentions)
        for d, fits in unplaced:
            fits = [e for e in fits if not colored or domain_of(e["id"]) != "light" or _colour_light(e)]
            # Any count and any domain: with 12 lights and no room the model picked one by few-shot
            # copying ("ışığı öldür" -> light.bathroom), and "kapıyı aç" unlocked the door (2026-12-04).
            options = [e["id"] for e in fits if domain_of(e["id"]) not in READ_ONLY
                       and (wanted is None or wanted & services_of(e))]
            if len(options) >= 2:
                output = '{"kind":"clarify","options":["' + '","'.join(options) + '"]}'
                return Plan(f"root ::= {lit(output)}\n", "clarify",
                            f'"{d.text}" fits {len(options)} devices and no room is given', options, mentions,
                            keep=[i for i in ids if i not in options])

        found = " · ".join(f"{m.text}→{m.word.target}" for m in mentions)
        return self._narrowed(query, allowed, found, mentions)

    def narrow_to(self, query: str, ids: list[str]) -> Plan:
        """The grammar for a request whose device the user named in a follow-up turn (demo/dialog.py)."""
        allowed = [e for e in self.entities if e["id"] in ids]
        return self._narrowed(query, allowed, "chosen by the user", self.find(query))

    def _narrowed(self, query: str, allowed: list[dict], found: str, mentions: list[Mention]) -> Plan:
        ids = [e["id"] for e in allowed]
        narrowed = dict(self.registry, entities=allowed + [e for e in self.entities
                                                           if domain_of(e["id"]) in READ_ONLY])
        shown = ", ".join(ids[:4]) + (f", … ({len(ids)} in all)" if len(ids) > 4 else "")
        hold = names_duration(query)
        return Plan(generate(narrowed, durations=hold), "narrowed",
                    f"{found} ⇒ only {shown}" + ("" if hold else " (no duration)"), ids, mentions)

    def _services(self, actions: list[Mention]) -> set[str] | None:
        """The services the request's action words can mean; None when any (no word, or a "set" word)."""
        groups = [self.action_services.get(a.word.target) for a in actions]
        if not groups or any(g is None for g in groups):
            return None
        return set().union(*groups)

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


def values(query: str) -> list[tuple[int, str]]:
    """The percent and degree values in the request: "yüzde 50" -> [(50, "%")]."""
    tokens = [fold(t) for t in tokenize(query)]
    found = []
    for i, tok in enumerate(tokens):
        value = _leading_int(tok)
        if value is None:
            continue
        before = tokens[i - 1] if i else ""
        after = tokens[i + 1] if i + 1 < len(tokens) else ""
        if before in _PERCENT_BEFORE or after.startswith(_PERCENT_AFTER) or f"%{value}" in query or f"{value}%" in query:
            found.append((value, "%"))
        elif after.startswith(_DEGREE_AFTER):
            found.append((value, "°"))
    return found


def out_of_range(query: str, allowed: list[dict]) -> str | None:
    """'150%' when a percent or degree value in the request fits none of the candidates that take one."""
    for value, unit in values(query):
        ranges = [r for r in (_value_range(e, unit) for e in allowed) if r]
        if ranges and not any(lo <= value <= hi for lo, hi in ranges):
            return f"{value}{unit}"
    return None


def _colour_light(entity: dict) -> bool:
    return "rgb" in (entity.get("color_modes") or [])


def services_of(entity: dict) -> set[str]:
    """The services the grammar lets this entity take (grammar_gen.py)."""
    dom = domain_of(entity["id"])
    if dom == "light":
        return {"turn_on", "turn_off"}
    if dom == "climate":
        return {"set_hvac_mode"} | ({"set_temperature"} if "temperature" in entity else set())
    if dom == "select":
        return {"select_option"}
    extra = {"set_preset_mode"} if entity.get("preset_modes") else set()
    extra |= {"set_cover_position"} if dom == "cover" and "position" in entity else set()
    return set(SIMPLE_SERVICES.get(dom, [])) | extra


def unread_word(query: str, mentions: list[Mention]) -> str:
    """The last word no lexicon entry matched (Turkish puts the verb last); "" if there is none."""
    covered = {m.start + k for m in mentions for k in range(len(m.word.stems))}
    raw = tokenize(query)
    rest = [t for i, t in enumerate(raw) if i not in covered and _leading_int(t) is None]
    return tr_lower(rest[-1]) if rest else ""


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
