"""The cover sources and picture helpers: size rewriting, header parsing, hashing distance, source records. No network: `net.get` is replaced."""

import struct
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest
from pictures import jpeg, png, webp_x
from strata_python import http

from app.covers import imaging, net, sources


def test_kind_and_size_read_the_header_of_jpeg_png_and_webp():
    assert (imaging.kind(png(1, 1)), imaging.kind(jpeg(1, 1)), imaging.kind(webp_x(1, 1)), imaging.kind(b"GIF89a")) == (
        ".png",
        ".jpg",
        ".webp",
        "",
    )
    assert imaging.size(png(2400, 3600)) == (2400, 3600)
    assert imaging.size(jpeg(500, 750)) == (500, 750)
    assert imaging.size(webp_x(640, 960)) == (640, 960)
    assert imaging.size(b"not a picture") is None and imaging.size(b"\xff\xd8\xff") is None


def test_distance_counts_bits_and_a_missing_hash_is_as_far_as_possible():
    assert imaging.distance("0000000000000000", "00000000000000ff") == 8
    assert imaging.distance("", "ff") == 64 and imaging.distance("ab", "ab") == 0


def test_size_rewriting_asks_for_the_largest_picture():
    assert (
        sources.amazon_original("https://m.media-amazon.com/images/I/51a5V6IbpjL._SL500_.jpg")
        == "https://m.media-amazon.com/images/I/51a5V6IbpjL.jpg"
    )
    assert (
        sources.amazon_original("https://m.media-amazon.com/images/I/abc._SX342_SY445_CR0,0,342,445_.jpg")
        == "https://m.media-amazon.com/images/I/abc.jpg"
    )
    assert (
        sources.apple_large("https://is1-ssl.mzstatic.com/image/thumb/x/y/100x100bb.jpg")
        == "https://is1-ssl.mzstatic.com/image/thumb/x/y/3000x3000bb.jpg"
    )
    assert (
        sources.google_large(
            {
                "thumbnail": "http://books.google.com/x?id=1&zoom=1&edge=curl",
                "large": "http://books.google.com/y?zoom=3",
            }
        )
        == "https://books.google.com/y?zoom=0"
    )
    assert sources.google_large({}) == ""


def reply(status, body=b"", error=""):
    return net.Reply(status, body, error, limited=status == 429)


def test_records_say_why_a_source_found_nothing():
    assert sources.record("x", [], [], skipped="no ASIN")["status"] == "skipped"
    assert sources.record("x", [sources.Item("x", "a")], [])["status"] == "found"
    assert sources.record("x", [], ["error: down"])["status"] == "error"
    assert sources.record("x", [], ["a: no image", "error: b"])["status"] == "none"


def test_sources_with_nothing_to_look_up_are_skipped(tmp_path):
    ctx = sources.Context()
    for name, fn in sources.SOURCES:
        items, rec = fn(ctx)
        assert items == [] and rec["status"] == "skipped", name


def test_audnexus_reports_missing_errors_and_images(monkeypatch):
    answers = {
        "A1": reply(200, b'{"title": "One", "image": "https://m.media-amazon.com/images/I/a._SL500_.jpg"}'),
        "A2": reply(404, error="nf"),
        "A3": reply(500, error="boom"),
        "A4": reply(200, b'{"title": "No picture"}'),
        "A5": reply(200, b"<html>"),
    }
    monkeypatch.setattr(net, "get", lambda url, **k: next(v for a, v in answers.items() if f"/{a}?" in url))
    items, rec = sources.audnexus(sources.Context(asins=list(answers)))
    assert [(i.ref, i.url) for i in items] == [("A1", "https://m.media-amazon.com/images/I/a.jpg")]
    assert rec["status"] == "found"
    assert rec["detail"] == "A2: not on Audnexus; error: A3: boom; A4: no image"


