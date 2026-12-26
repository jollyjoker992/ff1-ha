"""From a few words, a link or a wallet address to something an FF1 can play.

`make(query)` is the whole way, the quickest first:

1. the list of well-known names (`names.py`): no network, forgives a misheard name, and holds the refs to build from;
2. every source at once (`find`), ten seconds at most;
3. `Unsure`, with the closest names and what the sources did find, when neither gave one clear answer: choosing
   between them needs somebody who heard the conversation.

`find(query)` asks every source and ranks what they know; `build(candidate)` turns the chosen one into either

- a **playlist URL**, when the feed already holds a signed DP-1 playlist for it (the curator's own document is
  better than one rebuilt here: it is played as signed), or
- a **DP-1 playlist** made here from the vendor's works (spec v1.2.0: `dpVersion`, `title`, `summary`, `items` with
  `source`, `duration`, `provenance` and an `inlineManifest`: the artist, picture, description and biography), signed as `curator` with this installation's key when one is given.

"Best" is decided here, not by the caller: how well the title or artist matches what was asked, then the
source (a curated, signed feed playlist; then the vendor that owns the collection; then the resolver, which
sees an artist across platforms), then size. For an artist found by name the builder also asks the resolver
with that artist's wallet address, because Raster lists the works of every platform, and uses that when it
knows more different pieces than the vendor that named the artist (many mints of one series count as one).

Everything asked of the network is asked in parallel (`parallel.gather`) and given `TIMEOUT` seconds a stage. What
has not answered by then is named among the failed, and the rest is used.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from itertools import zip_longest
from typing import Any

from .names import Known, Match, match
from .parallel import TIMEOUT, NotWaitedFor, gather
from .signing import Key
from .vendors import VENDORS, Artist, Candidate, Fetch, VendorError, Work, fetch

DP_VERSION = "1.2.0"
REF_VERSION = "1.2.0"                                            # of the manifest: the oldest that has all we write
CHAIN_ID = {"evm": "eip155:1", "tezos": "tezos:NetXdQprcVkpaWU"} # every source here is asked for the main networks only
MEDIUM = {"web": "software", "video": "video", "image": "image"}
MAX_DOCUMENT = 900_000                                           # bytes; an FF1's client takes a playlist up to 1 MiB
MAX_ITEMS = 100
DEFAULT_ITEMS = 30
DURATION = {"web": 600, "video": 300, "image": 120, "": 300}     # seconds on screen, by kind of work
EXACT = 4                                                        # `_match` and `_score`: the very name
VENDOR_RANK = {"feed": 3, "artblocks": 2, "objkt": 2, "resolver": 1}


@dataclass(frozen=True)
class Playlist:
    """What `build` gives: `url` (a signed feed playlist to play as it is) or `document` (a DP-1 playlist)."""
    title: str
    source: str                               # the candidate it came from, as vendor:kind:id
    works: int
    url: str = ""
    document: dict[str, Any] | None = None
    signed_by: str = ""
    skipped: tuple[str, ...] = ()             # sources that failed, so the caller can say what was not asked
    matched: str = ""                         # the name it was taken for
    via: str = ""                             # how that was decided: exact, part, sound (the list of names) or search

    def request(self) -> dict[str, Any]:
        """The `request` of the FF1's `displayPlaylist` command."""
        return {"playlistUrl": self.url} if self.url else {"dp1_call": self.document}


class Unsure(Exception):
    """No one clear answer. What there is to choose from, or to ask the person about."""

    def __init__(self, heard: str, names: tuple[Known, ...] = (), found: list[Candidate] | None = None,
                 failed: list[str] | None = None) -> None:
        self.heard, self.names, self.found, self.failed = heard, names, found or [], failed or []
        super().__init__("not sure what is meant" if self.names or self.found else "nothing found")


def _match(query: str, text: str) -> int:
    q, t = query.lower().strip(), text.lower().strip()
    if not q or not t:
        return 0
    return 4 if t == q else 3 if t.startswith(q) else 2 if q in t else 1 if all(w in t for w in q.split()) else 0


