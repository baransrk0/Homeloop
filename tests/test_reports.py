"""Reading eval reports for the TUI (demo/reports.py). No model needed."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "demo")]

import reports  # noqa: E402

BATCH = {"results": [
    {"query": "Salonu kapat", "expected": {}, "got": "{}", "score": {"exact": True},
     "check": {"decision": "clarify", "reason": "r", "candidates": []}},
    {"query": "Işığı öldür", "expected": {}, "got": "{}", "score": {"exact": False}, "check": None}]}
DIALOGS = {"results": [{"name": "light without a room", "ok": False,
                        "turns": [{"say": "Işık aç", "got": "asked device"}, {"say": "banyo", "got": "x"}]}]}
MASSIVE = {"records": [{"id": "7", "utt": "ışıkları kıs", "intent": "iot_hue_lightdim", "bucket": "wrong",
                        "got": "{}"},
                       {"id": "8", "utt": "kahve yap", "intent": "iot_coffee", "bucket": "rejected_ok",
                        "got": "{}"}]}


def write(tmp_path: Path, name: str, data: dict) -> Path:
    path = tmp_path / name
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return path


@pytest.mark.parametrize("data, shape, first", [
    (BATCH, "batch", ("Salonu kapat", "ok", "clarify")),
    (DIALOGS, "dialogs", ("Işık aç", "fail", "2 turns")),
    (MASSIVE, "massive", ("ışıkları kıs", "wrong", "iot_hue_lightdim")),
])
def test_each_report_shape_becomes_rows(tmp_path, data, shape, first) -> None:
    got_shape, rows = reports.load(write(tmp_path, "r.json", data))
    assert got_shape == shape
    assert (rows[0].query, rows[0].status, rows[0].group) == first


def test_an_unknown_report_is_refused(tmp_path) -> None:
    with pytest.raises(ValueError):
        reports.load(write(tmp_path, "r.json", {"results": [{"foo": 1}]}))


def test_filter_needs_every_word_and_honours_minus() -> None:
    _, rows = "massive", [reports._massive(r) for r in MASSIVE["records"]]
    assert [r.key for r in rows if reports.matches(r, "wrong kıs")] == ["7"]
    assert [r.key for r in rows if reports.matches(r, "-wrong")] == ["8"]
    assert [r.key for r in rows if reports.matches(r, "WRONG")] == ["7"]
    assert len([r for r in rows if reports.matches(r, "")]) == 2


def test_compare_lists_only_rows_whose_status_changed() -> None:
    old = [reports._massive(r) for r in MASSIVE["records"]]
    new_records = [dict(MASSIVE["records"][0], bucket="act_ok"), MASSIVE["records"][1],
                   {"id": "9", "utt": "yeni", "intent": "x", "bucket": "wrong"}]
    changes = reports.compare(old, [reports._massive(r) for r in new_records])
    assert [(c.key, c.before, c.after) for c in changes] == [("7", "wrong", "act_ok")]


def test_save_edge_appends_one_line_per_call(tmp_path) -> None:
    path = tmp_path / "edges.jsonl"
    reports.save_edge(path, "ışığı fişekle", "try", "ask_action", "")
    reports.save_edge(path, "kahve yap", "r.json", "wrong", "{}", note="coffee")
    lines = [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]
    assert [l["query"] for l in lines] == ["ışığı fişekle", "kahve yap"]
    assert "expected" not in lines[0] and lines[1]["note"] == "coffee"