def test_openlibrary_offers_isbn_covers_and_those_listed_on_the_work_and_editions(monkeypatch):
    pages = {
        "https://openlibrary.org/works/OL9W.json": reply(200, b'{"covers": [11, -1, 12]}'),
        "https://openlibrary.org/works/OL9W/editions.json?limit=30": reply(
            200, b'{"entries": [{"covers": [12, 13]}, {}]}'
        ),
    }
    monkeypatch.setattr(net, "get", lambda url, **k: pages[url])
    items, rec = sources.openlibrary(sources.Context(isbns=["9780000000002"], ol_works=["/works/OL9W", "nonsense"]))
    assert [i.url for i in items] == [
        "https://covers.openlibrary.org/b/isbn/9780000000002-L.jpg?default=false",
        "https://covers.openlibrary.org/b/id/11-L.jpg?default=false",
        "https://covers.openlibrary.org/b/id/12-L.jpg?default=false",
        "https://covers.openlibrary.org/b/id/13-L.jpg?default=false",
    ]
    assert rec["status"] == "found"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(404, error="nf"))
    items, rec = sources.openlibrary(sources.Context(ol_works=["/works/OL9W"]))
    assert items == [] and rec["status"] == "none" and "OL9W work" in rec["detail"]


def test_apple_keeps_results_whose_title_matches_and_asks_for_3000_pixels(monkeypatch):
    body = b'{"results": [{"collectionName": "Glass Orchard (Unabridged)", "collectionId": 5, "artworkUrl100": "https://i.mzstatic.com/x/100x100bb.jpg"}, {"collectionName": "Something Else", "collectionId": 6, "artworkUrl100": "https://i.mzstatic.com/y/100x100bb.jpg"}]}'
    monkeypatch.setattr(net, "get", lambda url, **k: reply(200, body))
    items, rec = sources.apple(sources.Context(title="Glass Orchard", author="Mara Quill"))
    assert [(i.ref, i.url) for i in items] == [("5", "https://i.mzstatic.com/x/3000x3000bb.jpg")]
    monkeypatch.setattr(net, "get", lambda url, **k: reply(200, b'{"results": []}'))
    assert sources.apple(sources.Context(title="Glass Orchard"))[1]["status"] == "none"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(503, error="down"))
    assert sources.apple(sources.Context(title="Glass Orchard"))[1]["status"] == "error"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(200, b"nope"))
    assert sources.apple(sources.Context(title="Glass Orchard"))[1]["status"] == "error"


def test_google_takes_the_largest_image_link_of_each_isbn(monkeypatch):
    seen = []

    def get(url, **k):
        seen.append(url)
        if "isbn:1" in url:
            return reply(
                200,
                b'{"items": [{"volumeInfo": {"title": "T", "imageLinks": {"thumbnail": "http://books.google.com/a?zoom=1"}}}]}',
            )
        if "isbn:2" in url:
            return reply(200, b'{"items": [{"volumeInfo": {}}]}')
        return reply(429, error="slow")

    monkeypatch.setattr(net, "get", get)
    items, rec = sources.google(sources.Context(isbns=["1", "2", "3"]))
    assert [i.url for i in items] == ["https://books.google.com/a?zoom=0"] and rec["status"] == "found"
    assert "2: no cover" in rec["detail"] and "rate limited: 3" in rec["detail"]


def test_local_reads_images_from_the_folder_cover_names_first(tmp_path):
    (tmp_path / "zzz.jpg").write_bytes(jpeg(600, 600))
    (tmp_path / "Cover.png").write_bytes(png(800, 800))
    items, rec = sources.local(sources.Context(folder=str(tmp_path)))
    assert [i.ref for i in items if i.source == "folder"] == ["Cover.png", "zzz.jpg"]
    assert sources.local(sources.Context(folder=str(tmp_path / "gone")))[1]["detail"].startswith(
        "the folder is not on this machine"
    )
    empty = tmp_path / "empty"
    empty.mkdir()
    assert "no image file in the folder" in sources.local(sources.Context(folder=str(empty)))[1]["detail"]