def _score(query: str, c: Candidate) -> tuple[int, int, int]:
    """How well it answers what was asked, then how good the source is, then how much it holds."""
    if c.extra.get("exact"):
        best = EXACT
    elif c.vendor == "resolver" or re.match(r"^(0x|tz|KT1|https://)", query):
        best = 3                               # an exact link or address is an exact answer
    elif c.kind == "artist":
        best = _match(query, c.title)
    else:                                      # a collection named for it beats one that is only by that artist
        best = max(_match(query, c.title), _match(query, c.artist) - 1)
    return best, VENDOR_RANK.get(c.vendor, 0), min(c.size or 0, MAX_ITEMS)


def _ask(tasks: dict[Any, Any], enough: Any = None, timeout: float = TIMEOUT) -> tuple[dict[Any, Any], list[str]]:
    """Every task at once: the results, and one line for each vendor (the first part of a key) that gave none."""
    results, failed = {}, {}
    for key, result in gather(tasks, timeout, enough).items():
        if isinstance(result, (VendorError, NotWaitedFor)):
            failed.setdefault(key[0], f"{key[0]}: {result}")
        elif isinstance(result, Exception):
            raise result
        else:
            results[key] = result
    return results, list(failed.values())


def find(query: str, vendors: list[str] | None = None, get: Fetch = fetch, hurry: bool = False,
         timeout: float = TIMEOUT) -> tuple[list[Candidate], list[str]]:
    """Every candidate the sources know for `query`, best first, and the sources that failed. In a `hurry`, once one
    source knows exactly that name the others get two seconds more."""
    query = (query or "").strip()
    if not 2 <= len(query) <= 300:
        raise ValueError("a name, a link or an address, 2 to 300 characters")
    names = vendors or list(VENDORS)
    if bad := [n for n in names if n not in VENDORS]:
        raise ValueError(f"{bad[0]} is not a vendor; they are {', '.join(VENDORS)}")
    start = time.monotonic()

    def exact(found: list[Candidate]) -> bool:
        return any(_score(query, c)[0] >= EXACT for c in found)

    answers, failed = _ask({(n, i): part for n in names for i, part in enumerate(VENDORS[n](get).searches(query))},
                           exact if hurry else None, timeout)
    found = [c for part in answers.values() for c in part]
    # a link to one work of a series: the series itself, where a vendor has it
    series = {i: c for i, c in enumerate(found) if c.vendor == "resolver" and c.kind == "work" and c.extra.get("series")}
    if series:
        answers, more = _ask({(n, i, j): part for i, work in series.items() for n in names if n != "resolver"
                              for j, part in enumerate(VENDORS[n](get).searches(work.extra["series"]))},
                             timeout=max(0.0, timeout - (time.monotonic() - start)))
        failed += [f for f in more if f not in failed]
        for (_, i, _), part in answers.items():
            work = series[i]
            found += [replace(c, extra={**c.extra, "exact": "1"}) for c in part
                      if c.title.lower() == work.extra["series"].lower()
                      and (c.vendor == "feed" or not work.artist or c.artist.lower() == work.artist.lower())]
    ranked = sorted((c for c in found if _score(query, c)[0] > 0), key=lambda c: _score(query, c), reverse=True)
    return ranked, failed


def parse_ref(ref: str) -> Candidate:
    """A candidate from its `vendor:kind:id` (what `find` printed), to build without searching again."""
    vendor, _, rest = ref.partition(":")
    kind, _, ident = rest.partition(":")
    if vendor not in VENDORS or kind not in ("collection", "artist", "playlist", "work") or not ident:
        raise ValueError("a reference is vendor:kind:id, as find prints it")
    if vendor == "feed":
        if not re.fullmatch(r"[0-9a-f-]{36}", ident):
            raise ValueError("a feed playlist is named by its id")
        return Candidate(vendor, kind, ident, "", url=f"https://feed.feralfile.com/api/v1/playlists/{ident}")
    return Candidate(vendor, kind, ident, "")


def _person(a: Artist) -> dict[str, Any]:
    person: dict[str, Any] = {"name": a.name}
    if a.address:
        person["addresses"] = [a.address]
    if a.bios:
        person["biographies"] = [{"text": b.text, **({"source": b.source} if b.source else {}),
                                  **({"sourceUrl": b.url} if b.url else {})} for b in a.bios]
    if a.website:
        person["links"] = [{"type": "website", "url": a.website}]
    return person


