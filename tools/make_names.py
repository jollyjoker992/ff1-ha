"""Make src/ff1_playlist/names.json: the well-known artists and collections, each with the refs to build it from.

    python tools/make_names.py            # about a minute; then read the diff before committing it

Run by hand, never by the builder. It reads the builder's own sources and, only here, Feral File's public site API,
which says which wallet is whose. What goes in, in order of precedence:

1. every signed playlist of the feed's three channels (reading the feed is the slowest part of a search)
2. artists: of Art Blocks' curated and presents projects; Feral File's, by the addresses Feral File gives;
   objkt's best sellers of all time. A name is joined across them only between these three, never by an objkt alias
   alone: dozens of accounts there carry a famous artist's name. A Feral File artist with none of these is played
   by their solo exhibition there, and so is one with next to nothing on objkt.
3. Art Blocks' curated and presents projects, and objkt's collections that sold most

An objkt account that objkt has flagged is left out. `ALIASES` holds what people say or a recogniser writes.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from ff1_playlist import vendors as V  # noqa: E402
from ff1_playlist.names import squash  # noqa: E402
from ff1_playlist.parallel import gather  # noqa: E402

OUT = ROOT / "src/ff1_playlist/names.json"
AB_KINDS = ("curated", "presents", "artblocksxpace", "explorations", "artblocksxbrightmoments")
ALSO = {squash(n) for n in ("XCOPY",)}               # known well beyond Art Blocks, by a project of another kind there
FEW = 5                                               # with fewer works on objkt, a solo exhibition says more
NOT_ARTISTS = {squash(n) for n in ("test_eth_artist", "HP", "Feral File", "Feral File Publisher", "Casa Batlló_tez", "objkt",
                                   "Wedgwood", "Culture3", "DOGAMÍ")}
ALIASES = {
    "Chromie Squiggle": ["squiggle", "squiggles", "chromie squiggles", "chromy squiggle", "chrome squiggle"],
    "Snowfro": ["snow fro", "erick calderon", "eric calderon"],
    "Fidenza": ["fidenzas", "fidensa", "credenza"],
    "Ringers": ["ringer"],
    "0xDEAFBEEF": ["deafbeef", "deaf beef", "dead beef"],
    "Casey REAS": ["reas", "casey rias", "casey reese"],
    "p1xelfool": ["pixelfool", "pixel fool"],
    "ge1doot": ["geidoot"],
    "LoVid": ["lo vid", "love it"],
    "mpkoz": ["mp koz", "michael kozlowski"],
    "ippsketch": ["ipp sketch", "ip sketch"],
    "Iskra Velitchkova": ["iskra"],
    "XCOPY": ["ex copy", "x coffee"],
    "Refik Anadol": ["rafik anadol", "refik"],
    "zancan": ["zan can", "zankan", "michael zancan"],
    "SHL0MS": ["shloms", "shlomes"],
    "Matt DesLauriers": ["matt de lauriers", "matt des lauriers"],
    "Unsupervised": ["un supervised"],
    "+GRAPH": ["plus graph"],
    "–GRAPH": ["minus graph"],
}


def everything(tasks: dict) -> dict:
    out = gather(tasks, timeout=60)
    for key, value in out.items():
        if isinstance(value, Exception):
            raise SystemExit(f"{key}: {value!r}; nothing written")
    return out


def feral_file(path: str) -> dict:
    with urllib.request.urlopen(urllib.request.Request("https://feralfile.com/api/" + path,
                                                       headers={"User-Agent": V.USER_AGENT}), timeout=30) as r:
        return json.load(r)


def feral_file_artists() -> list[dict]:
    path = "series?limit=100&sortBy=createdAt&sortOrder=DESC&includeArtist=true&offset="
    first = feral_file(path + "0")
    rest = everything({o: lambda o=o: feral_file(f"{path}{o}") for o in range(100, first["paging"]["total"], 100)})
    found = {a["ID"]: a for page in (first, *rest.values()) for s in page["result"] if (a := s.get("artistAlumni"))}
    return list(found.values())


def graphql(url: str, query: str, **variables) -> dict:
    return V._graphql(V.fetch, url, query, variables)


def aliases_of(title: str) -> list[str]:
    """"流れのパターン / Patterns of Flow" is asked for by either half; "Paul Prudence - TERRA NULLIUS" by its title."""
    halves = re.split(r"\s+/\s+", title) if " / " in title else re.split(r"\s+[-–|]\s+", title)[1:]
    return [h.strip() for h in halves if len(squash(h)) >= 5]


def main() -> None:
    got = everything({
        **{("feed", slug): lambda slug=slug: V.Feed().playlists(slug) for slug in V.FEED_CHANNELS},
        "ab": lambda: graphql(V.ARTBLOCKS, """{projects_metadata(where:{chain_id:{_eq:1},invocations:{_gt:"0"}},
            order_by:{invocations:desc},limit:5000){id name artist_name artist_address vertical_name}}""")["projects_metadata"],
        "ff": feral_file_artists,
        "shows": lambda: feral_file("exhibitions?limit=100")["result"],
        "sellers": lambda: graphql(V.OBJKT, """{sales_stat(where:{type:{_eq:"artist"},interval_days:{_eq:3650},
            subject:{alias:{_is_null:false},flag:{_eq:"none"}}},order_by:{volume:desc},limit:300)
            {volume subject{alias address}}}""")["sales_stat"],
        "fa": lambda: graphql(V.OBJKT, """{fa(where:{items:{_gte:5,_lt:5000},creator:{flag:{_eq:"none"}}},
            order_by:{volume_total:desc_nulls_last},limit:150){contract name items creator{alias}}}""")["fa"],
    })
    entries: list[dict] = []
    seen: dict[str, dict] = {}

    def add(name: str, kind: str, refs: list[str], by: str = "", aliases: list[str] = ()) -> None:
        name, key = " ".join(name.split()), squash(name)
        if len(key) < 2 or not refs:
            return
        if key in seen:                       # the same project on Art Blocks backs up its feed playlist
            if by and seen[key].get("by") == "Art Blocks":
                seen[key]["refs"] += refs
                seen[key]["by"] = by
            return
        entry = {"name": name, "kind": kind, **({"by": by} if by else {}), "refs": refs,
                 "aliases": [*aliases, *ALIASES.get(name, [])]}
        seen[key] = entry
        entries.append(entry)

    for slug, publisher in V.FEED_CHANNELS.items():
        for c in got["feed", slug]:
            add(c.title, "playlist", [c.ref], publisher, aliases_of(c.title))

    artists: dict[str, tuple[str, list[str]]] = {}

    def artist(name: str, ref: str) -> None:
        if squash(name) not in NOT_ARTISTS:
            refs = artists.setdefault(squash(name), (name.strip(), []))[1]
            if ref not in refs:
                refs.append(ref)

    projects = [p for p in got["ab"] if p["vertical_name"] in AB_KINDS]
    chosen = ({squash(p["artist_name"] or "") for p in projects} | ALSO) - {""}
    for p in got["ab"]:                       # all the addresses of a chosen artist, whatever the kind of project
        if squash(p["artist_name"] or "") in chosen and re.fullmatch(r"0x[0-9a-f]{40}", (p["artist_address"] or "").lower()):
            artist(p["artist_name"], f"artblocks:artist:{p['artist_address'].lower()}")
    tezos = {a["addresses"]["tezos"]: a["alias"] for a in got["ff"] if (a.get("addresses") or {}).get("tezos")}
    holders = graphql(V.OBJKT, "query($a:[String!]){holder(where:{address:{_in:$a},created_tokens:{}})"
                      "{address created_tokens(where:{token:{supply:{_gt:\"0\"}}},limit:40){token{artifact_uri}}}}",
                      a=list(tezos))["holder"]                       # those who made something objkt can show
    for h in sorted(holders, key=lambda h: h["address"]):
        artist(tezos[h["address"]], f"objkt:artist:{h['address']}")
    little = {f"objkt:artist:{h['address']}" for h in holders
              if len({t["token"]["artifact_uri"] for t in h["created_tokens"]}) < FEW}
    sellers: set[str] = set()
    for s in got["sellers"]:                  # the best seller of a name is the one; a second is somebody else
        name, address = s["subject"]["alias"], s["subject"]["address"]
        refs = artists.get(squash(name), ("", []))[1]
        if squash(name) not in sellers and V.ADDRESS.match(address) and not any(r.startswith("objkt:") for r in refs):
            artist(name, f"objkt:artist:{address}")
        sellers.add(squash(name))
    shows = {squash(c.title): c.ref for c in got["feed", "feral-file-2cf655bd"]}
    for x in got["shows"]:
        people = x.get("artistsAlumni") or []
        if x.get("type") == "solo" and len(people) == 1 and squash(x["title"]) in shows \
                and all(r.startswith("feed:") or r in little for r in artists.get(squash(people[0]["alias"]), ("", []))[1]):
            artist(people[0]["alias"], shows[squash(x["title"])])
    for _, refs in artists.values():          # the exhibition is tried first
        refs.sort(key=lambda r: not r.startswith("feed:"))
    for name, refs in artists.values():
        add(name, "artist", refs)

    for p in projects:
        add(p["name"], "collection", [f"artblocks:collection:{p['id']}"], (p["artist_name"] or "").strip())
    for f in got["fa"]:
        if len(squash(f["name"] or "")) >= 4 and f["contract"].startswith("KT1"):
            add(f["name"], "collection", [f"objkt:collection:{f['contract']}"], ((f["creator"] or {}).get("alias") or "").strip())

    taken = set(seen)
    for e in entries:                         # an alias never hides a name, and belongs to one entry
        e["aliases"] = [a for a in dict.fromkeys(e["aliases"]) if squash(a) not in taken and not taken.add(squash(a))]
        if not e["aliases"]:
            del e["aliases"]
    OUT.write_text("[\n" + ",\n".join(json.dumps(e, ensure_ascii=False) for e in entries) + "\n]\n", encoding="utf-8")
    kinds = [e["kind"] for e in entries]
    print({k: kinds.count(k) for k in dict.fromkeys(kinds)}, OUT.stat().st_size, "bytes")


if __name__ == "__main__":
    main()