def test_get_refuses_plain_http_and_reports_unreachable_hosts(monkeypatch):
    assert net.get("http://example.invalid/x").status == 0
    monkeypatch.setattr("time.sleep", lambda s: None)
    monkeypatch.setattr(http.OPENER, "open", lambda *a, **k: (_ for _ in ()).throw(OSError("no route")))
    r = net.get("https://example.invalid/x")
    assert (r.status, r.ok) == (0, False) and "no route" in r.error


class _Resp:
    def __init__(self, status, body=b""):
        self.status, self._b, self.headers = status, body, {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n=-1):
        return self._b


def test_get_returns_the_body_and_retries_a_busy_server_once(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = []

    def fake(req, timeout=None):
        calls.append(1)
        if len(calls) == 1:
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, None)
        return _Resp(200, b'{"a": 1}')

    monkeypatch.setattr(http.OPENER, "open", fake)
    r = net.get("https://example.test/x")
    assert r.ok and r.json() == {"a": 1} and len(calls) == 2

    def missing(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)

    monkeypatch.setattr(http.OPENER, "open", missing)
    assert net.get("https://example.test/y").status == 404


@pytest.mark.parametrize("name", [n for n, _ in sources.SOURCES])
def test_every_source_is_listed_once(name):
    assert [n for n, _ in sources.SOURCES].count(name) == 1


def test_webp_lossy_and_lossless_and_a_progressive_jpeg_are_sized():
    lossy = b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 10 + struct.pack("<HH", 300, 450) + b"\0" * 3000
    assert imaging.size(lossy) == (300, 450)
    lossless = b"RIFF\0\0\0\0WEBPVP8L" + b"\0" * 5 + ((299) | (449 << 14)).to_bytes(4, "little") + b"\0" * 3000
    assert imaging.size(lossless) == (300, 450)
    progressive = b"\xff\xd8\xff\xe0\x00\x04ab" + b"\xff\xc2\x00\x11\x08" + struct.pack(">HH", 900, 600) + b"\0" * 20
    assert imaging.size(progressive) == (600, 900)
    assert imaging.size(b"\xff\xd8\xff\xe0\x00\x04ab\xff\xd8\xff\x01" + b"\0" * 20) is None


class _Done:
    def __init__(self, out=b"", code=0):
        self.stdout, self.returncode = out, code


