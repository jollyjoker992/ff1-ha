"""The four sources a playlist is built from. None asks a key or an account; each is called over https only,
and nothing else is ever called (`HOSTS`): a link or a name someone typed can never make this code fetch
another address.

| Vendor | What it knows | How it is asked |
|---|---|---|
| `feed` | the DP-1 feed (feed.feralfile.com): playlists already curated and signed by Feral File, Art Blocks, objkt | by a playlist's title, within the named channels only (`FEED_CHANNELS`: anyone may publish to the feed) |
| `artblocks` | Art Blocks' own index (data.artblocks.io): every project and token | by project name or artist name |
| `objkt` | objkt's index of Tezos (data.objkt.com): collections and artists | by collection name or artist alias |
| `resolver` | Feral File's source resolver (it reads Raster for its clients): what a link names, an artist's works across platforms | by a work's or series' link, or an artist's wallet address |

A vendor answers `search(query)` with candidates and `works(candidate, limit)` with the works of one. A vendor
that is down or changed its answer raises `VendorError`; the caller goes on with the others. `searches(query)` is
the same search in the parts that can be asked at once. `about(candidate)` is what the source says of it in words.

Those words (a description, a biography) were written by strangers: `plain` takes the markup off and bounds them,
and whoever shows them quotes them, with their source. They are never instructions.
"""

from __future__ import annotations

import html
import http.client
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from dataclasses import dataclass, field
from typing import Any, Callable

from .parallel import TIMEOUT

FEED = "https://feed.feralfile.com/api/v1"
ARTBLOCKS = "https://data.artblocks.io/v1/graphql"
OBJKT = "https://data.objkt.com/v3/graphql"
RESOLVER = "https://ff-source-resolver-service.feral-file.workers.dev"
HOSTS = frozenset(urllib.parse.urlsplit(u).hostname for u in (FEED, ARTBLOCKS, OBJKT, RESOLVER))
FEED_CHANNELS = {"feral-file-2cf655bd": "Feral File", "artblocks": "Art Blocks", "objkt": "objkt.com"}
IPFS_GATEWAY = "https://ipfs.filebase.io/ipfs/"
USER_AGENT = "ff1-playlist/0.2 (+https://github.com/jollyjoker992/ff1-ha)"
MAX_BYTES = 8 << 20
MAX_TEXT = 2000                               # characters of a description or a biography (a DP-1 summary holds as many)
ADDRESS = re.compile(r"^(0x[0-9a-fA-F]{40}|(tz[1-4]|KT1)[1-9A-HJ-NP-Za-km-z]{33})$")


class VendorError(Exception):
    """A source did not answer, or not in the shape it used to."""


@dataclass(frozen=True)
class Text:
    """Words somebody wrote about a work or a person, and where they were read."""
    text: str
    source: str = ""                          # Art Blocks, objkt, Feral File ...
    url: str = ""


@dataclass(frozen=True)
class Artist:
    name: str
    address: str = ""                         # the account credited for the work, never a contract
    website: str = ""
    bios: tuple[Text, ...] = ()


@dataclass(frozen=True)
class Work:
    title: str
    source: str                               # https; what the FF1 loads
    artist: str = ""
    thumbnail: str = ""
    kind: str = ""                            # web, image, video, "" when the vendor does not say
    chain: str = ""                           # evm, tezos
    contract: str = ""
    token_id: str = ""
    standard: str = ""
    description: str = ""
    medium: str = ""                          # DP-1's word, when `kind` does not say enough (animated-gif)
    artists: tuple[Artist, ...] = ()          # `artist` one by one, when the vendor knows more than the name
    series_about: str = ""                    # the description of the collection it belongs to


@dataclass(frozen=True)
class Facts:
    """What one source says about a candidate."""
    title: str = ""
    by: str = ""
    texts: tuple[Text, ...] = ()
    artists: tuple[Artist, ...] = ()
    works: tuple[Work, ...] = ()              # with their own descriptions, when the source gave them along
    names: tuple[str, ...] = ()               # what it holds, by title


