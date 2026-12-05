"""Terminal UI to look through eval results and try requests by hand.

    python3 demo/tui.py                                         # Try tab only
    python3 demo/tui.py report.json                             # browse a report (batch, dialogs or MASSIVE)
    python3 demo/tui.py new.json --compare base.json            # plus the rows whose status changed
    python3 demo/tui.py report.json --edges my-edges.jsonl      # where "s" saves rows (default edges.jsonl)

Other options (--model, --server, --zero-shot, ...) are cli.py's. Needs Textual
(pip install -r requirements-dev.txt). llama-server starts at the first request that needs the
model and stops when the TUI closes; browsing never loads the model.

Keys: / filter · enter on a row: details · t try the row's request · s save it to the edges file ·
q quit. Filter words must all appear ("wrong lightdim"); "-word" excludes.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Callable

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import DataTable, Footer, Header, Input, RichLog, Static, TabbedContent, TabPane

import cli
import reports
from dialog import Pending
from llama_server import Client, LocalServer, ServerError


class LazyModel:
    """The model client, connected at the first chat call; close() stops a server it started."""

    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        # Checked now, not in the worker thread: a missing model exits before the TUI opens.
        self.model_path = None if args.server else cli.resolve_model(args.model)
        self._client: Client | None = None
        self._server: LocalServer | None = None
        self._closed = False

    def chat(self, *a, **kw):
        if self._client is None:
            if self.args.server:
                client = Client(self.args.server)
                client.check()
            else:
                # Kept before it starts, so a TUI closed during the start-up still stops it.
                server = self._server = LocalServer(self.model_path, ctx=self.args.ctx, port=self.args.port)
                client = Client(server.__enter__())  # stops its own process if it fails to start
                if self._closed:  # closed while starting: close() may have run before the process existed
                    server.__exit__(None, None, None)
                    raise ServerError("the TUI closed while llama-server was starting")
            self._client = client
        return self._client.chat(*a, **kw)

    def close(self) -> None:
        self._closed = True
        if self._server is not None:
            self._server.__exit__(None, None, None)
            self._server = None
        self._client = None


class Inspector(App):
    TITLE = "HomeLoop inspect"
    CSS = """
    DataTable { height: 1fr; }
    #detail, #cdetail { height: 1fr; border: round $accent; padding: 0 1; }
    #rows, #changes { width: 3fr; }
    #detail-scroll, #cdetail-scroll { width: 2fr; }
    RichLog { height: 1fr; border: round $accent; }
    """
    BINDINGS = [
        Binding("q", "quit", "quit"),
        Binding("slash", "filter", "filter"),
        Binding("t", "try_row", "try row"),
        Binding("s,ctrl+s", "save_edge", "save edge"),
    ]

    def __init__(self, setup: cli.Setup, args: argparse.Namespace, model, report: Path | None = None,
                 compare: Path | None = None, edges: Path = Path("edges.jsonl")) -> None:
        super().__init__()
        self.setup, self.args, self.model, self.edges = setup, args, model, edges
        self.shape, self.rows = reports.load(report) if report else ("", [])
        self.source = report.name if report else ""
        self.changes = reports.compare(reports.load(compare)[1], self.rows) if compare else []
        self.compare_name = compare.name if compare else ""
        self.shown: dict[str, reports.Row] = {}
        self.pending: Pending | None = None
        self.last_try: dict | None = None

    # ------------------------------------------------------------ layout
    def compose(self) -> ComposeResult:
        yield Header()
        with TabbedContent(initial="results" if self.rows else "try"):
            if self.rows:
                with TabPane(f"Results ({self.shape}, {len(self.rows)})", id="results"):
                    yield Input(placeholder="filter: words that must appear, -word to exclude", id="filter")
                    with Horizontal():
                        yield DataTable(id="rows", cursor_type="row", zebra_stripes=True)
                        with VerticalScroll(id="detail-scroll"):
                            yield Static(id="detail")
            if self.compare_name:
                with TabPane(f"Compare ({len(self.changes)} changed)", id="compare"):
                    with Horizontal():
                        yield DataTable(id="changes", cursor_type="row", zebra_stripes=True)
                        with VerticalScroll(id="cdetail-scroll"):
                            yield Static(id="cdetail")
            with TabPane("Try", id="try"):
                yield RichLog(id="log", wrap=True, markup=False)
                yield Input(placeholder="a request, or the reply to the open question", id="say")
        yield Footer()

    def on_mount(self) -> None:
        if self.rows:
            table = self.query_one("#rows", DataTable)
            table.add_columns("status", "group", "request", "got")
            self._fill("")
        if self.compare_name:
            table = self.query_one("#changes", DataTable)
            table.add_columns(self.compare_name, self.source, "request")
            for c in self.changes:
                table.add_row(c.before, c.after, c.query, key=c.key)
        log = self.query_one("#log", RichLog)
        log.write("Type a request. The check runs at once; the model starts at the first request that needs it.")

    def on_unmount(self) -> None:
        self.model.close()

    # ------------------------------------------------------------ results
    def _fill(self, query: str) -> None:
        table = self.query_one("#rows", DataTable)
        table.clear()
        self.shown = {}
        for row in self.rows:
            if reports.matches(row, query):
                self.shown[row.key] = row
                table.add_row(row.status, row.group, row.query, row.got[:40], key=row.key)
        self.sub_title = f"{len(self.shown)} of {len(self.rows)} rows"

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id == "filter":
            self._fill(event.value)

    def on_data_table_row_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value
        if event.data_table.id == "rows" and key in self.shown:
            self.query_one("#detail", Static).update(self._detail(self.shown[key]))
        elif event.data_table.id == "changes":
            change = next(c for c in self.changes if c.key == key)
            text = (f"{change.before} → {change.after}\n{change.query}\n"
                    f"{self.compare_name} {self._reply(change.old.got)}\n{self.source} {self._reply(change.new.got)}"
                    f"\n\n--- {self.compare_name}\n{_dump(change.old.detail)}"
                    f"\n\n--- {self.source}\n{_dump(change.new.detail)}")
            self.query_one("#cdetail", Static).update(_plain(text + self._check_now(change.query)))

    def _detail(self, row: reports.Row) -> Text:
        return _plain(f"{row.status} · {row.group}\n{row.query}\n{self._reply(row.got)}\n\n"
                      f"{_dump(row.detail)}{self._check_now(row.query)}")

    def _reply(self, got: str) -> str:
        """The reply in words ("command: light.turn_off → light.kitchen (Mutfak ışığı)")."""
        try:
            output = json.loads(got)
        except json.JSONDecodeError:
            return f"reply: {got}" if got else ""
        return "reply: " + cli.describe(output if isinstance(output, dict) else None, self.setup.names)

    def _check_now(self, query: str) -> str:
        """The check's decision with today's code, which may differ from when the report was written."""
        if self.setup.checker is None:
            return ""
        plan = self.setup.checker.plan(query)
        cands = ", ".join(plan.candidates) or "-"
        return f"\n\n--- check now\n{plan.decision}: {plan.reason}\ncandidates: {cands}"

    def _highlighted(self) -> tuple[str, str, str, str] | None:
        """(query, source, status, got) of the row under the cursor in the active tab."""
        tab = self.query_one(TabbedContent).active
        if tab == "try":
            t = self.last_try
            return (t["query"], "try", t["status"], t["got"]) if t else None
        table = self.query_one("#rows" if tab == "results" else "#changes", DataTable)
        if table.row_count == 0:
            return None
        key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value
        if tab == "results":
            row = self.shown[key]
            return row.query, self.source, row.status, row.got
        c = next(c for c in self.changes if c.key == key)
        return c.query, f"{self.compare_name} → {self.source}", f"{c.before} → {c.after}", c.new.got

    # ------------------------------------------------------------ actions
    def action_filter(self) -> None:
        if self.rows:
            self.query_one(TabbedContent).active = "results"
            self.query_one("#filter", Input).focus()

    def action_save_edge(self) -> None:
        picked = self._highlighted()
        if picked is None:
            self.notify("nothing to save", severity="warning")
            return
        reports.save_edge(self.edges, *picked)
        self.notify(f"saved to {self.edges}: {picked[0]}")

    def action_try_row(self) -> None:
        picked = self._highlighted()
        if picked is None:
            return
        self.query_one(TabbedContent).active = "try"
        self.pending = None
        self._submit(picked[0])

    # ------------------------------------------------------------ try
    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "say" and event.value.strip():
            event.input.value = ""
            self._submit(event.value.strip())

    def _submit(self, text: str) -> None:
        if self.query_one("#say", Input).disabled:  # a turn is still running; one at a time
            self.notify("still answering the last request", severity="warning")
            return
        log = self.query_one("#log", RichLog)
        log.write(f"\nhomeloop> {text}")
        if self.pending is None and self.setup.checker is not None:  # at once, before the model loads
            plan = self.setup.checker.plan(text)
            log.write(f"  check ({plan.decision}): {plan.reason}")
        self.query_one("#say", Input).disabled = True
        self._run_turn(text)

    @work(thread=True, exclusive=True)
    def _run_turn(self, text: str) -> None:
        try:
            shown = self.pending is None and self.setup.checker is not None  # _submit already showed it
            s = cli.step(self.model, self.setup, self.args, self.pending, text)
            lines = cli.turn_lines(s, self.setup, self.args, show_check=not shown)
        except ServerError as e:
            s, lines = None, [f"  error: {e}"]
        self.call_from_thread(self._show_turn, text, s, lines)

    def _show_turn(self, text: str, s: cli.Step | None, lines: list[str]) -> None:
        log = self.query_one("#log", RichLog)
        for line in lines:
            log.write(line)
        if s is not None:
            self.pending = s.pending
            r = s.result
            if s.cancelled:
                status = "cancelled"
            elif r is None:
                status = f"asked {s.pending.slot}"
            elif r.plan and r.plan.decision.startswith("ask_"):
                status = r.plan.decision
            else:
                status = (r.output or {}).get("kind", "no JSON")
            self.last_try = {"query": s.query or text, "status": status, "got": r.text if r else ""}
        say = self.query_one("#say", Input)
        say.disabled = False
        say.focus()


def _dump(record: dict) -> str:
    return json.dumps(record, ensure_ascii=False, indent=1)


def _plain(text: str) -> Text:
    return Text(text)  # plain, so "[x]" in a reply is not read as markup


def parse_args(argv: list[str] | None) -> tuple[argparse.Namespace, argparse.Namespace]:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], add_help=False)
    p.add_argument("report", type=Path, nargs="?", help="a JSON report to browse")
    p.add_argument("--compare", type=Path, metavar="OLD.json", help="show rows whose status changed since OLD")
    p.add_argument("--edges", type=Path, default=Path("edges.jsonl"), help="where s saves rows")
    p.add_argument("-h", "--help", action="store_true")
    own, rest = p.parse_known_args(argv)
    if own.help:
        print(__doc__)
        sys.exit(0)
    if own.compare and not own.report:
        p.error("--compare needs a report")
    return own, cli.parse_args(rest)


def main(argv: list[str] | None = None, model_factory: Callable = LazyModel) -> int:
    own, args = parse_args(argv)
    setup = cli.load_setup(args)
    try:
        app = Inspector(setup, args, model_factory(args), own.report, own.compare, own.edges)
    except (OSError, ValueError, KeyError) as e:
        cli.fail(f"cannot read the report: {e}")
    try:
        app.run()
    finally:
        app.model.close()  # also on a crash: never leave llama-server running
    return 0


if __name__ == "__main__":
    sys.exit(main())