def _manifest(w: Work, item_id: str, created: str) -> dict[str, Any]:
    """The label of a work (DP-1 Ref Manifest): what an FF1 and the Feral File app show beside it."""
    meta: dict[str, Any] = {"title": w.title[:200] or "Untitled"}
    if artists := w.artists or ((Artist(w.artist),) if w.artist else ()):
        meta["artists"] = [_person(a) for a in artists]
    if w.description:
        meta["description"] = w.description
    if medium := w.medium or MEDIUM.get(w.kind):
        meta["medium"] = {"type": medium}
    if w.thumbnail:
        meta["thumbnails"] = {"default": {"uri": w.thumbnail}}
    return {"refVersion": REF_VERSION, "id": f"ref-{item_id}", "created": created, "locale": "en", "metadata": meta}


def _fit(doc: dict[str, Any]) -> dict[str, Any]:
    """Under `MAX_DOCUMENT`: many works with long texts lose the biographies first, then the descriptions."""
    for part in ("biographies", "description"):
        if len(json.dumps(doc)) <= MAX_DOCUMENT:
            break
        for item in doc["items"]:
            meta = item["inlineManifest"]["metadata"]
            for holder in (meta, *meta.get("artists", ())):
                holder.pop(part, None)
    return doc


def _item(w: Work, created: str) -> dict[str, Any]:
    item: dict[str, Any] = {"id": str(uuid.uuid5(uuid.NAMESPACE_URL, w.source)), "title": w.title[:200] or "Untitled",
                            "source": w.source, "duration": DURATION.get(w.kind, DURATION[""]), "license": "open"}
    if w.chain and w.contract:
        contract = {"chain": w.chain, "chainId": CHAIN_ID[w.chain], "address": w.contract}
        if w.standard:
            contract["standard"] = w.standard
        if w.token_id:
            contract["tokenId"] = w.token_id
        item["provenance"] = {"type": "onChain", "contract": contract}
    item["inlineManifest"] = _manifest(w, item["id"], created)
    return item


def document(title: str, works: list[Work], now: datetime | None = None, summary: str = "") -> dict[str, Any]:
    if not works:
        raise VendorError("no work with a source the FF1 can load")
    created = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen, items = set(), []
    for w in works:
        if w.source not in seen:
            seen.add(w.source)
            items.append(_item(w, created))
    return _fit({"dpVersion": DP_VERSION, "id": str(uuid.uuid4()), "title": title[:200], "created": created,
                 **({"summary": summary} if summary else {}), "items": items})


def _summary(works: list[Work], addresses: set[str]) -> str:
    """The playlist in words: the collection's own description, or the biography of the artist at `addresses`."""
    if not addresses:
        return works[0].series_about if works else ""
    return next((a.bios[0].text for w in works for a in w.artists if a.bios and a.address in addresses), "")


def _variety(works: list[Work]) -> int:
    """How many different pieces, counting the mints of one series ("Drift #1", "Drift #2") as one."""
    return len({re.sub(r"\s*#\d+$", "", w.title).lower() for w in works})


def _artist(candidates: list[Candidate], limit: int, get: Fetch) -> tuple[list[Work], str, str, list[str]]:
    """The works of one artist, who may have an address on several platforms: works, the ref, the name, what failed.

    The addresses take turns, so one platform does not crowd out the other. The resolver's list (the same artist
    across platforms, when Raster knows them) is used instead when it has more different pieces.
    """
    address = next((a for c in candidates if c.vendor != "resolver" and (a := c.extra.get("address"))), "")

    def wider() -> tuple[str, str, list[Work]]:
        resolver = VENDORS["resolver"](get)
        for artist in resolver.artists(address)[:1]:
            return artist.ref, artist.title, resolver.works(artist, limit)
        return "", "", []

    tasks: dict[Any, Any] = {(c.vendor, c.id): lambda c=c: VENDORS[c.vendor](get).works(c, limit) for c in candidates}
    if address:
        tasks["resolver", ""] = wider
    answers, failed = _ask(tasks)
    ref, name, more = answers.pop(("resolver", ""), ("", "", [])) if address else ("", "", [])
    works = [w for turn in zip_longest(*answers.values()) for w in turn if w is not None][:limit]
    if _variety(more) > _variety(works):
        return more, ref, name, failed
    if not works and failed:
        raise VendorError("; ".join(failed))
    used = [c.ref for c in candidates if answers.get((c.vendor, c.id))]
    return works, " + ".join(used), "", failed