def test_dhash_compares_neighbouring_pixels_of_a_nine_by_eight_picture(monkeypatch):
    monkeypatch.setattr(imaging.shutil, "which", lambda n: "/usr/bin/ffmpeg")
    ramp = bytes(range(9)) * 8  # every pixel is brighter than the one to its left: all 64 bits are 1
    monkeypatch.setattr(imaging.subprocess, "run", lambda *a, **k: _Done(ramp))
    assert imaging.dhash(b"x") == "f" * 16
    monkeypatch.setattr(imaging.subprocess, "run", lambda *a, **k: _Done(bytes(reversed(range(9))) * 8))
    assert imaging.dhash(b"x") == "0" * 16
    monkeypatch.setattr(imaging.subprocess, "run", lambda *a, **k: _Done(b"short"))
    assert imaging.dhash(b"x") == ""
    monkeypatch.setattr(imaging.subprocess, "run", lambda *a, **k: _Done(ramp, 1))
    assert imaging.dhash(b"x") == ""

    def boom(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(imaging.subprocess, "run", boom)
    assert imaging.dhash(b"x") == ""
    monkeypatch.setattr(imaging.shutil, "which", lambda n: None)
    assert imaging.dhash(b"x") == ""


def test_audible_reads_the_largest_image_of_each_asin_from_the_local_archive(tmp_path):
    import json
    import sqlite3
    import zlib

    path = tmp_path / "audible.sqlite"
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE product (asin TEXT, region TEXT, raw BLOB)")
    product = {
        "product": {
            "title": "Glass Orchard",
            "product_images": {
                "500": "https://m.media-amazon.com/images/I/a._SL500_.jpg",
                "1024": "https://m.media-amazon.com/images/I/a._SL1024_.jpg",
            },
        }
    }
    db.execute("INSERT INTO product VALUES ('B0A', 'us', ?)", (zlib.compress(json.dumps(product).encode()),))
    db.execute(
        "INSERT INTO product VALUES ('B0B', 'uk', ?)",
        (zlib.compress(json.dumps({"product": {"title": "No images"}}).encode()),),
    )
    db.execute("INSERT INTO product VALUES ('B0C', 'uk', ?)", (b"not zlib",))
    db.commit()
    db.close()
    items, rec = sources.audible(sources.Context(asins=["B0A", "B0B", "B0C", "B0D"]), archive=path)
    assert [(i.ref, i.url, i.label) for i in items] == [
        ("B0A", "https://m.media-amazon.com/images/I/a.jpg", "Glass Orchard")
    ]
    assert rec["status"] == "found" and "B0B: no image in the archive" in rec["detail"]
    assert (
        sources.audible(sources.Context(asins=["B0A"]), archive=tmp_path / "missing.sqlite")[1]["detail"]
        == "no local Audible archive"
    )
    (tmp_path / "broken.sqlite").write_bytes(b"this is not a database" * 50)
    assert sources.audible(sources.Context(asins=["B0A"]), archive=tmp_path / "broken.sqlite")[1]["status"] == "error"


def test_local_reads_art_embedded_in_the_first_audio_file(tmp_path, monkeypatch):
    track = tmp_path / "01.mp3"
    track.write_bytes(b"audio")
    ctx = sources.Context(files=[str(tmp_path / "gone.mp3"), str(track)])
    monkeypatch.setattr(sources.shutil, "which", lambda n: "/usr/bin/ffmpeg")
    monkeypatch.setattr(sources.subprocess, "run", lambda *a, **k: _Done(png(600, 600)))
    items, rec = sources.local(ctx)
    assert [(i.source, i.ref) for i in items] == [("embedded", "01.mp3")] and rec["status"] == "found"
    monkeypatch.setattr(sources.subprocess, "run", lambda *a, **k: _Done(b"", 1))
    assert "no art embedded" in sources.local(ctx)[1]["detail"]

    def boom(*a, **k):
        raise OSError("x")

    monkeypatch.setattr(sources.subprocess, "run", boom)
    assert "error: could not read the audio file" in sources.local(ctx)[1]["detail"]
    assert sources.local(sources.Context(files=["/nowhere/a.mp3"]))[1]["status"] == "skipped"


def test_a_rate_limited_google_stops_the_lookups_and_the_record_says_so(monkeypatch):
    calls = []
    monkeypatch.setattr(net, "get", lambda url, **k: calls.append(url) or reply(429, error="slow down"))
    items, rec = sources.google(sources.Context(isbns=["1", "2", "3"]))
    assert (
        items == [] and len(calls) == 1 and rec["status"] == "limited" and rec["detail"] == "rate limited: 1: slow down"
    )
    monkeypatch.setenv("GOOGLE_BOOKS_API_KEY", "k e y")
    sources.google(sources.Context(isbns=["1"]))
    assert calls[-1].endswith("&key=k%20e%20y")
    monkeypatch.delenv("GOOGLE_BOOKS_API_KEY")
    monkeypatch.setattr(sources.os.path, "expanduser", lambda p: p.replace("~", "/nonexistent-home"))
    assert sources.google_key() == ""


def test_google_key_is_read_from_the_key_file(monkeypatch, tmp_path):
    monkeypatch.delenv("GOOGLE_BOOKS_API_KEY", raising=False)
    (tmp_path / ".config/strata-listory").mkdir(parents=True)
    (tmp_path / ".config/strata-listory/googlebooks.key").write_text("filekey\nignored\n")
    monkeypatch.setattr(sources.os.path, "expanduser", lambda p: p.replace("~", str(tmp_path)))
    assert sources.google_key() == "filekey"


def test_other_sources_report_rate_limits_too(monkeypatch):
    monkeypatch.setattr(net, "get", lambda url, **k: reply(429, error="slow"))
    assert sources.audnexus(sources.Context(asins=["A1", "A2"]))[1]["status"] == "limited"
    assert sources.apple(sources.Context(title="T"))[1]["status"] == "limited"
    assert sources.openlibrary(sources.Context(ol_works=["/works/OL9W"]))[1]["status"] == "limited"


class _Hdr(dict):
    pass


def test_get_waits_as_long_as_retry_after_says_then_succeeds(monkeypatch):
    sleeps, calls = [], []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))

    def fake(req, timeout=None):
        calls.append(1)
        if len(calls) < 3:
            raise urllib.error.HTTPError(req.full_url, 429, "slow", _Hdr({"Retry-After": "7"}), None)
        return _Resp(200, b"{}")

    monkeypatch.setattr(http.OPENER, "open", fake)
    r = net.get("https://slow.test/x")
    assert r.ok and len(calls) == 3 and sleeps.count(7.0) == 2


