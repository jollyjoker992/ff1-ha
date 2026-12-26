"""The playlist builder against canned answers of the four sources (made-up works), and the signing contract
against a playlist the public DP-1 feed signed."""

import gzip
import io
import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "src")]

from ff1_playlist import about  # noqa: E402
from ff1_playlist import builder as B  # noqa: E402
from ff1_playlist import names as N  # noqa: E402
from ff1_playlist import parallel, signing  # noqa: E402
from ff1_playlist import vendors as V  # noqa: E402
from ff1_playlist.__main__ import main  # noqa: E402

ARTIST = "0x" + "ab" * 20
PROJECT = "0x" + "cd" * 20 + "-7"
FEED_ID = "11111111-2222-3333-4444-555555555555"
PROFILE = {"display_name": "Ada Example", "bio": "_b. 1987_\n\nAda [draws](https://x.example) with <b>code</b>.",
           "website_url": "https://ada.example"}
BIO = "b. 1987\n\nAda draws with code."
TZ, BANNED = "tz1" + "A" * 33, "tz1" + "D" * 33


def tokens(n: int) -> list[dict]:
    return [{"token_id": str(7000000 + i), "invocation": i, "contract_address": PROJECT[:42],
             "live_view_url": f"https://generator.artblocks.io/1/{PROJECT[:42]}/{7000000 + i}",
             "preview_asset_url": f"https://media-proxy.artblocks.io/1/{i}.png"} for i in range(n)]


