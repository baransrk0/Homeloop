"""The inspect TUI (demo/tui.py), driven headless with Textual's Pilot and a fake model."""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path

import pytest

pytest.importorskip("textual")

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "tools"), str(ROOT / "demo")]

import cli  # noqa: E402
import tui  # noqa: E402
from llama_server import Completion  # noqa: E402
from textual.widgets import DataTable, Input, RichLog, Static  # noqa: E402

REPLY = '{"kind":"command","actions":[{"op":"light.turn_on","entity":"light.kitchen"}]}'


class FakeModel:
    def __init__(self) -> None:
        self.calls, self.closed = 0, False

    def chat(self, *a, **kw) -> Completion:
        self.calls += 1
        return Completion(REPLY, "stop", 0.1, 100, 0, 20)

    def close(self) -> None:
        self.closed = True


def make_app(tmp_path: Path, report: dict | None = None, old: dict | None = None):
    args = cli.parse_args([])
    paths = []
    for name, data in (("new.json", report), ("old.json", old)):
        path = None
        if data is not None:
            path = tmp_path / name
            path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        paths.append(path)
    model = FakeModel()
    app = tui.Inspector(cli.load_setup(args), args, model, paths[0], paths[1], tmp_path / "edges.jsonl")
    return app, model


MASSIVE = {"records": [
    {"id": "1", "utt": "mutfak ışığını aç", "intent": "iot_hue_lighton", "bucket": "act_ok", "got": REPLY},
    {"id": "2", "utt": "ışıkları kıs", "intent": "iot_hue_lightdim", "bucket": "wrong", "got": "{}"}]}


def run(app, script) -> None:
    async def go() -> None:
        async with app.run_test() as pilot:
            await script(pilot)
    asyncio.run(go())


def log_text(app) -> str:
    return "\n".join(line.text for line in app.query_one("#log", RichLog).lines)


def test_filter_narrows_the_table_and_details_show_the_check_now(tmp_path) -> None:
    app, _ = make_app(tmp_path, MASSIVE)

    async def script(pilot) -> None:
        table = app.query_one("#rows", DataTable)
        assert table.row_count == 2
        app.query_one("#filter", Input).value = "wrong"
        await pilot.pause()
        assert table.row_count == 1
        table.focus()
        await pilot.pause()
        detail = str(app.query_one("#detail", Static).render())
        assert "ışıkları kıs" in detail and "--- check now" in detail
        app.query_one("#filter", Input).value = "act_ok"
        await pilot.pause()
        table.focus()
        await pilot.pause()
        assert "reply: command: light.turn_on → light.kitchen" in str(app.query_one("#detail", Static).render())
    run(app, script)


def test_s_saves_the_highlighted_row(tmp_path) -> None:
    app, _ = make_app(tmp_path, MASSIVE)

    async def script(pilot) -> None:
        app.query_one("#rows", DataTable).focus()
        await pilot.press("down", "s")
    run(app, script)
    saved = [json.loads(l) for l in (tmp_path / "edges.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [(s["query"], s["status"], s["source"]) for s in saved] == [("ışıkları kıs", "wrong", "new.json")]


def test_compare_tab_lists_changed_rows(tmp_path) -> None:
    old = {"records": [dict(MASSIVE["records"][0], bucket="wrong"), MASSIVE["records"][1]]}
    app, _ = make_app(tmp_path, MASSIVE, old)

    async def script(pilot) -> None:
        await pilot.pause()
        table = app.query_one("#changes", DataTable)
        assert table.row_count == 1
        assert [str(c) for c in table.get_row_at(0)] == ["wrong", "act_ok", "mutfak ışığını aç"]
    run(app, script)


def test_try_asks_without_the_model_then_calls_it_once_and_closes_it(tmp_path) -> None:
    app, model = make_app(tmp_path)

    async def say(pilot, text: str) -> None:
        box = app.query_one("#say", Input)
        box.focus()
        box.value = text
        await pilot.press("enter")
        await app.workers.wait_for_complete()
        await pilot.pause()

    async def script(pilot) -> None:
        await say(pilot, "ışığı fişekle")       # unknown word: asked, no model
        assert model.calls == 0 and app.pending is not None and app.pending.slot == "action"
        assert "ne demek" in log_text(app)
        await say(pilot, "iptal")
        assert app.pending is None
        await say(pilot, "Mutfak ışığını aç")
        assert model.calls == 1
        assert "light.turn_on → light.kitchen" in log_text(app)
        assert log_text(app).count("mutfak→kitchen") == 1   # the check is shown once, before the model
        assert app.last_try["status"] == "command"
    run(app, script)
    assert model.closed


def test_closing_while_the_server_starts_still_stops_it(monkeypatch) -> None:
    """Quitting during llama-server's start-up must not leave it running (no orphaned servers)."""
    import threading
    from llama_server import ServerError
    started, release = threading.Event(), threading.Event()
    servers = []

    class SlowServer:
        def __init__(self, *a, **kw) -> None:
            self.exits = 0
            servers.append(self)

        def __enter__(self) -> str:
            started.set()
            release.wait(5)
            return "http://127.0.0.1:1"

        def __exit__(self, *exc) -> None:
            self.exits += 1

    monkeypatch.setattr(tui, "LocalServer", SlowServer)
    args = cli.parse_args(["--model", __file__])   # any existing file: the path is only checked
    model = tui.LazyModel(args)
    errors = []
    worker = threading.Thread(target=lambda: _chat(model, errors))
    worker.start()
    started.wait(5)
    model.close()          # the TUI quits while the server is still starting
    release.set()
    worker.join(5)
    assert servers[0].exits >= 1
    assert errors and isinstance(errors[0], ServerError)


def _chat(model, errors) -> None:
    try:
        model.chat([], None)
    except Exception as e:  # noqa: BLE001  (the test inspects it)
        errors.append(e)
