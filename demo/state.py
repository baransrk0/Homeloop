"""Home state as one packed byte vector, and a resolver that checks commands against it.

Follows "Akıllı Ev Durumlarının Bit-Packing ile Kodlanması" (docs/state-bitpacking.md):

    byte 0            schema version
    bitboards         ON, OPEN, MOTION, ALARM, LOCKED: one bit per device, bit i = device i
                      (registry order), each board a run of little-endian uint32 words
    slots             per-device values (brightness, temperature, mode ...), byte-aligned,
                      fields packed from bit 0 up, ranges stored with an offset (code = value - min)

Everything, a bitboard bit or a slot field, is a Field: a bit offset and a width over the whole
vector read as one little-endian integer. So a command is a mask M and a target T, and the
resolver is the team's rule (2026-11-27): no-op when (old & M) == T, conflict when two actions
write the same bits with different values, new = (old & ~M) | T.

The layout is generated from the registry, like the grammar, and every range is the grammar's own
range, so any command the grammar allows fits its field. State words are the grammar's state words
(grammar_gen.DOMAIN_STATES). The model never reads the bits: describe() turns the vector into short
text for people and, only when asked (--state-in-prompt), for the prompt. Numeric sensor readings
are telemetry and stay out of the vector.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from grammar_gen import ACTION_DOMAINS, SIMPLE_SERVICES, TOGGLE_SERVICES, domain_of, toggle_services

# Bump when the layout of an existing home changes (order, widths, boards). A stored vector
# carries it in byte 0; decode() refuses another version. tests/test_state.py pins the layout.
SCHEMA_VERSION = 1
WORD_BITS = 32
BOARDS = ("ON", "OPEN", "MOTION", "ALARM", "LOCKED")

# Which board a domain's on/off-like state lives in. climate has none: its mode is in its slot.
DOMAIN_BOARD = {"light": "ON", "switch": "ON", "fan": "ON", "siren": "ON", "camera": "ON",
                "media_player": "ON", "cover": "OPEN", "valve": "OPEN", "lock": "LOCKED"}
# binary_sensor kinds (homes/*.yaml) -> board. A kind missing here fails at startup.
SENSOR_BOARD = {"door_contact": "OPEN", "window_contact": "OPEN", "refrigerator": "OPEN", "tap": "OPEN",
                "motion": "MOTION", "presence": "MOTION",
                "gas": "ALARM", "flame": "ALARM", "smoke": "ALARM", "leak": "ALARM", "rain": "ALARM",
                "panic_button": "ALARM"}
# Board bit 1 / 0 in the domain's own state words (grammar_gen.DOMAIN_STATES; a test keeps them in step).
# camera and media_player say more than on/off: their slot holds the rest.
BIT_WORDS = {"lock": ("locked", "unlocked"), "cover": ("open", "closed"), "valve": ("open", "closed")}
ON_OFF = ("on", "off")
CAMERA_MODES = ("streaming", "recording")   # camera slot; bit 0 = "idle"
PLAYBACK = ("on", "playing", "paused")      # media_player slot; bit 0 = "off" ("idle" is read as "on")
PERCENT = (0, 100)                          # brightness_pct and position
RGB = ("red", "green", "blue")

# Services the resolver accepts per domain: the grammar's (allowlist; a sensor has none).
SERVICES = {dom: set(SIMPLE_SERVICES.get(dom, ())) for dom in ACTION_DOMAINS}
SERVICES["light"] |= {"turn_on", "turn_off"}
SERVICES["climate"] |= {"set_temperature", "set_hvac_mode"}
SERVICES["fan"] |= {"set_preset_mode"}
SERVICES["cover"] |= {"set_cover_position"}
SERVICES["select"] |= {"select_option"}
for _dom, _svcs in TOGGLE_SERVICES.items():   # per entity: grammar_gen.toggle_services()
    SERVICES[_dom] |= set(_svcs)
BIT_SERVICES = {"turn_on": 1, "turn_off": 0, "lock": 1, "unlock": 0,
                "open_cover": 1, "close_cover": 0, "open_valve": 1, "close_valve": 0}
VALUE_SERVICES = {"set_temperature": "temperature", "set_hvac_mode": "hvac_mode",
                  "set_preset_mode": "preset_mode", "select_option": "option"}


@dataclass(frozen=True)
class Field:
    bit: int                 # offset from bit 0 of the vector
    width: int
    lo: int = 0              # value of code 0 (offset coding)
    hi: int = 1
    names: tuple[str, ...] = ()   # enum values; code = index

    @property
    def mask(self) -> int:
        return ((1 << self.width) - 1) << self.bit

    def encode(self, value: object) -> int:
        """Value -> bits at this field's place. Raises ValueError outside the range (fail closed)."""
        if self.names:
            if value not in self.names:
                raise ValueError(f"{value!r} is not one of {list(self.names)}")
            code = self.names.index(value)
        else:
            if isinstance(value, bool) or not isinstance(value, int) or not self.lo <= value <= self.hi:
                raise ValueError(f"{value!r} is outside {self.lo}-{self.hi}")
            code = value - self.lo
        return code << self.bit

    def decode(self, vector: int) -> object:
        code = (vector >> self.bit) & ((1 << self.width) - 1)
        if self.names:
            return self.names[code] if code < len(self.names) else f"reserved:{code}"
        return code + self.lo


