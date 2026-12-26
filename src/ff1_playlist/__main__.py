"""Build a playlist for an FF1 from public art sources. Output is JSON.

    python -m ff1_playlist build "<what was heard>" [--limit N] [--out FILE]
        the quickest way to one playlist: the list of well-known names (forgives a misheard one), then the sources, all
        at once: {"request": ...} is what the FF1's displayPlaylist takes. When it is not sure it builds nothing and
        answers {"error", "names", "candidates"}: say one of `names` again, or build a candidate by its ref
    python -m ff1_playlist match "<what was heard>"
        that name in the list, or the closest ones; no network
    python -m ff1_playlist names [--kind artist|collection|playlist]
        the list itself
    python -m ff1_playlist find "<artist, collection, link or wallet address>" [--vendor NAME ...]
        what the sources know, best first: each with a `ref` to build from
    python -m ff1_playlist build --ref vendor:kind:id [--limit N] [--out FILE]
        one candidate of `find`, by its ref
    python -m ff1_playlist about "<artist, collection or playlist, or a ref>" [--work "<title>"]
        what the sources say of it: descriptions and biographies, each with who wrote it. --work: one work it holds
    python -m ff1_playlist key
        this installation's signing identity (did:key); made on first use
    python -m ff1_playlist verify FILE
        the signatures of a DP-1 playlist

The signing key is the file named by FF1_PLAYLIST_KEY (default ~/.config/ff1-playlist/key): base64 PKCS#8 DER,
as ff-cli keeps its own. `--unsigned` builds without it. Nothing here talks to an FF1.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import os
import sys
from pathlib import Path

from .about import About, about
from .builder import DEFAULT_ITEMS, MAX_ITEMS, Unsure, build, find, make, parse_ref
from .names import Known, known, match
from .signing import Key, SigningError, verify
from .vendors import VENDORS, Artist, Candidate, Text, VendorError


def key_path() -> Path:
    return Path(os.environ.get("FF1_PLAYLIST_KEY") or Path.home() / ".config/ff1-playlist/key")


def _name(k: Known) -> dict:
    return {"name": k.name, "kind": k.kind, **({"by": k.by} if k.by else {})}


def _candidate(c: Candidate) -> dict:
    return {"ref": c.ref, "vendor": c.vendor, "kind": c.kind, "title": c.title, "artist": c.artist, "works": c.size}


def _text(t: Text) -> dict:
    return {"text": t.text, "source": t.source, **({"url": t.url} if t.url else {})}


def _artist(a: Artist) -> dict:
    return {"name": a.name, **({"website": a.website} if a.website else {}),
            **({"bios": [_text(b) for b in a.bios]} if a.bios else {})}


def _unsure(e: Unsure) -> dict:
    return {"error": str(e), "heard": e.heard, "names": [_name(k) for k in e.names],
            "candidates": [_candidate(c) for c in e.found[:8]], "failed": e.failed}


def _about(a: About, asked: str) -> dict:
    out = {"title": a.title, "kind": a.kind, **({"by": a.by} if a.by else {}), "refs": a.refs,
           "texts": [_text(t) for t in a.texts], "artists": [_artist(x) for x in a.artists]}
    if a.work:
        out["work"] = {"title": a.work.title, "description": a.work.description,
                       "artists": [_artist(x) for x in a.work.artists]}
    elif asked:
        out["error"] = "no one work of that title among those read"
    return {**out, "works": a.names[:60], "failed": a.failed}


def run(args: argparse.Namespace) -> dict:
    if args.cmd == "key":
        return {"did": Key.at(key_path()).did, "file": str(key_path())}
    if args.cmd == "verify":
        return {"signatures": verify(json.loads(Path(args.file).read_text()))}
    if args.cmd == "names":
        return {"names": [_name(k) for k in known() if args.kind in (None, k.kind)]}
    if args.cmd == "match":
        m = match(args.query)
        return {"match": {**_name(m.known), "refs": m.known.refs} if m.known else None, "how": m.how,
                "names": [_name(k) for k in m.close]}
    if args.cmd == "about":
        try:
            return _about(about(args.query, args.work), args.work)
        except Unsure as e:
            return _unsure(e)
    if args.cmd == "find":
        found, failed = find(args.query, args.vendor)
        return {"candidates": [_candidate(c) for c in found[:20]], "failed": failed}
    if not args.ref and not args.query:
        raise ValueError("build needs a query or --ref")
    failed: list[str] = []
    key = None if args.unsigned else Key.at(key_path())
    if args.ref:
        playlist = build(parse_ref(args.ref), args.limit, key)
    elif args.vendor:                         # only these sources: the list of names is not one of them
        found, failed = find(args.query, args.vendor, hurry=True)
        if not found:
            return {"error": "nothing found", "failed": failed}
        playlist = build(found[0], args.limit, key)
    else:
        try:
            playlist = make(args.query, args.limit, key)
        except Unsure as e:
            return _unsure(e)
    out = {"title": playlist.title, **({"matched": playlist.matched, "via": playlist.via} if playlist.via else {}),
           "from": playlist.source, "works": playlist.works, "signed_by": playlist.signed_by,
           "failed": [*failed, *playlist.skipped], "request": playlist.request()}
    if args.out:
        Path(args.out).write_text(json.dumps(playlist.request(), ensure_ascii=False))
        out["request"] = {"file": args.out}
    return out


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="ff1-playlist", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("find")
    f.add_argument("query")
    b = sub.add_parser("build")
    b.add_argument("query", nargs="?")
    b.add_argument("--ref")
    b.add_argument("--limit", type=int, default=DEFAULT_ITEMS, help=f"works to include, up to {MAX_ITEMS}")
    b.add_argument("--out")
    b.add_argument("--unsigned", action="store_true")
    a = sub.add_parser("about")
    a.add_argument("query")
    a.add_argument("--work", default="")
    sub.add_parser("match").add_argument("query")
    sub.add_parser("names").add_argument("--kind", choices=["artist", "collection", "playlist"])
    for s in (f, b):
        s.add_argument("--vendor", action="append", choices=list(VENDORS))
    sub.add_parser("key")
    sub.add_parser("verify").add_argument("file")
    args = p.parse_args(argv)
    try:
        print(json.dumps(run(args), indent=1, ensure_ascii=False, default=dataclasses.asdict))
    except (VendorError, SigningError, ValueError, OSError) as e:
        print(json.dumps({"error": f"{type(e).__name__}: {e}"}))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
