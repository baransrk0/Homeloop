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
range, so any command the grammar allows fits its field. The model never reads the bits: describe()
turns the vector into short text for people and, only when asked (--state-in-prompt), for the prompt.
Numeric sensor readings are telemetry and stay out of the vector.
"""
from __future__ import annotations

import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))
from grammar_gen import domain_of  # noqa: E402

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
# Bit = 1 / bit = 0, as Home Assistant states (snapshot input and describe() output).
BOARD_STATES = {"ON": ("on", "off"), "OPEN": ("open", "closed"), "LOCKED": ("locked", "unlocked"),
                "MOTION": ("on", "off"), "ALARM": ("on", "off")}
PLAYBACK = ("on", "playing", "paused")   # media_player slot; "off" is the ON bit
PERCENT = (0, 100)                         # brightness_pct and position; 0 = none / closed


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


def enum_field(bit: int, names: list) -> Field:
    names = tuple(str(n) for n in names)
    return Field(bit, bits_for(len(names)), names=names)


def slot_spec(entity: dict) -> list[tuple[str, str, object]]:
    """The value fields an entity keeps in its slot: (name, 'range' | 'enum', bounds or names)."""
    dom = domain_of(entity["id"])
    if dom == "light":
        modes = entity.get("color_modes") or []
        if modes == ["onoff"]:
            return []
        rgb = [(c, "range", (0, 255)) for c in ("red", "green", "blue")] if "rgb" in modes else []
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


@dataclass
class Layout:
    entities: list[dict]
    index: dict[str, int]                          # entity id -> device index (bit in every board)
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
        fields: dict[str, dict[str, Field]] = {}
        slots: dict[str, tuple[int, int]] = {}
        offset = 1 + len(BOARDS) * board_bytes
        for i, e in enumerate(entities):
            own: dict[str, Field] = {}
            board = board_of(e)
            if board:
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
        return cls(entities, index, board_offset, board_bytes, fields, slots, offset)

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
        """Everything off / closed / unlocked, values at their lowest, first enum value."""
        return SCHEMA_VERSION

    def get(self, vector: int, eid: str, name: str = "state") -> object:
        return self.fields[eid][name].decode(vector)

    def board_mask(self, ids: list[str]) -> int:
        """Group mask over the device bits (PDF "Grup maskeleri"): shift it to a board with board()."""
        m = 0
        for eid in ids:
            m |= 1 << self.index[eid]
        return m

    def board(self, vector: int, name: str) -> int:
        return (vector >> (self.board_offset[name] * 8)) & ((1 << (self.board_bytes * 8)) - 1)

    # ------------------------------------------------------------ snapshot (YAML) in
    def from_snapshot(self, snapshot: dict | None) -> int:
        """{entity: state | {state:, <field>:...}} -> vector. Unlisted devices stay as empty()."""
        if snapshot is not None and not isinstance(snapshot, dict):
            raise ValueError("a state snapshot is a mapping of entity id -> state")
        vector = self.empty()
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
            rgb = values.pop("rgb_color")
            if not (isinstance(rgb, list) and len(rgb) == 3):
                raise ValueError(f"rgb_color {rgb!r} is not [r,g,b]")
            writes.update(zip(("red", "green", "blue"), rgb))
        for name, value in values.items():
            if name not in own or name == "state":
                raise ValueError(f"unknown field {name!r} (has {', '.join(own) or 'none'})")
            if isinstance(value, bool) and own[name].names:   # hvac_mode: off read as False
                value = "on" if value else "off"
            writes[name] = value
        return writes

    def _state_writes(self, eid: str, state: str) -> dict[str, object]:
        f = self.fields[eid]
        board = self._board_name(f["state"])
        if "playback" in f:                        # media_player: off | on | idle | playing | paused
            if state == "off":
                return {"state": 0}
            return {"state": 1, "playback": "on" if state == "idle" else state}
        on, off = BOARD_STATES[board]
        if state not in (on, off):
            raise ValueError(f"state {state!r}, expected {on} or {off}")
        writes: dict[str, object] = {"state": int(state == on)}
        if "position" in f:                        # open = top, closed = bottom, unless a position is given
            writes["position"] = f["position"].hi if state == on else f["position"].lo
        if "brightness_pct" in f and state == on:  # "on" alone = full brightness, unless one is given
            writes["brightness_pct"] = f["brightness_pct"].hi
        return writes

    # ------------------------------------------------------------ text out
    def describe(self, vector: int, ids: list[str] | None = None) -> list[str]:
        """One line per device, decoded values only (PDF "Modele verilen durum metni").

        Values that mean nothing in the current state are left out: brightness of a light that is off.
        """
        lines = []
        for e in self.entities:
            eid = e["id"]
            own = self.fields[eid]
            if not own or (ids is not None and eid not in ids):
                continue
            parts = []
            on = True
            if "state" in own:
                board = self._board_name(own["state"])
                on = bool(own["state"].decode(vector))
                parts.append(BOARD_STATES[board][0 if on else 1])
            if own.get("hvac_mode") and own["hvac_mode"].decode(vector) == "off":
                on = False                         # climate off: its target means nothing
            for name, f in own.items():
                if name == "state" or (not on and name != "hvac_mode"):
                    continue
                value = f.decode(vector)
                if name == "playback":
                    parts[0] = str(value)          # media_player: on | playing | paused instead of on
                elif name == "hvac_mode":
                    parts.insert(0, str(value))
                elif name in ("red", "green", "blue"):
                    continue
                else:
                    parts.append(f"{name}={value}")
            if "red" in own and on:
                parts.append("rgb_color=[{},{},{}]".format(*(own[c].decode(vector) for c in ("red", "green", "blue"))))
            lines.append(f"{eid} {' '.join(parts)}")
        return lines

    def _board_name(self, f: Field) -> str:
        return next(b for b in BOARDS if f.bit // 8 - self.board_offset[b] in range(self.board_bytes))

    def summary(self, vector: int) -> str:
        """Counts straight off the boards (popcount), as in the PDF's "Toplu komutlar ve sorgular"."""
        counts = [f"{name.lower()} {bin(self.board(vector, name)).count('1')}" for name in BOARDS]
        return f"{self.size} bytes · " + " · ".join(counts)