def bits_for(count: int) -> int:
    """ceil(log2 count), at least 1: 6 modes -> 3 bits (two codes left for new modes)."""
    return max(1, (count - 1).bit_length())


def range_field(bit: int, lo: int, hi: int) -> Field:
    return Field(bit, bits_for(hi - lo + 1), lo, hi)


def enum_field(bit: int, names) -> Field:
    names = tuple(str(n) for n in names)
    return Field(bit, bits_for(len(names)), names=names)


def slot_spec(entity: dict) -> list[tuple[str, str, object]]:
    """The value fields an entity keeps in its slot: (name, 'range' | 'enum', bounds or names)."""
    dom = domain_of(entity["id"])
    if dom == "light":
        modes = entity.get("color_modes") or []
        if modes == ["onoff"]:
            return []
        rgb = [(c, "range", (0, 255)) for c in RGB] if "rgb" in modes else []
        return [("brightness_pct", "range", PERCENT)] + rgb
    if dom == "climate":
        spec = []
        if entity.get("hvac_modes"):
            spec.append(("hvac_mode", "enum", entity["hvac_modes"]))
        if "temperature" in entity:
            spec.append(("temperature", "range", (entity["temperature"]["min"], entity["temperature"]["max"])))
        return spec
    if dom == "cover" and "position" in entity:
        return [("position", "range", (entity["position"]["min"], entity["position"]["max"]))]
    if dom == "fan" and entity.get("preset_modes"):
        return [("preset_mode", "enum", entity["preset_modes"])]
    if dom == "camera":
        return [("mode", "enum", CAMERA_MODES)]
    if dom == "media_player":
        return [("playback", "enum", PLAYBACK)]
    if dom == "select":
        return [("option", "enum", entity["options"])]
    return []


def board_of(entity: dict) -> str | None:
    dom = domain_of(entity["id"])
    if dom == "binary_sensor":
        if entity.get("kind") not in SENSOR_BOARD:
            raise ValueError(f"{entity['id']}: binary_sensor kind {entity.get('kind')!r} has no bitboard "
                             f"(add it to SENSOR_BOARD in demo/state.py)")
        return SENSOR_BOARD[entity["kind"]]
    return DOMAIN_BOARD.get(dom)


def rgb_writes(rgb: object) -> dict[str, object]:
    if not (isinstance(rgb, list) and len(rgb) == 3):
        raise ValueError(f"rgb_color {rgb!r} is not [r,g,b]")
    return dict(zip(RGB, rgb))


def end_position(f: Field, is_open: bool) -> int:
    """Open = top, closed = bottom, so a blind at 30 % is neither "already open" nor "already closed"."""
    return f.hi if is_open else f.lo


