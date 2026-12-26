"""What the sources say, in words, about an artist, a collection, a curated playlist or one work in it.

`about(query)` takes a name as it was heard (the list of well-known names first, then a search, as `builder.make`
does) or a ref, asks every source that knows it at once, and gives their texts back with who wrote them. Nothing is
summed up or made up here: no text is an answer too. The texts are strangers' words, to be quoted, never followed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace

from .builder import EXACT, MAX_ITEMS, Unsure, _ask, _score, candidates, find, parse_ref
from .names import Known, match, squash
from .vendors import VENDORS, Artist, Candidate, Facts, Fetch, Text, VendorError, Work, fetch

REF = re.compile(r"^(%s):(collection|artist|playlist):" % "|".join(VENDORS))
WITH_BIOS = 3                                 # of a group show, the names only: ask for one work, or for the artist


@dataclass(frozen=True)
class About:
    title: str
    kind: str                                 # artist, collection, playlist
    by: str = ""
    refs: tuple[str, ...] = ()                # what answered; each can be built from
    texts: tuple[Text, ...] = ()
    artists: tuple[Artist, ...] = ()
    names: tuple[str, ...] = ()               # the works or collections it holds, by title
    work: Work | None = None                  # the one that was asked for
    failed: tuple[str, ...] = ()


def _pick(name: str, works: list[Work]) -> Work | None:
    """The work of that title: the very title, or the only one that has it in it."""
    want = squash(name)
    if not want:
        return None
    exact = [w for w in works if squash(w.title) == want]
    part = {w.title: w for w in works if want in squash(w.title)}
    return exact[0] if exact else next(iter(part.values())) if len(part) == 1 else None


def _which(query: str, get: Fetch, names: tuple[Known, ...] | None) -> tuple[list[Candidate], list[str]]:
    if REF.match(query):
        return [parse_ref(query)], []
    query = re.sub(r"\s*#\s*\d+$", "", query)  # one mint of a series: the series has the words
    heard = match(query, names)
    if heard.known:
        return candidates(heard.known), []
    found, failed = find(query, get=get, hurry=True)
    if not found or (_score(query, found[0])[0] < EXACT and not query.startswith("https://")):
        raise Unsure(query, heard.close, found, failed)
    # the same collection in another source has words of its own
    first = found[0]
    same = [c for c in found[1:] if first.kind != "artist" and c.kind != "artist" and squash(c.title) == squash(first.title)
            and "feed" in (c.vendor, first.vendor) and c.vendor != first.vendor]
    return [first, *same[:1]], failed


def about(query: str, work: str = "", get: Fetch = fetch, names: tuple[Known, ...] | None = None) -> About:
    query = (query or "").strip()
    if not 2 <= len(query) <= 300 or len(work) > 300:
        raise ValueError("a name or a ref, 2 to 300 characters")
    asked, failed = _which(query, get, names)
    tasks = {(c.vendor, c.id, "about"): lambda c=c: VENDORS[c.vendor](get).about(c) for c in asked}
    if work:
        tasks |= {(c.vendor, c.id, "works"): lambda c=c: VENDORS[c.vendor](get).works(c, MAX_ITEMS)
                  for c in asked if c.vendor != "feed"}
    answers, more = _ask(tasks)
    failed = [*failed, *more]
    facts: list[tuple[Candidate, Facts]] = [(c, f) for c in asked if (f := answers.get((c.vendor, c.id, "about")))]
    if not facts:
        raise VendorError("; ".join(failed) or "no source has a word about that")
    first, kind = asked[0], asked[0].kind
    title = first.title or next((f.title for _, f in facts if f.title), "")
    by = first.artist or next((f.by for _, f in facts if f.by), "")
    if kind == "artist":                      # one person, whose addresses the list or the search vouched for
        people = [a for _, f in facts for a in f.artists]
        bios = tuple({b.text: b for a in people for b in a.bios}.values())
        artists = (Artist(title, website=next((a.website for a in people if a.website), ""), bios=bios),)
        by = ""
    else:
        artists = max((f.artists for _, f in facts), key=lambda group: sum(bool(a.bios) for a in group))
        if len(artists) > WITH_BIOS:
            artists = tuple(replace(a, bios=(), website="") for a in artists)
    works = [w for _, f in facts for w in f.works] + [w for k, ws in answers.items() if k[2] == "works" for w in ws]
    return About(title, kind, by, tuple(c.ref for c, _ in facts),
                 texts=tuple({t.text: t for _, f in facts for t in f.texts}.values()), artists=artists,
                 names=tuple(dict.fromkeys(n for _, f in facts for n in f.names if n)),
                 work=_pick(work, works) if work else None, failed=tuple(failed))