def test_a_host_that_keeps_saying_429_is_left_alone_for_a_while(monkeypatch):
    monkeypatch.setattr("time.sleep", lambda s: None)
    calls = []

    def fake(req, timeout=None):
        calls.append(1)
        raise urllib.error.HTTPError(req.full_url, 429, "slow", _Hdr({"Retry-After": "never"}), None)

    monkeypatch.setattr(http.OPENER, "open", fake)
    r = net.get("https://busy.test/x")
    assert r.limited and r.status == 429 and len(calls) == net.ATTEMPTS
    again = net.get("https://busy.test/y")
    assert (
        again.limited and len(calls) == net.ATTEMPTS and "not asking again" in again.error
    )  # no new request during the cool-down
    monkeypatch.setitem(net.HTTP._cool_until, "busy.test", 0)
    assert net.get("https://busy.test/z").limited and len(calls) == 2 * net.ATTEMPTS


def test_bbc_follows_the_programme_to_its_image_and_offers_the_original_and_the_1920_rendition(monkeypatch):
    pages = {
        "https://www.bbc.co.uk/programmes/b0aaaaaa.json": reply(200, b'{"programme": {"image": {"pid": "p0abcdef"}}}'),
        "https://www.bbc.co.uk/programmes/b0bbbbbb.json": reply(404, error="nf"),
        "https://www.bbc.co.uk/programmes/b0cccccc.json": reply(200, b'{"programme": {"image": {"pid": "../bad"}}}'),
        "https://www.bbc.co.uk/programmes/b0dddddd.json": reply(200, b"<html>"),
    }
    monkeypatch.setattr(net, "get", lambda url, **k: pages[url])
    items, rec = sources.bbc(sources.Context(radio=True, bbc_pids=["b0aaaaaa", "b0bbbbbb", "b0cccccc", "b0dddddd"]))
    assert [i.url for i in items] == [
        "https://ichef.bbci.co.uk/images/ic/raw/p0abcdef.jpg",
        "https://ichef.bbci.co.uk/images/ic/1920x1080/p0abcdef.jpg",
    ]
    assert rec["status"] == "found" and rec["detail"] == "b0bbbbbb: not on the BBC; b0cccccc: the BBC lists no image"
    assert sources.bbc(sources.Context(bbc_pids=["b0dddddd"]))[1]["detail"] == "error: b0dddddd: unreadable answer"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(429, error="slow"))
    assert sources.bbc(sources.Context(bbc_pids=["b0aaaaaa", "b0bbbbbb"]))[1]["status"] == "limited"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(500, error="down"))
    assert sources.bbc(sources.Context(bbc_pids=["b0aaaaaa"]))[1]["status"] == "error"