@dataclass
class Layout:
    entities: list[dict]
    index: dict[str, int]                          # entity id -> device index (bit in every board)
    boards: dict[str, str]                         # entity id -> its board (devices with a state bit)
    board_offset: dict[str, int]                   # board -> byte offset
    board_bytes: int
    fields: dict[str, dict[str, Field]]            # entity id -> field name -> Field ("state" = board bit)
    slot_offset: dict[str, tuple[int, int]]        # entity id -> (byte offset, size)
    size: int                                      # bytes

    @classmethod
    def from_registry(cls, registry: dict) -> Layout:
        entities = registry["entities"]
        words = -(-len(entities) // WORD_BITS)     # 73 devices -> 3 uint32 words per board
        board_bytes = words * WORD_BITS // 8
        board_offset = {b: 1 + i * board_bytes for i, b in enumerate(BOARDS)}
        boards: dict[str, str] = {}
        fields: dict[str, dict[str, Field]] = {}
        slots: dict[str, tuple[int, int]] = {}
        offset = 1 + len(BOARDS) * board_bytes
        for i, e in enumerate(entities):
            own: dict[str, Field] = {}
            board = board_of(e)
            if board:
                boards[e["id"]] = board
                own["state"] = Field(board_offset[board] * 8 + i, 1)
            bit = offset * 8
            for name, kind, spec in slot_spec(e):
                f = range_field(bit, *spec) if kind == "range" else enum_field(bit, spec)
                own[name] = f
                bit += f.width
            used = -(-(bit - offset * 8) // 8)
            if used:
                slots[e["id"]] = (offset, used)
                offset += used
            fields[e["id"]] = own
        index = {e["id"]: i for i, e in enumerate(entities)}
        return cls(entities, index, boards, board_offset, board_bytes, fields, slots, offset)

    # ------------------------------------------------------------ vectors
    def to_bytes(self, vector: int) -> bytes:
        return vector.to_bytes(self.size, "little")

    def decode(self, data: bytes) -> int:
        if len(data) != self.size:
            raise ValueError(f"state vector is {len(data)} bytes, this home's layout has {self.size}")
        if data[0] != SCHEMA_VERSION:
            raise ValueError(f"state vector schema {data[0]}, this code reads {SCHEMA_VERSION}")
        return int.from_bytes(data, "little")

    def empty(self) -> int:
        """Everything off / closed / unlocked / idle, values at their lowest, first enum value.

        Lights keep full brightness while off, so turning one on without a value reads back at 100 %.
        """
        vector = SCHEMA_VERSION
        for own in self.fields.values():
            if "brightness_pct" in own:
                vector |= own["brightness_pct"].encode(own["brightness_pct"].hi)
        return vector

    def get(self, vector: int, eid: str, name: str = "state") -> object:
        return self.fields[eid][name].decode(vector)

    def bit_words(self, eid: str) -> tuple[str, str]:
        dom = domain_of(eid)
        return BIT_WORDS.get(dom, ON_OFF)

    def board_mask(self, ids: list[str]) -> int:
        """Group mask over the device bits (PDF "Grup maskeleri"): AND it with board()."""
        m = 0
        for eid in ids:
            m |= 1 << self.index[eid]
        return m

    def board(self, vector: int, name: str) -> int:
        return (vector >> (self.board_offset[name] * 8)) & ((1 << (self.board_bytes * 8)) - 1)

    # ------------------------------------------------------------ snapshot (YAML) in
    def from_snapshot(self, snapshot: dict | None, base: int | None = None) -> int:
        """{entity: state | {state:, <field>:...}} -> vector. Unlisted devices stay as in `base`
        (default empty()); a batch case's own state goes on top of --state this way."""
        if snapshot is not None and not isinstance(snapshot, dict):
            raise ValueError("a state snapshot is a mapping of entity id -> state")
        vector = self.empty() if base is None else base
        for eid, raw in (snapshot or {}).items():
            if eid not in self.fields:
                raise ValueError(f"snapshot: {eid} is not in this home")
            values = dict(raw) if isinstance(raw, dict) else {"state": raw}
            try:
                for name, value in self._snapshot_writes(eid, values).items():
                    f = self.fields[eid][name]
                    vector = (vector & ~f.mask) | f.encode(value)
            except (KeyError, ValueError) as e:
                raise ValueError(f"snapshot: {eid}: {e}") from None
        return vector

    def _snapshot_writes(self, eid: str, values: dict) -> dict[str, object]:
        own = self.fields[eid]
        writes: dict[str, object] = {}
        if "state" in values:
            state = values.pop("state")
            if isinstance(state, bool):            # bare YAML on/off read as True/False
                state = "on" if state else "off"
            state = str(state)
            if "state" in own:
                writes.update(self._state_writes(eid, state))
            elif "hvac_mode" in own:               # climate: its state is its mode
                writes["hvac_mode"] = state
            else:
                raise ValueError("has no state")
        if "rgb_color" in values and "red" in own:
            writes.update(rgb_writes(values.pop("rgb_color")))
        for name, value in values.items():
            if name not in own or name == "state":
                raise ValueError(f"unknown field {name!r} (has {', '.join(own) or 'none'})")
            if isinstance(value, bool) and own[name].names:   # hvac_mode: off read as False
                value = "on" if value else "off"
            writes[name] = value
        return writes

    def _state_writes(self, eid: str, state: str) -> dict[str, object]:
        own = self.fields[eid]
        if "mode" in own:                          # camera: idle | streaming | recording
            return {"state": 0} if state == "idle" else {"state": 1, "mode": state}
        if "playback" in own:                      # media_player: off | on | idle | playing | paused
            if state == "off":
                return {"state": 0}
            return {"state": 1, "playback": "on" if state == "idle" else state}
        on, off = self.bit_words(eid)
        if state not in (on, off):
            raise ValueError(f"state {state!r}, expected {on} or {off}")
        writes: dict[str, object] = {"state": int(state == on)}
        if "position" in own:                      # a given position still wins (written after)
            writes["position"] = end_position(own["position"], state == on)
        return writes

    # ------------------------------------------------------------ text out
    def describe(self, vector: int, ids: list[str] | None = None) -> list[str]:
        """One line per device, decoded values only (PDF "Modele verilen durum metni").

        Words are the grammar's state words. Values that mean nothing in the current state are
        left out: the brightness of a light that is off, the target of a climate that is off.
        """
        lines = []
        for e in self.entities:
            eid = e["id"]
            own = self.fields[eid]
            if not own or (ids is not None and eid not in ids):
                continue
            words: list[str] = []
            on = True
            if "state" in own:
                on = bool(own["state"].decode(vector))
                words.append(self.bit_words(eid)[0 if on else 1])
            if "mode" in own:
                words = [str(own["mode"].decode(vector)) if on else "idle"]
            if "playback" in own and on:
                words = [str(own["playback"].decode(vector))]
            if "hvac_mode" in own:
                mode = own["hvac_mode"].decode(vector)
                words.append(str(mode))
                on = mode != "off"
            if on:
                for name in ("brightness_pct", "temperature", "position", "preset_mode", "option"):
                    if name in own:
                        words.append(f"{name}={own[name].decode(vector)}")
                if "red" in own:
                    words.append("rgb_color=[{},{},{}]".format(*(own[c].decode(vector) for c in RGB)))
            lines.append(f"{eid} {' '.join(words)}")
        return lines

    def summary(self, vector: int) -> str:
        """Counts straight off the boards (popcount), as in the PDF's "Toplu komutlar ve sorgular"."""
        counts = [f"{name.lower()} {bin(self.board(vector, name)).count('1')}" for name in BOARDS]
        return f"{self.size} bytes · " + " · ".join(counts)

    def report(self, vector: int) -> list[str]:
        """Byte map, hex and decoded text: the debugging view the guide asks for (cli.py --show-state)."""
        rows = ["offset  size  content", f"{0:>6}  {1:>4}  schema version"]
        for b in BOARDS:
            rows.append(f"{self.board_offset[b]:>6}  {self.board_bytes:>4}  {b} bitboard "
                        f"({self.board_bytes // 4} x uint32 LE)")
        for eid, (off, size) in self.slot_offset.items():
            parts = [f"{n} {f.width}b" for n, f in self.fields[eid].items() if n != "state"]
            rows.append(f"{off:>6}  {size:>4}  {eid}: {', '.join(parts)}")
        rows += [f"total {self.size} bytes", "", self.to_bytes(vector).hex(" "), self.summary(vector)]
        return rows + self.describe(vector)


# ---------------------------------------------------------------- commands -> masks
def check_shape(action: object) -> tuple[str, str, str, dict]:
    """An action as the grammar writes it, or ValueError (replies are untrusted with --no-grammar)."""
    if not isinstance(action, dict):
        raise ValueError(f"action {action!r} is not an object")
    op, eid, params = action.get("op"), action.get("entity"), action.get("params", {})
    if not (isinstance(op, str) and "." in op and isinstance(eid, str) and isinstance(params, dict)):
        raise ValueError(f"action {action!r} needs a string op <domain>.<service>, a string entity "
                         f"and optional params object")
    dom, service = op.split(".", 1)
    return dom, service, eid, dict(params)


def toggled(layout: Layout, vector: int, eid: str, service: str) -> tuple[str, dict]:
    """The service and params a toggle means in this state: the opposite of what the device does now."""
    dom = domain_of(eid)
    own = layout.fields[eid]
    if dom == "climate":
        if own["hvac_mode"].decode(vector) != "off":
            return "set_hvac_mode", {"hvac_mode": "off"}
        return "set_hvac_mode", {"hvac_mode": next(m for m in own["hvac_mode"].names if m != "off")}
    on = own["state"].decode(vector) == 1
    if service == "media_play_pause":
        return ("media_pause" if on and own["playback"].decode(vector) == "playing" else "media_play"), {}
    if dom == "cover":
        return ("close_cover" if on else "open_cover"), {}
    return ("turn_off" if on else "turn_on"), {}


def action_writes(layout: Layout, vector: int, action: object) -> dict[str, object]:
    """What one action sets on its device, field by field, in state `vector` (a toggle reads it).
    Raises ValueError if it cannot."""
    dom, service, eid, params = check_shape(action)
    op = f"{dom}.{service}"
    if eid not in layout.fields:
        raise ValueError(f"{eid} is not in this home")
    if dom != domain_of(eid) or service not in SERVICES.get(dom, ()):
        raise ValueError(f"{op} is not a service of {eid}")
    own = layout.fields[eid]
    if service in ("toggle", "media_play_pause"):
        if service not in toggle_services(layout.entities[layout.index[eid]]):
            raise ValueError(f"{op} is not a service of {eid}")
        if params:
            raise ValueError(f"{op} on {eid}: unexpected params {sorted(params)}")
        service, params = toggled(layout, vector, eid, service)
    writes: dict[str, object] = {}
    if service in BIT_SERVICES:
        writes["state"] = BIT_SERVICES[service]
        if "position" in own and dom == "cover":
            writes["position"] = end_position(own["position"], service == "open_cover")
        if service == "turn_off" and "playback" in own:
            writes["playback"] = "on"              # off forgets playing / paused
        if service == "turn_on":
            if "brightness_pct" in params:
                writes["brightness_pct"] = params.pop("brightness_pct")
            if "rgb_color" in params:
                writes.update(rgb_writes(params.pop("rgb_color")))
    elif service in ("media_play", "media_pause"):
        writes.update(state=1, playback="playing" if service == "media_play" else "paused")
    elif service == "set_cover_position":
        position = params.pop("position", None)
        writes.update(position=position,
                      state=int(isinstance(position, int) and "position" in own and position > own["position"].lo))
    else:
        name = VALUE_SERVICES[service]
        writes[name] = params.pop(name, None)
        if service == "set_preset_mode":
            writes["state"] = 1                    # a preset turns the fan on, as in Home Assistant
    if params:
        raise ValueError(f"{op} on {eid}: unexpected params {sorted(params)}")
    for name in writes:
        if name not in own:
            raise ValueError(f"{op} on {eid}: no {name} field")
    return writes


def action_mask(layout: Layout, vector: int, action: object) -> tuple[int, int]:
    """(M, T): the bits this action writes in state `vector` and what it writes there."""
    m = t = 0
    writes = action_writes(layout, vector, action)
    own = layout.fields[action["entity"]]
    for name, value in writes.items():
        try:
            bits = own[name].encode(value)
        except ValueError as e:
            raise ValueError(f"{action['op']} on {action['entity']}: {name} {e}") from None
        m |= own[name].mask
        t |= bits
    return m, t


@dataclass
class Resolution:
    old: int
    new: int
    applied: list[dict] = field(default_factory=list)
    noops: list[dict] = field(default_factory=list)          # device already as asked
    conflicts: list[tuple[dict, dict]] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)          # actions the state cannot hold

    @property
    def refused(self) -> bool:
        return bool(self.conflicts or self.errors)


def expand_groups(layout: Layout, vector: int, actions: list, group: list[str] | None) -> list:
    """"entity":"all" -> one action per device: the request check's devices (`group`) in the op's domain,
    and with "only" just those whose board bit reads that word now. Other actions pass unchanged.
    Raises ValueError for a group without the check's devices (--no-check) or an "only" the domain lacks."""
    out = []
    for a in actions:
        if not (isinstance(a, dict) and a.get("entity") == "all"):
            out.append(a)
            continue
        if group is None:
            raise ValueError(f"{a.get('op')} on all: a group needs the request check's devices")
        dom = str(a.get("op", "")).split(".", 1)[0]
        only, params = a.get("only"), a.get("params") or {}
        for eid in group:
            if domain_of(eid) != dom or "state" not in layout.fields.get(eid, {}):
                continue
            if only is not None:
                words = layout.bit_words(eid)
                if only not in words:
                    raise ValueError(f"{a.get('op')} on all: only {only!r} is not one of {list(words)}")
                if layout.get(vector, eid) != (1 if only == words[0] else 0):
                    continue
            one = {"op": a["op"], "entity": eid}
            kept = {k: v for k, v in params.items() if k in layout.fields[eid]}   # no brightness on an on/off light
            if kept:
                one["params"] = kept
            out.append(one)
    return out


def resolve(layout: Layout, vector: int, actions: object, group: list[str] | None = None) -> Resolution:
    """Check a command's actions against the state; apply all of them or none.

    The order of actions does not matter: conflicts are found pairwise before anything is written,
    and a no-op is judged against the state before the command. `group`: the request check's devices,
    for "entity":"all" actions.
    """
    res = Resolution(vector, vector)
    if not isinstance(actions, list):
        res.errors.append(f"actions {actions!r} is not a list")
        return res
    try:
        actions = expand_groups(layout, vector, actions, group)
    except ValueError as e:
        res.errors.append(str(e))
        return res
    masks = []
    for a in actions:
        try:
            masks.append((a, *action_mask(layout, vector, a)))
        except ValueError as e:
            res.errors.append(str(e))
    for i, (a, ma, ta) in enumerate(masks):
        for b, mb, tb in masks[i + 1:]:
            if (ma & mb) & (ta ^ tb):
                res.conflicts.append((a, b))
    if res.refused:
        return res
    new = vector
    for a, m, t in masks:
        if (vector & m) == t:
            res.noops.append(a)
            continue
        new = (new & ~m) | t
        res.applied.append(a)
    res.new = new
    return res


def end_state(layout: Layout, vector: int, output: object, group: list[str] | None = None) -> int | None:
    """The state a reply leaves the home in, for scoring (cli.py --batch).

    A command goes through the resolver; automation, clarify and reject change nothing now.
    None when the reply is not an object or the resolver refuses the command.
    """
    if not isinstance(output, dict):
        return None
    if output.get("kind") != "command":
        return vector
    res = resolve(layout, vector, output.get("actions"), group)
    return None if res.refused else res.new


def changed(layout: Layout, old: int, new: int) -> list[tuple[str, str]]:
    """(entity, field) pairs that differ (XOR, PDF "Değişiklik tespiti")."""
    diff = old ^ new
    return [(eid, name) for eid, own in layout.fields.items() for name, f in own.items() if diff & f.mask]


def byte_diff(old: bytes, new: bytes) -> list[tuple[int, int]]:
    """(offset, new byte) for every byte that changed: what a device would send instead of the whole
    vector (open question 3 of the guide). No runtime caller yet: the demo has no device link."""
    if len(old) != len(new):
        raise ValueError("vectors of different size")
    return [(i, b) for i, (a, b) in enumerate(zip(old, new)) if a != b]


def apply_byte_diff(old: bytes, diff: list[tuple[int, int]]) -> bytes:
    """Rebuild the new vector. Offset 0 (the schema version) and offsets outside the vector are refused."""
    out = bytearray(old)
    for offset, value in diff:
        if not 1 <= offset < len(out) or not 0 <= value <= 255:
            raise ValueError(f"bad diff entry ({offset}, {value})")
        out[offset] = value
    return bytes(out)