# ---------------------------------------------------------------- commands -> masks
def action_writes(layout: Layout, action: dict) -> dict[str, object]:
    """What one action sets on its device, field by field. Raises ValueError if it cannot."""
    eid, op, params = action["entity"], action["op"], dict(action.get("params") or {})
    if eid not in layout.fields:
        raise ValueError(f"{eid} is not in this home")
    own = layout.fields[eid]
    dom, service = op.split(".", 1)
    if dom != domain_of(eid):
        raise ValueError(f"{op} does not apply to {eid}")
    writes: dict[str, object] = {}
    if service in ("turn_on", "turn_off", "lock", "unlock", "open_cover", "close_cover",
                   "open_valve", "close_valve") and "state" in own:
        writes["state"] = int(service in ("turn_on", "lock", "open_cover", "open_valve"))
        if service == "turn_off" and "playback" in own:
            writes["playback"] = "on"
        if "position" in own and service in ("open_cover", "close_cover"):
            p = own["position"]           # open = top, closed = bottom: a blind at 30 % is not "open"
            writes["position"] = p.hi if service == "open_cover" else p.lo
    elif service in ("media_play", "media_pause") and "playback" in own:
        writes.update(state=1, playback="playing" if service == "media_play" else "paused")
    elif service == "set_cover_position" and "position" in own:
        writes.update(position=params.pop("position", None))
        writes["state"] = int(isinstance(writes["position"], int) and writes["position"] > own["position"].lo)
    elif service == "set_temperature" and "temperature" in own:
        writes["temperature"] = params.pop("temperature", None)
    elif service == "set_hvac_mode" and "hvac_mode" in own:
        writes["hvac_mode"] = params.pop("hvac_mode", None)
    elif service == "set_preset_mode" and "preset_mode" in own:
        writes.update(state=1, preset_mode=params.pop("preset_mode", None))
    elif service == "select_option" and "option" in own:
        writes["option"] = params.pop("option", None)
    else:
        raise ValueError(f"{op} cannot be applied to {eid}")
    if service == "turn_on":
        if "brightness_pct" in params:
            writes["brightness_pct"] = params.pop("brightness_pct")
        if "rgb_color" in params:
            rgb = params.pop("rgb_color")
            if not (isinstance(rgb, list) and len(rgb) == 3):
                raise ValueError(f"rgb_color {rgb!r} is not [r,g,b]")
            writes.update(zip(("red", "green", "blue"), rgb))
    if params:
        raise ValueError(f"{op} on {eid}: unexpected params {sorted(params)}")
    for name in writes:
        if name not in own:
            raise ValueError(f"{op} on {eid}: no {name} field")
    return writes