def test_bbc_looks_a_radio_listen_up_by_title_when_no_programme_id_is_known(monkeypatch):
    from app.identify import radioindex

    monkeypatch.setattr(
        radioindex,
        "find",
        lambda titles: [dict(source="bbc_radio", ref="b0aaaaaa"), dict(source="wikidata_radio", ref="Q1")],
    )
    assert sources.bbc_pids_for(sources.Context(radio=True, title="The Glass Hour")) == ["b0aaaaaa"]
    assert sources.bbc_pids_for(sources.Context(radio=False, title="The Glass Hour")) == []
    assert sources.bbc(sources.Context(radio=True))[1]["status"] == "skipped"


def test_wikidata_offers_the_image_and_logo_of_each_item_from_commons(monkeypatch):
    claim = lambda v: {"mainsnak": {"datavalue": {"value": v}}}
    body = {"entities": {"Q7": {"claims": {"P18": [claim("Glass Hour.jpg")], "P154": [claim("Glass Hour logo.png")]}}}}
    import json

    pages = {
        "https://www.wikidata.org/wiki/Special:EntityData/Q7.json": reply(200, json.dumps(body).encode()),
        "https://www.wikidata.org/wiki/Special:EntityData/Q8.json": reply(200, b'{"entities": {"Q8": {"claims": {}}}}'),
        "https://www.wikidata.org/wiki/Special:EntityData/Q9.json": reply(404, error="nf"),
        "https://www.wikidata.org/wiki/Special:EntityData/Q10.json": reply(200, b"nope"),
    }
    monkeypatch.setattr(net, "get", lambda url, **k: pages[url])
    items, rec = sources.wikidata(sources.Context(wikidata=["Q7", "Q8", "Q9", "Q10", "not-an-item"]))
    assert [i.url for i in items] == [
        "https://commons.wikimedia.org/wiki/Special:FilePath/Glass_Hour.jpg?width=2000",
        "https://commons.wikimedia.org/wiki/Special:FilePath/Glass_Hour_logo.png?width=2000",
    ]
    assert rec["status"] == "found" and "Q8: no image" in rec["detail"] and "Q9: not on Wikidata" in rec["detail"]
    monkeypatch.setattr(net, "get", lambda url, **k: reply(429, error="slow"))
    assert sources.wikidata(sources.Context(wikidata=["Q7"]))[1]["status"] == "limited"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(500, error="down"))
    assert sources.wikidata(sources.Context(wikidata=["Q7"]))[1]["status"] == "error"


def test_podcast_artwork_is_for_radio_listens_whose_title_matches(monkeypatch):
    body = b'{"results": [{"collectionName": "The Glass Hour", "collectionId": 5, "artworkUrl600": "https://i.mzstatic.com/x/600x600bb.jpg"}, {"collectionName": "Other", "collectionId": 6, "artworkUrl600": "https://i.mzstatic.com/y/600x600bb.jpg"}]}'
    asked = []
    monkeypatch.setattr(net, "get", lambda url, **k: asked.append(url) or reply(200, body))
    items, rec = sources.podcast(sources.Context(radio=True, title="The Glass Hour"))
    assert [(i.source, i.ref, i.url) for i in items] == [("podcast", "5", "https://i.mzstatic.com/x/3000x3000bb.jpg")]
    assert "media=podcast" in asked[0] and rec["status"] == "found"
    assert sources.podcast(sources.Context(radio=False, title="x"))[1]["status"] == "skipped"
    assert sources.podcast(sources.Context(radio=True))[1]["status"] == "skipped"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(200, b'{"results": []}'))
    assert sources.podcast(sources.Context(radio=True, title="The Glass Hour"))[1]["status"] == "none"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(429, error="slow"))
    assert sources.podcast(sources.Context(radio=True, title="T"))[1]["status"] == "limited"
    monkeypatch.setattr(net, "get", lambda url, **k: reply(200, b"nope"))
    assert sources.podcast(sources.Context(radio=True, title="T"))[1]["status"] == "error"


