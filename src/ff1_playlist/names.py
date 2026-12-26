"""The artists and collections this builder knows by heart (`names.json`), and matching what was heard to one.

No network and no model: a few milliseconds. A speech recogniser writes "tyler hops" or "x copy"; `match` answers
with the one entry that is meant, or, when it is not sure, with the closest names for the caller to choose from.

An entry carries the refs to build from, so a known name needs no search at all. The refs of an artist are
addresses checked when the list was made (`tools/make_names.py`): on objkt anyone may call themselves anything.
"""

from __future__ import annotations

import json
import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path

SURE = 0.82             # how alike a misheard name must be to be taken for the entry ...
MARGIN = 0.05           # ... and how much more alike than the next one
CLOSE = 0.6             # alike enough to be suggested
# what people say around a name, as `words` leaves it; taken off only when the whole does not match
BEFORE = re.compile(r"^(?:(?:please|can you|could you|play|show|display|put on|build|make|create|me|us|a|an|the|some|any|"
                    r"playlist|art|arts|artist|artwork|artworks|work|works|piece|pieces|collection|series|exhibition|"
                    r"from|by|of|for|"
                    r"hay|mo|bat|phat|chieu|hien thi|cho|toi|xem|tranh|tac pham|bo suu tap|nghe si|hoa si|cua) )+")
AFTER = re.compile(r"(?: (?:please|playlist|art|artwork|artworks|works|pieces|collection|series|exhibition|"
                   r"on the (?:ff1|wall|screen|frame|tv)))+$")


@dataclass(frozen=True)
class Known:
    name: str
    kind: str                                 # artist, collection, playlist
    by: str = ""
    refs: tuple[str, ...] = ()                # vendor:kind:id, the best first; for an artist, all of them are theirs
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class Match:
    known: Known | None                       # the one that is meant, or None
    how: str = ""                             # exact, part, sound
    close: tuple[Known, ...] = ()             # when not sure: the closest, best first


def words(text: str) -> str:
    """Lower case, no accents, no punctuation: "Rafaël  Rozendaal!" is "rafael rozendaal"."""
    text = "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))
    text = text.casefold().replace("đ", "d").replace("&", " and ").replace("'", "").replace("’", "")
    return " ".join(re.findall(r"[^\W_]+", text))


def squash(text: str) -> str:
    return words(text).replace(" ", "")


def sound(text: str) -> str:
    """Roughly how it is said: letters that are heard alike made one, doubled letters and inner vowels dropped."""
    s = squash(text)
    for a, b in (("sch", "s"), ("ch", "k"), ("sh", "s"), ("ph", "f"), ("th", "t"), ("ck", "k"), ("x", "ks"), ("q", "k"),
                 ("c", "k"), ("z", "s"), ("v", "f"), ("w", "f"), ("b", "p"), ("d", "t"), ("g", "k"), ("j", "k"), ("y", "i")):
        s = s.replace(a, b)
    s = s[:1] + re.sub(r"[aeiouh]", "", s[1:])
    return re.sub(r"(.)\1+", r"\1", s)


@cache
def known() -> tuple[Known, ...]:
    raw = json.loads(Path(__file__).with_name("names.json").read_text(encoding="utf-8"))
    return tuple(Known(e["name"], e["kind"], e.get("by", ""), tuple(e["refs"]), tuple(e.get("aliases", ()))) for e in raw)


def _ratio(a: str, b: str) -> float:
    m = SequenceMatcher(None, a, b, autojunk=False)
    return m.ratio() if m.real_quick_ratio() >= CLOSE and m.quick_ratio() >= CLOSE else 0.0


def _alike(heard: str, name: str) -> tuple[float, bool]:
    """How alike two names (as `words` gives them) are, and whether that may decide alone: word by word when they
    have as many words, so "william tan" is not "william mapan" for sharing a first name."""
    a, b = heard.replace(" ", ""), name.replace(" ", "")
    score = _ratio(a, b)
    if not score:
        return 0.0, False
    hs, ns = heard.split(), name.split()
    may = min(len(a), len(b)) >= 5 and (len(hs) != len(ns) or all(
        SequenceMatcher(None, h, n, autojunk=False).ratio() >= 0.6 for h, n in zip(hs, ns)))
    sa, sb = sound(a), sound(b)
    if len(sa) >= 3 and sa == sb:
        score = max(score, (score + 1) / 2)
    return score, may


def _match(text: str, entries: tuple[Known, ...]) -> Match:
    q, squashed = words(text), squash(text)
    if len(squashed) < 2:
        return Match(None)
    spelled = [(e, [words(n) for n in (e.name, *e.aliases, *((f"{e.name} by {e.by}",) if e.by else ()))]) for e in entries]
    for e, names in spelled:                  # the list is in order of precedence, so the first is the one
        if any(n.replace(" ", "") == squashed for n in names):
            return Match(e, "exact")
    # a surname, or most of a title, when one entry alone has it
    part = [(e, len(squashed) / len(names[0].replace(" ", ""))) for e, names in spelled if f" {q} " in f" {names[0]} "]
    if len(squashed) >= 4 and len(part) == 1:
        e, share = part[0]
        if words(e.name).endswith(" " + q) if e.kind == "artist" else share >= 0.6:
            return Match(e, "part")
    scored = []
    for e, names in spelled:
        score, may = max(_alike(q, n) for n in names)
        if score:
            scored.append((score, may, e))
    scored.sort(key=lambda s: -s[0])
    if scored and scored[0][1] and scored[0][0] >= SURE and (len(scored) == 1 or scored[0][0] - scored[1][0] >= MARGIN):
        return Match(scored[0][2], "sound")
    close = [e for e, _ in part if len(squashed) >= 3] + [e for _, _, e in scored]
    return Match(None, close=tuple(dict.fromkeys(close))[:8])


def match(text: str, entries: tuple[Known, ...] | None = None) -> Match:
    """The entry that is meant by `text`, or the closest ones."""
    entries = known() if entries is None else entries
    text = (text or "")[:300]
    if re.match(r"\s*(https?://|0x[0-9a-fA-F]{40}|(tz[1-4]|KT1)\w{33})", text):
        return Match(None)                    # a link or an address is not a name
    first = _match(text, entries)
    if first.how == "exact":
        return first
    bare = AFTER.sub("", BEFORE.sub("", words(text)))
    if bare and bare != words(text):
        second = _match(bare, entries)
        if second.known or not first.known:
            return second
    return first