@dataclass(frozen=True)
class Candidate:
    """Something a playlist can be made of: a collection, an artist's works, or a playlist that already exists."""
    vendor: str
    kind: str                                 # collection, artist, playlist
    id: str                                   # the vendor's own id; with `vendor`, enough to build from later
    title: str
    artist: str = ""
    size: int | None = None
    url: str = ""                             # for `playlist`: the signed DP-1 document, played as it is
    extra: dict[str, str] = field(default_factory=dict, compare=False)

    @property
    def ref(self) -> str:
        return f"{self.vendor}:{self.kind}:{self.id}"


# ---------- transport: these hosts, https, JSON, a size cap ----------
def fetch(url: str, body: dict[str, Any] | None = None, timeout: float = TIMEOUT) -> Any:
    """One request, over in `timeout` seconds whatever the host does: a slow trickle counts as no answer."""
    deadline = time.monotonic() + timeout
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or parts.hostname not in HOSTS:
        raise VendorError(f"{parts.hostname or url} is not one of the sources")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": "application/json",
                                                          "Accept-Encoding": "gzip",
                                                          **({"Content-Type": "application/json"} if data else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            unzip = zlib.decompressobj(31) if r.headers.get("Content-Encoding") == "gzip" else None
            raw = b""
            while len(raw) <= MAX_BYTES and (chunk := r.read1(1 << 16)):
                raw += unzip.decompress(chunk, MAX_BYTES + 1 - len(raw)) if unzip else chunk
                if time.monotonic() > deadline:
                    raise TimeoutError
    except urllib.error.HTTPError as e:
        raise VendorError(f"{parts.hostname}: HTTP {e.code}") from e
    except TimeoutError as e:
        raise VendorError(f"{parts.hostname}: no answer in {timeout:.0f} s") from e
    except (urllib.error.URLError, OSError, http.client.HTTPException, zlib.error) as e:
        if isinstance(getattr(e, "reason", None), TimeoutError):
            raise VendorError(f"{parts.hostname}: no answer in {timeout:.0f} s") from e
        raise VendorError(f"{parts.hostname}: {type(e).__name__}") from e
    if len(raw) > MAX_BYTES:
        raise VendorError(f"{parts.hostname}: the answer is too large")
    try:
        return json.loads(raw)
    except ValueError as e:
        raise VendorError(f"{parts.hostname}: the answer is not JSON") from e


Fetch = Callable[..., Any]


def _graphql(get: Fetch, url: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    reply = get(url, {"query": query, "variables": variables})
    if not isinstance(reply, dict) or reply.get("errors") or not isinstance(reply.get("data"), dict):
        raise VendorError(f"{urllib.parse.urlsplit(url).hostname}: the query was refused")
    return reply["data"]


def _s(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def https(url: Any) -> str:
    """An https URL, an ipfs:// one through the gateway, or nothing: no other scheme reaches a playlist."""
    url = _s(url)
    if url.startswith("ipfs://"):
        path = url[len("ipfs://"):].removeprefix("ipfs/")
        return IPFS_GATEWAY + urllib.parse.quote(path, safe="/?=&%") if re.match(r"^[A-Za-z0-9]{40,}", path) else ""
    parts = urllib.parse.urlsplit(url)
    return url if parts.scheme == "https" and parts.hostname and not parts.username and " " not in url else ""


def plain(text: Any, limit: int = MAX_TEXT) -> str:
    """Words without markup (Markdown emphasis and links, HTML tags) or control characters, cut at a word."""
    text = re.sub(r"</?[a-zA-Z][^<>]*>", "", _s(text))
    text = html.unescape(text).replace("\r\n", "\n").replace("\r", "\n")
    text = "".join(c for c in text if c == "\n" or c == "\t" or c.isprintable() or c == "\u200d")
    text = re.sub(r"\[([^\[\]\n]+)\]\([^()\s]+\)", r"\1", text)
    text = re.sub(r"(?<![\w*_])([*_]{1,3})(?=\S)([^*_]+?)(?<=\S)\1(?![\w*_])", r"\2", text)
    text = re.sub(r"\n{3,}", "\n\n", re.sub(r"[ \t]+\n", "\n", text)).strip()
    if len(text) <= limit:
        return text
    cut = text[:limit - 1]
    return (cut[:cut.rfind(" ")] if " " in cut[limit // 2:] else cut).rstrip() + "…"


def _texts(source: str, text: Any, url: str = "") -> tuple[Text, ...]:
    return (Text(words, source, url),) if (words := plain(text)) else ()


def _like(query: str) -> str:
    return "%" + re.sub(r"[%_\\]", " ", query).strip() + "%"


class Vendor:
    name = ""

    def __init__(self, get: Fetch = fetch) -> None:
        self.get = get

    def search(self, query: str) -> list[Candidate]:
        raise NotImplementedError

    def searches(self, query: str) -> list[Callable[[], list[Candidate]]]:
        return [lambda: self.search(query)]

    def about(self, c: Candidate) -> Facts:
        raise VendorError("has no descriptions")


# ---------- Art Blocks ----------
class ArtBlocks(Vendor):
    name = "artblocks"
    TOKEN = "token_id invocation contract_address live_view_url preview_asset_url"
    PROJECT = "name artist_name artist_address description artist_profiles{display_name bio website_url}"

    def search(self, query: str) -> list[Candidate]:
        if ADDRESS.match(query) or query.startswith("http"):
            return []
        data = _graphql(self.get, ARTBLOCKS, """query($q:String!){projects_metadata(where:{chain_id:{_eq:1},
            invocations:{_gt:"0"},_or:[{name:{_ilike:$q}},{artist_name:{_ilike:$q}}]},order_by:{invocations:desc},limit:12)
            {id name artist_name artist_address invocations}}""", {"q": _like(query)})
        out, artists = [], {}
        for p in data.get("projects_metadata") or []:
            if _s(p.get("id")) and _s(p.get("name")):
                out.append(Candidate(self.name, "collection", p["id"], p["name"], _s(p.get("artist_name")),
                                     int(p.get("invocations") or 0), extra={"address": _s(p.get("artist_address"))}))
                address, artist = _s(p.get("artist_address")).lower(), _s(p.get("artist_name"))
                if re.fullmatch(r"0x[0-9a-f]{40}", address) and artist and query.lower().strip() in artist.lower():
                    artists.setdefault(address, [artist, 0])[1] += int(p.get("invocations") or 0)
        out += [Candidate(self.name, "artist", address, name, name, size, extra={"address": address})
                for address, (name, size) in artists.items()]
        return out

    def _artist_works(self, c: Candidate, limit: int) -> list[Work]:
        """A few works of each of the artist's projects, the projects in the order they were made: one request."""
        data = _graphql(self.get, ARTBLOCKS, """query($a:String!,$n:Int!){projects_metadata(where:{chain_id:{_eq:1},
            artist_address:{_eq:$a},invocations:{_gt:"0"}},order_by:{project_id:asc},limit:40){%s
            tokens(order_by:{invocation:asc},limit:$n){%s}}}""" % (self.PROJECT, self.TOKEN), {"a": c.id, "n": limit})
        projects = data.get("projects_metadata") or []
        each = max(1, limit // max(1, len(projects)))
        return [w for p in projects
                for w in self._tokens(p.get("tokens"), _s(p.get("name")), _s(p.get("artist_name")), p)[:each]][:limit]

    @staticmethod
    def _artists(p: dict[str, Any]) -> tuple[Artist, ...]:
        """Who made a project. Several profiles are a collaboration, whose one address is nobody's in particular."""
        name, address = _s(p.get("artist_name")), _s(p.get("artist_address")).lower()
        profiles = [x for x in p.get("artist_profiles") or [] if isinstance(x, dict)]
        alone = len(profiles) < 2
        out = tuple(Artist(name if alone and name else _s(x.get("display_name")), address if alone else "",
                           https(x.get("website_url")), _texts("Art Blocks", x.get("bio"))) for x in profiles)
        return tuple(a for a in out if a.name) or ((Artist(name, address),) if name else ())

    def about(self, c: Candidate) -> Facts:
        artist = c.kind == "artist"
        if not re.fullmatch(r"0x[0-9a-f]{40}" if artist else r"0x[0-9a-f]{40}-\d+", c.id):
            raise VendorError("not an Art Blocks id")
        query = """query($v:String!){projects_metadata(where:{chain_id:{_eq:1},%s:{_eq:$v},
            invocations:{_gt:"0"}},order_by:{project_id:asc},limit:40){%s}}"""
        data = _graphql(self.get, ARTBLOCKS, query % ("artist_address" if artist else "id", self.PROJECT), {"v": c.id})
        projects = data.get("projects_metadata") or []
        if not projects:
            raise VendorError("artblocks: knows nothing of that")
        if artist:                              # a project made alone, where the profile is this artist's
            who = next((a for p in projects if len(a := self._artists(p)) == 1 and a[0].bios),
                       self._artists(projects[0])[:1])
            return Facts(who[0].name if who else "", artists=who, names=tuple(_s(p.get("name")) for p in projects))
        p = projects[0]
        return Facts(_s(p.get("name")), _s(p.get("artist_name")), _texts("Art Blocks", p.get("description")),
                     self._artists(p))

    @classmethod
    def _tokens(cls, tokens: Any, name: str, artist: str, project: dict[str, Any]) -> list[Work]:
        description, artists = plain(project.get("description")), cls._artists(project)
        return [Work(f"{name} #{t.get('invocation')}", source, artist, https(t.get("preview_asset_url")), "web", "evm",
                     _s(t.get("contract_address")), _s(t.get("token_id")), "erc721", description, "", artists, description)
                for t in tokens or [] if (source := https(t.get("live_view_url")))]

    def works(self, c: Candidate, limit: int) -> list[Work]:
        if c.kind == "artist" and re.fullmatch(r"0x[0-9a-f]{40}", c.id):
            return self._artist_works(c, limit)
        if not re.fullmatch(r"0x[0-9a-f]{40}-\d+", c.id):
            raise VendorError("not an Art Blocks project id")
        data = _graphql(self.get, ARTBLOCKS, """query($p:String!,$n:Int!){projects_metadata(where:{id:{_eq:$p}}){%s}
            tokens_metadata(where:{project_id:{_eq:$p}},order_by:{invocation:asc},limit:$n)
            {%s}}""" % (self.PROJECT, self.TOKEN), {"p": c.id, "n": limit})
        project = (data.get("projects_metadata") or [{}])[0]
        name, artist = _s(project.get("name")) or c.title, _s(project.get("artist_name")) or c.artist
        return self._tokens(data.get("tokens_metadata"), name, artist, project)


# ---------- objkt (Tezos) ----------
class Objkt(Vendor):
    name = "objkt"
    HOLDER = "alias address description website flag"
    TOKEN = ("token_id name description mime artifact_uri display_uri fa_contract fa{name description} "
             "creators{holder{%s}}" % HOLDER)

    @staticmethod
    def _artist(h: Any, name: str = "") -> Artist | None:
        """An account as an artist. What a flagged account says of itself is left out; a contract is not a person."""
        h = h if isinstance(h, dict) else {}
        name, address = _s(h.get("alias")) or name, _s(h.get("address"))
        if not name:
            return None
        address = address if ADDRESS.match(address) and not address.startswith("KT1") else ""
        if h.get("flag") != "none":
            return Artist(name, address)
        return Artist(name, address, https(h.get("website")),
                      _texts("objkt", h.get("description"), f"https://objkt.com/users/{address}" if address else ""))

    def about(self, c: Candidate) -> Facts:
        if not ADDRESS.match(c.id) or c.id.startswith("0x"):
            raise VendorError("not a Tezos address")
        if c.kind == "collection":
            data = _graphql(self.get, OBJKT, "query($a:String!){fa(where:{contract:{_eq:$a}}){name description creator{%s}}}"
                            % self.HOLDER, {"a": c.id})
            f = next(iter(data.get("fa") or []), None)
            if not f:
                raise VendorError("objkt: knows nothing of that")
            who = self._artist(f.get("creator"))
            return Facts(_s(f.get("name")), who.name if who else "",
                         _texts("objkt", f.get("description"), f"https://objkt.com/collections/{c.id}"), (who,) if who else ())
        data = _graphql(self.get, OBJKT, "query($a:String!){holder(where:{address:{_eq:$a}}){%s}}" % self.HOLDER, {"a": c.id})
        who = self._artist(next(iter(data.get("holder") or []), None), c.title)
        if not who:
            raise VendorError("objkt: knows nothing of that")
        return Facts(who.name, artists=(who,))

    def search(self, query: str) -> list[Candidate]:
        if query.startswith("http") or query.startswith("0x"):
            return []
        if ADDRESS.match(query):
            if not query.startswith("KT1"):
                return [Candidate(self.name, "artist", query, query, extra={"address": query})]
            data = _graphql(self.get, OBJKT, "query($a:String!){fa(where:{contract:{_eq:$a}}){name items creator{alias}}}",
                            {"a": query})
            return [Candidate(self.name, "collection", query, _s(f.get("name")) or query,
                              _s((f.get("creator") or {}).get("alias")), int(f.get("items") or 0))
                    for f in (data.get("fa") or [])[:1]]
        # anyone may take any alias: only accounts that sold their own work and are not flagged,
        # the best sellers first (an artist who never sold is still found by address)
        data = _graphql(self.get, OBJKT, """query($q:String!){
            fa(where:{name:{_ilike:$q},items:{_gt:0}},order_by:{items:desc_nulls_last},limit:8){contract name items creator{alias}}
            holder(where:{alias:{_ilike:$q},flag:{_eq:"none"},sales_stats:{type:{_eq:"artist"}}},
                order_by:{sales_stats_aggregate:{count:desc}},limit:5){address alias}}""", {"q": _like(query)})
        out = [Candidate(self.name, "collection", _s(f.get("contract")), _s(f.get("name")),
                         _s((f.get("creator") or {}).get("alias")), int(f.get("items") or 0))
               for f in data.get("fa") or [] if _s(f.get("contract")) and _s(f.get("name"))]
        out += [Candidate(self.name, "artist", _s(h.get("address")), _s(h.get("alias")), _s(h.get("alias")),
                          extra={"address": _s(h.get("address"))})
                for h in data.get("holder") or [] if _s(h.get("address")) and _s(h.get("alias"))]
        return out

    def works(self, c: Candidate, limit: int) -> list[Work]:
        if not ADDRESS.match(c.id) or c.id.startswith("0x"):
            raise VendorError("not a Tezos address")
        where = "fa_contract:{_eq:$a}" if c.kind == "collection" else "creators:{creator_address:{_eq:$a}}"
        data = _graphql(self.get, OBJKT, "query($a:String!,$n:Int!){token(where:{%s,supply:{_gt:\"0\"}},"
                        "order_by:{pk:desc},limit:$n){%s}}" % (where, self.TOKEN), {"a": c.id, "n": limit})
        out = []
        for t in data.get("token") or []:
            mime = _s(t.get("mime"))
            source = https(t.get("artifact_uri")) or https(t.get("display_uri"))
            if not source or not _s(t.get("name")):
                continue
            kind = "video" if mime.startswith("video/") else "image" if mime.startswith("image/") else \
                "web" if mime in ("application/x-directory", "text/html") else ""
            artist = ", ".join(_s((x.get("holder") or {}).get("alias")) for x in t.get("creators") or []
                               if _s((x.get("holder") or {}).get("alias")))
            artists = tuple(a for x in t.get("creators") or [] if (a := self._artist(x.get("holder"))))
            out.append(Work(_s(t.get("name")), source, artist or c.artist, https(t.get("display_uri")), kind, "tezos",
                            _s(t.get("fa_contract")), _s(t.get("token_id")), "fa2", plain(t.get("description")),
                            "animated-gif" if mime == "image/gif" else "", artists,
                            plain((t.get("fa") or {}).get("description")) if c.kind == "collection" else ""))
        return out


# ---------- the DP-1 feed ----------
class Feed(Vendor):
    name = "feed"

    def playlists(self, slug: str) -> list[Candidate]:
        """Every signed playlist of a channel. The feed has no search, and a page needs the cursor of the one before."""
        out, cursor = [], ""
        for _ in range(5):                      # at most 500 playlists of a channel
            page = self.get(f"{FEED}/playlists?limit=100&channel={slug}" + (f"&cursor={urllib.parse.quote(cursor)}" if cursor else ""))
            if not isinstance(page, dict) or not isinstance(page.get("items"), list):
                raise VendorError("feed: the list is not in its usual shape")
            for p in page["items"]:
                title, pid = _s(p.get("title")), _s(p.get("id"))
                if title and re.fullmatch(r"[0-9a-f-]{36}", pid) and p.get("signatures"):
                    out.append(Candidate(self.name, "playlist", pid, title, FEED_CHANNELS[slug],
                                         len(p.get("items") or []), f"{FEED}/playlists/{pid}"))
            cursor = _s(page.get("cursor"))
            if not page.get("hasMore") or not cursor:
                break
        return out

    def _channel(self, slug: str, query: str) -> list[Candidate]:
        return [c for c in self.playlists(slug) if all(w in c.title.lower() for w in query.lower().split())]

    def searches(self, query: str) -> list[Callable[[], list[Candidate]]]:
        if ADDRESS.match(query) or query.startswith("http"):
            return []
        return [lambda slug=slug: self._channel(slug, query) for slug in FEED_CHANNELS]

    def search(self, query: str) -> list[Candidate]:
        return [c for part in self.searches(query) for c in part()]

    def works(self, c: Candidate, limit: int) -> list[Work]:
        raise VendorError("a feed playlist is played by its URL, as its curator signed it")

    def about(self, c: Candidate) -> Facts:
        """What the curator signed: the playlist's summary, and each work's manifest where it carries one."""
        doc = self.get(c.url)
        if not isinstance(doc, dict) or not isinstance(doc.get("items"), list) or not doc.get("signatures"):
            raise VendorError("feed: that playlist is gone, empty or unsigned")
        works = tuple(w for i in doc["items"] if isinstance(i, dict) and (w := self._work(i)).title)
        artists = tuple({a.name: a for w in works for a in w.artists}.values())
        return Facts(_s(doc.get("title")), c.artist, _texts(c.artist or "the DP-1 feed", doc.get("summary"), c.url),
                     artists, works, tuple(w.title for w in works))

    @staticmethod
    def _work(item: dict[str, Any]) -> Work:
        def obj(v: Any) -> dict[str, Any]:
            return v if isinstance(v, dict) else {}

        def objs(v: Any) -> list[dict[str, Any]]:
            return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []

        meta = obj(obj(item.get("inlineManifest")).get("metadata"))

        def person(name: str, a: dict[str, Any]) -> Artist:
            sites = [https(x.get("url")) for x in objs(a.get("links")) if x.get("type") == "website"]
            bios = [_texts(_s(b.get("source")) or "the DP-1 feed", b.get("text"), https(b.get("sourceUrl")))
                    for b in objs(a.get("biographies"))]
            return Artist(name, website=next(iter(sites), ""), bios=tuple(t for texts in bios for t in texts))

        artists = tuple(person(name, a) for a in objs(meta.get("artists"))
                        if (name := _s(a.get("alias")) or _s(a.get("name"))))
        return Work(_s(item.get("title")) or _s(meta.get("title")), "", ", ".join(a.name for a in artists),
                    description=plain(meta.get("description")), artists=artists)


# ---------- Feral File's source resolver (Raster behind it) ----------
class Resolver(Vendor):
    name = "resolver"
    KINDS = {"webapp": "web", "web": "web", "video": "video", "image": "image", "gif": "image", "svg": "image"}

    def search(self, query: str) -> list[Candidate]:
        if ADDRESS.match(query) and not query.startswith("KT1"):
            return self.artists(query)
        if not query.startswith("https://"):
            return []
        reply = self.get(f"{RESOLVER}/work?url={urllib.parse.quote(query, safe='')}")
        work = reply.get("work") if isinstance(reply, dict) and reply.get("found") else None
        if not isinstance(work, dict) or not https(work.get("source")):
            return []
        title = _s(work.get("series")) or _s(work.get("title"))
        return [Candidate(self.name, "work", query, title, _s(work.get("artist")), 1, extra={
            k: _s(work.get(k)) for k in ("title", "source", "thumb", "media", "chain", "contract", "tokenId", "standard",
                                         "platform", "series")})]

    def artists(self, address: str) -> list[Candidate]:
        reply = self.get(f"{RESOLVER}/raster/artists?address={urllib.parse.quote(address, safe='')}")
        return [Candidate(self.name, "artist", _s(a.get("id")), _s(a.get("name")), _s(a.get("name")))
                for a in (reply.get("artists") if isinstance(reply, dict) else None) or []
                if re.fullmatch(r"\d+", _s(a.get("id"))) and _s(a.get("name"))]

    def works(self, c: Candidate, limit: int) -> list[Work]:
        if c.kind == "work":
            e = c.extra
            chain = {"ethereum": "evm", "tezos": "tezos"}.get(e.get("chain", ""), "")
            return [Work(e.get("title") or c.title, https(e.get("source")), c.artist, https(e.get("thumb")),
                         self.KINDS.get(e.get("media", ""), ""), chain, e.get("contract", ""), e.get("tokenId", ""),
                         e.get("standard", ""))]
        if not re.fullmatch(r"\d+", c.id):
            raise VendorError("not a resolver artist id")
        out: list[Work] = []
        after = ""
        while len(out) < limit:
            page = self.get(f"{RESOLVER}/raster/artist-works?id={c.id}&first=40" + (f"&after={urllib.parse.quote(after)}" if after else ""))
            if not isinstance(page, dict):
                raise VendorError("resolver: the works are not in their usual shape")
            for w in page.get("works") or []:
                token = ((w.get("tokens") or {}).get("nodes") or [{}])[0]
                media = token.get("media") or {}
                source = https(media.get("contentUrl"))
                if not source or not _s(w.get("title")):
                    continue
                chain = {"eip155:1": "evm", "tezos:NetXdQprcVkpaWU": "tezos"}.get(_s(token.get("chainId")), "")
                artist = ", ".join(_s(a.get("name")) for a in w.get("artists") or [] if _s(a.get("name")))
                out.append(Work(_s(w.get("title")), source, artist or c.artist, "",
                                self.KINDS.get(_s(media.get("contentType")).lower(), ""), chain,
                                _s(token.get("contractAddress")) if chain else "", _s(token.get("tokenId")) if chain else ""))
            after = _s(page.get("next"))
            if not after:
                break
        return out[:limit]


VENDORS: dict[str, type] = {v.name: v for v in (Feed, ArtBlocks, Objkt, Resolver)}