def _canvas(n, left=0, right=0, top=0, bottom=0, band=(245, 243, 225), art=(20, 30, 60), corner=None):
    """Raw RGB of an n x n copy: `art` inside, `band` in the given widths at the edges (`corner` paints the top-left cell another colour)."""
    rows = []
    for y in range(n):
        row = []
        for x in range(n):
            padded = x < left or x >= n - right or y < top or y >= n - bottom
            row.append(band if padded else art)
        rows.append(row)
    if corner:
        rows[0][0] = corner
    return b"".join(bytes(p) for r in rows for p in r)


def test_padding_finds_a_plain_band_down_both_sides_of_a_book_on_a_square_canvas():
    n = imaging.GRID
    found = imaging.padding(_canvas(n, left=n // 5, right=n // 5), n)
    assert found == pytest.approx((0.2, 0.0, 0.2, 0.0), abs=0.01)
    assert imaging.padding(_canvas(n, top=n // 6, bottom=n // 6), n) == pytest.approx((0, 1 / 6, 0, 1 / 6), abs=0.01)


def test_padding_tolerates_compression_noise_in_the_band():
    n = imaging.GRID
    px = bytearray(_canvas(n, left=n // 5, right=n // 5))
    for i in range(0, len(px), 7):
        px[i] = max(0, px[i] - 6)
    assert imaging.padding(bytes(px), n) is not None


def test_padding_leaves_alone_what_is_not_a_centred_canvas():
    n = imaging.GRID
    assert imaging.padding(_canvas(n), n) is None  # no band
    assert imaging.padding(_canvas(n, left=2, right=2), n) is None  # too thin
    assert (
        imaging.padding(_canvas(n, left=n // 5, right=n // 5, top=n // 5, bottom=n // 5), n) is None
    )  # plain all round: a white cover or a logo, not a canvas
    assert (
        imaging.padding(_canvas(n, left=n // 3, right=n // 8), n) is None
    )  # one side only, or lopsided: art that happens to be plain at one edge
    assert (
        imaging.padding(_canvas(n, left=n // 5, right=n // 5, corner=(0, 0, 0)), n) is None
    )  # the corners are not one colour
    assert (
        imaging.padding(_canvas(n, left=n * 2 // 5 + 4, right=n * 2 // 5 + 4), n) is None
    )  # nothing much left of the picture
    assert (
        imaging.padding(_canvas(n, left=n // 2, right=n // 2, art=(245, 243, 225)), n) is None
    )  # nothing but the band's colour
    assert imaging.padding(b"short", n) is None


def test_trim_padding_crops_the_original_and_keeps_it_when_anything_fails(monkeypatch):
    monkeypatch.setattr(imaging.shutil, "which", lambda n: "/usr/bin/ffmpeg")
    big = jpeg(1000, 1000)
    n = imaging.GRID
    calls = []

    def run(cmd, **k):
        calls.append(cmd)
        if "rawvideo" in cmd:
            return _Done(_canvas(n, left=n // 5, right=n // 5))
        w, h = (int(v) for v in next(a for a in cmd if a.startswith("crop="))[5:].split(":")[:2])
        return _Done(jpeg(w, h))  # what the encoder would give: the cropped size

    monkeypatch.setattr(imaging.subprocess, "run", run)
    out = imaging.trim_padding(big)
    assert imaging.size(out) == (594, 1000)
    crop = next(a for a in calls[-1] if a.startswith("crop="))
    w, h, x, y = (int(v) for v in crop[5:].split(":"))
    assert (
        (h, y) == (1000, 0) and 590 <= w <= 600 and 195 <= x <= 205
    )  # the band's width plus one cell each side is cut
    monkeypatch.setattr(
        imaging.subprocess,
        "run",
        lambda cmd, **k: _Done(_canvas(n, left=n // 5, right=n // 5)) if "rawvideo" in cmd else _Done(jpeg(300, 300)),
    )
    assert imaging.trim_padding(big) is None  # an encoder that gave the wrong size
    monkeypatch.setattr(imaging.subprocess, "run", lambda cmd, **k: _Done(_canvas(n)))
    assert imaging.trim_padding(big) is None  # nothing to cut
    monkeypatch.setattr(imaging.subprocess, "run", lambda cmd, **k: _Done(b"x", 1))
    assert imaging.trim_padding(big) is None

    def boom(*a, **k):
        raise OSError("gone")

    monkeypatch.setattr(imaging.subprocess, "run", boom)
    assert imaging.trim_padding(big) is None
    assert imaging.trim_padding(b"not a picture") is None
    monkeypatch.setattr(imaging.shutil, "which", lambda n: None)
    assert imaging.trim_padding(big) is None


def test_a_listen_of_parts_is_compared_by_the_runtime_of_all_its_parts():
    from types import SimpleNamespace

    from app.covers.api import _compare

    part = lambda n, m: dict(minutes=m, files=2, path=f"/x/Collection/{n:02d} Tale", group_id=n, relation="part")
    info = dict(
        tags={},
        folder={},
        chosen={},
        copies=[part(1, 240), part(2, 225), dict(minutes=999, files=1, path="/y", relation="copy")],
    )
    source, _ = _compare(info, SimpleNamespace(label="Collection"), None)
    assert (source["minutes"], source["files"], source["path"], source["group_id"]) == (
        465,
        4,
        "/x/Collection/01 Tale",
        1,
    )  # the first part's path stays with its own file group


def test_cover_links_are_signed_and_a_missing_thumbnail_is_made_from_the_stored_picture(monkeypatch, tmp_path):
    from app import settings
    from app.covers import run as R
    from app.store import config

    monkeypatch.setattr(settings, "data_dir", lambda: str(tmp_path))
    sha = "ab" * 32
    original = tmp_path / "covers" / "ab" / f"{sha}.png"
    original.parent.mkdir(parents=True)
    original.write_bytes(b"\x89PNG picture")
    link = R.thumb_link(sha)
    assert link.startswith("/api/files/") and link.endswith(f"/covers/thumbs/{sha}-{R.THUMB}.jpg")
    assert R.links().check(link.split("/")[3], f"covers/thumbs/{sha}-{R.THUMB}.jpg")
    assert R.full_link(SimpleNamespace(sha256=sha, ext=".png")).endswith(f"/covers/ab/{sha}.png")
    monkeypatch.setattr(R.shutil, "which", lambda name: None)  # no ffmpeg: the picture itself, the page sizes it
    assert R.fill(f"covers/thumbs/{sha}-480.jpg") == b"\x89PNG picture"
    assert R.fill(f"covers/thumbs/{'cd' * 32}-480.jpg") is None  # no such picture
    assert R.fill(f"covers/ab/{sha}.png") is None  # only thumbnails are made
    assert config._cover(dict(image_id=3, sha256=sha))["thumb"] == link
    assert config._cover(dict(image_id=3)) == dict(image_id=3)  # a choice stored without its hash: no link


def test_a_thumbnail_ffmpeg_makes_is_what_fill_returns(monkeypatch, tmp_path):
    from app import settings
    from app.covers import run as R

    monkeypatch.setattr(settings, "data_dir", lambda: str(tmp_path))
    sha = "ef" * 32
    (tmp_path / "covers" / "ef").mkdir(parents=True)
    (tmp_path / "covers" / "ef" / f"{sha}.jpg").write_bytes(b"original")

    def ffmpeg(cmd, **k):
        with open(cmd[-1], "wb") as f:
            f.write(b"scaled to " + cmd[cmd.index("-vf") + 1].encode())
        return SimpleNamespace(returncode=0)

    monkeypatch.setattr(R.shutil, "which", lambda name: "/usr/bin/ffmpeg")
    monkeypatch.setattr(R.subprocess, "run", ffmpeg)
    assert R.fill(f"covers/thumbs/{sha}-5000.jpg") == b"scaled to scale=1200:-2"  # capped
    monkeypatch.setattr(R.subprocess, "run", lambda cmd, **k: SimpleNamespace(returncode=1))
    assert R.fill(f"covers/thumbs/{sha}-480.jpg") == b"original"  # ffmpeg failed: the picture itself
