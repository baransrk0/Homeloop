"""HomeLoop GBNF grammar generator (v2).

Reads a home registry (YAML) and writes a llama.cpp GBNF grammar that only
lets the model emit commands, automations, clarifications or rejections for
the devices in that home. For homes that only use light, switch, lock and
climate (like demo-home.yaml) the output matches generator v1 rule for rule.

v2 adds: fan, cover, valve, siren, camera, media_player, select (actions);
binary_sensor (state triggers/conditions); sensor (numeric_state
triggers/conditions); per-entity climate ranges; light colour modes.
Optional "features:" in the registry: toggle (services whose direction the state decides) and
group ("entity":"all", optionally "only" devices in one state) and query (questions about the state).

Usage (Python 3.10+, needs PyYAML):
    python3 tools/grammar_gen.py homes/demo-home-extended.yaml > grammars/demo-home-extended.gbnf

The output has one rule per line, so gbnf_testkit.py can parse it.
"""
from __future__ import annotations

import sys
from pathlib import Path

import yaml

VERSION = 2
MAX_ACTIONS = 4        # actions ::= "[" action ( "," action ){0,3} "]"
MAX_TRIGGERS = 3
MAX_CONDITIONS = 3
CLARIFY_OPTIONS = 2    # v1: exactly two options of the same domain

# Domain order = rule order in the grammar.
ACTION_DOMAINS = ["light", "switch", "lock", "climate", "fan", "cover", "valve",
                  "siren", "camera", "media_player", "select"]
STATE_DOMAINS = ACTION_DOMAINS + ["binary_sensor"]
ALL_DOMAINS = STATE_DOMAINS + ["sensor"]

# Plain on/off-style services per domain (op = "<domain>.<service>").
SIMPLE_SERVICES = {
    "switch": ["turn_on", "turn_off"],
    "lock": ["lock", "unlock"],
    "fan": ["turn_on", "turn_off"],
    "cover": ["open_cover", "close_cover"],
    "valve": ["open_valve", "close_valve"],
    "siren": ["turn_on", "turn_off"],
    "camera": ["turn_on", "turn_off"],
    "media_player": ["turn_on", "turn_off", "media_play", "media_pause"],
}

# Optional parts of the grammar a registry turns on with a top-level "features:" list.
FEATURES = ("toggle", "group", "query")
# "toggle" (2026-12-16): services that leave the direction to the device's state ("tersine çevir",
# "açıksa kapat, kapalıysa aç"). The model does not see the state; the resolver (demo/state.py) reads
# it and picks turn_on/turn_off, open/close, play/pause. Home Assistant has these services too. No lock
# toggle (unsafe, and Home Assistant has none); climate only with exactly two modes, one of them "off".
TOGGLE_SERVICES = {"light": ["toggle"], "switch": ["toggle"], "climate": ["toggle"], "fan": ["toggle"],
                   "cover": ["toggle"], "media_player": ["toggle", "media_play_pause"]}
# "group" (2026-12-16): "entity":"all" for "tüm/bütün X", "açık olan X": every device the request check found
# for the request, or with "only" just those in one state. The resolver expands it (demo/state.py
# expand_groups), so a group may reach more devices than the action limit. The model does not see the state.
GROUP_SERVICES = {"light": ["turn_on", "turn_off"], **{d: SIMPLE_SERVICES[d] for d in
                  ("switch", "lock", "fan", "cover", "valve", "siren", "camera", "media_player")}}
# "query" (2026-12-16): {"kind":"query","entity":<id>} asks for one device's state, "entity":"all" (+ "only") for
# the request check's devices. The code answers from the state; the model only picks what is asked about.
QUERY_ONLY = ["on", "off", "open", "closed", "locked", "unlocked"]
# "only" words: the domain's board bit as 1 / 0 (demo/state.py BIT_WORDS; a test keeps them in step).
ONLY_WORDS = {"lock": ["locked", "unlocked"], "cover": ["open", "closed"], "valve": ["open", "closed"]}

# Values an entity of each domain can report (Home Assistant states).
DOMAIN_STATES = {
    "light": ["on", "off"],
    "switch": ["on", "off"],
    "lock": ["locked", "unlocked"],
    "climate": ["off", "heat", "cool", "auto"],   # v1 list; home modes are appended
    "fan": ["on", "off"],
    "cover": ["open", "closed"],
    "valve": ["open", "closed"],
    "siren": ["on", "off"],
    "camera": ["idle", "recording", "streaming"],
    "media_player": ["off", "on", "idle", "playing", "paused"],
    "binary_sensor": ["on", "off"],
}