def action_mask(layout: Layout, action: dict) -> tuple[int, int]:
    """(M, T): the bits this action writes and what it writes there."""
    m = t = 0
    writes = action_writes(layout, action)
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


def resolve(layout: Layout, vector: int, actions: list[dict]) -> Resolution:
    """Check a command's actions against the state; apply all of them or none.

    The order of actions does not matter: conflicts are found pairwise before anything is written.
    """
    res = Resolution(vector, vector)
    masks = []
    for a in actions:
        try:
            masks.append((a, *action_mask(layout, a)))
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


def changed(layout: Layout, old: int, new: int) -> list[str]:
    """Which device fields differ (XOR, PDF "Değişiklik tespiti"): ["light.kitchen state", ...]."""
    diff = old ^ new
    return [f"{eid} {name}" for eid, own in layout.fields.items()
            for name, f in own.items() if diff & f.mask]


def byte_diff(old: bytes, new: bytes) -> list[tuple[int, int]]:
    """(offset, new byte) for every byte that changed: what a device sends instead of the whole vector."""
    if len(old) != len(new):
        raise ValueError("vectors of different size")
    return [(i, b) for i, (a, b) in enumerate(zip(old, new)) if a != b]


def apply_byte_diff(old: bytes, diff: list[tuple[int, int]]) -> bytes:
    out = bytearray(old)
    for offset, value in diff:
        out[offset] = value
    return bytes(out)


def layout_table(layout: Layout) -> list[str]:
    """Byte map of the vector, for docs and debugging."""
    rows = ["offset  size  content", f"{0:>6}  {1:>4}  schema version"]
    for b in BOARDS:
        rows.append(f"{layout.board_offset[b]:>6}  {layout.board_bytes:>4}  {b} bitboard "
                    f"({layout.board_bytes // 4} x uint32 LE)")
    for eid, (off, size) in layout.slot_offset.items():
        parts = [f"{n} {f.width}b" for n, f in layout.fields[eid].items() if n != "state"]
        rows.append(f"{off:>6}  {size:>4}  {eid}: {', '.join(parts)}")
    rows.append(f"total {layout.size} bytes")
    return rows


if __name__ == "__main__":
    import yaml

    if len(sys.argv) not in (2, 3):
        sys.exit("usage: python3 demo/state.py HOME.yaml [SNAPSHOT.yaml]")
    lay = Layout.from_registry(yaml.safe_load(Path(sys.argv[1]).read_text(encoding="utf-8")))
    print("\n".join(layout_table(lay)))
    if len(sys.argv) == 3:
        vec = lay.from_snapshot(yaml.safe_load(Path(sys.argv[2]).read_text(encoding="utf-8")))
        print()
        print(lay.to_bytes(vec).hex(" "))
        print(lay.summary(vec))
        print("\n".join(lay.describe(vec)))
