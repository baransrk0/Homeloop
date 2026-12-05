"""Read the JSON reports the evals write, so demo/tui.py can browse and compare them.

Three shapes, told apart by their fields:
- batch    (cli.py --batch --out):     results[] with query, expected, got, score, check
- dialogs  (cli.py --dialogs --out):   results[] with name, ok, turns[]
- massive  (tools/massive_eval.py):    records[] with id, utt, intent, bucket, got, why

Each becomes a list of Row with one status word, so one table and one filter serve all three.
Pure functions; no Textual here.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Row:
    key: str          # stable across runs of the same eval: query, conversation name or MASSIVE id
    query: str        # what the user said (first turn for a conversation)
    status: str       # ok | fail (batch, dialogs) or the MASSIVE bucket (act_ok, asked, wrong, ...)
    group: str        # MASSIVE intent, or the check's decision; "" when there is none
    got: str          # the reply, as the report wrote it
    detail: dict      # the whole record, for the detail pane

    def text(self) -> str:
        """What the filter searches."""
        return " ".join((self.status, self.group, self.query, self.got)).casefold()


def load(path: Path) -> tuple[str, list[Row]]:
    """(shape, rows) of a report; ValueError when it is none of the three shapes."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(data, dict) and isinstance(data.get("records"), list):
        return "massive", [_massive(r) for r in data["records"]]
    results = data.get("results") if isinstance(data, dict) else None
    if isinstance(results, list) and all(isinstance(r, dict) for r in results):
        if all("turns" in r for r in results):
            return "dialogs", [_dialog(r) for r in results]
        if all("query" in r and "score" in r for r in results):
            return "batch", [_batch(r) for r in results]
    raise ValueError(f"{path}: not a batch, dialogs or MASSIVE report")


def _massive(r: dict) -> Row:
    return Row(str(r["id"]), r["utt"], r["bucket"], r["intent"], r.get("got", ""), r)


def _batch(r: dict) -> Row:
    check = r.get("check") or {}
    status = "ok" if r["score"].get("exact") else "fail"
    return Row(r["query"], r["query"], status, check.get("decision", ""), r.get("got", ""), r)


def _dialog(r: dict) -> Row:
    turns = r["turns"]
    first = turns[0]["say"] if turns else ""
    last = turns[-1]["got"] if turns else ""
    return Row(r["name"], first, "ok" if r["ok"] else "fail", f"{len(turns)} turns", last, r)


def matches(row: Row, query: str) -> bool:
    """Every word of the filter appears in the row; "-word" means it must not."""
    text = row.text()
    for word in query.casefold().split():
        if word.startswith("-") and len(word) > 1:
            if word[1:] in text:
                return False
        elif word not in text:
            return False
    return True


@dataclass(frozen=True)
class Change:
    key: str
    query: str
    before: str       # status in the first report
    after: str        # status in the second report
    old: Row
    new: Row


def compare(old: list[Row], new: list[Row]) -> list[Change]:
    """Rows present in both reports whose status changed, in the second report's order."""
    by_key = {r.key: r for r in old}
    return [Change(r.key, r.query, by_key[r.key].status, r.status, by_key[r.key], r)
            for r in new if r.key in by_key and by_key[r.key].status != r.status]


def save_edge(path: Path, query: str, source: str, status: str, got: str, note: str = "") -> None:
    """Append one request worth turning into a test case. It has no "expected" yet: write that by hand,
    then move the line into demo/cases.jsonl (or a dev set) once the right answer is agreed."""
    line = {"query": query, "source": source, "status": status, "got": got}
    if note:
        line["note"] = note
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(line, ensure_ascii=False) + "\n")
