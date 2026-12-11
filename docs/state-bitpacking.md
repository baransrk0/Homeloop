# Home state as a packed vector (implementation of the bit-packing guide)

Source: "Akıllı Ev Durumlarının Bit-Packing ile Kodlanması" (Fatih, 2026-11-20). That guide defines
the scheme on a 14-device sample home. This page records how it is built for our registry
(`homes/demo-home-extended.yaml`, 73 entities), what was decided where the guide leaves a choice, and
the guide's open questions with their answers. Code: `demo/state.py`, tests: `tests/test_state.py`.

## What is built

| Guide section | Where |
|---|---|
| Bitboards ON, OPEN, MOTION, ALARM, LOCKED; bit i = device i | `Layout.from_registry`, `DOMAIN_BOARD`, `SENSOR_BOARD` |
| Bit count rules: enum ⌈log₂ n⌉, ranges with offset coding | `bits_for`, `range_field`, `enum_field`, `Field.encode` |
| Per-device slots, byte-aligned, fields from bit 0 | `slot_spec` |
| Byte 0 = schema version, little-endian | `SCHEMA_VERSION`, `Layout.to_bytes` / `decode` (refuses another version or size) |
| Group masks, bulk ops, popcount | `Layout.board_mask`, `Layout.board`, `Layout.summary` |
| Change detection by XOR | `changed()` (fields), `byte_diff` / `apply_byte_diff` (bytes) |
| Decoder text for the SLM bridge and debugging | `Layout.describe(vector, ids)` (the grammar's own state words), `Layout.report`, `cli.py --show-state` |
| One source: the registry | layout, masks, text and grammar are all generated from the same YAML |

The resolver from the team decision of 2026-11-27 sits on top. Every action becomes a mask `M` and
a target `T` over the whole vector (a bitboard bit and a slot field are the same thing, a `Field`
with a bit offset and a width):

- `(old & M) == T`: the device is already as asked, so the action is skipped (no-op).
- `(M1 & M2) & (T1 ^ T2) != 0`: two actions write the same bits with different values. That is a
  conflict, and the whole command is refused: nothing is written (fail closed).
- `new = (old & ~M) | T`. Conflicts are found before anything is written, so the order of
  actions does not matter.
- An action the state cannot hold refuses the command too. That covers a value outside its field, a
  service the domain does not have (an allowlist built from the grammar's services, so `lock.turn_off`
  or anything on a `binary_sensor` is refused), unexpected params, or a malformed action. The grammar
  should never let one through. With `--no-grammar` it can, so the resolver is the last guard. The CLI
  also runs the resolver only on replies the home grammar accepts.

## Our home's layout (85 bytes)

```
offset  size  content
     0     1  schema version
     1    12  ON bitboard (3 x uint32 LE)
    13    12  OPEN bitboard
    25    12  MOTION bitboard
    37    12  ALARM bitboard
    49    12  LOCKED bitboard
    61    24  slots: 8 dimmable lights (brightness_pct 7 b), RGB strip (7 + 3 x 8 b),
              3 climates (hvac_mode + temperature in one byte), 2 blinds (position 7 b),
              2 cameras (mode 1 b), 3 media players (playback 2 b), bedroom fan (preset 2 b),
              home mode (option 3 b)
```

The full table, the hex vector and the decoded text are printed by
`python3 demo/cli.py --state homes/demo-home-extended.state.yaml --show-state` (no model needed).
Measured on that snapshot: 85 bytes, against 1,842 bytes for the same states as compact JSON and
1,502 bytes as decoded text (54 lines). Turning on the bedroom light at
30 % changes 2 bytes (`[(3, 0x20), (71, 30)]`).

Decisions where the guide leaves a choice:

- **Ranges are the grammar's ranges, not 10 % steps.** The guide's own rule is that the grammar's ranges
  and the bit ranges are the same ("Gramer ile kısıtlama"). Our grammar allows `brightness_pct` 1–100
  and whole degrees per device, so brightness and position take 7 bits and temperature takes
  ⌈log₂(max − min + 1)⌉ bits. With 10 % steps, "yüzde 75" would be stored as 70 or 80 and read back as
  something else. `test_every_command_the_grammar_allows_fits_the_state` samples about 300 grammar
  outputs and maps every action without an error.
- **Domains to boards**: light, switch, fan, siren, camera and media_player → ON; cover and valve → OPEN;
  lock → LOCKED; climate → none (its mode is in the slot, like the guide's thermostat). binary_sensor
  goes by `kind`: door and window contacts, fridge door and tap → OPEN; motion → MOTION; gas, flame,
  rain and panic button → ALARM. A new kind with no board fails at startup.
- **Cover**: `open_cover` also writes position = max and `close_cover` writes position = min, so a
  blind at 30 % is not "already open". `set_cover_position p` sets OPEN = p > min.
- **State words are the grammar's** (`grammar_gen.DOMAIN_STATES`, a test keeps them in step), so the text
  the model may see says what the prompt teaches. Lights, switches, fans, sirens and binary sensors use
  `on/off`, locks `locked/unlocked`, covers and valves `open/closed`.
- **Camera**: the ON bit plus a mode `streaming | recording`. Off reads as `idle`.
- **Media player**: the ON bit plus playback `on | playing | paused` (HA `idle` is read as `on`). Play and pause
  turn it on, and turning it off forgets playing or paused.
- **Light brightness** stays at 100 % while off, so turning a light on without a value reads back at 100 %,
  the same as a snapshot `on`. A preset turns a fan on, as in Home Assistant.
- **Numeric sensors** are telemetry and stay out of the vector (guide: "Ölçüm geçmişi vektöre girmez").
  So `numeric_state` triggers are not evaluated from the vector.
- **Index stability**: device index = registry order. `test_layout_is_pinned` hashes every field's bit
  position, so reordering or inserting a device fails the test until `SCHEMA_VERSION` is bumped on purpose.

## The guide's open questions

1. **More than 32 (or 64) devices: split boards by room, or a wider integer?** A wider board, made of
   uint32 words: `words = ⌈devices / 32⌉`, little-endian, one after the other. Our home needs this
   today (73 devices → 3 words, 12 bytes per board). A device keeps one index in every board, and a
   group mask is still one AND per word. On a microcontroller this is `uint32_t board[3]`, the same
   shape as the Linux kernel's `DECLARE_BITMAP` (an array of machine words). Splitting by room would
   give a device two coordinates and make cross-room masks ("all lights") span boards. That is the
   cost the wider board avoids.
2. **One device, several fields in one command (brightness and colour): one line or several?** One
   action. Our output is Home Assistant style: `light.turn_on` takes `brightness_pct` and `rgb_color`
   together, the way HA's own service does. The resolver merges them into one mask, so "already at
   70 % but a different colour" is still a change, and the same device asked twice with different
   values is a conflict.
3. **Send the whole vector or only the changed bytes (XOR diff)?** Both. Changes go as
   `(offset, byte)` pairs (`byte_diff`), and the whole vector goes on connect and as a periodic
   resync, with the version byte checked on every full vector. This is Zigbee's attribute reporting
   model: report on change, plus a maximum interval for a full report
   ([ESP Zigbee SDK, ZCL reporting](https://docs.espressif.com/projects/esp-zigbee-sdk/en/latest/esp32/user-guide/zcl_general_report.html)).
   A lost diff is repaired by the next full vector. `apply_byte_diff` refuses offset 0 (the version
   byte) and offsets outside the vector. Neither function has a runtime caller yet, because the demo
   has no device link.

## State and the model

The guide's bridge sends the decoded state text to the SLM. The team decision of 2026-11-27 says the
model never sees state, and the resolver alone applies it. Other home assistants put live state in the
prompt and refresh it every turn: home-llm ([acon96/home-llm](https://github.com/acon96/home-llm), lines
like `light.kitchen 'Kitchen Light' = on;80%`, plus a GBNF grammar) and Home Assistant's LLM API
([developers.home-assistant.io/docs/core/llm](https://developers.home-assistant.io/docs/core/llm/)).
Both report that the context fills quickly on large homes.

The demo supports both, so the question can be measured instead of argued (CLAUDE.md, planned
evaluation (a)/(b)):

- Default: no state in the prompt. `--state SNAPSHOT.yaml` only turns on the resolver after the model.
- `--state-in-prompt`: the decoded lines are added to the last user message, after the fixed system
  prompt and the examples (the prompt-cache prefix does not change). They cover only the devices the
  request check left, as the guide's step 2 suggests ("yalnızca ilgili cihazlar"). There is none on
  reject and out_of_scope turns, because the grammar already fixes the reply there (the performance
  review measured about 408 tokens saved per such turn on Qwen3-1.7B).

## Corrections to the guide

- Page 9, "Örnek durumu kurmak": the printed hex dump has 29 bytes, but the guide's layout table has 30.
  One `00` of the LOCKED board is missing. The correct dump is
  `01 09 00 00 00 00 00 00 00 00 10 00 00 00 00 00 00 00 02 00 00 37 00 00 2c 0c 41 61 3d 26`
  (`test_pdf_thirty_byte_vector`). Every slot example (0x37, 0x2C, 0x0C, 0x41, 0x61 0x3D, 0x26) checks out
  (`test_pdf_slot_examples`).

## Open

- A clarify where one option is already as asked could act on the other one. On main a clarify does not
  carry the service, so this needs the clarify work on `feat/test-tui`.
- Relative requests ("biraz ısıt", toggles) and a `query` kind need state-free IR words, which the
  resolver would turn into values. Not built yet.
- `--batch` stays stateless. A test set with a snapshot per case is needed for condition (b).
