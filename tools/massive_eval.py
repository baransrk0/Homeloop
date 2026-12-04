"""Behaviour-level eval of the HomeLoop demo on MASSIVE v1.1 tr-TR, scenario iot.

Data: MASSIVE v1.1 (Amazon, CC BY 4.0, FitzGerald et al. 2022, https://github.com/alexa/massive).
It is not stored in this repo; fetch it once:
    curl -L -o massive.tar.gz https://amazon-massive-nlu-dataset.s3.amazonaws.com/amazon-massive-dataset-1.1.tar.gz
    tar -xzf massive.tar.gz 1.1/data/tr-TR.jsonl

Usage (from the repo root): python3 tools/massive_eval.py . 1.1/data/tr-TR.jsonl <test|dev|train> <model.gguf> <out.json>
Fix rules on dev, report on test or train; a split you tuned on no longer gives a fair number.

MASSIVE labels are intents + slots, not our IR, so each reply is put in one bucket:
  act_ok      a command whose every action has an op the intent allows and a device the request can mean
  asked       the system asked (which device / what word / what target)
  rejected_ok reject for a device or room the home does not have (coffee machine, vacuum, "ofis")
  missed      reject or out_of_scope for a request the home can do
  wrong       a command that acts on a device or with an op the request did not ask for
Expected devices come from MASSIVE's own house_place / device_type slots through the mapping
below, never from our lexicon, so the system is not graded by its own vocabulary.
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

REPO, DATA, PART, MODEL, OUT = sys.argv[1:6]
sys.path[:0] = [f"{REPO}/demo", f"{REPO}/tools"]
import cli  # noqa: E402
from llama_server import Client, LocalServer  # noqa: E402

# MASSIVE house_place stems -> our rooms. "all" = whole house, "any" = a room not named ("oda").
PLACES = [("oturma oda", "living_room"), ("salon", "living_room"), ("mutfak", "kitchen"),
          ("yatak oda", "bedroom"), ("banyo", "bathroom"), ("koridor", "hallway"), ("antre", "hallway"),
          ("çocuk oda", "kids_room"), ("tuvalet", "toilet"), ("balkon", "balcony"), ("bahçe", "garden"),
          ("giriş", "entrance"), ("ev", "all"), ("tüm", "all"), ("bütün", "all"), ("her yer", "all"),
          ("oda", "any"), ("bura", "any")]
UNSUPPORTED = {"iot_coffee", "iot_cleaning"}
OPS = {"iot_hue_lightoff": {"light.turn_off"}, "iot_hue_lighton": {"light.turn_on"},
       "iot_hue_lightdim": {"light.turn_on"}, "iot_hue_lightup": {"light.turn_on"},
       "iot_hue_lightchange": {"light.turn_on"}, "iot_wemo_on": {"switch.turn_on"},
       "iot_wemo_off": {"switch.turn_off"}}


def slots(annot: str) -> dict[str, str]:
    return {k: v for k, v in re.findall(r"\[(\w+) : ([^\]]+)\]", annot)}


def place_of(text: str | None) -> str | None:
    if not text:
        return None
    low = text.replace("I", "ı").replace("İ", "i").lower()
    for stem, room in PLACES:
        if low.startswith(stem) or f" {stem}" in f" {low}":
            return room
    return "unknown"


def targets(intent: str, s: dict, entities: list[dict]) -> set[str]:
    room = place_of(s.get("house_place"))
    def in_room(e): return room in (None, "all", "any") or e["room"] == room
    if intent.startswith("iot_hue"):
        pool = [e for e in entities if e["id"].startswith("light.")]
        if intent == "iot_hue_lightchange":
            pool = [e for e in pool if "rgb" in (e.get("color_modes") or [])]
    else:  # wemo: smart plugs; a "lamba" device means a lamp on a plug, so lights count too
        pool = [e for e in entities if e.get("kind") == "smart_plug"]
        if "lamba" in s.get("device_type", ""):
            pool += [e for e in entities if e["id"].startswith("light.")]
    return {e["id"] for e in pool if in_room(e)}


def bucket(intent: str, want: set[str], r, place: str | None) -> tuple[str, str]:
    plan, out = r.plan, r.output
    if plan is not None and plan.decision.startswith("ask_"):
        return "asked", plan.decision
    if not isinstance(out, dict):
        return "wrong", "no JSON"
    kind = out.get("kind")
    if kind == "clarify":
        return "asked", "clarify"
    if kind == "reject":  # right when the home has nothing that can do it
        ok = intent in UNSUPPORTED or place == "unknown" or not want
        return ("rejected_ok" if ok else "missed"), out.get("reason", "")
    acts = out.get("actions") or []
    if intent in UNSUPPORTED:
        return "wrong", "acted on a request for a device the home does not have"
    bad = [a for a in acts if a.get("op") not in OPS[intent] or a.get("entity") not in want]
    if intent == "iot_hue_lightchange":
        bad += [a for a in acts if "rgb_color" not in (a.get("params") or {})]
    if bad or not acts:
        return "wrong", json.dumps(bad[:1] or out, ensure_ascii=False)
    full = {a["entity"] for a in acts} == want
    return "act_ok", "all targets" if full else f"{len(acts)} of {len(want)} targets"


def main() -> None:
    rows = [json.loads(l) for l in Path(DATA).read_text(encoding="utf-8").splitlines()]
    rows = [r for r in rows if r["scenario"] == "iot" and r["partition"] == PART]
    args = cli.parse_args(["--model", MODEL])
    setup = cli.load_setup(args)
    entities = setup.registry["entities"]
    records = []
    with LocalServer(Path(MODEL), ctx=args.ctx) as url:
        client = Client(url)
        for row in rows:
            s = slots(row["annot_utt"])
            want = set() if row["intent"] in UNSUPPORTED else targets(row["intent"], s, entities)
            r = cli.ask(client, setup, row["utt"], args)
            b, why = bucket(row["intent"], want, r, place_of(s.get("house_place")))
            records.append({"id": row["id"], "utt": row["utt"], "intent": row["intent"], "slots": s,
                            "place": place_of(s.get("house_place")), "targets": sorted(want),
                            "decision": r.plan.decision if r.plan else None, "got": r.text,
                            "bucket": b, "why": why})
    table = collections.defaultdict(collections.Counter)
    for rec in records:
        table[rec["intent"]][rec["bucket"]] += 1
    total = collections.Counter(rec["bucket"] for rec in records)
    Path(OUT).write_text(json.dumps({"partition": PART, "n": len(records), "total": total,
                                     "by_intent": table, "records": records}, ensure_ascii=False, indent=1))
    cols = ("act_ok", "asked", "rejected_ok", "missed", "wrong")
    print(f"{'intent':22}{'n':>5}" + "".join(f"{c:>12}" for c in cols))
    for intent in sorted(table):
        n = sum(table[intent].values())
        print(f"{intent:22}{n:>5}" + "".join(f"{table[intent][c]:>12}" for c in cols))
    n = len(records)
    print(f"{'ALL':22}{n:>5}" + "".join(f"{total[c]:>12}" for c in cols))
    full = sum(1 for rec in records if rec["why"] == "all targets")
    print(f"act_ok with every target device: {full}/{total['act_ok']}")


if __name__ == "__main__":
    main()