class Sources:
    """A stand-in for `vendors.fetch`: answers as each source does, records what was asked, can be down."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down: set[str] = set()
        self.hangs: set[str] = set()
        self.raster_works = 5

    def __call__(self, url, body=None, timeout=30):
        host = urllib.parse.urlsplit(url).hostname
        self.calls.append(url)
        if host in self.hangs:
            time.sleep(5)
        if host in self.down:
            raise V.VendorError(f"{host}: down")
        if url.startswith(V.FEED + "/playlists?"):
            if "channel=artblocks" not in url:
                return {"items": [], "hasMore": False}
            return {"hasMore": False, "items": [
                {"id": FEED_ID, "title": "Drift", "items": [{}] * 8, "signatures": [{"alg": "ed25519"}]},
                {"id": "99999999-2222-3333-4444-555555555555", "title": "Drift unsigned", "items": [{}]}]}
        if url.startswith(V.FEED + "/playlists/"):
            shown = [{"title": f"Drift #{n}", "source": "https://x.example/1?sig=secret", "inlineManifest": {"metadata": {
                "description": f"Shown as number {n}.", "artists": [{"name": "Ada Example", "biographies": [
                    {"text": "Ada, by the gallery.", "source": "Gallery", "sourceUrl": "https://gallery.example/ada"}]}]}}}
                     for n in range(8)]
            return {"title": "Drift", "summary": "Eight drifts.", "items": shown, "signatures": [{"alg": "ed25519"}]}
        if host == "data.artblocks.io":
            q, v = body["query"], body["variables"]
            projects = [{"id": PROJECT, "name": "Drift", "artist_name": "Ada Example", "artist_address": ARTIST, "invocations": 300,
                         "description": "Lines that *drift*.", "artist_profiles": [PROFILE]}]
            if "tokens_metadata" in q:
                return {"data": {"projects_metadata": projects, "tokens_metadata": tokens(v["n"])}}
            if "$v" in q:
                return {"data": {"projects_metadata": projects if v["v"] in (ARTIST, PROJECT) else []}}
            if "artist_address:{_eq" in q.replace(" ", ""):
                return {"data": {"projects_metadata": [{**projects[0], "tokens": tokens(v["n"])}] if v["a"] == ARTIST else []}}
            term = v["q"].strip("%").lower()
            return {"data": {"projects_metadata": projects if term in "drift" or term in "ada example" else []}}
        if host == "data.objkt.com":
            q, v = body["query"], body["variables"]
            bo = {"alias": "Bo", "address": TZ, "description": "Bo paints tides.", "website": "javascript:1", "flag": "none"}
            if "holder(where:{address" in q:
                return {"data": {"holder": [bo if v["a"] == TZ else {**bo, "address": v["a"], "flag": "banned"}]}}
            if "{name description creator" in q:
                return {"data": {"fa": [{"name": "Tides", "description": "About tides.", "creator": bo}]}}
            if "token(" in q:
                return {"data": {"token": [
                    {"token_id": "1", "name": "Tide", "mime": "image/png", "artifact_uri": "ipfs://Qm" + "a" * 44,
                     "display_uri": "ipfs://Qm" + "b" * 44, "fa_contract": "KT1" + "A" * 33, "creators": [{"holder": bo}],
                     "description": "One tide.", "fa": {"name": "Tides", "description": "About tides."}},
                    {"token_id": "2", "name": "Script", "mime": "text/html", "artifact_uri": "javascript:alert(1)", "display_uri": ""},
                    {"token_id": "3", "name": "Plain", "mime": "video/mp4", "artifact_uri": "http://plain.example/v.mp4", "display_uri": ""}]}}
            if "contract:{_eq" in q:
                return {"data": {"fa": [{"name": "Tides", "items": 3, "creator": {"alias": "Bo"}}]}}
            term = v["q"].strip("%").lower()
            return {"data": {"fa": [{"contract": "KT1" + "A" * 33, "name": "Tides", "items": 3, "creator": {"alias": "Bo"}}]
                             if term in "tides" else [], "holder": []}}
        if url.startswith(V.RESOLVER + "/work"):
            return {"found": True, "work": {"title": "Drift #3", "artist": "Ada Example", "series": "Drift", "media": "web",
                                            "source": "https://generator.artblocks.io/1/x/7000003", "chain": "ethereum",
                                            "contract": PROJECT[:42], "tokenId": "7000003", "standard": "erc721"}}
        if url.startswith(V.RESOLVER + "/raster/artists"):
            return {"artists": [{"id": "42", "name": "Ada Example"}]}
        if url.startswith(V.RESOLVER + "/raster/artist-works"):
            return {"next": "", "works": [
                {"title": f"Piece {i}", "artists": [{"name": "Ada Example"}], "tokens": {"nodes": [
                    {"chainId": "eip155:1", "contractAddress": "0x" + "ef" * 20, "tokenId": str(i),
                     "media": {"contentUrl": f"https://media.example/{i}.mp4", "contentType": "video"}}]}}
                for i in range(self.raster_works)]}
        raise AssertionError("not a source: " + url)


class Finding(unittest.TestCase):
    def setUp(self):
        self.src = Sources()

    def test_a_signed_feed_playlist_wins_over_the_vendor_collection(self):
        found, failed = B.find("drift", get=self.src)
        self.assertEqual([(c.vendor, c.kind, c.title) for c in found], [("feed", "playlist", "Drift"), ("artblocks", "collection", "Drift")])
        self.assertEqual(failed, [])

    def test_an_unsigned_feed_playlist_and_other_channels_are_never_offered(self):
        found, _ = B.find("drift unsigned", get=self.src)
        self.assertEqual(found, [])
        asked = [u for u in self.src.calls if "/playlists?" in u]
        self.assertEqual({urllib.parse.parse_qs(urllib.parse.urlsplit(u).query)["channel"][0] for u in asked}, set(V.FEED_CHANNELS))

    def test_an_artist_name_gives_the_artist_before_one_collection_by_them(self):
        found, _ = B.find("ada example", get=self.src)
        self.assertEqual((found[0].vendor, found[0].kind, found[0].id), ("artblocks", "artist", ARTIST))

    def test_a_source_that_is_down_is_named_and_the_rest_still_answer(self):
        self.src.down = {"feed.feralfile.com", "data.objkt.com"}
        found, failed = B.find("drift", get=self.src)
        self.assertEqual([c.vendor for c in found], ["artblocks"])
        self.assertEqual(sorted(f.split(":")[0] for f in failed), ["feed", "objkt"])

    def test_a_link_to_one_work_finds_its_whole_series(self):
        found, _ = B.find("https://www.artblocks.io/collections/x/projects/y/7", get=self.src)
        self.assertEqual([(c.vendor, c.kind) for c in found], [("feed", "playlist"), ("artblocks", "collection"), ("resolver", "work")])

    def test_what_is_asked_is_bounded(self):
        for bad in ("", "a", "x" * 301):
            with self.assertRaises(ValueError):
                B.find(bad, get=self.src)
        with self.assertRaises(ValueError):
            B.find("drift", vendors=["raster"], get=self.src)


class Building(unittest.TestCase):
    def setUp(self):
        self.src = Sources()
        self.key = signing.Key.generate()

    def test_a_feed_playlist_is_played_by_its_url_untouched(self):
        p = B.build(B.find("drift", get=self.src)[0][0], key=self.key, get=self.src)
        self.assertEqual(p.request(), {"playlistUrl": f"{V.FEED}/playlists/{FEED_ID}"})
        self.assertEqual((p.works, p.signed_by), (8, ""))

    def test_a_collection_becomes_a_signed_dp1_playlist(self):
        c = [c for c in B.find("drift", get=self.src)[0] if c.vendor == "artblocks"][0]
        p = B.build(c, limit=4, key=self.key, get=self.src)
        doc = p.request()["dp1_call"]
        self.assertEqual((doc["dpVersion"], doc["title"], len(doc["items"])), ("1.2.0", "Drift by Ada Example", 4))
        item = doc["items"][0]
        self.assertEqual(item["title"], "Drift #0")
        self.assertEqual(item["provenance"], {"type": "onChain", "contract": {"chain": "evm", "chainId": "eip155:1", "address": PROJECT[:42],
                                                                              "standard": "erc721", "tokenId": "7000000"}})
        self.assertEqual(set(item), {"id", "title", "source", "duration", "license", "provenance", "inlineManifest"})
        self.assertEqual(doc["summary"], "Lines that drift.")
        manifest = item["inlineManifest"]
        self.assertEqual((manifest["refVersion"], manifest["created"], manifest["locale"]), ("1.2.0", doc["created"], "en"))
        self.assertEqual(manifest["metadata"], {
            "title": "Drift #0", "description": "Lines that drift.", "medium": {"type": "software"},
            "artists": [{"name": "Ada Example", "addresses": [ARTIST], "biographies": [{"text": BIO, "source": "Art Blocks"}],
                         "links": [{"type": "website", "url": "https://ada.example"}]}],
            "thumbnails": {"default": {"uri": "https://media-proxy.artblocks.io/1/0.png"}}})
        self.assertEqual([s["verdict"] for s in signing.verify(doc)], ["valid"])
        self.assertEqual((doc["signatures"][0]["role"], doc["curators"][0]["key"]), ("curator", self.key.did))

    def test_an_artist_by_name_uses_the_resolver_when_it_knows_more_pieces(self):
        artist = B.find("ada example", get=self.src)[0][0]
        self.src.raster_works = 9
        p = B.build(artist, limit=6, key=None, get=self.src)
        self.assertEqual((p.source, p.works, p.title), ("resolver:artist:42", 6, "Works by Ada Example"))
        self.assertEqual(p.document["items"][0]["duration"], B.DURATION["video"])
        self.src.raster_works = 1                                    # no more variety than the vendor's own: keep it
        self.assertEqual(B.build(artist, limit=6, get=self.src).source, f"artblocks:artist:{ARTIST}")
        self.src.down = {"ff-source-resolver-service.feral-file.workers.dev"}
        p = B.build(artist, limit=6, get=self.src)
        self.assertEqual((p.works, len(p.skipped)), (6, 1))

    def test_only_https_and_ipfs_sources_reach_a_playlist(self):
        p = B.build(B.find("tides", get=self.src)[0][0], get=self.src)
        self.assertEqual([i["title"] for i in p.document["items"]], ["Tide"])
        self.assertEqual(p.document["items"][0]["source"], V.IPFS_GATEWAY + "Qm" + "a" * 44)
        for bad in ("http://x.example/a", "javascript:alert(1)", "file:///etc/passwd", "https://user@x.example/a",
                    "ipfs://../../etc", "data:text/html,x", "", None, 5):
            self.assertEqual(V.https(bad), "", bad)

    def test_a_tezos_work_says_its_network_and_its_own_words(self):
        doc = B.build(B.find("tides", get=self.src)[0][0], get=self.src).document
        item, meta = doc["items"][0], doc["items"][0]["inlineManifest"]["metadata"]
        self.assertEqual(item["provenance"]["contract"]["chainId"], "tezos:NetXdQprcVkpaWU")
        self.assertEqual((doc["summary"], meta["description"]), ("About tides.", "One tide."))
        self.assertEqual(meta["artists"], [{"name": "Bo", "addresses": [TZ], "biographies": [
            {"text": "Bo paints tides.", "source": "objkt", "sourceUrl": f"https://objkt.com/users/{TZ}"}]}])

    def test_long_texts_never_make_a_playlist_too_large_to_send(self):
        who = (V.Artist("Ada", bios=(V.Text("ả" * 2000),)),)
        works = [V.Work(f"W{n}", f"https://x.example/{n}", "Ada", description="ả" * 700, artists=who) for n in range(100)]
        doc = B.document("Long", works)
        self.assertLess(len(json.dumps(doc)), 1 << 20)
        meta = doc["items"][99]["inlineManifest"]["metadata"]
        self.assertEqual((meta["artists"], len(meta["description"])), ([{"name": "Ada"}], 700))     # biographies go first

    def test_only_words_are_left_of_a_text(self):
        for text, want in (("a_b_c 2*3*4 <3", "a_b_c 2*3*4 <3"), ("**Bold** &amp; _it_", "Bold & it"), ("x\x00\x1b[2Jy", "x[2Jy"),
                           ("<script>x</script>", "x"), ("a\r\n\r\n\r\n\r\nb", "a\n\nb"), (None, ""), (5, "")):
            self.assertEqual(V.plain(text), want)
        cut = V.plain("word " * 1000)
        self.assertTrue(len(cut) <= V.MAX_TEXT and cut.endswith("word…"))

    def test_limits_and_refs(self):
        c = B.parse_ref(f"artblocks:collection:{PROJECT}")
        for bad in (0, 101, True, "5"):
            with self.assertRaises(ValueError):
                B.build(c, limit=bad, get=self.src)
        self.assertEqual(B.build(c, limit=100, get=self.src).works, 100)
        for bad in ("artblocks", "raster:artist:1", "feed:playlist:../x", "objkt:thing:KT1"):
            with self.assertRaises(ValueError):
                B.parse_ref(bad)
        with self.assertRaises(V.VendorError):
            B.build(B.parse_ref("artblocks:collection:not-an-id"), get=self.src)

    def test_nothing_but_the_four_sources_is_ever_fetched(self):
        for url in ("https://example.com/x", "http://feed.feralfile.com/api/v1/playlists", "https://169.254.169.254/",
                    "https://feed.feralfile.com.evil.example/", "file:///etc/passwd"):
            with self.assertRaises(V.VendorError):
                V.fetch(url)
        self.assertEqual(V.HOSTS, {"feed.feralfile.com", "data.artblocks.io", "data.objkt.com",
                                   "ff-source-resolver-service.feral-file.workers.dev"})


LIST = (N.Known("Drift", "playlist", "Art Blocks", (f"feed:playlist:{FEED_ID}", f"artblocks:collection:{PROJECT}")),
        N.Known("Ada Example", "artist", "", (f"artblocks:artist:{ARTIST}", "objkt:artist:tz1" + "A" * 33), ("eda example",)),
        N.Known("Ada Other", "artist", "", ("objkt:artist:tz1" + "B" * 33,)),
        N.Known("William Mapan", "artist", "", ("objkt:artist:tz1" + "C" * 33,)))


class Names(unittest.TestCase):
    def named(self, text, entries=None):
        m = N.match(text, entries)
        return (m.known.name if m.known else None, m.how)

    def test_a_name_said_well_or_badly_finds_its_entry(self):
        for heard, name, how in (("drift", "Drift", "exact"), ("ADA  exámple!", "Ada Example", "exact"),
                                 ("eda example", "Ada Example", "exact"), ("mapan", "William Mapan", "part"),
                                 ("ada exemple", "Ada Example", "sound"), ("play works by ada example", "Ada Example", "exact"),
                                 ("mở tranh của Ada Example", "Ada Example", "exact"), ("drift by art blocks", "Drift", "exact")):
            self.assertEqual(self.named(heard, LIST), (name, how), heard)

    def test_what_is_not_sure_is_not_guessed(self):
        for heard in ("ada", "william tan", "william", "picasso", "x", "", "https://drift", ARTIST):
            self.assertIsNone(self.named(heard, LIST)[0], heard)
        self.assertEqual({k.name for k in N.match("ada", LIST).close}, {"Ada Example", "Ada Other"})

    def test_the_list_as_shipped(self):
        """Every entry is found by its own name and every ref can be built from; what a recogniser writes is found."""
        spelled = [N.squash(n) for k in N.known() for n in (k.name, *k.aliases)]
        self.assertEqual(len(spelled), len(set(spelled)))
        self.assertGreater(len(N.known()), 1000)
        for k in N.known():
            self.assertIn(k.kind, ("artist", "collection", "playlist"))
            self.assertTrue(B.candidates(k), k.name)
        for heard, name in (("tyler hops", "Tyler Hobbs"), ("zan can", "zancan"), ("dmitry churniak", "Dmitri Cherniak"),
                            ("refik anadole", "Refik Anadol"), ("sophia crespo", "Sofia Crespo"), ("fidensa", "Fidenza"),
                            ("chromey squiggle", "Chromie Squiggle"), ("kim ass and dorf", "Kim Asendorf")):
            self.assertEqual(self.named(heard)[0], name, heard)
        for heard in ("picasso", "claude monet", "beeple", "tyler", "anna"):
            self.assertIsNone(self.named(heard)[0], heard)


class Making(unittest.TestCase):
    def setUp(self):
        self.src = Sources()

    def test_a_known_name_needs_no_search(self):
        p = B.make("drift", get=self.src, names=LIST)
        self.assertEqual((p.url, p.matched, p.via), (f"{V.FEED}/playlists/{FEED_ID}", "Drift", "exact"))
        self.assertEqual(len(self.src.calls), 1)

    def test_a_known_artist_is_built_from_all_their_addresses_in_turn(self):
        self.src.raster_works = 0
        p = B.make("ada exemple", limit=5, get=self.src, names=LIST)
        self.assertEqual((p.title, p.matched, p.via), ("Works by Ada Example", "Ada Example", "sound"))
        self.assertEqual([i["title"] for i in p.document["items"]], ["Drift #0", "Tide", "Drift #1", "Drift #2", "Drift #3"])
        self.src.down = {"data.objkt.com"}
        p = B.make("ada example", limit=5, get=self.src, names=LIST)
        self.assertEqual((p.source, p.works, len(p.skipped)), (f"artblocks:artist:{ARTIST}", 5, 1))

    def test_a_known_playlist_that_is_gone_is_built_from_the_next_ref(self):
        self.src.down = {"feed.feralfile.com"}
        p = B.make("drift", limit=3, get=self.src, names=LIST)
        self.assertEqual((p.source, p.title, p.works), (f"artblocks:collection:{PROJECT}", "Drift by Art Blocks", 3))

    def test_an_unknown_name_is_searched_for(self):
        p = B.make("tides", get=self.src, names=())
        self.assertEqual((p.matched, p.via, p.works), ("Tides", "search", 1))

    def test_not_sure_gives_the_choice_back_and_builds_nothing(self):
        with self.assertRaises(B.Unsure) as e:
            B.make("ada", get=self.src, names=LIST)
        self.assertEqual({k.name for k in e.exception.names}, {"Ada Example", "Ada Other"})
        self.assertTrue(e.exception.found)
        with self.assertRaises(B.Unsure) as e:
            B.make("qwertyzzz", get=self.src, names=LIST)
        self.assertEqual((str(e.exception), e.exception.found), ("nothing found", []))


class Asking(unittest.TestCase):
    def setUp(self):
        self.src = Sources()

    def test_a_known_collection_in_the_words_of_every_source(self):
        a = about("drift #12", get=self.src, names=LIST)
        self.assertEqual((a.title, a.kind, [(t.text, t.source) for t in a.texts]),
                         ("Drift", "playlist", [("Eight drifts.", "the DP-1 feed"), ("Lines that drift.", "Art Blocks")]))
        self.assertEqual((a.artists[0].name, a.names[0], a.work), ("Ada Example", "Drift #0", None))

    def test_an_artist_has_the_biographies_of_their_addresses(self):
        a = about("ada exemple", get=self.src, names=LIST)
        self.assertEqual((a.title, a.kind, [b.text for b in a.artists[0].bios]), ("Ada Example", "artist", [BIO, "Bo paints tides."]))
        self.assertEqual((a.artists[0].website, a.names), ("https://ada.example", ("Drift",)))

    def test_what_a_flagged_account_says_of_itself_is_left_out(self):
        a = about(f"objkt:artist:{BANNED}", get=self.src)
        self.assertEqual([(x.name, x.bios) for x in a.artists], [("Bo", ())])

    def test_one_work_of_a_show(self):
        a = about("drift", work="Drift #3", get=self.src, names=LIST)
        self.assertEqual((a.work.description, a.work.artists[0].bios[0].source), ("Shown as number 3.", "Gallery"))
        self.assertNotIn("sig=secret", repr(a))
        self.assertIsNone(about("drift", work="drift", get=self.src, names=LIST).work)        # which of them?
        self.assertEqual(about("tides", work="tide", get=self.src, names=()).work.description, "One tide.")

    def test_not_sure_asks_and_a_source_that_is_down_is_named(self):
        with self.assertRaises(B.Unsure):
            about("ada", get=self.src, names=LIST)
        self.src.down = {"feed.feralfile.com"}
        a = about("drift", get=self.src, names=LIST)
        self.assertEqual(([t.source for t in a.texts], len(a.failed)), (["Art Blocks"], 1))
        self.src.down.add("data.artblocks.io")
        with self.assertRaises(V.VendorError):
            about("drift", get=self.src, names=LIST)


class Parallel(unittest.TestCase):
    def test_everything_runs_at_once_and_a_hanging_source_costs_only_its_own_answer(self):
        together = threading.Barrier(3, timeout=2)           # passes only if all three are running
        self.assertEqual(parallel.gather({i: (lambda: together.wait() >= 0) for i in range(3)}, 2), {i: True for i in range(3)})
        src = Sources()
        src.hangs = {"data.objkt.com"}
        start = time.monotonic()
        found, failed = B.find("drift", get=src, timeout=0.3)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual([c.vendor for c in found], ["feed", "artblocks"])
        self.assertEqual([f.split(":")[0] for f in failed], ["objkt"])

    def test_a_good_answer_shortens_the_wait(self):
        start = time.monotonic()
        out = parallel.gather({"slow": lambda: time.sleep(5), "good": lambda: 1}, 4, enough=lambda r: r == 1, settle=0.1)
        self.assertLess(time.monotonic() - start, 2)
        self.assertEqual((out["good"], type(out["slow"])), (1, parallel.NotWaitedFor))

    def test_a_request_is_over_in_time_even_when_the_answer_trickles(self):
        class Trickle:
            headers: dict = {}
            __enter__ = lambda s: s                          # noqa: E731
            __exit__ = lambda *a: None                       # noqa: E731

            def read1(self, n):
                time.sleep(0.02)
                return b" "

        with mock.patch.object(V.urllib.request, "urlopen", lambda *a, **k: Trickle()):
            with self.assertRaisesRegex(V.VendorError, "no answer"):
                V.fetch(V.FEED + "/playlists", timeout=0.1)

    def test_a_packed_answer_is_unpacked_up_to_the_cap(self):
        def packed(data):
            class Reply(io.BytesIO):
                headers = {"Content-Encoding": "gzip"}
            return mock.patch.object(V.urllib.request, "urlopen", lambda *a, **k: Reply(gzip.compress(data)))
        big = json.dumps(["x" * 1000] * 500)
        with packed(big.encode()):
            self.assertEqual(V.fetch(V.FEED), json.loads(big))
        with packed(b" " * (V.MAX_BYTES + 10)), self.assertRaisesRegex(V.VendorError, "too large"):
            V.fetch(V.FEED)


class Signing(unittest.TestCase):
    def test_a_playlist_the_public_feed_signed_verifies(self):
        """The contract dp1-js and ff-cli sign by: JCS, a newline, SHA-256, Ed25519 over the digest, did:key."""
        doc = json.loads((ROOT / "tests/data/feed-signed.json").read_text())
        verdicts = {v["role"]: v["verdict"] for v in signing.verify(doc)}
        self.assertEqual(verdicts, {"curator": "unchecked", "feed": "valid"})        # the curator's is eip191
        doc["title"] += "!"
        self.assertEqual([v["verdict"] for v in signing.verify(doc)], ["unchecked", "invalid"])

    def test_canonical_form(self):
        self.assertEqual(signing.canonical({"b": [1, 2.0, 1.5, True, None], "a": "é\n\"", "€": 1, "A": 1e21}),
                         '{"A":1e+21,"a":"é\\n\\"","b":[1,2,1.5,true,null],"€":1}')
        for bad in (float("nan"), 2 ** 60, {1: 2}, object()):
            with self.assertRaises(signing.SigningError):
                signing.canonical(bad)

    def test_the_key_file_is_made_once_private_and_read_back(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "sub/key"
            key = signing.Key.at(path)
            self.assertEqual(path.stat().st_mode & 0o777, 0o600)
            self.assertEqual(signing.Key.at(path).did, key.did)
            self.assertTrue(key.did.startswith("did:key:z6Mk"))
            self.assertEqual(signing.public_of(key.did), signing.public_of(signing.Key.parse(key.export()).did))
        doc = key.sign({"dpVersion": "1.1.0", "title": "t", "items": [{"source": "https://x.example/1"}]},
                       now=datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc))
        self.assertEqual((doc["signatures"][0]["ts"], signing.verify(doc)[0]["verdict"]), ("2026-01-02T03:04:05Z", "valid"))
        with self.assertRaises(signing.SigningError):
            key.sign(doc, "owner")
        for bad in ("not a key!", "abcd", "AAAA"):
            with self.assertRaises(signing.SigningError):
                signing.Key.parse(bad)


class CommandLine(unittest.TestCase):
    def test_help_and_bad_input_do_not_reach_a_source(self):
        with self.assertRaises(SystemExit):
            main(["build", "--limit", "x"])
        self.assertEqual(main(["build"]), 1)
        self.assertEqual(main(["build", "--ref", "nope"]), 1)


if __name__ == "__main__":
    unittest.main()