# ---------------------------------------------------------------- helpers
def lit(text: str) -> str:
    """GBNF literal for raw text."""
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"') + '"'


def jstr(value: str) -> str:
    """GBNF literal for a JSON string value, e.g. "\\"light.kitchen\\""."""
    return lit('"' + value + '"')


def alts(items) -> str:
    return " | ".join(items)


def int_range(low: int, high: int) -> str:
    return alts(lit(str(i)) for i in range(low, high + 1))


def rname(text: str) -> str:
    return text.replace("_", "-").replace(".", "-")


def domain_of(entity_id: str) -> str:
    return entity_id.split(".", 1)[0]


def object_id(entity_id: str) -> str:
    return entity_id.split(".", 1)[1]


def entity_rule(domain: str) -> str:
    return f"{rname(domain)}-entity"


def op_prefix(op: str, entity_lit: str) -> str:
    return lit('{"op":"' + op + '","entity":') + " " + entity_lit


def op_fixed(op: str, entity_id: str) -> str:
    # v1 writes a fixed entity inside the opening literal.
    return lit('{"op":"' + op + '","entity":"' + entity_id + '"')


def features(registry: dict) -> set[str]:
    """The registry's "features:" list. An unknown name fails, so a typo does not silently drop a part."""
    names = registry.get("features") or []
    unknown = [f for f in names if f not in FEATURES]
    if unknown:
        raise SystemExit(f"unknown feature(s) {unknown} in the registry (known: {list(FEATURES)})")
    return set(names)


def toggle_services(entity: dict) -> list[str]:
    """The toggle services this entity gets when the registry has "features: [toggle]"."""
    dom = domain_of(entity["id"])
    if dom == "climate":
        modes = [str(m) for m in entity.get("hvac_modes", [])]
        return TOGGLE_SERVICES[dom] if len(modes) == 2 and "off" in modes else []
    return TOGGLE_SERVICES.get(dom, [])


