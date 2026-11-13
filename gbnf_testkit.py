"""Test-only GBNF tools: parser, matcher and random sampler.

Ported from offline-tr-agent (packages/gbnf/src/testkit). Covers the subset build.py emits:
one rule per line, full-line `#` comments, literals, character classes, groups,
alternation, and the ?, *, +, {m}, {m,}, {m,n} repetitions.
"""
from __future__ import annotations

import random as _random
import string
from dataclasses import dataclass

_RULE_CHARS = frozenset(string.ascii_lowercase + string.digits + "-")
_NAME_CHARS = frozenset(string.ascii_letters + string.digits + "_-")
_SIMPLE_ESCAPES = {"n": "\n", "r": "\r", "t": "\t"}
_PLAIN_ESCAPES = frozenset('"\\[]^-')
_HEX_LENGTH = {"x": 2, "u": 4, "U": 8}
INF = float("inf")


@dataclass(frozen=True)
class Literal:
    text: str


@dataclass(frozen=True)
class CharClass:
    negated: bool
    ranges: tuple[tuple[int, int], ...]

    def contains(self, char: str) -> bool:
        code = ord(char)
        return any(low <= code <= high for low, high in self.ranges) != self.negated


@dataclass(frozen=True)
class Ref:
    name: str


@dataclass(frozen=True)
class Seq:
    items: tuple["Node", ...]


@dataclass(frozen=True)
class Alt:
    options: tuple["Node", ...]


@dataclass(frozen=True)
class Repeat:
    node: "Node"
    min: int
    max: float


Node = Literal | CharClass | Ref | Seq | Alt | Repeat
Grammar = dict[str, Node]


class GbnfSyntaxError(ValueError):
    pass


class _Parser:
    def __init__(self, source: str) -> None:
        self.s = source

    def fail(self, at: int, message: str):
        raise GbnfSyntaxError(f"at {at} ({message}): {self.s}")

    def skip(self, at: int) -> int:
        while at < len(self.s) and self.s[at] == " ":
            at += 1
        return at

    def char(self, at: int) -> tuple[str, int]:
        if at >= len(self.s):
            self.fail(at, "unexpected end")
        c = self.s[at]
        if c != "\\":
            return c, at + 1
        if at + 1 >= len(self.s):
            self.fail(at, "dangling backslash")
        e = self.s[at + 1]
        if e in _HEX_LENGTH:
            digits = self.s[at + 2: at + 2 + _HEX_LENGTH[e]]
            if len(digits) != _HEX_LENGTH[e] or not all(d in string.hexdigits for d in digits):
                self.fail(at, "bad hex escape")
            return chr(int(digits, 16)), at + 2 + len(digits)
        if e in _SIMPLE_ESCAPES:
            return _SIMPLE_ESCAPES[e], at + 2
        if e in _PLAIN_ESCAPES:
            return e, at + 2
        self.fail(at, f"unknown escape \\{e}")

    def literal(self, start: int) -> tuple[Node, int]:
        out, at = [], start + 1
        while True:
            if at >= len(self.s):
                self.fail(start, "unterminated literal")
            if self.s[at] == '"':
                return Literal("".join(out)), at + 1
            c, at = self.char(at)
            out.append(c)

    def char_class(self, start: int) -> tuple[Node, int]:
        negated = self.s[start + 1: start + 2] == "^"
        at = start + (2 if negated else 1)
        ranges = []
        while True:
            if at >= len(self.s):
                self.fail(start, "unterminated class")
            if self.s[at] == "]":
                break
            low, at = self.char(at)
            if self.s[at: at + 1] == "-" and self.s[at + 1: at + 2] != "]":
                high, at = self.char(at + 1)
                if ord(high) < ord(low):
                    self.fail(at, "reversed range")
                ranges.append((ord(low), ord(high)))
            else:
                ranges.append((ord(low), ord(low)))
        if not ranges:
            self.fail(start, "empty class")
        return CharClass(negated, tuple(ranges)), at + 1

    def primary(self, at: int) -> tuple[Node, int]:
        c = self.s[at]
        if c == '"':
            return self.literal(at)
        if c == "[":
            return self.char_class(at)
        if c == "(":
            node, nxt = self.alternation(at + 1)
            if self.s[nxt: nxt + 1] != ")":
                self.fail(nxt, "expected )")
            return node, nxt + 1
        end = at
        while end < len(self.s) and self.s[end] in _NAME_CHARS:
            end += 1
        name = self.s[at:end]
        if not name:
            self.fail(at, "unexpected character")
        if not set(name) <= _RULE_CHARS:
            self.fail(at, f"bad rule name {name}")
        return Ref(name), end

    def repeat(self, node: Node, at: int) -> tuple[Node, int]:
        while at < len(self.s):
            c = self.s[at]
            if c == "?":
                node, at = Repeat(node, 0, 1), at + 1
            elif c == "*":
                node, at = Repeat(node, 0, INF), at + 1
            elif c == "+":
                node, at = Repeat(node, 1, INF), at + 1
            elif c == "{":
                close = self.s.find("}", at)
                if close < 0:
                    self.fail(at, "bad repetition")
                low, comma, high = self.s[at + 1: close].partition(",")
                if not low.isdigit() or (high and not high.isdigit()):
                    self.fail(at, "bad repetition")
                lo = int(low)
                hi = lo if not comma else (int(high) if high else INF)
                if hi < lo:
                    self.fail(at, "reversed repetition bounds")
                node, at = Repeat(node, lo, hi), close + 1
            else:
                break
        return node, at

    def sequence(self, start: int) -> tuple[Node, int]:
        items, at = [], self.skip(start)
        while at < len(self.s) and self.s[at] not in "|)":
            node, nxt = self.primary(at)
            node, nxt = self.repeat(node, nxt)
            items.append(node)
            at = self.skip(nxt)
        if not items:
            self.fail(start, "empty sequence")
        return (items[0] if len(items) == 1 else Seq(tuple(items))), at

    def alternation(self, start: int) -> tuple[Node, int]:
        options, at = [], start
        while True:
            node, nxt = self.sequence(at)
            options.append(node)
            if self.s[nxt: nxt + 1] != "|":
                return (options[0] if len(options) == 1 else Alt(tuple(options))), nxt
            at = nxt + 1