def _checked(limit: int) -> int:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_ITEMS:
        raise ValueError(f"limit is 1 to {MAX_ITEMS}")
    return limit


def build(candidate: Candidate, limit: int = DEFAULT_ITEMS, key: Key | None = None, get: Fetch = fetch,
          others: tuple[Candidate, ...] = ()) -> Playlist:
    """The playlist of a candidate. `others`: the same artist's other addresses."""
    _checked(limit)
    skipped: list[str] = []
    if candidate.vendor == "feed":
        doc = _one("feed", lambda: get(candidate.url))
        if not isinstance(doc, dict) or not doc.get("items") or not doc.get("signatures"):
            raise VendorError("feed: that playlist is gone, empty or unsigned")
        return Playlist(str(doc.get("title") or candidate.title), candidate.ref, len(doc["items"]), url=candidate.url)
    if candidate.kind == "artist":
        works, source, name, skipped = _artist([candidate, *others], limit, get)
        by = candidate.artist or candidate.title or name or (works[0].artist if works else "")
        title = f"Works by {by}" if by else "Playlist"
        summary = _summary(works, {candidate.id, *(c.id for c in others)})
    else:
        works = _one(candidate.vendor, lambda: VENDORS[candidate.vendor](get).works(candidate, limit))
        source, title = candidate.ref, candidate.title or "Playlist"
        if candidate.artist and candidate.artist.lower() not in title.lower():
            title = f"{title} by {candidate.artist}"
        summary = _summary(works, set())
    doc = document(title, works, summary=summary)
    signed_by = ""
    if key is not None:
        doc["curators"] = [{"name": "ff1-playlist", "key": key.did}]
        doc = key.sign(doc, "curator")
        signed_by = key.did
    return Playlist(title, source, len(doc["items"]), document=doc, signed_by=signed_by, skipped=tuple(skipped))


def _one(vendor: str, task: Any) -> Any:
    """One thing asked, within the time a stage has."""
    answers, failed = _ask({(vendor,): task})
    if failed:
        raise VendorError(failed[0])
    return answers[vendor,]


def candidates(known: Known) -> list[Candidate]:
    """What an entry of the list of names is built from, the best first."""
    out = []
    for c in map(parse_ref, known.refs):
        artist = known.name if known.kind == "artist" else "" if c.vendor == "feed" else known.by
        out.append(replace(c, title=known.name, artist=artist, extra={"address": c.id} if c.kind == "artist" else {}))
    return out


def build_known(known: Known, limit: int = DEFAULT_ITEMS, key: Key | None = None, get: Fetch = fetch) -> Playlist:
    """An entry of the list of names, without a search: an artist from all their addresses, anything else from the
    first ref that still answers."""
    first, *rest = candidates(known)
    if first.kind == "artist":
        return build(first, limit, key, get, others=tuple(rest))
    skipped: list[str] = []
    for c in (first, *rest):
        try:
            p = build(c, limit, key, get)
            return replace(p, skipped=(*skipped, *p.skipped))
        except VendorError as e:
            skipped.append(str(e))
    raise VendorError("; ".join(skipped))


def make(query: str, limit: int = DEFAULT_ITEMS, key: Key | None = None, get: Fetch = fetch,
         names: tuple[Known, ...] | None = None) -> Playlist:
    """What was asked for, as a playlist; `Unsure` when that is not one clear thing."""
    _checked(limit)
    heard: Match = match(query, names)
    skipped: list[str] = []
    if heard.known:
        try:
            p = build_known(heard.known, limit, key, get)
            return replace(p, matched=heard.known.name, via=heard.how)
        except VendorError as e:               # the list is older than the sources: search, by the right name
            skipped.append(str(e))
            query = heard.known.name
    found, failed = find(query, get=get, hurry=True)
    failed = [*skipped, *failed]
    if not found or (heard.close and _score(query, found[0])[0] < EXACT):
        raise Unsure(query, heard.close, found, failed)   # a loose hit is no better than the names it sounds like
    p = build(found[0], limit, key, get)
    return replace(p, matched=found[0].title, via="search", skipped=(*failed, *p.skipped))
