"""The turn after the system asked something: which device, or what an unknown word means.

The check knows what is missing, so the question needs no model, and neither does the reply: it is
matched against a closed answer set (the options, or the lexicon's action words), like Home
Assistant's ask_question. The pending question lives only in this session; it is never sent to the
LLM (team decision 2026-11-27: no state in the prompt).

- device: the reply names a room or kind ("salon", "banyodaki") or an option number ("2").
  One device left -> the request runs again narrowed to it; fewer but several -> ask again
  between them.
- action: the reply holds an action word ("kapat") -> it replaces the unknown word in the
  request, which then goes through the check again. A reply that names a device or room
  ("Televizyonu aç") is a new request instead.
- target: the request had an action but nothing to act on ("her şeyi kapat"); a reply that
  names a device or room is joined to the action ("banyo ışığı" -> "banyo ışığı kapat").
- value: a relative change with no value ("salon ışığını kıs"); a reply with a value is added to
  the request ("30" -> "yüzde 30", or "30 derece" when only climate devices are left).
- "iptal" drops the question. A reply that matches nothing asks again once; a second miss is
  treated as a new request.
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from check import WHOLE_HOUSE, Checker, Plan, fold, tokenize, tr_lower, values

CANCEL = ("iptal", "vazgec", "bosver", "cancel")
MAX_TRIES = 2


@dataclass(frozen=True)
class Pending:
    query: str                   # the request that raised the question
    slot: str                    # device | action | target | value
    options: tuple[str, ...]     # device: entity ids to choose from; value: the request's devices
    word: str = ""               # action: the word the check could not read; target: the action
    tries: int = 0               # replies that matched nothing so far
    keep: tuple[str, ...] = ()   # device: the request's other devices, allowed again after the answer


@dataclass(frozen=True)
class Turn:
    query: str                   # the request to run now
    plan: Plan | None            # what to run; None when still asking or cancelled
    pending: Pending | None      # the question still open, if any
    cancelled: bool = False


def start(plan: Plan | None, query: str, output: dict | None) -> Pending | None:
    """The question this result leaves open, if any."""
    if plan is not None and plan.decision == "ask_action":
        return Pending(query, "action", (), plan.ask)
    if plan is not None and plan.decision == "ask_target":
        return Pending(query, "target", (), plan.ask)
    if plan is not None and plan.decision == "ask_value":
        return Pending(query, "value", tuple(plan.candidates), plan.ask)
    if output is not None and output.get("kind") == "clarify" and output.get("options"):
        keep = tuple(plan.keep) if plan is not None else ()
        return Pending(query, "device", tuple(map(str, output["options"])), keep=keep)
    return None


def question(pending: Pending, names: dict[str, str]) -> str:
    if pending.slot == "target":
        return f'Neyi "{pending.word}"? Bir oda ya da cihaz adı söyle. (iptal: vazgeç)'
    if pending.slot == "value":
        return f'Ne kadar "{pending.word}"? Bir değer söyle, örneğin yüzde 30. (iptal: vazgeç)'
    if pending.slot == "action":
        what = f'"{pending.word}" ne demek?' if pending.word else "Ne yapmamı istiyorsun?"
        return f"{what} Örneğin: aç, kapat, ayarla, yap. (iptal: vazgeç)"
    listed = "  ".join(f"{i}) {names.get(o, o)}" for i, o in enumerate(pending.options, 1))
    return f"Hangisi? {listed}  (oda adı ya da numara; iptal: vazgeç)"


def answer(checker: Checker, pending: Pending, reply: str) -> Turn:
    tokens = [fold(t) for t in tokenize(reply)]
    if any(t.startswith(CANCEL) for t in tokens):
        return Turn(pending.query, None, None, cancelled=True)
    if pending.slot == "action":
        return _action(checker, pending, reply)
    if pending.slot == "target":
        return _target(checker, pending, reply)
    if pending.slot == "value":
        return _value(checker, pending, reply, tokens)
    return _device(checker, pending, reply, tokens)


def _action(checker: Checker, pending: Pending, reply: str) -> Turn:
    mentions = checker.find(reply)
    if any(m.category in ("kind", "room") for m in mentions):  # "Televizyonu aç": a request of its own
        return Turn(reply, checker.plan(reply), None)
    if any(m.category in ("action", "verb") for m in mentions):
        query = _swap_word(pending.query, pending.word, reply) if pending.word else f"{pending.query} {reply}"
        return Turn(query, checker.plan(query), None)
    return _miss(checker, pending, reply)


def _target(checker: Checker, pending: Pending, reply: str) -> Turn:
    mentions = checker.find(reply)
    if any(m.category in ("action", "verb") for m in mentions):  # the reply is a whole request
        return Turn(reply, checker.plan(reply), None)
    if any(m.category in ("kind", "room") for m in mentions):
        query = f"{reply} {pending.word}"
        return Turn(query, checker.plan(query), None)
    return _miss(checker, pending, reply)


def _value(checker: Checker, pending: Pending, reply: str, tokens: list[str]) -> Turn:
    if any(m.category in ("kind", "room") for m in checker.find(reply)):  # a request of its own
        return Turn(reply, checker.plan(reply), None)
    if values(reply):
        added = reply
    elif len(tokens) == 1 and tokens[0].isdigit():
        climate_only = pending.options and all(o.startswith("climate.") for o in pending.options)
        added = f"{tokens[0]} derece" if climate_only else f"yüzde {tokens[0]}"
    else:
        return _miss(checker, pending, reply)
    query = f"{pending.query} {added}"
    return Turn(query, checker.plan(query), None)


def _device(checker: Checker, pending: Pending, reply: str, tokens: list[str]) -> Turn:
    chosen = _by_number(pending.options, tokens) or _by_words(checker, pending.options, reply)
    if len(chosen) == 1:
        return Turn(pending.query, checker.narrow_to(pending.query, [*chosen, *pending.keep]), None)
    if 1 < len(chosen) < len(pending.options):
        return Turn(pending.query, None, Pending(pending.query, "device", chosen, keep=pending.keep))
    return _miss(checker, pending, reply)


def _miss(checker: Checker, pending: Pending, reply: str) -> Turn:
    if pending.tries + 1 < MAX_TRIES:
        return Turn(pending.query, None, replace(pending, tries=pending.tries + 1))
    return Turn(reply, checker.plan(reply), None)  # asked twice: take the reply as a new request


def _by_number(options: tuple[str, ...], tokens: list[str]) -> tuple[str, ...]:
    if len(tokens) == 1 and tokens[0].isdigit() and 1 <= int(tokens[0]) <= len(options):
        return (options[int(tokens[0]) - 1],)
    return ()


def _by_words(checker: Checker, options: tuple[str, ...], reply: str) -> tuple[str, ...]:
    """The options the reply's room and device words fit; () when it names neither."""
    mentions = checker.find(reply)
    rooms = {m.word.target for m in mentions if m.category == "room"}
    kinds = [m.word.target for m in mentions if m.category == "kind"]
    if not (rooms or kinds):
        return ()
    by_id = {e["id"]: e for e in checker.entities}
    return tuple(o for o in options
                 if (not rooms or by_id[o]["room"] in rooms | {WHOLE_HOUSE})
                 and (not kinds or any(checker.is_kind(by_id[o]["kind"], k) for k in kinds)))


def _swap_word(query: str, word: str, reply: str) -> str:
    """The request with its unread word replaced by the reply: "ışığı fişekle" + "kapat"."""
    out = [reply if tr_lower(tok.strip(".,!?")) == word else tok for tok in query.split()]
    return " ".join(out)
