"""HomeLoop demo: a Turkish smart-home request goes to a small local model (default
Qwen3-1.7B) via llama-server, and the reply is constrained by the home's GBNF grammar.
Shows whether the model picks the right kind, op and device.

Run from the repo root (needs llama.cpp's llama-server on PATH and PyYAML):
    python3 demo/cli.py                                    # interactive
    python3 demo/cli.py --batch demo/cases.jsonl           # score the test cases
    python3 demo/cli.py --batch demo/cases.jsonl --zero-shot --out zero-shot.json
    python3 demo/cli.py --batch demo/cases.jsonl --no-check   # model + full grammar only
    python3 demo/cli.py --batch demo/state_cases.jsonl                    # (a) model does not see the state
    python3 demo/cli.py --batch demo/state_cases.jsonl --state-in-prompt  # (b) state in the prompt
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
from gbnf_testkit import Grammar, GbnfSyntaxError, matches, parse_gbnf  # noqa: E402
from grammar_gen import generate  # noqa: E402
from llama_server import Client, Completion, LocalServer, ServerError  # noqa: E402
from prompt import build_messages, compact, display_name, examples  # noqa: E402
from query import answer  # noqa: E402
from score import Score, score, summarize  # noqa: E402
from state import Layout, Resolution, changed, end_state, resolve  # noqa: E402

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
    layout: Layout
    state: int | None       # starting home state from --state (demo/state.py); the repl carries it on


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
    for query, output in examples(registry):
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
    try:
        layout = Layout.from_registry(registry)
    except ValueError as e:
        fail(f"{rel(args.home)}: {e}")
    vector = None
    if args.state:
        if not args.state.is_file():
            fail(f"file not found: {args.state}")
        try:
            vector = layout.from_snapshot(yaml.safe_load(args.state.read_text(encoding="utf-8")))
        except (ValueError, yaml.YAMLError) as e:
            fail(f"{rel(args.state)}: {e}")
    return Setup(registry, grammar_text, grammar, names, checker, layout, vector)


def load_cases(path: Path, grammar: Grammar, layout: Layout, base: int | None = None) -> list[dict]:
    """Test cases. A case may carry "state" (a snapshot, as in homes/*.state.yaml), put on top of
    `base` (--state); the case is then run and scored against that state."""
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
        vector = base
        if "state" in case:
            try:
                vector = layout.from_snapshot(case["state"], base)
            except ValueError as e:
                problems.append(f"line {n}: state: {e}")
                continue
        if vector is not None and end_state(layout, vector, expected) is None:
            problems.append(f"line {n}: the resolver refuses the expected command in this state")
        cases.append({"query": query, "expected": expected, "state": vector, "snapshot": case.get("state")})
    if problems:
        fail(f"bad test cases in {rel(path)}:\n  " + "\n  ".join(problems))
    if not cases:
        fail(f"no test cases in {rel(path)}")
    return cases


def resolve_model(arg: Path | None) -> Path:
    model = arg or Path(os.environ.get("HOMELOOP_MODEL", DEFAULT_MODEL))
    if not model.is_file():
        fail(f"model not found: {model}\n"
             f"  pass --model, set HOMELOOP_MODEL, or run ./start.sh to download Qwen3-1.7B-Q4_K_M.gguf")
    return model


# ---------------------------------------------------------------- asking the model
def ask(client: Client, setup: Setup, query: str, args: argparse.Namespace, state: int | None = None) -> Result:
    plan = setup.checker.plan(query) if setup.checker else None
    state_text = None
    # Only the devices the check left (PDF "SLM ile köprü"); none when the grammar already fixes the reply.
    if args.state_in_prompt and state is not None and not (plan and plan.decision in ("reject", "out_of_scope")):
        state_text = setup.layout.describe(state, plan.candidates if plan and plan.candidates else None)
    messages = build_messages(setup.registry, query, few_shot=not args.zero_shot, state=state_text,
                              offered=plan.features if plan else None)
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
        if kind == "query":
            only = f" that are {output['only']}" if output.get("only") else ""
            return f"query: {entity(output['entity']) if output['entity'] != 'all' else 'all asked devices' + only}?"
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
    state = setup.state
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
            r = ask(client, setup, query, args, state)
        except ServerError as e:
            print(f"  error: {e}")
            continue
        c = r.completion
        stats = [f"{c.seconds:.2f} s", f"{c.completion_tokens} tokens"]
        if not r.grammar_ok:  # only possible with --no-grammar or a cut-off reply
            stats.append("⚠ not allowed by the home grammar")
        if c.finish_reason == "length":
            stats.append(f"cut off at --max-tokens {args.max_tokens}")
        if r.plan:
            print(f"  check: {r.plan.reason}")
        print(r.text)
        print(f"  {describe(r.output, setup.names)}")
        if state is not None and r.grammar_ok and r.output and r.output.get("kind") == "command":
            state, line = apply_command(setup, state, r.output, r.plan.candidates if r.plan else None)
            print(f"  state: {line}")
        if r.grammar_ok and r.output and r.output.get("kind") == "query":
            if state is None:
                print("  » Evin durumu bilinmiyor (--state ile başlat).")
            for line in answer(setup.layout, setup.names, state, r.output,
                               r.plan.candidates if r.plan else None) if state is not None else []:
                print(f"  » {line}")
        print("  " + " · ".join(stats))


def apply_command(setup: Setup, state: int, output: dict,
                  group: list[str] | None = None) -> tuple[int, str]:
    """Run a command reply through the resolver: the state after it, and one line saying what happened.
    `group`: the request check's devices, for "entity":"all" actions."""
    res = resolve(setup.layout, state, output.get("actions"), group)
    return res.new, state_line(setup, res)


def state_line(setup: Setup, res: Resolution) -> str:
    """What the resolver did with a command: refused, skipped as already done, or the fields it wrote."""
    if res.errors:
        return "refused, nothing applied: " + "; ".join(res.errors)
    if res.conflicts:
        pairs = [f"{a['op']} vs {b['op']} on {a['entity']}" for a, b in res.conflicts]
        return "refused, nothing applied: conflicting actions " + "; ".join(pairs)
    parts = []
    if res.noops:
        parts.append("already as asked: " + ", ".join(a["entity"] for a in res.noops))
    written = changed(setup.layout, res.old, res.new)
    if written:
        ids = list(dict.fromkeys(eid for eid, _ in written))
        parts.append("now " + "; ".join(setup.layout.describe(res.new, ids)))
    return " · ".join(parts) or "no change"


def state_score(layout: Layout, start: int, expected: dict, got: dict | None,
                group: list[str] | None = None) -> bool:
    """The reply leaves the home as the expected command does. Counts a different but equivalent
    command (turn_on with brightness 100 on a light already at 100 %) and a skipped no-op as right."""
    want = end_state(layout, start, expected)
    return want is not None and end_state(layout, start, got, group) == want


def case_devices(case: dict, got: dict | None) -> list[str]:
    """The devices named in the expected and the got actions, to print their starting state."""
    ids = []
    for output in (case["expected"], got or {}):
        actions = output.get("actions")
        if isinstance(actions, list):
            ids += [a.get("entity") for a in actions if isinstance(a, dict)]
    return list(dict.fromkeys(i for i in ids if isinstance(i, str)))


def batch(client: Client, setup: Setup, cases: list[dict], args: argparse.Namespace) -> int:
    records, scores = [], []
    width = len(str(len(cases)))
    for i, case in enumerate(cases, 1):
        start = case["state"]
        r = ask(client, setup, case["query"], args, start)
        s = score(case["expected"], r.output)
        if start is not None and case["expected"]["kind"] == "command":
            s.state = state_score(setup.layout, start, case["expected"], r.output,
                                  r.plan.candidates if r.plan else None)
        scores.append(s)
        mark = "OK  " if s.exact else "FAIL"
        print(f"{i:>{width}} {mark} {case['query']}  ({r.completion.seconds:.2f} s)")
        if not s.exact:
            pad = " " * (width + 6)
            if start is not None:
                print(f"{pad}state    {'; '.join(setup.layout.describe(start, case_devices(case, r.output)))}")
            print(f"{pad}expected {compact(case['expected'])}")
            print(f"{pad}got      {r.text}")
            print(f"{pad}         {describe(r.output, setup.names)}")
            if s.state:
                print(f"{pad}         same end state as expected (counted under state)")
            if r.plan:
                print(f"{pad}check    {r.plan.reason}")
        records.append({"query": case["query"], "state": case["snapshot"], "expected": case["expected"],
                        "got": r.text, "grammar_ok": r.grammar_ok, "score": asdict(s),
                        "completion": asdict(r.completion),
                        "check": ({"decision": r.plan.decision, "reason": r.plan.reason,
                                   "candidates": r.plan.candidates} if r.plan else None)})

    totals = summarize(scores)
    print()
    for metric, (passed, n) in totals.items():
        if metric == "state" and not n:
            continue
        pct = f"{100 * passed / n:5.1f}%" if n else "  n/a"
        print(f"  {metric:<7}{passed:>4}/{n:<4}{pct}")
    seconds = [rec["completion"]["seconds"] for rec in records]
    print(f"  avg {sum(seconds) / len(seconds):.2f} s/query, first {seconds[0]:.2f} s "
          f"(the first one also processes the system prompt)")
    print("  kind: right output type · op: right services · entity: right devices · exact: whole JSON")
    if totals["state"][1]:
        print("  state: the reply leaves the home as the expected command does (commands with a state; "
              f"model {'saw' if args.state_in_prompt else 'did not see'} the state)")

    if args.out:
        report = {
            "created": datetime.now().isoformat(timespec="seconds"),
            "settings": {"model": str(args.model_path), "server": args.server, "home": rel(args.home),
                         "grammar": None if args.no_grammar else rel(args.grammar),
                         "few_shot": not args.zero_shot, "request_check": setup.checker is not None,
                         "state": rel(args.state) if args.state else None,
                         "state_in_prompt": args.state_in_prompt,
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
    p.add_argument("--out", type=Path, metavar="REPORT.json", help="with --batch: also write a JSON report")
    p.add_argument("--zero-shot", action="store_true", help="leave the few-shot examples out of the prompt")
    p.add_argument("--no-check", action="store_true",
                   help="skip the request check: decode with the full home grammar")
    p.add_argument("--no-grammar", action="store_true",
                   help="decode without any grammar, to compare (implies --no-check; replies are still "
                        "checked against the home grammar)")
    p.add_argument("--show-prompt", action="store_true", help="print the chat messages and exit")
    p.add_argument("--state", type=Path, metavar="SNAPSHOT.yaml",
                   help="start from this home state, check each command against it (skip what is "
                        "already as asked, refuse conflicts) and keep the new state "
                        "(e.g. homes/demo-home-extended.state.yaml). With --batch: every case starts "
                        "from it, under the case's own \"state\"")
    p.add_argument("--state-in-prompt", action="store_true",
                   help="also give the model the decoded state of the devices the request check left "
                        "(evaluation condition (b); off by default). Needs --state, or --batch cases "
                        "with a \"state\"")
    p.add_argument("--show-state", action="store_true",
                   help="print the state vector's byte layout, bytes and decoded text, then exit")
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
    if args.out and not args.batch:
        p.error("--out needs --batch")
    if args.state_in_prompt and not (args.state or args.batch):
        p.error("--state-in-prompt needs --state or --batch (cases with a \"state\")")
    args.no_check = args.no_check or args.no_grammar
    return args


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    setup = load_setup(args)
    if args.show_state:
        print("\n".join(setup.layout.report(setup.layout.empty() if setup.state is None else setup.state)))
        return 0
    if args.show_prompt:
        state_text = setup.layout.describe(setup.state) if args.state_in_prompt and setup.state is not None else None
        for m in build_messages(setup.registry, "<query>", few_shot=not args.zero_shot, state=state_text):
            print(f"--- {m['role']}\n{m['content']}")
        return 0
    cases = load_cases(args.batch, setup.grammar, setup.layout, setup.state) if args.batch else None
    args.model_path = None if args.server else resolve_model(args.model)

    def run(client: Client) -> int:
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
