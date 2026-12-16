"""Compares a model output with a test case's expected output. Pure functions, no I/O."""
from __future__ import annotations

import json
from collections import Counter
from dataclasses import dataclass

METRICS = ("kind", "op", "entity", "exact", "state")


@dataclass
class Score:
    kind: bool
    op: bool | None       # None when the expected output has no actions (clarify, reject)
    entity: bool | None   # None for reject: no device involved
    exact: bool
    state: bool | None = None   # same end state as the expected command (cli.py sets it; cases with a state)


def _actions(output: dict) -> list[dict]:
    actions = output.get("actions")
    return [a for a in actions if isinstance(a, dict)] if isinstance(actions, list) else []


def _canonical(output: dict) -> str:
    """Order-insensitive form: actions, triggers, conditions and options may come in any order."""
    out = dict(output)
    for key in ("actions", "triggers", "conditions", "options"):
        if isinstance(out.get(key), list):
            out[key] = sorted(out[key], key=lambda x: json.dumps(x, sort_keys=True))
    return json.dumps(out, sort_keys=True)


def score(expected: dict, got: object) -> Score:
    """`got` is the parsed model output, or None when it was not valid JSON."""
    got = got if isinstance(got, dict) else {}
    kind = got.get("kind") == expected["kind"]
    exact = bool(got) and _canonical(got) == _canonical(expected)
    if expected["kind"] in ("command", "automation"):
        want, have = _actions(expected), _actions(got)
        op = Counter(str(a.get("op")) for a in want) == Counter(str(a.get("op")) for a in have)
        entity = Counter(str(a.get("entity")) for a in want) == Counter(str(a.get("entity")) for a in have)
        return Score(kind, op, entity, exact)
    if expected["kind"] == "query":
        return Score(kind, None, kind and got.get("entity") == expected.get("entity"), exact)
    if expected["kind"] == "clarify":
        options = got.get("options") if kind else None
        entity = isinstance(options, list) and sorted(map(str, options)) == sorted(expected["options"])
        return Score(kind, None, entity, exact)
    return Score(kind, None, None, exact)


def summarize(scores: list[Score]) -> dict[str, tuple[int, int]]:
    """metric -> (passed, applicable cases)."""
    totals = {}
    for metric in METRICS:
        values = [getattr(s, metric) for s in scores if getattr(s, metric) is not None]
        totals[metric] = (sum(values), len(values))
    return totals
