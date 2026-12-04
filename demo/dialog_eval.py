"""Multi-turn eval: does the whole system (check, follow-up question, model) end up right?

A case is one conversation, one JSON object per line:

    {"name": "light without a room", "turns": [
        {"say": "Işık aç", "expect": {"ask": "device", "options": ["light.kitchen", ...]}},
        {"say": "banyo",   "expect": {"kind": "command", "actions": [...]}}]}

Each turn's "expect" is one of:
- {"ask": "device", "options": [...]}  the system asks which device, among exactly these
- {"ask": "action"} / {"ask": "target"}  it asks what a word means / what to act on
- {"cancelled": true}                 the question was dropped
- an output of the home grammar       the model's reply, compared exactly (order-insensitive)

A conversation passes only if every turn does. Pure functions; the caller runs the turns.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

from dialog import Pending
from score import score


@dataclass(frozen=True)
class Seen:
    """What one turn produced, in the terms "expect" uses."""
    output: dict | None          # the model's parsed reply; None when the turn only asked or cancelled
    pending: Pending | None      # the question left open
    cancelled: bool


def load(path: Path, allowed: callable) -> tuple[list[dict], list[str]]:
    """The conversations and the problems found in them; `allowed(output)` tells grammar outputs apart."""
    cases, problems = [], []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
            turns = [(t["say"], t["expect"]) for t in case["turns"]]
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            problems.append(f"line {n}: {e!r}")
            continue
        for say, expect in turns:
            if "kind" in expect and not allowed(expect):
                problems.append(f"line {n}: {say!r}: expected output is not allowed by the grammar")
        cases.append({"name": case.get("name", f"line {n}"), "turns": case["turns"]})
    return cases, problems


def passes(expect: dict, seen: Seen) -> bool:
    if expect.get("cancelled"):
        return seen.cancelled
    if "ask" in expect:
        p = seen.pending
        if p is None or p.slot != expect["ask"]:
            return False
        return "options" not in expect or sorted(p.options) == sorted(expect["options"])
    return seen.pending is None and seen.output is not None and score(expect, seen.output).exact


def describe(seen: Seen) -> str:
    if seen.cancelled:
        return "cancelled"
    if seen.pending is not None and seen.output is None:
        extra = f" {len(seen.pending.options)} options" if seen.pending.options else f" {seen.pending.word!r}"
        return f"asked {seen.pending.slot}{extra}"
    text = json.dumps(seen.output, ensure_ascii=False, separators=(",", ":")) if seen.output else "no output"
    if seen.pending is not None:
        text += f" (then asked {seen.pending.slot}, {len(seen.pending.options)} options)"
    return text