def _refs(node: Node) -> list[str]:
    if isinstance(node, Ref):
        return [node.name]
    if isinstance(node, Seq):
        return [r for item in node.items for r in _refs(item)]
    if isinstance(node, Alt):
        return [r for option in node.options for r in _refs(option)]
    if isinstance(node, Repeat):
        return _refs(node.node)
    return []


def parse_gbnf(text: str) -> Grammar:
    """Raises on anything outside the subset, on undefined or duplicate rules, and on a missing root."""
    grammar: Grammar = {}
    for line in text.splitlines():
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        name, sep, body = line.partition("::=")
        name = name.strip()
        if not sep:
            raise GbnfSyntaxError(f"expected ::= in {line!r}")
        if not name or not set(name) <= _RULE_CHARS:
            raise GbnfSyntaxError(f"bad rule name {name!r}")
        if name in grammar:
            raise GbnfSyntaxError(f"duplicate rule {name!r}")
        parser = _Parser(body)
        node, end = parser.alternation(0)
        if parser.skip(end) != len(body):
            parser.fail(end, "trailing input")
        grammar[name] = node
    if "root" not in grammar:
        raise GbnfSyntaxError("missing root rule")
    undefined = sorted({r for node in grammar.values() for r in _refs(node)} - set(grammar))
    if undefined:
        raise GbnfSyntaxError(f"undefined rules: {undefined}")
    return grammar


def _ends(grammar: Grammar, node: Node, text: str, start: int) -> set[int]:
    """Every position `node` can end at when it starts at `start` (full backtracking)."""
    if isinstance(node, Literal):
        return {start + len(node.text)} if text.startswith(node.text, start) else set()
    if isinstance(node, CharClass):
        return {start + 1} if start < len(text) and node.contains(text[start]) else set()
    if isinstance(node, Ref):
        return _ends(grammar, grammar[node.name], text, start)
    if isinstance(node, Seq):
        positions = {start}
        for item in node.items:
            positions = {end for p in positions for end in _ends(grammar, item, text, p)}
            if not positions:
                break
        return positions
    if isinstance(node, Alt):
        return {end for option in node.options for end in _ends(grammar, option, text, start)}
    # Repeat: only keep steps that consumed input, so an empty-matching body cannot loop.
    reached = {start} if node.min == 0 else set()
    frontier, count = {start}, 0
    while frontier and count < node.max:
        frontier = {e for p in frontier for e in _ends(grammar, node.node, text, p) if e > p}
        count += 1
        if count >= node.min:
            reached |= frontier
    return reached


def matches(grammar: Grammar, text: str) -> bool:
    return len(text) in _ends(grammar, grammar["root"], text, 0)


_MAX_DEPTH = 64
_MAX_EXTRA_REPEATS = 3
_NEGATED_POOL = "abcdefghijklmnopqrstuvwxyz ABCXYZ 0159 .,:-_/'\"\\\n\t{}[]é€"


def sample(grammar: Grammar, rng: _random.Random) -> str:
    """One random string the grammar accepts. Seeded, so a failure can be replayed."""

    def expand(node: Node, depth: int) -> str:
        if depth > _MAX_DEPTH:
            raise RecursionError("grammar nests too deep (recursive?)")
        if isinstance(node, Literal):
            return node.text
        if isinstance(node, CharClass):
            if node.negated:
                return rng.choice([c for c in _NEGATED_POOL if node.contains(c)])
            low, high = rng.choice(node.ranges)
            return chr(rng.randint(low, high))
        if isinstance(node, Ref):
            return expand(grammar[node.name], depth + 1)
        if isinstance(node, Seq):
            return "".join(expand(item, depth + 1) for item in node.items)
        if isinstance(node, Alt):
            return expand(rng.choice(node.options), depth + 1)
        high = int(min(node.max, node.min + _MAX_EXTRA_REPEATS))
        return "".join(expand(node.node, depth + 1) for _ in range(rng.randint(node.min, high)))

    return expand(grammar["root"], 0)
