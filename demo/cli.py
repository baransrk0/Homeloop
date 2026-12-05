"""HomeLoop demo: a Turkish smart-home request goes to a small local model (default
Qwen3-1.7B) via llama-server, and the reply is constrained by the home's GBNF grammar.
Shows whether the model picks the right kind, op and device.

Run from the repo root (needs llama.cpp's llama-server on PATH and PyYAML):
    python3 demo/cli.py                                    # interactive
    python3 demo/cli.py --batch demo/cases.jsonl           # score the test cases
    python3 demo/cli.py --batch demo/cases.jsonl --zero-shot --out zero-shot.json
    python3 demo/cli.py --batch demo/cases.jsonl --no-check   # model + full grammar only
    python3 demo/cli.py --server http://127.0.0.1:8080     # reuse a running llama-server
    python3 demo/cli.py --show-prompt                      # print the prompt and exit

Model: --model, else $HOMELOOP_MODEL, else models/Qwen3-1.7B-Q4_K_M.gguf.

Each request first goes through the request check (demo/check.py), which narrows the grammar
to the devices the request can mean; --no-check decodes with the full home grammar.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# tools/ is a folder of scripts, not a package.
sys.path.insert(0, str(ROOT / "tools"))

import yaml  # noqa: E402

from check import Checker, Plan  # noqa: E402
import dialog_eval  # noqa: E402
from dialog import Pending, answer, question, start  # noqa: E402
from gbnf_testkit import Grammar, GbnfSyntaxError, matches, parse_gbnf  # noqa: E402
from grammar_gen import generate  # noqa: E402
from llama_server import Client, Completion, LocalServer, ServerError  # noqa: E402
from prompt import EXAMPLES, build_messages, compact, display_name  # noqa: E402
from score import Score, score, summarize  # noqa: E402

DEFAULT_MODEL = ROOT / "models" / "Qwen3-1.7B-Q4_K_M.gguf"
DEFAULT_HOME = ROOT / "homes" / "demo-home-extended.yaml"
DEFAULT_GRAMMAR = ROOT / "grammars" / "demo-home-extended.gbnf"
DEFAULT_LEXICON = ROOT / "homes" / "lexicon.yaml"


@dataclass
class Setup:
    registry: dict
    grammar_text: str
    grammar: Grammar
    names: dict[str, str]   # entity id -> display name
    checker: Checker | None


@dataclass
class Result:
    text: str
    output: dict | None     # parsed reply; None if it is not a JSON object
    grammar_ok: bool        # the reply is allowed by the full home grammar
    completion: Completion
    plan: Plan | None       # what the request check decided; None with --no-check


def fail(message: str) -> None:
    print(f"error: {message}", file=sys.stderr)
    sys.exit(2)


def rel(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


# ---------------------------------------------------------------- startup checks
def load_setup(args: argparse.Namespace) -> Setup:
    for path in (args.home, args.grammar):
        if not path.is_file():
            fail(f"file not found: {path}")
    registry = yaml.safe_load(args.home.read_text(encoding="utf-8"))
    grammar_text = args.grammar.read_text(encoding="utf-8")
    try:
        grammar = parse_gbnf(grammar_text)
    except GbnfSyntaxError as e:
        fail(f"{rel(args.grammar)} does not parse: {e}")
    # The prompt's device list comes from the YAML, the constraint from the .gbnf: they must agree.
    if generate(registry) != grammar_text:
        fail(f"{rel(args.grammar)} is out of date with {rel(args.home)}. Regenerate it:\n"
             f"  python3 tools/grammar_gen.py {rel(args.home)} > {rel(args.grammar)}")
    for query, output in EXAMPLES:
        if not matches(grammar, compact(output)):
            fail(f"few-shot example not allowed by the grammar: {query!r} -> {compact(output)}")
    names = {e["id"]: display_name(e) for e in registry["entities"]}
    checker = None
    if not args.no_check:
        if not args.lexicon.is_file():
            fail(f"file not found: {args.lexicon}")
        try:
            checker = Checker(registry, yaml.safe_load(args.lexicon.read_text(encoding="utf-8")))
        except ValueError as e:
            fail(f"{e}\n  (fix {rel(args.home)} or {rel(args.lexicon)}, or run with --no-check)")
    return Setup(registry, grammar_text, grammar, names, checker)


def load_cases(path: Path, grammar: Grammar) -> list[dict]:
    if not path.is_file():
        fail(f"file not found: {path}")
    cases, problems = [], []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
            query, expected = case["query"], case["expected"]
        except (json.JSONDecodeError, KeyError, TypeError) as e:
            problems.append(f"line {n}: {e!r}")
            continue
        if not matches(grammar, compact(expected)):
            problems.append(f"line {n}: expected output is not allowed by the grammar: {compact(expected)}")
        cases.append({"query": query, "expected": expected})
    if problems:
        fail(f"bad test cases in {rel(path)}:\n  " + "\n  ".join(problems))
    if not cases:
        fail(f"no test cases in {rel(path)}")
    return cases


def load_dialogs(path: Path, grammar: Grammar) -> list[dict]:
    if not path.is_file():
        fail(f"file not found: {path}")
    cases, problems = dialog_eval.load(path, lambda out: matches(grammar, compact(out)))
    if problems:
        fail(f"bad dialogs in {rel(path)}:\n  " + "\n  ".join(problems))
    if not cases:
        fail(f"no dialogs in {rel(path)}")
    return cases


def resolve_model(arg: Path | None) -> Path:
    model = arg or Path(os.environ.get("HOMELOOP_MODEL", DEFAULT_MODEL))
    if not model.is_file():
        fail(f"model not found: {model}\n"
             f"  pass --model, set HOMELOOP_MODEL, or run ./start.sh to download Qwen3-1.7B-Q4_K_M.gguf")
    return model


# ---------------------------------------------------------------- asking the model
def ask(client: Client, setup: Setup, query: str, args: argparse.Namespace, plan: Plan | None = None) -> Result:
    if plan is None and setup.checker:
        plan = setup.checker.plan(query)
    if plan is not None and plan.decision.startswith("ask_"):  # the user is asked, not the model
        return Result("", None, False, Completion("", "asked", 0.0, 0, 0, 0), plan)
    messages = build_messages(setup.registry, query, few_shot=not args.zero_shot)
    grammar = None if args.no_grammar else (plan.grammar if plan else setup.grammar_text)
    completion = client.chat(messages, grammar,
                             max_tokens=args.max_tokens, temperature=args.temperature, seed=args.seed)
    try:
        output = json.loads(completion.text)
    except json.JSONDecodeError:
        output = None
    if not isinstance(output, dict):
        output = None
    return Result(completion.text, output, matches(setup.grammar, completion.text), completion, plan)


@dataclass
class Step:
    query: str                  # the request that ran (or the reply, when it only led to a new question)
    result: Result | None       # None when the reply was answered with a question or cancelled
    pending: Pending | None     # the question left open (demo/dialog.py)
    cancelled: bool = False


def step(client: Client, setup: Setup, args: argparse.Namespace, pending: Pending | None, text: str) -> Step:
    """One user turn: a reply to the open question if there is one, else a new request."""
    plan = None
    if pending:
        turn = answer(setup.checker, pending, text)
        if turn.cancelled or turn.pending:
            return Step(turn.query, None, turn.pending, turn.cancelled)
        text, plan = turn.query, turn.plan
    r = ask(client, setup, text, args, plan)
    return Step(text, r, start(r.plan, text, r.output) if setup.checker else None)


def describe(output: dict | None, names: dict[str, str]) -> str:
    """One readable line for a reply. Tolerates odd shapes (they happen with --no-grammar)."""
    if output is None:
        return "not a JSON object"

    def entity(eid: object) -> str:
        return f"{eid} ({names.get(str(eid), 'unknown device')})"

    def action(a: dict) -> str:
        params = f" {compact(a['params'])}" if a.get("params") else ""
        return f"{a.get('op')} → {entity(a.get('entity'))}{params}"

    def trigger(t: dict) -> str:
        kind = t.get("type")
        if kind == "time":
            days = f" on {','.join(t['weekdays'])}" if t.get("weekdays") else ""
            return f"at {t.get('at')}{days}"
        if kind == "sun":
            return f"at {t.get('event')}"
        if kind == "state":
            return f"{t.get('entity')} → {t.get('to')}"
        bounds = " ".join(f"{k} {t[k]}" for k in ("above", "below") if k in t)
        return f"{t.get('entity')} {bounds}"

    try:
        kind = output.get("kind")
        if kind == "command":
            return "command: " + "; ".join(action(a) for a in output["actions"])
        if kind == "automation":
            return ("automation: when " + " or ".join(trigger(t) for t in output["triggers"])
                    + " → " + "; ".join(action(a) for a in output["actions"]))
        if kind == "clarify":
            return "clarify: " + " or ".join(entity(o) for o in output["options"]) + "?"
        if kind == "reject":
            return f"reject: {output.get('reason')}"
        return f"unknown kind {kind!r}"
    except (KeyError, TypeError, AttributeError):
        return "unexpected JSON shape"


# ---------------------------------------------------------------- modes
def repl(client: Client, setup: Setup, args: argparse.Namespace) -> int:
    try:
        import readline  # noqa: F401  (line editing and history for input())
    except ImportError:
        pass
    mode = "zero-shot" if args.zero_shot else "few-shot"
    grammar = "off" if args.no_grammar else rel(args.grammar)
    check = "on" if setup.checker else "off"
    print(f"HomeLoop demo ({mode}, grammar: {grammar}, request check: {check}). "
          "Type a request; q or Ctrl-D quits.")
    pending: Pending | None = None  # the question the last reply left open (demo/dialog.py)
    while True:
        try:
            query = input("homeloop> ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not query:
            continue
        if query in ("q", "quit", "exit"):
            return 0
        try:
            s = step(client, setup, args, pending, query)
        except ServerError as e:
            print(f"  error: {e}")
            continue
        pending = s.pending
        for line in turn_lines(s, setup, args):
            print(line)


def turn_lines(s: Step, setup: Setup, args: argparse.Namespace, show_check: bool = True) -> list[str]:
    """What one turn shows: the check, the reply and the question left open (repl and demo/tui.py,
    which shows the check before the model answers and so passes show_check=False)."""
    r, pending = s.result, s.pending
    if s.cancelled:
        return ["  iptal edildi"]
    if r is None:
        return [f"  {question(pending, setup.names)}"]
    if r.plan and r.plan.decision.startswith("ask_"):
        return ([f"  check: {r.plan.reason}"] if show_check else []) + [f"  {question(pending, setup.names)}"]
    c = r.completion
    stats = [f"{c.seconds:.2f} s", f"{c.completion_tokens} tokens"]
    if not r.grammar_ok:  # --no-grammar, a cut-off reply, or a check clarify with more than 2 options
        stats.append("⚠ not allowed by the home grammar")
    if c.finish_reason == "length":
        stats.append(f"cut off at --max-tokens {args.max_tokens}")
    lines = [f"  check: {r.plan.reason}"] if r.plan and show_check else []
    lines += [r.text, f"  {describe(r.output, setup.names)}", "  " + " · ".join(stats)]
    if pending:
        lines.append(f"  {question(pending, setup.names)}")
    return lines


def dialogs(client: Client, setup: Setup, cases: list[dict], args: argparse.Namespace) -> int:
    """Run each conversation turn by turn (demo/dialog_eval.py) and count the ones that end right."""
    passed_dialogs = passed_turns = n_turns = 0
    records = []
    for i, case in enumerate(cases, 1):
        pending, turns, ok_all = None, [], True
        for t in case["turns"]:
            s = step(client, setup, args, pending, t["say"])
            pending = s.pending
            seen = dialog_eval.Seen(s.result.output if s.result else None, s.pending, s.cancelled)
            ok = dialog_eval.passes(t["expect"], seen)
            ok_all, n_turns, passed_turns = ok_all and ok, n_turns + 1, passed_turns + ok
            turns.append({"say": t["say"], "expect": t["expect"], "got": dialog_eval.describe(seen), "ok": ok,
                          "check": s.result.plan.reason if s.result and s.result.plan else None})
        passed_dialogs += ok_all
        print(f"{i:>3} {'OK  ' if ok_all else 'FAIL'} {case['name']}")
        for t in turns:
            if not t["ok"]:
                print(f"       > {t['say']}\n         expected {compact(t['expect'])}\n         got      {t['got']}")
                if t["check"]:
                    print(f"         check    {t['check']}")
        records.append({"name": case["name"], "ok": ok_all, "turns": turns})
    print(f"\n  dialogs {passed_dialogs}/{len(cases)} · turns {passed_turns}/{n_turns}")
    if args.out:
        args.out.write_text(json.dumps({"created": datetime.now().isoformat(timespec="seconds"),
                                        "dialogs": {"passed": passed_dialogs, "of": len(cases)},
                                        "turns": {"passed": passed_turns, "of": n_turns},
                                        "results": records}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"  wrote {args.out}")
    return 0


def batch(client: Client, setup: Setup, cases: list[dict], args: argparse.Namespace) -> int:
    records, scores = [], []
    width = len(str(len(cases)))
    for i, case in enumerate(cases, 1):
        r = ask(client, setup, case["query"], args)
        s = score(case["expected"], r.output)
        scores.append(s)
        mark = "OK  " if s.exact else "FAIL"
        print(f"{i:>{width}} {mark} {case['query']}  ({r.completion.seconds:.2f} s)")
        if not s.exact:
            pad = " " * (width + 6)
            print(f"{pad}expected {compact(case['expected'])}")
            print(f"{pad}got      {r.text}")
            print(f"{pad}         {describe(r.output, setup.names)}")
            if r.plan:
                print(f"{pad}check    {r.plan.reason}")
        records.append({"query": case["query"], "expected": case["expected"], "got": r.text,
                        "grammar_ok": r.grammar_ok, "score": asdict(s), "completion": asdict(r.completion),
                        "check": ({"decision": r.plan.decision, "reason": r.plan.reason,
                                   "candidates": r.plan.candidates} if r.plan else None)})

    totals = summarize(scores)
    print()
    for metric, (passed, n) in totals.items():
        pct = f"{100 * passed / n:5.1f}%" if n else "  n/a"
        print(f"  {metric:<7}{passed:>4}/{n:<4}{pct}")
    seconds = [rec["completion"]["seconds"] for rec in records]
    print(f"  avg {sum(seconds) / len(seconds):.2f} s/query, first {seconds[0]:.2f} s "
          f"(the first one also processes the system prompt)")
    print("  kind: right output type · op: right services · entity: right devices · exact: whole JSON")

    if args.out:
        report = {
            "created": datetime.now().isoformat(timespec="seconds"),
            "settings": {"model": str(args.model_path), "server": args.server, "home": rel(args.home),
                         "grammar": None if args.no_grammar else rel(args.grammar),
                         "few_shot": not args.zero_shot, "request_check": setup.checker is not None,
                         "temperature": args.temperature,
                         "seed": args.seed, "max_tokens": args.max_tokens, "cases": rel(args.batch)},
            "totals": {m: {"passed": p, "of": n} for m, (p, n) in totals.items()},
            "results": records,
        }
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"  wrote {args.out}")
    return 0


# ---------------------------------------------------------------- main
def parse_args(argv: list[str] | None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--batch", type=Path, metavar="CASES.jsonl",
                   help="run every test case and print accuracy instead of the interactive prompt")
    p.add_argument("--dialogs", type=Path, metavar="DIALOGS.jsonl",
                   help="run multi-turn conversations (demo/dialog_eval.py) and count the ones that end right")
    p.add_argument("--out", type=Path, metavar="REPORT.json",
                   help="with --batch or --dialogs: also write a JSON report")
    p.add_argument("--zero-shot", action="store_true", help="leave the few-shot examples out of the prompt")
    p.add_argument("--no-check", action="store_true",
                   help="skip the request check: decode with the full home grammar")
    p.add_argument("--no-grammar", action="store_true",
                   help="decode without any grammar, to compare (implies --no-check; replies are still "
                        "checked against the home grammar)")
    p.add_argument("--show-prompt", action="store_true", help="print the chat messages and exit")
    p.add_argument("--model", type=Path, help="GGUF model (default: $HOMELOOP_MODEL or models/...)")
    p.add_argument("--home", type=Path, default=DEFAULT_HOME, help="home registry YAML")
    p.add_argument("--grammar", type=Path, default=DEFAULT_GRAMMAR, help="GBNF generated from --home")
    p.add_argument("--lexicon", type=Path, default=DEFAULT_LEXICON, help="words for the request check")
    p.add_argument("--server", metavar="URL", help="use this running llama-server instead of starting one")
    p.add_argument("--port", type=int, default=0, help="port for the started server (default: a free one)")
    p.add_argument("--ctx", type=int, default=8192, help="context size for the started server")
    p.add_argument("--max-tokens", type=int, default=384)
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--seed", type=int, default=42)
    args = p.parse_args(argv)
    if args.out and not (args.batch or args.dialogs):
        p.error("--out needs --batch or --dialogs")
    if args.dialogs and (args.batch or args.no_check):
        p.error("--dialogs runs alone and needs the request check")
    args.no_check = args.no_check or args.no_grammar
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup = load_setup(args)
    if args.show_prompt:
        for m in build_messages(setup.registry, "<query>", few_shot=not args.zero_shot):
            print(f"--- {m['role']}\n{m['content']}")
        return 0
    cases = load_cases(args.batch, setup.grammar) if args.batch else None
    convs = load_dialogs(args.dialogs, setup.grammar) if args.dialogs else None
    args.model_path = None if args.server else resolve_model(args.model)

    def run(client: Client) -> int:
        if convs:
            return dialogs(client, setup, convs, args)
        return batch(client, setup, cases, args) if cases else repl(client, setup, args)

    try:
        if args.server:
            client = Client(args.server)
            client.check()
            return run(client)
        print(f"starting llama-server with {args.model_path.name} ...", file=sys.stderr)
        with LocalServer(args.model_path, ctx=args.ctx, port=args.port) as url:
            return run(Client(url))
    except ServerError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