# ---------------------------------------------------------------- generator
def generate(registry: dict, durations: bool = True) -> str:
    """durations=False drops the optional "for" from every trigger (the request check uses it when the
    request names no duration)."""
    home = registry["home"]
    entities = registry["entities"]
    by_domain: dict[str, list[dict]] = {d: [] for d in ALL_DOMAINS}
    for ent in entities:
        dom = domain_of(ent["id"])
        if dom not in by_domain:
            raise SystemExit(f"unsupported domain '{dom}' ({ent['id']})")
        by_domain[dom].append(ent)
    present = [d for d in ALL_DOMAINS if by_domain[d]]
    act_domains = [d for d in ACTION_DOMAINS if by_domain[d]]

    out = [f"# HomeLoop grammar for home '{home}', generator v{VERSION}.",
           "# Generated from the home registry; do not edit by hand.",
           "root ::= (set below)"]
    actions: list[str] = []
    entity_rules: list[str] = []

    def rule(name: str, body: str) -> None:
        out.append(f"{name} ::= {body}")

    # ---- light
    if by_domain["light"]:
        lights = by_domain["light"]
        kind = {e["id"]: ("rgb" if "rgb" in e.get("color_modes", [])
                          else "onoff" if e.get("color_modes") == ["onoff"]
                          else "dimmable") for e in lights}
        kinds = [k for k in ("dimmable", "rgb", "onoff") if k in kind.values()]
        pct = "light-turn-on-brightness-pct"
        if kinds in (["dimmable"], ["dimmable", "rgb"], ["rgb"], ["dimmable", "onoff"],
                     ["dimmable", "rgb", "onoff"], ["rgb", "onoff"]) and any(k != "onoff" for k in kinds):
            rule(pct, int_range(1, 100))
        if kinds == ["dimmable"]:
            rule("light-turn-on", op_prefix("light.turn_on", "light-entity")
                 + " ( " + lit(',"params":{"brightness_pct":') + f" {pct} " + lit("}") + " )? " + lit("}"))
        else:
            branches = []
            if "dimmable" in kinds:
                branches.append(op_prefix("light.turn_on", "light-dimmable-entity")
                                + " ( " + lit(',"params":{"brightness_pct":') + f" {pct} " + lit("}") + " )? " + lit("}"))
            if "rgb" in kinds:
                rule("color-byte", '[0-9] | [1-9] [0-9] | "1" [0-9] [0-9] | "2" [0-4] [0-9] | "25" [0-5]')
                rule("light-rgb-color", lit("[") + " color-byte " + lit(",") + " color-byte " + lit(",") + " color-byte " + lit("]"))
                rule("light-rgb-params", lit('"brightness_pct":') + f" {pct} ( " + lit(',"rgb_color":')
                     + " light-rgb-color )? | " + lit('"rgb_color":') + " light-rgb-color")
                branches.append(op_prefix("light.turn_on", "light-rgb-entity")
                                + " ( " + lit(',"params":{') + " light-rgb-params " + lit("}") + " )? " + lit("}"))
            if "onoff" in kinds:
                branches.append(op_prefix("light.turn_on", "light-onoff-entity") + " " + lit("}"))
            rule("light-turn-on", alts(branches))
            for k in kinds:
                entity_rules.append(f"light-{k}-entity ::= " + alts(jstr(e["id"]) for e in lights if kind[e["id"]] == k))
        rule("light-turn-off", op_prefix("light.turn_off", "light-entity") + " " + lit("}"))
        actions += ["light-turn-on", "light-turn-off"]

    # ---- switch, lock (simple)
    for dom in ("switch", "lock"):
        if by_domain[dom]:
            for svc in SIMPLE_SERVICES[dom]:
                name = f"{rname(dom)}-{rname(svc)}"
                rule(name, op_prefix(f"{dom}.{svc}", entity_rule(dom)) + " " + lit("}"))
                actions.append(name)

    # ---- climate (per-entity ranges and modes)
    climates = by_domain["climate"]
    if climates:
        temp = [e for e in climates if "temperature" in e]
        for e in temp:
            t = e["temperature"]
            rule(f"climate-{rname(object_id(e['id']))}-temperature", int_range(int(t["min"]), int(t["max"])))
        if temp:
            rule("climate-set-temperature", alts(
                op_fixed("climate.set_temperature", e["id"]) + " " + lit(',"params":{"temperature":')
                + f" climate-{rname(object_id(e['id']))}-temperature " + lit("}") + " " + lit("}") for e in temp))
            actions.append("climate-set-temperature")
        modes = [e for e in climates if e.get("hvac_modes")]
        for e in modes:
            rule(f"climate-{rname(object_id(e['id']))}-hvac-mode", alts(jstr(str(m)) for m in e["hvac_modes"]))
        if modes:
            rule("climate-set-hvac-mode", alts(
                op_fixed("climate.set_hvac_mode", e["id"]) + " " + lit(',"params":{"hvac_mode":')
                + f" climate-{rname(object_id(e['id']))}-hvac-mode " + lit("}") + " " + lit("}") for e in modes))
            actions.append("climate-set-hvac-mode")

    # ---- fan
    if by_domain["fan"]:
        for svc in SIMPLE_SERVICES["fan"]:
            rule(f"fan-{rname(svc)}", op_prefix(f"fan.{svc}", "fan-entity") + " " + lit("}"))
            actions.append(f"fan-{rname(svc)}")
        presets = [e for e in by_domain["fan"] if e.get("preset_modes")]
        for e in presets:
            rule(f"fan-{rname(object_id(e['id']))}-preset-mode", alts(jstr(str(m)) for m in e["preset_modes"]))
        if presets:
            rule("fan-set-preset-mode", alts(
                op_fixed("fan.set_preset_mode", e["id"]) + " " + lit(',"params":{"preset_mode":')
                + f" fan-{rname(object_id(e['id']))}-preset-mode " + lit("}") + " " + lit("}") for e in presets))
            actions.append("fan-set-preset-mode")

    # ---- cover
    if by_domain["cover"]:
        for svc in SIMPLE_SERVICES["cover"]:
            rule(f"cover-{rname(svc)}", op_prefix(f"cover.{svc}", "cover-entity") + " " + lit("}"))
            actions.append(f"cover-{rname(svc)}")
        pos = [e for e in by_domain["cover"] if "position" in e]
        for e in pos:
            p = e["position"]
            rule(f"cover-{rname(object_id(e['id']))}-position", int_range(int(p["min"]), int(p["max"])))
        if pos:
            rule("cover-set-cover-position", alts(
                op_fixed("cover.set_cover_position", e["id"]) + " " + lit(',"params":{"position":')
                + f" cover-{rname(object_id(e['id']))}-position " + lit("}") + " " + lit("}") for e in pos))
            actions.append("cover-set-cover-position")

    # ---- valve, siren, camera, media_player (simple)
    for dom in ("valve", "siren", "camera", "media_player"):
        if by_domain[dom]:
            for svc in SIMPLE_SERVICES[dom]:
                name = f"{rname(dom)}-{rname(svc)}"
                rule(name, op_prefix(f"{dom}.{svc}", entity_rule(dom)) + " " + lit("}"))
                actions.append(name)

    # ---- select
    selects = [e for e in by_domain["select"] if e.get("options")]
    for e in selects:
        rule(f"select-{rname(object_id(e['id']))}-option", alts(jstr(str(o)) for o in e["options"]))
    if selects:
        rule("select-select-option", alts(
            op_fixed("select.select_option", e["id"]) + " " + lit(',"params":{"option":')
            + f" select-{rname(object_id(e['id']))}-option " + lit("}") + " " + lit("}") for e in selects))
        actions.append("select-select-option")

    # ---- toggle (registry feature): the resolver picks the direction from the state
    if "toggle" in features(registry):
        for dom, services in TOGGLE_SERVICES.items():
            ents = [e for e in by_domain[dom] if toggle_services(e)]
            for svc in services if ents else []:
                name = f"{rname(dom)}-{rname(svc)}"
                if len(ents) == len(by_domain[dom]):
                    rule(name, op_prefix(f"{dom}.{svc}", entity_rule(dom)) + " " + lit("}"))
                else:
                    rule(name, alts(op_fixed(f"{dom}.{svc}", e["id"]) + " " + lit("}") for e in ents))
                actions.append(name)

    # ---- group (registry feature): "entity":"all", the resolver picks the devices
    if "group" in features(registry):
        for dom, services in GROUP_SERVICES.items():
            if not by_domain[dom]:
                continue
            only = f"{rname(dom)}-only"
            rule(only, alts(jstr(w) for w in ONLY_WORDS.get(dom, ["on", "off"])))
            for svc in services:
                name = f"{rname(dom)}-{rname(svc)}-all"
                body = lit('{"op":"' + f"{dom}.{svc}" + '","entity":"all"') + " ( " + lit(',"only":') + f" {only} )?"
                pct = "light-turn-on-brightness-pct"
                if (dom, svc) == ("light", "turn_on") and any(r.startswith(pct + " ::=") for r in out):
                    body += " ( " + lit(',"params":{"brightness_pct":') + f" {pct} " + lit("}") + " )?"
                rule(name, body + " " + lit("}"))
                actions.append(name)

    # ---- command (none when nothing can be switched: a question about a sensor only)
    if actions:
        rule("action", alts(actions))
        rule("actions", lit("[") + " action ( " + lit(",") + f" action ){{0,{MAX_ACTIONS - 1}}} " + lit("]"))
        rule("command", lit('{"kind":"command","actions":') + " actions " + lit("}"))

    # ---- automation building blocks (v1)
    rule("hour", '[0-1] [0-9] | "2" [0-3]')
    rule("minute", "[0-5] [0-9]")
    rule("day", alts(jstr(d) for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")))
    rule("sun-event", alts(jstr(e) for e in ("sunrise", "sunset")))
    rule("duration", lit('"') + ' hour ":" minute ":" minute ' + lit('"'))
    hold = (" ( " + lit(',"for":') + " duration )? ") if durations else " "
    rule("time-trigger", lit('{"type":"time","at":"') + ' hour ":" minute ' + lit('"') + " ( "
         + lit(',"weekdays":') + " " + lit("[") + " day ( " + lit(",") + " day ){0,6} " + lit("]") + " )? " + lit("}"))
    rule("sun-trigger", lit('{"type":"sun","event":') + " sun-event " + lit("}"))
    rule("sun-condition", lit('{"type":"sun",') + " ( " + jstr("after") + " | " + jstr("before") + " ) "
         + lit(":") + " sun-event " + lit("}"))

    # ---- state triggers / conditions
    state_domains = [d for d in STATE_DOMAINS if by_domain[d] and d != "select"]
    for dom in state_domains:
        values = list(DOMAIN_STATES[dom])
        if dom == "climate":
            for e in climates:
                for m in e.get("hvac_modes", []):
                    if str(m) not in values:
                        values.append(str(m))
        rule(f"{rname(dom)}-state", alts(jstr(v) for v in values))
    trig, cond = [], []
    for dom in state_domains:
        ent, st = entity_rule(dom), f"{rname(dom)}-state"
        trig.append(lit('{"type":"state","entity":') + f" {ent} " + lit(',"to":') + f" {st}" + hold + lit("}"))
        cond.append(lit('{"type":"state","entity":') + f" {ent} " + lit(',"state":') + f" {st} " + lit("}"))
    for e in selects:
        opt = f"select-{rname(object_id(e['id']))}-option"
        trig.append(lit('{"type":"state","entity":') + " " + jstr(e["id"]) + " " + lit(',"to":') + f" {opt}" + hold + lit("}"))
        cond.append(lit('{"type":"state","entity":') + " " + jstr(e["id"]) + " " + lit(',"state":') + f" {opt} " + lit("}"))
    rule("state-trigger", alts(trig))
    rule("state-condition", alts(cond))

    triggers, conditions = ["time-trigger", "sun-trigger", "state-trigger"], ["sun-condition", "state-condition"]
    if by_domain["sensor"]:
        rule("number", '"-"? ( "0" | [1-9] [0-9]{0,5} ) ( "." [0-9]{1,2} )?')
        rule("numeric-bounds", lit(',"above":') + " number ( " + lit(',"below":') + " number )? | " + lit(',"below":') + " number")
        rule("numeric-trigger", lit('{"type":"numeric_state","entity":') + " sensor-entity numeric-bounds" + hold + lit("}"))
        rule("numeric-condition", lit('{"type":"numeric_state","entity":') + " sensor-entity numeric-bounds " + lit("}"))
        triggers.append("numeric-trigger")
        conditions.append("numeric-condition")
    rule("trigger", alts(triggers))
    rule("condition", alts(conditions))
    rule("triggers", lit("[") + " trigger ( " + lit(",") + f" trigger ){{0,{MAX_TRIGGERS - 1}}} " + lit("]"))
    rule("conditions", lit("[") + " condition ( " + lit(",") + f" condition ){{0,{MAX_CONDITIONS - 1}}} " + lit("]"))
    if actions:
        rule("automation", lit('{"kind":"automation","triggers":') + " triggers ( " + lit(',"conditions":')
             + " conditions )? " + lit(',"actions":') + " actions " + lit("}"))

    # ---- clarify: pick between devices of one domain
    multi = [d for d in act_domains if len(by_domain[d]) >= 2]
    n = CLARIFY_OPTIONS - 1
    for dom in multi:
        rule(f"{rname(dom)}-options", lit("[") + f" {entity_rule(dom)} ( " + lit(",") + f" {entity_rule(dom)} ){{{n},{n}}} " + lit("]"))
    if multi:
        rule("clarify", lit('{"kind":"clarify","options":') + " ( " + alts(f"{rname(d)}-options" for d in multi) + " ) " + lit("}"))
    # clarify only exists when some domain has two devices (always true for whole homes,
    # not for a registry narrowed to a few entities).
    asks = "query" in features(registry)
    if asks:
        doms = [d for d in STATE_DOMAINS if by_domain[d]]
        rule("query-only", alts(jstr(w) for w in QUERY_ONLY))
        rule("query", lit('{"kind":"query","entity":') + " ( " + alts(entity_rule(d) for d in doms) + " | "
             + jstr("all") + " ( " + lit(',"only":') + " query-only )? ) " + lit("}"))
    out[2] = "root ::= " + alts((["command", "automation"] if actions else []) + (["clarify"] if multi else [])
                                + (["query"] if asks else []) + ["reject"])
    rule("reject", lit('{"kind":"reject","reason":') + " ( " + jstr("unsupported_device") + " | " + jstr("out_of_scope") + " ) " + lit("}"))

    # ---- entities
    lights_split = any(r.startswith("light-") for r in entity_rules)
    for dom in present:
        if dom == "light" and lights_split:
            out.extend(entity_rules)
            kinds = [r.split(" ::=")[0] for r in entity_rules]
            out.append("light-entity ::= " + alts(kinds))
        else:
            out.append(f"{entity_rule(dom)} ::= " + alts(jstr(e["id"]) for e in by_domain[dom]))
    return "\n".join(out) + "\n"


def main(argv: list[str]) -> None:
    if len(argv) != 2:
        raise SystemExit("usage: python3 grammar_gen.py <home.yaml>")
    registry = yaml.safe_load(Path(argv[1]).read_text(encoding="utf-8"))
    sys.stdout.write(generate(registry))


if __name__ == "__main__":
    main(sys.argv)
